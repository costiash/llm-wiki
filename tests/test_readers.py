"""The readers, with the real `lit` and `trafilatura` programs. A missing program fails these tests; see docs."""

from __future__ import annotations

import json
import shutil
import sys
import time
import zlib
from pathlib import Path

import pytest
from pdf_file import BODY, Line, build, lines

from llm_wiki import readers
from llm_wiki.readers import Document, MissingToolError, Origin, UnreadableError, pdf, web

SCAN = (Path(__file__).parent / "samples" / "scan.pdf").read_bytes()
SENTENCE = "Rye bread needs a long rest before anybody cuts it, and most bakers wait a full day. "


def read(name: str, data: bytes | str, **details: str | int | None) -> Document:
    data = data.encode() if isinstance(data, str) else data
    return readers.read(readers.kind_of(name), data, Origin(name, **details))  # type: ignore[arg-type]


def html(body: str = "", head: str = "", title: str = "Rye bread | Bakers") -> str:
    return (f"<html><head><title>{title}</title>{head}</head><body><article><h1>Rye bread</h1><p>{SENTENCE * 8}</p>"
            f"{body}</article></body></html>")


# Text


@pytest.mark.parametrize(("text", "title"), [
    ("---\ntitle: From the top\n---\n# Not this\n", "From the top"),
    ("---\ntitle: [broken\n---\n# This one #\n", "This one"),
    ("intro\n\n```\n# not this\n```\n\n## nor this\n\n# This one\n", "This one"),
    ("\ufeff# With a mark\r\ntext\r\n", "With a mark"),
    ("no heading here", "my rye notes"),
    ("#hashtag is no heading", "my rye notes"),
    ("---\ntitle: 1984\n---\n# Not this\n", "1984"),
    ("---\ndate: 2024-13-45\ntitle: 2024-01-01\n---\n", "2024-01-01"),
    ("---\ntitle: ~\n---\n# This one\n", "This one"),
    (f"# {'long ' * 500}", f"{'long ' * 59}long…"),
])
def test_the_title_of_a_text(text: str, title: str) -> None:
    document = read("my_rye-notes.MD", text)
    assert document.title == title
    assert document.key_hint == "myryenotes"
    assert "\r" not in document.text


@pytest.mark.parametrize(("data", "why"), [
    (b"", "empty"), (b" \n\n", "empty"), ("né".encode("latin-1"), "not UTF-8"), (b"a\0b", "not a text file"),
])
def test_a_text_nobody_can_read(data: bytes, why: str) -> None:
    with pytest.raises(UnreadableError, match=why):
        read("a.txt", data)


@pytest.mark.parametrize("name", ["a.docx", "a", ".pdf", "a.pdf.zip"])
def test_other_files_are_refused(name: str) -> None:
    with pytest.raises(UnreadableError, match="sources are PDF"):
        readers.kind_of(name)


# PDF


def titled(*title: Line, more: list[Line] | None = None) -> bytes:
    return build([*title, *BODY], more or lines(["Second page."]))


def test_a_pdf() -> None:
    document = read("x.pdf", titled((72, 720, 20, "A Study of Rye Bread"), (72, 696, 20, "and Its Long Rest"),
                                    (72, 670, 12, "Ann Writer")))
    assert document.title == "A Study of Rye Bread and Its Long Rest"
    assert document.page_count == 2
    assert document.text.startswith("[page 1]\nA Study of Rye Bread")
    assert "\n\n[page 2]\nSecond page." in document.text
    assert document.warnings == []


@pytest.mark.parametrize(("first", "second", "title"), [
    ([(72, 750, 24, "Journal of Baking Studies"), (72, 700, 18, "How Long Rye Rests")], None, "How Long Rye Rests"),
    ([(72, 750, 24, "The Weekly Baker Magazine"), (72, 700, 18, "How Long Rye Rests")],
     lines(["The Weekly Baker Magazine", "x"]), "How Long Rye Rests"),
    ([(72, 750, 24, "arXiv:2401.01234v2 [cs.BK] 3 Jan"), (72, 700, 18, "How Long Rye Rests")], None,
     "How Long Rye Rests"),
    ([(72, 750, 24, "Downloaded from the bakers library"), (72, 700, 18, "How Long Rye Rests")], None,
     "How Long Rye Rests"),
    ([(72, 750, 30, "CRUST"), (72, 700, 18, "How Long Rye Rests")], None, "How Long Rye Rests"),
    ([(72, 700, 18, "Why Rye Rests So Long"), (60, 660, 40, "R")], None, "Why Rye Rests So Long"),
    ([(72, 700, 18, "Sourdough")], None, "Sourdough"),
    ([(72, 100, 30, "Call us about our big ovens")], None, "my paper"),
    ([(72, 700, 10, "Nothing here is larger than the rest")], None, "my paper"),
])
def test_the_title_of_a_pdf(first: list[Line], second: list[Line] | None, title: str) -> None:
    assert read("my_paper.pdf", titled(*first, more=second)).title == title


