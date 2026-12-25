"""What a page must look like. The only place that knows fields, sections and slug patterns."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from functools import cached_property
from typing import TYPE_CHECKING

from llm_wiki.paths import DERIVED_PREFIX

if TYPE_CHECKING:
    from llm_wiki.config import Config

SOURCE = "source"
DERIVED = "derived"
REQUIRED_FIELDS = ("type", "created", "updated", "index_summary", "sources", "tags")
MARKS = frozenset({"stale", "suppress_stub_deletion", "suppress_merge"})
STALE_BY_CITATION = "stale_by_citation"
TRACES = "Traces"
QUESTION = "Question"
SAFE_SLUG = re.compile(r"[a-z0-9-]+")
_DATED = r"-(\d{4}-\d{2}-\d{2})-[a-z0-9][a-z0-9-]*"


def is_tag(text: str) -> bool:
    """Lowercase words of any script joined by hyphens; not only digits, which Obsidian does not accept."""
    words = text.split("-")
    letters = all(char.isalnum() or unicodedata.category(char)[0] == "M" for word in words for char in word)
    return all(words) and letters and text == text.lower() and not text.isdigit()


def words(text: str) -> list[str]:
    """Return the words of a name in small letters, with the signs that carry a meaning spelled out: C++ is not C#."""
    said = {"+": " plus ", "#": " sharp ", "&": " and ", "%": " percent "}
    plain = unicodedata.normalize("NFC", text).lower().strip().lstrip("#")
    return "".join(said.get(char) or (char if char.isalnum() or unicodedata.category(char)[0] == "M" else " ")
                   for char in plain).split()


@dataclass(frozen=True)
class Kind:
    """One of the three kinds of page: source, aggregate or derived."""

    type: str
    heading: str
    slug: re.Pattern[str]
    slug_form: str
    sections: tuple[str, ...]
    # Fields that must be `true` when they are there.
    marks: frozenset[str]
    # Other optional fields.
    optional: frozenset[str] = field(default_factory=frozenset)

    @cached_property
    def fields(self) -> frozenset[str]:
        return frozenset(REQUIRED_FIELDS) | self.marks | self.optional

    @property
    def in_source_layer(self) -> bool:
        return self.type != DERIVED

    def allows_slug(self, slug: str) -> bool:
        match = self.slug.fullmatch(slug)
        if match is None:
            return False
        if match.lastindex:
            try:
                date.fromisoformat(match[1])
            except ValueError:
                return False
        return True


@dataclass(frozen=True)
class Schema:
    kinds: tuple[Kind, ...]  # in index order

    @cached_property
    def by_type(self) -> dict[str, Kind]:
        return {kind.type: kind for kind in self.kinds}

    def of_slug(self, slug: str) -> Kind | None:
        return next((kind for kind in self.kinds if kind.allows_slug(slug)), None)


def build(config: Config) -> Schema:
    aggregates = [
        Kind(
            type=page_type.name,
            heading=page_type.heading,
            slug=re.compile(re.escape(page_type.name) + _DATED),
            slug_form=f"{page_type.name}-<YYYY-MM-DD>-<name>",
            sections=("Summary", "Across sources", TRACES),
            marks=MARKS | {"suppress_in_prose_promotion"},
        )
        for page_type in config.types
    ]
    source = Kind(
        type=SOURCE,
        heading="Sources",
        slug=re.compile(r"source-[a-z0-9]+-[a-z0-9][a-z0-9-]*"),
        slug_form="source-<key>-<shortname>",
        sections=("Summary", "Content", TRACES),
        marks=MARKS,
        optional=frozenset({"supersedes"}),
    )
    derived = Kind(
        type=DERIVED,
        heading="Derived",
        slug=re.compile(re.escape(DERIVED_PREFIX.rstrip("-")) + _DATED),
        slug_form="derived-<YYYY-MM-DD>-<name>",
        sections=(QUESTION, "Factual grounding", "Synthesis", "Caveats"),
        marks=MARKS | {"suppress_stale_by_citation"},
        optional=frozenset({"derived_citations", STALE_BY_CITATION}),
    )
    return Schema((source, *aggregates, derived))
