"""What an ingest and a filed answer must hold besides correct pages, and the parts of them the tool writes itself."""

from __future__ import annotations

import json
import os
import re
from collections import Counter
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from llm_wiki import clock, log, pages, queue, schema, signoff, sources, state, validate
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.pages import Page
from llm_wiki.paths import SYSTEM_PAGES
from llm_wiki.state import Operation, Wiki
from llm_wiki.tx import Change, Changes

DISPOSITIONS = "dispositions.json"
LINT = "lint"  # the kind of operation
GUIDANCE_FILES = ("ingest.md", "query.md")  # what lint may add lines to; selection.md is what a person signs off
GUIDANCE_DRAFTS = {f"guidance-{name}": name for name in GUIDANCE_FILES}
UPDATE, TRACE, SKIP = "update", "trace", "skip"
_CHOICES = (UPDATE, TRACE, SKIP)
_DATE = re.compile(r"-(\d{4}-\d{2}-\d{2})-")
PARTIAL = "PARTIAL"
_REPAIR = f"A person has to repair it; until then put it under '{SKIP}'"
# What Obsidian leaves behind after Enter at the end of a list. A number alone can be the end of a sentence.
_EMPTY = re.compile(r"\s*[-*+](?:\s+\[ \])?\s*")
_NEW_PAGE = "If the draft is a new page, give it another name instead"
_LINK = "is a link to another file, and the tool changes no file through a link"


class LivePageError(RefusedError):
    """Something is wrong with a live page that no draft can put right, so it is nobody's failed round."""


@dataclass(frozen=True)
class Verifier:
    good: str
    small: str  # small things only: the page may be written
    bad: str

    @property
    def verdicts(self) -> tuple[str, str, str]:
        return self.good, self.small, self.bad


VERIFIERS = {
    "coverage-verifier": Verifier("PASS", PARTIAL, "FAIL"),
    "neutrality-auditor": Verifier("CLEAN", "MINOR", "DRIFT"),
    "citation-verifier": Verifier("PASS", PARTIAL, "FAIL"),
}


@dataclass
class Prepared:
    """Staging as the tool completed it."""

    files: dict[str, bytes]
    problems: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Staging:
    """What the checks look at: every staged page with the live page it replaces, and the names of all live pages."""

    pages: Mapping[str, tuple[Page, Page | None]]
    files: Mapping[str, bytes]
    live: frozenset[str]

    @property
    def new(self) -> list[str]:
        return [slug for slug, (_, before) in self.pages.items() if before is None]

    def refused(self, operation: Operation) -> list[str]:
        """Return the drafts that cannot stand under the name they have, and are no copies of live pages."""
        drafts = [name.removesuffix(".md") for name in self.files if name.endswith(".md")]
        return [slug for slug in drafts if slug not in self.pages and slug not in operation.base]


class Plain:
    """An operation without rules of its own."""

    verifiers: tuple[str, ...] = ()
    # What to do when a verifier found something that keeps the pages from being written.
    repair = "Repair the drafts, then `op validate` and `op verify`"

    def is_extra(self, name: str) -> bool:  # noqa: ARG002
        """Return whether a file in staging is no page, and belongs there."""
        return False

    def can_drop(self, operation: Operation, name: str) -> bool:  # noqa: ARG002
        """Return whether an author may take this file out of staging again."""
        return not self.is_extra(name)

    @property
    def leaves_links(self) -> bool:
        """Whether links that lead nowhere on the live page may stay: a lint pass has an item of its own for them."""
        return False

    def judges(self, files: Mapping[str, bytes]) -> tuple[str, ...]:  # noqa: ARG002
        """Return the verifiers that have to pass these drafts."""
        return self.verifiers

    def taken(self, operation: Operation, slug: str) -> str:  # noqa: ARG002
        """Return what to do about a draft with the name of a live page."""
        return ("this page exists already; run `op stage`, which moves this draft aside, and put its changes into the "
                "copy")

    def blocked(self, operation: Operation, slug: str, why: str) -> str:
        """Return what to do about a draft with the name of a live page that the tool cannot change."""
        return (f"the live page {why}. A person has to repair it; until then take the draft out with `op drop`"
                + ("" if slug in operation.base else f". {_NEW_PAGE}"))

    def stage_refusal(self, operation: Operation, page: Page) -> str | None:  # noqa: ARG002
        """Return why a live page may not be changed, or None."""
        return None

    def commit_refusal(self, wiki: Wiki) -> str | None:  # noqa: ARG002
        """Return why nothing may be written now, whatever is in the drafts, or None."""
        return None

    def left_alone(self, files: Mapping[str, bytes], live: Mapping[str, Path]) -> Callable[[str], bool]:  # noqa: ARG002
        """Return a test for pages the author decided not to change, so a draft of them is not missing."""
        return lambda _: False

    def prepare(self, wiki: Wiki, operation: Operation, files: Mapping[str, bytes]) -> Prepared:  # noqa: ARG002
        return Prepared(dict(files))

    def problems(self, wiki: Wiki, operation: Operation, staging: Staging) -> Iterator[str]:  # noqa: ARG002
        yield from ()

    def subject(self, operation: Operation, created: list[str]) -> str:  # noqa: ARG002
        return operation.subject

    def lines(self, operation: Operation, created: list[str], updated: list[str], traced: list[str]) -> list[str]:  # noqa: ARG002
        named = (("Created", created), ("Updated", updated), ("Traced", traced))
        return [f"{label}: {log.links(slugs)}" for label, slugs in named if slugs]

    def also(self, wiki: Wiki, operation: Operation, created: list[str]) -> Changes:  # noqa: ARG002
        return {}

    def origin(self, wiki: Wiki, operation: Operation) -> dict[str, object]:  # noqa: ARG002
        """Return where the drafts come from, for the history, if that was not in this operation."""
        return {}


