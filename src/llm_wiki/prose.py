"""What a text must not hold if everybody is to see all of it, as what it is."""

from __future__ import annotations

import itertools
import re
from collections.abc import Collection, Iterator, Sequence

from llm_wiki import pages
from llm_wiki.log import one_line
from llm_wiki.state import Wiki

# `[name]: text` is a definition or a footnote, and neither is shown where it stands.
_DEFINITION = re.compile(r"^[ \t>*+\d.)-]*\[(?!\[)[^\[\]]+\]:", re.MULTILINE)
_ITEM = re.compile(r"[ \t>]*(?:[-*+]|\d{1,9}[.)])(?:\s|$)")
_WORD = re.compile(r"(?<![A-Za-z0-9-])([A-Za-z0-9][A-Za-z0-9-]*)(\.md\b)?")


def odd(wiki: Wiki, text: str, live: Collection[str]) -> Iterator[str]:
    """Yield what would hide a part of the page, make it look like another one, or name a page without a link."""
    lines = list(pages.code_lines(text))
    if heading := next(_headings(lines), None):
        yield (f"no headings of the first or second level in there; the tool makes the sections. This would be one: "
               f"{_shown(heading)}")
    if list(pages.code_lines(f"{text}\n\nx"))[-1][1]:
        yield "a code block in there is not closed"
    outside = "\n".join("" if code else line for line, code in lines)
    yield from hiding(outside)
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


def hiding(text: str) -> Iterator[str]:
    """Yield what makes a program that shows the page leave a part of it out."""
    views = [pages.without_code(text), "\n".join(map(pages.without_code, text.split("\n")))]
    if found := next((match for view in views for match in pages.HIDES.finditer(view)), None):
        yield (f"no HTML and no comments in there, because they can hide what follows. Write < as &lt; and only one % "
               f"at a time: {_shown(found.string[found.start():])}")
    if found := next((match for view in views for match in _DEFINITION.finditer(view)), None):
        yield f"no `[name]: …` at the start of a line, because it is not shown: {_shown(found[0])}"


def _shown(text: str) -> str:
    return f"`{one_line(text)[:60]}`"
