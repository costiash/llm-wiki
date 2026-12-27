"""Adding sources: what is stored, what counts as the same source, and fetching pages from a local server."""

from __future__ import annotations

import gzip
import shutil
import sys
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from pdf_file import BODY, build

from llm_wiki import readers, sources, state
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.readers import Document, Origin, web
from llm_wiki.state import Wiki

ARTICLE = "<p>" + "Rye bread needs a long rest before anybody cuts it, and most bakers wait a day. " * 8 + "</p>"


def html(title: str = "Rye bread", extra: str = "") -> bytes:
    return (f"<html><head><title>{title}</title></head><body><article><h1>{title}</h1>{ARTICLE}{extra}</article>"
            "</body></html>").encode()


@pytest.fixture
def downloads(tmp_path: Path) -> Path:
    folder = tmp_path / "downloads"
    folder.mkdir()
    return folder


def put(folder: Path, name: str, data: bytes | str) -> str:
    path = folder / name
    path.write_bytes(data.encode() if isinstance(data, str) else data)
    return str(path)


def test_a_source_is_copied_and_recorded(wiki: Wiki, downloads: Path) -> None:
    data = build([(72, 720, 20, "How Long Rye Rests"), *BODY])
    added = sources.add(wiki, put(downloads, "My paper (1).PDF", data))
    source = added.source
    assert source.path == "raw/My-paper-1.pdf"
    assert (wiki.vault.root / source.path).read_bytes() == data
    assert (source.title, source.kind, source.page_count, source.size) == ("How Long Rye Rests", "pdf", 1, len(data))
    assert source.sha256 == state.sha256(data)
    assert source.added.endswith("+09:00")
    assert source.origin == "My paper (1).PDF", "the folder on this computer is nobody's business"
    assert sources.load(wiki.vault) == [source]
    assert str(downloads) not in wiki.vault.sources_ledger.read_text()


def test_the_same_file_under_two_names_is_caught(wiki: Wiki, downloads: Path) -> None:
    """Every row with the same bytes is named, not only the first: one of them may have a page already."""
    first = sources.add(wiki, put(downloads, "a.md", "# Rye\n")).source
    rows = [first, sources.Source(**{**vars(first), "path": "raw/b.md", "page": "source-lee2020-rye"})]
    wiki.vault.sources_ledger.write_bytes(sources.dump(rows))
    with pytest.raises(RefusedError, match=r"byte for byte: raw/a\.md .*no page yet.*raw/b\.md .*source-lee2020-rye"):
        sources.add(wiki, put(downloads, "other name.md", "# Rye\n"), different=True)
    assert sources.load(wiki.vault) == rows
    assert sorted(path.name for path in wiki.vault.raw.iterdir()) == ["a.md"]


def test_the_same_text_in_another_file_is_caught(wiki: Wiki, downloads: Path) -> None:
    sources.add(wiki, put(downloads, "a.html", html()))
    copy = put(downloads, "b.html", html() + b"<!-- saved on Monday -->")
    with pytest.raises(RefusedError, match=r"word for word: raw/web/a\.html"):
        sources.add(wiki, copy)
    assert sources.add(wiki, copy, different=True).source.path == "raw/web/b.html"


@pytest.mark.parametrize(("one", "other"), [
    ("How Long Rye Rests", "HOW LONG   RYE RESTS."), ("Größe und Café", "GRÖSSE UND CAFE\u0301"),
    ("The Oﬃce Oven", "The Office Oven"), ("Почему хлеб", "ПОЧЕМУ ХЛЕБ!"), ("庭の鳥", "庭の鳥"),
])
def test_the_same_title_asks_a_person(wiki: Wiki, downloads: Path, one: str, other: str) -> None:
    sources.add(wiki, put(downloads, "a.md", f"# {one}\nfirst\n"))
    second = put(downloads, "b.md", f"# {other}\nsecond\n")
    with pytest.raises(RefusedError, match=r"has the same title.*raw/a\.md.*--different"):
        sources.add(wiki, second)
    assert sources.add(wiki, second, different=True).source.replaces is None


