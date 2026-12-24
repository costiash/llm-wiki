"""index.md, generated from the pages. Nobody writes it by hand."""

from __future__ import annotations

from collections.abc import Mapping

from llm_wiki.pages import Page
from llm_wiki.schema import DERIVED, SOURCE, Schema

UNREADABLE = "(this page cannot be read; run a lint pass)"


def render(pages: Mapping[str, Page], schema: Schema) -> str:
    groups: dict[str, list[str]] = {kind.heading: [] for kind in schema.kinds}
    for slug in sorted(pages):
        page = pages[slug]
        # A page damaged by hand stays listed. One bad page must not stop every commit.
        page_type = page.front.get("type")
        kind = schema.by_type.get(page_type) if isinstance(page_type, str) else None
        kind = kind or schema.of_slug(slug) or schema.by_type[DERIVED if slug.startswith(f"{DERIVED}-") else SOURCE]
        summary = page.front.get("index_summary")
        text = " ".join(summary.split()) if isinstance(summary, str) else ""
        groups[kind.heading].append(f"- [[{slug}]] — {text or UNREADABLE}\n")
    return "# Index\n" + "".join(f"\n## {heading}\n{''.join(lines)}" for heading, lines in groups.items())
