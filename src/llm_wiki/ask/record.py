"""What is written down about a question: how far its worker is, and what it tried."""

from __future__ import annotations

import contextlib
import re
import shutil
import time
from collections.abc import Iterator, Mapping
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass, field
from pathlib import Path

from llm_wiki import keeper, protocol, state
from llm_wiki.ask.doubt import Weighed
from llm_wiki.ask.draft import Verified
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.log import one_line
from llm_wiki.paths import Vault
from llm_wiki.protocol import ASK, QUESTION_LOCK

ID = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{6}")
KEEP_DAYS = 30
TOO_LATE = "the worker was still not done long after its time was over, and was stopped"
CODE, VERIFIER, CHANGED = "the code checks", "the verifier", "changed pages"
WENT_OUT = "went out in the end"  # it was sent back for small things only, and no better one came


@dataclass(frozen=True)
class Attempt:
    """A draft that was sent back, and why."""

    draft: Mapping[str, object]
    found_by: str
    problems: list[str]


@dataclass
class Ask:
    id: str
    question: str
    started: str
    state: str = protocol.BEGUN
    # Why there is no answer: one of protocol.REASONS, and the details.
    reason: str = ""
    why: str = ""
    attempts: list[Attempt] = field(default_factory=list)
    # When its worker began, by a clock that nobody can set and that stands still while the machine sleeps.
    tick: float | None = None
    audit: str = ""  # the audit that it is asked for, if any
    weighed: list[int] = field(default_factory=list)  # what doubt.Weighed says about its first draft, if one was judged

    def move(self, to: str) -> None:
        self.state = ASK.move(self.state, to)

    def refuse(self, reason: str, why: str) -> None:
        self.move(protocol.REFUSED)
        self.reason, self.why = reason, why

    @property
    def ended(self) -> bool:
        return ASK.is_end(self.state)


def folder(vault: Vault, ask: str) -> Path:
    if not ID.fullmatch(ask):
        raise WikiError(f"{one_line(ask)[:60]!r} is not the id of a question, such as 20260102-030405-abcdef")
    return vault.asks / ask


def signs(vault: Vault, ask: str) -> Path:
    return folder(vault, ask) / "signs.json"


def said(vault: Vault, ask: str) -> Path:
    """Return the file with what the worker had to say."""
    return folder(vault, ask) / "worker.log"


def save(vault: Vault, ask: Ask) -> None:
    state.replace_file(folder(vault, ask.id) / "ask.json", state.dump_json(asdict(ask)))


def load(vault: Vault, ask: str) -> Ask:
    path = folder(vault, ask) / "ask.json"
    if not path.is_file():
        raise RefusedError(f"there is no question {ask}")
    try:
        data = state.load_object(path)
        found = Ask(**{**data, "attempts": [Attempt(**attempt) for attempt in data["attempts"]]})
    except (TypeError, KeyError):
        found = None
    if found is None or found.id != ask or not _is_sound(found):
        raise WikiError(f"{path} is damaged. Ask again")
    return found


def _is_sound(ask: Ask) -> bool:
    return isinstance(ask.state, str) and ask.state in ASK.states and all(
        isinstance(text, str) for text in (ask.question, ask.started, ask.reason, ask.why, ask.audit)) and all(
        isinstance(attempt.draft, dict) and isinstance(attempt.found_by, str) and isinstance(attempt.problems, list)
        and all(isinstance(text, str) for text in attempt.problems) for attempt in ask.attempts) and (
        ask.state != protocol.REFUSED or ask.reason in protocol.REASONS) and (
        ask.tick is None or type(ask.tick) in {int, float}) and isinstance(ask.weighed, list) and (
        not ask.weighed or ([type(number) for number in ask.weighed] == [int, int]
                            and all(0 <= number < 10**9 for number in ask.weighed)))


def save_answer(vault: Vault, answer: Verified) -> None:
    state.replace_file(folder(vault, answer.ask) / "answer.json", answer.dump())


def load_answer(vault: Vault, ask: str) -> Verified:
    path = folder(vault, ask) / "answer.json"
    try:
        return Verified.read(ask, state.load_object(path))
    except ValueError as error:
        raise WikiError(f"{path}: {error}, so it counts for nothing. Ask again") from error


def working(vault: Vault, ask: str) -> AbstractContextManager[None]:
    """Hold the lock of a question, as its worker does."""
    folder(vault, ask)  # refuses what is no id, before anything is made there
    return keeper.holding(vault, QUESTION_LOCK, f"somebody works on the question {ask} already", question=ask)


def is_worked_on(vault: Vault, ask: str) -> bool:
    folder(vault, ask)
    return keeper.is_held(vault, QUESTION_LOCK, ask)


def running(vault: Vault) -> list[str]:
    """Return the questions whose worker lives. What needs to know that must not go on if nobody can tell."""
    try:
        return [path.name for path in sorted(vault.asks.iterdir()) if ID.fullmatch(path.name)
                and is_worked_on(vault, path.name)]
    except FileNotFoundError:
        return []
    except OSError as error:  # it can belong to somebody else
        raise RefusedError(f"nobody can tell whether the question in {error.filename or vault.asks} is being answered "
                           f"({error.strerror}). Look at who owns that folder") from error


def _every(vault: Vault) -> Iterator[Ask]:
    for path in sorted(vault.asks.glob("*")):
        # One can be forgotten right now, be damaged, or belong to somebody else.
        with contextlib.suppress(WikiError, OSError):
            yield load(vault, path.name)


def asked_for(vault: Vault, audit: str) -> list[Ask]:
    """Return the questions of an audit, the first one first. This is written where its session cannot write."""
    return [ask for ask in _every(vault) if ask.audit == audit]


def weighed(vault: Vault, but: str) -> list[Weighed]:
    """Return what verifiers found in the first drafts of the questions of the last days."""
    return [Weighed(*ask.weighed) for ask in _every(vault) if ask.weighed and ask.id != but]


def forget_old(vault: Vault) -> None:
    """Delete what was asked long ago, and the audits of that time. The answers that passed are in the queue or in the
    wiki. A session in the project can write in the folder for audits, so whatever is odd in there stays."""
    for home in (vault.asks, vault.audits):
        paths: list[Path] = []
        with contextlib.suppress(OSError, RuntimeError):  # RuntimeError: a link to itself, before Python 3.13
            if home.resolve() == vault.root.resolve() / ".work" / home.name:
                paths = list(home.glob("*"))
        for path in paths:
            with contextlib.suppress(OSError):  # somebody else forgets it at the same moment, or it is no folder
                if ID.fullmatch(path.name) and not path.is_symlink() and not (
                        home == vault.asks and is_worked_on(vault, path.name)) and (
                        time.time() - path.stat().st_mtime > KEEP_DAYS * 86400):
                    shutil.rmtree(path, ignore_errors=True)