def test_other_titles_are_other_sources(wiki: Wiki, downloads: Path) -> None:
    for number, title in enumerate(["庭の鳥", "庭の魚", "Rye 2020", "Rye 2021", "Почему хлеб", "C", "D"]):
        sources.add(wiki, put(downloads, f"{number}.md", f"# {title}\n{number}\n"))
    assert len(sources.load(wiki.vault)) == 7


def test_names_never_collide_or_mean_something(wiki: Wiki, downloads: Path) -> None:
    names = ["paper.md", "CLAUDE.md", "agents.txt", "Claude.local.md", "...md.md", "--help.md", "é" * 100 + ".md",
             "$(touch x).md"]
    (downloads / "two").mkdir()
    added = [sources.add(wiki, put(downloads, name, f"# {name}\n")).source.path for name in names]
    added.append(sources.add(wiki, put(downloads / "two", "paper.md", "# Another\n")).source.path)
    assert added == [
        "raw/paper.md", "raw/source-CLAUDE.md", "raw/source-agents.txt", "raw/source-Claude.local.md", "raw/md.md",
        "raw/help.md", f"raw/{'é' * 60}.md", "raw/touch-x.md", "raw/paper-2.md",
    ]


def test_a_path_in_the_ledger_is_taken_even_without_its_file(wiki: Wiki, downloads: Path) -> None:
    """A clone of the project lacks the PDFs. A new file must not take the place of one of them."""
    first = sources.add(wiki, put(downloads, "paper.pdf", build([(72, 720, 20, "How Long Rye Rests"), *BODY]))).source
    (wiki.vault.root / first.path).unlink()
    second = sources.add(wiki, put(downloads, "paper.pdf", build([(72, 720, 20, "Why Oats Never Rise"), *BODY]))).source
    assert (first.path, second.path) == ("raw/paper.pdf", "raw/paper-2.pdf")


def test_names_in_other_scripts_and_cases(wiki: Wiki, downloads: Path) -> None:
    names = ["A b.md", "a-B.md", "हिन्दी किताब.md", "ภาษาไทยที่นี่.md", "Cafe\u0301.md", "caf\u00e9.md"]
    added = [sources.add(wiki, put(downloads, name, f"# {number}\n")).source.path for number, name in enumerate(names)]
    assert added == ["raw/A-b.md", "raw/a-B-2.md", "raw/हिन्दी-किताब.md", "raw/ภาษาไทยที่นี่.md", "raw/Caf\u00e9.md",
                     "raw/caf\u00e9-2.md"], "some systems see no difference between these pairs"


