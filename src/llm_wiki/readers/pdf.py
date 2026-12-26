"""PDF files, read with the `lit` program. Pages whose text cannot be read as text go through text recognition."""

from __future__ import annotations

import json
import re
import tempfile
import textwrap
import zlib
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from llm_wiki.readers import Document, Origin, UnreadableError, last_line, run_tool, tidy, title_from_name

READ_SECONDS = 600
RECOGNISE_SECONDS = 1200
MAX_PAGES = 100_000  # without a number, lit stops at 1000 pages and says nothing
MAX_UNPACKED = 50_000_000
WORKERS = 2  # more can freeze a laptop
_BANNER = re.compile(r"(?:the )?(?:\w+ )?(?:journal|proceedings|transactions|annals|archives|bulletin) (?:of|on|for)\b"
                     r"|.*\b(?:vol(?:ume)?|issn|doi|no)\b\.?:? ?\d|https?:|www\.|arxiv:|downloaded from",
                     re.IGNORECASE)
# With limits on every part, so that no file can make this slow.
_PACKED = re.compile(rb"/Filter\s{0,9}(?:\[\s{0,9})?/FlateDecode[^<>]{0,300}(?:<<[^<>]{0,300}>>[^<>]{0,300})?>>"
                     rb"\s{0,9}stream\r?\n")


def read(data: bytes, origin: Origin) -> Document:
    with tempfile.TemporaryDirectory(prefix="llm-wiki-") as folder:
        file = Path(folder) / "source.pdf"
        file.write_bytes(data)
        pages = _parse(file, READ_SECONDS, "--no-ocr", "--complexity", "--extract-text-metadata")
        texts = {page["page"]: _page_text(page) for page in pages}
        warnings = _recognise(file, pages, texts)
    empty = [number for number, text in texts.items() if not text]
    if len(empty) == len(texts):
        advice = "If you can read it yourself, save the text as a Markdown file and add that"
        raise UnreadableError("; ".join([f"{origin.name} has no text that can be read. {advice}", *warnings]))
    if empty:
        warnings.append(f"no text on {_numbers(empty)}: empty, a picture without words, or damaged")
    if _is_damaged(data):
        warnings.append("a part of this file is damaged, so some of its text may be missing")
    text = "\n\n".join(f"[page {number}]\n{texts[number]}" for number in sorted(texts))
    return Document(_title(pages) or title_from_name(origin.name), "", text, len(texts), warnings)


def _parse(file: Path, seconds: int, *options: str) -> list[dict[str, Any]]:
    out = file.with_name("out.json")
    out.unlink(missing_ok=True)
    result = run_tool(["lit", "parse", "--format", "json", "--quiet", "--max-pages", str(MAX_PAGES), *options,
                       "-o", str(out), str(file)], seconds)
    if result.returncode:
        raise UnreadableError(_reason(last_line(result.stderr.decode("utf-8", "replace"))))
    try:
        pages: list[dict[str, Any]] = json.loads(out.read_bytes())["pages"]
        if not all(isinstance(page["page"], int) and isinstance(page["text"], str) and
                   isinstance(page["text_items"], list) for page in pages):
            raise TypeError  # noqa: TRY301 - handled just below, like the other ways to be wrong
    except (OSError, ValueError, KeyError, TypeError):
        raise UnreadableError("lit answered in a form llm-wiki does not know; it needs lit 2.x") from None
    return pages


def _reason(message: str) -> str:
    if "password" in message:
        return "this PDF needs a password; save a copy without one and add that"
    if "invalid PDF" in message:
        return "this is not a PDF file, or it is cut off"
    return f"lit failed: {message}"


def _is_damaged(data: bytes) -> bool:
    """Whether a packed part of the file cannot be unpacked. lit leaves out what it cannot read and says nothing."""
    if b"/Encrypt" in data:
        return False
    at = 0
    while match := _PACKED.search(data, at):
        end, unpacker = data.find(b"endstream", match.end()), zlib.decompressobj()
        if end < 0:
            return True
        at = end
        try:
            plain = unpacker.decompress(data[match.end():end], MAX_UNPACKED)
        except zlib.error:
            return True
        if not unpacker.eof and len(plain) < MAX_UNPACKED:
            return True
    return False


def _hides_text(facts: dict[str, Any]) -> bool:
    """Whether a page may show words that are not in its text.

    lit also wants recognition for a page of text with a figure on it, and that page is fine. A page without any text
    is not known to be empty: it can be a scan in strips, or letters drawn as shapes (`vector-text`), and lit flags
    both.
    """
    if not facts["needs_ocr"] or facts["is_garbled"] or {"no-text", "vector-text"} & set(facts["reasons"]):
        return bool(facts["needs_ocr"])
    if "sparse-text" in facts["reasons"]:
        return bool(facts["full_page_image"] or facts["has_substantial_images"])
    # A scan that somebody put the text behind. It may be in another language than recognition reads here.
    return bool(facts["full_page_image"]) and "invisible-text-layer" not in facts["reasons"]


