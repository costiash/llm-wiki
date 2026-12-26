"""An audit: a question of the project, split into several for the wiki, and a report on what came back.

A session in the project writes the drafts, and it can write everything in the folder of its audit. So no file in there
counts for anything. Each step reads the checked answers again, which that session cannot change, and repeats the checks
of the steps before it. What must not be lost or changed, the session never gets to write: the code puts the caveats of
the answers, the questions without an answer and the list of sources into the report itself.
"""

from __future__ import annotations

import contextlib
import re
import uuid
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from llm_wiki import clock, pages, praise, prose, protocol, state
from llm_wiki.ask import record, view
from llm_wiki.ask.draft import Verified, clean
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.log import links, one_line
from llm_wiki.named import Named, flat
from llm_wiki.pages import Page
from llm_wiki.paths import Vault
from llm_wiki.schema import SOURCE
from llm_wiki.state import Wiki

MOST = 5  # questions of one audit
# What the session writes, and what the tool makes of it.
QUESTION, QUESTIONS, REPORT, ANSWER = "question.md", "questions.txt", "report.md", "answer.md"
WHOLE_REPORT, WHOLE_ANSWER, PAGE = "whole-report.md", "whole-answer.md", "page.html"
SHORT, FINDINGS, ADVICE, CAVEATS, SOURCES = "Executive answer", "Findings", "Recommendations", "Caveats", "Sources"
REMARKED = "Small remarks of the sessions that checked the answers (nobody has checked these remarks)"
AGAINST, MISSING = "Against the referenced code", "Not addressed by the code"
NOT_ASKED = "in this audit it was never asked, the wiki could not take it, or its record cannot be read"
_TITLE = "the title"
_NONE = re.compile(r"\W*(?:none|n/a)\W*", re.IGNORECASE)
_ITEM = re.compile(r"[ \t]*(?:[-*+]|\d{1,3}[.)])[ \t]+(?=\S)")  # `2020.` is a year
# What cannot go on a sentence in the next line: a heading, a quote, a rule, a table or an empty item.
_NO_TEXT = re.compile(r"\s*(?:#{1,6}(?:\s|$)|>|\||(?:[-*_=]\s*){3,}$|(?:[-*+=]|\d{1,9}[.)])\s*$)")
_PATH = re.compile(r"(?<![\w/.-])/?(?:[\w.@+-]{1,80}/){0,20}[\w.@+-]{0,80}\w/?")
_CODE_FILE = re.compile(r"[\w.-]*\w\.(?:py|pyi|ipynb|js|jsx|mjs|ts|tsx|vue|java|kt|scala|go|rs|rb|php|pl|c|h|cc|cpp"
                        r"|hpp|cs|swift|r|jl|lua|sh|bash|sql|css|scss|html|ya?ml|toml|json|tf|gradle)")
_PLACE = re.compile(r"([^\s:]+)(?::(\d{1,7})(?:-(\d{1,7}))?)?")


@dataclass(frozen=True)
class LeftOut:
    """A question that got no answer that counts."""

    question: str
    why: str
    ask: str = ""  # empty if it was never asked
    had_one: bool = False  # whether there was an answer, but it does not count any more


@dataclass(frozen=True)
class Evidence:
    """What an audit rests on: the answers whose receipts are right."""

    answers: Sequence[Verified]
    left_out: Sequence[LeftOut]

    @cached_property
    def pages(self) -> set[str]:
        """The pages that an answer rests on, or that it names in its caveats."""
        return {slug for answer in self.answers for slug in answer.receipt.pages}

    @cached_property
    def grounds(self) -> set[str]:
        """The pages that say what the answers say."""
        texts = (f"{answer.draft.factual_grounding}\n\n{answer.draft.synthesis}" for answer in self.answers)
        return {link for text in texts for link in pages.wikilinks(text)} & self.pages

    @cached_property
    def text(self) -> str:
        """What the answers say. The questions were written by the session of the audit, so they prove nothing."""
        return "\n\n".join(answer.draft.body("") for answer in self.answers)

    @cached_property
    def named(self) -> Named:
        """The works and addresses that the answers name, and the works that their pages are about."""
        slugs = (re.match(rf"{SOURCE}-([a-z-]+?)-?(\d{{4}})(?!\d)", slug) for slug in self.pages)
        return Named(self.text, frozenset((match[1], match[2]) for match in slugs if match))


