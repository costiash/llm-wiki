"""Looking for what is wrong. Each detector works alone, so one that fails hides nothing the others find."""

from __future__ import annotations

import itertools
import json
import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from functools import cached_property
from typing import Any

from llm_wiki import clock, index, log, pages, schema, signoff, sources, state, status, validate
from llm_wiki.errors import WikiError
from llm_wiki.lint.findings import KINDS, OPEN, REJECTED, Finding, Pass
from llm_wiki.pages import Page
from llm_wiki.paths import DERIVED_PREFIX, SYSTEM_PAGES
from llm_wiki.state import Wiki

NEAR_SHARED = 5  # sources two answers must have in common …
NEAR_PART = 0.3  # … and what part of all their sources that must be
STUB_PARAGRAPHS = 2
STUB_SOURCES_SINCE = 3  # a page is only called a stub when this many sources came later and none added to it
TAG_LIKENESS = 0.75
TAG_LETTERS = 4
# What the history of the wiki calls a decision.
REFUSED, REFUSED_FOR_GOOD, JUDGED = "rejected", "rejected for good", "judged fine"
_SWEEP = "sweep-{}.json"
_SWEEP_FIELDS = ("kind", "pages", "problem", "evidence", "names")

# Phrases that can only mean the wiki itself. `wiki`, `query` or `ingest` alone also occur in sources.
_WIKI_WORDS = [
    r"(?:the )?(?:source|derived)[- ]layer", r"this wiki", r"the wiki(?:'s)?", r"this ingest",
    r"ingested (?:wiki )?(?:sources?|papers?|here)", r"sources? ingested", r"(?:for|time of) ingest",
    r"elsewhere-ingested", r"the charter", r"wikilinks?", r"frontmatter", r"native[- ]frames?", r"focus question",
]


@dataclass
class Look:
    """The wiki as one pass sees it. Each part is read when a detector first needs it, so a damaged file stops only
    the detectors that need that file."""

    wiki: Wiki
    # Answers whose mark a person refused in this pass.
    refused: frozenset[str] = frozenset()
    # Changes that are only thought of: an answer gets a mark if the person says yes.
    supposed: set[str] = field(default_factory=set)

    @cached_property
    def pages(self) -> dict[str, Page]:
        return pages.load_all(self.wiki.vault)

    @cached_property
    def readable(self) -> dict[str, Page]:
        return {slug: page for slug, page in self.pages.items() if not page.error}

    @cached_property
    def hashes(self) -> dict[str, str]:
        return {slug: state.sha256(path.read_bytes()) for slug, path in pages.files(self.wiki.vault).items()}

    @cached_property
    def nameless(self) -> set[str]:
        """The files with a name that no page has. A person has to give them another name first."""
        return {slug for slug in self.pages if self.wiki.schema.of_slug(slug) is None}

    @cached_property
    def deleted(self) -> set[str]:
        """The pages that are gone, by the tool or by hand."""
        gone = {slug for result in self.results for slug in names_in(result, "deleted")}
        return (gone | set(state.load_pages_ledger(self.wiki.vault))) - set(self.pages)

    @cached_property
    def entries(self) -> list[log.LoggedEntry]:
        return log.parse(state.read_log(self.wiki.vault)[1], self.wiki.config.timezone)

    @cached_property
    def results(self) -> list[dict[str, Any]]:
        return state.read_results(self.wiki.vault)

    @cached_property
    def problems(self) -> dict[str, list[validate.Problem]]:
        known = validate.Known.of(self.pages)
        return {slug: validate.check(page, self.wiki.schema, known, self.wiki.config.timezone, page.front)
                for slug, page in self.pages.items() if slug not in self.nameless}

    def of_type(self, *types: str) -> dict[str, Page]:
        return {slug: page for slug, page in self.readable.items()
                if page.front.get("type") in types and slug not in self.nameless}

    @cached_property
    def aggregates(self) -> dict[str, Page]:
        return self.of_type(*(kind.name for kind in self.wiki.config.types))

    @cached_property
    def answers(self) -> dict[str, Page]:
        return self.of_type(schema.DERIVED)

    def time(self, value: object) -> datetime | None:
        try:
            return clock.parse(value, self.wiki.config.timezone)
        except ValueError:
            return None


