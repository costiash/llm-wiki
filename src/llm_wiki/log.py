"""log.md: one entry for each operation, only ever added to."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from llm_wiki import clock

TITLE = "# Wiki Log\n"
_HEADING = re.compile(
    r"^## \[(?P<stamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2})(?: (?P<offset>[+-]\d{2}:\d{2}))?\] "
    r"(?P<operation>[a-z][a-z-]*)(?: \| (?P<subject>.*))?$",
    re.MULTILINE,
)


@dataclass(frozen=True)
class Entry:
    operation: str
    subject: str
    lines: Sequence[str] = ()


@dataclass(frozen=True)
class LoggedEntry(Entry):
    """An entry read back. `when` keeps its offset, or gets the configured timezone if it has none."""

    when: datetime | None = None


_OBEYED = re.compile(r"[\x00-\x08\x0e-\x1b\x7f-\x84\x86-\x9f\u202a-\u202e\u2066-\u2069\U000e0000-\U000e007f]")


def one_line(text: str) -> str:
    """Flatten text from a person or a source, so it cannot fake another entry and can always be written."""
    # Signs that a terminal obeys, that turn the order of what is shown, or that nobody sees. The spaces go last, or
    # there would be two where such a sign stood between them.
    return " ".join(_OBEYED.sub("", text.encode("utf-8", "backslashreplace").decode()).split())


def links(slugs: Sequence[str]) -> str:
    return ", ".join(f"[[{slug}]]" for slug in sorted(slugs))


def append(log: str, entry: Entry, when: datetime) -> str:
    offset = clock.stamp(when)[-6:]
    heading = f"## [{when:%Y-%m-%d %H:%M} {offset}] {entry.operation} | {one_line(entry.subject)}"
    lines = [one_line(line) for line in entry.lines]
    # A line that starts like a heading would read back as one.
    body = "".join(f"\\{line}\n" if line.startswith("#") else f"{line}\n" for line in lines)
    existing = log or TITLE
    if not existing.endswith("\n"):
        existing += "\n"
    return f"{existing}\n{heading}\n" + (f"\n{body}" if body else "")


def parse(log: str, timezone: str) -> list[LoggedEntry]:
    found = list(_HEADING.finditer(log))
    entries = []
    for number, match in enumerate(found):
        text = log[match.end() : found[number + 1].start() if number + 1 < len(found) else len(log)]
        stamp = match["stamp"].replace(" ", "T") + ":00" + (match["offset"] or "")
        try:
            when = clock.parse(stamp, timezone)
        except ValueError:
            when = None
        lines = tuple(line for line in text.splitlines() if line.strip())
        entries.append(LoggedEntry(match["operation"], match["subject"] or "", lines, when))
    return entries
