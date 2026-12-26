"""The page of an audit in plain language: one HTML file that loads nothing, runs nothing and works without a net."""

from __future__ import annotations

import html
import re
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass

from llm_wiki import pages
from llm_wiki.audit import (
    ADVICE,
    AGAINST,
    FINDINGS,
    MISSING,
    REMARKED,
    Answer,
    Audit,
    Evidence,
    Report,
    caveats,
    remarks,
    split_items,
)
from llm_wiki.audit_style import STYLE
from llm_wiki.log import one_line
from llm_wiki.markup import blocks, inline
from llm_wiki.paths import DERIVED_PREFIX
from llm_wiki.schema import SOURCE
from llm_wiki.state import Wiki

_AT_END = re.compile(r"\s*(?:(?P<link>\[\[[^\[\]|#\n]+\]\])|(?<!`)`(?P<code>[^`\n]+)`(?!`))\s*\Z")
# Only behind the end of a sentence is it certain that a link is no part of it: `The dough needs [[page]].`
_SENTENCE = re.compile(r"[.!?\u2026][)\]\"'\u201d\u2019*]*\s*\Z")
_NO_END = re.compile(r"\b(?:cf|vs|etc|al|no|fig|eq|sec|ch|pp?|approx|ca|see|[a-z])\.\s*\Z", re.IGNORECASE)
# Signs that say how a line looks. `> 0.05` compares two numbers.
_AT_START = re.compile(r"^[ \t]*(?:#{1,6}|[-*+]|>(?!\s*(?:[-+~\u2212\u00b1]?\.?\d|=)))[ \t]+")
_LONG_QUESTION = 360
_NOTHING = re.compile(r"\W*(?:none|n/a)?\W*", re.IGNORECASE)


@dataclass(frozen=True)
class _Section:
    id: str
    title: str
    count: str
    body: str
    kind: str = ""


def render(wiki: Wiki, audit: Audit, question: str, found: Evidence, checked: tuple[Report, Answer] | None) -> str:
    """Return the page. `checked` is None if no question got an answer that counts."""
    page = _Page(wiki, found)
    asked = len(found.answers) + len(found.left_out)
    if checked:
        report, answer = checked
        title, text = inline(answer.title or "The answer", page.link), page.blocks(answer.text)
        sections = page.checked(report, answer, asked)
        origin = "Claude wrote this from the pages of the wiki. No person has checked it" + (
            ", and nobody has checked your code." if answer.parts else ".")
    else:
        title = "No answer that counts"
        none = "None of the questions has an" if asked != 1 else "The question has no"
        text = (f"<p>{none} answer that counts, so there is no report. Nothing was made up to fill the gap. Below is "
                "what was asked, and what became of it.</p>")
        sections, origin = [], "Nothing on this page is from the wiki."
    sections.append(_Section("questions", "The questions", f"{len(found.answers)} of {asked}",
                             page.questions()))
    if checked:
        sections.append(_Section("pages", "The pages behind it", str(len(found.pages)), page.sources()))
    return _FRAME.format(
        title=title, tab=re.sub("<[^>]*>", "", title), name=html.escape(wiki.config.name),
        day=html.escape(audit.started[:10]),
        style=STYLE, asked=_typed(question), text=text,
        meter="".join('<i class="full"></i>' for _ in found.answers) + "<i></i>" * len(found.left_out),
        backing=f"{len(found.answers)} of {asked} question{'s' * (asked != 1)} answered and checked", origin=origin,
        index="".join(f'<li class="{each.kind}"><a href="#{each.id}">{html.escape(each.title)} '
                      f"<span>{each.count}</span></a></li>" for each in sections),
        body="\n".join(f'<section id="{each.id}" class="{each.kind}">\n<h2>{html.escape(each.title)}</h2>\n'
                       f"{each.body}\n</section>" for each in sections), audit=html.escape(audit.id))