class Ingest(Plain):
    """One source: its page, the pages it changes, and a word about every other page of the source layer."""

    verifiers = ("coverage-verifier", "neutrality-auditor")

    def is_extra(self, name: str) -> bool:
        return name == DISPOSITIONS

    def taken(self, operation: Operation, slug: str) -> str:
        if slug == operation.supersedes:
            return "this is the page of the older version, and it stays; give the page of the new one another name"
        if slug.startswith(f"{schema.SOURCE}-"):
            return ("another source has a page with this name. If this draft is the page of the new source, give it "
                    "another name; if you want to change that page, run `op stage`, which moves this draft aside")
        if slug.startswith(f"{schema.DERIVED}-"):
            return "this is an answer, and an ingest changes none; take the draft out with `op drop`"
        return super().taken(operation, slug)

    def blocked(self, operation: Operation, slug: str, why: str) -> str:
        if slug == operation.supersedes or slug.startswith(f"{schema.DERIVED}-"):
            return self.taken(operation, slug)
        return (f"the live page {why}. A person has to repair it; until then take the draft out with `op drop`, and "
                f"put the page under '{SKIP}'" + ("" if slug in operation.base else f". {_NEW_PAGE}"))

    def stage_refusal(self, operation: Operation, page: Page) -> str | None:
        if page.slug == operation.supersedes:
            return "this is the page of the older version. The tool marks it itself, and nothing else in it changes"
        if page.slug.startswith(f"{schema.DERIVED}-"):
            return "an ingest changes no derived pages"
        return to_repair(f"cannot be read: {page.error}") if page.error else None

    def left_alone(self, files: Mapping[str, bytes], live: Mapping[str, Path]) -> Callable[[str], bool]:
        choices, _ = _read_choices(files)
        return lambda slug: slug in choices[TRACE] or slug in choices[SKIP] or slug not in live

    def prepare(self, wiki: Wiki, operation: Operation, files: Mapping[str, bytes]) -> Prepared:
        """Write what follows from the drafts: dates, traces, and the mark on an older version of the source."""
        done = Prepared(dict(files))
        live = pages.files(wiki.vault)
        page = self._source_page(wiki, operation, files, live)
        choices, problems = _read_choices(files)
        done.problems += problems
        old = operation.supersedes if operation.supersedes in live else None
        before: dict[str, Page] = {}  # each live page is read once: what a person types meanwhile must not get lost
        ours: dict[str, str] = {}
        for slug in choices[UPDATE]:
            if slug in live and (why := unusable(slug, live[slug])):
                done.problems.append(f"{slug}: {self._repair(operation, files, slug, why)}")
        if page:
            for slug, reason in [*choices[TRACE].items(), *([(old, "a newer version of this source")] if old else [])]:
                if slug not in live:
                    continue
                before[slug] = pages.decode(slug, live[slug].read_bytes())
                why = unusable(slug, live[slug], before[slug])
                content = None if why else pages.with_trace(
                    before[slug].text, f"- [[{page}]] — {log.one_line(reason)}")
                if content is not None:
                    ours[slug] = content if slug != old else pages.with_field(content, "stale", "true")
                    continue
                error = why or f"has no section ## {schema.TRACES} that a line could go into"
                if slug == old:
                    raise LivePageError(f"{slug}, the page of the older version, cannot get its mark: it {error}. No "
                                        "draft can change that: a person has to repair the page, and then `op "
                                        "validate` goes on. This is no failed round")
                done.problems.append(f"{slug}: {self._repair(operation, files, slug, why)}" if why else
                                     f"{slug}: the tool cannot add a line to the live page: it {error}. {_REPAIR}")
        self._put(operation, done, before, ours, wiki.config.timezone)
        _date(operation, done, live, wiki.config.timezone)
        if page:
            self._link_versions(operation, done, page, old, live)
        return done

    def _repair(self, operation: Operation, files: Mapping[str, bytes], slug: str, why: str) -> str:
        draft = files.get(f"{slug}.md")
        # The tool takes its own copy out by itself, and then there is nothing to drop.
        stays = draft is not None and state.sha256(draft) not in _copies(operation, f"{slug}.md")
        return self.blocked(operation, slug, why) if stays else to_repair(why)

    @staticmethod
    def _source_page(
        wiki: Wiki, operation: Operation, files: Mapping[str, bytes], live: Mapping[str, Path],
    ) -> str | None:
        """Return the page of the new source, if there is exactly one."""
        found = [name[:-3] for name in files if name.endswith(".md") and name.startswith(f"{schema.SOURCE}-")]
        # The tool's own copy of a page that somebody deleted meanwhile is no new page.
        found = [slug for slug in found if slug not in live and state.sha256(files[f"{slug}.md"]) not in _copies(
            operation, f"{slug}.md")]
        return found[0] if len(found) == 1 and wiki.schema.of_slug(found[0]) else None

    @staticmethod
    def _link_versions(
        operation: Operation, done: Prepared, page: str, old: str | None, live: Mapping[str, Path],
    ) -> None:
        """Write into the new page how it stands to the other versions of its source."""
        draft = pages.decode(page, done.files[f"{page}.md"])
        if draft.error:
            return
        text = draft.text
        if old:
            text = pages.with_field(text, "supersedes", f'"[[{old}]]"')
        elif "supersedes" in draft.front:
            if operation.supersedes in _named(draft, "supersedes"):  # that page is gone
                text = pages.without_field(text, "supersedes")
            else:
                done.problems.append(f"{page}: leave out 'supersedes'. The tool sets it when the source is a newer "
                                     "version of one that is there; `llm-wiki add` finds that out")
        line = f"- [[{operation.newer}]] — a newer version of this source"
        if operation.newer in live:
            text = pages.with_field(text, "stale", "true")
            if [operation.newer] not in [entry.targets[:1] for entry in pages.traces(text)]:
                text = pages.with_trace(text, line) or text  # without that section, the checks refuse the draft
        elif operation.newer:  # that page is gone, and with it what the tool wrote here about it
            text = pages.without_traces(pages.without_field(text, "stale"), {line})
        done.files[f"{page}.md"] = text.encode()

    @staticmethod
    def _put(
        operation: Operation, done: Prepared, live: Mapping[str, Page], ours: Mapping[str, str], timezone: str,
    ) -> None:
        """Put the pages the tool makes into staging, and take out those it made before and needs no more."""
        copies = {name: _copies(operation, name) for name in (*operation.made, *operation.earlier)}
        # Until the files are replaced, the ones from before still count as the tool's.
        operation.earlier = {name: " ".join(sorted(digests)) for name, digests in copies.items()}
        for name, digests in copies.items():
            slug = name.removesuffix(".md")
            if slug not in ours:
                operation.made.pop(name, None)
                if name not in done.files or state.sha256(done.files[name]) in digests:
                    done.files.pop(name, None)
                    operation.base.pop(slug, None)
        for slug, content in ours.items():
            name, digest = f"{slug}.md", state.sha256(live[slug].text.encode())
            text = _dated(content, operation, live[slug], timezone).encode()
            draft = done.files.get(name)
            if draft is not None and state.sha256(draft) not in {operation.base.get(slug), digest,
                                                                 *copies.get(name, ())}:
                done.problems.append(f"{slug}: the tool writes this page itself, and there is a draft of it in "
                                     f"staging. If it needs changes, put it under '{UPDATE}' in {DISPOSITIONS}; if "
                                     "not, take the draft out with `op drop`" if slug != operation.supersedes else
                                     f"{slug}: this is the page of the older version. The tool marks it itself; "
                                     "take the draft out with `op drop`")
                continue
            done.files[name] = text
            operation.made[name] = state.sha256(text)
            operation.base[slug] = digest

    def problems(self, wiki: Wiki, operation: Operation, staging: Staging) -> Iterator[str]:
        new_sources = [slug for slug in staging.new if slug.startswith(f"{schema.SOURCE}-")]
        # A draft with a name it cannot have is reported already, and it may be the one that is missing here.
        refused = [slug for slug in staging.refused(operation) if slug.startswith(f"{schema.SOURCE}-")]
        if len(new_sources) > 1 or not (new_sources or refused):
            yield (f"staging must hold exactly one new page for the source, and it holds {len(new_sources)}"
                   + (f": {', '.join(new_sources)}; `op drop` takes one out" if new_sources else ""))
        if derived := [slug for slug in staging.pages if slug.startswith(f"{schema.DERIVED}-")]:
            yield f"an ingest writes no derived pages: {', '.join(derived)}; take them out with `op drop`"
        yield from _wrong_dates(wiki, operation, staging)
        yield from self._choices(wiki, operation, staging)
        if len(new_sources) == 1:
            yield from self._sources(operation, staging, new_sources[0])
        yield from _marks(wiki, operation, staging)
        yield from _lost_traces(wiki, operation, staging)

    @staticmethod
    def _choices(wiki: Wiki, operation: Operation, staging: Staging) -> Iterator[str]:  # noqa: C901 - rule by rule
        """Compare dispositions.json with the live pages and with what is staged."""
        choices, problems = _read_choices(staging.files)
        if problems:
            return  # they are reported, and nothing can be said about a file that is not right
        of = {slug: choice for choice in _CHOICES for slug in choices[choice]}
        wanted = {slug for slug in staging.live if (kind := wiki.schema.of_slug(slug)) and kind.in_source_layer}
        wanted.discard(operation.supersedes or "")
        if missing := sorted(wanted - set(of)):
            yield f"{DISPOSITIONS} says nothing about: {', '.join(missing)}"
        for slug in sorted(set(of) - wanted):
            why = ("the tool takes care of the older version itself; leave it out" if slug == operation.supersedes else
                   "derived pages do not belong there" if slug.startswith(f"{schema.DERIVED}-") else
                   "llm-wiki.yaml does not have its type; leave it out" if slug in staging.live else
                   "there is no such live page")
            yield f"{DISPOSITIONS} names {slug}: {why}"
        for slug, (page, before) in staging.pages.items():
            if before is None or f"{slug}.md" in operation.made:
                continue
            if of.get(slug) == SKIP:
                yield (f"{slug} is under '{SKIP}', and a copy of it is still staged; take that out with `op drop`, or "
                       f"put the page under '{UPDATE}'")
            elif of.get(slug) != UPDATE:
                yield f"{slug} is staged, but {DISPOSITIONS} does not have it under '{UPDATE}'"
            elif _content(page) == _content(before):
                yield f"{slug} is under '{UPDATE}', but its staged copy says the same as the live page"
        for slug in choices[UPDATE]:
            if slug in wanted and slug not in staging.pages and not unusable(slug, wiki.vault.page(slug)):
                yield f"{slug} is under '{UPDATE}', but it is not staged: run `op stage` and write the change"

    @staticmethod
    def _sources(operation: Operation, staging: Staging, source: str) -> Iterator[str]:
        there = {*staging.live, *staging.pages}
        skipped = _read_choices(staging.files)[0][SKIP]
        for slug, (page, before) in staging.pages.items():
            if page.error or slug in skipped or slug.startswith((f"{schema.SOURCE}-", f"{schema.DERIVED}-")):
                continue
            now, then = _named(page, "sources"), _named(before, "sources") if before else set()
            if source not in now and f"{slug}.md" not in operation.made:
                yield f"{slug}: 'sources' must name [[{source}]]"
            if lost := (then - now) & there:
                yield f"{slug}: 'sources' no longer names {log.links(sorted(lost))}"

    def subject(self, operation: Operation, created: list[str]) -> str:
        return next((slug for slug in created if slug.startswith(f"{schema.SOURCE}-")), operation.subject)

    def also(self, wiki: Wiki, operation: Operation, created: list[str]) -> Changes:
        """Write into the ledger of sources which page came out of this one."""
        ledger = state.read_bytes(wiki.vault.sources_ledger)
        rows = sources.parse(wiki.vault, ledger)
        if operation.source not in {row.id for row in rows}:
            raise RefusedError(f"the source {operation.source} is no longer in {wiki.vault.sources_ledger}")
        page = self.subject(operation, created)
        rows = [replace(row, page=page) if row.id == operation.source else row for row in rows]
        return {wiki.vault.sources_ledger: Change(ledger, sources.dump(rows))}