@dataclass(frozen=True)
class Audit:
    id: str
    started: str
    folder: Path

    def read(self, name: str) -> str:
        """Return a file that the session of the audit wrote."""
        path = self.folder / name
        data = None if path.is_symlink() else state.read_bytes(path)
        try:
            text = clean((data or b"").decode().replace("\r\n", "\n").replace("\r", "\n"))
        except UnicodeDecodeError:
            raise RefusedError(f"{path} is {pages.NOT_UTF8}") from None
        if not text:
            raise RefusedError(f"write {path} first; it is missing or empty")
        return text

    def questions(self) -> list[str]:
        """Return the questions that the session split its question into."""
        found = list(dict.fromkeys(line for text in self.read(QUESTIONS).split("\n") if (line := one_line(text))))
        if len(found) > MOST:
            raise RefusedError(f"an audit has at most {MOST} questions, and {QUESTIONS} has {len(found)}")
        return found

    def expects(self, question: str) -> None:
        """Refuse a question that is not among them."""
        if question not in self.questions():
            raise RefusedError(f"this question is not in {self.folder / QUESTIONS}, where every question of the audit "
                               f"stands on a line of its own, word for word: {question}")


@dataclass(frozen=True)
class Report:
    """The checked parts of a report."""

    title: str
    parts: Mapping[str, str]

    @property
    def own_caveats(self) -> str:
        return "" if _NONE.fullmatch(self.parts[CAVEATS]) else self.parts[CAVEATS]

    @property
    def cited(self) -> set[str]:
        return {link for text in self.parts.values() for link in pages.wikilinks(text)}


@dataclass(frozen=True)
class Answer:
    title: str
    text: str
    parts: Mapping[str, str]  # what it says about the code, if it does


def begin(wiki: Wiki) -> Audit:
    now = wiki.now()
    audit = f"{now:%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"
    folder = _home(wiki.vault) / audit
    folder.mkdir(parents=True)
    started = clock.stamp(now)
    state.replace_file(folder / "audit.json", state.dump_json({"started": started}))
    return Audit(audit, started, folder)


def _home(vault: Vault) -> Path:
    with contextlib.suppress(OSError, RuntimeError):  # RuntimeError: a link to itself, before Python 3.13
        if not vault.audits.is_symlink() and vault.audits.resolve() == vault.root.resolve() / ".work" / "audits":
            return vault.audits
    raise WikiError(f"{vault.audits} is a link, and audits stay in the folder of the wiki. A person has to "
                        "remove it")


def load(vault: Vault, audit: str) -> Audit:
    if not record.ID.fullmatch(audit):
        raise WikiError(f"{one_line(audit)[:60]!r} is not the id of an audit, such as 20260102-030405-abcdef")
    folder = _home(vault) / audit
    if folder.is_symlink() or not folder.is_dir():
        raise RefusedError(f"there is no audit {audit}")
    path = folder / "audit.json"
    started = state.load_object(path).get("started")
    if not isinstance(started, str) or not re.fullmatch(r"[0-9T:+-]{10,40}", started):
        raise WikiError(f"{path} is damaged. Begin a new audit")
    return Audit(audit, started, folder)


def begin_question(wiki: Wiki, audit: Audit, question: str) -> None:
    """Refuse a question that the audit cannot take. Asked again and again, one would lose its caveats at some point."""
    for asked in record.asked_for(wiki.vault, audit.id):
        audit.expects(asked.question)
        if asked.question == question:
            ask = view.wait(wiki, asked.id, 0)
            if not ask.ended:
                raise RefusedError(f"this question is being answered already; wait for {ask.id}")
            if isinstance(_what_came(wiki, ask), Verified):
                raise RefusedError(f"this question has a checked answer already: {ask.id}")
    audit.expects(question)


def evidence(wiki: Wiki, audit: Audit) -> Evidence:
    """Read the answers of an audit anew. Only a receipt that is right makes one count."""
    found: dict[str, Verified | LeftOut] = {
        question: LeftOut(question, NOT_ASKED) for question in audit.questions()}
    for asked in record.asked_for(wiki.vault, audit.id):
        audit.expects(asked.question)  # or one that was asked could vanish without a word
        ask = view.wait(wiki, asked.id, 0)
        if not ask.ended:
            raise RefusedError(f"the question {ask.id} is still being answered; wait for it first: {ask.question}")
        came = _what_came(wiki, ask)
        if isinstance(came, Verified) or not isinstance(found[ask.question], Verified):
            found[ask.question] = came
    return Evidence([each for each in found.values() if isinstance(each, Verified)],
                    [each for each in found.values() if isinstance(each, LeftOut)])


