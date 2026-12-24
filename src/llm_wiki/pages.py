"""Reading pages: frontmatter, sections and wikilinks."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any

from llm_wiki import yamlio
from llm_wiki.paths import SYSTEM_PAGES, Vault
from llm_wiki.schema import SAFE_SLUG

_FRONTMATTER = re.compile(r"---\n(.*?)(?:^)---(?:\n|\Z)", re.DOTALL | re.MULTILINE)
_HEADING = re.compile(r"##[ \t]+(.*)")
# Markdown's own rules for what a code fence may stand in. More than three spaces make a line indented text.
_QUOTE = re.compile(r" {0,3}> ?")
_ITEM = re.compile(r" {0,3}(?:[-*+]|\d{1,9}[.)])(?: {1,4}(?! )| (?= )|$)")
# In the middle of a paragraph, an empty marker or a number other than 1 is part of the sentence.
_NOT_AFTER_TEXT = re.compile(r" *(?:(?!0*1[.)])\d|\S+$)")
_RULE = re.compile(r" {0,3}([-*_])(?: *\1){2,}")
_ANY_HEADING = re.compile(r" {0,3}#{1,6}(?: |$)")
_MAX_DEPTH = 100  # nobody nests deeper, and without a limit one long line of markers takes minutes
# With another backtick behind it, ``` is code within a line and no fence.
_FENCE = re.compile(r" {0,3}(`{3,}(?=[^`]*$)|~{3,})(.*)")
_ESCAPE_OR_CODE_SPAN = re.compile(r"\\.|(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")
# Found by its opening alone, so odd text inside a link cannot hide it. The third part is missing if it never closes.
_WIKILINK = re.compile(r"(!?)\[\[([^\[\]|#\n]*)(\]\]|[|#](?:(?!\[\[|\n\n).)*?\]\])?", re.DOTALL)
_ATTACHMENT = re.compile(r"\.(?!md$)[A-Za-z0-9]+$")


def link_target(inner: str) -> str:
    """Return the page a link names: `slug`, `slug|text`, `slug#heading`, and `slug\\|text` in a table."""
    return re.split(r"\\?\||#", inner, maxsplit=1)[0].strip()


def wikilinks(text: str) -> list[str]:
    """Return the page each link points to. Links in code, to a heading on the same page and to images do not count."""
    prose = "\n".join(
        _ESCAPE_OR_CODE_SPAN.sub(lambda match: "" if match[1] else match[0], line)
        for line, code in code_lines(text) if not code
    )
    found = []
    for embed, name, rest in _WIKILINK.findall(prose):
        target = link_target(name if rest == "]]" else name + rest[:1])
        same_page = not target and rest.startswith("#")
        if not rest:
            found.append(f"{name.strip()[:80]} (not a whole link)")
        elif not same_page and not (embed and _ATTACHMENT.search(target)):
            found.append(target)
    return found


def code_lines(text: str) -> Iterator[tuple[str, bool]]:
    """Yield each line and whether it belongs to a fenced code block, by the rules of CommonMark."""
    fence = ""
    containers: list[int] = []
    paragraph = False  # whether the line before was running text
    for line in text.split("\n"):
        depth, rest = _inside(line.expandtabs(4).rstrip(), containers)
        if fence and depth == len(containers):
            match = _FENCE.fullmatch(rest)
            yield line, True
            if match and match[1].startswith(fence) and not match[2]:
                fence = ""
            continue
        # A block ends with the quote or the list item it stands in, closed or not.
        fence = ""
        if paragraph and rest and depth < len(containers) and not (_opens(rest) or _is_no_text(rest)):
            yield line, False  # A sentence that wraps stays in its list item, indented or not.
            continue
        wraps = paragraph and depth == len(containers)
        del containers[depth:]
        while len(containers) < _MAX_DEPTH and not _RULE.fullmatch(rest):
            if match := _QUOTE.match(rest):
                containers.append(0)
            elif (match := _ITEM.match(rest)) and not (wraps and _NOT_AFTER_TEXT.match(rest)):
                # A marker with nothing behind it counts as if one space followed.
                containers.append(match.end() + (match.end() == len(rest)))
            else:
                break
            rest = rest[match.end():]
            wraps = False
        match = _FENCE.fullmatch(rest)
        if match:
            fence = match[1]
        paragraph = bool(rest) and not _is_no_text(rest) and (wraps or not rest.startswith("    "))
        yield line, bool(fence)


def _opens(line: str) -> bool:
    return bool(_QUOTE.match(line) or _ITEM.match(line))


def _is_no_text(line: str) -> bool:
    return bool(_FENCE.match(line) or _ANY_HEADING.match(line) or _RULE.fullmatch(line))


def _inside(line: str, containers: list[int]) -> tuple[int, str]:
    """Return how many of the open containers hold this line, and what is left of it.

    A container is a quote (0) or a list item (the width its lines are indented by).
    """
    for depth, width in enumerate(containers):
        if width:
            if line[:width].strip():
                return depth, line
            line = line[width:]
        elif match := _QUOTE.match(line):
            line = line[match.end():]
        else:
            return depth, line
    return len(containers), line


def _title(line: str) -> str | None:
    """Return the text of an H2 heading, without the #s that may close it."""
    match = _HEADING.fullmatch(line)
    if match is None:
        return None
    title = match[1].strip()
    without = title.rstrip("#")
    return title if without and without[-1] not in " \t" else without.rstrip()


