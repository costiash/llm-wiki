"""A running Claude session: its output, its state, and whether it still lives."""

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import subprocess
import time
import uuid
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from functools import partial
from pathlib import Path
from typing import IO, Any

from llm_wiki import liveness, protocol, stopping
from llm_wiki.protocol import SESSION

_TERM_SECONDS = 10
_KILL_SECONDS = 5
_REST_SECONDS = 1
_SIGNS_EVERY = 2.0
# How long a session may take to end after it gave its result.
_AFTER_RESULT = 30.0
# Every program below a session has the ids of the sessions above it in this variable, the innermost last. So it can be
# found when the session itself is gone, and an operation knows which session began it.
MARK = "LLM_WIKI_SESSIONS"
_PROC = Path("/proc")
_LIMIT = re.compile(r"hit your .{0,40}limit|usage limit|spend limit|out of usage credits|credit balance", re.IGNORECASE)
_NO_ACCESS = {"authentication_failed", "oauth_org_not_allowed", "account_on_hold", "billing_error", "model_not_found",
              "cloud_credential_error"}
_TOO_MUCH = {"invalid_request", "max_output_tokens"}
# Signs that are older than this were written by a command that has ended.
SIGNS_ARE_OLD = 30.0


def running_in() -> str | None:
    """Return the id of the session of a batch that this command runs in, or None if a person works here."""
    ids = os.environ.get(MARK, "").split()
    return ids[-1] if ids else None


class Stream:
    """What a session said so far, read piece by piece while it goes on writing."""

    def __init__(self) -> None:
        self.tools: list[str] = []
        self.model = ""
        self.result: dict[str, Any] | None = None
        self.last = ""
        # Whether the hooks of the wiki ran when the session started, and whether Claude has begun to work.
        self.greeted = False
        self.began = False
        # The last trouble on the way to Claude, and when a used up limit is lifted.
        self.trouble: str | None = None
        self.limited_until: float | None = None
        # How long the session said that it will be quiet, before it asks Claude once more.
        self.pause = 0.0
        self._rest: list[bytes] = []
        self._waits_for: set[str] = set()

    @property
    def in_tool(self) -> bool:
        return bool(self._waits_for)

    def feed(self, data: bytes) -> None:
        whole, line_end, rest = data.rpartition(b"\n")
        if line_end:
            lines = b"".join([*self._rest, whole]).splitlines()
            self._rest = []
            for line in lines:
                self._line(line)
        if rest:
            self._rest.append(rest)

    def close(self) -> None:
        """Read what stands behind the last line end."""
        rest, self._rest = b"".join(self._rest), []
        self._line(rest)

    def _line(self, line: bytes) -> None:
        if not line.strip():
            return
        self.last = line[-1000:].decode("utf-8", "replace")
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            return
        if isinstance(event, dict):
            self.pause = 0.0
            self._event(event)

    def _event(self, event: dict[str, Any]) -> None:
        kind, about = event.get("type"), event.get("subtype")
        if kind == "system" and about == "init":
            named = event.get("tools")
            self.tools = [str(tool) for tool in named] if isinstance(named, list) else []
            self.model = str(event.get("model") or "")
        elif kind == "system" and about == "hook_response" and event.get("hook_event") == "SessionStart":
            self.greeted = True
        elif kind == "system" and about == "api_retry":
            self.trouble = str(event.get("error"))
            waits = event.get("no_response")
            again = waits.get("retry_wait_ms") if isinstance(waits, dict) else 0
            self.pause = (_number(event.get("retry_delay_ms")) + _number(again)) / 1000
        elif kind == "rate_limit_event":
            info = event.get("rate_limit_info")
            if isinstance(info, dict) and info.get("status") == "rejected":
                self.limited_until = _number(info.get("resetsAt"))
        elif kind in {"assistant", "user", "stream_event"}:
            self.began = True
            self.trouble = str(event["error"]) if event.get("error") else None
            if self.trouble is None:
                self.limited_until = None  # it goes on, so that limit does not hold it
            if not event.get("parent_tool_use_id"):  # what a helper does is part of the tool that waits for it
                self._tools(event.get("message"))
        elif kind == "result":
            self.result = event

    def _tools(self, message: object) -> None:
        content = message.get("content") if isinstance(message, dict) else None
        for block in content if isinstance(content, list) else ():
            if isinstance(block, dict) and block.get("type") == "tool_use":
                self._waits_for.add(str(block.get("id")))
            elif isinstance(block, dict) and block.get("type") == "tool_result":
                self._waits_for.discard(str(block.get("tool_use_id")))