def linked(page: Page, name: str) -> list[str]:
    """Return the pages a field of the frontmatter names, in its order."""
    value = page.front.get(name)
    value = value.get("path") if isinstance(value, dict) else value
    entries = value if isinstance(value, list) else [value]
    return [link for entry in entries if isinstance(entry, str) for link in pages.wikilinks(entry)]


def run(wiki: Wiki, op_id: str, this: Pass) -> None:
    """Look at the whole wiki, and take in what the readers of the pages wrote down."""
    look = Look(wiki, refused=refused(this))
    found: list[Finding] = []
    try:
        seen = look.hashes  # before the pages are read: a change in between then counts as one after the look
    except OSError:
        seen = {}
    for name, detector in DETECTORS.items():
        try:
            found += list(detector(look))
        except Exception as error:  # noqa: BLE001, PERF203 - any file can hold anything, and the others still look
            found.append(Finding("detector", [], f"looking for {name} failed: {status.describe(error)}", names=[name]))
    found += _swept(look, op_id, this)
    for finding in found:
        finding.seen = {slug: seen[slug] for slug in finding.pages if slug in seen}
        finding.text, *finding.details = map(_readable, [finding.text, *finding.details])
        finding.names = [*map(_readable, finding.names)]
    try:
        gone = look.deleted
    except (WikiError, OSError):  # a file that cannot be read; the detectors have said so
        gone = set()
    this.merge(found, gone)
    this.looked = True


def _readable(text: str) -> str:
    """Return a text that can be written down. The name of a file can hold bytes that are no text."""
    try:
        return text.encode("utf-8", "surrogateescape").decode("utf-8", "backslashreplace")
    except UnicodeEncodeError:  # half a sign, which JSON can hold
        return text.encode("utf-8", "backslashreplace").decode()


def again(wiki: Wiki, this: Pass) -> None:
    """Work out anew which answers cite one that is out of date. A decision about one changes that for others."""
    kept = [finding for finding in this.findings if finding.kind != "stale-by-citation"]
    decided = [finding for finding in this.findings if finding not in kept and finding.state != OPEN]
    look = Look(wiki, refused=refused(this))
    look.supposed |= {finding.pages[0] for finding in kept if finding.kind == "stale" and finding.state == OPEN}
    old = Pass(findings=[finding for finding in this.findings if finding.kind == "stale-by-citation"])
    known = {finding.key: finding for finding in old.findings}
    fresh = [finding for finding in _by_citation(look) if finding.key not in {each.key for each in decided}]
    for finding in fresh:
        finding.number = known[finding.key].number if finding.key in known else this.next()
        finding.seen = known[finding.key].seen if finding.key in known else {}
    this.findings = sorted([*kept, *decided, *fresh], key=lambda finding: finding.number)


def refused(this: Pass) -> frozenset[str]:
    return frozenset(finding.pages[0] for finding in this.findings
                     if finding.kind in {"stale", "stale-by-citation"} and finding.state == REJECTED)


# What the code can see by itself.


def _index(look: Look) -> Iterator[Finding]:
    if index.render(look.pages, look.wiki.schema).encode() != state.read_bytes(look.wiki.vault.index):
        yield Finding("index", [], "index.md does not say what the pages say")


def good_tags(tags: object) -> tuple[list[str], list[str]]:
    """Return the tags a page should have, and what has to change for that.

    A tag that is only a number is dropped: Obsidian accepts none, and a year stands in the name of the page.
    """
    good, changes = [], []
    for tag in tags if isinstance(tags, list) else []:
        text = "-".join(schema.words(tag)) if isinstance(tag, str) else ""
        if isinstance(tag, str) and schema.is_tag(tag):
            text = tag
        elif not schema.is_tag(text):
            changes.append(f"{str(tag)[:60]!r} goes")
            continue
        else:
            changes.append(f"{tag[:60]!r} becomes {text!r}")
        if text not in good:
            good.append(text)
    return good, changes


def _tags(look: Look) -> Iterator[Finding]:
    wrong = {slug: changes for slug, page in look.readable.items() if (changes := good_tags(page.front.get("tags"))[1])
             and not look.wiki.vault.page(slug).is_symlink()}
    if wrong:
        yield Finding("tags", sorted(wrong), f"tags that are no tags, on {len(wrong)} page{'s' * (len(wrong) != 1)}",
                      [f"{slug}: {'; '.join(changes)}" for slug, changes in sorted(wrong.items())])