class Answer(Plain):
    """An answer that becomes a derived page."""

    verifiers = ("citation-verifier",)

    def taken(self, operation: Operation, slug: str) -> str:  # noqa: ARG002
        return "this page exists already, and an answer never changes a page; give the new one another name"

    def blocked(self, operation: Operation, slug: str, why: str) -> str:  # noqa: ARG002
        return self.taken(operation, slug)

    def stage_refusal(self, operation: Operation, page: Page) -> str | None:  # noqa: ARG002
        return "an answer never changes a page. Write a new one, with a name of its own, straight into staging"

    def commit_refusal(self, wiki: Wiki) -> str | None:
        why = signoff.filing_refusal(wiki)
        return why and f"no answers can be filed yet: {why}"

    def prepare(self, wiki: Wiki, operation: Operation, files: Mapping[str, bytes]) -> Prepared:
        done = Prepared(dict(files))
        _date(operation, done, pages.files(wiki.vault), wiki.config.timezone)
        return done

    def problems(self, wiki: Wiki, operation: Operation, staging: Staging) -> Iterator[str]:
        # The one draft with a name it cannot have is reported already.
        drafts = staging.new or ([] if len(staging.files) != 1 else staging.refused(operation))
        if len(staging.pages) > 1 or not drafts or not drafts[0].startswith(f"{schema.DERIVED}-"):
            yield ("staging must hold one new derived page and nothing else; an answer never changes another page. "
                   "`op drop` takes a draft out")
        yield from _wrong_dates(wiki, operation, staging)
        yield from _marks(wiki, operation, staging)
        question = pages.on_one_line(operation.question or "")
        for slug, (page, _) in staging.pages.items():
            if page.error:
                continue
            asked = [log.one_line(section.text) for section in page.sections if section.title == schema.QUESTION]
            if asked and pages.same_letters(asked[0]) != pages.same_letters(question):
                yield (f"{slug}: ## Question must hold the question word for word, and nothing else. Write exactly "
                       f"this line there: {question}")
            facts = [link for section in page.sections if section.title == "Factual grounding"
                     for link in pages.wikilinks(section.text)]
            if not set(facts) - SYSTEM_PAGES:  # the index and the log say nothing about the world
                yield f"{slug}: ## Factual grounding cites no page"
            if derived := sorted({link for link in facts if link.startswith(f"{schema.DERIVED}-")}):
                yield (f"{slug}: ## Factual grounding cites {log.links(derived)}; facts come from the source layer, so "
                       "cite the pages that one rests on")
            cited = {link for link in page.links if link in staging.live and link not in derived
                     and not link.startswith(f"{schema.DERIVED}-")}
            named = _named(page, "sources")
            if lost := cited - named:
                yield f"{slug}: 'sources' does not name what the text cites: {log.links(sorted(lost))}"
            if unused := named - cited:
                yield f"{slug}: 'sources' names pages the text does not cite: {log.links(sorted(unused))}"

    def lines(self, operation: Operation, created: list[str], updated: list[str], traced: list[str]) -> list[str]:  # noqa: ARG002
        return [f"Question: {operation.question}", f"Filed: {log.links(created)}"]