@dataclass(frozen=True)
class Section:
    title: str
    text: str


@dataclass(frozen=True)
class Page:
    slug: str
    text: str
    front: dict[str, Any]
    body: str
    # Why the page cannot be read; front and body are then empty.
    error: str | None = None

    @cached_property
    def links(self) -> list[str]:
        return wikilinks(self.body)

    @cached_property
    def open_code_block(self) -> bool:
        """Whether a fenced code block runs on to the end of the page."""
        # One more line is code only if the block before it never closed.
        return list(code_lines(f"{self.body}\n"))[-1][1]

    @cached_property
    def sections(self) -> list[Section]:
        sections: list[Section] = []
        title: str | None = None
        lines: list[str] = []
        for line, code in code_lines(self.body):
            heading = None if code else _title(line)
            if heading is not None:
                if title is not None:
                    sections.append(Section(title, "\n".join(lines)))
                title, lines = heading, []
            else:
                lines.append(line)
        if title is not None:
            sections.append(Section(title, "\n".join(lines)))
        return sections


def front_title(text: str) -> str | None:
    """Return the title in the frontmatter of any Markdown file, if it has one."""
    match = _FRONTMATTER.match(text)
    try:
        front = yamlio.load(match[1], plain=True) if match else None
    except ValueError:
        return None
    title = front.get("title") if isinstance(front, dict) else None
    if not isinstance(title, str) or title in {"~", "null"}:
        return None
    return " ".join(title.split()) or None


def parse(slug: str, text: str) -> Page:
    match = _FRONTMATTER.match(text)
    if match is None:
        return Page(slug, text, {}, "", "no frontmatter: the page must start with a '---' block")
    try:
        front = yamlio.load(match[1])
    except ValueError as error:
        return Page(slug, text, {}, "", f"frontmatter is not valid YAML: {error}")
    if not isinstance(front, dict) or not all(isinstance(key, str) for key in front):
        return Page(slug, text, {}, "", "frontmatter must be a list of 'field: value' lines")
    return Page(slug, text, front, text[match.end() :])


def decode(slug: str, data: bytes) -> Page:
    try:
        return parse(slug, data.decode("utf-8"))
    except UnicodeDecodeError:
        return Page(slug, "", {}, "", "not UTF-8 text")


def files(vault: Vault) -> dict[str, Path]:
    """Return every live page by slug. misplaced() lists the Markdown files that are left out."""
    found = [*vault.wiki.glob("*.md"), *vault.derived.glob("*.md")]
    return {path.stem: path for path in sorted(found) if path.is_file() and _is_page(vault, path)}


def misplaced(vault: Vault) -> list[Path]:
    """Return the files in wiki/ that are no page: in the wrong folder, or with a name no page can have."""
    known = {vault.index, vault.log, *files(vault).values()}
    found = (path for path in vault.wiki.rglob("*.md") if path not in known and path.is_file())
    return sorted(path for path in found if not any(part[0] == "." for part in path.relative_to(vault.wiki).parts))


def _is_page(vault: Vault, path: Path) -> bool:
    slug = path.stem
    return SAFE_SLUG.fullmatch(slug) is not None and slug not in SYSTEM_PAGES and vault.page(slug) == path


def load_all(vault: Vault) -> dict[str, Page]:
    return {slug: decode(slug, path.read_bytes()) for slug, path in files(vault).items()}