def _links(look: Look) -> Iterator[Finding]:
    for slug, problems in look.problems.items():
        for problem in problems:
            if problem.about == validate.LINK:
                details = _near(look, slug, problem.target)
                details += [f"a yes takes this whole entry out of ## {schema.TRACES}, because its links are all it is "
                            f"about: {log.one_line(entry.text)}" for entry in pages.traces(look.pages[slug].text)
                            if not entry.code and set(entry.targets) == {problem.target}]
                yield Finding("broken-link", [slug], str(problem), details, [problem.target])


def _near(look: Look, page: str, target: str) -> list[str]:
    """Name live pages that a page may link to, and whose name looks like the one that is missing."""
    answers = page.startswith(DERIVED_PREFIX)
    likely = [slug for slug in look.pages if target and (answers or not slug.startswith(DERIVED_PREFIX)) and (
        slug.endswith(f"-{target}") or likeness(_name(look, slug), _name(look, target)) >= TAG_LIKENESS)]
    return [f"perhaps meant: {', '.join(likely[:3])}"] if likely and target not in look.pages else []


def _name(look: Look, slug: str) -> str:
    """Return what a page is about, without its type, and also if somebody left out the date."""
    types = "|".join(re.escape(kind.type) for kind in look.wiki.schema.kinds)
    return re.sub(rf"^(?:{types})-(?:\d{{4}}-\d{{2}}-\d{{2}}-)?(?=.)", "", slug)


def _front_links(look: Look) -> Iterator[Finding]:
    for slug, problems in look.problems.items():
        if found := [problem for problem in problems if problem.about == validate.FRONT_LINK]:
            yield Finding("front-link", [slug], f"{slug}: links in the frontmatter do not fit",
                          [problem.message for problem in found])
        elif cited := uncollected(look.pages[slug], look.pages):
            yield Finding("front-link", [slug], f"{slug}: 'sources' names no page, and the text cites some",
                          [f"cited in the text: {', '.join(cited)}"])


def uncollected(page: Page, live: Iterable[str]) -> list[str]:
    """Return the sources that the text of a page cites while its `sources` are an empty list."""
    if page.error or page.slug.startswith(f"{schema.SOURCE}-") or page.front.get("sources") != []:
        return []
    there = {slug for slug in live if slug.startswith(f"{schema.SOURCE}-")}
    return [link for link in dict.fromkeys(page.cited) if link in there]


def _form(look: Look) -> Iterator[Finding]:
    for slug, problems in look.problems.items():
        if found := [problem for problem in problems if problem.about == validate.FORM]:
            yield Finding("form", [slug], f"{slug}: does not have the form of a page",
                          [problem.message for problem in found])


CHANGED, DELETED, UNKNOWN = "changed", "deleted", "unknown"


def _outside(look: Look) -> Iterator[Finding]:
    vault = look.wiki.vault
    ledger, files = state.load_pages_ledger(vault), pages.files(vault)
    for slug in sorted({*ledger, *files} - look.nameless):
        if slug not in files:
            yield Finding("outside", [slug], f"{slug}: deleted outside the tool", names=[DELETED])
        elif slug not in ledger:
            yield Finding("outside", [slug], f"{slug}: written, but not by the tool", names=[UNKNOWN])
        elif state.sha256(files[slug].read_bytes()) != ledger[slug]:
            yield Finding("outside", [slug], f"{slug}: changed outside the tool", names=[CHANGED])


def _misplaced(look: Look) -> Iterator[Finding]:
    found = [path.relative_to(look.wiki.vault.root).as_posix() for path in pages.misplaced(look.wiki.vault)]
    if found:
        yield Finding("misplaced", [], f"files in wiki/ that are no page: {status.shorten(found)}. A person moves them "
                      "away or deletes them", names=found)
    if look.nameless:
        forms = ", ".join(f"{kind.slug_form}.md" for kind in look.wiki.schema.kinds)
        names = sorted(look.nameless)
        yield Finding("misplaced", [], f"files in wiki/ with a name no page has: {status.shorten(names)}. A person "
                      f"gives them another name or moves them away; pages are named {forms}", names=names)
    if linked_ := sorted(slug for slug in look.pages if look.wiki.vault.page(slug).is_symlink()):
        yield Finding("misplaced", [], f"pages that are links to other files: {status.shorten(linked_)}. The tool "
                      "cannot change them; a person puts a file in the place of each", names=linked_)