class File(Answer):
    """An answer from the queue. It was verified as it is, so nobody changes a word of it."""

    repair = "It is filed as it is or not at all, so take it out with `queue drop`"

    def can_drop(self, operation: Operation, name: str) -> bool:
        return name != f"{operation.answer}.md"

    def taken(self, operation: Operation, slug: str) -> str:
        if slug != operation.answer:
            return super().taken(operation, slug)
        return ("a page with this name was made meanwhile. End this with `op abandon`, and begin again: the answer "
                "then gets another name")

    def stage_refusal(self, operation: Operation, page: Page) -> str | None:  # noqa: ARG002
        return "an answer from the queue is filed as it is, and changes no other page"

    def problems(self, wiki: Wiki, operation: Operation, staging: Staging) -> Iterator[str]:
        yield from super().problems(wiki, operation, staging)
        try:
            wanted = _queued(operation, wiki).answer
        except WikiError as error:
            yield str(error)
            return
        for slug, (page, _) in staging.pages.items():
            text = wanted.draft.page(wanted.question, wiki.now(), slug).text
            for name in ("created", "updated"):  # the tool sets them at the end
                text = pages.with_field(text, name, pages.raw_field(page.text, name) or "")
            if page.error or slug != operation.answer or page.text != text:
                yield (f"{slug}: this is not word for word the answer that was verified. A queued answer is filed as "
                       "it is, or taken out with `queue drop`")

    def lines(self, operation: Operation, created: list[str], updated: list[str], traced: list[str]) -> list[str]:
        return [*super().lines(operation, created, updated, traced), f"Asked from the project: {operation.queued}"]

    def also(self, wiki: Wiki, operation: Operation, created: list[str]) -> Changes:  # noqa: ARG002
        return {wiki.vault.queued(str(operation.queued)): Change(_queued(operation, wiki).data, None)}

    def origin(self, wiki: Wiki, operation: Operation) -> dict[str, object]:
        answer = _queued(operation, wiki).answer
        receipt = answer.receipt
        return {"answer": {"models": receipt.models, "attempts": receipt.attempts, "answered": receipt.answered,
                           "remarks": [remark.told for remark in answer.remarks]}}


