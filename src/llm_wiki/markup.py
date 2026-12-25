"""Shows Markdown as HTML. Knows the few signs that pages and reports use, and shows everything else as it is.

No text may get lost here: a word that is not on the page was never said. So a sign that is not clearly one stays.
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable, Iterator
from functools import partial

from llm_wiki import pages

# Gets the page a link names, the words it shows instead (or nothing) and the link as it stands; returns HTML.
Link = Callable[[str, str, str], str]
_LEAF = re.compile(r"(?<!`)(?P<tick>`+)(?!`)(?P<code>.+?)(?<!`)(?P=tick)(?!`)"
                   r"|\\(?P<plain>[!-/:-@\[-`{-~])|(?P<entity>&(?:lt|gt|amp|quot|#\d{1,7});)"
                   rf"|(?P<link>{pages.WHOLE_LINK.pattern})", re.DOTALL)
# A star opens only where a word begins and closes only where one ends. In `src/*.py` and `(*)` it is just a star.
_OPENS = r"(?<![^\s([{\"'\u201c\u2018\u2014-])"
_WORD = r"(?=[^\s.,;:!?)\]}/])"
_CLOSES = r"(?=$|[\s.,;:!?)\]}\"'\u201d\u2019\u2014-])"
_BOLD = re.compile(rf"{_OPENS}\*\*(?!\*){_WORD}((?:(?!\*\*).){{1,2000}}?)(?<=[^\s*/])\*\*(?!\*){_CLOSES}", re.DOTALL)
_ITALIC = re.compile(rf"(?:(?<=<strong>)|{_OPENS})\*(?!\*){_WORD}([^*<]{{1,2000}}?)(?<=[^\s*/(])\*"
                     rf"(?:(?=</strong>)|{_CLOSES})")
_HELD = re.compile("\ue000(\\d+)\ue001")
_ITEM = re.compile(r"(\s*)(?:[-*+]|(\d{1,3})[.)])[ \t]+(\S.*)")  # `2020.` is a year
_HEADING = re.compile(r" {0,3}(#{1,6})[ \t]+(\S.*)")
_QUOTE = re.compile(r" {0,3}>")
_RULE = re.compile(r" {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*")
_UNDER_HEAD = re.compile(r"\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*")


def inline(text: str, link: Link, *, typed: bool = False) -> str:
    """Return running text as HTML. What a person typed keeps its backslashes: it was not written as Markdown."""
    held: list[str] = []

    def hold(match: re.Match[str]) -> str:
        if match["code"] is not None:
            code = match["code"].replace("\n", " ")
            held.append(f"<code>{html.escape(code.strip() or code)}</code>")
        elif match["link"] is not None:
            name, _, shown = match["link"][2:-2].partition("|")
            held.append(link(pages.link_target(name.partition("#")[0]), shown.strip(), match["link"]))
        elif match["plain"]:
            held.append(html.escape(match[0] if typed else match["plain"]))
        else:
            sign = html.unescape(match["entity"])
            held.append(html.escape(sign if sign.isprintable() else match[0]))  # not one that turns digits around
        return f"\ue000{len(held) - 1}\ue001"

    shown = html.escape(_LEAF.sub(hold, re.sub("[\ue000\ue001]", "", text)))
    shown = _ITALIC.sub(r"<em>\1</em>", _BOLD.sub(r"<strong>\1</strong>", shown))
    return _HELD.sub(lambda match: held[int(match[1])], shown)


def blocks(text: str, link: Link, *, typed: bool = False) -> str:
    """Return a text as HTML: paragraphs, lists, small headings, quotes, tables and blocks of code."""
    return "\n".join(_blocks(list(pages.code_parts(text)), partial(inline, link=link, typed=typed)))


def _blocks(lines: list[tuple[str, str]], show: Callable[[str], str]) -> Iterator[str]:
    place = 0
    while place < len(lines):
        line, code = lines[place]
        end = place + 1
        if code:
            end = _until(lines, end, lambda _, code: code in {"", pages.OPENS})
            yield from _code(lines[place:end])
        elif not line.strip():
            pass
        elif heading := _HEADING.fullmatch(line):
            yield f"<h4>{show(heading[2])}</h4>"
        elif _RULE.fullmatch(line):
            yield "<hr>"
        elif _QUOTE.match(line):
            end = _until(lines, end, lambda line, code: bool(code) or not line.strip())
            inner = [re.sub(r"^\s*(?:>\s?)+", "", line) for line, _ in lines[place:end]]
            yield f"<blockquote>{chr(10).join(_blocks([*pages.code_parts(chr(10).join(inner))], show))}</blockquote>"
        elif _is_table(lines, place):
            end = _until(lines, end, lambda line, code: bool(code) or "|" not in line)
            yield _table([line for line, _ in lines[place:end]], show)
        elif _ITEM.fullmatch(line):
            end = _end_of_list(lines, end)
            yield _list([line for line, _ in lines[place:end]], show)
        else:
            while end < len(lines) and not (lines[end][1] or _breaks(lines[end][0]) or _is_table(lines, end)):
                end += 1
            yield f"<p>{show(chr(10).join(line.strip() for line, _ in lines[place:end]))}</p>"
        place = end


def _until(lines: list[tuple[str, str]], place: int, ends: Callable[[str, str], bool]) -> int:
    return next((number for number in range(place, len(lines)) if ends(*lines[number])), len(lines))


def _breaks(line: str) -> bool:
    """Return whether a line ends the paragraph above it. A number does only if it is 1, or years would make lists."""
    item = _ITEM.fullmatch(line)
    return not line.strip() or bool(_HEADING.fullmatch(line) or _QUOTE.match(line) or _RULE.fullmatch(line)) or (
        item is not None and item[2] in {None, "1"})


def _is_table(lines: list[tuple[str, str]], place: int) -> bool:
    below = lines[place + 1] if place + 1 < len(lines) else ("", False)
    return "|" in lines[place][0] and "|" in below[0] and not below[1] and bool(_UNDER_HEAD.fullmatch(below[0]))


def _end_of_list(lines: list[tuple[str, str]], place: int) -> int:
    for number in range(place, len(lines)):
        line, code = lines[number]
        gap = not lines[number - 1][0].strip()
        if code or (line.strip() and not _ITEM.fullmatch(line) and (
                _breaks(line) or (gap and not line.startswith((" ", "\t"))))):
            return number
    return len(lines)


def _list(lines: list[str], show: Callable[[str], str]) -> str:
    items: list[tuple[int, str, list[str]]] = []
    count: dict[int, int] = {}  # depth -> the last number there; Markdown counts on from the first one
    for line in lines:
        match = _ITEM.fullmatch(line)
        if match is None:
            items[-1][2].append(line.strip())
            continue
        depth = min(len(match[1].expandtabs(4)) // 2, 4)
        count = {at: number for at, number in count.items() if at < depth or (at == depth and match[2])}
        if match[2]:
            count[depth] = count[depth] + 1 if depth in count else int(match[2])
        items.append((depth, f'<span class="number">{count[depth]}.</span> ' if match[2] else "", [match[3]]))
    return '<ul class="list">' + "".join(
        f'<li class="in{depth}{" numbered" if number else ""}">{number}{show(chr(10).join(text).strip())}</li>'
        for depth, number, text in items) + "</ul>"


def _table(lines: list[str], show: Callable[[str], str]) -> str:
    def row(line: str, tag: str) -> str:
        inner = re.sub(r"^\s*\||(?<!\\)\|\s*$", "", line)
        cells = (cell.strip().replace("\\|", "|") for cell in re.split(r"(?<!\\)\|", inner))
        return "<tr>" + "".join(f"<{tag}>{show(cell)}</{tag}>" for cell in cells) + "</tr>"

    return (f'<div class="wide"><table><thead>{row(lines[0], "th")}</thead>'
            f'<tbody>{"".join(row(line, "td") for line in lines[2:])}</tbody></table></div>')


def _code(lines: list[tuple[str, str]]) -> Iterator[str]:
    """Yield a block of code without the lines that open and close it, and what the first one says beyond a language."""
    about = re.search(r"(?:`{3,}|~{3,})(.*)", lines[0][0])
    if about and re.search(r"[^\w+#-]", about[1].strip()):
        yield f'<p class="soft">{html.escape(about[1].strip())}</p>'
    inner = [line for line, part in lines if part == pages.INNER]
    yield f'<pre tabindex="0">{html.escape(chr(10).join(inner))}</pre>'