def _changes(look: Look) -> dict[str, list[tuple[datetime, str]]]:
    """Return when the content of each page changed, and by what."""
    changed: dict[str, list[tuple[datetime, str]]] = {}
    for entry in look.entries:
        for line in entry.lines if entry.when else ():
            if entry.when and line.startswith("Updated:"):
                for slug in pages.wikilinks(line):
                    changed.setdefault(slug, []).append((entry.when, f"{entry.operation}: {entry.subject}"))
    for result in look.results:  # the log only knows the minute
        when = look.time(result.get("ended"))
        for slug in names_in(result, "updated") if when else ():
            if when:
                changed.setdefault(slug, []).append((when, f"{result.get('kind')}: {result.get('subject', '')}"))
    return changed


def _stale(look: Look) -> Iterator[Finding]:
    """Find answers that rest on a page whose content changed after they were written."""
    changed = _changes(look)
    judged = {slug: when for result in look.results if result.get("result") == REFUSED
              and result.get("item") == "stale" and (when := look.time(result.get("ended")))
              for slug in names_in(result, "pages")}
    for slug, page in look.answers.items():
        made = look.time(page.front.get("created"))
        if page.front.get("stale") or made is None:
            continue
        since = max(made, judged.get(slug, made))
        newer = {source: max(times) for source in linked(page, "sources")
                 if (times := [each for each in changed.get(source, ()) if each[0] > since])}
        if newer:
            look.supposed |= {slug} - look.refused
            yield Finding("stale", [slug], f"{slug}: written {made:%Y-%m-%d}, and pages it rests on changed later",
                          [f"[[{source}]], {when:%Y-%m-%d %H:%M}, {why}" for source, (when, why) in newer.items()])


def _by_citation(look: Look) -> Iterator[Finding]:
    """Follow the citations from every answer that is out of date to the answers that build on it."""
    out = {slug for slug, page in look.answers.items()
           if page.front.get("stale") or page.front.get(schema.STALE_BY_CITATION)}
    # An answer that has its mark already knows the way to the one that is out of date.
    paths = {slug: [step for step in linked(look.answers[slug], schema.STALE_BY_CITATION) if step in look.answers]
             for slug in sorted(out | (look.supposed & set(look.answers)))}
    todo = sorted(paths, key=lambda slug: len(paths[slug]))
    citing: dict[str, list[str]] = {}
    for slug, page in look.answers.items():
        for cited in linked(page, "derived_citations"):
            citing.setdefault(cited, []).append(slug)
    while todo:
        cited = todo.pop(0)  # the shortest path first
        for slug in citing.get(cited, ()):
            if slug in paths:
                continue
            page = look.answers[slug]
            paths[slug] = [cited, *(step for step in paths[cited] if step not in {slug, cited})]
            if page.front.get("suppress_stale_by_citation"):
                continue
            root = paths[slug][-1]
            yield Finding("stale-by-citation", [slug], f"{slug}: cites {cited}, which is out of date or may be",
                          [f"the way there: {' → '.join([slug, *paths[slug]])}",
                           f"{root}: {look.answers[root].front.get('index_summary')}"], paths[slug])
            if slug not in look.refused:
                todo.append(slug)


def _orphans(look: Look) -> Iterator[Finding]:
    for slug, page in look.aggregates.items():
        # A field or a link that is only written wrong may be all that is missing. That is settled first.
        if _is_unsettled(look, slug) or uncollected(page, look.pages):
            continue
        if not set(linked(page, "sources")) & set(look.pages) and not page.front.get("suppress_stub_deletion"):
            yield Finding("orphan", [slug], f"{slug}: rests on no source", _linking(look, slug))


def _is_unsettled(look: Look, slug: str) -> bool:
    return any(problem.about in {validate.FORM, validate.FRONT_LINK} for problem in look.problems[slug])


