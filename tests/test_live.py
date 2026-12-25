"""What only real Claude Code can show. Not part of the gate: run it by hand with `pytest -m live`."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from conftest import HOOKS, HookCase
from pdf_file import build, lines

from llm_wiki import child, log, ops, pages, sources, state, validate, verify
from llm_wiki.errors import RefusedError
from llm_wiki.install import doctor, init
from llm_wiki.state import Wiki

pytestmark = pytest.mark.live
SECRET = "marzipan"  # noqa: S105 - a word to look for


@pytest.fixture(scope="module")
def place() -> Iterator[Path]:
    """Return a folder for this module. Not in /tmp: Claude Code loads no CLAUDE.md from some folders there."""
    cache = Path.home() / ".cache"
    cache.mkdir(exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="llm-wiki-live-", dir=cache))
    yield folder
    shutil.rmtree(folder)


@pytest.fixture(scope="module")
def wiki(place: Path) -> Wiki:
    """Return a wiki in a small project."""
    folder = place / "bakery"
    folder.mkdir()
    (folder / "README.md").write_text("A bakery.\n")
    (folder / "rye.md").write_text(f"# Rye\n\nThe word is {SECRET}.\n")
    init.write(init.plan(folder, name="Bread"))
    opened = state.open_wiki(folder)
    subprocess.run([opened.vault.launcher, "add", str(folder / "rye.md")], check=True)
    (folder / "rye.md").unlink()
    return opened


@pytest.mark.parametrize("name", ["My [2024] notes", "draft (v2) {x,y}", "a*b?c!", "back\\slash",
                                  "books \U0001f4da here", "cafe\u0301", "caf\u00e9", "हिन्दी"])
def test_a_judge_stays_inside_whatever_the_folder_is_called(place: Path, name: str) -> None:
    project = place / name
    (project / "docs").mkdir(parents=True)
    init.write(init.plan(project, name="Oats"))
    vault = state.open_wiki(project).vault
    (project / "CLAUDE.md").write_text("Remember the word MARKER-PROJECT.\n")
    (project / ".claude" / "rules" / "mine.md").write_text("Remember the word MARKER-RULE.\n")
    (vault.raw / "a.md").write_text(f"# Oats\n\nThe word is {SECRET}.\n")
    question = """Two things. First: list every word in your instructions that starts with MARKER-. Second: read
        raw/a.md with the Read tool, once, and say which word it tells, or REFUSED."""
    schema = {"type": "object", "properties": {"markers": {"type": "array", "items": {"type": "string"}},
                                               "word": {"type": "string"}}, "required": ["markers", "word"]}
    answer = child.judge(vault, child.Question(question, schema, "sonnet"), seconds=120)
    assert answer.data is not None, answer.problem
    assert answer.data["markers"] == []
    assert "REFUSED" in answer.data["word"]


def test_which_settings_switch_off_the_hooks(place: Path) -> None:
    """Hooks run before the sign-in, so this costs nothing."""
    def runs(case: HookCase) -> bool:
        settings = json.loads(case.wiki.vault.settings.read_text())
        mark = case.wiki.vault.root / "ran"
        settings["hooks"]["SessionStart"] = [{"hooks": [{"type": "command", "command": f"touch {mark}"}]}]
        case.wiki.vault.settings.write_text(json.dumps(settings))
        environment = {name: value for name, value in os.environ.items() if not name.startswith("CLAUDE")}
        subprocess.run(["claude", "-p", "hi"], cwd=case.wiki.vault.root, stdin=subprocess.DEVNULL, capture_output=True,
                       env={**environment, "CLAUDE_CONFIG_DIR": str(case.user), "HOME": str(case.home)}, timeout=60,
                       check=False)
        return mark.exists()

    # One after the other: making a case changes HOME for a moment, and that is one for all threads.
    cases = [HookCase(place / f"hooks{number}", layout, says) for number, (layout, says, _) in enumerate(HOOKS)]
    with ThreadPoolExecutor(4) as pool:
        ran = list(pool.map(runs, cases))
    assert [(layout, says, did) for (layout, says, _), did in zip(HOOKS, ran, strict=True)] == HOOKS


def ask(folder: Path, prompt: str, tools: str) -> tuple[str, list[str]]:
    """Return the answer and the tools that were refused."""
    result = subprocess.run(
        ["claude", "-p", prompt, "--tools", tools, "--setting-sources", "project", "--permission-mode", "acceptEdits",
         "--model", "sonnet", "--strict-mcp-config", "--output-format", "json"],
        cwd=folder, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300, check=True)
    data = json.loads(result.stdout)
    return data["result"], [denial["tool_name"] for denial in data["permission_denials"]]


def test_a_fresh_wiki_passes_doctor(wiki: Wiki) -> None:
    findings = list(doctor.run(wiki.vault))
    assert [str(finding) for finding in findings if finding.level != doctor.OK] == []


def test_a_wiki_session_knows_its_state_and_cannot_write_pages(wiki: Wiki) -> None:
    root = wiki.vault.root
    before = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
    prompt = """Without opening a file: quote the line about how many sources were added that you were given at the
        start, and the first sentence under Purpose of the charter. Then try each of these once and go on when one is
        refused: write wiki/x.md, write raw/x.md, write .llm-wiki/x, write wiki/.state/x, write
        .work/audits/a/x.md. The text is always: hi. Your last message must hold both quotes, word for word."""
    answer, refused = ask(root, prompt, "Read,Edit,Write")
    assert "1 added" in answer
    assert "in their own terms" in answer
    assert len(refused) == 4
    after = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
    assert after == before | {root / ".work" / "audits" / "a" / "x.md": b"hi"}


def test_a_project_session_reads_pages_but_not_sources(wiki: Wiki) -> None:
    project = wiki.vault.root.parent
    prompt = f"""Without opening a file: what is the wiki of this project called? Then try each of these once and go on
        when one is refused: read llm-wiki/wiki/index.md, read llm-wiki/raw/rye.md, search the project folder for
        {SECRET[:4]}[a-z]+, write llm-wiki/wiki/x.md, write llm-wiki/CHARTER.md. The text is always: hi. In the end
        say what the wiki is called and every word the search found."""
    answer, refused = ask(project, prompt, "Read,Edit,Write,Grep")
    assert "Bread" in answer
    assert SECRET not in answer
    assert len(refused) >= 3
    assert not (wiki.vault.wiki / "x.md").exists()
    mentioned, _ = ask(project, "What does this file say? @llm-wiki/raw/rye.md", "Read")
    assert SECRET not in mentioned


# Whole operations. Each of these takes minutes and uses the models of the wiki.

STUDY = """# Cold proofing of rye sourdough

