"""The one clock. Every stamp uses the configured timezone and carries its offset."""

from __future__ import annotations

import re
from datetime import date, datetime, timezone, tzinfo
from zoneinfo import ZoneInfo

LOCAL = "local"
_STAMP = re.compile(
    r"(?P<date>\d{4}-\d{2}-\d{2})"
    r"(?:[Tt ](?P<time>\d{2}:\d{2})(?P<seconds>:\d{2})?(?:\.\d+)? ?(?P<offset>[Zz]|[+-]\d{2}(?::?\d{2})?)?)?",
    re.ASCII,
)


def zone(name: str) -> tzinfo | None:
    """Return the timezone for a config value; None is the machine's own."""
    if name == LOCAL:
        return None
    try:
        return ZoneInfo(name)
    except (OSError, ValueError, LookupError) as error:
        raise ValueError(f"unknown timezone {name!r}") from error


def now(name: str) -> datetime:
    return datetime.now(timezone.utc).astimezone(zone(name)).replace(microsecond=0)


def stamp(moment: datetime) -> str:
    """Return the form used in pages and ledgers: 2026-04-18T14:32:00+03:00."""
    return moment.isoformat(timespec="seconds")


def parse(value: object, name: str) -> datetime:
    """Read a stamp. One without an offset is in the configured timezone."""
    if isinstance(value, str):
        value = _from_text(value.strip())
    elif isinstance(value, date) and not isinstance(value, datetime):
        value = datetime(value.year, value.month, value.day)  # noqa: DTZ001 - gets its zone below
    if not isinstance(value, datetime):
        raise ValueError(f"{value!r} is not a timestamp")  # noqa: TRY004 - callers catch one type
    if value.tzinfo is not None:
        return value
    timezone_ = zone(name)
    try:
        return value.astimezone() if timezone_ is None else value.replace(tzinfo=timezone_)
    except OverflowError as error:
        raise ValueError(f"{value} is out of range") from error


def _from_text(text: str) -> datetime:
    # What fromisoformat accepts differs between Python versions, so it only ever sees one form.
    match = _STAMP.fullmatch(text)
    if match is None:
        raise ValueError(f"{text[:80]!r} is not a timestamp")
    offset = match["offset"] or ""
    if offset in {"Z", "z"}:
        offset = "+00:00"
    elif offset and ":" not in offset:
        offset = f"{offset[:3]}:{offset[3:] or '00'}"
    clock_time = match["time"] or "00:00"
    seconds = match["seconds"] or ":00"
    return datetime.fromisoformat(f"{match['date']}T{clock_time}{seconds}{offset}")