def test_names_the_shell_did_not_understand(
    wiki: Wiki, downloads: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(downloads)
    put(downloads, "~notes.md", "# Rye\n")
    assert sources.add(wiki, "~notes.md").source.path == "raw/notes.md"
    with pytest.raises(RefusedError, match=r"cannot open ~nobody-has-this-name/x\.md"):
        sources.add(wiki, "~nobody-has-this-name/x.md")
    monkeypatch.setenv("HOME", str(downloads))
    put(downloads, "home.md", "# Home\n")
    assert sources.add(wiki, "~/home.md").source.path == "raw/home.md"


@pytest.mark.skipif(sys.platform == "darwin", reason="a disk there takes no such name")
def test_a_name_with_half_a_letter(wiki: Wiki, downloads: Path) -> None:
    with pytest.raises(RefusedError, match="not UTF-8; rename it"):
        sources.add(wiki, put(downloads, "caf\udce9.md", "# Oats\n"))


def test_what_is_not_opened(wiki: Wiki, downloads: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hidden = wiki.vault.raw / ".hidden"
    hidden.mkdir(parents=True)
    with pytest.raises(RefusedError, match="rename it"):
        sources.add(wiki, put(hidden, "a.md", "# Rye\n"))
    monkeypatch.setattr(sources, "MAX_BYTES", 5)
    with pytest.raises(RefusedError, match="larger than"):
        sources.add(wiki, put(downloads, "a.md", "# Rye\n"))


@pytest.mark.parametrize("git", ["folder", "file"])
def test_a_new_version_from_the_same_project_replaces_the_old_one(wiki: Wiki, git: str) -> None:
    project = wiki.vault.root.parent
    if git == "folder":
        (project / ".git").mkdir()
    else:
        (project / ".git").write_text("gitdir: /elsewhere\n")  # a worktree or a submodule
    (project / "docs").mkdir()
    first = sources.add(wiki, put(project / "docs", "rye.md", "# Rye\nold\n")).source
    second = sources.add(wiki, put(project / "docs", "rye.md", "# Rye\nnew\n"))
    assert first.origin == second.source.origin == "../docs/rye.md"
    assert second.replaced == first
    assert second.source.replaces == first.id
    assert (wiki.vault.root / first.path).read_text() == "# Rye\nold\n"
    third = sources.add(wiki, put(project / "docs", "rye.md", "# Rye\nnewest\n"))
    assert third.source.replaces == second.source.id


def test_a_wiki_with_its_own_repository_names_no_folder_outside_it(wiki: Wiki) -> None:
    around = wiki.vault.root.parent
    (around / ".git").mkdir()
    (wiki.vault.root / ".git").mkdir()
    (around / "private").mkdir()
    assert sources.add(wiki, put(around / "private", "rye.md", "# Rye\n")).source.origin == "rye.md"


def test_two_files_with_one_name_are_not_versions_of_each_other(wiki: Wiki, downloads: Path) -> None:
    sources.add(wiki, put(downloads, "paper.md", "# Rye\n"))
    assert sources.add(wiki, put(downloads, "paper.md", "# Wheat\n")).replaced is None


def test_a_file_that_lies_in_raw_is_recorded_where_it_is(wiki: Wiki) -> None:
    folder = wiki.vault.raw / "bakers"
    folder.mkdir(parents=True)
    path = put(folder, "Rye Notes.md", "# Rye\n")
    assert sources.add(wiki, path).source.path == "raw/bakers/Rye Notes.md"
    assert [file.name for file in wiki.vault.raw.rglob("*.md")] == ["Rye Notes.md"]
    put(folder, "Rye Notes.md", "# Rye, changed\n")
    with pytest.raises(RefusedError, match="Sources never change"):
        sources.add(wiki, path)
    with pytest.raises(RefusedError, match="rename it"):
        sources.add(wiki, put(folder, "CLAUDE.md", "# x\n"))
    with pytest.raises(RefusedError, match="one file on some systems; rename it"):
        sources.add(wiki, put(folder, "rye notes.md", "# Oats\n"))
    put(wiki.vault.raw, "wheat.md", "not added yet\n")
    elsewhere = wiki.vault.root.parent / "elsewhere"
    elsewhere.mkdir()
    assert sources.add(wiki, put(elsewhere, "wheat.md", "# Wheat\n")).source.path == "raw/wheat-2.md"


@pytest.mark.parametrize("name", ["wiki/index.md", "llm-wiki.yaml", "raw", "nothing.md"])
def test_what_is_no_source(wiki: Wiki, name: str) -> None:
    wiki.vault.index.write_text("# Index\n")
    wiki.vault.raw.mkdir()
    before = sorted(wiki.vault.root.rglob("*"))
    with pytest.raises(RefusedError):
        sources.add(wiki, str(wiki.vault.root / name))
    assert [path for path in sorted(wiki.vault.root.rglob("*")) if ".state" not in path.parts] == before


def test_a_full_disk_leaves_neither_file_nor_row(
    wiki: Wiki, downloads: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    replace = Path.replace

    def fail(self: Path, target: Path) -> Path:
        if target == wiki.vault.sources_ledger:
            raise OSError(28, "No space left on device")
        return replace(self, target)

    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(OSError, match="No space"):
        sources.add(wiki, put(downloads, "a.md", "# Rye\n"))
    assert sources.load(wiki.vault) == []
    assert list(wiki.vault.raw.iterdir()) == []


def test_many_adds_at_once_lose_nothing(wiki: Wiki, downloads: Path) -> None:
    paths = [put(downloads, f"{number}.md", f"# Number {number // 2}\n{number // 2}\n") for number in range(20)]

    def run(path: str) -> bool:
        try:
            sources.add(wiki, path)
        except RefusedError:
            return False
        return True

    with ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(run, paths)) == 10
    assert len(sources.load(wiki.vault)) == len(list(wiki.vault.raw.iterdir())) == 10


def test_the_same_bytes_at_the_same_moment(wiki: Wiki, downloads: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Both pass the first look. The second one, when only one may write, has to catch it."""
    together = threading.Barrier(2, timeout=20)
    read = readers.read

    def read_together(kind: str, data: bytes, origin: Origin) -> Document:
        together.wait()
        return read(kind, data, origin)

    monkeypatch.setattr(readers, "read", read_together)

    def run(path: str) -> str:
        try:
            return sources.add(wiki, path, different=True).source.path
        except RefusedError as error:
            return str(error)

    with ThreadPoolExecutor(2) as pool:
        answers = sorted(pool.map(run, [put(downloads, name, "# Rye\n") for name in ("a.md", "b.md")]))
    assert "byte for byte" in answers[0]
    assert len(sources.load(wiki.vault)) == 1


@pytest.mark.parametrize("ledger", [
    '{"sources": [{"id": "x"}]}', '{"sources": 3}', "[]", "{", "{}", '{"sources": ["x"]}', '{"Sources": []}',
    '{"sources": {}}', '{"sources": ""}', '{"sources": null}',
])
def test_a_damaged_ledger_stops_everything(wiki: Wiki, downloads: Path, ledger: str) -> None:
    wiki.vault.state.mkdir(exist_ok=True)
    wiki.vault.sources_ledger.write_text(ledger)
    with pytest.raises(WikiError, match="is damaged"):
        sources.add(wiki, put(downloads, "a.md", "# Rye\n"))
    assert wiki.vault.sources_ledger.read_text() == ledger


def test_half_a_letter_in_the_ledger_is_damage(wiki: Wiki, downloads: Path) -> None:
    sources.add(wiki, put(downloads, "a.md", "# Rye\n"))
    ledger = wiki.vault.sources_ledger
    ledger.write_text(ledger.read_text().replace('"Rye"', r'"R\ud83d"'))
    with pytest.raises(WikiError, match="is damaged"):
        sources.load(wiki.vault)


# Fetching


@dataclass
class Site:
    address: str
    answers: dict[str, tuple[int, dict[str, str], bytes]] = field(default_factory=dict)

    def put(self, path: str, data: bytes, code: int = 200, **headers: str) -> str:
        named = {name.replace("_", "-"): value for name, value in headers.items()}
        self.answers[path] = (code, {"Content-Type": "text/html", **named}, data)
        return self.address + path


@pytest.fixture
def site(monkeypatch: pytest.MonkeyPatch) -> Iterator[Site]:
    monkeypatch.setenv("no_proxy", "*")
    monkeypatch.setattr(web, "_ALLOW_PRIVATE", True)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            code, headers, data = found.answers.get(self.path, (404, {}, b""))
            self.send_response(code)
            for name, value in {"Content-Length": str(len(data)), **headers}.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    found = Site(f"http://127.0.0.1:{server.server_port}")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield found
    server.shutdown()
    server.server_close()


def test_a_page_from_the_web(wiki: Wiki, site: Site) -> None:
    page = html("Le café").decode().encode("latin-1")
    url = site.put("/bread/caf%C3%A9.html?x=1", page, Content_Type="text/html; charset=iso-8859-1")
    source = sources.add(wiki, f"{url}#part").source
    assert source.path == "raw/web/127.0.0.1-café.html"
    assert (source.origin, source.charset, source.title) == (url, "iso-8859-1", "Le café")
    assert (wiki.vault.root / source.path).read_bytes() == page


def test_the_name_of_a_page_may_hold_dots(wiki: Wiki, site: Site) -> None:
    pdf = site.put("/pdf/2401.01234", build([(72, 720, 20, "How Long Rye Rests"), *BODY]))
    assert sources.add(wiki, pdf).source.path == "raw/2401.01234.pdf"
    page = site.put("/wiki/St._Louis", html("St. Louis"))
    assert sources.add(wiki, page).source.path == "raw/web/127.0.0.1-St._Louis.html"


def test_a_page_that_changed_is_a_new_version(wiki: Wiki, site: Site) -> None:
    url = site.put("/a", html())
    first = sources.add(wiki, url).source
    with pytest.raises(RefusedError, match="byte for byte"):
        sources.add(wiki, url)
    site.put("/a", html() + b"<!-- made at 12:01 -->")
    with pytest.raises(RefusedError, match="nothing new"):
        sources.add(wiki, url)
    site.put("/a", html(extra="<p>A new last paragraph about cooling the bread.</p>"))
    assert sources.add(wiki, url).source.replaces == first.id


def test_a_page_that_takes_over_the_text_of_another(wiki: Wiki, site: Site) -> None:
    sources.add(wiki, site.put("/a", html("One")))
    second = site.put("/b", html("Two", "<p>And then the oven is opened.</p>"))
    sources.add(wiki, second)
    site.put("/a", html("Two", "<p>And then the oven is opened.</p>") + b"<!-- moved -->")
    with pytest.raises(RefusedError, match=r"in the wiki already, word for word: raw/web/127\.0\.0\.1-b\.html"):
        sources.add(wiki, f"{site.address}/a")


def test_what_a_server_may_send(wiki: Wiki, site: Site) -> None:
    pdf = site.put("/paper", build([(72, 720, 20, "A Paper From the Web"), *BODY]), Content_Type="text/html")
    assert sources.add(wiki, pdf).source.kind == "pdf"
    start = site.put("/", build([(72, 720, 20, "The Paper at the Start"), *BODY]))
    assert sources.add(wiki, start).source.path == "raw/127.0.0.1.pdf"
    notes = site.put("/notes.md", b"# Notes from the web\n", Content_Type="text/plain; charset=utf-8")
    assert sources.add(wiki, notes).source.path == "raw/notes.md"
    packed = site.put("/packed", gzip.compress(html("Packed")), Content_Encoding="gzip")
    assert sources.add(wiki, packed).source.title == "Packed"
    site.put("/moved", b"", 302, Location="/packed2")
    site.put("/packed2", html("Moved here"))
    assert sources.add(wiki, f"{site.address}/moved").source.origin == f"{site.address}/packed2"


def test_what_is_not_fetched(wiki: Wiki, site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(web, "MAX_BYTES", 5000)
    wrong = {
        site.put("/image", b"x", Content_Type="image/png"): "is image/png",
        f"{site.address}/nothing": "error 404",
        site.put("/large", b"x" * 5001): "larger than",
        site.put("/bomb", gzip.compress(b"x" * 5001), Content_Encoding="gzip"): "larger than",
        site.put("/cut", html(), Content_Length="4000"): "cut off|cannot get",
        site.put("/half", gzip.compress(html())[:-20], Content_Encoding="gzip"): "cut off",
        site.put("/file", b"", 302, Location="file:///etc/passwd"): "not allowed",
        site.put("/ftp", b"", 302, Location="ftp://example.com/x"): "only http and https",
        site.put("/lost", b"", 302, Location="http://[::1/x"): "cannot get",
        site.put("/brotli", b"x", Content_Encoding="br"): "did not ask for",
        "http://127.0.0.1/\udce9": "not a web address",
        "http://token@example.com/": "user name or password",
        "file:///etc/passwd": "only http and https",
        "http://user:secret@example.com/": "user name or password",
        "http://": "only http and https",
        "http://[x/": "not a web address",
        "http://127.0.0.1:1/": "cannot get",
    }
    for url, why in wrong.items():
        with pytest.raises(RefusedError, match=why):
            sources.add(wiki, url)
    assert not wiki.vault.sources_ledger.exists()


def test_a_slow_server_is_given_up_on(wiki: Wiki, site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(web, "FETCH_SECONDS", -1)
    with pytest.raises(RefusedError, match="took longer"):
        sources.add(wiki, site.put("/a", html()))


def test_a_clone_without_the_files_still_has_the_list(wiki: Wiki, downloads: Path) -> None:
    sources.add(wiki, put(downloads, "a.md", "# Rye\n"))
    shutil.rmtree(wiki.vault.raw)
    with pytest.raises(RefusedError, match="byte for byte"):
        sources.add(wiki, put(downloads, "b.md", "# Rye\n"))
