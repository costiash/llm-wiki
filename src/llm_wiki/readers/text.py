"""Markdown and plain text files."""

from __future__ import annotations

import re

from llm_wiki import pages
from llm_wiki.readers import Document, Origin, UnreadableError, key, tidy, title_from_name

_H1 = re.compile(r" {0,3}#[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*")


def read(data: bytes, origin: Origin) -> Document:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise UnreadableError(f"{origin.name} is not UTF-8 text; save it as UTF-8 and add it again") from None
    if "\0" in text:
        raise UnreadableError(f"{origin.name} is not a text file")
    text = tidy(text)
    if not text.strip():
        raise UnreadableError(f"{origin.name} is empty")
    title = pages.front_title(text) or _first_heading(text) or title_from_name(origin.name)
    return Document(title, key(title_from_name(origin.name)), text)


def _first_heading(text: str) -> str | None:
    for line, code in pages.code_lines(text):
        match = None if code else _H1.fullmatch(line)
        if match:
            return " ".join(match[1].split())
    return None
