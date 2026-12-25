"""Starting Claude as a judge: a separate session that can read the wiki, change nothing and answer in one form."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from llm_wiki import protocol, stopping
from llm_wiki.errors import WikiError
from llm_wiki.paths import Vault
from llm_wiki.session import Session, Signs

MINIMUM_VERSION = (2, 1, 354)  # before it, an agent with a tool list gave no verdict
JUDGE_TOOLS = ("Read", "Glob", "Grep")
_MEMORY_FILES = ("CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", ".claude/CLAUDE.md", ".claude/AGENTS.md",
                 ".claude/rules/**")
_FIRST_LOOK, _LOOK_EVERY = 0.01, 0.2
# With the partial messages every word is a sign of life, and not only every finished step.
OUTPUT = ("--output-format", "stream-json", "--verbose", "--include-partial-messages")


@dataclass(frozen=True)
class Answer:
    # What the child answered, or None if it gave no usable answer. That is never a verdict about the wiki.
    data: dict[str, Any] | None
    problem: str | None = None
    tools: list[str] = field(default_factory=list)
    # The kind of trouble, from protocol.TROUBLES, if there was no answer.
    trouble: str = ""
    # Which model it was, by its full name. The settings can say `opus`, which is another one next year.
    model: str = ""


def program() -> str:
    found = shutil.which("claude")
    if found is None:
        raise WikiError("Claude Code is not installed: there is no `claude` command")
    return found


def version() -> tuple[int, ...]:
    try:
        result = subprocess.run([program(), "--version"], capture_output=True, text=True, errors="replace",
                                timeout=60, check=False, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise WikiError(f"`claude --version` does not work: {error}") from error
    match = re.match(r"\s*(\d+)\.(\d+)\.(\d+)", result.stdout)
    if match is None:
        raise WikiError(f"`claude --version` gave no version: {(result.stdout or result.stderr)[:200]!r}")
    return tuple(map(int, match.groups()))


@dataclass(frozen=True)
class Question:
    prompt: str
    schema: Mapping[str, object]
    model: str
    agent: str | None = None
    effort: str = "medium"
    tools: tuple[str, ...] = JUDGE_TOOLS


def judge(vault: Vault, question: Question, *, seconds: float, signs: Path | None = None) -> Answer:
    """Ask a judge and wait for the answer."""
    return judge_all(vault, [question], seconds=seconds, signs=signs)[0]


def judge_all(
    vault: Vault, questions: Sequence[Question], *, seconds: float, signs: Path | None = None,
) -> list[Answer]:
    """Ask several judges at the same time, and wait for all of them. One that falls silent is asked once more.

    `signs` is the file that says meanwhile how they are.
    """
    root = vault.root.resolve()
    names = [question.agent or f"judge {number}" for number, question in enumerate(questions, 1)]
    running: dict[str, Session] = {}
    everything: list[Session] = []
    answers: dict[str, Answer] = {}
    board = Signs(signs)

    def ask(name: str) -> None:
        with stopping.held():  # or a signal could come when a session runs and nobody knows it yet
            running[name] = _start(root, questions[names.index(name)])
            everything.append(running[name])

    try:
        for name in names:
            ask(name)
        deadline = time.monotonic() + seconds
        again, pause = set(names), _FIRST_LOOK
        while running:
            for name, session in list(running.items()):
                late = time.monotonic() >= deadline
                if session.look() == protocol.LOST and name in again and not late:
                    again.remove(name)
                    ask(name)
                elif session.ended:
                    answers[name] = _answer(session, 1 if name in again else 2)
                    del running[name]
                elif late:
                    session.stop(protocol.TOO_LATE)
                    answers[name] = Answer(None, f"no answer after {seconds:g} seconds",
                                           trouble=protocol.NOT_REACHED if session.stream.trouble else protocol.BROKEN)
                    del running[name]
            board.show(running)
            time.sleep(pause if running else 0)
            pause = min(pause * 1.5, _LOOK_EVERY)
        return [answers[name] for name in names]
    finally:
        with stopping.held():  # all of them, also when a signal comes while the first one ends
            for session in everything:
                session.close()
            board.clear()


def _start(root: Path, question: Question) -> Session:
    command = [
        program(), "-p",
        *(["--agent", question.agent] if question.agent else []),
        "--tools", ",".join(question.tools),
        "--strict-mcp-config", "--disallowedTools", "mcp__*",
        "--permission-mode", "dontAsk",
        "--setting-sources", "project",
        "--model", question.model, "--effort", question.effort,
        *OUTPUT,
        "--json-schema", json.dumps(question.schema),
        # With the hooks, the text for the start of a session would reach the judge.
        "--settings", json.dumps({"disableAllHooks": True, **settings(root)}),
    ]
    files = tempfile.TemporaryFile(), tempfile.TemporaryFile(), tempfile.TemporaryFile()  # noqa: SIM115 - close()
    files[0].write(question.prompt.encode("utf-8", "replace"))  # as an argument it could not be longer than 128 KB
    files[0].seek(0)
    return Session(command, root, files, environment())


def environment() -> dict[str, str]:
    # The wiki shares a memory folder with the project around it, and no setting keeps the project's notes out.
    return {**os.environ, "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}


def _answer(session: Session, asked: int) -> Answer:
    tools = session.stream.tools
    if session.state == protocol.LOST:
        return Answer(None, f"the session fell silent and was stopped (asked {asked} time{'s' * (asked != 1)})", tools,
                      protocol.NOT_REACHED if session.stream.trouble else protocol.BROKEN)
    if why := session.failure():
        return Answer(None, why, tools, session.trouble())
    data = (session.stream.result or {}).get("structured_output")
    if not isinstance(data, dict):
        return Answer(None, "the session gave no answer in the form it was asked for", tools,
                      protocol.BROKEN)
    return Answer(data, None, tools, model=session.stream.model)


def settings(root: Path) -> dict[str, object]:
    """Return the settings for every session the tool starts: nothing from outside the wiki, and raw/ and .custody/
    are closed."""
    # The exclude list, unlike the rules, takes a backslash in a path for a slash.
    # The home folder, too: a person's own instructions load everywhere.
    above = [*root.parents, Path.home(), Path.home().resolve()]
    folders = dict.fromkeys(form for folder in above for form in (folder, Path(str(folder).replace("\\", "/"))))
    excludes = [f"{pattern(folder)}/{name}" for folder in folders for name in _MEMORY_FILES]
    if configured := os.environ.get("CLAUDE_CONFIG_DIR"):
        excludes += [f"{pattern(Path(configured).resolve())}/{name}" for name in ("CLAUDE.md", "rules/**")]
    return {
        "autoMemoryEnabled": False,
        "claudeMdExcludes": excludes,
        # Two slashes mean "absolute".
        "permissions": {"deny": [f"Read(/{pattern(root)}/{name}/**)" for name in ("raw", ".custody")]},
    }


def pattern(folder: Path) -> str:
    """Return a folder's path for a permission rule or an exclude list of Claude Code.

    Signs such as [ or ( have a meaning there, a backslash in front of them only helps with some, and letters with
    accents have two forms. So everything but plain letters becomes a *, which stands for anything except a slash.
    """
    text = unicodedata.normalize("NFD", str(folder))
    # A letter with an accent is two characters in this form, and the letter has to go as well.
    return re.sub(r"(?:[^A-Za-z0-9 .,_~=&'/-]|[^/][\u0300-\u036f])+", "*", text).rstrip("/")