class _Page:
    def __init__(self, wiki: Wiki, found: Evidence) -> None:
        self.found = found
        self.names = names(found.pages)
        self.about = _summaries(wiki, found.pages)

    def link(self, slug: str, shown: str, whole: str) -> str:
        """Return a link to where the page is listed below. What is no page behind this audit stays plain text."""
        if slug not in self.names:
            return html.escape(shown or (slug if re.fullmatch(r"[\w-]*[^\W\d][\w-]*", slug) else whole))
        return (f'<a class="cite" href="#page-{html.escape(slug)}" title="{html.escape(slug)}">'
                f"{html.escape(shown or self.names[slug])}</a>")

    def blocks(self, text: str) -> str:
        return blocks(text, self.link)

    def checked(self, report: Report, answer: Answer, asked: int) -> list[_Section]:
        sections = []
        about_code = ("Where the findings touch the code you named. This says what the code does there, and not "
                      "whether it is right.")
        for id_, title, name, about in (("code", "In your code", AGAINST, about_code),
                                        ("missing", "Not in your code", MISSING, "")):
            if name in answer.parts:
                sections.append(self._rows(id_, title, answer.parts[name], about))
        groups, remarked = caveats(self.found, report), remarks(self.found)
        small = sum(len(each) for _, each in remarked)
        if groups or remarked:
            body = "".join("<div>" + ("" if asked == 1 else f"<h3>{html.escape(title)}</h3>")
                           + f'<div class="flow">{self.blocks(text)}</div></div>' for title, text in groups)
            if remarked:  # their text was checked by nobody, so it stays letters
                several = len(self.found.answers) > 1
                body += f'<div><h3>{REMARKED}</h3><div class="flow">' + "".join(
                    f"<p>About: {html.escape(question)}</p>" * several
                    + "<ul>" + "".join(f"<li>{html.escape(text)}</li>" for text in each) + "</ul>"
                    for question, each in remarked) + "</div></div>"
            count = sum(_points(text) for _, text in groups) + small
            sections.append(_Section("caveats", "Keep in mind", str(count), body, "care"))
        sections.append(self._rows("findings", "What the wiki says", report.parts[FINDINGS],
                                   "Each finding with the pages it rests on."))
        if not _NOTHING.fullmatch(report.parts[ADVICE]):
            sections.append(self._rows("advice", "What follows from it", report.parts[ADVICE], ""))
        sections.append(_Section("custody", "How this answer was made", "", _custody(
            asked, len(self.found.answers), small, code=bool(answer.parts))))
        return sections

    def _rows(self, id_: str, title: str, text: str, about: str) -> _Section:
        if _NOTHING.fullmatch(text):
            return _Section(id_, title, "0", "<p>Nothing, as far as Claude could see.</p>")
        items = split_items(text)[0]
        rows = []
        for item in items:
            said, links, places = _parted(item)
            place = "".join(f"<code>{html.escape(code)}</code> " for code in places)
            notes = "".join(self.link(pages.link_target(link[2:-2]), "", link) for link in links)
            rows.append("<li>" + (f'<div class="place">{place}</div>' if place else "")
                        + f"<p>{inline(said, self.link)}</p>" + (f'<div class="notes">{notes}</div>' if notes else "")
                        + "</li>")
        return _Section(id_, title, str(len(items)), (f'<p class="about">{about}</p>' if about else "")
                        + f'<ol class="rows">{"".join(rows)}</ol>')

    def questions(self) -> str:
        answered = (_fold(answer.question, "checked", "", "".join(
            f"<h3>{html.escape(title)}</h3>{self.blocks(text)}" for title, text in answer.draft.sections.items()))
            for answer in self.found.answers)
        # Why there is no answer is short, and has to be seen.
        left_out = (_fold(
            each.question, "does not count" if each.had_one else "no answer", "none",
            f"<p>{html.escape(_sentence(each.why))}</p>", " open") for each in self.found.left_out)
        return "".join([*answered, *left_out])

    def sources(self) -> str:
        return '<ul class="sources">' + "".join(
            f'<li id="page-{html.escape(slug)}"><strong>{html.escape(self.names[slug])}</strong>'
            + (" (an earlier answer that a person filed)" if slug.startswith(DERIVED_PREFIX) else "")
            + (f"<p>{html.escape(self.about[slug])}</p>" if self.about.get(slug) else "")
            + f'<a href="../../../wiki/{"derived/" * slug.startswith(DERIVED_PREFIX)}{html.escape(slug)}.md">'
              f"<code>{html.escape(slug)}.md</code></a></li>" for slug in sorted(self.found.pages)) + "</ul>"


