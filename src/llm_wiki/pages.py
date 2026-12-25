"""Reading pages: frontmatter, sections and wikilinks."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any

from llm_wiki import yamlio
from llm_wiki.paths import DERIVED_PREFIX, SYSTEM_PAGES, Vault
from llm_wiki.schema import QUESTION, SAFE_SLUG, SOURCE, TRACES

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
# Code can go on in the next line, but not in the next paragraph.
_ESCAPE_OR_CODE_SPAN = re.compile(r"\\.|(?<!`)(`+)(?!`)((?:[^\n]|\n(?![ \t]*(?:\n|$)))+?)(?<!`)\1(?!`)")
# Found by its opening alone, so odd text inside a link cannot hide it. The third part is missing if it never closes.
_WIKILINK = re.compile(r"(!?)\[\[([^\[\]|#\n]*)(\]\]|[|#](?:(?!\[\[|\n\n).)*?\]\])?", re.DOTALL)
# A link that counts, with its text.
WHOLE_LINK = re.compile(r"\[\[[^\[\]|#\n]*(?:[|#](?:(?!\[\[|\n\n).)*?)?\]\]", re.DOTALL)
# What a program that shows a page can leave out: comments of Obsidian, and HTML by the rules of CommonMark. That is
# whole tags, and what begins a block of it at the start of a line. `a<b` is none.
_ATTRIBUTE = r"""\s+[A-Za-z_:][\w.:-]*(?:\s*=\s*(?:[^\s"'=<>`]+|'[^']*'|"[^"]*"))?"""
_BLOCKS = ("address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|dd|details|dialog|dir|div"
           "|dl|dt|fieldset|figcaption|figure|footer|form|frame|frameset|h[1-6]|head|header|hr|html|iframe|legend|li|link"
           "|main|menu|menuitem|nav|noframes|ol|optgroup|option|p|param|pre|script|search|section|style|summary|table"
           "|tbody|td|textarea|tfoot|th|thead|title|tr|track|ul")
HIDES = re.compile(
    rf"""<!--|<\?|<!(?=[A-Za-z\[])|%%|<[A-Za-z][A-Za-z0-9-]*(?:{_ATTRIBUTE})*\s*/?>|</[A-Za-z][A-Za-z0-9-]*\s*>"""
    rf"""|^[ \t>*+\d.)-]*</?(?:{_BLOCKS})(?=[\s/>]|$)""", re.IGNORECASE | re.MULTILINE)
NOT_UTF8 = "not UTF-8 text"
_WITH_LINKS = {"sources", "derived_citations", "supersedes"}
NOT_WHOLE = "(not a whole link)"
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


def _not_whole(name: str) -> str:
    return f"{name.strip()[:80]} {NOT_WHOLE}"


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
            found.append(_not_whole(name))
        elif not same_page and (images or not (embed and _ATTACHMENT.search(target))):
            found.append(target)
    return found


def relink(text: str, change: Callable[[str], str | None], *, quoted: bool = False) -> str:
    """Return a page whose text links elsewhere. `change` gets a target and returns the new one, or None for no link.

    What is no link stays as it is: code, and the question of an answer if `quoted` says that this is one.
    """
    match = _FRONTMATTER.match(text)
    start = match.end() if match else 0
    body = text[start:]
    hidden: set[int] = set()
    place, in_question = 0, False
    for line, code in code_lines(body):
        title = None if code else title_of(line)
        in_question = in_question if title is None else quoted and title == QUESTION
        if code or in_question:
            hidden.update(range(place, place + len(line)))
        else:
            for span in _ESCAPE_OR_CODE_SPAN.finditer(line):
                hidden.update(range(place + span.start(), place + span.end()) if span[1] else ())
        place += len(line) + 1

    def turn(found: re.Match[str]) -> str:
        embed, name, rest = found.groups()
        target = link_target(name if rest == "]]" else name + (rest or "")[:1])
        if found.start() in hidden or (rest and ((embed and _ATTACHMENT.search(target))
                                                 or (not target and rest.startswith("#")))):
            return found[0]
        if not rest:  # nobody can say where it was to end, so all that can happen is that the brackets go
            broken = _not_whole(name)
            return found[0] if change(broken) == broken else name
        new = change(target)
        if new == target:
            return found[0]
        shown = rest.rsplit("|", 1)[1] if "|" in rest else None
        if new is None:
            return shown.removesuffix("]]") if shown else _spoken(target)
        # A heading of the old page is none of the new one.
        return f"{embed}[[{new}" + (f"{chr(92) if name.endswith(chr(92)) else ''}|{shown}" if shown else "]]")

    return text[:start] + _WIKILINK.sub(turn, body)


def topic(slug: str) -> str:
    """Return the name of a page without its type and its date."""
    return re.sub(rf"^(?:[a-z0-9-]+?-\d{{4}}-\d{{2}}-\d{{2}}-|{SOURCE}-)(?=.)", "", slug)


def _spoken(slug: str) -> str:
    """Return the name of a page as words, for a sentence that had a link to it. Another word stays as it is."""
    return topic(slug).replace("-", " ") if topic(slug) != slug else slug


def without_code(line: str, instead: str = " ") -> str:
    """Return text without its code spans and without signs that a backslash makes plain."""
    return _ESCAPE_OR_CODE_SPAN.sub(lambda match: instead if match[1] else " ", line)


def as_read(text: str) -> str:
    """Return text without its code spans, and with the letters that stand behind a backslash. Brackets stay out."""
    return _ESCAPE_OR_CODE_SPAN.sub(lambda match: " " if match[1] or match[0][1] in "[]" else match[0][1], text)


def code_spans(line: str) -> list[str]:
    return [span[2] for span in _ESCAPE_OR_CODE_SPAN.finditer(line) if span[1]]


def on_one_line(text: str) -> str:
    """Return a line of text so that Markdown takes it for text, also if it starts like a heading or a code block."""
    if HIDES.search(without_code(text)):  # it would take the answer below it along
        text = re.sub(r"(\\.)|(<)(?=[!?/A-Za-z])|(%)(?=%)", lambda match: match[1] or (
            "\\<" if match[2] else "%\\"), text)
    if title_of(text) is None and not any(code for _, code in code_lines(text)):
        return text
    return re.sub(r"#|`|~", lambda match: f"\\{match[0]}", text, count=1)


def code_lines(text: str) -> Iterator[tuple[str, bool]]:
    """Yield each line and whether it belongs to a fenced code block."""
    return ((line, bool(part)) for line, part in code_parts(text))


OPENS, INNER, CLOSES = "opens", "inner", "closes"


def code_parts(text: str) -> Iterator[tuple[str, str]]:
    """Yield each line and what it is to a fenced code block, by the rules of CommonMark: one of these, or nothing."""
    fence = ""
    containers: list[int] = []
    paragraph = False  # whether the line before was running text
    for line in text.split("\n"):
        depth, rest = _inside(line.expandtabs(4).rstrip(), containers)
        if fence and depth == len(containers):
            match = _FENCE.fullmatch(rest)
            closes = match is not None and match[1].startswith(fence) and not match[2]
            yield line, CLOSES if closes else INNER
            if closes:
                fence = ""
            continue
        # A block ends with the quote or the list item it stands in, closed or not.
        fence = ""
        if paragraph and rest and depth < len(containers) and not (_opens(rest) or _is_no_text(rest)):
            yield line, ""  # A sentence that wraps stays in its list item, indented or not.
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
        yield line, OPENS if fence else ""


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


def title_of(line: str) -> str | None:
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
        return wikilinks(self._without(QUESTION) if self.slug.startswith(DERIVED_PREFIX) else self.body)

    @cached_property
    def cited(self) -> list[str]:
        """The pages the text rests on: a line under the traces only says that a page is named there."""
        return wikilinks(self._without(TRACES, *([QUESTION] if self.slug.startswith(DERIVED_PREFIX) else [])))

    def _without(self, *titles: str) -> str:
        """Return the body with empty lines in the place of these sections."""
        lines, out = [], False
        for line, code in code_lines(self.body):
            title = None if code else title_of(line)
            out = out if title is None else title in titles
            lines.append("" if out else line)
        return "\n".join(lines)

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
            heading = None if code else title_of(line)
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
        return Page(slug, "", {}, "", NOT_UTF8)


class UnreadableText(str):
    """The value of a field that is no YAML. Nobody can keep it as it is, only the field."""

    __slots__ = ()


def salvaged(slug: str, data: bytes) -> Page:
    """Read what can be read of a damaged page, so that its repair loses nothing a person decided.

    The page keeps its error. Its text has plain line ends, and each field is read by itself.
    """
    page = decode(slug, data)
    if not page.error:
        return page
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", "replace")  # what an old editor writes
    front: dict[str, Any] = {}
    block, body = _split(text.replace("\r\n", "\n"))
    for each in re.split(r"^(?=[^\s#\-\]}][^\n]*?:)", block, flags=re.MULTILINE):
        try:
            fields = yamlio.load(each)
        except ValueError:  # its name and its links are still there to be seen
            name, colon, value = each.partition(":")
            name = name.strip(" \t'\"")
            linked = [f"[[{target}]]" for target in wikilinks(value)] if name in _WITH_LINKS else []
            fields = {name: linked or _first_line(value) or UnreadableText(value.strip())} if colon else {}
        front |= {name: value for name, value in fields.items() if isinstance(name, str)
                  } if isinstance(fields, dict) else {}
    return Page(slug, f"---\n{block}---\n{body}" if block else body, front, body, page.error)


def _first_line(value: str) -> object:
    """Return the value of a field that is right but for the lines below it, such as the marks git leaves behind."""
    try:
        fields = yamlio.load(f"value:{value}".split("\n", maxsplit=1)[0])
    except ValueError:
        return None
    return fields.get("value") if isinstance(fields, dict) else None


def _split(text: str) -> tuple[str, str]:
    """Return the frontmatter and the body, also where its marks are written wrong, stand too low, or are missing."""
    lines = text.split("\n")
    heading = next((number for number, line in enumerate(lines) if line.startswith("## ")), len(lines))
    marks = [number for number, line in enumerate(lines[:heading]) if line.strip() == "---"]
    fields = [number for number, line in enumerate(lines[:heading])
              if re.match(r"\s*(?:type|created|updated)\s*:", line)]
    if not fields:
        return "", text
    start = max((number + 1 for number in marks if number < fields[0]), default=fields[0])
    end = next((number for number in marks if number > fields[0]), None)
    if end is None:
        end = next((number for number in range(fields[-1] + 1, len(lines)) if not lines[number].strip()
                    or lines[number].startswith("#")), len(lines))
        return "".join(f"{line}\n" for line in lines[start:end]), "\n".join(lines[end:])
    return "".join(f"{line}\n" for line in lines[start:end]), "\n".join(lines[end + 1:])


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
    line = f"{name}: {value}"
    front, count = _field(name).subn(lambda found: f"{line}{found[2] or ''}\n", match[1], count=1)
    front += "" if count else f"{line}\n"
    return f"---\n{_checked(match[1], front, name, line)}{text[match.end(1):]}"


def _checked(before: str, front: str, name: str, line: str | None) -> str:
    """Return the new frontmatter, made in a second way if the first one did not understand how a person wrote it."""

    def read(text: str) -> dict[object, object] | None:
        try:
            data = yamlio.load(text)
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    old = read(before)
    if old is None:
        return front
    wanted = {key: value for key, value in old.items() if key != name} | ((read(line) or {}) if line else {})
    if read(front) == wanted or name not in old:
        return front
    lines = before.split("\n")
    start, end = yamlio.lines_of(before, name)
    while end > start + 1 and (not lines[end - 1].strip() or lines[end - 1].lstrip().startswith("#")):
        end -= 1
    lines[start:end] = [line] if line else []
    again = "\n".join(lines)
    return again if read(again) == wanted else front


def without_field(text: str, name: str) -> str:
    match = _FRONTMATTER.match(text)
    if match is None:
        return text
    front = _field(name).sub("", match[1], count=1)
    return f"---\n{_checked(match[1], front, name, None)}{text[match.end(1):]}"


def _traces_at(text: str) -> tuple[int, list[str], list[int]]:
    """Return where the body starts, its lines, and the numbers of the lines in its section for traces."""
    match = _FRONTMATTER.match(text)
    start = match.end() if match else 0
    inside, numbers = False, []
    for number, (content, code) in enumerate(code_lines(text[start:])):
        title = None if code else title_of(content)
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
        return [None if target.endswith(NOT_WHOLE) else target for target in found]


def traces(text: str) -> list[Trace]:
    """Return the entries for traces, whatever a person made of them, and also under a heading like `## traces:`."""
    match = _FRONTMATTER.match(text)
    body = text[match.end():] if match else text
    lines = body.split("\n")
    found: list[list[int]] = []
    in_code: set[int] = set()
    inside = first = False
    for number, (content, code) in enumerate(code_lines(body)):
        title = None if code else title_of(content)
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


def without_traces(text: str, dropped: Collection[str | Trace]) -> str:
    """Return a page without these entries for traces, each of them given as such or by its text."""
    drop = {number for entry in traces(text) if {entry, entry.text} & {*dropped} for number in entry.numbers}
    start, lines, _ = _traces_at(text)
    return text[:start] + "\n".join(line for number, line in enumerate(lines) if number not in drop) if drop else text