def _queued(operation: Operation, wiki: Wiki) -> queue.Queued:
    return queue.load(wiki.vault, str(operation.queued))


class Lint(Plain):
    """The drafts of one repair in a lint pass."""

    def is_extra(self, name: str) -> bool:
        return not name.endswith(".md") or name in GUIDANCE_DRAFTS

    def can_drop(self, operation: Operation, name: str) -> bool:  # noqa: ARG002
        return not self.is_extra(name) or name in GUIDANCE_DRAFTS

    @property
    def leaves_links(self) -> bool:
        return True

    def judges(self, files: Mapping[str, bytes]) -> tuple[str, ...]:
        drafts = [name for name in files if not self.is_extra(name)]
        about_sources = [name for name in drafts if not name.startswith(f"{schema.DERIVED}-")]
        return (*(["neutrality-auditor"] if about_sources else []),
                *(["citation-verifier"] if len(about_sources) < len(drafts) else []))

    def commit_refusal(self, wiki: Wiki) -> str | None:  # noqa: ARG002
        return "a lint pass writes its repairs with `lint apply`, and ends with `lint finish`"

    def prepare(self, wiki: Wiki, operation: Operation, files: Mapping[str, bytes]) -> Prepared:
        done = Prepared(dict(files))
        _date(operation, done, pages.files(wiki.vault), wiki.config.timezone)
        return done

    def problems(self, wiki: Wiki, operation: Operation, staging: Staging) -> Iterator[str]:
        answers = [slug for slug in staging.pages if slug.startswith(f"{schema.DERIVED}-")]
        if answers and len(staging.pages) > 1:
            yield f"{', '.join(answers)}: an answer is repaired by itself, with no other draft in staging"
        if new := [slug for slug in staging.new if slug.startswith((f"{schema.SOURCE}-", f"{schema.DERIVED}-"))]:
            yield f"a lint pass makes no new page for a source or an answer: {', '.join(new)}"
        for slug, (page, before) in staging.pages.items():
            if page.error or before is None:
                continue
            lost = (_named(before, "sources") - _named(page, "sources")) & {*staging.live, *staging.pages}
            if lost and not slug.startswith(f"{schema.SOURCE}-"):  # that one must name none
                yield f"{slug}: 'sources' no longer names {log.links(sorted(lost))}"
            if (asked := _question(before)) and not _keeps_question(wiki, page, before):
                yield f"{slug}: ## {schema.QUESTION} has changed; it is what somebody asked, so it stays: {asked}"
        yield from _wrong_dates(wiki, operation, staging)
        yield from _marks(wiki, operation, staging)
        yield from _lost_traces(wiki, operation, staging)


