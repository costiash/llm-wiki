"""Starting Claude as a judge: a separate session that can read the wiki, change nothing and answer in one form."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from llm_wiki import stopping
from llm_wiki.errors import WikiError
from llm_wiki.paths import Vault

MINIMUM_VERSION = (2, 1, 354)  # before it, an agent with a tool list gave no verdict
JUDGE_TOOLS = ("Read", "Glob", "Grep")
_MEMORY_FILES = ("CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", ".claude/CLAUDE.md", ".claude/AGENTS.md",
                 ".claude/rules/**")
_TERM_SECONDS = 10
_KILL_SECONDS = 5


@dataclass(frozen=True)
class Answer:
    # What the child answered, or None if it gave no usable answer. That is never a verdict about the wiki.
    data: dict[str, Any] | None
    problem: str | None = None
    tools: list[str] = field(default_factory=list)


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


def judge(vault: Vault, question: Question, *, seconds: float) -> Answer:
    """Ask a judge and wait for the answer."""
    return judge_all(vault, [question], seconds=seconds)[0]


def judge_all(vault: Vault, questions: Sequence[Question], *, seconds: float) -> list[Answer]:
    """Ask several judges at the same time, and wait for all of them."""
    root = vault.root.resolve()
    sessions: list[_Session] = []
    try:
        for question in questions:
            with stopping.held():  # or a signal could come when a session runs and nobody knows it yet
                sessions.append(_Session(root, question))
        deadline = time.monotonic() + seconds
        return [session.answer(deadline, seconds) for session in sessions]
    finally:
        with stopping.held():  # all of them, also when a signal comes while the first one ends
            for session in sessions:
                session.close()


class _Session:
    """One running judge. Its output goes into files: a leftover process holding a pipe would keep us waiting."""

    def __init__(self, root: Path, question: Question) -> None:
        command = [
            program(), "-p",
            *(["--agent", question.agent] if question.agent else []),
            "--tools", ",".join(JUDGE_TOOLS),
            "--strict-mcp-config", "--disallowedTools", "mcp__*",
            "--permission-mode", "dontAsk",
            "--setting-sources", "project",
            "--model", question.model, "--effort", "medium",
            "--output-format", "stream-json", "--verbose",
            "--json-schema", json.dumps(question.schema),
            "--settings", json.dumps(_settings(root)),
        ]
        # The wiki shares a memory folder with the project around it, and no setting keeps the project's notes out.
        environment = {**os.environ, "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
        self._files = [tempfile.TemporaryFile() for _ in range(3)]  # noqa: SIM115 - closed in close()
        prompt, out, err = self._files
        prompt.write(question.prompt.encode("utf-8", "replace"))  # as an argument it could not be longer than 128 KB
        prompt.seek(0)
        # In a session of its own: a Ctrl-C or a `timeout` reaches only us, and then close() ends it in good order.
        self._process = subprocess.Popen(command, cwd=root, env=environment, stdin=prompt, stdout=out, stderr=err,
                                         start_new_session=True)

    def answer(self, deadline: float, seconds: float) -> Answer:
        try:
            self._process.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            with stopping.held():
                stop(self._process)
            return Answer(None, f"no answer after {seconds:g} seconds")
        texts = []
        for file in self._files[1:]:
            file.seek(0)
            texts.append(file.read().decode("utf-8", "replace"))
        return _read(texts[0], texts[1], self._process.returncode)

    def close(self) -> None:
        if self._process.poll() is None:
            stop(self._process)
        for file in self._files:
            file.close()


def _settings(root: Path) -> dict[str, object]:
    # The exclude list, unlike the rules, takes a backslash in a path for a slash.
    folders = dict.fromkeys(form for folder in root.parents for form in (folder, Path(str(folder).replace("\\", "/"))))
    excludes = [f"{pattern(folder)}/{name}" for folder in folders for name in _MEMORY_FILES]
    if configured := os.environ.get("CLAUDE_CONFIG_DIR"):
        excludes += [f"{pattern(Path(configured).resolve())}/{name}" for name in ("CLAUDE.md", "rules/**")]
    return {
        "disableAllHooks": True,  # the session start text would reach the judge
        "autoMemoryEnabled": False,
        "claudeMdExcludes": excludes,
        "permissions": {"deny": [f"Read(/{pattern(root)}/raw/**)"]},  # two slashes mean "absolute"
    }


def pattern(folder: Path) -> str:
    """Return a folder's path for a permission rule or an exclude list of Claude Code.

    Signs such as [ or ( have a meaning there, a backslash in front of them only helps with some, and letters with
    accents have two forms. So everything but plain letters becomes a *, which stands for anything except a slash.
    """
    text = unicodedata.normalize("NFD", str(folder))
    # A letter with an accent is two characters in this form, and the letter has to go as well.
    return re.sub(r"(?:[^A-Za-z0-9 .,_~=&'/-]|[^/][\u0300-\u036f])+", "*", text).rstrip("/")


def _read(out: str, err: str, code: int) -> Answer:
    tools: list[str] = []
    result: dict[str, Any] | None = None
    for line in out.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "system" and event.get("subtype") == "init":
            named = event.get("tools")
            tools = [str(tool) for tool in named] if isinstance(named, list) else []
        if event.get("type") == "result":
            result = event
    if result is None:
        last = (err.strip() or out.strip() or "it said nothing").splitlines()[-1]
        return Answer(None, f"the session ended without a result (exit code {code}): {last[:300]}", tools)
    if code or result.get("is_error") is not False or result.get("subtype") != "success":
        reason = result.get("result") or result.get("errors") or result.get("subtype")
        return Answer(None, f"the session failed (exit code {code}): {str(reason)[:300]}", tools)
    data = result.get("structured_output")
    if not isinstance(data, dict):
        return Answer(None, "the session gave no answer in the form it was asked for", tools)
    return Answer(data, None, tools)


def stop(process: subprocess.Popen[bytes]) -> None:
    """Stop a Claude session and everything it started.

    Its commands run in process groups of their own, so they are listed before anything is stopped. Claude stops
    them itself when it is asked to end; what is left after that is killed.
    """
    family = _family(process.pid)
    process.terminate()
    deadline = time.monotonic() + _TERM_SECONDS
    while time.monotonic() < deadline and (process.poll() is None or any(map(_alive, family))):
        time.sleep(0.1)
    for pid in family:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid, signal.SIGKILL)
    if process.poll() is None:
        process.kill()
    process.wait()
    # A killed process is gone a moment later, not at once.
    deadline = time.monotonic() + _KILL_SECONDS
    while time.monotonic() < deadline and any(map(_alive, family)):
        time.sleep(0.05)


def _family(root: int) -> list[int]:
    """Return every process below this one."""
    try:
        listing = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True, check=False).stdout
    except OSError:
        return []  # small systems have no ps; Claude still stops its own commands when it is asked to end
    children: dict[int, list[int]] = {}
    for line in listing.splitlines():
        pid, parent = map(int, line.split())
        children.setdefault(parent, []).append(pid)
    found, todo = [], [root]
    while todo:
        below = children.get(todo.pop(), [])
        found += below
        todo += below
    return found


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True
