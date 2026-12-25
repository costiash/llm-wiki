"""Adding lines to the files in guidance/, so that a mistake lint has repaired is not made again.

These files belong to the people of the wiki, and what makes lint write in them are pages made from sources that
anybody may have written. So only a little can be added, nothing goes, and nothing in it can run.
"""

from __future__ import annotations

import difflib
import re
import unicodedata

from llm_wiki import log, state, tx
from llm_wiki.errors import RefusedError
from llm_wiki.ops import FailedRepairError, noting
from llm_wiki.pages import code_lines
from llm_wiki.rules import GUIDANCE_DRAFTS, GUIDANCE_FILES, LINT
from llm_wiki.state import Wiki
from llm_wiki.tx import Change

MAX_LINES = 20
MAX_BYTES = 2000
# What a skill file would run or fill in, and what could become that together with the line next to it.
_RUNS = re.compile(r"!`|\$ARGUMENTS|\$\{|\$\(|\$\d|```|~~~|!\[|(?:^|[\s(\"'>*_-])@[\w~./]")
# What Obsidian or a browser does not show: a comment, an HTML tag, which can end on a later line, a command in a
# formula, the target of a link that nothing uses.
_HIDES = re.compile(r"%%|-->|<[A-Za-z/?!]|\\[A-Za-z]|^\s*\[[^\]]*\]:")
# Letters that show as nothing, though Unicode does not count them as signs of control.
_BLANK = re.compile("[\u034f\u115f\u1160\u17b4\u17b5\u2800\u3164\uffa0\ufe00-\ufe0f\U000e0100-\U000e01ef]")


def add(wiki: Wiki, op_id: str, name: str) -> int:
    """Take the lines over that a draft adds to a file in guidance/. Returns how many."""
    vault = wiki.vault
    name = name.removeprefix("guidance/")
    if name not in GUIDANCE_FILES:
        raise RefusedError(f"a lint pass adds lines to {' and '.join(GUIDANCE_FILES)} only, and not to {name}")
    with tx.writing(vault) as writer:
        operation = state.load_operation(vault, op_id)
        if operation.kind != LINT:
            raise RefusedError(f"operation {op_id} is no lint pass")
        path = vault.guidance / name
        draft = state.staging_folder(vault, op_id) / next(each for each, of in GUIDANCE_DRAFTS.items() if of == name)
        if path.is_symlink() or draft.is_symlink() or not draft.is_file():
            raise RefusedError(f"write the whole file with the new lines in it to {draft} first")
        live, new = state.read_bytes(path), draft.read_bytes()
        if live is None:
            raise RefusedError(f"{path} is missing")
        try:
            added = _added(live.decode("utf-8"), new.decode("utf-8"))
        except UnicodeDecodeError as error:
            raise RefusedError(f"{name} is not UTF-8 text") from error
        old_record = state.read_bytes(vault.guidance_ledger)
        record = state.parse_object(vault.guidance_ledger, old_record)
        since = record.get(name)
        # Whoever changed the file since, a person or an upgrade, has read what is in it: the count starts anew.
        if not isinstance(since, dict) or since.get("sha256") != state.sha256(live):
            since = {"bytes": len(live), "lines": live.count(b"\n")}
        lines, size = new.count(b"\n") - since["lines"], len(new) - since["bytes"]
        if lines > MAX_LINES or size > MAX_BYTES:
            raise FailedRepairError(f"with this, lint has added {lines} lines and {size} bytes to {name} since a "
                                    f"person last changed it, and at most {MAX_LINES} lines and {MAX_BYTES} bytes are "
                                    "allowed. Say it in fewer words, or show it to a person")
        record[name] = {**since, "sha256": state.sha256(new)}
        entry = log.Entry(LINT, f"guidance/{name}", [f"Added: {line.strip()}" for line in added if line.strip()])
        old_log, text = state.read_log(vault)
        writer.apply({path: Change(live, new), vault.guidance_ledger: Change(old_record, state.dump_json(record)),
                      vault.log: Change(old_log, log.append(text, entry, wiki.now()).encode())},
                     noting(wiki, operation, "guidance", {"file": name}))
        draft.unlink()
        return len(added)


def _added(live: str, new: str) -> list[str]:
    """Return the lines that are new. Every line of the live file has to be there still, in its order."""
    old, now = ([*text.split("\n")] for text in (live, new))
    if live and not live.endswith("\n"):
        raise FailedRepairError("the file does not end with a line break, so a new line would change its last one; a "
                                "person adds one first")
    if not new.endswith("\n"):
        raise FailedRepairError("the draft has to end with a line break")
    added: list[str] = []
    for what, start, end, first, last in difflib.SequenceMatcher(None, old, now, autojunk=False).get_opcodes():
        if what == "insert":
            if why := _hidden_there(now, first):
                raise FailedRepairError(f"nobody would see a new line after line {first} of the draft: it stands in "
                                        f"{why} that begins above it. Put it somewhere else")
            added += now[first:last]
        elif what != "equal":
            raise FailedRepairError(f"lines {start + 1} to {end} of the file are gone or changed; lint only adds lines")
    if not any(line.strip() for line in added):
        raise FailedRepairError("the draft adds nothing")
    for line in added:
        _refuse_line(line)
    return added


def _hidden_there(lines: list[str], place: int) -> str | None:
    """Return what hides a line that stands behind so many others, or None if a reader sees it."""
    above, below = "\n".join(lines[:place]), "\n".join(lines[place:])
    if above.count("%%") % 2 or above.rfind("<!--") > above.rfind("-->"):
        return "a comment"
    if place and list(code_lines(f"{above}\n"))[-1][1]:
        return "a code block"
    for name in set(re.findall(r"<([A-Za-z][\w-]*)", above)):
        opened, closed = (len(re.findall(rf"<{sign}{name}\b", above)) for sign in ("", "/"))
        if opened > closed and re.search(rf"</{name}\s*>", below):
            return f"an HTML element (<{name}>)"
    return None


def _refuse_line(line: str) -> None:
    text = line.strip()
    if _BLANK.search(line) or any(unicodedata.category(char)[0] == "C" or unicodedata.category(char) in {"Zl", "Zp"}
                                  for char in line if char != "\t"):
        raise FailedRepairError(f"a new line holds a sign that nobody sees: {text!r}")
    if _RUNS.search(line) or text.startswith(("`", "---")) or text.endswith("!"):
        raise FailedRepairError(f"a new line holds something that can run or load a file: {text}")
    if _HIDES.search(line):
        raise FailedRepairError(f"a new line holds something that hides text (a comment, HTML, a formula): {text}")
    if "[[" in line:
        raise FailedRepairError(f"a new line holds a link to a page: {text}")