def _what_came(wiki: Wiki, ask: record.Ask) -> Verified | LeftOut:
    if ask.state == protocol.REFUSED:
        return LeftOut(ask.question, protocol.REASONS[ask.reason], ask.id)
    try:
        answer = record.load_answer(wiki.vault, ask.id)
    except WikiError:
        return LeftOut(ask.question, "the answer is not the one that was checked", ask.id, had_one=True)
    live = pages.files(wiki.vault)
    changed = sorted(slug for slug, seen in answer.receipt.pages.items()
                     if slug not in live or state.sha256(live[slug].read_bytes()) != seen)
    if changed or answer.question != ask.question:
        return LeftOut(ask.question, f"pages it rests on have changed since it was checked: {', '.join(changed)}",
                       ask.id, had_one=True)
    return answer


# The drafts


def checked_report(wiki: Wiki, audit: Audit, found: Evidence) -> Report:
    text = audit.read(REPORT)
    if not found.answers:
        raise RefusedError("no question of this audit has a checked answer, so there is nothing to report")
    title, start, parts, titles = _sections(text)
    report = Report(title, parts)
    if titles != [SHORT, FINDINGS, ADVICE, CAVEATS]:
        problems = [_wrong_sections([SHORT, FINDINGS, ADVICE, CAVEATS], titles)]
    else:
        problems = [*_wrong_in_report(wiki, found, start, report)]
    if problems:
        raise RefusedError(f"{audit.folder / REPORT} does not pass", dict.fromkeys(problems))
    return report


def _sections(text: str) -> tuple[str, str, dict[str, str], list[str]]:
    """Return the title, what stands between it and the first section, the sections, and their titles in order."""
    lines = list(pages.code_lines(text))
    first = next((place for place, (line, code) in enumerate(lines) if not code and pages.title_of(line) is not None),
                 len(lines))
    start = "\n".join(line for line, _ in lines[:first])
    title = re.match(r"\s*# ([^\n]*)", start)
    found = Page("text", text, {}, text).sections
    return title[1].strip() if title else "", (start[title.end():] if title else start).strip(), {
        each.title: each.text.strip() for each in found}, [each.title for each in found]


def _wrong_sections(wanted: Sequence[str], titles: Sequence[str]) -> str:
    return (f"it has to have these sections, with ## and in this order, and no others: {', '.join(wanted) or 'none'}. "
            f"It has: {', '.join(titles) or 'none'}. The tool itself adds the caveats of the answers and the sources")


def _wrong_in_report(wiki: Wiki, found: Evidence, start: str, report: Report) -> Iterator[str]:
    parts = report.parts
    if start:
        yield f"nothing but a title may stand above ## {SHORT}"
    for title, text in {_TITLE: report.title, **parts}.items():
        yield from (f"{title}: {problem}" for problem in _wrong_words(wiki, found, text))
        yield from (f"{title}: {_PRAISE}: {_cut(clause)}" for clause in praise.find(
            text, answer=title != FINDINGS, said=found.text))
    if not parts[SHORT] or _NONE.fullmatch(parts[SHORT]):
        yield f"{SHORT}: it says nothing"
    yield from _uncited(found, FINDINGS, parts[FINDINGS])
    if not _NONE.fullmatch(parts[ADVICE]):
        yield from _uncited(found, ADVICE, parts[ADVICE])
    if not parts[CAVEATS]:
        yield f"{CAVEATS}: it is empty. Write None if you have none of your own"


_PRAISE = "nobody has checked the code, so do not say that it is right"


def _uncited(found: Evidence, title: str, text: str) -> Iterator[str]:
    items, others = split_items(text)
    if others:
        yield (f"{title}: it has to be a list, each item one paragraph with a link, and nothing in between. This does "
               f"not fit: {_cut(others[0])}")
    if not items:
        yield f"{title}: there is no item in it"
    yield from (f"{title}: no page that says what the answers say is linked in this item: {_cut(item)}"
                for item in items if not found.grounds & {*pages.wikilinks(item)})


def _wrong_words(wiki: Wiki, found: Evidence, text: str) -> Iterator[str]:
    """Yield what cannot stand anywhere in a report or an answer."""
    live = pages.files(wiki.vault)
    yield from prose.odd(wiki, text, live)
    yield from (f"{link} is not a page that an answer of this audit rests on"
                for link in pages.wikilinks(text, images=True) if link not in found.pages)
    lines = list(pages.code_lines(text))
    if any(fenced for _, fenced in lines):
        yield "no blocks of code in there"
    yield from (f"no headings within a section: {_cut(line)}" for line, fenced in lines
                if not fenced and re.match(r"[ \t>*+-]*#{3,6}(?:\s|$)", line))
    outside = "\n".join("" if fenced else line for line, fenced in lines)
    yield from (f"a page is not cited within code: {_cut(link)}" for span in pages.code_spans(outside)
                for link in pages.WHOLE_LINK.findall(span) if _is_name(wiki, re.split(r"[|#\]]", link[2:])[0]))
    yield from (f"only pages of the wiki are linked, in double brackets: {_cut(link)}"
                for link in re.findall(r"\]\([^)\n]{0,200}\)?", pages.without_code(outside)))
    yield from found.named.others(outside)
    yield from (f"there is no page {word}"
                for word in re.findall(r"(?<![\w-])[A-Za-z][A-Za-z0-9]*-[A-Za-z0-9-]*\d{4}[A-Za-z0-9-]*", flat(outside))
                if word not in live and word not in found.text and _is_name(wiki, word.lower()))