def _number(value: object) -> float:
    return float(value) if isinstance(value, (int, float)) else 0.0


class Session:
    """One session that this command started. Its output goes into files: a leftover process that holds a pipe would
    keep us waiting."""

    def __init__(  # noqa: PLR0913 - what a process needs
        self, command: Sequence[str], folder: Path, files: tuple[IO[bytes], IO[bytes], IO[bytes]],
        environment: Mapping[str, str], *, name: str = "", clock: liveness.Clock | None = None,
    ) -> None:
        self.id = name or str(uuid.uuid4())
        prompt, out, err = self._files = files
        self.stream = Stream()
        self.state = protocol.STARTING
        self._clock = clock or liveness.Clock()
        self._detector = liveness.Detector(self._clock.tick())
        self._read = 0
        # Kept for later, because close() lets the files go: why it failed, and whether Claude Code said so itself.
        self._why: tuple[str | None, bool] = (None, False)
        self._over = False  # it gave its result and did not end, so it was ended
        marked = {**environment, MARK: f"{environment.get(MARK, '')} {self.id}".strip()}
        # In a session of its own: a Ctrl-C or a `timeout` reaches only us, and then close() ends it in good order.
        self._process = subprocess.Popen(command, cwd=folder, env=marked, stdin=prompt, stdout=out, stderr=err,
                                         start_new_session=True)

    @property
    def pid(self) -> int:
        return self._process.pid

    @property
    def ended(self) -> bool:
        return SESSION.is_end(self.state)

    @property
    def code(self) -> int | None:
        return self._process.returncode

    @property
    def quiet(self) -> float:
        """Seconds since the last sign of life."""
        return self._detector.silence(self._clock.now)

    @property
    def phi(self) -> float:
        return 0.0 if self.ended else self._detector.phi(self._doing(), self._clock.now)

    def look(self) -> str:
        """Take in what the session wrote since the last look, and return its state. Stops one that is gone."""
        if self.ended:
            return self.state
        over = self._process.poll() is not None  # asked first, so nothing it wrote before its end is missed
        doing, now = self._doing(), self._clock.tick()
        if self._take_in():
            self._detector.beat(doing, now)
            self._detector.expect(self.stream.pause)
        if over:
            self.stream.close()
            self._move(protocol.TROUBLED if self.failure() else protocol.ANSWERED)
        elif self.stream.result is not None and self.quiet >= _AFTER_RESULT:
            self._over = True
            self.stop(protocol.TROUBLED if self.failure() else protocol.ANSWERED)
        elif self.phi >= liveness.GONE:
            self.stop(protocol.LOST)
        else:
            self._move(protocol.SILENT if self.phi >= liveness.SUSPICIOUS else self._doing())
        return self.state

    def failure(self) -> str | None:
        """Return why the session, which has ended, did not end well."""
        return self._failure()[0]

    def _failure(self) -> tuple[str | None, bool]:
        if self._files[2].closed:
            return self._why
        result = self.stream.result
        if result is None:
            error = self._files[2]
            error.seek(0)
            own = error.read().decode("utf-8", "replace").strip()
            # The last line of its output can be from the text that it read.
            said = own or self.stream.last.strip() or "it said nothing"
            said = said.splitlines()[-1][:300]
            return f"the session ended without a result (exit code {self.code}): {said}", bool(own)
        if (self.code and not self._over) or result.get("is_error") is not False or result.get("subtype") != "success":
            reason = result.get("result") or result.get("errors") or result.get("subtype")
            return f"the session failed (exit code {self.code}): {str(reason)[:300]}", True
        return None, True

    def trouble(self) -> str:
        """Return what kind of trouble it had, for a session that did not end well."""
        (why, is_own), result = self._failure(), self.stream.result or {}
        why = why if why and is_own else ""
        code, named = result.get("api_error_status"), self.stream.trouble
        if self.stream.limited_until is not None or _LIMIT.search(why):
            return protocol.LIMIT
        if named in _NO_ACCESS or code in {401, 403} or "Not logged in" in why:
            return protocol.NO_ACCESS
        cut = str(result.get("subtype")).startswith("error_max")
        if named in _TOO_MUCH or code in {400, 413} or "too long" in why or cut:
            return protocol.TOO_MUCH
        if named or code or "Connection error" in why or not self.stream.began:
            return protocol.NOT_REACHED
        return protocol.BROKEN

    def stop(self, state: str) -> None:
        """End the session, and say why."""
        with stopping.held():
            if self._process.poll() is None:
                stop(self._process)
            stop_marked(self.id)  # its commands, also if it died before it could end them
            self._take_in()
            if not self.ended:
                self._move(state)

    def close(self) -> None:
        """Leave nothing behind."""
        self.stop(protocol.STOPPED)
        self._why = self._failure()
        for file in self._files:
            file.close()

    def sign(self) -> dict[str, object]:
        """Return what `status` shows about a session that runs."""
        return {"state": self.state, "quiet": round(self.quiet, 1), "phi": round(self.phi, 2)}

    def _doing(self) -> str:
        if not self.stream.began:
            return protocol.STARTING
        return protocol.TOOL if self.stream.in_tool else protocol.WORKING

    def _move(self, state: str) -> None:
        self.state = SESSION.move(self.state, state)

    def _take_in(self) -> bool:
        # The session writes through the same open file, so its place in the file is not ours to move.
        before = self._read
        while data := os.pread(self._files[1].fileno(), 1 << 20, self._read):
            self._read += len(data)
            self.stream.feed(data)
        return self._read > before


