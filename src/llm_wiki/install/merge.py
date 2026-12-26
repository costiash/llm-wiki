"""Adding our entries to a settings file of somebody else, and taking them out again.

Only text is put in or cut out, so everything that person wrote stays as it is: order, spaces and line ends.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from llm_wiki.errors import RefusedError
from llm_wiki.state import sha256
from llm_wiki.watch import EVENTS

HOOKS = ("PreToolUse", *EVENTS)  # where we have one
Lists = Mapping[str, Mapping[str, list[Any]]]  # such as {"permissions": {"deny": [...]}}
_SPACE = re.compile(r"[ \t\r\n]*")


@dataclass(frozen=True)
class Merged:
    data: bytes
    # What `remove` needs, in a form for a JSON file.
    record: dict[str, Any] = field(default_factory=dict)


class _Part(NamedTuple):
    """One member of an object, or one item of a list, and where it stands in the text."""

    key: str
    at: int
    value_at: int
    end: int
    value: Any


class _Editor:
    """Puts entries into a text and remembers what it did."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.edits: list[list[Any]] = []  # where, and what
        self.made: list[str] = []

    def put(self, at: int, value: object, key: str | None = None) -> None:
        """Make this the last part of the object or list that begins there."""
        at, new = _insertion(self.text, at, value, key)
        self.text = self.text[:at] + new + self.text[at:]
        if self.edits and self.edits[-1][0] + len(self.edits[-1][1]) == at:
            self.edits[-1][1] += new
        else:
            self.edits.append([at, new])

    def add_list(self, part: str, key: str, items: list[Any]) -> list[Any]:
        """Add the items to one list, and make the list if it is not there. Returns those that were missing."""
        start = _start(self.text)
        outer = _member(self.text, start, part, dict)
        if outer is None:
            self.put(start, {key: items}, part)
            self.made += [part, f"{part}.{key}"]
            return items
        inner = _member(self.text, outer.value_at, key, list)
        if inner is None:
            self.put(outer.value_at, items, key)
            self.made.append(f"{part}.{key}")
            return items
        missing = [item for item in items if item not in inner.value]
        for item in missing:
            self.put(inner.value_at, item)
        return missing


def add(before: bytes | None, ours: bytes) -> Merged:
    """Put the entries of `ours` into the settings, those that are not there yet."""
    entries: Lists = json.loads(ours)
    if before is None or not before.strip():  # Claude Code takes an empty file for no settings
        data, edits, put_in = ours + (before or b""), [[0, ours.decode()]], entries
        made = [name for part, lists in entries.items() for name in (part, *(f"{part}.{key}" for key in lists))]
    else:
        text, mark = _text(before)
        editor = _Editor(text)
        try:
            put_in = {part: {key: editor.add_list(part, key, items) for key, items in lists.items()}
                      for part, lists in entries.items()}
            is_right = json.loads(editor.text) == _wanted(text, entries)
        except ValueError:
            is_right = False
        if not is_right:  # the file decides what Claude may do, so nothing in it may be off
            raise RefusedError("it is written in a way that llm-wiki cannot add to")
        data, edits, made = (mark + editor.text).encode(), editor.edits, editor.made
    return Merged(data, {"new": before is None, "before": None if before is None else sha256(before),
                         "after": sha256(data), "edits": edits, "made": made, "lists": put_in})


def _wanted(before: str, entries: Lists) -> object:
    """Return what the settings have to say when the entries are in them."""
    wanted = json.loads(before)
    for part, lists in entries.items():
        for key, items in lists.items():
            there = wanted.setdefault(part, {}).setdefault(key, [])
            there += [item for item in items if item not in there]
    return wanted


def remove(data: bytes, record: Mapping[str, Any]) -> bytes | None:
    """Take our entries out. None: the file was ours, and nothing else is in it."""
    cut = _cut_out(data, record)
    if sha256(data) == record["after"]:
        whole = None if record["new"] else _undone(data, record)
        # Both ways have to give the same settings. Only this one also gives back every blank.
        if _says(whole) == _says(cut):
            return whole
    return cut


def _says(data: bytes | None) -> object:
    try:
        return json.loads(_text(data)[0]) if data and data.strip() else {}
    except RefusedError:
        return None


def _cut_out(data: bytes, record: Mapping[str, Any]) -> bytes | None:
    if not data.strip():
        return data
    text, mark = _text(data)
    for part, lists in record["lists"].items():
        for key, items in lists.items():
            for item in items:
                text = _take(text, part, key, item)
    for name in reversed(record["made"]):
        text = _drop_empty(text, name)
    return None if record["new"] and not json.loads(text) else (mark + text).encode()


def _undone(data: bytes, record: Mapping[str, Any]) -> bytes:
    """Return the file as it was. Nobody changed it since, so every piece is where it was put."""
    text = data.decode()
    mark = len(text) - len(text.removeprefix("\ufeff"))
    for at, new in reversed(record["edits"]):
        text = text[:mark + at] + text[mark + at + len(new):]
    return text.encode()