def _is_name(wiki: Wiki, word: str) -> bool:
    return wiki.schema.of_slug(pages.link_target(word)) is not None


def split_items(text: str) -> tuple[list[str], list[str]]:
    """Return the items of a list, and the lines that belong to none. An item in an item counts as one of its own."""
    items: list[str] = []
    others: list[str] = []
    after_gap = True
    for line in text.split("\n"):
        if match := _ITEM.match(line):
            if _NO_TEXT.match(line) or _NO_TEXT.match(rest := line[match.end():]) or _ITEM.match(rest):
                others.append(line)
            items.append(line[match.end():].strip())
        elif line.strip() and (after_gap or _NO_TEXT.match(line)):
            others.append(line)
        elif line.strip():
            items[-1] += f"\n{line.strip()}"
        after_gap = not line.strip() or (after_gap and not items)
    return items, others


def _cut(text: str) -> str:
    flat = one_line(text)
    return f"`{flat[:80]}{'…' * (len(flat) > 80)}`"


# The answer in the words of the project


def checked_answer(wiki: Wiki, audit: Audit, found: Evidence, report: Report) -> Answer:
    question = audit.read(QUESTION)
    title, start, parts, titles = _sections(audit.read(ANSWER))
    answer = Answer(title, start, parts)
    about_code = names_code(wiki.vault, question)
    if titles != [AGAINST, MISSING] and (about_code or titles):
        problems = [_wrong_sections([AGAINST, MISSING] if about_code else [], titles)]
    else:
        problems = [*_wrong_in_answer(wiki, found, question, report, answer)]
    if problems:
        raise RefusedError(f"{audit.folder / ANSWER} does not pass", dict.fromkeys(problems))
    return answer


def _wrong_in_answer(wiki: Wiki, found: Evidence, question: str, report: Report, answer: Answer) -> Iterator[str]:
    for title, text in {_TITLE: answer.title, "the answer": answer.text, **answer.parts}.items():
        yield from (f"{title}: {problem}" for problem in _wrong_words(
            wiki, found, _without_places(wiki.vault, question, text)))
        yield from (f"{title}: {_PRAISE}: {_cut(clause)}" for clause in praise.find(
            text, answer=True, code=title in answer.parts, said=found.text))
        if new := {*pages.wikilinks(text)} - report.cited:
            yield f"{title}: the report does not cite these: {links([*new])}"
    if not pages.wikilinks(answer.text):
        yield "the answer: it links no page that the report rests on"
    for title, text in answer.parts.items():
        items, others = split_items(text)
        if _NONE.fullmatch(text):
            continue
        if others or not items:
            yield (f"{title}: a list, each item one paragraph, or None if there is nothing"
                   + (f". This does not fit: {_cut(others[0])}" if others else ""))
        yield from (f"{title}: each item links a page that says so. This does not: {_cut(item)}" for item in items
                    if not pages.wikilinks(item))
        if title == AGAINST:
            yield from (f"{title}: each item names the place in the code in `backticks`: a file of "
                        f"the project, with a line if you like (`src/x.py:12`), or words from the code in the "
                        f"question. This does not: {_cut(item)}" for item in items
                        if pages.wikilinks(item) and not any(_is_place(wiki.vault, question, span)
                                                                for span in pages.code_spans(item)))


def _without_places(vault: Vault, question: str, text: str) -> str:
    """Return a text without the places in the code. They are the person's words, or names of files."""
    for span in {*pages.code_spans(text)}:
        if _is_place(vault, question, span):
            text = text.replace(f"`{span}`", "` `")
    return text


def _is_place(vault: Vault, question: str, span: str) -> bool:
    """Return whether a piece of code says where in the code: a file, a line of a file, or words from the question."""
    match = _PLACE.fullmatch(span.strip())
    path = _in_project(vault, match[1]) if match else None
    if match is None or path is None or not path.is_file():
        return _is_quoted(question, span.strip())
    first, last = match[2] or 1, match[3] or match[2] or 1
    return match[2] is None or 0 < int(first) <= int(last) <= len(path.read_bytes().splitlines())


