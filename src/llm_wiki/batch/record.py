"""What is written down about a batch, which sources belong in the next one, and whether one runs."""

from __future__ import annotations

import fcntl
import os
import time
from collections import Counter
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path

from llm_wiki import pages, protocol, signoff, sources, state
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.log import one_line
from llm_wiki.paths import Vault
from llm_wiki.protocol import BATCH, SOURCE
from llm_wiki.sources import Source
from llm_wiki.state import Wiki

MAX_FAILURES = 2  # after that, a person has to ask for another try


@dataclass(frozen=True)
class Choice:
    """What a person said about this batch."""

    near_focus: Sequence[str] | None = None
    over_balance: bool = False
    retry_failed: bool = False


@dataclass
class Item:
    """One source of the batch."""

    id: str
    path: str
    state: str = protocol.WAITING
    # The id of its last session. It stands here before that session starts, so that it can always be found.
    session: str = ""
    tries: int = 0
    why: str = ""
    # The kind of trouble its last session had on the way to Claude, from protocol.TROUBLES. Kept until it had another.
    trouble: str = ""

    def move(self, state: str, why: str = "") -> None:
        self.state, self.why = SOURCE.move(self.state, state), one_line(why)[:500]


@dataclass
class Batch:
    id: str
    started: str
    # How many lines ops.jsonl had. What this batch did stands behind them.
    lines: int
    items: list[Item]
    near_focus: list[str] = field(default_factory=list)
    over_balance: bool = False
    state: str = protocol.RUNNING
    why: str = ""

    def of(self, *states: str) -> list[Item]:
        return [item for item in self.items if item.state in states]


def run_file(vault: Vault) -> Path:
    return vault.batch / "run.json"


def save(vault: Vault, batch: Batch) -> None:
    state.replace_file(run_file(vault), state.dump_json(asdict(batch)))


def load(vault: Vault) -> Batch | None:
    """Return the batch that runs, or else the last one."""
    if not run_file(vault).exists():
        return None
    try:
        data = state.load_object(run_file(vault))
        batch = Batch(**{**data, "items": [Item(**item) for item in data["items"]]})
    except (WikiError, TypeError, KeyError):
        batch = None
    if batch is None or not _is_sound(batch):
        raise WikiError(f"{run_file(vault)} is damaged. Delete it, and the next batch goes by the pages that are there")
    return batch


def _is_sound(batch: Batch) -> bool:
    texts = [batch.id, batch.started, batch.why, *(
        text for item in batch.items for text in (item.id, item.path, item.session, item.why, item.trouble))]
    return (type(batch.lines) is int and all(type(item.tries) is int for item in batch.items)
            and all(isinstance(text, str) for text in texts)
            and isinstance(batch.near_focus, list) and all(isinstance(name, str) for name in batch.near_focus)
            and batch.state in BATCH.states and all(item.state in SOURCE.states for item in batch.items))


# Which sources.


def signs(vault: Vault) -> Path:
    """Return the file that says how the session of a batch is, while it runs."""
    return vault.batch / "signs.json"


def waiting(wiki: Wiki) -> list[Source]:
    live = pages.files(wiki.vault)
    return [row for row in sources.load(wiki.vault) if row.page not in live]


def has_page(wiki: Wiki, source: str) -> bool:
    return source not in {row.id for row in waiting(wiki)}


def failures(vault: Vault) -> Counter[str]:
    """Return how often each source failed in a batch."""
    return Counter(str(result.get("source")) for result in state.read_results(vault)
                   if result.get("kind") == "batch" and result.get("result") == protocol.FAILED)


def plan(wiki: Wiki, choice: Choice) -> list[Source]:
    """Return the sources of the next batch, or refuse."""
    vault = wiki.vault
    if current := state.holder(vault):
        raise RefusedError(f"the wiki is busy: {current}")
    there, failed = waiting(wiki), failures(vault)
    rows = [row for row in there if choice.retry_failed or failed[row.id] < MAX_FAILURES]
    if not rows:
        raise RefusedError(f"every source that has no page yet has failed {MAX_FAILURES} times; a person decides "
                           "whether to try again, with --retry-failed" if there else "every source has a page already")
    if choice.near_focus is None:
        if signoff.focus_question(vault):
            raise RefusedError("this wiki has a focus question. A person says first which of the sources below are "
                               "about it, with --near-focus <ids>, or --near-focus alone if none is\n" + names(rows))
        return rows
    if unknown := sorted(set(choice.near_focus) - {row.id for row in there}):
        raise RefusedError(f"not the id of a source without a page: {', '.join(unknown)}\n{names(rows)}")
    near = [row for row in rows if row.id in choice.near_focus]
    if 2 * len(near) > len(rows) and not choice.over_balance:
        raise RefusedError(f"{len(near)} of {len(rows)} sources are about the focus question. With more than half, the "
                           "wiki would lean to one side. Add other sources first, or a person decides to go on with "
                           "--over-balance, which is written in the log")
    return rows


def names(rows: Sequence[Source]) -> str:
    return "\n".join(f"  {row.id}  {row.path}  {one_line(row.title)}" for row in rows)


@contextmanager
def driving(vault: Vault) -> Iterator[None]:
    """Hold the lock of the batch. The system drops it when this process ends, however it ends."""
    vault.batch.mkdir(parents=True, exist_ok=True)
    fd = os.open(vault.batch / "lock", os.O_RDWR | os.O_CREAT, 0o666)
    try:
        deadline = time.monotonic() + 2  # `batch status` holds it for a moment to look
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise RefusedError("a batch is running already; `batch status` shows it") from None
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)


def look(vault: Vault) -> tuple[Batch | None, bool]:
    """Return the last batch, and whether a driver works on it or on a new one."""
    runs = is_running(vault)  # asked first: a driver writes down its end before it lets the lock go
    batch = load(vault)
    cut_off = batch is not None and not runs and not BATCH.is_end(batch.state)
    return batch, runs or (cut_off and is_running(vault))  # or it began between the two looks


def is_running(vault: Vault) -> bool:
    try:
        fd = os.open(vault.batch / "lock", os.O_RDWR)
    except FileNotFoundError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False