def holds(data: bytes | None, ours: bytes) -> bool:
    """Whether the settings do all that `ours` do. A person may have added tools to our hook."""
    settings = json.loads(_text(data)[0]) if data and data.strip() else {}
    return all(isinstance(there := settings.get(part), dict) and isinstance(found := there.get(key), list)
               and (runs(found, items) if part == "hooks" else all(item in found for item in items))
               for part, lists in json.loads(ours).items() for key, items in lists.items())


def is_changed(data: bytes | None, record: Mapping[str, Any]) -> bool:
    """Whether an entry that we wrote is another one by now, or gone."""
    return any(item not in listed(data, part, key)
               for part, lists in record["lists"].items() for key, items in lists.items() for item in items)


def runs(groups: list[Any], wanted: list[dict[str, Any]]) -> bool:
    """Whether the settings start these hooks for the same tools. A person may have added more of them."""
    there = [group for group in groups if isinstance(group, dict)]
    return all(
        any(isinstance(group.get("hooks"), list) and hook in group["hooks"] and _fits(group.get("matcher"), tool)
            for group in there)
        for part in wanted for hook in part["hooks"] for tool in part["matcher"].split("|"))


# Claude Code reads a matcher with JavaScript. It refuses these, or finds something else.
_NAMES = re.compile(r"[\w|, -]+")
_ONLY_PYTHON = re.compile(r"\(\?(?!:|=|!|<[=!])|\\[AZ]|[*+?}]\+")


def tools_in(matcher: object) -> list[str]:
    """Return the tools that a matcher names, if it does nothing but that."""
    if not isinstance(matcher, str) or not _NAMES.fullmatch(matcher):
        return []
    return [tool for tool in re.split(r"[|, ]+", matcher) if tool]


def without_tools(matcher: object, known: set[str]) -> object:
    """Return what a matcher finds besides these tools: `|` for nothing, and all of it if it cannot be taken apart."""
    if not isinstance(matcher, str) or matcher in {"", "*"} or re.search(r"[(\[\\]", matcher):
        return matcher
    return "|".join(tool for tool in tools_in(matcher) or matcher.split("|") if tool not in known) or "|"


def _fits(matcher: object, tool: str) -> bool:
    """Read a matcher as Claude Code does: names, or a regular expression if there is more in it than names."""
    if matcher is None:
        return True
    if not isinstance(matcher, str) or _ONLY_PYTHON.search(matcher):
        return False
    if matcher in {"", "*"}:
        return True
    if _NAMES.fullmatch(matcher):
        return tool in tools_in(matcher)
    try:
        return re.search(matcher, tool) is not None
    except re.error:
        return False


def claim(ours: bytes) -> dict[str, Any]:
    """Return a record that claims all these entries, for a wiki whose own record is lost."""
    return {"new": False, "before": None, "after": None, "edits": [], "made": [], "lists": json.loads(ours)}


def says_anything(data: bytes | None) -> bool:
    """Whether there is more in the settings than empty objects and lists."""
    def full(value: object) -> bool:
        return any(full(item) for item in value.values()) if isinstance(value, dict) else value != []

    return full(_says(data))


def listed(data: bytes | None, part: str, key: str) -> list[Any]:
    """Return one list of the settings, or an empty one if there is something else."""
    settings = _says(data)
    there = settings.get(part) if isinstance(settings, dict) else None
    found = there.get(key) if isinstance(there, dict) else None
    return found if isinstance(found, list) else []


def hooks_with(data: bytes | None, event: str, command: re.Pattern[str]) -> list[tuple[str, object, dict[str, Any]]]:
    """Return each hook for this event whose command has this in it: the first group of the match, the matcher that the
    hook has, and the hook."""
    groups = [group for group in listed(data, "hooks", event)
              if isinstance(group, dict) and isinstance(group.get("hooks"), list)]
    return [(match[1], group.get("matcher"), hook) for group in groups for hook in group["hooks"]
            if isinstance(hook, dict) and isinstance(hook.get("command"), str)
            and (match := command.search(hook["command"]))]


# Cutting out


def _take(text: str, part: str, key: str, item: object) -> str:
    """Cut one item out of a list. A hook goes by its command, because a person may have changed what is around it."""
    outer = _member(text, _start(text), part, dict)
    inner = outer and _member(text, outer.value_at, key, list)
    if inner is None:
        return text
    items = _parts(text, inner.value_at)
    for number, there in enumerate(items):
        if there.value == item:
            return _take(_cut(text, items, number), part, key, item)  # somebody may have doubled it
    commands = {hook["command"] for hook in item["hooks"]} if isinstance(item, dict) else set()
    for number, group in reversed([*enumerate(items)] if commands else []):
        has_hooks = isinstance(group.value, dict) and isinstance(group.value.get("hooks"), list)
        hooks = _member(text, group.value_at, "hooks", list) if has_hooks else None
        inside = _parts(text, hooks.value_at) if hooks else []
        ours = [index for index, hook in enumerate(inside)
                if isinstance(hook.value, dict) and any(hook.value.get("command") == command for command in commands)]
        if inside and len(ours) == len(inside):
            text = _cut(text, items, number)
        elif hooks:
            for index in reversed(ours):
                text = _cut(text, inside, index)
        if ours:
            return _take(text, part, key, item)  # the places have moved
    return text


