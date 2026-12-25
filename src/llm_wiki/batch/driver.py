"""The driver of a batch: one Claude session after the other, each for one source.

It writes down each step before it makes it (protocol.SOURCE and protocol.BATCH), so the next batch can go on wherever
the last one ended, however it ended.
"""

from __future__ import annotations

import json
import os
import shutil
import time
import uuid
from collections import Counter
from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from llm_wiki import child, clock, ingest, log, ops, pages, protocol, signoff, state, stopping, tx, validate
from llm_wiki.batch import record
from llm_wiki.batch.record import Batch, Choice, Item, driving, has_page, load, plan, save
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.install import doctor
from llm_wiki.log import one_line
from llm_wiki.paths import Vault
from llm_wiki.protocol import BATCH
from llm_wiki.session import Session, Signs, stop_leftovers
from llm_wiki.state import Wiki
from llm_wiki.tx import Change

# How long to wait before a source gets another session, when one was lost or could not reach Claude.
PAUSES = (60.0, 600.0)
LOOK_EVERY = 0.5
_ALLOWED = "Bash(.llm-wiki/bin/llm-wiki op *),Edit(.work/ops/*/staging/**),Agent(Explore)"
# So many sources in a row whose sessions all broke are no accident of these sources.
_BROKEN_IN_A_ROW = 2
_ENDED = "its session in a batch ended"
_OLD_LOG = 3600.0


@dataclass(frozen=True)
class _Outcome:
    state: str
    why: str = ""
    # How the whole batch ends with this, if it does.
    ends: str | None = None
    # The kind of trouble, from protocol.TROUBLES, that this source or the way to Claude had.
    trouble: str = ""


def clean_up(wiki: Wiki, say: Callable[[str], None]) -> None:
    """Clean up after a driver that died. A batch in the background may refuse before it has a driver that could."""
    stop = wiki.vault.batch / "stop"
    with driving(wiki.vault):
        stop.unlink(missing_ok=True)
        if before := _close_earlier(wiki):
            say(before)
        if stop.exists():
            raise RefusedError(f"{_ASKED}, so none begins")


def run(wiki: Wiki, choice: Choice, say: Callable[[str], None], name: str = "") -> Batch:
    """Work through all sources that wait, and return how it went."""
    vault = wiki.vault
    with driving(vault):
        (vault.batch / "stop").unlink(missing_ok=True)  # what comes from now on is meant for this batch
        if before := _close_earlier(wiki):
            say(before)
        # What had trouble on the way to Claude comes last: it may be this very source that breaks the way there. The
        # one that was tried last waits longest, so two of them cannot take turns and keep all others waiting.
        earlier = load(vault)
        later = {item.id: (item.trouble, (1, item.tries > 0, number)) for number, item in enumerate(earlier.items)
                 if item.trouble} if earlier else {}
        rows = sorted(plan(wiki, choice), key=lambda row: later[row.id][1] if row.id in later else (0, False, 0))
        shutil.rmtree(vault.batch / "sessions", ignore_errors=True)
        (vault.batch / "sessions").mkdir()
        for old in vault.batch.glob("run-*.log"):
            if time.time() - old.stat().st_mtime > _OLD_LOG:
                old.unlink(missing_ok=True)
        batch = Batch(name or uuid.uuid4().hex[:12], clock.stamp(wiki.now()), len(state.read_results(vault)),
                      [Item(row.id, row.path, trouble=later[row.id][0] if row.id in later else "") for row in rows],
                      sorted(choice.near_focus or []), choice.over_balance)
        save(vault, batch)
        try:
            ends, why = _Driver(wiki, batch, say).work()
        except BaseException as error:  # also when somebody ends this command
            known = isinstance(error, (WikiError, OSError))
            reason = str(error) if known else "it was ended" if not isinstance(error, Exception) else repr(error)
            _finish(wiki, batch, protocol.STOPPED, reason)
            raise
        say(_finish(wiki, batch, ends, why))
        return batch


