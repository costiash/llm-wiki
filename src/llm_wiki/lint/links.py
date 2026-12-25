"""Changing where the links of a page lead, in its text and in its frontmatter."""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Iterable

from llm_wiki import pages, schema
from llm_wiki.lint.detect import linked
from llm_wiki.pages import Page

# Gets the page a link leads to, and returns where it leads from now on. None takes the link away.
Change = Callable[[str], "str | None"]
_LISTS = ("sources", "derived_citations")


def leading_to(old: Collection[str], new: str | None) -> Change:
    return lambda target: new if target in old else target


def relinked(page: Page, change: Change, *, front: bool = True, body: bool = True) -> str:
    """Return the text of a page with other links. No link of a page leads to the page itself."""

    def fitting(target: str) -> str | None:
        new = change(target)
        return None if new == page.slug != target else new

    text = page.text
    if body:
        # A line for traces is about its link, so without one there is nothing left to say.
        text = pages.without_traces(text, {
            entry for entry in pages.traces(text)
            if entry.targets and not entry.code
            and all(target and fitting(target) is None for target in entry.targets)})
        text = pages.relink(text, fitting, quoted=page.slug.startswith(f"{schema.DERIVED}-"))
    if front:
        for name in _LISTS:
            if name in page.front:
                text = with_links(text, page, name, map(fitting, linked(page, name)))
        if schema.STALE_BY_CITATION in page.front:
            text = with_path(text, page, map(fitting, linked(page, schema.STALE_BY_CITATION)))
        if "supersedes" in page.front:
            now = [fitting(target) for target in linked(page, "supersedes")]
            if now != linked(page, "supersedes"):
                text = (pages.with_field(text, "supersedes", json.dumps(f"[[{now[0]}]]")) if now and now[0]
                        else pages.without_field(text, "supersedes"))
    return text


def as_list(slugs: Iterable[str]) -> str:
    """Return links as YAML on one line."""
    return "[" + ", ".join(json.dumps(f"[[{slug}]]") for slug in slugs) + "]"


def with_links(text: str, page: Page, name: str, targets: Iterable[str | None]) -> str:
    """Return a page with these links in one field, each of them once. The field stays as it is if nothing changes."""
    wanted = list(dict.fromkeys(target for target in targets if target))
    return text if wanted == linked(page, name) else pages.with_field(text, name, as_list(wanted))


def with_path(text: str, page: Page, targets: Iterable[str | None]) -> str:
    """Set the way to the answer that is out of date. Without one, the mark says nothing and goes."""
    wanted = list(dict.fromkeys(target for target in targets if target and target != page.slug))
    if wanted == linked(page, schema.STALE_BY_CITATION):
        return text
    if not wanted:
        return pages.without_field(text, schema.STALE_BY_CITATION)
    return pages.with_field(text, schema.STALE_BY_CITATION, f"{{path: {as_list(wanted)}}}")