def _paragraphs(text: str) -> int:
    """Count the paragraphs. Each item of a list and each row of a table says something of its own."""
    count = 0
    before = ""
    for line in text.split("\n"):
        if line.strip():
            count += not before.strip() or re.match(r"\s*(?:[-*+]\s|\d+[.)]\s|\|)", line) is not None
        before = line
    return count


def _stubs(look: Look) -> Iterator[Finding]:
    made = {slug: when for slug, page in look.of_type(schema.SOURCE).items()
            if (when := look.time(page.front.get("created")))}
    for slug, page in look.aggregates.items():
        rests_on = set(linked(page, "sources")) & set(look.pages)
        if len(rests_on) != 1 or page.front.get("suppress_stub_deletion") or _is_unsettled(look, slug):
            continue
        text = "\n".join(section.text for section in page.sections if section.title == "Across sources")
        born = look.time(page.front.get("created"))
        later = [other for other, when in made.items() if born and when > born and other not in rests_on]
        added = {target for entry in pages.traces(page.text) for target in entry.targets} & set(later)
        if _paragraphs(text) < STUB_PARAGRAPHS and len(later) >= STUB_SOURCES_SINCE and not added:
            yield Finding("stub", [slug], f"{slug}: rests on [[{min(rests_on)}]] alone and says little; {len(later)} "
                          "sources came later, and none added to it", _linking(look, slug), sorted(rests_on))


def _linking(look: Look, slug: str) -> list[str]:
    found = sorted(other for other, page in look.readable.items() if other != slug and slug in page.links)
    return [f"pages that link to it: {', '.join(found) or 'none'}"]


def _near_duplicates(look: Look) -> Iterator[Finding]:
    """Find groups of answers that share most of their sources. Answers filed together cannot cite each other."""
    rests = {slug: frozenset(linked(page, "sources")) for slug, page in sorted(look.answers.items())
             if not {"suppress_merge", "stale", schema.STALE_BY_CITATION} & {name for name, value in page.front.items()
                                                                              if value}}
    says = {slug: {(section.title, " ".join(schema.words(section.text))) for section in look.answers[slug].sections
                   if section.title in {schema.QUESTION, "Factual grounding"} and section.text.strip()}
            for slug in rests}
    group = {slug: {slug} for slug in rests}
    best: dict[frozenset[str], tuple[float, int]] = {}
    for one, other in itertools.combinations(rests, 2):
        shared, together = len(rests[one] & rests[other]), len(rests[one] | rests[other])
        # A few sources in common mean little, unless the two also say or ask the same.
        if not shared or shared / together < NEAR_PART or (shared < NEAR_SHARED and not says[one] & says[other]):
            continue
        best[frozenset({one, other})] = shared / together, shared
        if group[one] is not group[other]:
            group[one] |= group[other]
            for slug in group[other]:
                group[slug] = group[one]
    for members in {id(each): each for each in group.values() if len(each) > 1}.values():
        pair, (part, shared) = max(((pair, found) for pair, found in best.items() if pair <= members),
                                   key=lambda each: each[1])
        yield Finding("near-duplicate", sorted(members), f"{len(members)} answers rest on nearly the same sources",
                      [f"{slug}: {look.answers[slug].front.get('index_summary')}" for slug in sorted(members)]
                      + [f"most alike: {' and '.join(sorted(pair))}, {shared} sources in common ({part:.0%})"])


def _raw(look: Look) -> Iterator[Finding]:
    vault = look.wiki.vault
    for what, names in status.raw_differences(vault, full=True):
        if what != status.MISSING:  # a clone of the project has no PDFs, and that is fine
            yield Finding("raw", [], f"{what}: {status.shorten(names)}", names=names)
    known = {row.page for row in sources.load(vault)}
    if unknown := sorted(slug for slug in look.of_type(schema.SOURCE) if slug not in known):
        yield Finding("raw", unknown, f"pages of sources that are not in raw/: {status.shorten(unknown)}")


def _log(look: Look) -> Iterator[Finding]:
    """Name each page once, in one pass. A page the tool deleted or a question that quotes a link is no riddle."""
    fine = {*look.pages, *SYSTEM_PAGES}
    fine |= {slug for result in look.results for slug in (*names_in(result, "deleted"), *names_in(result, "told"))}
    fine |= {slug for entry in look.entries for line in entry.lines if line.startswith("Deleted:")
             for slug in pages.wikilinks(line)}
    lost: dict[str, str] = {}
    for entry in look.entries:
        for line in entry.lines:
            for slug in pages.wikilinks(line) if not line.startswith("Question:") else ():
                if slug not in fine:
                    lost.setdefault(slug, f"{entry.operation}: {entry.subject}")
    for slug, where in sorted(lost.items()):
        yield Finding("unknown-in-log", [slug], f"[[{slug}]] is not there, and nothing says that it was deleted; the "
                      f"log names it under {where!r}")


