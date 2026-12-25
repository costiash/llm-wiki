"""Reading pages: frontmatter, sections and wikilinks."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Iterator
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any

from llm_wiki import yamlio
from llm_wiki.paths import DERIVED_PREFIX, SYSTEM_PAGES, Vault
from llm_wiki.schema import QUESTION, SAFE_SLUG, TRACES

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
_NOT_WHOLE = "(not a whole link)"
_ATTACHMENT = re.compile(r"\.(?!md$)[A-Za-z0-9]+$")


def link_target(inner: str) -> str:
    """Return the page a link names: `slug`, `slug|text`, `slug#heading`, and `slug\\|text` in a table."""
    return re.split(r"\\?\||#", inner, maxsplit=1)[0].strip()


def same_letters(text: str) -> str:
    """Return a text so that it can be compared: `é` is one character or two, depending on who typed it."""
    return unicodedata.normalize("NFC", text)


def is_same(one: object, other: object) -> bool:
    """Return whether two values from a frontmatter read the same."""
    return same_letters(repr(one)) == same_letters(repr(other))


def wikilinks(text: str, *, images: bool = False) -> list[str]:
    """Return the page each link points to. Links in code and to a heading on the same page do not count.

    Pictures and other files that are shown in the page count only if they are asked for.
    """
    prose = "\n".join(
        _ESCAPE_OR_CODE_SPAN.sub(lambda match: "" if match[1] else match[0], line)
        for line, code in code_lines(text) if not code
    )
    found = []
    for embed, name, rest in _WIKILINK.findall(prose):
        target = link_target(name if rest == "]]" else name + rest[:1])
        same_page = not target and rest.startswith("#")
        if not rest:
            found.append(f"{name.strip()[:80]} {_NOT_WHOLE}")
        elif not same_page and (images or not (embed and _ATTACHMENT.search(target))):
            found.append(target)
    return found


def on_one_line(text: str) -> str:
    """Return a line of text so that Markdown takes it for text, also if it starts like a heading or a code block."""
    if _title(text) is None and not any(code for _, code in code_lines(text)):
        return text
    return re.sub(r"#|`|~", lambda match: f"\\{match[0]}", text, count=1)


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
        """The pages the text links to. The question of an answer is quoted: what somebody typed there is no link."""
        if not self.slug.startswith(DERIVED_PREFIX):
            return wikilinks(self.body)
        lines, quoted = [], False
        for line, code in code_lines(self.body):
            title = None if code else _title(line)
            quoted = quoted if title is None else title == QUESTION
            lines.append("" if quoted else line)
        return wikilinks("\n".join(lines))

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
    if match is None and text.startswith("---\r\n"):
        return Page(slug, text, {}, "", "its lines end as on Windows (CRLF); save it with plain line ends (LF)")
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


def _field(name: str) -> re.Pattern[str]:
    """Match a field of the frontmatter: its value, a comment behind that, and the lines the value goes on in."""
    value = r"""(?:"(?:\\.|[^"\\\n])*"|'[^'\n]*'|(?<![ \t])#|[^#\n])*?"""
    # The lines of a value that goes on below its name are indented, or are a list. Comments are nobody's value.
    return re.compile(rf"^{re.escape(name)}[ \t]*:[ \t]*({value})([ \t]+#.*)?\n"
                      r"((?:(?:[ \t]*#.*\n)*(?:[ \t]+[^\s#]|-[ \t]).*\n)*)",
                      re.MULTILINE)


def raw_field(text: str, name: str) -> str | None:
    """Return a field of the frontmatter as it is written, if it stands on one line."""
    match = _FRONTMATTER.match(text)
    found = _field(name).search(match[1]) if match else None
    return found[1].strip() or None if found and not found[3] else None


def with_field(text: str, name: str, value: str) -> str:
    """Return a page with one field of its frontmatter set. `value` is YAML and fits on one line."""
    match = _FRONTMATTER.match(text)
    if match is None:
        return text
    front, line = match[1], f"{name}: {value}"
    front, count = _field(name).subn(lambda found: f"{line}{found[2] or ''}\n", front, count=1)
    front += "" if count else f"{line}\n"
    return f"---\n{front}{text[match.end(1):]}"


def without_field(text: str, name: str) -> str:
    match = _FRONTMATTER.match(text)
    return f"---\n{_field(name).sub('', match[1], count=1)}{text[match.end(1):]}" if match else text


def _traces_at(text: str) -> tuple[int, list[str], list[int]]:
    """Return where the body starts, its lines, and the numbers of the lines in its section for traces."""
    match = _FRONTMATTER.match(text)
    start = match.end() if match else 0
    inside, numbers = False, []
    for number, (content, code) in enumerate(code_lines(text[start:])):
        title = None if code else _title(content)
        if title is not None:
            if inside:
                break
            inside = title == TRACES
        if inside:
            numbers.append(number)
    return start, text[start:].split("\n"), numbers


def with_trace(text: str, line: str) -> str | None:
    """Return a page with one more line at the end of its section for traces, or None if it has no place for one."""
    start, lines, numbers = _traces_at(text)
    if not numbers:
        return None
    last = max((number for number in numbers if lines[number].strip()), default=numbers[0])
    lines[last + 1:last + 1] = ["", line] if last == numbers[0] else [line]
    body = "\n".join(lines).rstrip("\n") + "\n"
    # In a code block that is still open, nobody would see it as a link.
    return text[:start] + body if (line, False) in code_lines(body) else None


@dataclass(frozen=True)
class Trace:
    """One entry under the traces: a line, and the indented lines below it."""

    text: str
    numbers: tuple[int, ...]
    code: bool = False  # it stands in a code block, where nothing is a link

    @property
    def targets(self) -> list[str | None]:
        """Everything it leads to. None is a link that nobody can follow, because it is not whole."""
        found = [target for target in wikilinks(self.text, images=True) if target]
        return [None if target.endswith(_NOT_WHOLE) else target for target in found]


def traces(text: str) -> list[Trace]:
    """Return the entries for traces, whatever a person made of them, and also under a heading like `## traces:`."""
    match = _FRONTMATTER.match(text)
    body = text[match.end():] if match else text
    lines = body.split("\n")
    found: list[list[int]] = []
    in_code: set[int] = set()
    inside = first = False
    for number, (content, code) in enumerate(code_lines(body)):
        title = None if code else _title(content)
        if title is not None:
            inside = title.strip(" \t*_:").casefold() == TRACES.casefold()
            first = True
        elif inside and content.strip():
            in_code |= {number} if code else set()
            if not first and content[0].isspace():
                found[-1].append(number)
            else:
                found.append([number])
            first = False
    return [Trace("\n".join(lines[number].rstrip() for number in entry), tuple(entry), entry[0] in in_code)
            for entry in found]


def without_traces(text: str, dropped: Collection[str]) -> str:
    """Return a page without the entries for traces that have one of these texts."""
    drop = {number for entry in traces(text) if entry.text in dropped for number in entry.numbers}
    start, lines, _ = _traces_at(text)
    return text[:start] + "\n".join(line for number, line in enumerate(lines) if number not in drop) if drop else text
