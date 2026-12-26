"""Who can be in which state, and what may follow. docs/protocol.md shows these tables and says who watches whom.

A state is written down before the step it stands for is made. So whoever comes after a crash finds either the state
before a step or the step under way, and each state says what to do then.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

# Every program below a session that the tool started has the ids of the sessions above it in this variable, the
# innermost last. So it can be found when the session itself is gone, and an operation knows which session began it.
MARK = "LLM_WIKI_SESSIONS"


class ProtocolError(Exception):
    """A step that must not follow the last one. That is a bug, not something a person did."""


@dataclass(frozen=True)
class State:
    meaning: str
    # What may come next. Nothing comes after an end.
    then: tuple[str, ...] = ()
    # What the next command does if everything stopped here.
    after_a_crash: str = "nothing: it had ended"


@dataclass(frozen=True)
class Machine:
    name: str
    states: Mapping[str, State]

    def move(self, now: str, to: str) -> str:
        """Return the new state, if it may follow. Staying is always possible."""
        if to != now and to not in self.states[now].then:
            raise ProtocolError(f"{self.name}: {to!r} cannot follow {now!r}")
        return to

    def is_end(self, state: str) -> bool:
        return not self.states[state].then


# One change of several files. tx.py finds the state from the files that are there.
WRITE = Machine("A write", {
    "preparing": State("copies of the files before and after are being written; no page has changed",
                       ("moving", "undone"), "the copies are deleted"),
    "moving": State("tx.json is there; the files are replaced one by one", ("done", "undone"),
                    "every file that was replaced is put back"),
    "done": State("tx.json is deleted; that one step is the commit"),
    "undone": State("everything is as it was"),
})

# An ingest, an answer or a lint pass. ops.jsonl gets a line at the end, and the lock goes in the same write.
OPEN, CHECKED, PASSED = "open", "checked", "passed"
COMMITTED, ABANDONED = "committed", "abandoned"
OPERATION = Machine("An operation", {
    OPEN: State("the lock names it; drafts are being written", (CHECKED, COMMITTED, ABANDONED),
                "it stays open with its drafts; a person ends it with `op abandon`, a batch does so itself"),
    CHECKED: State("the code checks passed exactly these drafts", (OPEN, PASSED, ABANDONED), "the same"),
    PASSED: State("the verifiers passed exactly these drafts as well", (OPEN, COMMITTED, ABANDONED), "the same"),
    COMMITTED: State("the pages are live"),
    ABANDONED: State("no page changed; the drafts stay until the next operation begins"),
})

# A Claude session that the tool started: a verifier, or the author in a batch.
STARTING, WORKING, TOOL, SILENT = "starting", "working", "in a tool", "silent"
ANSWERED, TROUBLED, LOST, TOO_LATE, STOPPED = "answered", "troubled", "lost", "too late", "stopped"
_ENDS = (ANSWERED, TROUBLED, LOST, TOO_LATE, STOPPED)
SESSION = Machine("A Claude session", {
    STARTING: State("the process runs and has said nothing yet", (WORKING, TOOL, SILENT, *_ENDS),
                    "a verifier ends with the command that started it; the author in a batch is found by the id of its "
                    "session, and stopped"),
    WORKING: State("it reads, thinks or writes, and its output grows", (TOOL, SILENT, *_ENDS), "the same"),
    TOOL: State("it waits for a command or a helper it started", (WORKING, SILENT, *_ENDS), "the same"),
    SILENT: State("it has been quiet for longer than usual; only shown", (STARTING, WORKING, TOOL, *_ENDS), "the same"),
    ANSWERED: State("it ended in good order"),
    TROUBLED: State("it ended with an error: a limit, the sign-in, or trouble on the way to Claude"),
    LOST: State("it was quiet for so long that it counts as gone, and was stopped"),
    TOO_LATE: State("its time was over, and it was stopped"),
    STOPPED: State("somebody asked the tool to end"),
})

# What kept a session from its work, the worst first. Only the third is about the text it had to read.
LIMIT, NO_ACCESS, TOO_MUCH, NOT_REACHED, BROKEN = "limit", "no access", "too much", "not reached", "broken"
TROUBLES = {
    LIMIT: "a usage limit is reached",
    NO_ACCESS: "no access to Claude",
    TOO_MUCH: "the text is too long for Claude, or Claude refuses it",
    NOT_REACHED: "the connection or a server failed",
    BROKEN: "the session ended without a result, or its answer had no use",
}


def worst(troubles: Iterable[str]) -> str:
    """Return the one that counts, or nothing."""
    there = set(troubles)
    return next((trouble for trouble in TROUBLES if trouble in there), "")


# One source in a batch.
WAITING, RUNNING, RETRYING = "waiting", "running", "retrying"
WRITTEN, FAILED, GIVEN_BACK = "written", "failed", "given back"
SOURCE = Machine("A source in a batch", {
    WAITING: State("its turn has not come", (RUNNING, WRITTEN, GIVEN_BACK), "the next batch takes it"),
    RUNNING: State("a session was started for it, or is about to be; the id of the session is written down first",
                   (WRITTEN, FAILED, RETRYING, GIVEN_BACK),
                   "that session is stopped and its operation abandoned; if the page is there it counts as written, "
                   "if not the next batch takes the source"),
    RETRYING: State("the session was lost, broke or could not reach Claude; after a pause it gets another one",
                    (RUNNING, WRITTEN, GIVEN_BACK), "the next batch takes it, unless its page is there by now"),
    WRITTEN: State("its page is live"),
    FAILED: State("its session ended without a page; after the second time a person has to ask for another try"),
    GIVEN_BACK: State("it could not be tried, or the batch ended first; that is no failure, and the next one takes it"),
})

FINISHED, PAUSED, CUT_OFF = "finished", "paused", "cut off"
BATCH = Machine("A batch", {
    RUNNING: State("its driver holds the lock of the batch, and the system drops that lock when the driver ends",
                   (FINISHED, PAUSED, STOPPED, CUT_OFF),
                   "the next `batch run` cleans up, writes the log entry of this one, and goes on with what is left"),
    FINISHED: State("every source had its turn"),
    PAUSED: State("a page kept drifting from its source; what taught it that has to be repaired first"),
    STOPPED: State("a limit was reached, Claude could not be reached, or somebody ended it"),
    CUT_OFF: State("its driver died; the next one wrote this down"),
})

# A question from outside. A worker of its own answers it, and holds a lock that the system drops when the worker ends.
BEGUN, WRITING, CHECKING, JUDGING, REFUSED = "begun", "writing", "checking", "judging", "refused"
_LOST_ASK = "whoever waits for the answer finds the worker gone, stops what it left running, and says `infra`"
ASK = Machine("A question", {
    BEGUN: State("it is written down, and its worker starts", (WRITING, REFUSED), _LOST_ASK),
    WRITING: State("a session reads the wiki and drafts the answer", (CHECKING, REFUSED), "the same"),
    CHECKING: State("code checks the draft: its form, its links, and whether a page it cites is out of date",
                    (JUDGING, WRITING, REFUSED), "the same"),
    JUDGING: State("a second session compares the draft with the pages", (WRITING, ANSWERED, REFUSED),
                   "the same. If the answer is in the queue already, it was verified and stays there"),
    ANSWERED: State("the verifier found nothing serious; the answer has a receipt and waits in the queue to be filed"),
    REFUSED: State("there is no verified answer, and the reason is written down"),
})

# Why there is no answer.
NO_BASELINE, NO_CONTENT, NOT_VERIFIED, TIMEOUT, BUSY, INFRA = (
    "no_baseline", "no_content", "not_verified", "timeout", "busy", "infra")
REASONS = {
    NO_BASELINE: "nobody has signed off the sources of this wiki yet",
    NO_CONTENT: "the wiki has nothing about it, as far as two sessions could see, or it has no source yet",
    NOT_VERIFIED: "three drafts did not pass",
    TIMEOUT: "the time for one question was over",
    BUSY: "somebody works on the wiki right now, or changed the cited pages again and again",
    INFRA: "Claude could not be reached, or the worker died; this says nothing about the wiki",
}


@dataclass(frozen=True)
class Lock:
    """What keeps two programs from doing the same thing at once. keeper.py takes them and says who has them."""

    name: str
    protects: str
    holder: str
    after_a_crash: str
    ends: str  # what a person can do about it


_DROPPED = "the system drops it with the program"
BATCH_LOCK = Lock("batch", "one batch at a time chooses sources and starts sessions", "the driver of the batch",
                  _DROPPED, "`llm-wiki batch stop` ends it in good order, `llm-wiki batch status` shows how far it is")
QUESTION_LOCK = Lock("question", "one worker writes the state of this question",
                     "its worker, or whoever cleans up after it", _DROPPED,
                     "it ends by itself when the question has an answer or its time is over")
WRITE_LOCK = Lock("write", "one program at a time changes files of the wiki, or undoes what was cut off",
                  "any command that writes, for a moment", _DROPPED,
                  "it ends by itself; who has to wait gives up after a minute")
OPERATION_LOCK = Lock("operation", "one ingest, answer or lint pass at a time has open drafts",
                      "nobody: it is a file that names the operation, taken and given back under the lock of a write",
                      "it stays, with the drafts",
                      "it goes with `llm-wiki op commit`, or `llm-wiki lint finish`. Or a person ends it: "
                      "`llm-wiki op abandon --op <id> --reason "
                      "<text>`")
# Who holds one of them never takes one that comes before it. So nobody waits in a circle.
LOCKS = (BATCH_LOCK, QUESTION_LOCK, WRITE_LOCK, OPERATION_LOCK)

MACHINES = (WRITE, OPERATION, SESSION, SOURCE, BATCH, ASK)


def locks() -> str:
    """Return the locks as a table for the documentation."""
    lines = ["| Lock | What it is for | Who holds it | After a crash | How it ends |", "|---|---|---|---|---|"]
    lines += [f"| {lock.name} | {lock.protects} | {lock.holder} | {lock.after_a_crash} | {lock.ends} |"
              for lock in LOCKS]
    return "\n".join(lines)


def table(machine: Machine) -> str:
    """Return a machine as a table for the documentation."""
    lines = ["| State | What it means | What can follow | After a crash |", "|---|---|---|---|"]
    lines += [f"| {name} | {state.meaning} | {', '.join(state.then) or '(end)'} | {state.after_a_crash} |"
              for name, state in machine.states.items()]
    return "\n".join(lines)