class _Driver:
    def __init__(self, wiki: Wiki, batch: Batch, say: Callable[[str], None]) -> None:
        self.wiki, self.batch, self.say = wiki, batch, say
        self.vault = wiki.vault
        self.board = Signs(record.signs(self.vault))

    def work(self) -> tuple[str, str]:
        """Return how the batch ended, and why."""
        broken = 0
        for number, item in enumerate(self.batch.items, 1):
            self.say(f"{number} of {len(self.batch.items)}: {item.path}")
            outcome = self._one(number, item)
            item.trouble = "" if outcome.state == protocol.WRITTEN else outcome.trouble or item.trouble
            broken = broken + 1 if outcome.trouble else 0
            if broken >= _BROKEN_IN_A_ROW and not outcome.ends:
                why = f"{outcome.why}. The sessions of {broken} sources in a row broke, so it is hardly their fault"
                outcome = _Outcome(protocol.GIVEN_BACK, why, protocol.STOPPED)
            self._to(item, outcome.state, outcome.why)
            self.say(f"  {outcome.state}{f': {item.why}' if item.why else ''}")
            if outcome.ends:
                return outcome.ends, item.why
        return protocol.FINISHED, ""

    def _to(self, item: Item, there: str, why: str = "") -> None:
        if there == protocol.FAILED:
            _note(self.wiki, self.batch, item, why)
        item.move(there, why)
        save(self.vault, self.batch)

    def _one(self, number: int, item: Item) -> _Outcome:
        """Give a source its sessions, until it is settled."""
        ends = None
        while True:
            if has_page(self.wiki, item.id):
                return _Outcome(protocol.WRITTEN, "somebody else ingested it")
            if why := self._cannot_start():
                return _Outcome(protocol.GIVEN_BACK, why, protocol.STOPPED)
            try:
                ingest.look(self.wiki, item.id)
            except (RefusedError, OSError) as error:
                return _Outcome(protocol.GIVEN_BACK, str(error))
            outcome = self._attempt(number, item)
            if outcome.state != protocol.RETRYING:
                return outcome
            ends = outcome.ends or ends
            if item.tries > len(PAUSES):
                # If Claude could not be reached, that would be the same for the next source.
                return _Outcome(protocol.GIVEN_BACK if ends else protocol.FAILED,
                                f"{outcome.why} ({item.tries} times)", ends,
                                protocol.NOT_REACHED if ends else protocol.BROKEN)
            self._to(item, protocol.RETRYING, outcome.why)
            pause = PAUSES[item.tries - 1]
            self.say(f"  {item.why}; once more in {pause:g} seconds")
            if self._wait(pause):
                return _Outcome(protocol.GIVEN_BACK, _ASKED, protocol.STOPPED)

    def _cannot_start(self) -> str | None:
        if self._is_asked_to_stop():
            return _ASKED
        # A session skips a settings file it cannot read, and goes on without the guard. So this is asked each time.
        if problems := doctor.unguarded(self.wiki):
            return "a session would run without its guard: " + "; ".join(problems)
        current = state.holder(self.vault)
        return f"the wiki is busy: {current}" if current else None

    def _is_asked_to_stop(self) -> bool:
        return (self.vault.batch / "stop").exists()

    def _wait(self, seconds: float) -> bool:
        """Wait, and return whether somebody asked the batch to stop meanwhile."""
        until = time.monotonic() + seconds
        while (left := until - time.monotonic()) > 0 and not self._is_asked_to_stop():
            self.board.show({})
            time.sleep(min(left, LOOK_EVERY))
        return self._is_asked_to_stop()

    def _attempt(self, number: int, item: Item) -> _Outcome:
        minutes = self.wiki.config.limits.ingest_minutes
        item.session, item.tries = str(uuid.uuid4()), item.tries + 1
        self._to(item, protocol.RUNNING)
        lines = len(state.read_results(self.vault))
        session, guarded = None, True
        try:
            with stopping.held():  # or a signal could come when the session runs and nobody knows it yet
                session = self._start(number, item)
            deadline = time.monotonic() + minutes * 60
            while not session.ended:
                session.look()
                guarded = session.stream.greeted or not session.stream.began
                if not guarded or self._is_asked_to_stop():
                    session.stop(protocol.STOPPED)
                elif time.monotonic() >= deadline:
                    session.stop(protocol.TOO_LATE)
                self.board.show({item.path: session})
                if not session.ended:
                    time.sleep(LOOK_EVERY)
            why = session.failure() or ""
        finally:
            with stopping.held():
                if session:
                    session.close()
                self.board.clear()
                _end_operation(self.wiki, [item.session], _ENDED + (f": {session.state}" if session else ""))
        if has_page(self.wiki, item.id):
            return _Outcome(protocol.WRITTEN)
        if not guarded:
            return _Outcome(protocol.GIVEN_BACK, "the session began without the hooks of this wiki, so without its "
                                                 "guard", protocol.STOPPED)
        if session.state == protocol.STOPPED:
            return _Outcome(protocol.GIVEN_BACK, _ASKED, protocol.STOPPED)
        return self._without_a_page(item, session, why, lines)

    def _without_a_page(  # noqa: PLR0911 - one for each kind of trouble
        self, item: Item, session: Session, why: str, lines: int,
    ) -> _Outcome:
        """Find out whose fault it is: that of the source, or of the way to Claude."""
        mine: dict[str, Any] = next((result for result in reversed(_results(self.vault, self.batch))
                                     if result.get("session") == item.session), {})
        rounds = _texts(mine.get("sent_back"))
        if len(rounds) >= ops.MAX_FAILED_ROUNDS:
            said = f"the drafts were sent back {len(rounds)} times, by {', then '.join(rounds)}"
            if "neutrality-auditor" in rounds[-1]:
                return _Outcome(protocol.FAILED, f"{said}. What teaches the author to drift would spoil the next pages "
                                                 "too: look at guidance/ingest.md before you go on", protocol.PAUSED)
            return _Outcome(protocol.FAILED, said)
        offline = protocol.STOPPED if session.stream.trouble else None
        if session.state == protocol.TOO_LATE:
            minutes = f"{self.wiki.config.limits.ingest_minutes:g} minutes"
            return _Outcome(protocol.GIVEN_BACK, f"Claude could not be reached until {minutes} were over", offline,
                            protocol.NOT_REACHED) if offline else _Outcome(protocol.FAILED, f"not done after {minutes}")
        if session.state == protocol.LOST:
            return _Outcome(protocol.RETRYING, "the session fell silent and was stopped", offline)
        if session.state == protocol.TROUBLED:
            return _in_trouble(session.trouble(), why, session.stream.limited_until)
        if no_verdict := mine.get("no_verdict"):
            return _in_trouble(str(mine.get("trouble")), f"the verifiers could not work: {no_verdict}")
        taken = mine.get("result") == protocol.ABANDONED and not str(mine.get("reason")).startswith(_ENDED)
        if (taken or not mine) and (busy := self._was_busy(lines)):
            return busy
        said = str((session.stream.result or {}).get("result"))
        return _Outcome(protocol.FAILED, f"the session ended without a page. It said: {one_line(said)[:300]}")

    def _was_busy(self, lines: int) -> _Outcome | None:
        """Say so if a person works in the wiki, or did since a line of ops.jsonl: then a session could not begin."""
        if current := state.holder(self.vault):
            return _Outcome(protocol.GIVEN_BACK, f"the wiki is busy: {current}", protocol.STOPPED)
        if any(result.get("kind") != "batch" for result in state.read_results(self.vault)[lines:]):
            return _Outcome(protocol.RETRYING, "a person was working in the wiki", protocol.STOPPED)
        return None

    def _start(self, number: int, item: Item) -> Session:
        root = self.vault.root.resolve()
        limits = json.dumps(child.settings(root))
        command = [
            child.program(), "-p", f"/wiki-ingest {item.id}",
            "--session-id", item.session,
            "--append-system-prompt", _hint(self.vault, self.batch, number),
            "--allowedTools", _ALLOWED,
            "--strict-mcp-config", "--disallowedTools", "mcp__*",
            "--permission-mode", "dontAsk",
            "--setting-sources", "project",
            "--model", self.wiki.config.models.author, "--effort", "high",
            *child.OUTPUT,
            "--settings", limits,
        ]
        environment = {**child.environment(), "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",
                       "CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "0"}
        name = self.vault.batch / "sessions" / f"{number}-{item.tries}"
        files = [path.open(mode) for path, mode in (
            (Path(os.devnull), "rb"), (name.with_suffix(".jsonl"), "w+b"), (name.with_suffix(".err"), "w+b"))]
        return Session(command, root, (files[0], files[1], files[2]), environment, name=item.session)


_ASKED = "a person stopped the batch"


def _in_trouble(trouble: str, why: str, until: float | None = None) -> _Outcome:
    if trouble in {protocol.LIMIT, protocol.NO_ACCESS}:
        when = f". It is lifted at {time.strftime('%Y-%m-%d %H:%M', time.localtime(until))}" if until else ""
        return _Outcome(protocol.GIVEN_BACK, f"{protocol.TROUBLES[trouble]}: {why}{when}", protocol.STOPPED,
                        trouble)
    if trouble == protocol.TOO_MUCH:
        return _Outcome(protocol.FAILED, why)
    # A session that broke says nothing about the way to Claude. If it breaks each time, it is this source.
    return _Outcome(protocol.RETRYING, why, protocol.STOPPED if trouble == protocol.NOT_REACHED else None)


def _hint(vault: Vault, batch: Batch, number: int) -> str:
    """Tell a session what the ones before it learned. Only names and numbers: their words may come from a source."""
    results = _results(vault, batch)
    slugs = [slug for result in results if result.get("result") == protocol.COMMITTED
             for slug in _texts(result.get("created")) if slug.startswith("source-")]
    back = Counter(name for result in results for names in _texts(result.get("sent_back")) for name in names.split())
    lines = [(f"This is source {number} of {len(batch.items)} in a batch. Nobody reads along, so ask nothing: what a "
              "person should know goes into your report.")]
    if slugs:
        lines.append(f"The last pages about sources that this batch made: {', '.join(slugs[-3:])}.")
    if back:
        lines.append("So far drafts were sent back by: " + ", ".join(
            f"{'the code checks' if name == ops.VALIDATE else name} ({count} times)"
            for name, count in back.most_common()) + ". Look at that with care before you verify.")
    return "\n".join(lines)


def _texts(value: object) -> list[str]:
    return [text for text in value if isinstance(text, str)] if isinstance(value, list) else []


def _results(vault: Vault, batch: Batch) -> list[dict[str, Any]]:
    """Return what ops.jsonl says about the sources of this batch since it began."""
    mine = {item.id for item in batch.items}
    return [result for result in state.read_results(vault)[batch.lines:]
            if result.get("kind") == "ingest" and result.get("source") in mine]


def _end_operation(wiki: Wiki, sessions: Collection[str], why: str) -> None:
    """Abandon what one of these sessions left open. An operation of a person stays."""
    with tx.writing(wiki.vault):
        pass  # this undoes a write that was cut off, so what is there now is what counts
    current = state.holder(wiki.vault)
    if current is None:
        return
    try:
        if state.load_operation(wiki.vault, current.id).session not in sessions:
            return
    except WikiError:
        return  # nobody can say whose it is
    try:
        ops.abandon(wiki, current.id, why)
    except RefusedError:
        if state.holder(wiki.vault) == current:
            raise  # it did not end a moment ago; something else is in the way


def _end_sessions(wiki: Wiki, batch: Batch, why: str) -> None:
    """Stop what is left of the sessions of a batch, and end what they had begun."""
    sessions = [item.session for item in batch.items if item.session]
    stop_leftovers(*sessions)
    _end_operation(wiki, sessions, why)


def _note(wiki: Wiki, batch: Batch, item: Item, why: str) -> None:
    now = clock.stamp(wiki.now())
    line = {"id": batch.id, "kind": "batch", "subject": item.path, "source": item.id, "started": batch.started,
            "ended": now, "result": protocol.FAILED, "reason": one_line(why)[:500]}
    with tx.writing(wiki.vault) as writer:
        ledger = state.read_bytes(wiki.vault.ops_ledger)
        writer.apply({wiki.vault.ops_ledger: Change(ledger, state.with_result(ledger, line))})


# The end, of this batch or of one whose driver died.


def _close_earlier(wiki: Wiki) -> str | None:
    """Clean up after a driver that died, and write down what its batch came to."""
    batch = load(wiki.vault)
    if batch is None:
        return None
    _end_sessions(wiki, batch, "the batch was cut off")  # also of one that ended: its driver may have been killed then
    if BATCH.is_end(batch.state):
        return None
    return _finish(wiki, batch, protocol.CUT_OFF, "its driver ended before it was done")


def _finish(wiki: Wiki, batch: Batch, how: str, why: str) -> str:
    """Look at every page the batch touched once more, write the log entry, and return the report."""
    vault = wiki.vault
    cut_short = batch.of(protocol.RUNNING, protocol.RETRYING)  # the driver was ended in the middle of it
    if cut_short:
        _end_sessions(wiki, batch, why)
    for item in cut_short:
        item.move(protocol.WRITTEN if has_page(wiki, item.id) else protocol.GIVEN_BACK, why)
    done = [result for result in _results(vault, batch) if result.get("result") == protocol.COMMITTED]
    created = [slug for result in done for slug in _texts(result.get("created"))]
    touched = {slug for result in done for name in ("created", "updated", "traced")
               for slug in _texts(result.get(name))}
    everything = pages.load_all(vault)
    problems = [str(problem) for problem in validate.check_set(everything, (), wiki.schema, wiki.config.timezone)
                if problem.slug in touched]
    batch.state, batch.why = BATCH.move(batch.state, how), one_line(why)[:500]
    left = batch.of(protocol.WAITING, protocol.GIVEN_BACK)
    lines = [
        f"Ended: {how}{f', because {batch.why}' if batch.why else ''}",
        f"Ingested: {log.links(created) if created else 'none'}",
        *(f"Failed: {item.path}: {item.why}" for item in batch.of(protocol.FAILED)),
        *([f"Not ingested yet: {', '.join(item.path for item in left)}"] if left else []),
        *(f"To repair: {problem}" for problem in problems),
        *([("More than half of the sources were about the focus question, and a person agreed: "
            f"{len(batch.near_focus)} of {len(batch.items)}")] if batch.over_balance else []),
    ]
    line = {"id": batch.id, "kind": "batch", "subject": f"{len(batch.items)} sources", "started": batch.started,
            "ended": clock.stamp(wiki.now()), "result": how, "reason": batch.why, "ingested": created,
            "failed": [item.id for item in batch.of(protocol.FAILED)]}
    with tx.writing(vault) as writer:
        (old, text), ledger = state.read_log(vault), state.read_bytes(vault.ops_ledger)
        entry = log.Entry("batch", f"{len(batch.of(protocol.WRITTEN))} of {len(batch.items)} sources", lines)
        if not any(result.get("id") == batch.id and result.get("result") in BATCH.states
                   for result in state.read_results(vault)):  # or a crash came between this and the next step
            writer.apply({vault.log: Change(old, log.append(text, entry, wiki.now()).encode()),
                          vault.ops_ledger: Change(ledger, state.with_result(ledger, line))})
    save(vault, batch)
    if signoff.checkpoint_due(wiki):
        lines.append("A checkpoint is due: a person looks whether the pages give away the focus question. "
                     "`llm-wiki checkpoint --affirmed yes`, or `no`")
    return "\n".join([f"Batch {batch.id}: {entry.subject}", *lines])