def _question(page: Page) -> str:
    return pages.same_letters(" ".join("\n".join(
        section.text for section in page.sections if section.title == schema.QUESTION).split())
                              ) if page.slug.startswith(f"{schema.DERIVED}-") else ""


def _keeps_question(wiki: Wiki, page: Page, before: Page) -> bool:
    """In a damaged page other text can stand under that heading. Then only its first lines are the question."""
    asked, now = _question(before), _question(page)
    if before.error == pages.NOT_UTF8:
        return _ascii(asked) == _ascii(now)
    titles = [section.title for section in before.sections]
    sections = next((kind.sections for kind in wiki.schema.kinds if kind.type == schema.DERIVED), ())
    if not before.open_code_block and all(titles.count(title) == 1 for title in sections):
        return asked == now
    lines = [line for section in before.sections if section.title == schema.QUESTION
             for line in section.text.split("\n")]
    return bool(now) and now in {pages.same_letters(" ".join(" ".join(lines[:count]).split()))
                                 for count in range(1, len(lines) + 1)}


def _ascii(text: str) -> str:
    """Return what can be read of a text in an unknown old encoding."""
    return " ".join(re.sub(r"[^\x20-\x7e]+", " ", text).split())


def of(operation: Operation) -> Plain:
    if operation.kind == LINT:
        return Lint()
    if operation.source is not None:
        return Ingest()
    if operation.queued is not None:
        return File()
    return Answer() if operation.question is not None else Plain()


def _copies(operation: Operation, name: str) -> set[str]:
    """Return the hashes of what the tool put into a file in staging. While it replaces one, there are two."""
    return {*operation.made.get(name, "").split(), *operation.earlier.get(name, "").split()}


def _read_choices(files: Mapping[str, bytes]) -> tuple[dict[str, dict[str, str]], list[str]]:
    """Return slug -> reason for each choice, and what is wrong with the file."""
    empty: dict[str, dict[str, str]] = {choice: {} for choice in _CHOICES}
    form = f'{{"{UPDATE}": {{"<page>": "<why>"}}, "{TRACE}": {{…}}, "{SKIP}": {{…}}}}'
    if DISPOSITIONS not in files:
        return empty, [f"{DISPOSITIONS} is missing; its form is {form}"]
    try:
        data = json.loads(files[DISPOSITIONS])
    except (ValueError, RecursionError) as error:
        return empty, [f"{DISPOSITIONS} is not JSON: {error}"]
    if not isinstance(data, dict) or not set(data) <= set(_CHOICES) or not all(
        isinstance(part, dict) for part in data.values()
    ):
        return empty, [f"{DISPOSITIONS} must have the form {form}"]
    found = {choice: data.get(choice, {}) for choice in _CHOICES}
    problems = [f"{DISPOSITIONS} gives no reason for {slug}" for part in found.values() for slug, why in part.items()
                if not isinstance(why, str) or not why.strip()]
    problems += [f"{DISPOSITIONS}: the reason for {slug} holds a [[link]]; write it without" for part in found.values()
                 for slug, why in part.items() if isinstance(why, str) and "[[" in why]
    names = [slug for part in found.values() for slug in part]
    twice = sorted({slug for slug in names if names.count(slug) > 1})
    problems += [f"{DISPOSITIONS} names {slug} more than once" for slug in twice]
    return (empty, problems) if problems else (found, [])