def _typed(question: str) -> str:
    """Return the question as it was typed. The title of the page comes below it, so it has no headings.

    A long one is folded, or the answer would be far down.
    """
    shown = blocks(question, lambda _, __, whole: html.escape(whole), typed=True)
    shown = shown.replace("<h4>", '<p class="head">').replace("</h4>", "</p>")
    if len(question) <= _LONG_QUESTION and question.count("\n") <= _LONG_QUESTION // 40:
        return f'<div class="asked"><p class="label">You asked</p><div class="flow">{shown}</div></div>'
    lines = [line if code else _AT_START.sub("", line, count=1) for line, code in pages.code_parts(question)
             if code in {"", pages.INNER}]
    plain = one_line("\n".join(lines))
    start = plain[:_LONG_QUESTION // 2]
    if len(start) < len(plain):
        start = f"{start.rpartition(' ')[0] or start} \u2026"
    return ('<details class="asked"><summary><span class="label">You asked</span> '
            f'<span class="start">{html.escape(start)}</span></summary><div class="flow">{shown}</div></details>')


def names(slugs: Collection[str]) -> dict[str, str]:
    """Return a short name for each page: `Lee 2020`, and with more words only if two pages would have the same one."""
    short, full = {}, {}
    for slug in slugs:
        full[slug] = _capital(pages.topic(slug).replace("-", " "))
        is_source = slug.startswith(f"{SOURCE}-")
        work = re.match(r"([a-z-]+?)-?(\d{4})(?!\d)-?(.*)", pages.topic(slug)) if is_source else None
        short[slug] = f"{_capital(work[1].replace('-', ' '))} {work[2]}" if work else full[slug]
        full[slug] = f"{short[slug]}, {work[3].replace('-', ' ')}" if work and work[3] else full[slug]
    chosen = {slug: name if [*short.values()].count(name) == 1 else full[slug] for slug, name in short.items()}
    return {slug: name if [*chosen.values()].count(name) == 1 else slug for slug, name in chosen.items()}


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def _sentence(text: str) -> str:
    return f"{_capital(text)}."


def _summaries(wiki: Wiki, slugs: Iterable[str]) -> Mapping[str, str]:
    live = pages.files(wiki.vault)
    fronts = {slug: pages.salvaged(slug, live[slug].read_bytes()).front for slug in slugs if slug in live}
    return {slug: one_line(front["index_summary"]) for slug, front in fronts.items()
            if isinstance(front.get("index_summary"), str)}


def _points(text: str) -> int:
    """Return how many things a text says: its items and its paragraphs."""
    count, after_gap = 0, True
    for line, code in pages.code_parts(text):
        item = re.match(r"\s*(?:[-*+]|\d{1,3}[.)])\s", line)
        count += code == pages.OPENS or (not code and bool(item or (after_gap and re.match(r"\S", line))))
        after_gap = not line.strip()
    return count


def _parted(item: str) -> tuple[str, list[str], list[str]]:
    """Take the links and the places in the code from behind the last sentence of an item."""
    said = item
    links: list[str] = []
    places: list[str] = []
    while match := _AT_END.search(said):
        if match["link"]:
            links.insert(0, match["link"])
        else:
            places.insert(0, match["code"])
        said = said[:match.start()]
    return (said, links, places) if _SENTENCE.search(said) and not _NO_END.search(said) else (item, [], [])


def _custody(asked: int, passed: int, small: int, *, code: bool) -> str:
    count = f"{asked} questions, each about one thing" if asked != 1 else "one question for the wiki"
    rest = "" if passed == asked else f" {asked - passed} got no answer that counts."
    steps = {
        "Split": f"Your question was turned into {count}.",
        "Answered": f"For {_of(passed, asked)} a Claude session read the wiki and wrote an answer.{rest}",
        "Checked": f"A second session compared {'each of these answers' if passed != 1 else 'this answer'} with "
                   "the pages it names, and found nothing in it that misleads."
                   + (f" It made {small} small remark{'s' * (small != 1)}, listed above." if small else ""),
        "Put together": f"A Claude session made the report from {'these answers' if passed != 1 else 'this answer'}"
                        f"{', and read the code you named for the part about it' * code}. A program checked that "
                        "every finding links such a page, and put in all caveats itself.",
    }
    report = "puts the answers together" if passed != 1 else "gives the answer"
    return ('<ol class="custody">' + "".join(f"<li><h3>{name}</h3><p>{text}</p></li>" for name, text in steps.items())
            + f'</ol><p class="unchecked"><strong>What nobody checked:</strong> whether the report {report} well'
              f"{', and whether your code is right' * code}. The wiki says what its sources say, and nothing else.</p>")


def _of(passed: int, asked: int) -> str:
    if passed == asked:
        return "it" if asked == 1 else "each of them"
    return f"{passed} of them"


def _fold(question: str, state: str, kind: str, body: str, shown: str = "") -> str:
    return (f'<details{shown}><summary><span>{html.escape(question)}</span> <span class="state {kind}">{state}</span>'
            f'</summary><div class="flow">{body}</div></details>')


_FRAME = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{tab}</title>
<style>{style}</style>
</head>
<body>
<a class="skip" href="#content">Skip to the answer</a>
<main>
<div class="side">
<div class="claim">
<header class="from"><strong>{name}</strong> <span>Audit of the wiki, {day}</span></header>
{asked}
<h1>{title}</h1>
<aside class="backing" aria-label="How well this is backed">
<div class="chain" aria-hidden="true">{meter}</div>
<strong>{backing}</strong>
<p>{origin}</p>
</aside>
</div>
<nav class="way" aria-label="On this page"><ul>{index}</ul></nav>
</div>
<div class="proof" id="content" tabindex="-1">
<div class="answer flow">{text}</div>
{body}
<footer><p>Audit {audit}. A program made this page.</p></footer>
</div>
</main>
</body>
</html>
"""