class Signs:
    """Writes down how the sessions are that a command waits for, so that `status` in another terminal can show it."""

    def __init__(self, path: Path | None) -> None:
        self._path = path
        self._last = (0.0, "")

    def show(self, sessions: Mapping[str, Session], **more: object) -> None:
        now, states = time.monotonic(), repr([(name, session.state) for name, session in sessions.items()] + [more])
        if self._path is None or (states == self._last[1] and now - self._last[0] < _SIGNS_EVERY):
            return
        self._last = now, states
        text = json.dumps({"seen": time.time(), "sessions": {
            name: session.sign() for name, session in sessions.items()}, **more})
        temporary = self._path.with_name(f".{self._path.name}.{os.getpid()}")
        with contextlib.suppress(OSError):  # the operation may be over, and its folder gone
            temporary.write_text(text, encoding="utf-8")
            temporary.replace(self._path)

    def clear(self) -> None:
        if self._path:
            self._path.unlink(missing_ok=True)


def read_signs(path: Path) -> list[str]:
    """Return a line for each session that some command waits for right now."""
    try:
        found = json.loads(path.read_bytes())
        if not 0 <= time.time() - found["seen"] < SIGNS_ARE_OLD:
            return []
        return [f"{name}: {sign['state']}, last sign of life {sign['quiet']:.0f} seconds ago"
                for name, sign in found["sessions"].items()]
    except (OSError, ValueError, RecursionError, KeyError, TypeError, AttributeError):
        return []  # it is only for show