def _wiki_words(look: Look) -> Iterator[Finding]:
    types = "|".join(re.escape(kind.type) for kind in look.wiki.schema.kinds)
    phrases = re.compile(rf"\b(?:{'|'.join(_WIKI_WORDS)}|(?:{types}) pages?)\b", re.IGNORECASE)
    fine = {name for result in look.results if result.get("item") == "wiki-words"
            and result.get("result") == JUDGED for name in names_in(result, "names")}
    for slug, page in look.readable.items():
        if page.slug.startswith(f"{schema.DERIVED}-"):
            continue
        parts = [("index_summary", str(page.front.get("index_summary")))]
        # The lines under the traces are the wiki's own record.
        title = "above the first section"
        for line, code in pages.code_lines(page.body):
            heading = None if code else pages.title_of(line)
            title = f"## {heading}" if heading is not None else title
            parts += [(title, line)] if not code and heading is None and title != f"## {schema.TRACES}" else []
        found = list(dict.fromkeys(f"{where}: … {line[max(0, match.start() - 40):match.end() + 40].strip()} …"
                                   for where, line in parts for match in phrases.finditer(line)))
        sign = state.sha256(json.dumps(found).encode())[:16]
        # Once somebody judged that exactly these words are fine, they are not asked about again.
        if found and sign not in fine:
            yield Finding("wiki-words", [slug], f"{slug}: speaks about the wiki itself", found, [sign])


def _checkpoint(look: Look) -> Iterator[Finding]:
    """After a person said that the pages give the focus question away, the next pass has to look at them as a set."""
    answers = [result for result in look.results if result.get("kind") == "checkpoint"
               or (result.get("kind") == "lint" and result.get("result") == "committed")]
    if answers and answers[-1].get("kind") == "checkpoint" and answers[-1].get("result") == "no" \
            and signoff.focus_question(look.wiki.vault):
        yield Finding("focus-set", [], "at the last checkpoint a person said that the pages about the sources let the "
                      "focus question show")


def names_in(result: Mapping[str, Any], name: str) -> list[str]:
    value = result.get(name)
    return [slug for slug in value if isinstance(slug, str)] if isinstance(value, list) else []


DETECTORS: dict[str, Callable[[Look], Iterable[Finding]]] = {
    "the index": _index,
    "tags": _tags,
    "links": _links,
    "links in the frontmatter": _front_links,
    "the form of pages": _form,
    "changes outside the tool": _outside,
    "misplaced files": _misplaced,
    "answers out of date": _stale,
    "answers that cite such answers": _by_citation,
    "pages without a source": _orphans,
    "stubs": _stubs,
    "answers that are nearly the same": _near_duplicates,
    "the files in raw/": _raw,
    "the log": _log,
    "words about the wiki": _wiki_words,
    "the last checkpoint": _checkpoint,
}


# What only somebody who reads the pages can see.


def sweep_file(number: int) -> str:
    return _SWEEP.format(number)


def is_sweep(name: str) -> bool:
    return re.fullmatch(_SWEEP.format(r"\d+").replace(".json", r"\.json"), name) is not None


def _swept(look: Look, op_id: str, this: Pass) -> list[Finding]:
    """Read what the agents wrote that read the pages. What they left out or wrote badly is a finding as well."""
    found: list[Finding] = []
    entries: list[dict[str, Any]] = []
    this.read = []
    for number, part in enumerate(this.parts, 1):
        name = sweep_file(number)
        try:
            data = _read_sweep(look, op_id, name)
            left_out = sorted(set(part) - set(data["read"]) & set(look.pages))
            good, wrong = _entries(look, data["findings"])
        except Exception as error:  # noqa: BLE001 - an agent can write anything
            found.append(Finding("detector", [], f"{name}: {error}" if isinstance(error, ValueError) else
                                 f"reading part {number} of the pages: {status.describe(error)}", names=[name]))
            continue
        entries += good
        if wrong:
            found.append(Finding("detector", [], f"{name} has findings with a wrong form; the others count",
                                 wrong, names=[name]))
        elif left_out:
            found.append(Finding("detector", left_out, f"{name} does not say that these pages were read: "
                                 f"{status.shorten(left_out)}", names=[name]))
        else:
            this.read.append(number)
    try:
        return [*found, *_reported(look, entries)]
    except Exception as error:  # noqa: BLE001 - as with every other detector
        return [*found, Finding("detector", [], f"what the readers found: {status.describe(error)}", names=["sweep"])]


