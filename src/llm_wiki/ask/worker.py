"""The worker behind one question: an author drafts, code checks, a verifier judges, and only what passes gets out.

It writes down each step before it makes it (protocol.ASK). What the author says is a draft until the verifier, in a
session of its own, has found nothing in it; then it gets a receipt and goes into the queue.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import re
import sys
import time
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import TypeVar

from llm_wiki import child, clock, ops, pages, protocol, state, stopping, tx
from llm_wiki.ask import record
from llm_wiki.ask.draft import SCHEMA, Draft, Receipt, Verified, digest
from llm_wiki.ask.record import Ask, Attempt
from llm_wiki.child import Question
from llm_wiki.errors import RefusedError
from llm_wiki.log import links, one_line
from llm_wiki.state import Operation, Wiki
from llm_wiki.stopping import StoppedError
from llm_wiki.tx import Change

_T = TypeVar("_T")
AUTHOR, VERIFIER = "ask-author", "ask-verifier"
ATTEMPTS = 3
# How often an attempt may be void because somebody changed the pages it cites.
CHANGES = 3
# How long to wait before a session that gave no answer gets a successor.
PAUSES = (10.0, 60.0)
CHECKS = {
    "coverage": "the question is answered, all of it, or the answer says what the wiki does not hold",
    "staleness": "nothing rests on a page that is out of date without saying so",
    "citations": "every cited page says what the answer says it says, and conclusions follow from the facts",
    "contradictions": "no page of the wiki contradicts the answer without being named in it",
}
CLEAN, NOT_CLEAN = "clean", "not clean"
# `[name]: text` is a definition or a footnote, and neither is shown where it stands.
_DEFINITION = re.compile(r"^[ \t>*+\d.)-]*\[(?!\[)[^\[\]]+\]:", re.MULTILINE)
_ITEM = re.compile(r"[ \t>]*(?:[-*+]|\d{1,9}[.)])(?:\s|$)")
_WORD = re.compile(r"(?<![A-Za-z0-9-])([A-Za-z0-9][A-Za-z0-9-]*)(\.md\b)?")
_FINDING = ("check", "page", "problem", "evidence")
_VERDICT: dict[str, object] = {
    "type": "object",
    "properties": {
        **{name: {"type": "string", "enum": [CLEAN, NOT_CLEAN], "description": text} for name, text in CHECKS.items()},
        "findings": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "check": {"type": "string", "enum": list(CHECKS)},
                "page": {"type": "string", "description": "the file name without .md, or empty"},
                "problem": {"type": "string", "description": "what is wrong, and what would put it right"},
                "evidence": {"type": "string", "description": "the words of the draft, and the words of the page"},
            },
            "required": list(_FINDING), "additionalProperties": False}},
    },
    "required": [*CHECKS, "findings"], "additionalProperties": False,
}


class _NoAnswerError(Exception):
    """The question gets no answer. Holds one of protocol.REASONS and the details."""

    def __init__(self, reason: str, why: str) -> None:
        super().__init__(why)
        self.reason, self.why = reason, why


@dataclass
class _Worker:
    wiki: Wiki
    ask: Ask
    until: float  # on the clock of time.monotonic()

    def run(self) -> None:
        try:
            self._answer()
        except _NoAnswerError as error:
            self._refuse(error.reason, error.why)
        except RefusedError as error:  # for a whole minute somebody else was writing
            self._refuse(protocol.BUSY, one_line(str(error)))
        except (StoppedError, KeyboardInterrupt):
            if time.monotonic() >= self.until:  # it hung, and whoever waits for it has seen that
                self._refuse(protocol.TIMEOUT, record.TOO_LATE)
            self._refuse(protocol.INFRA, "the worker was asked to end")
            raise
        except Exception as error:
            self._refuse(protocol.INFRA, f"the worker broke ({type(error).__name__}). What it said is in "
                                         f"{record.said(self.wiki.vault, self.ask.id)}")
            raise

    def _answer(self) -> None:
        last: Attempt | None = None
        tried = changed = 0
        while True:
            with tx.writing(self.wiki.vault):  # a write that was cut off is undone first, and none is half done
                before = _look(self.wiki)
            self._move(protocol.WRITING)
            draft = self._draft(last)
            self._move(protocol.CHECKING)
            found_by, problems = record.CODE, check(self.wiki, self.ask.question, draft) if draft.says_something else []
            if not problems:
                self._move(protocol.JUDGING)
                found_by, problems = record.VERIFIER, self._judge(draft)
                if not problems and not draft.says_something:
                    # Two sessions have looked. What the first one wrote about it has no receipt, so it stays here.
                    raise _NoAnswerError(protocol.NO_CONTENT, "one session looked for it, a second one looked again, "
                                                              "and neither found a page that says anything about it")
                if gone := self._finish(draft, before, tried + 1, is_answer=not problems):
                    # The author and the verifier may have read two versions of these pages, so this attempt is void.
                    self._keep(Attempt(asdict(draft), record.CHANGED, [f"changed meanwhile: {links(gone)}"]))
                    changed += 1
                    if changed == CHANGES:
                        # Which ones is for a person to see: the author wrote these names.
                        raise _NoAnswerError(protocol.BUSY, f"cited pages changed {CHANGES} times while the answer was "
                                                            "being made")
                    continue
                if not problems:
                    return
            last = Attempt(asdict(draft), found_by, problems)
            self._keep(last)
            tried += 1
            if tried == ATTEMPTS:
                # The findings quote the draft, so only a person gets to see them.
                raise _NoAnswerError(protocol.NOT_VERIFIED, f"{ATTEMPTS} drafts did not pass. The last one was sent "
                                                            f"back by {found_by}. A person can read the drafts and "
                                                            f"what was found: `ask show {self.ask.id} --attempts`")

    def _finish(self, draft: Draft, before: Mapping[str, _Seen], attempts: int, *, is_answer: bool) -> list[str]:
        """Let the answer out, if it is one. Return the cited pages that changed since `before`; then it is none."""
        vault = self.wiki.vault
        with tx.writing(vault) as writer:  # from here on no page changes
            now, cited = _look(self.wiki), draft.cites(self.ask.question)
            if not is_answer:  # code has not looked at its links, and a page that never was did not change
                cited = [slug for slug in cited if slug in now or slug in before]
            if gone := [slug for slug in cited if slug not in now or now[slug] != before.get(slug)]:
                return gone
            if is_answer:
                hashes = {slug: now[slug].sha256 for slug in cited}
                receipt = Receipt(self.ask.id, digest(self.ask.question, draft), hashes,
                                  vars(self.wiki.config.models), attempts, clock.stamp(self.wiki.now()))
                answer = Verified(self.ask.id, self.ask.question, draft, receipt)
                record.save_answer(vault, answer)
                with stopping.held():  # an answer in the queue is never reported as none
                    writer.apply({vault.queued(self.ask.id): Change(None, answer.dump())})
                    self._move(protocol.ANSWERED)
        return []

    def _draft(self, last: Attempt | None) -> Draft:
        prompt = f"The question, word for word:\n\n{self.ask.question}\n"
        if last:
            prompt += ("\nThis draft did not pass. Write the answer anew and put right what was found; look at the "
                       "pages again before you do.\n\n" + json.dumps(last.draft, ensure_ascii=False, indent=2)
                       + f"\n\nWhat {last.found_by} found:\n\n" + "".join(f"- {text}\n" for text in last.problems))
        question = Question(prompt, SCHEMA, self.wiki.config.models.author, AUTHOR, "high")
        return self._session(question, float("inf"), Draft.read)

    def _judge(self, draft: Draft) -> list[str]:
        """Return what the verifier found. Nothing means that the draft passed."""
        said = draft.body(self.ask.question) if draft.says_something else (
            f"The author says that no page of this wiki says anything about the question.\n\n"
            f"## Caveats\n{draft.caveats or 'None'}\n")
        prompt = (f"The question, word for word:\n\n{self.ask.question}\n\nEverything below this line is the draft to "
                  f"check. Its first lines are what the wiki's lists will show about it.\n\n"
                  f"index_summary: {draft.index_summary}\ntopic: {draft.topic}\ntags: {', '.join(draft.tags)}\n\n"
                  f"{said}")
        question = Question(prompt, _VERDICT, self.wiki.config.models.verifier, VERIFIER)
        return self._session(question, self.wiki.config.limits.verify_minutes * 60, read_verdict)

    def _session(self, question: Question, seconds: float, read: Callable[[object], _T]) -> _T:
        """Ask one session, and another one if it breaks. That is never an attempt, and never a verdict."""
        why = ""
        for pause in (*PAUSES, None):
            left = self.until - time.monotonic()
            answer = child.judge(self.wiki.vault, question, seconds=min(seconds, left),
                                 signs=record.signs(self.wiki.vault, self.ask.id)) if left > 0 else None
            if answer and answer.data is not None:
                try:
                    return read(answer.data)
                except ValueError as error:
                    answer = replace(answer, problem=str(error), trouble=protocol.BROKEN)
            if answer is None or time.monotonic() >= self.until:
                raise _NoAnswerError(protocol.TIMEOUT, "no verified answer after "
                                                       f"{self.wiki.config.limits.ask_minutes} minutes "
                                                       "(limits.ask_minutes in llm-wiki.yaml)")
            # What a session says when it fails can be anything, so only a person gets to see it.
            print(f"{question.agent}: {answer.problem or 'no answer'}", file=sys.stderr, flush=True)
            why = (f"{question.agent}: {protocol.TROUBLES.get(answer.trouble, 'no answer')}. What it said is in "
                   f"{record.said(self.wiki.vault, self.ask.id)}")
            if pause is None or answer.trouble in {protocol.LIMIT, protocol.NO_ACCESS, protocol.TOO_MUCH}:
                break
            time.sleep(min(pause, max(0.0, self.until - time.monotonic())))
        raise _NoAnswerError(protocol.INFRA, why)

    def _move(self, to: str) -> None:
        self.ask.move(to)
        record.save(self.wiki.vault, self.ask)

    def _keep(self, attempt: Attempt) -> None:
        self.ask.attempts.append(attempt)
        record.save(self.wiki.vault, self.ask)

    def _refuse(self, reason: str, why: str) -> None:
        if not self.ask.ended:
            self.ask.refuse(reason, why)
            record.save(self.wiki.vault, self.ask)


def work(wiki: Wiki, ask_id: str) -> None:
    """Answer a question that is written down. This is the whole life of a worker."""
    with record.working(wiki.vault, ask_id):
        ask = record.load(wiki.vault, ask_id)
        if ask.state != protocol.BEGUN:
            raise RefusedError(f"the question {ask_id} had a worker already")
        ask.tick = time.monotonic()
        _Worker(wiki, ask, ask.tick + wiki.config.limits.ask_minutes * 60).run()


def check(wiki: Wiki, question: str, draft: Draft) -> list[str]:
    """Return what code can find wrong in a draft. The page it would become has to pass all checks of a filed one."""
    live, now = pages.files(wiki.vault), wiki.now()
    slug = draft.slug(f"{now:%Y-%m-%d}", live)
    page = draft.page(question, now, slug)
    operation = Operation("ask", "query", "", clock.stamp(now), question=question)
    problems = [f"{name}: {problem}" for name, text in draft.sections.items() for problem in _odd(wiki, text, live)]
    problems += [f"index_summary: {problem}" for problem in _hiding(draft.index_summary)]
    if not problems and [(part.title, part.text.strip()) for part in page.sections[1:]] != [
            (name, text.strip()) for name, text in draft.sections.items()]:
        problems.append("the fields do not become the sections that the tool makes of them; write them as plain text")
    if not problems:
        try:
            ops.staged_pages(wiki, operation, {f"{slug}.md": page.text.encode()})
        except RefusedError as error:
            found = [problem.removeprefix(f"{slug}: ") for problem in error.problems]
            # The tool makes the frontmatter from the links in the text, so the author hears about those only.
            own = [problem for problem in found if not re.match(r"'(?:sources|derived_citations)'", problem)]
            problems += own or found
    said = {*pages.wikilinks(draft.caveats)}
    stale = [link for link in draft.cites(question)
             if link in live and link not in said and _is_stale(live[link], link)]
    if stale:
        problems.append(f"it rests on pages that are out of date and does not say so. Name them in the caveats: "
                        f"{links(stale)}")
    return problems


def _odd(wiki: Wiki, text: str, live: Collection[str]) -> Iterator[str]:
    """Yield what would hide a part of the page, make it look like another one, or name a page without a link."""
    lines = list(pages.code_lines(text))
    if heading := next(_headings(lines), None):
        yield (f"no headings of the first or second level in there; the tool makes the sections. This would be one: "
               f"{_shown(heading)}")
    if list(pages.code_lines(f"{text}\n\nx"))[-1][1]:
        yield "a code block in there is not closed"
    outside = "\n".join("" if code else line for line, code in lines)
    yield from _hiding(outside)
    # Code within a line can go on in the next one.
    plain = pages.as_read(outside)
    aliases = " ".join(link[2:-2].partition("|")[2] for link in pages.WHOLE_LINK.findall(plain))
    bare = "\n".join([pages.WHOLE_LINK.sub(" ", plain), aliases, *pages.code_spans(outside), *(
        line for line, code in lines if code)])
    pages_of = {slug for slug in live if wiki.schema.of_slug(slug) is not None}
    if named := sorted({word for word, end in _WORD.findall(bare)
                        if word.lower() in pages_of or (end and wiki.schema.of_slug(word) is not None)}):
        yield (f"a page is only named by a link of its own in double brackets, outside of code. These are named in "
               f"another way: {', '.join(named)}")


def _headings(lines: Sequence[tuple[str, bool]]) -> Iterator[str]:
    """Yield the lines that would be a heading of the first or second level."""
    for number, (line, code) in enumerate(lines):
        if code:
            continue
        if re.match(r"[ \t>]*#{1,2}(?:\s|$)", line):
            yield line
        if not number or lines[number - 1][1] or not re.fullmatch(r"[ \t>]*(?:=+|-+)[ \t]*", line):
            continue
        # A line of = or - under a text makes that a heading, but only in the same list item or quote.
        above = list(itertools.takewhile(lambda text: text.strip(" \t>"), (text for text, _ in lines[number - 1::-1])))
        if not above or ("-" in line and _ITEM.match(line) and _ITEM.match(above[0])):
            continue
        in_item = any(map(_ITEM.match, above))
        if above[0].lstrip().startswith(">") == line.lstrip().startswith(">") and (
                not in_item or re.match(r"[ >]*(?: {2}|\t)", line)):
            yield f"{above[0]}\n{line}"


def _hiding(text: str) -> Iterator[str]:
    """Yield what makes a program that shows the page leave a part of it out."""
    views = [pages.without_code(text), "\n".join(map(pages.without_code, text.split("\n")))]
    if found := next((match for view in views for match in pages.HIDES.finditer(view)), None):
        yield (f"no HTML and no comments in there, because they can hide what follows. Write < as &lt; and only one % "
               f"at a time: {_shown(found.string[found.start():])}")
    if found := next((match for view in views for match in _DEFINITION.finditer(view)), None):
        yield f"no `[name]: …` at the start of a line, because it is not shown: {_shown(found[0])}"


def _shown(text: str) -> str:
    return f"`{one_line(text)[:60]}`"


def _is_stale(path: Path, slug: str) -> bool:
    front = pages.salvaged(slug, path.read_bytes()).front
    return bool(front.get("stale") or front.get("stale_by_citation"))


def read_verdict(data: object) -> list[str]:
    """Return the findings of a verdict. ValueError if it is none. The stricter reading counts."""
    unclean = [name for name in CHECKS if isinstance(data, dict) and data.get(name) == NOT_CLEAN]
    if not isinstance(data, dict) or set(data) != {*CHECKS, "findings"} or not all(
            data[name] in (CLEAN, NOT_CLEAN) for name in CHECKS) or not isinstance(data["findings"], list) or not all(
            isinstance(finding, dict) and set(finding) == set(_FINDING)
            and all(isinstance(text, str) for text in finding.values()) for finding in data["findings"]):
        if unclean:  # another verifier is only asked if this one did not say
            return [f"{name}: {NOT_CLEAN}, and the rest of the verdict cannot be read" for name in unclean]
        raise ValueError("a verdict that does not have the form it was asked for")
    findings: Sequence[Mapping[str, str]] = data["findings"]
    said = {finding["check"] for finding in findings}
    return [*(f"{name}: {NOT_CLEAN}, and the verifier did not say why" for name in unclean if name not in said), *(
        one_line(f"{finding['check']}: " + (f"{finding['page']}: " if finding["page"] else "") + finding["problem"]
                     + (f" (evidence: {finding['evidence']})" if finding["evidence"] else "")) for finding in findings)]


@dataclass(frozen=True)
class _Seen:
    """A page as it was at one moment. The rest tells apart a page that was changed, and then changed back."""

    sha256: str
    file: int
    changed: int  # when its text, its name or its dates changed last; nobody can set this one back


def _look(wiki: Wiki) -> dict[str, _Seen]:
    found = {}
    for slug, path in pages.files(wiki.vault).items():
        with contextlib.suppress(FileNotFoundError):  # deleted at this moment
            about = path.stat()
            found[slug] = _Seen(state.sha256(path.read_bytes()), about.st_ino, about.st_ctime_ns)
    return found
