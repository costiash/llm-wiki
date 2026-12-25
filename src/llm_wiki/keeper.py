"""The WikiKeeper: every lock of a wiki, in one place. protocol.LOCKS says what each of them is for.

Three of them belong to a program, and the system drops them when that program ends, however it ends. So none of
them outlives a crash, and nobody has to watch the keeper itself: there is no server. The fourth, of an operation, is a
file that stays, because the drafts of a person have to outlive the command that began them. It is taken and given back
under the lock of a write.

A program that holds one lock never takes one that comes earlier in the table. So two programs cannot wait for each
other in a circle. And no wait is without an end.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from llm_wiki import clock, state
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.log import one_line
from llm_wiki.paths import Vault
from llm_wiki.protocol import BATCH_LOCK, LOCKS, OPERATION_LOCK, QUESTION_LOCK, WRITE_LOCK, Lock, ProtocolError

WAIT_TO_WRITE = 60.0
_WAIT = 2.0  # somebody who only looks holds a lock for a moment as well
_LOOK_EVERY = 0.05
_IN_TWO_WORDS = {"op", "lint", "batch", "ask", "audit", "queue"}
_mine = threading.local()  # the locks that this thread holds, in the order it took them


@dataclass(frozen=True)
class Held:
    """A lock that somebody holds."""

    lock: Lock
    about: str = ""
    since: str = ""
    by: str = ""
    unsure: str = ""  # why nobody can tell whether it is held

    def __str__(self) -> str:
        about, by = f" {self.about}" if self.about else "", f", by {self.by}" if self.by else ""
        if self.unsure:
            return f"{self.lock.name}{about}: nobody can tell whether it is held ({self.unsure})"
        return f"{self.lock.name}{about}: held since {self.since or 'an unknown time'}{by}\n  {self.lock.ends}"


def path_of(vault: Vault, lock: Lock, question: str = "") -> Path:
    return {BATCH_LOCK: vault.batch / "lock", QUESTION_LOCK: vault.asks / question / "lock",
            WRITE_LOCK: vault.ledger_lock, OPERATION_LOCK: vault.op_lock}[lock]


@contextmanager
def holding(vault: Vault, lock: Lock, busy: str, *, question: str = "", seconds: float = _WAIT) -> Iterator[None]:
    """Hold a lock that ends with this program. `busy`: what to say if somebody else still has it after so long."""
    held: list[Lock] = _mine.__dict__.setdefault("locks", [])
    if held and LOCKS.index(lock) < LOCKS.index(held[-1]):
        raise ProtocolError(f"the lock of a {lock.name} must not be taken by somebody who holds that of a "
                            f"{held[-1].name}")
    path = path_of(vault, lock, question)
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + seconds
    while (fd := _open_and_take(path)) is None:
        if time.monotonic() >= deadline:
            who = _by_program(vault, lock, question)
            raise RefusedError(busy + (f" (held by {who.by} since {who.since})" if who.by else ""))
        time.sleep(_LOOK_EVERY)
    try:
        with contextlib.suppress(OSError):  # it is only for people, and the disk can be full
            os.ftruncate(fd, 0)
            os.pwrite(fd, _card(), 0)
        held.append(lock)
        try:
            yield
        finally:
            held.pop()
            with contextlib.suppress(OSError):
                os.ftruncate(fd, 0)
    finally:
        os.close(fd)


@contextmanager
def writing(vault: Vault, seconds: float | None = None) -> Iterator[None]:
    """Hold the lock of a write. Only tx.py asks for it, so nothing is written without it."""
    if not vault.wiki.is_dir():
        raise WikiError(f"{vault.wiki} is missing, and with it all pages. Put it back, from git or from a copy. To go "
                        "on without them, make an empty folder there")
    # What is left of a write gets deleted, and through a link that would be files of somebody else. A clone can bring
    # such a link along.
    if link := next((path for path in (vault.wiki, vault.state, vault.transactions, vault.ledger_lock)
                     if path.is_symlink()), None):
        raise WikiError(f"{link} is a link to another place, so nothing is written")
    with holding(vault, WRITE_LOCK, "another llm-wiki command is writing; try again in a moment",
                 seconds=WAIT_TO_WRITE if seconds is None else seconds):
        yield


def take_operation(vault: Vault, holder: state.Holder) -> None:
    """Write down whose operation is open. Whoever calls this holds the lock of a write, and has seen that none is."""
    # An empty file is a begin that died before it wrote its name.
    vault.op_lock.unlink(missing_ok=True)
    try:
        state.write_new(vault.op_lock, state.dump_json(vars(holder)))
    except BaseException:
        vault.op_lock.unlink(missing_ok=True)
        raise
    state.sync_folder(vault.state)


def is_held(vault: Vault, lock: Lock, question: str = "") -> bool:
    """Return whether a program holds this lock right now."""
    try:
        # Only to look, so it also works where nothing may be written.
        fd = os.open(path_of(vault, lock, question), os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except FileNotFoundError:
        return False
    try:
        return not _take(fd, fcntl.LOCK_SH)
    finally:
        os.close(fd)


def everything_held(vault: Vault) -> list[Held]:
    """Return who holds what, in the order of the table."""
    asks = sorted(path.name for path in vault.asks.glob("*") if path.is_dir())
    looks = [_look(vault, BATCH_LOCK), *(_look(vault, QUESTION_LOCK, ask) for ask in asks), _look(vault, WRITE_LOCK)]
    found = [held for held in looks if held]
    try:
        if current := state.holder(vault):
            found.append(Held(OPERATION_LOCK, one_line(f"{current.id}, {current.kind} {current.subject!r}"),
                              one_line(current.started)))
    except WikiError as error:
        found.append(Held(OPERATION_LOCK, unsure=one_line(str(error))))
    return found


def _look(vault: Vault, lock: Lock, question: str = "") -> Held | None:
    try:
        return _by_program(vault, lock, question) if is_held(vault, lock, question) else None
    except OSError as error:  # something odd is in its place, and the others still count
        return Held(lock, one_line(question), unsure=one_line(str(error.strerror)))


def _open_and_take(path: Path) -> int | None:
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o666)  # a clone can bring a link along
    # A file that was deleted since it was opened locks nobody out.
    if _take(fd, fcntl.LOCK_EX) and path.exists() and os.path.samestat(os.fstat(fd), path.stat()):
        return fd
    os.close(fd)
    return None


def _take(fd: int, how: int) -> bool:
    try:
        fcntl.flock(fd, how | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def _card() -> bytes:
    """Return what a holder writes into its lock: who it is."""
    # The second word only where it is a part of the command. Elsewhere it can be the name of a file.
    count = 2 if sys.argv[1:2] and sys.argv[1] in _IN_TWO_WORDS else 1
    words = [word for word in sys.argv[1:1 + count] if re.fullmatch(r"[a-z]{1,20}", word)]
    return state.dump_json({"pid": os.getpid(), "since": clock.stamp(clock.now(clock.LOCAL)),
                            "command": " ".join(["llm-wiki", *words])})


def _by_program(vault: Vault, lock: Lock, question: str = "") -> Held:
    about = one_line(question)
    try:
        card = json.loads(state.read_bytes(path_of(vault, lock, question)) or b"")
        return Held(lock, about, one_line(str(card["since"])),
                    f"`{one_line(str(card['command']))}` (process {int(card['pid'])})")
    except (OSError, WikiError, ValueError, KeyError, TypeError, OverflowError):  # it let go, or has no card yet
        return Held(lock, about)