def _recognise(file: Path, pages: list[dict[str, Any]], texts: dict[int, str]) -> list[str]:
    """Fill in the pages that hide text."""
    try:
        scans = [page["page"] for page in pages if _hides_text(page["complexity"])]
        garbled = {page["page"] for page in pages if page["complexity"]["is_garbled"]}
    except (KeyError, TypeError):
        raise UnreadableError("lit does not say which pages are scans; it needs lit 2.26 or newer") from None
    if not scans:
        return []
    try:
        found = _parse(file, RECOGNISE_SECONDS, "--num-workers", str(WORKERS), "--ocr-backend", "tesseract",
                       "--target-pages", ",".join(map(str, scans)))
    except UnreadableError as error:
        why = "text recognition failed (its first use needs the internet)"
        return [f"{_numbers(scans)} could not be read, because {why}: {error}"]
    recognised = []
    for page in found:
        number, text = page["page"], _page_text(page)
        if text and (number in garbled or _letters(text) > _letters(texts[number])):
            texts[number] = text
            recognised.append(number)
    warnings = []
    if recognised:
        warnings.append(f"{_numbers(recognised)} came from text recognition, which reads English; check numbers "
                        "and names")
    if unread := sorted(garbled - set(recognised)):
        warnings.append(f"the letters on {_numbers(unread)} make no sense: the file does not say what they mean")
    return warnings


def _letters(text: str) -> int:
    return sum(map(str.isalnum, text))


def _numbers(pages: list[int]) -> str:
    shown = ", ".join(map(str, pages[:20])) + (f" and {len(pages) - 20} more" if len(pages) > 20 else "")
    return f"page{'s' if len(pages) > 1 else ''} {shown}"


def _page_text(page: dict[str, Any]) -> str:
    return tidy(textwrap.dedent(page["text"].expandtabs())).strip()


@dataclass
class _Line:
    top: float
    size: float
    text: str


def _title(pages: list[dict[str, Any]]) -> str | None:
    """Guess the title: the largest text in the upper part of page one that is no journal banner."""
    try:
        if pages[0]["complexity"]["full_page_image"] or pages[0]["complexity"]["is_garbled"]:
            return None  # the text in the file is a stamp, or nonsense
        lines = _lines_of(pages[0]["text_items"])
        limit = pages[0]["height"] * 2 / 3
        elsewhere = {line.text for page in pages[1:3] for line in _lines_of(page["text_items"])}
    except (KeyError, TypeError, IndexError):
        return None
    sizes: Counter[float] = Counter()
    for line in lines:
        sizes[round(line.size, 1)] += len(line.text)
    if len(sizes) < 2:
        return None  # all text looks the same
    body = sizes.most_common(1)[0][0]
    blocks: list[_Line] = []
    last: _Line | None = None
    for line in lines:
        if last and abs(line.size - last.size) < 0.5 and line.top - last.top < 2.2 * line.size:
            blocks[-1].text += f" {line.text}"
        else:
            blocks.append(_Line(line.top, line.size, line.text))
        last = line
    likely = [
        block for block in blocks
        if block.top < limit and block.size > body * 1.1 and 4 <= len(block.text) <= 300
        and block.text not in elsewhere and not _BANNER.match(block.text)
    ]
    # A name in large type, such as that of a magazine, seldom has three words. A title mostly does.
    best = max(likely, key=lambda block: (len(block.text.split()) >= 3, block.size), default=None)
    return best.text if best else None


def _lines_of(items: list[dict[str, Any]]) -> list[_Line]:
    """Put the pieces of text on a page back into lines, from top to bottom. Text along the margin does not count."""
    pieces = [(float(item["y"]), float(item["x"]), float(item.get("font_height") or item["font_size"]),
               str(item["text"])) for item in items if not item.get("rotation") and str(item["text"]).strip()]
    rows: list[list[tuple[float, float, float, str]]] = []
    for piece in sorted(pieces):
        if rows and piece[0] - rows[-1][0][0] <= 0.4 * piece[2] and abs(piece[2] - rows[-1][0][2]) < 0.5:
            rows[-1].append(piece)
        else:
            rows.append([piece])
    found = []
    for row in rows:
        words = " ".join(text for _, _, _, text in sorted(row, key=lambda piece: piece[1])).split()
        found.append(_Line(row[0][0], row[0][2], " ".join(words)))
    return found
