"""The answers that wait to be filed. Each was verified, and stays word for word as it was then."""

from __future__ import annotations

import shlex
from collections.abc import Iterator
from dataclasses import dataclass

from llm_wiki import clock, state
from llm_wiki.ask.draft import Verified
from llm_wiki.ask.record import ID
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.log import one_line
from llm_wiki.paths import Vault
from llm_wiki.state import Wiki
from llm_wiki.tx import Change, Changes


@dataclass(frozen=True)
class Queued:
    answer: Verified
    data: bytes  # of its file, so that nobody files another text than the one that was read


def load(vault: Vault, queued: str) -> Queued:
    if not ID.fullmatch(queued):
        raise WikiError(f"{one_line(queued)[:60]!r} is not the id of an answer; `queue list` shows them")
    path = vault.queued(queued)
    data = state.read_bytes(path)
    if data is None:
        raise RefusedError(f"no answer {queued} waits to be filed; `queue list` shows those that do")
    try:
        return Queued(Verified.read(queued, state.parse_object(path, data)), data)
    except (WikiError, ValueError) as error:
        raise WikiError(f"{path}: {error}. It cannot be filed; `queue drop {queued}` takes it out"
                        ) from error


def waiting(vault: Vault) -> Iterator[tuple[str, Queued | WikiError]]:
    """Yield every answer with its id, the oldest first. One that cannot be read comes with what is wrong."""
    for path in sorted(vault.queue.glob("*.json")):
        name, shown = one_line(path.stem), one_line(str(path))
        try:
            if path.is_symlink() or name != path.stem:
                yield name, WikiError(f"the tool never makes such a file; a person has to look at {shown}")
            elif ID.fullmatch(name):
                yield name, load(vault, name)
            else:
                front = "-- " if name.startswith("-") else ""
                yield name, WikiError(f"{shown} has a name that the tool never gives; `queue drop --reason '…' "
                                      f"{front}{shlex.quote(name)}` takes it out")
        except WikiError as error:
            yield name, error
        except OSError as error:
            yield name, WikiError(f"it cannot be opened ({error.strerror}); a person has to look at {shown}")


def dropping(wiki: Wiki, queued: str, reason: str) -> Changes:
    """Return the changes that take an answer out for good, with a line that says why."""
    vault = wiki.vault
    path = vault.queued(queued)
    data = state.read_bytes(path) if queued in {each.stem for each in vault.queue.glob("*.json")} else None
    if data is None:
        raise RefusedError(f"no answer {one_line(queued)[:60]} waits to be filed; `queue list` shows those that do")
    try:
        question = Verified.read(queued, state.parse_object(path, data)).question
    except (WikiError, ValueError):
        question = "(the file was damaged)"
    drops = state.read_bytes(vault.queue_drops)
    line = {"id": one_line(queued), "dropped": clock.stamp(wiki.now()), "reason": one_line(reason),
            "question": question}
    return {path: Change(data, None), vault.queue_drops: Change(drops, state.with_result(drops, line))}


def in_a_line(queued: str, found: Queued | WikiError) -> str:
    if isinstance(found, WikiError):
        return f"{one_line(queued)}  damaged: {found}"
    return f"{queued}  {one_line(found.answer.question)[:200]}"
