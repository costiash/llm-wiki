"""The second net under the guard: after each command, look whether files that only the tool writes are still as it left
them.

The guard reads a command before it runs, and can be wrong about it. This looks at what is there afterwards, whatever
the command was. Sizes and times are compared with those of the last look of this session, which takes a few
milliseconds. Only where they differ is a file read. Then one rule holds: the history in .custody/ops.jsonl, as it is
now, says which files there have to be and with which hash. So nothing is said about what the tool did, and only one
sentence if git moved files and history together to another step.

It puts nothing right: it can also have been a person. A session that the tool itself started does not look, because
nobody would hear it.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import stat
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Any

from llm_wiki import clock, custody, keeper, state, tx
from llm_wiki.errors import WikiError
from llm_wiki.log import one_line
from llm_wiki.paths import Vault
from llm_wiki.protocol import WRITE_LOCK

EVENTS = ("PostToolUse", "PostToolUseFailure")
SHOWN = 10
_SECONDS = 3.0  # for reading files; the hook gets 10. What was not read by then is read after the next command
_NOT_READ = [-1, -1, -1]  # stands for the size and times of such a file, so that it differs next time
_RAW_SECONDS = 2.0  # for the names in raw/, which can be on a slow disk
_PASSES = 4
_OLD = 2 * 24 * 60 * 60  # a session that ran no command for so long begins anew
_NAME = re.compile(r"[0-9a-f]{16}\.json|\.[0-9a-f]{16}\.json\.\d+\.tmp")
_JUST_NOW = 10 * 60
_STATE = tuple(f"wiki/.state/{name}.json" for name in ("sources", "pages", "baseline", "guidance"))
_SINGLE = ("CLAUDE.md", ".gitignore", ".gitattributes", ".llm-wiki/bin/llm-wiki", ".llm-wiki/llm-wiki.pyz",
           ".llm-wiki/installed.json", ".claude/settings.json", *_STATE)
_NO_PAGE = (*_STATE, "wiki/index.md", "wiki/log.md")
_ALWAYS = {"wiki/.state/sources.json", "wiki/.state/pages.json", "wiki/index.md", "wiki/log.md"}  # from the start
_NOT_IN_GIT = re.compile(r"raw/.*\.(?:pdf|png|jpe?g|gif|webp)", re.DOTALL | re.IGNORECASE)  # as in .gitignore
_CHAIN = (".custody/ops.jsonl", "wiki/.state/history.json")

_NO_RAW = "raw/ takes so long to look through that nothing watches it in this session"
_NO_NOTES = ("there are no notes about the last look, for example because `git clean` deleted them, so everything was "
             "compared with the history of the wiki")
_MOVED = ("the history of the wiki is at another step than before, as after a switch or a reset with git. The files "
          "were compared with that one")
_IN_CONFLICT = ("git is in the middle of bringing two histories of the wiki together. Until all conflicts are solved "
                f"and that is committed, nothing is compared. In {_CHAIN[0]} all lines of both sides have to stay, one "
                f"side after the other, and in {_CHAIN[1]} the end of one of them")
_GIT_IS_BUSY = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply")
_GONE = "gone"
_CONFLICT = "git"  # stands where the name of a write would be

Marks = dict[str, list[int]]  # file -> its size and its times


@dataclass(frozen=True)
class _Look:
    """What there was. It is written down for the next look of this session."""

    marks: Marks
    expected: dict[str, str]  # file -> a sign for the hashes that it might have
    has_raw: bool  # whether the names in raw/ could be read in time
    is_told: bool  # whether somebody heard that they could not
    lines: int  # of the history
    digest: str  # of all these lines
    tip: str  # the hash of the last one
    last: str  # the hash that history.json has for it
    is_whole: bool  # whether the two fit
    head: str  # where git is
    told: dict[str, str]  # what was changed past the tool -> its hash when this was said, or _GONE
    settled: dict[str, str]  # the same for what both sides of a merge changed. It is right until somebody changes it
    open: list[str]  # what both sides changed, and what there was no time to read
    cut: str = ""  # the write that was cut off, or git in a conflict, that was spoken about


@dataclass(frozen=True)
class News:
    """What to say, and what to do once it is said."""

    found: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # that nobody has to do anything about
    keep: Callable[[], None] = lambda: None

    def __str__(self) -> str:
        said = list[str]()
        if self.found:
            more = f" and {len(self.found) - SHOWN} more" if len(self.found) > SHOWN else ""
            shown = "; ".join(one_line(what)[:300] for what in self.found[:SHOWN])
            said.append("since the last command, something else than the tool changed what only the tool writes: "
                        f"{shown}{more}. This command did it, or a person or another program at the same time. Do not "
                        "go on with it, and do not put it right yourself, also not with git: steps of the tool that "
                        "nobody committed would be lost. Say it to the person first. `llm-wiki status` and "
                        "`llm-wiki history <page>` say more")
        return ". ".join([*said, *self.notes])


@dataclass(frozen=True)
class _History:
    """The chain of custody as it is now. A line that cannot be read counts as None, and the others still count."""

    lines: list[bytes]
    last: str

    @property
    def steps(self) -> list[dict[str, Any] | None]:
        return [_read(line) for line in self.lines]


def begin(vault: Vault, session: str) -> None:
    """Take the first look of a session, so that there is something to compare with."""
    path = vault.seen_by(session)
    if path.exists() or _is_elsewhere(vault):
        return
    path.parent.mkdir(exist_ok=True)
    for other in path.parent.iterdir():
        with contextlib.suppress(OSError):
            if _NAME.fullmatch(other.name) and time.time() - other.lstat().st_mtime > _OLD:
                other.unlink()
    _keep(vault, path, _new(vault), is_first=True)


def _is_elsewhere(vault: Vault) -> bool:
    """Whether the looks would be in a folder of somebody else. A clone can bring a link along."""
    return any(path.is_symlink() for path in (vault.wiki, vault.state, vault.seen))


def try_out(vault: Vault) -> None:
    """Do all that a look needs, and keep nothing."""
    if _is_elsewhere(vault):
        raise WikiError(f"{vault.seen}, or a folder above it, is a link to another place, so nothing is kept there")
    place = vault.seen if os.path.lexists(vault.seen) else vault.state
    if not place.is_dir() or not os.access(place, os.W_OK):
        raise WikiError(f"nothing can be written in {place}, so nobody would hear what a command changed")
    json.dumps(asdict(_new(vault)))


def forget(vault: Vault) -> None:
    """Delete all looks, and leave what somebody else put there."""
    if _is_elsewhere(vault) or not vault.seen.is_dir():
        return
    with contextlib.suppress(OSError):
        for path in [*vault.seen.iterdir()]:
            if _NAME.fullmatch(path.name):
                path.unlink()
        vault.seen.rmdir()


def after(vault: Vault, session: str) -> News:
    """Return what was changed since the last look of this session, and not by the tool."""
    path = vault.seen_by(session)
    before = _last(path)
    if before is None and (_is_new(vault) or (vault.state.is_dir() and not _can_keep(vault, path))):
        return News(keep=lambda: _keep(vault, path, _new(vault)))
    until = time.monotonic() + _SECONDS
    for number in range(_PASSES):
        if number and time.monotonic() > until:
            break
        if cut := _unfinished(vault):
            return _about_a_write(vault, path, before, cut)
        history = _history(vault)
        news, look = _compare(vault, history, before)
        if news is None:
            return _about_a_write(vault, path, before, _CONFLICT)
        # A step that is written while this looks would seem to be somebody else's.
        if not news.found or (_history(vault) == history and not _unfinished(vault)):
            return news if look == before else replace(news, keep=partial(_keep, vault, path, look))
    return News()  # the tool writes and writes: the next look sees all of it


def _unfinished(vault: Vault) -> str:
    """Return the name of a write that is under way or was cut off, or _CONFLICT."""
    if write := next((path.parent.name for path in vault.transactions.glob(f"*/{tx.JOURNAL}")), ""):
        return write
    return _CONFLICT if any(_has_conflict(path) for path in (vault.history_end, vault.ops_ledger)) else ""


def _has_conflict(path: Path) -> bool:
    """Whether git left both sides in this file, for a person to choose."""
    try:
        return b"\n<<<<<<< " in b"\n" + (state.read_bytes(path) or b"")
    except OSError:
        return False


def _about_a_write(vault: Vault, path: Path, before: _Look | None, cut: str) -> News:
    """Half of a step is there, so nothing can be compared. A write that nobody works on any more is news, once."""
    is_going_on = cut != _CONFLICT and (keeper.is_held(vault, WRITE_LOCK) or _unfinished(vault) != cut)
    if is_going_on or (before and before.cut == cut):
        return News()
    said = ("a write of the tool was cut off. Until it is undone nobody can tell whether the wiki is as the tool left "
            "it. `llm-wiki recover` undoes it, and so does the next command that writes")
    return News(notes=[_IN_CONFLICT if cut == _CONFLICT else said],
                keep=lambda: _keep(vault, path, replace(before, cut=cut)) if before else None)


def _compare(vault: Vault, history: _History, before: _Look | None) -> tuple[News | None, _Look]:
    """Return what is new, or None if git is not done, so that nobody can say it."""
    is_busy = _is_git_busy(vault)
    marks, has_raw = _marks(vault, with_raw=before is None or before.has_raw)
    until = time.monotonic() + _SECONDS
    old = {name: mark for name, mark in (before.marks if before else {}).items()
           if has_raw or not name.startswith("raw/")}
    notes = [_NO_RAW] if not has_raw and not (before and before.is_told) else []
    differ, head = {name for name in {*marks, *old} if marks.get(name) != old.get(name)}, _head(vault)
    if before and not differ:
        if not before.digest and not is_busy:  # git is done, and this session began in the middle of it
            return News(notes=notes), replace(_new(vault), is_told=not has_raw)
        return News(notes=notes), replace(before, marks=marks, has_raw=has_raw, is_told=not has_raw, head=head,
                                          cut=before.cut if is_busy else "")
    known, begins = _known(vault, history), _begins(history, before)
    look = replace(_look(history, marks, known), has_raw=has_raw, is_told=not has_raw, head=head)
    broken, is_moved = _broken(history, before, look)
    notes += [note for note, holds in ((_NO_NOTES, before is None), (_MOVED, is_moved)) if holds]
    if before is None or is_moved:
        was = before.expected if before else {}  # a file that a person changed long ago is no news after a switch
        differ |= {name for name, sign in look.expected.items()
                   if sign != was.get(name) and (has_raw or not name.startswith("raw/"))}
    told, settled = (before.told, before.settled) if before else ({}, {})
    is_switched = is_moved or (before is not None and before.head != head)
    sides = _merged(history, 0)
    merged = {*_merged(history, begins or 0), *(before.open if before and begins is not None else [])}
    if is_busy and (begins is None or merged):
        return None, look
    cases = {name: _Case(name in marks, name in old, known.get(name, set()), is_first=before is None,
                         is_broken=bool(broken), is_same=marks.get(name, [])[:2] == old.get(name, [])[:2],
                         is_merged=name in merged, sides=sides.get(name, set()),
                         no_news={settled.get(name), told.get(name) if is_switched else None} - {None})
             for name in differ - {*_CHAIN}}
    if any(case.is_merged and case.is_there and _has_conflict(vault.root / name) for name, case in cases.items()):
        return None, look  # as after `git stash pop`, which leaves no other sign
    result = _judge(vault, marks, cases, until)
    look = replace(look, told={**told, **result.told}, settled={
        **{name: sign for name, sign in settled.items() if is_switched or name not in result.fine}, **result.settled},
                   open=[name for name in sorted(merged) if marks.get(name) == _NOT_READ])
    return News([*broken, *result.found], [*notes, *result.notes]), look


def _git(vault: Vault) -> Path | None:
    """Return the folder where git keeps what it knows, or None if there is none that can be read."""
    for folder in (vault.root, *vault.root.parents):
        git = folder / ".git"
        try:
            if git.is_file():  # a second folder of the same repository
                git = folder / git.read_text(encoding="utf-8").removeprefix("gitdir:").strip()
            if git.is_dir():
                return git
        except (OSError, ValueError):
            return None
    return None


def _head(vault: Vault) -> str:
    """Return which branch or commit git has here, or nothing if that cannot be read."""
    git = _git(vault)
    try:
        return (git / "HEAD").read_text(encoding="utf-8").strip() if git else ""
    except (OSError, ValueError):
        return ""


def _is_git_busy(vault: Vault) -> bool:
    """Whether a merge or a rebase stopped and waits for a person. What is in the files then is not what will stay."""
    git = _git(vault)
    return git is not None and any(os.path.lexists(git / name) for name in _GIT_IS_BUSY)


@dataclass(frozen=True)
class _Result:
    found: list[str] = field(default_factory=list)
    merged: list[str] = field(default_factory=list)  # files that both sides of a merge changed
    missing: list[str] = field(default_factory=list)  # files that a clone never had
    told: dict[str, str] = field(default_factory=dict)
    settled: dict[str, str] = field(default_factory=dict)
    fine: set[str] = field(default_factory=set)  # files that are as the history says

    @property
    def notes(self) -> list[str]:
        notes = []
        if self.merged:
            notes.append("git brought two histories of the wiki together, and both had changed "
                         f"{_some(self.merged)}. What is in there now counts as right, because no history says it")
        if self.missing:
            notes.append(f"{_some(self.missing)} not here. Git does not keep such files, so either somebody deleted "
                         "them, or this is a clone that never had them")
        return notes


def _some(names: list[str]) -> str:
    more = f" and {len(names) - SHOWN} more" if len(names) > SHOWN else ""
    return ", ".join(one_line(name)[:300] for name in names[:SHOWN]) + more


def _judge(vault: Vault, marks: Marks, cases: dict[str, _Case], until: float) -> _Result:
    """Return what somebody did with these files. What there is no time for is marked, so that the next look does it."""
    result, has_read = _Result(), False
    for name in sorted(cases, key=partial(_turn, marks)):
        case = cases[name]
        if not case.is_there and not case.was_there and case.is_missed and _NOT_IN_GIT.fullmatch(name):
            result.missing.append(name)
            continue
        digest = None
        if case.is_there and case.is_ours:
            if has_read and time.monotonic() > until:
                marks[name] = _NOT_READ
                continue
            has_read = True  # at least one each time, so that it ends on a slow disk too
            digest = _digest(vault.root / name)
        what = _what(name, case, digest)
        sign = (digest or _digest(vault.root / name)) if what and case.is_there else _GONE
        if not what or sign in case.no_news:
            result.fine.update({name} if not what else set())
            continue
        if case.is_merged:
            result.merged.extend([name] if sign not in case.sides else [])
            result.settled[name] = sign
        else:
            result.found.append(f"{name} {what}")
            result.told[name] = sign
    return result


def _digest(path: Path) -> str:
    """Return the hash, or nothing if the file cannot be read."""
    try:
        return state.sha256(state.read_bytes(path) or b"")
    except OSError:
        return ""


def _turn(marks: Marks, name: str) -> tuple[bool, bool, str]:
    """What is gone needs no reading, so it comes first; the sources can be large, so they come last."""
    return name in marks, name.startswith("raw/"), name


@dataclass(frozen=True)
class _Case:
    is_there: bool
    was_there: bool
    known: set[str | None]  # the hashes it may have; None: the tool deleted it
    is_first: bool  # there is no last look
    is_broken: bool  # nobody can rely on the history
    is_same: bool  # its size, and the time when it was changed
    is_merged: bool  # both sides of a merge changed it, and that is new
    sides: set[str]  # what the first side had made of it
    no_news: set[str | None]  # hashes with which it was spoken about

    @property
    def is_ours(self) -> bool:
        return bool(self.known - {None})

    @property
    def is_missed(self) -> bool:
        return self.is_ours and None not in self.known and (self.was_there or self.is_first)


def _what(name: str, case: _Case, digest: str | None) -> str | None:
    """Return what somebody did with this file, or None if it is as it has to be, or if it is nothing of ours."""
    if not case.is_there:
        return "is gone" if case.is_missed or (case.was_there and (case.is_broken or name in _ALWAYS)) else None
    if case.is_ours:
        return "cannot be read any more" if not digest else None if digest in case.known else "was changed"
    if name in _NO_PAGE:  # of a wiki that is older than its history
        return None if case.is_first or (case.was_there and case.is_same) else (
            "was changed" if case.was_there else "is new")
    return "is new" if name.startswith("wiki/") and not case.was_there else None


def _begins(history: _History, before: _Look | None) -> int | None:
    """Return how many lines the last look saw already, or None if they are not the same any more."""
    lines = history.lines[:before.lines] if before else []
    return before.lines if before and state.sha256(b"\n".join(lines)) == before.digest else None


def _broken(history: _History, before: _Look | None, now: _Look) -> tuple[list[str], bool]:
    """Return what is wrong with the history and was not before, and whether git moved it to another step."""
    name, lines = _CHAIN[0], history.lines
    hashes = [state.sha256(line) for line in lines]
    if not lines and (before is None or before.lines):
        return [f"{name} is gone or empty"], False
    seen = _begins(history, before)
    begins = seen or 0
    known = {*hashes[:begins], *([] if begins else [""]), before.last if before and seen is not None else ""}
    is_linked = begins > 0
    found = []
    for number in range(begins, len(lines)):
        step = _read(lines[number])
        prev = step.get("prev") if step else None
        if step is None:
            found.append(f"line {number + 1} of {name} cannot be read")
        elif not isinstance(prev, str) and (is_linked or prev is not None):
            found.append(f"line {number + 1} of {name} is not from the tool")
        elif isinstance(prev, str) and prev not in known and not (found and found[-1].startswith(f"line {number} ")):
            found.append(f"right before line {number + 1} of {name} something is missing or was changed")
        is_linked = is_linked or isinstance(prev, str)
        known.add(hashes[number])
    if not now.is_whole and (before is None or before.is_whole or seen is None):
        found.append(f"the end of {name} is missing or was changed, or {_CHAIN[1]} is not from the tool")
    return found, bool(before and not found and seen is None and before.tip and before.tip not in hashes)


def _look(history: _History, marks: Marks, known: dict[str, set[str | None]]) -> _Look:
    lines, last = history.lines, history.last
    hashes = [state.sha256(line) for line in lines]
    is_whole = last in hashes if last else not any(step and isinstance(step.get("prev"), str) for step in history.steps)
    expected = {name: state.sha256(repr(sorted(map(str, digests))).encode())[:12] for name, digests in known.items()
                if _is_watched(name)}
    return _Look(marks, expected, has_raw=True, is_told=False, lines=len(lines),
                 digest=state.sha256(b"\n".join(lines)), tip=hashes[-1] if hashes and _read(lines[-1]) else "",
                 last=last, is_whole=is_whole, head="", told={}, settled={}, open=[])


def _new(vault: Vault) -> _Look:
    marks, has_raw = _marks(vault, with_raw=True)
    history = _history(vault)
    # That raw/ is left out is said after the command, not here.
    look = replace(_look(history, marks, _known(vault, history)), has_raw=has_raw, head=_head(vault))
    merged = _merged(history, 0)
    if _unfinished(vault) == _CONFLICT or (merged and _is_git_busy(vault)):
        return replace(look, digest="")  # so that all lines count as new when git is done
    return replace(look, settled={
        name: _digest(target) if name in marks and (target := _safe_target(vault, name)) is not None else _GONE
        for name in merged
    })


def _safe_target(vault: Vault, name: str) -> Path | None:
    if not name or "\0" in name or "\\" in name or name.startswith("/"):
        return None
    posix = PurePosixPath(name)
    if posix.is_absolute() or not posix.parts or ".." in posix.parts:
        return None
    target = vault.root.joinpath(*posix.parts)
    try:
        if target.is_symlink() or not target.resolve().is_relative_to(vault.root.resolve()):
            return None
    except OSError:
        return None
    return target


def _history(vault: Vault) -> _History:
    last: object = None
    with contextlib.suppress(WikiError):
        last = state.load_object(vault.history_end).get("last")
    return _History((state.read_bytes(vault.ops_ledger) or b"").splitlines(), last if isinstance(last, str) else "")


def _read(line: bytes) -> dict[str, Any] | None:
    try:
        step = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return step if isinstance(step, dict) else None


def _is_new(vault: Vault) -> bool:
    """Return whether the hooks came just now, so that nobody took a look before this command."""
    steps = _history(vault).steps
    if not steps or not steps[-1] or steps[-1].get("kind") not in {"init", "upgrade"}:
        return False
    try:
        ended = clock.parse(steps[-1].get("ended"), clock.LOCAL)
    except ValueError:
        return False
    return abs((datetime.now(timezone.utc) - ended).total_seconds()) < _JUST_NOW


def _marks(vault: Vault, *, with_raw: bool) -> tuple[Marks, bool]:
    """Return size and times of every file that only the tool writes, and whether those in raw/ are among them."""
    found = _stats(vault, [*_SINGLE, *_CHAIN, *_below(vault, "wiki"), *_below(vault, ".claude")])
    if not with_raw:
        return found, False
    until, raw = time.monotonic() + _RAW_SECONDS, dict[str, list[int]]()
    for name in _below(vault, "raw"):
        if time.monotonic() > until:
            return found, False
        raw |= _stats(vault, [name])
    return found | raw, True


def _stats(vault: Vault, names: Sequence[str]) -> Marks:
    found: Marks = {}
    for name in names:
        with contextlib.suppress(OSError):
            is_ = os.stat(f"{vault.root}/{name}")  # noqa: PTH116 - there can be thousands, and a Path takes its time
            if stat.S_ISREG(is_.st_mode):
                found[name] = [is_.st_size, is_.st_mtime_ns, is_.st_ctime_ns]
    return found


def _below(vault: Vault, top: str) -> Iterator[str]:
    for here, folders, names in os.walk(f"{vault.root}/{top}"):
        inside = here[len(str(vault.root)) + 1:]
        folders[:] = [name for name in folders if _is_watched(f"{inside}/{name}/x.md")]
        yield from (f"{inside}/{name}" for name in names if _is_watched(f"{inside}/{name}"))


def _is_watched(name: str) -> bool:
    if name in _SINGLE:
        return True
    top, *rest = name.split("/")
    return (top in {"wiki", "raw", ".claude"} and bool(rest) and not any(part.startswith(".") for part in rest)
            and (rest[0] != "assets" or len(rest) == 1 if top == "raw" else name.endswith(".md")))


def _known(vault: Vault, history: _History) -> dict[str, set[str | None]]:
    """Return the hashes that each file may have. None: the tool deleted it."""
    from llm_wiki import sources  # noqa: PLC0415 - it loads the readers, and after most commands nobody needs it

    left: dict[str, str | None] = {}
    for step in history.steps:
        left.update({name: digest for name, (_, digest) in _changed(step).items()})
    # What was written before there was a history. A command can have damaged each of these: that shows by its own hash.
    before: dict[str, Any] = {}
    with contextlib.suppress(WikiError):
        before |= {vault.page(slug).relative_to(vault.root).as_posix(): digest
                   for slug, digest in state.load_pages_ledger(vault).items()}
    with contextlib.suppress(WikiError):
        before |= {source.path: source.sha256 for source in sources.load(vault)}
    managed: object = None
    with contextlib.suppress(WikiError):
        managed = state.load_object(vault.installed).get("managed")
    if isinstance(managed, dict):
        before |= managed
        # A file that a newer version does not bring any more, and that stayed, belongs to the person who changed it.
        left = {name: digest for name, digest in left.items() if not name.startswith(".claude/") or name in managed}
    known: dict[str, set[str | None]] = {name: {digest} for name, digest in left.items()}
    for name, digest in before.items():
        if isinstance(digest, str):
            known.setdefault(name, set()).add(digest)
    return known


def _changed(step: dict[str, Any] | None) -> dict[str, tuple[str | None, str | None]]:
    return {name: pair for name, pair in custody.changed(step or {}).items()
            if all(digest is None or isinstance(digest, str) for digest in pair)}


def _merged(history: _History, begins: int) -> dict[str, set[str]]:
    """Return the files that both sides of a merge changed, as the lines from this one on show it, and what the first
    side had made of them.

    After a merge, two lines go on from the same line, and those of the second side name hashes that the first side had
    left behind. What a file holds that both changed is in no line, until a step names it as what it found."""
    before, there, had = set[str](), dict[str, str | None](), dict[str, set[str | None]]()
    is_forked, merged = False, dict[str, set[str]]()
    for number, step in enumerate(history.steps):
        prev = step.get("prev") if step else None
        if isinstance(prev, str):
            is_forked = is_forked or prev in before
            before.add(prev)
        for name, (was, now) in _changed(step).items():
            known = had.setdefault(name, {was})
            if was not in known:
                merged.pop(name, None)
            elif number >= begins and is_forked and was != there.get(name, was):
                merged.setdefault(name, set()).add(there[name] or _GONE)
            known |= {was, now}
            there[name] = now
    return merged


def _last(path: Path) -> _Look | None:
    """Return the last look, or None if there is none that can be read."""
    try:
        there = state.load_object(path)
        look = _Look(**there)
    except (WikiError, OSError, TypeError):
        return None
    kinds = {"marks": dict, "expected": dict, "has_raw": bool, "is_told": bool, "lines": int, "digest": str,
             "tip": str, "last": str, "is_whole": bool, "head": str,
             "told": dict, "settled": dict, "open": list, "cut": str}
    return look if all(isinstance(getattr(look, name), kind) for name, kind in kinds.items()) else None


def _can_keep(vault: Vault, path: Path) -> bool:
    """Whether a look can be written down. If not, as on a full disk, every command would hear that there is none."""
    if _is_elsewhere(vault):
        return False
    half = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        path.parent.mkdir(exist_ok=True)
        state.write_new(half, bytes(100_000))
    except OSError:
        return False
    finally:
        with contextlib.suppress(OSError):
            half.unlink(missing_ok=True)
    return True


def _keep(vault: Vault, path: Path, look: _Look, *, is_first: bool = False) -> None:
    """Write a look down. A first one never takes the place of one that another command wrote meanwhile."""
    if _is_elsewhere(vault):
        return
    half = path.with_name(f".{path.name}.{os.getpid()}.tmp")  # two commands can end at the same moment
    with contextlib.suppress(OSError):
        state.write_new(half, json.dumps(asdict(look)).encode())  # as ASCII: a file name can hold half a letter
        if not (is_first and path.exists()):
            half.replace(path)
    with contextlib.suppress(OSError):
        half.unlink(missing_ok=True)