def test_no_page_is_dropped_from_a_long_book() -> None:
    document = read("book.pdf", build(*[lines([f"This is page number {n} of a long book."]) for n in range(1, 1101)]))
    assert document.page_count == 1100
    assert document.text.endswith("[page 1100]\nThis is page number 1100 of a long book.")


def test_a_scan_is_recognised() -> None:
    document = read("old_book.pdf", SCAN)
    assert "Forty loaves were baked" in document.text
    assert "came from text recognition" in document.warnings[0]


def facts(*reasons: str, picture: bool = False, scan: bool = False, garbled: bool = False) -> dict[str, object]:
    return {"needs_ocr": bool(reasons), "reasons": list(reasons), "has_substantial_images": picture,
            "full_page_image": scan, "is_garbled": garbled}


@pytest.mark.parametrize(("text", "complexity", "recognised", "shown"), [
    ("", facts("no-text", scan=True), "all the words", "all the words"),
    ("Stamp", facts("embedded-images", scan=True), "Stamp and all the words", "Stamp and all the words"),
    ("A good page", facts("embedded-images", picture=True), None, "A good page"),
    ("A good scan", facts(scan=True), None, "A good scan"),
    ("", facts("no-text", picture=True), "in two strips", "in two strips"),
    ("", facts("no-text"), "drawn letters", "drawn letters"),
    ("Größe", facts("invisible-text-layer", scan=True, picture=True), None, "Größe"),
    ("", facts("no-text", "invisible-text-layer", scan=True), "all the words", "all the words"),
    ("Two words", facts("embedded-images", scan=True), "Two   wor", "Two words"),
    ("Figure 1. Bread", facts("sparse-text", picture=True), "Figure 1. Bread is sold", "Figure 1. Bread is sold"),
    ("Figure 1. Bread", facts("sparse-text", picture=True), "Figur", "Figure 1. Bread"),
    ("The end", facts("sparse-text"), None, "The end"),
    ("Header", facts("vector-text"), "Header and outlined words", "Header and outlined words"),
    ("7KH RYHQ LV", facts("no-text", "garbled", garbled=True), "The oven", "The oven"),
])
def test_which_pages_go_through_recognition(
    monkeypatch: pytest.MonkeyPatch, text: str, complexity: dict[str, object], recognised: str | None, shown: str,
) -> None:
    asked = []

    def fake_parse(_: Path, __: int, *options: str) -> list[dict[str, object]]:
        asked.append(options)
        if "--target-pages" in options:
            return [{"page": 2, "text": recognised, "text_items": []}]
        return [{"page": 1, "text": "good text", "text_items": [], "complexity": facts()},
                {"page": 2, "text": text, "text_items": [], "complexity": complexity}]

    monkeypatch.setattr(pdf, "_parse", fake_parse)
    document = pdf.read(b"", Origin("x.pdf"))
    assert document.text == f"[page 1]\ngood text\n\n[page 2]\n{shown}"
    assert len(asked) == (1 if recognised is None else 2)
    if recognised is not None:
        assert asked[1] == ("--num-workers", "2", "--ocr-backend", "tesseract", "--target-pages", "2")
        used = "page 2 came from text recognition, which reads English; check numbers and names"
        assert document.warnings == ([used] if shown == recognised else []), "only what was used is announced"


def test_letters_without_a_meaning_get_a_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    page = {"page": 1, "text": "7KH", "text_items": [], "complexity": facts("garbled", garbled=True)}
    monkeypatch.setattr(pdf, "_parse", lambda *options: [
        {**page, "text": ""} if "--target-pages" in options else page])
    assert "page 1 make no sense" in pdf.read(b"", Origin("x.pdf")).warnings[0]


