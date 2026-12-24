"""Changing several files as one: all of them, or none.

The only code that changes pages, index, log or ledgers. A transaction is a folder in .state/tx:

    before-N   the file as it was; stays until the end
    after-N    the file as it will be; moved into place
    removed-N  a file that had to go; moved here
    tx.json    the list. While it exists the transaction is unfinished; deleting it is the commit.

So after-N still there, or removed-N not there yet, means this file was never touched.

Whoever takes the write lock next undoes an unfinished transaction first.
"""

from __future__ import annotations

import shutil
import stat
import sys
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from llm_wiki import state
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.paths import Vault

JOURNAL = "tx.json"


@dataclass(frozen=True)
class Change:
    """One file of a transaction. None means there is no such file."""

    # What the caller read and worked from. If the file is different by now, nothing is written.
    before: bytes | None
    after: bytes | None


Changes = dict[Path, Change]


@dataclass(frozen=True)
class RolledBack:
    """An unfinished transaction that was undone."""

    transaction: str
    files: list[str]
    # Copies of files that somebody else changed after the crash.
    kept: list[Path]

    def __str__(self) -> str:
        text = f"undid unfinished write {self.transaction}: {', '.join(self.files) or 'no file had to be put back'}"
        if self.kept:
            text += "\nthese files had been edited since; the edited versions are in:"
            text += "".join(f"\n  {path}" for path in self.kept)
        return text


@dataclass(frozen=True)
class Writer:
    """Proof that the write lock is held. Only writing() makes one."""

    vault: Vault

    def apply(self, changes: Mapping[Path, Change]) -> None:
        """Make all the changes or none, in the order given."""
        for path, change in changes.items():
            if path.is_symlink():
                raise RefusedError(f"{path} is a link to another file; nothing was changed")
            _check_unedited(path, change)
        todo = [(path, change) for path, change in changes.items() if change.before != change.after]
        if not todo:
            return
        self.vault.transactions.mkdir(exist_ok=True)
        folder = self.vault.transactions / uuid.uuid4().hex[:12]
        try:
            _prepare(self.vault, folder, todo)
            for number, (path, change) in enumerate(todo):
                path.parent.mkdir(parents=True, exist_ok=True)
                _check_unedited(path, change)
                if change.after is None:
                    path.replace(folder / f"removed-{number}")
                else:
                    (folder / f"after-{number}").replace(path)
            for parent in {path.parent for path, _ in todo}:
                state.sync_folder(parent)
            (folder / JOURNAL).unlink()
        except BaseException as error:
            try:
                undone = _undo(self.vault, folder)
            except (OSError, WikiError) as second:
                raise WikiError(f"the write failed ({error}) and so did undoing it ({second}); "
                                "run `llm-wiki recover`") from error
            if undone and undone.kept:
                print(f"llm-wiki: {undone}", file=sys.stderr)
            raise
        # The write is final from here on, so nothing below may fail it.
        _clear(folder)


def _check_unedited(path: Path, change: Change) -> None:
    if state.read_bytes(path) != change.before:
        raise _edited(path)


def _edited(path: Path) -> RefusedError:
    return RefusedError(f"{path} was edited just now; nothing was changed, so try again")


def _prepare(vault: Vault, folder: Path, todo: Sequence[tuple[Path, Change]]) -> None:
    folder.mkdir()
    entries = []
    for number, (path, change) in enumerate(todo):
        try:
            mode = stat.S_IMODE(path.stat().st_mode) if change.before is not None else None
        except FileNotFoundError:
            raise _edited(path) from None
        for name, data in (("before", change.before), ("after", change.after)):
            if data is not None:
                copy = folder / f"{name}-{number}"
                state.write_new(copy, data)
                if mode is not None:
                    copy.chmod(mode)
        entries.append({
            "path": path.relative_to(vault.root).as_posix(),
            "before": None if change.before is None else state.sha256(change.before),
            "after": None if change.after is None else state.sha256(change.after),
        })
    state.sync_folder(folder)
    state.sync_folder(vault.transactions)
    state.sync_folder(vault.state)
    # Complete or absent, never half: this makes the transaction one that must be undone after a crash.
    state.replace_file(folder / JOURNAL, state.dump_json({"files": entries}))