def _cut(text: str, parts: list[_Part], number: int) -> str:
    """Cut out one part, and the comma that goes with it."""
    this = parts[number]
    if number + 1 < len(parts):
        return text[:this.at] + text[parts[number + 1].at:]
    if number:
        return text[:parts[number - 1].end] + text[this.end:]
    opening = len(text[:this.at].rstrip(" \t\r\n"))
    return text[:opening] + text[_skip(text, this.end):]


def _drop_empty(text: str, name: str) -> str:
    """Cut out a list or an object that we made, if nothing is in it any more."""
    part, _, key = name.partition(".")
    at = _start(text)
    if key:
        outer = _member(text, at, part, dict)
        if outer is None:
            return text
        at, part = outer.value_at, key
    members = _parts(text, at)
    number = next((number for number, member in enumerate(members) if member.key == part), None)
    return text if number is None or members[number].value not in ([], {}) else _cut(text, members, number)


# Reading JSON with the place of everything in it


def _text(data: bytes) -> tuple[str, str]:
    """Return the text and the mark that some editors put in front of it."""
    try:
        text = data.decode("utf-8")
        body = text.removeprefix("\ufeff")
        value = json.loads(body, parse_constant=_no_constant)
    except (ValueError, RecursionError) as error:
        raise RefusedError(f"it is no JSON that can be read ({error})") from error
    if not isinstance(value, dict):
        raise RefusedError("it holds something else than settings")
    return body, text[:len(text) - len(body)]


def _no_constant(name: str) -> None:
    raise ValueError(f"{name} is no JSON")


def _skip(text: str, at: int) -> int:
    match = _SPACE.match(text, at)
    return match.end() if match else at


def _start(text: str) -> int:
    return _skip(text, 0)


def _parts(text: str, at: int) -> list[_Part]:
    """Return what is in the object or the list that begins here. The text was read as JSON before."""
    decoder = json.JSONDecoder()
    found, is_object = [], text[at] == "{"
    at = _skip(text, at + 1)
    while text[at] not in "}]":
        begins, key = at, ""
        if is_object:
            key, at = decoder.raw_decode(text, at)
            at = _skip(text, _skip(text, at) + 1)  # over the colon
        value, end = decoder.raw_decode(text, at)
        found.append(_Part(key, begins, at, end, value))
        at = _skip(text, end)
        if text[at] == ",":
            at = _skip(text, at + 1)
    return found


def _member(text: str, at: int, key: str, kind: type) -> _Part | None:
    found = [part for part in _parts(text, at) if part.key == key]
    if len(found) > 1:
        raise RefusedError(f'"{key}" is there twice, and only the last one counts')
    if found and not isinstance(found[0].value, kind):
        raise RefusedError(f'"{key}" holds something else than Claude Code expects there')
    return found[0] if found else None


# Writing in the way the file is written


def _insertion(text: str, at: int, value: object, key: str | None = None) -> tuple[int, str]:
    """Return where a new last part goes in the object or list that begins here, and its text."""
    name = "" if key is None else f"{json.dumps(key)}: "
    line = "\r\n" if "\r\n" in text else "\n"
    parts = _parts(text, at)
    if parts:
        gap = text[at + 1:parts[-1].at] if len(parts) == 1 else text[parts[-2].end:parts[-1].at]
        if "\n" not in gap:
            return parts[-1].end, f", {name}{json.dumps(value, ensure_ascii=False)}"
        indent = _indent(gap)
        return parts[-1].end, f",{line}{indent}{name}{_written(value, indent, _unit(text), line)}"
    indent = _indent(text[:at])
    inside = indent + _unit(text)
    return at + 1, f"{line}{inside}{name}{_written(value, inside, _unit(text), line)}{line}{indent}"


def _written(value: object, indent: str, unit: str, line: str) -> str:
    return json.dumps(value, ensure_ascii=False, indent=unit).replace("\n", f"{line}{indent}")


def _indent(text: str) -> str:
    """Return the blanks that the last line begins with. Some people put the commas there, right behind them."""
    line = text[text.rfind("\n") + 1:]
    return line[:len(line) - len(line.lstrip(" \t"))]


def _unit(text: str) -> str:
    """Return what the file is indented with."""
    return _indent(text[_start(text) + 1:_skip(text, _start(text) + 1)]) or "  "