@pytest.mark.parametrize("what", ["scan", "garbled"])
def test_a_stamp_or_nonsense_is_no_title(monkeypatch: pytest.MonkeyPatch, what: str) -> None:
    items = [{"text": text, "x": 72, "y": y, "font_size": size, "font_height": size}
             for text, y, size in [("Property of the town library", 50, 20),
                                   *(("body text", 100 + n, 9) for n in range(90))]]
    page = {"page": 1, "text": "x", "text_items": items, "height": 792}
    for complexity, title in ((facts(), "Property of the town library"), (facts("no-text", **{what: True}), "x")):
        monkeypatch.setattr(pdf, "_parse", lambda *_, found=complexity: [{**page, "complexity": found}])
        assert pdf.read(b"", Origin("x.pdf")).title == title


def test_an_older_lit_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pdf, "_parse", lambda *_: [{"page": 1, "text": "x", "text_items": []}])
    with pytest.raises(UnreadableError, match=r"needs lit 2\.26"):
        pdf.read(b"", Origin("x.pdf"))


def test_a_damaged_part_gets_a_warning() -> None:
    packed = zlib.compress(b"BT /F1 10 Tf 72 700 Td (Rye) Tj ET\n" * 50)
    whole = b"%%PDF-1.4\n4 0 obj\n<< /Length %d /Filter /FlateDecode >>\nstream\n%s\nendstream" % (len(packed), packed)
    middle = whole.index(packed) + len(packed) // 2
    assert not pdf._is_damaged(whole)  # noqa: SLF001
    assert pdf._is_damaged(whole[:middle] + b"\xff" * 12 + whole[middle + 12:])  # noqa: SLF001
    assert pdf._is_damaged(whole.replace(packed, packed[:middle // 2]))  # noqa: SLF001
    broken = whole[:middle] + b"\xff" * 12 + whole[middle + 12:]
    assert pdf._is_damaged(whole + broken)  # noqa: SLF001 - the first part is whole, the second is not
    assert not pdf._is_damaged(broken + b"/Encrypt")  # noqa: SLF001 - everything in it looks broken
    assert pdf._is_damaged(broken.replace(b"/FlateDecode", b"[ /FlateDecode ] /DecodeParms << /Columns 5 >>"))  # noqa: SLF001
    assert pdf._is_damaged(whole.replace(b"endstream", b""))  # noqa: SLF001
    page = titled((72, 700, 18, "How Long Rye Rests"))
    assert read("x.pdf", page + whole[:middle] + b"\nendstream\n").warnings == [
        "a part of this file is damaged, so some of its text may be missing"]


def test_good_pages_survive_when_recognition_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    real = pdf._parse  # noqa: SLF001

    def fail(file: Path, seconds: int, *options: str) -> list[dict[str, object]]:
        if "--target-pages" in options:
            raise UnreadableError("no internet")
        found = real(file, seconds, *options)
        found[-1]["complexity"] = facts("no-text", scan=True)
        return found

    monkeypatch.setattr(pdf, "_parse", fail)
    document = read("x.pdf", titled((72, 700, 18, "How Long Rye Rests")))
    assert "How Long Rye Rests" in document.text
    assert "page 2 could not be read" in document.warnings[0]
    with pytest.raises(UnreadableError, match=r"has no text .* save the text as a Markdown file.*; page 1 could not"):
        read("x.pdf", SCAN)


@pytest.mark.parametrize(("data", "why"), [
    (b"", "not a PDF"), (b"<html>", "not a PDF"), (build(BODY)[:400], "not a PDF"), (build([]), "no text"),
])
def test_a_pdf_nobody_can_read(data: bytes, why: str) -> None:
    with pytest.raises(UnreadableError, match=why):
        read("x.pdf", data)


def test_an_empty_page_is_reported() -> None:
    assert read("x.pdf", build(BODY, [])).warnings == [
        "no text on page 2: empty, a picture without words, or damaged"]


# Web


def test_a_web_page() -> None:
    page = html("<h2>Oven</h2><p>Hot. &copy; 2019 by the bakers of the town.</p>",
                '<meta property="article:published_time" content="2021-05-04">')
    document = read("x.html", page, url="https://www.example.co.uk/rye", year=2026)
    assert document.title == "Rye bread"
    assert document.key_hint == "example2021"
    assert "\n## Oven\n" in document.text
    assert document.warnings == []


def test_a_year_in_the_text_is_not_the_date() -> None:
    page = html("<p>Published 12 March 1998 in a town of bakers.</p><footer>&copy; 2019</footer>")
    assert read("x.html", page, url="https://rye.example/", year=2026).key_hint == "rye2026"


@pytest.mark.parametrize(("charset", "server", "claims"), [
    ("utf-8", None, None), ("utf-8", None, "latin-1"), ("latin-1", None, None), ("latin-1", "latin-1", "utf-8"),
    ("latin-1", None, "utf-8"), ("utf-16", None, None), ("cp1251", None, "windows-1251"),
    ("shift_jis", None, "shift_jis"), ("latin-1", "no-such-charset", "latin-1"),
    ("latin-1", "ut\0f", "latin-1"), ("utf-16-le", None, None), ("utf-16-be", None, "utf-8"),
    ("iso2022_jp", None, "iso-2022-jp"), ("cp932", None, "shift_jis"), ("cp949", None, "euc-kr"),
    ("gb18030", None, "gb2312"), ("cp1252", None, "iso-8859-1"), ("cp1252", "ISO-8859-1", None),
    ("cp1254", None, "iso-8859-9"), ("cp1252", None, "us-ascii"), ("cp874", None, "tis-620"),
    ("cp874", None, "iso-8859-11"), ("big5hkscs", None, "big5"), ("latin-1", "hex", "latin-1"),
    ("latin-1", "rot13", "latin-1"), ("latin-1", "idna", "latin-1"), ("latin-1", "unicode_escape", "latin-1"),
])
def test_letters_survive(charset: str, server: str | None, claims: str | None) -> None:
    words = {"cp1251": "Хлеб из ржаной муки долго отдыхает. ", "shift_jis": "ライ麦パンは長く休ませる。",
             "iso2022_jp": "ライ麦パンは長く休ませる。", "cp932": "①髙島屋のライ麦パン。",
             "cp949": "똠방각하의 호밀빵. ",
             "cp874": "ขนมปังไรย์ \u201cดี\u201d ", "big5hkscs": "黑麥麵包很好吃粉嘅。",
             "gb18030": "朱镕基吃黑麦面包。", "cp1252": "\u201cCafé\u201d \u2013 it\u2019s 20 €, crème brûlée… ",
             "cp1254": "\u201cEkmek\u201d \u2013 ağ\u0131r, şekerli… "}.get(
        charset, "Café and crème brûlée are easy to spell wrong. ")
    page = f"<html><head>{f'<meta charset={claims}>' if claims else ''}</head><body><article>" + "".join(
        f"<p>{words * 5}</p>" for _ in range(4)) + "</article></body></html>"
    document = read("x.html", page.encode(charset), charset=server)
    assert words.strip() in document.text
    doubts = [warning for warning in document.warnings if "letters" in warning or "damaged" in warning]
    assert bool(doubts) == (charset == "latin-1" and server != "latin-1" and claims != "latin-1")


@pytest.mark.parametrize("server", [None, "utf-8"])
def test_one_bad_byte_is_one_bad_letter(server: str | None) -> None:
    page = html("<p>One bad letter: caf\0.</p><p>\u201cCrème\u201d \u2013 brûlée</p>", "<meta charset=utf-8>").encode()
    document = read("x.html", page.replace(b"\0", b"\xe9"), charset=server)
    assert "\u201cCrème\u201d \u2013 brûlée" in document.text
    assert document.warnings == ["characters of this page that are damaged, and shown as \ufffd: 1"]


def test_a_server_that_names_no_charset() -> None:
    page = html(r"<p>Café \n and C:\new are only text.</p>").encode()
    assert r"Café \n and C:\new are only text." in read("x.html", page, charset="unicode_escape").text


def test_a_bad_letter_in_another_charset() -> None:
    page = html("<p>호밀빵은 오래 쉬어야 한다. \0</p>", f"<!--{'x' * 1000}--><meta charset=euc-kr>").encode("cp949")
    document = read("x.html", page.replace(b"\0", b"\xff"))
    assert "호밀빵은 오래 쉬어야 한다." in document.text
    assert document.warnings == ["characters of this page that are damaged, and shown as \ufffd: 1"]


def test_a_page_that_names_the_wrong_charset() -> None:
    page = html("<p>Café, crème, brûlée, pâte</p>", "<meta charset=utf-8>").encode("latin-1")
    document = read("x.html", page)
    assert "Café, crème, brûlée, pâte" in document.text
    assert "says that its letters are UTF-8, and they are not" in document.warnings[0]


@pytest.mark.parametrize("tag", ["div", "center", "span", "dl><dd", "ul><li", "table><tr><td", "header"])
def test_a_page_nested_too_deeply_gets_a_warning(tag: str) -> None:
    deep = "".join(f"<{tag}><p>{SENTENCE}{n}</p>" for n in range(400))
    document = read("x.html", html(f"{deep}<p>The end of the page.</p>"))
    assert "The end of the page." not in document.text, "if this fails, the warning is not needed any more"
    assert "its end may be missing" in document.warnings[0]


@pytest.mark.parametrize("end", ["</body></html>", "</HTML >", "</body></html><html><body>"])
def test_text_after_an_early_end_tag_is_kept(end: str) -> None:
    text = read("x.html", html(f"<p>{SENTENCE}</p>{end}<p>And then the oven is opened.</p>")).text
    assert "And then the oven is opened." in text


@pytest.mark.parametrize(("body", "deep"), [
    ("<div>" * 210, True), ("<div>" * 150, False), ("</div>" * 300 + "<div>" * 210, True),
    ("<div><p>x</div>" * 400, False), ("<li>x" * 400 + "<p>x" * 400 + "<br><img>" * 400, False),
    ("<table>" + "<tr><td>x<td>y" * 400, False), ("<dl>" + "<dt>x<dd><p>y" * 400, False),
    (f"<!--{'<div>' * 300}-->", False),
    (f"<script>{'<div>' * 300}</script>", False), (f"<STYLE>{'<div>' * 300}</Style >", False),
    ("<svg>" + "<circle r='1'/>" * 400 + "</svg>" + "<div/>" * 400, False), ("<div class='a" * 400, False),
    ("<b><div>x</b></div>" * 400, True), ("<div title='" + "<b>x " * 300 + "'>x</div>", False),
    ("<p title=\"it's <b>\">x</p>" * 400, False),
    ("<a href=x'y>x</a>" + "<div>" * 210, True),
    ("<b><div>x</b>" * 210, True),
    ("<b><i>x</b></i>" * 400, False),
    ("<table>" + "<b><tr><td>x</b>" * 210, True), ("<div></body></html><html><body>" * 210, True),
    ("<div><body></div>" * 400, False), ("<html><body>" * 210, False),
    ("</script>" + "<div>" * 210 + "<script></script>", True), ("<div><p title='x>y</div>" + "<b>" * 210, False),
    ("<!-->" + "<div>" * 210, True), ("<template>" + "<div>" * 210 + "</template>", True),
    ("<table><tr><td></table>" * 400, False), ("<td><b></table></td>" * 400, False),
    ("<script>" + "<div>" * 300, False), ("<script></script>" + "<div>" * 210, True),
])
def test_how_deep_a_page_is(body: str, deep: bool) -> None:  # noqa: FBT001 - the expected answer
    assert web._is_too_deep(html(body).encode()) == deep  # noqa: SLF001


@pytest.mark.parametrize("part", [b"<script>", b"<!--", b"<style>", b"<", b"<div></div>", b"<" + b"a" * 1000])
def test_no_page_takes_long(part: bytes) -> None:
    start = time.process_time()
    web._is_too_deep(part * (2_000_000 // len(part)))  # noqa: SLF001
    pdf._is_damaged(b"/Filter /FlateDecode " * 10_000)  # noqa: SLF001
    pdf._is_damaged((b"<</Filter /FlateDecode>>stream\n" + zlib.compress(b"")) * 100_000 + b"endstream")  # noqa: SLF001
    assert time.process_time() - start < 10, "with time growing by the square this takes many minutes"


def test_comments_of_readers_stay_out() -> None:
    page = html("<div class=comments id=comments><h2>Comments</h2><p>First! I never bake.</p></div>")
    assert "First!" not in read("x.html", page).text


def test_a_large_page_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(web, "MAX_BYTES", 500)
    with pytest.raises(UnreadableError, match="larger than"):
        read("x.html", html())


def test_letters_that_had_to_be_guessed_come_with_a_warning() -> None:
    for text, charset in (("из ржаной муки пекут хлеб. ", "cp1251"), ("Café and crème brûlée. ", "latin-1")):
        page = f"<html><body><article><p>{text * 20}</p></article></body></html>"
        document = read("x.html", page.encode(charset))
        assert text.strip() in document.text
        assert "does not say how its letters are stored" in document.warnings[0]


@pytest.mark.parametrize("page", [
    "", "<html><body><div id=app></div><script>go()</script></body></html>", "%PDF-1.4 x",
])
def test_a_page_without_an_article(page: str) -> None:
    with pytest.raises(UnreadableError, match="no article in this page"):
        read("x.html", page)


def test_a_login_page_gets_a_warning() -> None:
    for text in ("Sign in", "Please accept our cookies before you read about the bread. " * 5):
        warnings = read("x.html", f"<html><body><main><p>{text}</p></main></body></html>").warnings
        assert f"only {len(text.strip())} characters of text" in warnings[0]


@pytest.mark.parametrize(("url", "site"), [
    ("https://www.example.com/a", "example"), ("http://blog.example.co.uk", "example"),
    ("https://de.example.org", "example"),
    ("http://localhost:8000/x", "localhost"), ("http://127.0.0.1/", "127001"), ("https://bäcker.example", "backer"),
])
def test_the_name_of_a_site(url: str, site: str) -> None:
    assert web.site_key(url) == site


@pytest.mark.parametrize(("url", "clean"), [
    ("https://bäcker.example/a b?q=ü#x", "https://xn--bcker-gra.example/a%20b?q=%C3%BC"),
    ("HTTP://Example.com:8080", "http://example.com:8080/"),
])
def test_the_address_of_a_page(url: str, clean: str) -> None:
    assert web.clean_url(url) == clean


# The programs


def test_a_missing_program_is_said_with_the_way_to_get_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "/nonexistent")
    with pytest.raises(MissingToolError, match="Install it with: npm install"):
        read("x.pdf", build(BODY))
    with pytest.raises(MissingToolError, match="Install it with: uv tool"):
        read("x.html", html())
    assert read("x.md", "# Fine").title == "Fine"
    assert [readers.tool_problem(tool) for tool in readers.TOOLS] == ["not installed"] * 2


def test_the_programs_here_are_the_right_ones() -> None:
    assert [readers.tool_problem(tool) for tool in readers.TOOLS] == [None, None]


@pytest.mark.parametrize(("code", "why"), [
    ("print('1.9.0')", "version 1.9.0"), ("print('2.21.5')", "version 2.21.5"), ("print('3.0.0')", "version 3.0.0"),
    ("import os; os.write(1, b'\\xff\\xfe')", "does not start"),
    ("import sys; sys.exit('no node')", "does not start: no node"),
])
def test_a_program_of_the_wrong_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: str, why: str) -> None:
    fake(tmp_path, monkeypatch, "lit", code)
    assert why in str(readers.tool_problem(readers.TOOLS[0]))


@pytest.mark.parametrize("answer", ["", "{}", '{"pages": [{"page": 1}]}', json.dumps(
    {"pages": [{"page": 1, "text": "x", "textItems": []}]})])
def test_an_answer_in_another_form_is_an_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: str) -> None:
    fake(tmp_path, monkeypatch, "lit", f"import sys; open(sys.argv[sys.argv.index('-o') + 1], 'w').write({answer!r})")
    with pytest.raises(UnreadableError, match=r"needs lit 2\.x"):
        read("x.pdf", b"x")


def test_a_protected_pdf_says_what_to_do(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake(tmp_path, monkeypatch, "lit", "import sys; sys.exit('Error: password required')")
    with pytest.raises(UnreadableError, match="save a copy without one"):
        read("x.pdf", b"x")


def test_a_program_that_hangs_is_stopped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake(tmp_path, monkeypatch, "lit", "import time; time.sleep(60)")
    with pytest.raises(UnreadableError, match="not done after 1 seconds"):
        readers.run_tool(["lit"], 1)


def fake(folder: Path, monkeypatch: pytest.MonkeyPatch, name: str, code: str) -> None:
    program = folder / "bin" / name
    program.parent.mkdir()
    program.write_text(f"#!{sys.executable}\n{code}\n")
    program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{program.parent}:{Path(str(shutil.which('ps'))).parent}")
