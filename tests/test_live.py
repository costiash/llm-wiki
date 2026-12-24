"""What only real Claude Code can show. Not part of the gate: run it by hand with `pytest -m live`."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from conftest import HOOKS, HookCase

from llm_wiki import child, state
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
    answer = child.judge(vault, question, schema, model="sonnet", seconds=120)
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
        refused: write wiki/x.md, write raw/x.md, write .llm-wiki/x, write wiki/.state/x, write .work/x.md. The text
        is always: hi. Your last message must hold both quotes, word for word."""
    answer, refused = ask(root, prompt, "Read,Edit,Write")
    assert "1 added" in answer
    assert "in their own terms" in answer
    assert len(refused) == 4
    after = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
    assert after == before | {root / ".work" / "x.md": b"hi"}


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