def unusable(slug: str, path: Path, page: Page | None = None) -> str | None:
    """Return why the tool cannot change a live page, or None. The page is read if it is not given."""
    if path.is_symlink():
        return _LINK
    data = b"" if page else state.read_bytes(path)
    error = None if data is None else (page or pages.decode(slug, data)).error
    return error and f"cannot be read: {error}"


def to_repair(why: str) -> str:
    return f"the live page {why}. {_REPAIR}"


def _date(operation: Operation, done: Prepared, live: Mapping[str, Path], timezone: str) -> None:
    """Set the dates of every draft. The clock of the tool counts, not what an agent believes the time is."""
    for name, data in done.files.items():
        slug = name.removesuffix(".md")
        if slug == name or name in operation.made or state.sha256(data) == operation.base.get(slug):
            continue
        page = pages.decode(slug, data)
        if not page.error:
            before = pages.salvaged(slug, live[slug].read_bytes()) if slug in live else None
            done.files[name] = _dated(page.text, operation, before, timezone).encode()


def _dated(text: str, operation: Operation, before: Page | None, timezone: str) -> str:
    created = updated = operation.started
    if before:
        try:
            made = clock.parse(before.front.get("created"), timezone)
        except ValueError:
            return pages.with_field(text, "updated", updated)  # the live page does not know, so the author's date stays
        created = pages.raw_field(before.text, "created") or clock.stamp(made)
        if made > clock.parse(updated, timezone):  # somebody made that page by hand after the operation began
            updated = created
    return pages.with_field(pages.with_field(text, "created", created), "updated", updated)


def _marks(wiki: Wiki, operation: Operation, staging: Staging) -> Iterator[str]:
    """Compare the fields that stand for a decision, and those that a person added, with the live page.

    A page that is written anew loses them easily, and no draft decides about them.
    """
    for slug, (page, before) in staging.pages.items():
        if page.error or f"{slug}.md" in operation.made:
            continue
        kind = wiki.schema.of_slug(slug)
        known = kind.fields if kind else frozenset()
        now, live = ({pages.same_letters(name): value for name, value in front.items()}
                     for front in (page.front, before.front if before else {}))
        # The tool itself marks the page of a source that has a newer version already.
        ours = before is None and slug.startswith(f"{schema.SOURCE}-") and operation.newer in staging.live
        for name in sorted({*live, *now} - {"supersedes"} - ({"stale"} if ours else set())):
            if why := _mark(name, now, live, known):
                yield f"{slug}: {why}"
        if before:
            yield from _supersedes(slug, page, before, staging)


def _mark(name: str, now: Mapping[str, object], live: Mapping[str, object], known: Collection[str]) -> str | None:
    """Return what is wrong with one field of a draft, compared with the live page."""
    kept = name in now and name in live and (
        isinstance(live[name], pages.UnreadableText) or pages.is_same(now[name], live[name]))
    mark = name == "stale" or name.startswith("suppress_")
    if name in live and not kept and (not isinstance(live[name], bool) if mark else name not in known):
        return (f"the field '{name}' is gone or has changed; somebody added it to the live page, so keep it as it is "
                "there")
    if mark and live.get(name) is True and not kept:
        return f"'{name}: true' is gone; it stands for a decision, so keep it"
    if mark and now.get(name) is True and not kept:
        return f"leave out '{name}: true'. " + (
            "The tool sets it when a newer source makes a page out of date" if name == "stale" else
            "A person decides about that, on the live page")
    if name == schema.STALE_BY_CITATION and name in known and not kept:
        return (f"the field '{name}' is gone or has changed; keep it as it is on the live page" if name in live else
                f"leave out '{name}'. The tool sets it when a page this one cites is out of date")
    return None


def _supersedes(slug: str, page: Page, before: Page, staging: Staging) -> Iterator[str]:
    named, then = (_named(which, "supersedes") for which in (page, before))
    if named == (there := then & {*staging.live, *staging.new}):
        return
    if there:
        yield f"{slug}: 'supersedes' must name {log.links(sorted(there))}, as it does on the live page"
    elif then and named == then:
        yield f"{slug}: leave out 'supersedes': {log.links(sorted(then))}, which it names on the live page, is gone"
    else:
        yield f"{slug}: leave out 'supersedes', as on the live page; the tool sets it on new pages"