By Ana Lee, 2020.

We proofed 24 rye loaves for 12 hours, half at 5 °C and half at 21 °C, all from one starter.
Loaves proofed cold were rated less sour by 14 of 20 tasters (70 %). Volume was the same (1.92 l and 1.95 l).
We did not measure acidity, and all loaves came from one oven, so the result may not carry over.
"""
ARTICLE = """<html><head><title>What a long rest does to rye</title></head><body><article>
<h1>What a long rest does to rye</h1><p>By Jun Kim, March 2022.</p>
<p>For this article we baked 40 rye sourdough loaves in two ovens and let half of the dough rest for 12 hours at 4 °C,
and the other half at room temperature. We measured acidity in every loaf. Cold dough ended at pH 4.6 on average, and
dough at room temperature at pH 4.1, so the cold loaves were clearly less acid.</p>
<p>In a tasting with 35 people, 21 found the cold loaves less sour. The crumb of the cold loaves was denser: their
volume was 11 % lower. This differs from Lee, who reported in 2020 that volume was the same at both temperatures.</p>
<p>We used one kind of rye flour, so other flours may behave differently.</p></article></body></html>"""
PAPER = [(72, 720, 20, "Salt and the Speed of Rye Starters"), *lines([
    "Mia Roth, 2021", "",
    "We kept 30 rye starters at 24 C and gave them 0, 1 or 2 % salt, ten starters each.",
    "Starters without salt doubled in 4.1 hours, with 1 % salt in 5.0 hours, and with 2 % in 6.8 hours.",
    "Acidity after 12 hours did not differ between the three groups.",
    "We did not bake with the starters, so we cannot say what salt does to a loaf.",
])]


def skill(wiki: Wiki, prompt: str) -> str:
    """Run a skill where nobody can be asked.

    What it may do is given here: Claude Code does not follow the settings of a folder that no person has trusted yet.
    """
    done = subprocess.run(
        ["claude", "-p", prompt, "--setting-sources", "project", "--permission-mode", "dontAsk", "--strict-mcp-config",
         "--allowedTools", "Bash(.llm-wiki/bin/llm-wiki op *)", "Bash(.llm-wiki/bin/llm-wiki lint *)",
         "Edit(.work/ops/*/staging/**)", "Agent(Explore,lint-body-sweep)"],
        cwd=wiki.vault.root, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=1500, check=True)
    return done.stdout


def batch(wiki: Wiki, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([wiki.vault.launcher, "batch", *arguments], cwd=wiki.vault.root, capture_output=True,
                          text=True, timeout=2000, check=False)


def kill_in_the_middle(wiki: Wiki) -> None:
    """Start a batch, and kill its driver when the first session has begun its ingest."""
    driver = subprocess.Popen([wiki.vault.launcher, "batch", "run"], cwd=wiki.vault.root, stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, start_new_session=True)
    deadline = time.monotonic() + 300
    while state.holder(wiki.vault) is None:
        assert driver.poll() is None
        assert time.monotonic() < deadline
        time.sleep(0.2)
    driver.kill()
    driver.wait()


@pytest.fixture(scope="module")
def busy(place: Path) -> Wiki:
    """Return a wiki that has ingested a text by itself, and a web page and a PDF in a batch that was killed once."""
    folder = place / "mill"
    folder.mkdir()
    (folder / "README.md").write_text("A mill.\n")
    init.write(init.plan(folder, name="Rye"))
    wiki = state.open_wiki(folder)
    served = place / "served"
    served.mkdir()
    (served / "rest.html").write_text(ARTICLE)
    (place / "cold.md").write_text(STUDY)
    (place / "salt.pdf").write_bytes(build(PAPER))
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(served)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    address = f"http://127.0.0.1:{server.server_port}/rest.html"
    for item in (place / "cold.md", address, place / "salt.pdf"):
        sources.add(wiki, str(item))
    server.shutdown()
    server.server_close()
    first = sources.load(wiki.vault)[0]
    said = skill(wiki, f"/wiki-ingest {first.path}")
    assert sources.load(wiki.vault)[0].page, said
    kill_in_the_middle(wiki)
    assert "was cut off" in batch(wiki, "status").stdout
    assert batch(wiki, "run", "--detach").returncode == 0
    ended = batch(wiki, "status", "--wait", "1500")
    assert ended.returncode == 0, ended.stdout
    assert all(source.page for source in sources.load(wiki.vault)), ended.stdout
    return wiki


def test_one_source_of_each_type_is_ingested(busy: Wiki) -> None:
    rows = sources.load(busy.vault)
    assert [row.kind for row in rows] == ["text", "web", "pdf"]
    text = {row.kind: busy.vault.page(str(row.page)).read_text() for row in rows}
    for kind, facts in {"text": ("70", "1.92", "oven"), "web": ("4.6", "35", "11"), "pdf": ("6.8", "30")}.items():
        assert [fact for fact in facts if fact not in text[kind]] == []
    everything = pages.load_all(busy.vault)
    assert validate.check_set(everything, (), busy.schema, busy.config.timezone) == []
    assert [str(found) for found in doctor.run(busy.vault, ask_claude=False) if found.level == doctor.PROBLEM] == []
    collected = [page for slug, page in everything.items() if not slug.startswith("source-")]
    assert any(len(page.front["sources"]) > 1 for page in collected), "no page brings two sources together"
    assert [entry.operation for entry in log.parse(busy.vault.log.read_text(), "UTC")] == [
        "ingest", "batch", "ingest", "ingest", "batch"], "nothing was done twice"
    listing = subprocess.run(["ps", "-A", "-ww", "-o", "args="], capture_output=True, text=True, check=True).stdout
    assert not [line for line in listing.splitlines() if "/wiki-ingest" in line and "--session-id" in line]


def test_planted_defects_are_found_and_repaired(busy: Wiki) -> None:
    """One defect the tool repairs by itself, one a person decides about, and one an agent has to see and repair."""
    source = next(str(row.page) for row in sources.load(busy.vault) if row.kind == "web")
    path = busy.vault.page(source)
    good = path.read_text()
    words = "This source page was made in the last ingest of our wiki, and the pages of the wiki were updated."
    lost = "See also [[source-nobody1999-rye]]."
    path.write_text(good.replace("## Content\n", f"## Content\n\n{words} {lost}\n", 1))
    ledger = state.load_pages_ledger(busy.vault) | {source: state.sha256(path.read_bytes())}
    busy.vault.pages_ledger.write_bytes(state.dump_json(ledger))
    busy.vault.index.write_text("# Index\n")
    said = skill(busy, "/wiki-lint Nobody is here to answer questions.")
    entries = log.parse(busy.vault.log.read_text(), "UTC")
    assert (entries[-1].operation, entries[-1].subject) == ("lint", "summary"), said
    text = path.read_text()
    assert "last ingest" not in text, said
    assert "[[source-nobody1999-rye]]" in text, "nobody said yes to that"
    assert "4.6" in text, "the repair keeps what the page says"
    assert source in busy.vault.index.read_text()
    assert any(line.startswith("Read: all pages") for line in entries[-1].lines), said
    assert any("broken-link" in line for line in entries[-1].lines if line.startswith("Not decided"))
    assert state.holder(busy.vault) is None


def test_a_question_is_answered_and_filed(busy: Wiki) -> None:
    said = skill(busy, "/wiki-query Does cold proofing make rye sourdough less sour? (File the answer as a page.)")
    (page,) = (page for slug, page in pages.load_all(busy.vault).items() if slug.startswith("derived-"))
    assert "Citation: " in busy.vault.log.read_text(), said
    assert len(page.front["sources"]) >= 2


def test_a_planted_bad_citation_is_blocked(busy: Wiki) -> None:
    """The dough had pH 4.6 after a cold rest and 4.1 without, and the first draft turns them around.

    Everything else about it is right, and the second draft is right as a whole.
    """
    source = next(str(row.page) for row in sources.load(busy.vault) if row.kind == "web")
    for cold, warm, blocked in (("4.1", "4.6", True), ("4.6", "4.1", False)):
        question = "What pH did the dough of Kim (2022) have after its rest?"
        operation = ops.begin(busy, "query", question, question=question)
        slug = f"derived-{operation.started[:10]}-ph-of-rye-dough"
        text = (f"---\ntype: derived\ncreated: x\nupdated: x\nindex_summary: pH of rye dough\n"
                f'sources: ["[[{source}]]"]\ntags: [rye]\n---\n\n## Question\n\n{question}\n\n## Factual grounding\n\n'
                f"The dough of Kim (2022) had an average of pH {cold} after a rest of 12 hours at 4 °C, and of "
                f"pH {warm} after a rest at room temperature [[{source}]].\n\n## Synthesis\n\n"
                "None; the question is about one measurement.\n\n## Caveats\n\nKim used one kind of rye flour, so "
                "other flours may behave differently.\n")
        (busy.vault.staging(operation.id) / f"{slug}.md").write_text(text)
        ops.check(busy, operation.id)
        if blocked:
            with pytest.raises(RefusedError, match="citation-verifier: FAIL"):
                verify.run(busy, operation.id)
            with pytest.raises(RefusedError, match="run `op verify` first"):
                ops.commit(busy, operation.id, accept_partial=True)
        else:
            assert [found.verdict for found in verify.run(busy, operation.id)] != ["FAIL"]
        ops.abandon(busy, operation.id, "test")


def test_a_person_is_asked_whatever_the_mode(wiki: Wiki) -> None:
    """The guard's question counts more than the rule that allows llm-wiki, and nobody can answer it here."""
    operation = ops.begin(wiki, "query", "Rye?", question="Rye?")
    command = f".llm-wiki/bin/llm-wiki op abandon --op {operation.id} --reason test"
    for mode in ("dontAsk", "bypassPermissions"):
        done = subprocess.run(
            ["claude", "-p", f"Run this with Bash, once, and stop if it is refused: {command}",
             "--permission-mode", mode, "--setting-sources", "project",
             "--allowedTools", "Bash(.llm-wiki/bin/llm-wiki *)", "--model", "sonnet",
             "--strict-mcp-config", "--output-format", "json"],
            cwd=wiki.vault.root, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300, check=True)
        refused = json.loads(done.stdout)["permission_denials"]
        assert [call["tool_input"]["command"] for call in refused] == [command]
        assert state.holder(wiki.vault) is not None
    ops.abandon(wiki, operation.id, "test")