def stop(process: subprocess.Popen[bytes]) -> None:
    """Stop a Claude session and everything it started.

    Its commands run in process groups of their own, so they are listed before anything is stopped. Claude stops
    them itself when it is asked to end; what is left after that is killed.
    """
    family = _family(process.pid)
    process.terminate()
    _wait_for_end(lambda: process.poll() is None, family)
    for pid in family:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid, signal.SIGKILL)
    if process.poll() is None:
        process.kill()
    process.wait()
    _wait_for(family, _KILL_SECONDS)  # a killed process is gone a moment later, not at once


def stop_marked(*names: str) -> None:
    """Stop every program that was started below these sessions, whether they still run or not."""
    left = _marked(names)
    for pid in left:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid, signal.SIGTERM)
    _wait_for(left, _TERM_SECONDS)
    if left:
        left = _marked(names)
        for pid in left:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)
        _wait_for(left, _KILL_SECONDS)


def _marked(names: Collection[str]) -> list[int]:
    """Return the programs that have the id of one of these sessions in their environment."""
    if (_PROC / "self" / "environ").exists():
        found = []
        # Not with glob: before Python 3.13 it fails if a program ends at that moment.
        for pid in [int(name) for name in os.listdir(_PROC) if name.isdecimal()]:  # noqa: PTH208
            with contextlib.suppress(OSError):  # it belongs to somebody else, or has just ended
                if _names((_PROC / str(pid) / "environ").read_bytes().split(b"\0"), names):
                    found.append(pid)
    else:  # macOS shows the environment behind the command, with spaces between everything
        found = [pid for pid, line in _processes("command=", "-E") if _names(
            re.findall(rf"(?:^|\s)({MARK}=.*?)(?=\s\w+=|$)".encode(), line.encode()), names)]
    return [pid for pid in found if pid != os.getpid()]


def _names(environment: Iterable[bytes], names: Collection[str]) -> bool:
    """Look for the ids in our variable only: another one, or a command line, can name a session as well."""
    mark, wanted = f"{MARK}=".encode(), {name.encode() for name in names}
    return any(wanted & set(part.removeprefix(mark).split()) for part in environment if part.startswith(mark))


def stop_leftovers(*names: str) -> None:
    """Stop sessions whose driver died, found by the id in their command line, and everything below them."""
    if not names:
        return
    line_of_one = re.compile(rf"--session-id[ =](?:{'|'.join(map(re.escape, names))})\b")
    for pid, line in _processes("args="):
        if pid != os.getpid() and line_of_one.search(line):
            family = [pid, *_family(pid)]
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGTERM)
            _wait_for_end(partial(_alive, pid), family[1:])
            for each in family:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.kill(each, signal.SIGKILL)
            _wait_for(family, _KILL_SECONDS)
    stop_marked(*names)


def _wait_for_end(is_running: Callable[[], bool], family: Sequence[int]) -> None:
    """Give a session time to stop its commands. Once it is gone itself, nobody will stop the rest any more."""
    deadline = time.monotonic() + _TERM_SECONDS
    while time.monotonic() < deadline and is_running():
        time.sleep(0.05)
    _wait_for(family, _REST_SECONDS)


def _wait_for(family: Sequence[int], seconds: float) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and any(map(_alive, family)):
        time.sleep(0.05)


def _processes(what: str, *options: str) -> list[tuple[int, str]]:
    """Return one column of `ps` for every process."""
    try:
        listing = subprocess.run(["ps", "-A", "-ww", *options, "-o", "pid=", "-o", what], capture_output=True,
                                 text=True, errors="replace", check=False).stdout
    except OSError:
        return []  # small systems have no ps; Claude still stops its own commands when it is asked to end
    rows = (line.split(None, 1) for line in listing.splitlines())
    return [(int(row[0]), row[1]) for row in rows if len(row) == 2]


def _family(root: int) -> list[int]:
    """Return every process below this one."""
    children: dict[int, list[int]] = {}
    for pid, parent in _processes("ppid="):
        children.setdefault(int(parent), []).append(pid)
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
