"""The code checks every page passes before it is written. Meaning is the verifiers' job, not this module's."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime

from llm_wiki import clock
from llm_wiki.pages import Page, is_same, link_target, same_letters
from llm_wiki.paths import DERIVED_PREFIX, SYSTEM_PAGES
from llm_wiki.schema import DERIVED, REQUIRED_FIELDS, SOURCE, TRACES, Kind, Schema, is_tag

# What a problem is about. A lint pass repairs each of these in another way.
FORM, LINK, FRONT_LINK, TAGS = "form", "link", "link in the frontmatter", "tags"
OPEN_CODE_BLOCK = "a code block (```) is never closed, so the rest of the page counts as code"
_TRACE = re.compile(r"- \[\[[^\[\]]+\]\] — \S.*")


@dataclass(frozen=True)
class Problem:
    slug: str
    message: str
    about: str = FORM
    target: str = ""  # of a link

    def __str__(self) -> str:
        return f"{self.slug}: {self.message}"


@dataclass(frozen=True)
class Known:
    """The pages a link may point to: what is live, minus deletions, plus what is staged."""

    source_layer: frozenset[str]
    derived: frozenset[str]

    @property
    def sources(self) -> frozenset[str]:
        return frozenset(slug for slug in self.source_layer if slug.startswith(f"{SOURCE}-"))

    @classmethod
    def of(cls, slugs: Iterable[str]) -> Known:
        everything = frozenset(slugs)
        derived = frozenset(slug for slug in everything if slug.startswith(DERIVED_PREFIX))
        return cls(everything - derived, derived)


class _Checker:
    """Collects everything wrong with one readable page of a known kind."""

    def __init__(self, page: Page, kind: Kind, known: Known, timezone: str, live: Mapping[str, object]) -> None:
        self.page = page
        self.front = page.front
        self.kind = kind
        self.known = known
        self.timezone = timezone
        self.live = live
        self.problems: list[Problem] = []

    def run(self) -> list[Problem]:
        if not self.kind.allows_slug(self.page.slug):
            self.say(f"a page of type {self.kind.type} must be named {self.kind.slug_form}.md")
        self.field_names()
        for name, check_value in (
            ("index_summary", self.index_summary),
            ("tags", self.tags),
            ("sources", self.sources),
            ("derived_citations", self.derived_citations),
            ("stale_by_citation", self.stale_by_citation),
            ("supersedes", self.supersedes),
        ):
            if name in self.front:
                check_value(self.front[name])
        self.times()
        self.section_names()
        self.links()
        self.traces()
        return self.problems

    def say(self, message: str, about: str = FORM, target: str = "") -> None:
        self.problems.append(Problem(self.page.slug, message, about, target))

    def field_names(self) -> None:
        missing = [name for name in REQUIRED_FIELDS if name not in self.front]
        if missing:
            self.say(f"missing fields: {', '.join(missing)}")
        # What a person gave the live page stays: `aliases` for Obsidian, or a mark that says false.
        there = {same_letters(name) for name in self.live}
        unknown = sorted(name for name in set(self.front) - self.kind.fields if same_letters(name) not in there)
        if unknown:
            self.say(f"fields that pages of type {self.kind.type} do not have: {', '.join(unknown)}")
        for name in sorted(self.kind.marks & set(self.front)):
            if self.front[name] is not True and not (name in self.live and is_same(self.live[name], self.front[name])):
                self.say(f"'{name}' can only be true; leave it out otherwise")

    def times(self) -> None:
        moments: dict[str, datetime] = {}
        for name in ("created", "updated"):
            if name in self.front:
                try:
                    moments[name] = clock.parse(self.front[name], self.timezone)
                except ValueError:
                    self.say(f"'{name}' is not a timestamp such as 2026-04-18T14:32:00+03:00")
        if len(moments) == 2 and moments["updated"] < moments["created"]:
            self.say("'updated' is earlier than 'created'")

    def index_summary(self, value: object) -> None:
        if not isinstance(value, str) or not value.strip() or len(value.strip().splitlines()) > 1:
            self.say("'index_summary' must be one line of text")
        elif "[[" in value:
            self.say("'index_summary' must not hold [[links]]; it is copied into the index")

    def tags(self, value: object) -> None:
        if not isinstance(value, list):
            self.say("'tags' must be a list")
            return
        for tag in value:
            if not isinstance(tag, str) or not is_tag(tag):
                self.say(f"the tag {_short(tag)} must be lowercase words joined by hyphens, and not only digits",
                         TAGS)

    def sources(self, value: object) -> None:
        if self.kind.type != SOURCE:
            self.link_list("sources", value, self.known.source_layer, "source-layer")
        elif value != []:
            self.say("'sources' must be [] on a source page")

    def derived_citations(self, value: object) -> None:
        if self.kind.type == DERIVED:
            self.link_list("derived_citations", value, self.known.derived, DERIVED)

    def stale_by_citation(self, value: object) -> None:
        if self.kind.type != DERIVED:
            return
        if "stale" in self.front:
            self.say("'stale' and 'stale_by_citation' cannot both be there")
        if isinstance(value, dict) and set(value) == {"path"} and value["path"]:
            self.link_list("stale_by_citation", value["path"], self.known.derived, DERIVED)
        else:
            self.say("'stale_by_citation' must hold 'path', a list of [[links]] to derived pages")

    def supersedes(self, value: object) -> None:
        if self.kind.type == SOURCE:
            self.link_list("supersedes", [value], self.known.sources, SOURCE)

    def link_list(self, name: str, value: object, wanted: frozenset[str], layer: str) -> None:
        if not isinstance(value, list):
            self.say(f"'{name}' must be a list")
            return
        seen: set[str] = set()
        for entry in value:
            target = _only_link(entry)
            if target is None:
                self.say(f"'{name}' has {_short(entry)}, which is not one quoted [[link]]", FRONT_LINK)
            elif target == self.page.slug:
                self.say(f"'{name}' names the page itself", FRONT_LINK)
            elif target in seen:
                self.say(f"'{name}' names [[{target}]] twice", FRONT_LINK)
            elif target not in wanted:
                exists = target in self.known.source_layer | self.known.derived
                self.say(f"'{name}' names [[{target}]], which "
                         + (f"is not a {layer} page" if exists else "does not exist"), FRONT_LINK,
                         "" if exists else target)
            seen.add(target or "")

    def section_names(self) -> None:
        if self.page.open_code_block:
            self.say(OPEN_CODE_BLOCK)
        titles = [section.title for section in self.page.sections]
        for problem, wrong in (("missing sections", 0), ("sections that are there twice", 2)):
            found = [f"## {title}" for title in self.kind.sections if min(titles.count(title), 2) == wrong]
            if found:
                self.say(f"{problem}: {', '.join(found)}")
        there = list(dict.fromkeys(title for title in titles if title in self.kind.sections))
        if there != [title for title in self.kind.sections if title in there]:
            self.say(f"the sections must stand in this order: {', '.join(self.kind.sections)}")

    def links(self) -> None:
        for target in dict.fromkeys(self.page.links):
            if target in self.known.derived:
                if self.kind.in_source_layer:
                    self.say(f"links to the derived page [[{target}]]; pages of type {self.kind.type} may link "
                             "to the source layer only", LINK, target)
                elif target not in {self.page.slug, *self.cited()}:
                    self.say(f"links to the derived page [[{target}]], which 'derived_citations' does not name",
                             FRONT_LINK)
            elif target not in self.known.source_layer and target not in SYSTEM_PAGES:
                self.say(f"links to [[{target}]], which does not exist", LINK, target)

    def cited(self) -> set[str | None]:
        value = self.front.get("derived_citations")
        return {_only_link(entry) for entry in value} if isinstance(value, list) else set()

    def traces(self) -> None:
        lines = [line for section in self.page.sections if section.title == TRACES for line in section.text.split("\n")]
        for line in lines if TRACES in self.kind.sections else ():
            if not is_trace(line):
                self.say(f"a line under ## {TRACES} is not '- [[slug]] — text': {_short(line.strip())}")


def is_trace(text: str) -> bool:
    """Return whether every line has the form of a line for traces. Empty lines do not count."""
    return all(_TRACE.fullmatch(line.rstrip()) for line in text.split("\n") if line.strip())


def _short(value: object) -> str:
    try:
        text = repr(value)
    except ValueError:  # Python refuses to print numbers of thousands of digits
        text = f"a {type(value).__name__}"
    return text if len(text) <= 100 else f"{text[:100]}..."


def _only_link(entry: object) -> str | None:
    """Return the target if the entry is one link and nothing else."""
    if not isinstance(entry, str) or not re.fullmatch(r"\[\[[^\[\]]+\]\]", entry.strip()):
        return None
    return link_target(entry.strip()[2:-2]) or None


def check(
    page: Page, schema: Schema, known: Known, timezone: str, live: Mapping[str, object] | None = None,
) -> list[Problem]:
    """Return everything wrong with one page. `live` is the frontmatter of the page it replaces."""
    if page.error:
        return [Problem(page.slug, page.error)]
    page_type = page.front.get("type")
    kind = schema.by_type.get(page_type) if isinstance(page_type, str) else None
    if kind is None:
        return [Problem(page.slug, f"'type' is {_short(page_type)}; it must be one of: {', '.join(schema.by_type)}")]
    return _Checker(page, kind, known, timezone, live or {}).run()


def check_set(
    staged: Mapping[str, Page | None], live: Iterable[str], schema: Schema, timezone: str,
    fields: Mapping[str, Mapping[str, object]] | None = None,
) -> list[Problem]:
    """Check staged pages against the wiki as it will be. None marks a page that will be deleted.

    `fields` holds the frontmatter of live pages that somebody writes anew.
    """
    before = fields or {}
    written = {slug: page for slug, page in staged.items() if page is not None}
    known = Known.of((set(live) - set(staged)) | set(written))
    return [problem for slug, page in written.items()
            for problem in check(page, schema, known, timezone, before.get(slug))]
