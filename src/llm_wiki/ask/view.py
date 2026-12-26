"""A question from outside: ask it, wait for the answer, look at it."""

from __future__ import annotations

import contextlib
import os
import time
import uuid
from typing import Any

from llm_wiki import background, clock, pages, protocol, signoff, state, tx
from llm_wiki.ask import record
from llm_wiki.ask.draft import Verified
from llm_wiki.ask.record import Ask
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.paths import DERIVED_PREFIX, Vault
from llm_wiki.schema import SOURCE
from llm_wiki.session import MARK, read_signs, stop_leftovers
from llm_wiki.state import Wiki

STILL_RUNNING = 75
WAIT_SECONDS = 540.0  # so that a call of ten minutes, the most Claude Code allows by itself, always gets its answer
START_SECONDS = 90.0
GRACE_SECONDS = 300.0  # after the time for a question, for a worker to come to its end
_LOOK_EVERY = 0.3


def refusal(wiki: Wiki) -> tuple[str, str] | None:
    """Return why nothing can be asked right now, or None."""
    if why := signoff.filing_refusal(wiki):
        return protocol.NO_BASELINE, f"{why}. A person signs off the sources in the wiki, with `baseline declare`"
    if not any(slug.startswith(f"{SOURCE}-") for slug in pages.files(wiki.vault)):
        return protocol.NO_CONTENT, "no source has a page yet"
    if current := state.holder(wiki.vault):
        return protocol.BUSY, f"the wiki is being worked on: {current}"
    return None


def start(wiki: Wiki, question: str, audit: str = "") -> str:
    """Write a question down and start its worker. Return its id."""
    vault = wiki.vault
    record.forget_old(vault)
    now = wiki.now()
    ask = Ask(f"{now:%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}", question, clock.stamp(now), audit=audit)
    folder = record.folder(vault, ask.id)
    folder.mkdir(parents=True)
    record.save(vault, ask)
    # All that runs for this question carries its id, so it can be found when the worker is gone.
    environment = {**os.environ, MARK: f"{os.environ.get(MARK, '')} {ask.id}".strip()}
    output = record.said(vault, ask.id)
    worker = background.start(vault, ["ask", "work", ask.id], output, environment)
    until = time.monotonic() + START_SECONDS
    while time.monotonic() < until:
        over = worker.poll() is not None
        if record.is_worked_on(vault, ask.id) or record.load(vault, ask.id).state != protocol.BEGUN:
            return ask.id
        if over:
            break
        time.sleep(0.05)
    stop_leftovers(ask.id)  # or it could still begin, and answer a question that counts as not asked
    raise WikiError(f"the worker did not start: {background.last_words(output)}")


def wait(wiki: Wiki, ask_id: str, seconds: float) -> Ask:
    """Wait for the end of a question, but not longer than this. A worker that died or hangs is an end as well."""
    vault, until, stopped = wiki.vault, time.monotonic() + seconds, False
    while True:
        runs = record.is_worked_on(vault, ask_id)  # asked first: a worker writes down its end before it lets go
        ask = record.load(vault, ask_id)
        if ask.ended:
            return ask
        if not runs:
            with contextlib.suppress(RefusedError):  # somebody else who waits does it already
                return _clean_up(vault, ask, hung=stopped)
        elif not stopped and _is_overdue(wiki, ask):  # it watches its own time, so it hangs
            stop_leftovers(ask_id)
            stopped = True
            continue
        if time.monotonic() >= until:
            return ask
        time.sleep(_LOOK_EVERY)


def _is_overdue(wiki: Wiki, ask: Ask) -> bool:
    """Return whether a worker that lives had far more than its time. It counts on the same clock as we do."""
    return ask.tick is not None and (
        time.monotonic() - ask.tick > wiki.config.limits.ask_minutes * 60 + GRACE_SECONDS)


def _clean_up(vault: Vault, asked: Ask, *, hung: bool) -> Ask:
    """End a question whose worker died, or was stopped because it hung."""
    ask_id = asked.id
    with record.working(vault, ask_id):
        ask = record.load(vault, ask_id)
        if not ask.ended:
            stop_leftovers(ask_id)
            if ask.state == protocol.JUDGING and _is_queued(vault, ask_id):  # it died right after its last step
                ask.move(protocol.ANSWERED)
                record.save(vault, ask)
                return ask
            if hung:
                ask.refuse(protocol.TIMEOUT, record.TOO_LATE)
            else:
                ask.refuse(protocol.INFRA, f"the worker died. What it said is in {record.said(vault, ask_id)}. Ask "
                                           "again")
            record.save(vault, ask)
        return ask


def _is_queued(vault: Vault, ask_id: str) -> bool:
    with tx.writing(vault):  # an unfinished write is undone first
        return vault.queued(ask_id).is_file()


def told(vault: Vault, ask: Ask) -> dict[str, Any]:
    """Return what the one who asked gets. An answer is only in there if its receipt is right."""
    said: dict[str, Any] = {"ask": ask.id, "state": ask.state, "question": ask.question}
    if ask.state == protocol.ANSWERED:
        answer = record.load_answer(vault, ask.id)
        return said | {"question": answer.question} | _answer(answer)  # the question that the receipt is for
    if ask.state == protocol.REFUSED:
        return said | {"reason": ask.reason, "meaning": protocol.REASONS[ask.reason], "why": ask.why}
    return said | {"signs": read_signs(record.signs(vault, ask.id))}


def _answer(answer: Verified) -> dict[str, Any]:
    cited = sorted(answer.receipt.pages)
    return {
        "factual_grounding": answer.draft.factual_grounding, "synthesis": answer.draft.sections["Synthesis"],
        "caveats": answer.draft.sections["Caveats"],
        "sources": [slug for slug in cited if not slug.startswith(DERIVED_PREFIX)],
        "derived_citations": [slug for slug in cited if slug.startswith(DERIVED_PREFIX)],
        "remarks": [remark.told for remark in answer.remarks], "doubt": answer.receipt.doubt,
        "answered": answer.receipt.answered,
    }


def attempts(ask: Ask) -> str:
    """Return the drafts that were sent back, for a person."""
    lines = [f"Question: {ask.question}"]
    for number, attempt in enumerate(ask.attempts, 1):
        what = (f"draft {number}, sent back for small things only. It is the answer, because no better one came"
                if attempt.found_by == record.WENT_OUT and ask.state == protocol.ANSWERED else
                f"NOT VERIFIED, draft {number}, sent back by "
                f"{record.VERIFIER if attempt.found_by == record.WENT_OUT else attempt.found_by}")
        lines += ["", f"=== {what} ===", ""]
        lines += [f"{name}:\n{value}\n" for name, value in attempt.draft.items()]
        lines += ["What was found:", *(f"- {problem}" for problem in attempt.problems)]
    return "\n".join(lines) if ask.attempts else f"{lines[0]}\nNo draft was sent back."