def _is_quoted(question: str, words: str) -> bool:
    """Return whether these are whole words from the code in a question. A plain word outside of it is no code."""
    code = [*pages.code_spans(question), *(line for line, fenced in pages.code_lines(question) if fenced)]
    places = [question] if re.search(r"[^\w\s]|\d", words) else code
    whole = re.compile(rf"(?<![\w./-]){re.escape(words)}(?![\w/-])")
    return len(words) > 1 and any(whole.search(place) for place in places)


def names_code(vault: Vault, question: str) -> bool:
    """Return whether a question holds code, or names a file with code or anything that is in the project."""
    if pages.code_spans(question) or any(code for _, code in pages.code_lines(question)):
        return True
    for name in _PATH.findall(question):
        path = _in_project(vault, name)
        if _is_code_file(name.rpartition("/")[2]) or (path and ("/" in name or path.is_file())):
            return True
    return False


def _is_code_file(name: str) -> bool:
    """Return whether a name can only be that of a file with code. Node.js is none, and neither is a.c."""
    return len(name.partition(".")[0]) > 1 and bool(_CODE_FILE.fullmatch(name)) and not re.fullmatch(
        r"[A-Z]\w*\.js|(?:node|vue|next|nuxt|three|react|express|ember|backbone|chart|moment|d3)\.js", name)


def _in_project(vault: Vault, name: str) -> Path | None:
    """Return a file or folder of the project that is not the project itself and not in the wiki."""
    root = vault.root.resolve().parent
    with contextlib.suppress(OSError, ValueError, RuntimeError):
        path = (root / name).resolve()
        if path.exists() and root in path.parents and not {vault.root.resolve()} & {path, *path.parents}:
            return path
    return None


# What the tool makes of the drafts


def caveats(found: Evidence, report: Report) -> list[tuple[str, str]]:
    """Return all caveats in groups, each with what it belongs to: a question, or nothing if there is only one group."""
    groups = [(answer.question, answer.draft.caveats) for answer in found.answers
              if answer.draft.caveats and not _NONE.fullmatch(answer.draft.caveats)]
    if found.left_out:
        groups.append(("Questions without an answer that counts", "\n".join(
            f"- {pages.on_one_line(each.question)} ({each.why})" for each in found.left_out)))
    if report.own_caveats:
        groups.append(("On the whole", report.own_caveats))
    return groups


def remarks(found: Evidence) -> list[tuple[str, list[str]]]:
    """Return what the verifiers remarked about the answers that count, each with the question it belongs to."""
    return [(answer.question, [remark.told for remark in answer.remarks]) for answer in found.answers if answer.remarks]


def _caveats_text(found: Evidence, report: Report) -> str:
    groups = caveats(found, report)
    if said := remarks(found):
        several = len(found.answers) > 1  # then it has to be clear which answer they are about
        groups.append((REMARKED, "\n\n".join(
            f"About: {_as_plain(one_line(question))}\n\n" * several
            + "\n".join(f"- {_as_plain(remark)}" for remark in each) for question, each in said)))
    return "\n\n".join(f"### {pages.on_one_line(title)}\n\n{text}" for title, text in groups) or "None"


def _as_plain(text: str) -> str:
    """Return text that no program takes for Markdown or HTML. What a verifier remarks was checked by nobody."""
    text = re.sub(r"([\\`*_\[\]<>|~%!#@]|:(?=//))", r"\\\1", text)
    text = re.sub(r"\b(www)\.", r"\1\\.", text, flags=re.IGNORECASE)  # some programs make links of bare addresses
    return re.sub(r"^(\d*)([-+.)=])", r"\1\\\2", text)


def whole_report(found: Evidence, report: Report) -> str:
    body = "".join(f"\n## {title}\n\n{report.parts[title] if title != CAVEATS else _caveats_text(found, report)}\n"
                   for title in (SHORT, FINDINGS, ADVICE, CAVEATS))
    cited = report.cited | {slug for answer in found.answers for slug in pages.wikilinks(answer.draft.caveats)}
    return f"# {report.title or 'Report'}\n{body}\n## {SOURCES}\n\n" + "".join(
        f"- [[{slug}]]\n" for slug in sorted(cited & found.pages))


def whole_answer(found: Evidence, report: Report, answer: Answer) -> str:
    return f"# {answer.title or 'Answer'}\n\n{answer.text}\n" + "".join(
        f"\n## {title}\n\n{text}\n" for title, text in {**answer.parts, CAVEATS: _caveats_text(found, report)}.items())