def _clear(folder: Path) -> None:
    try:
        state.sync_folder(folder)
        shutil.rmtree(folder)
    except OSError:
        pass  # Without a journal it is only litter; the next writer clears it.


class _Entry(NamedTuple):
    path: PurePosixPath
    before: str | None
    after: str | None


def _read_journal(journal: Path) -> list[_Entry]:
    try:
        files = state.load_object(journal)["files"]
        entries = [_Entry(PurePosixPath(file["path"]), file["before"], file["after"]) for file in files]
    except (KeyError, TypeError) as error:
        raise WikiError(f"{journal} is damaged") from error
    if any(entry.path.is_absolute() or ".." in entry.path.parts or "\0" in str(entry.path) for entry in entries):
        raise WikiError(f"{journal} is damaged: it names a file outside the wiki")
    return entries


def _undo(vault: Vault, folder: Path) -> RolledBack | None:
    """Put back every file of an unfinished transaction. Safe to repeat after a crash half way."""
    journal = folder / JOURNAL
    if not journal.exists():
        _clear(folder)
        return None
    entries = _read_journal(journal)
    restored = [str(entry.path) for number, entry in enumerate(entries) if _put_back(vault, folder, number, entry)]
    for parent in {(vault.root / entry.path).parent for entry in entries}:
        if parent.is_dir():
            state.sync_folder(parent)
    # Also names the copies that an earlier, interrupted undo made.
    kept = sorted(vault.conflicts.glob(f"{folder.name}-*"))
    journal.unlink()
    _clear(folder)
    return RolledBack(folder.name, restored, kept)


def _put_back(vault: Vault, folder: Path, number: int, entry: _Entry) -> bool:
    """Restore one file if the transaction changed it. Return whether it did."""
    path = vault.root / entry.path
    never_touched = ((folder / f"after-{number}").exists() if entry.after is not None
                     else not (folder / f"removed-{number}").exists())
    if never_touched or _hash(state.read_bytes(path)) == entry.before:
        return False
    restoring = folder / f"restoring-{number}"
    if entry.before is not None:
        copy = folder / f"before-{number}"
        old = state.read_bytes(copy)
        if old is None or state.sha256(old) != entry.before:
            raise WikiError(f"cannot undo {entry.path}: {copy} is missing or damaged")
        restoring.unlink(missing_ok=True)
        state.write_new(restoring, old)
        restoring.chmod(stat.S_IMODE(copy.stat().st_mode))
        path.parent.mkdir(parents=True, exist_ok=True)
    kept = None
    while True:  # everything slow is done; look at the file once more right before it is replaced
        data = state.read_bytes(path)
        if data is None or _hash(data) == entry.after or data == kept:
            break
        _keep(vault, folder.name, path, data)
        kept = data
    if entry.before is None:
        path.unlink(missing_ok=True)
    else:
        restoring.replace(path)
    return True


def _hash(data: bytes | None) -> str | None:
    return None if data is None else state.sha256(data)


def _keep(vault: Vault, transaction: str, path: Path, data: bytes) -> None:
    vault.conflicts.mkdir(parents=True, exist_ok=True)
    number = 0
    while True:
        # Shortened, because a page name may already be as long as a file name can be.
        copy = vault.conflicts / f"{transaction}-{number}-{path.name[-100:]}"
        existing = state.read_bytes(copy)
        if existing is None:
            state.replace_file(copy, data)
        if existing in (None, data):
            return
        number += 1


def _undo_all(vault: Vault) -> list[RolledBack]:
    folders = sorted(vault.transactions.iterdir()) if vault.transactions.is_dir() else []
    undone = [_undo(vault, folder) for folder in folders if folder.is_dir()]
    return [result for result in undone if result]


@contextmanager
def writing(vault: Vault) -> Iterator[Writer]:
    """Take the write lock and undo whatever a crash left unfinished, saying so."""
    with state.exclusive(vault):
        for result in _undo_all(vault):
            print(f"llm-wiki: {result}", file=sys.stderr)
        yield Writer(vault)


def unfinished(vault: Vault) -> bool:
    """Return whether a write is under way or was cut off."""
    return any(vault.transactions.glob(f"*/{JOURNAL}"))


def recover(vault: Vault) -> list[RolledBack]:
    with state.exclusive(vault):
        return _undo_all(vault)
