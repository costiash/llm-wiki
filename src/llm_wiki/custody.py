"""The chain of custody: every step that changed the wiki, and what it changed.

Each write that lasts adds one line to .custody/ops.jsonl, in the same transaction, so there is no change without a line
and no line without its change. The step says what was done and what came of it. The writer adds:

    files  every file the step changed -> its sha256 before and after; null where there was none
    tool   the version of llm-wiki
    prev   the sha256 of the line before, or "" for the first one

wiki/.state/history.json holds the sha256 of the last line, because no other line follows that one.

So it shows when a line was changed or taken out, and when a page was changed by something else between two steps. This
finds mistakes. It does not stop somebody who means harm and makes everything anew.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from collections.abc import Iterator, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from llm_wiki import __version__, clock, state
from llm_wiki.errors import WikiError
from llm_wiki.paths import Vault

Step = Mapping[str, object]
Files = Mapping[str, tuple[str | None, str | None]]
# So that a path begins here: /home/ in a web address is no home folder. A \n can be two signs, as in repr().
_BEGINS = r"(?:(?<![0-9A-Za-z_.~-])|(?<=\\[nrt]))"
_HOME = re.compile(_BEGINS + r"/(?:mnt/[a-z]/|var/|usr/|Volumes/[^/]+/)?(?:home|Users)/[^/\s'\"`]+")


def step(kind: str, subject: str, result: str, now: datetime, **details: object) -> Step:
    """Return a step that is done at once. An operation has a beginning of its own."""
    when = clock.stamp(now)
    return {"id": uuid.uuid4().hex[:12], "kind": kind, "subject": subject, "started": when, "ended": when,
            "result": result, **details}


def with_step(vault: Vault, done: Step, files: Files) -> dict[Path, tuple[bytes | None, bytes]]:
    """Return the files of the history before and after one more step. It never reads what the lines say: a damaged one
    must not keep the wiki from being repaired."""
    ledger, end = state.read_bytes(vault.ops_ledger), state.read_bytes(vault.history_end)
    lines = (ledger or b"").splitlines()
    # If the last line is not the one that the tool wrote, this one shows it for good.
    prev = _last(vault)[0] or (state.sha256(lines[-1]) if lines else "")
    told = {key: without_places(vault, value) for key, value in done.items()}
    before = told.get("files")
    after = state.with_result(ledger, {**told, "files": {**(before if isinstance(before, dict) else {}), **files},
                                       "tool": __version__, "prev": prev})
    now = state.dump_json({"last": state.sha256(after.splitlines()[-1]), "lines": len(lines) + 1})
    return {vault.ops_ledger: (ledger, after), vault.history_end: (end, now)}


def without_places(vault: Vault, value: Any) -> Any:
    """Take out where on this computer the wiki is. Git keeps the history, and that is nobody's business."""
    if isinstance(value, dict):
        return {key: without_places(vault, each) for key, each in value.items()}
    if isinstance(value, list):
        return [without_places(vault, each) for each in value]
    if not isinstance(value, str):
        return value
    for root in dict.fromkeys((vault.root, vault.root.resolve())):
        value = re.sub(rf"{_BEGINS}{re.escape(str(root))}(?:/|(?![\w-]))",
                       lambda found: "" if found[0].endswith("/") else ".", value)
        if root.parent != root.parent.parent:
            value = re.sub(rf"{_BEGINS}{re.escape(str(root.parent))}/", "../", value)
    home = os.path.expanduser("~")  # noqa: PTH111 - Path.home() fails for somebody who has none
    if len(home) > 1 and home.startswith("/"):
        value = re.sub(rf"{_BEGINS}{re.escape(home)}/", "~/", value)
    return _HOME.sub("~", value)


def _last(vault: Vault) -> tuple[str, int]:
    """Return the hash of the last line that the tool wrote, and its number. Nothing if nobody can tell."""
    try:
        end = state.load_object(vault.history_end)
    except WikiError:
        return "", 0
    last, lines = end.get("last"), end.get("lines")
    return (last, lines) if isinstance(last, str) and type(lines) is int else ("", 0)


def gaps(vault: Vault) -> Iterator[str]:
    """Yield every place where the history does not hold together."""
    name = vault.ops_ledger.relative_to(vault.root).as_posix()
    lines = (state.read_bytes(vault.ops_ledger) or b"").splitlines()
    seen: dict[str, int] = {}
    before, began = "", False
    for number, line in enumerate(lines, 1):
        done = json.loads(line)
        prev = done.get("prev")
        if not isinstance(prev, str):
            if began:
                yield (f"line {number} of {name} has no link to the line before it: an older version of the tool wrote "
                       "it, or something else")
        elif prev != before:
            if prev in seen:
                yield (f"line {number} of {name} goes on from line {seen[prev]}, not from line {number - 1}: two "
                       "histories were brought together there, as git does it")
            else:
                yield (f"right before line {number} of {name} something is missing, or was changed by something else "
                       "than the tool")
        elif not prev and done.get("kind") != "init":
            yield f"{name} does not begin with the making of this wiki, so its beginning is missing"
        began = began or isinstance(prev, str)
        before = state.sha256(line)
        seen[before] = number
    yield from _end(vault, name, seen, before, began=began)


def _end(vault: Vault, name: str, seen: Mapping[str, int], before: str, *, began: bool) -> Iterator[str]:
    last, count = _last(vault)
    if last and last not in seen:
        yield (f"the end of {name} is missing, or was changed by something else than the tool: the last step was line "
               f"{count}")
    elif last and last != before:
        yield (f"the last step on record is line {seen[last]} of {name}, and there is more behind it: two histories "
               "were brought together, or something else than the tool wrote there")
    elif not last and (began or state.load_pages_ledger(vault)):
        yield (f"{vault.history_end.relative_to(vault.root).as_posix()} is missing or damaged, so nobody can tell "
               f"whether the end of {name} is there")


def changed(done: Step) -> dict[str, tuple[str | None, str | None]]:
    """Return the files a step changed. A line from before there was a chain names none."""
    files = done.get("files")
    return {str(name): (pair[0], pair[1]) for name, pair in files.items()
            if isinstance(pair, list) and len(pair) == 2} if isinstance(files, dict) else {}