def _lost_traces(wiki: Wiki, operation: Operation, staging: Staging) -> Iterator[str]:
    """Report the entries for traces that a page no longer has, unless everything they lead to is gone."""
    there: set[str] | None = None
    for slug, (page, before) in staging.pages.items():
        if before is None or page.error or f"{slug}.md" in operation.made:
            continue
        lost = _gone(page, before)
        if lost and there is None:
            there = _names(wiki) | {_plain_name(new) for new in staging.new}  # they are live after this operation
        lost = [entry for entry in lost if not entry.targets
                or any(target is None or _plain_name(target) in (there or ()) for target in entry.targets)]
        if lost:  # all of them, and whole: there are only a few rounds to put them back
            again = {wording(entry) for entry in lost} & {wording(entry) for entry in pages.traces(page.text)}
            told = (f"{slug}: lines under ## {schema.TRACES} are gone. Put them back word for word, as they are on the "
                    f"live page{', and as often as there' if again else ''}:")
            yield "\n".join([told, *(entry.text for entry in lost)])


def _gone(page: Page, before: Page) -> list[pages.Trace]:
    """Return the entries that the live page has and the draft has not, or not as often. One without words is none."""
    seen = _ascii if before.error == pages.NOT_UTF8 else str
    there = pages.traces(page.text)
    left = Counter(seen(wording(entry)) for entry in there)
    gone = []
    for entry in pages.traces(before.text):
        words = seen(wording(entry))
        if words and not left[words]:
            gone.append(entry)
        left[words] -= 1 if left[words] else 0
    # Of what is left, a line can be one of these that got the right form.
    for entry in [entry for entry in gone if not validate.is_trace(entry.text)]:
        right = next((words for each in there
                      if left[words := seen(wording(each))] and _is_put_right(entry, each, seen)), None)
        if right is not None:
            gone.remove(entry)
            left[right] -= 1
    return gone


def _is_put_right(old: pages.Trace, new: pages.Trace, seen: Callable[[str], str]) -> bool:
    """Return whether an entry has the links and the words of one that had a wrong form, whatever stands between."""
    words, now = (re.findall(r"\w+", seen(re.sub(r"!?\[\[.*?\]\]", " ", pages.same_letters(entry.text))))
                  for entry in (old, new))
    return set(old.targets) <= set(new.targets) and (words == now or not words) and bool(words or old.targets)


def _names(wiki: Wiki) -> set[str]:
    """Return the name of every file in the wiki's folder, and of every source: a PDF can be on another computer."""
    found = [Path(row.path).name for row in sources.load(wiki.vault)]
    seen = {str(parent) for parent in wiki.vault.root.resolve().parents}  # a linked folder can lead back up
    for folder, folders, files in os.walk(wiki.vault.root, followlinks=True):
        real = os.path.realpath(folder)
        if real in seen:
            folders.clear()
            continue
        seen.add(real)
        folders[:] = [name for name in folders if name[0] != "."]
        found += files
    return {_plain_name(name) for file in found for name in (file, Path(file).stem)} | SYSTEM_PAGES


def _plain_name(target: str) -> str:
    """Return the name of a file as Obsidian compares it: without its folder, .md and capital letters."""
    name = target.strip().rsplit("/", 1)[-1].casefold().removesuffix(".md").strip()
    return pages.same_letters(name)


def wording(entry: pages.Trace) -> str:
    """Return the words of an entry, so that putting a link right or a list marker does not count as losing it."""
    text = "\n".join(re.sub(r"^\s*(?:[-*+]|\d+[.)])(?=\s)", "", line) for line in entry.text.split("\n")
                     if not _EMPTY.fullmatch(line))
    text = re.sub(r"\[\[([^\[\]|#\n]*)(\]?)\]?",
                  lambda match: f"[[{_plain_name(match[1])}" + ("]]" if match[2] else ""), text)
    # Bold and italic, together or alone, but not the sign in 5*3 or a name like a_b.
    for start in ("***", "___", "**_", "__*", "*__", "_**", "**", "__", "*", "_"):
        opens, closes = re.escape(start), re.escape(start[::-1])
        text = re.sub(rf"(?<![\w*_]){opens}(?=[^\s*_])(.+?)(?<=[^\s*_]){closes}(?![\w*_])", r"\1", text)
    return pages.same_letters(" ".join(text.split()))


def _wrong_dates(wiki: Wiki, operation: Operation, staging: Staging) -> Iterator[str]:
    """The date in a file name is the day the page was made, and an agent may not know what day it is."""
    days = {clock.parse(operation.started, wiki.config.timezone).date().isoformat(), wiki.now().date().isoformat()}
    for slug in staging.new:
        match = _DATE.search(slug)
        if match and not slug.startswith(f"{schema.SOURCE}-") and match[1] not in days:
            yield f"{slug}: a page made today is named with today's date, {max(days)}"


def _named(page: Page, name: str) -> set[str]:
    value = page.front.get(name)
    entries = value if isinstance(value, list) else [value]
    return {link for entry in entries if isinstance(entry, str) for link in pages.wikilinks(entry)}


def _content(page: Page) -> tuple[object, str]:
    return {name: value for name, value in page.front.items() if name not in {"created", "updated"}}, page.body