def _entries(look: Look, entries: list[Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """Return the findings of one reader that count, and what is wrong with the others.

    A page that was deleted since the reader saw it takes only itself out.
    """
    good, wrong = [], []
    for number, entry in enumerate(entries, 1):
        if isinstance(entry, dict) and _texts(entry.get("pages")) and look.deleted & set(entry["pages"]):
            left = [slug for slug in entry["pages"] if slug not in look.deleted]
            if not left or entry.get("kind") == "duplicate" or (entry.get("kind") == "own-page" and len(left) < 2):
                continue
            entry = {**entry, "pages": left}  # noqa: PLW2901 - it is the same entry
        if why := _entry_problem(look, entry):
            wrong.append(f"finding {number}: {why}")
        else:
            good.append({"pages": [], **entry})
    return good, wrong


def _read_sweep(look: Look, op_id: str, name: str) -> dict[str, list[Any]]:
    path = state.staging_folder(look.wiki.vault, op_id) / name
    if path.is_symlink() or not path.is_file():
        raise ValueError("nobody has read this part of the pages yet")
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict) or set(data) != {"read", "findings"} or not _texts(data["read"]) or not isinstance(
            data["findings"], list):
        raise ValueError('it must have the form {"read": ["<page>", …], "findings": […]}')
    return data


def _texts(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(each, str) for each in value)


def _entry_problem(look: Look, entry: object) -> str | None:  # noqa: C901, PLR0911 - rule by rule
    if not isinstance(entry, dict) or not {"kind", "problem"} <= set(entry) <= set(_SWEEP_FIELDS):
        return f"it must have the fields {', '.join(_SWEEP_FIELDS)}; the last two can be left out"
    entry = {"pages": [], **entry}
    kind = KINDS.get(entry["kind"]) if isinstance(entry["kind"], str) else None
    if kind is None or not kind.swept:
        return f"'kind' must be one of: {', '.join(name for name, kind in KINDS.items() if kind.swept)}"
    if not _texts(entry["pages"]) or not _texts(entry.get("names", [])):
        return "'pages' and 'names' must be lists of names"
    if not isinstance(entry["problem"], str) or not entry["problem"].strip() or not isinstance(
            entry.get("evidence", ""), str):
        return "'problem' and 'evidence' must be text"
    if unknown := sorted(set(entry["pages"]) - set(look.pages)):
        return f"there is no page {', '.join(unknown)}"
    if any(slug.startswith(f"{schema.DERIVED}-") for slug in entry["pages"]):
        return "only pages of the source layer count here"
    names: list[str] = entry.get("names", [])
    count = len(set(entry["pages"]))
    if entry["kind"] == "tag-synonyms" and (len(names) != 2 or names[0] == names[1] or not all(
            map(schema.is_tag, names))):
        return "'names' must hold the two tags, first the one to keep"
    if entry["kind"] == "own-page" and (len(names) != 1 or not names[0].strip() or count < 2):
        return "'names' must hold the name of the thing, and 'pages' two or more pages that deal with it"
    if entry["kind"] == "duplicate" and (count != 2 or not set(entry["pages"]) <= set(look.aggregates)):
        return "'pages' must hold the two pages, and neither can be the page of a source"
    if not count and entry["kind"] not in {"tag-synonyms", "focus-set"}:
        return "'pages' is empty"
    return None


def _together(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Make one entry of those that want a page for the same thing: two readers can see it on their pages."""
    things: dict[str, dict[str, Any]] = {}
    for entry in entries:
        if entry["kind"] == "own-page":
            same = things.setdefault(name_key(entry["names"][0]), {**entry, "pages": []})
            same["pages"] = [*same["pages"], *entry["pages"]]
    return [*(entry for entry in entries if entry["kind"] != "own-page"), *things.values()]


def _reported(look: Look, entries: list[dict[str, Any]]) -> Iterator[Finding]:
    """Yield what the readers found, without what a person has decided about before."""
    focus = signoff.focus_question(look.wiki.vault) is not None
    fine = {frozenset(pair) for pair in look.wiki.config.tag_aliases_ok}
    never = {name_key(name) for result in look.results if result.get("result") == REFUSED_FOR_GOOD
             for name in names_in(result, "names")}
    used = tags_in_use(look)
    for entry in _together(entries):
        kind, found, names = entry["kind"], sorted(set(entry["pages"])), entry.get("names", [])
        if KINDS[kind].focus and not focus:
            continue
        if kind == "tag-synonyms":
            if frozenset(names) in fine or not all(name in used for name in names):
                continue
            found = sorted(used[names[1]])
        elif kind == "own-page":
            found = [slug for slug in found if not look.pages[slug].front.get("suppress_in_prose_promotion")]
            names = [log.one_line(names[0])]
            if len(found) < 2 or name_key(names[0]) in never:
                continue
        elif kind == "duplicate":
            found.sort(key=lambda slug: (look.time(look.pages[slug].front.get("created")) or datetime.max.replace(
                tzinfo=clock.zone("UTC")), slug))
            if any(look.pages[slug].front.get("suppress_merge") for slug in found):
                continue
            names = []
        else:
            names = []
        label = f"{' and '.join(names)}: " if names else f"{', '.join(found)}: " if found else ""
        details = [log.one_line(entry["evidence"])] if entry.get("evidence") else []
        details += [f"on: {', '.join(found)}"] if names and found else []
        yield Finding(kind, found, label + log.one_line(entry["problem"]), details, names, swept=True)


def name_key(name: str) -> str:
    return " ".join(schema.words(name.casefold()))


# Tags. The tool says which ones look alike, and whoever reads the pages says which ones mean the same.


def tags_in_use(look: Look) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for slug, page in look.readable.items():
        tags = page.front.get("tags")
        for tag in dict.fromkeys(tag for tag in tags if isinstance(tag, str)) if isinstance(tags, list) else ():
            found.setdefault(tag, []).append(slug)
    return dict(sorted(found.items()))


def alike(look: Look) -> list[tuple[str, str]]:
    """Return the pairs of tags whose spelling is close, without the ones a person allowed."""
    fine = {frozenset(pair) for pair in look.wiki.config.tag_aliases_ok}
    tags = [tag for tag in tags_in_use(look) if len(tag) >= TAG_LETTERS]
    # Only tags that begin alike or share a word are compared: every tag with every other takes minutes.
    boxes: dict[str, list[str]] = {}
    for tag in tags:
        for key in {tag[:3], *(word[:5] for word in tag.split("-") if len(word) >= TAG_LETTERS)}:
            boxes.setdefault(key, []).append(tag)
    pairs = {(min(pair), max(pair)) for box in boxes.values() for pair in itertools.combinations(box, 2)}
    return sorted(pair for pair in pairs if frozenset(pair) not in fine and not _numbered(*pair)
                  and (likeness(*pair) >= TAG_LIKENESS or _same_words(*pair)))


def _numbered(one: str, other: str) -> bool:
    """bfi-10 and bfi-44 are two things, and so are 1970s and 1980s."""
    return one != other and re.sub(r"\d+", "#", one) == re.sub(r"\d+", "#", other)


def _same_words(one: str, other: str) -> bool:
    return Counter(word[:5] for word in one.split("-")) == Counter(word[:5] for word in other.split("-"))


def likeness(one: str, other: str) -> float:
    """Return how much of the longer text stays when one is typed over into the other, from 0 to 1."""
    longest = max(len(one), len(other), 1)
    if min(len(one), len(other)) / longest < TAG_LIKENESS:
        return 0.0
    before = list(range(len(other) + 1))
    for row, letter in enumerate(one, 1):
        now = [row]
        for column, against in enumerate(other, 1):
            now.append(min(before[column] + 1, now[-1] + 1, before[column - 1] + (letter != against)))
        before = now
    return 1 - before[-1] / longest
