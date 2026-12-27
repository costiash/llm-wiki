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

import errno
import shutil
import stat
import sys
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from llm_wiki import custody, keeper, state
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.paths import Vault

JOURNAL = "tx.json"


@dataclass(frozen=True)
class Change:
    """One file of a transaction. None means there is no such file."""

    # What the caller read and worked from. If the file is different by now, nothing is written.
    before: bytes | None
    after: bytes | None
    # Of a new file. One that was there keeps the mode it had.
    mode: int | None = None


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

    def apply(self, changes: Mapping[Path, Change], step: custody.Step | None) -> None:
        """Make all the changes or none, in the order given, and write down the step that they are.

        None is for an answer that begins to wait in the queue: that is no part of the wiki yet.
        """
        changes = self._with_step(changes, step)
        for path, change in changes.items():
            if link := path if path.is_symlink() else link_on_the_way(self.vault, path):
                raise RefusedError(f"{link} is a link to another file or folder; nothing was changed")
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
                    _move(path, folder / f"removed-{number}", folder / "half")
                else:
                    _move(folder / f"after-{number}", path, _half(folder, path))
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

    def _with_step(self, changes: Mapping[Path, Change], step: custody.Step | None) -> Mapping[Path, Change]:
        vault = self.vault
        if step is None:
            if any(path.parent != vault.queue for path in changes):
                raise ValueError("a write that changes the wiki has to say what it does")
            return changes
        # The lock, the queue and .work/ are about work that goes on. Git does not keep them either.
        lasting = {path: change for path, change in changes.items() if change.before != change.after and not (
            path == vault.op_lock or path.parent == vault.queue or path.is_relative_to(vault.ops))}
        history = custody.with_step(vault, step, {name(vault, path): _hashes(change)
                                                  for path, change in lasting.items()})
        # Whoever sees that the lock is gone can read what came of the operation.
        lock = {path: change for path, change in changes.items() if path == vault.op_lock}
        return {**{path: change for path, change in changes.items() if path not in lock},
                **{path: Change(before, after) for path, (before, after) in history.items()}, **lock}


def _hashes(change: Change) -> tuple[str | None, str | None]:
    return _hash(change.before), _hash(change.after)


def _move(path: Path, to: Path, half: Path) -> None:
    """Move a file, also to another disk: raw/ or the whole wiki can be a link. It is whole there, or not at all."""
    try:
        path.replace(to)
    except OSError as error:
        if error.errno != errno.EXDEV:
            raise
        half.unlink(missing_ok=True)
        mode = stat.S_IMODE(path.stat().st_mode)
        state.write_new(half, path.read_bytes(), mode)
        half.chmod(mode)
        half.replace(to)
        path.unlink()


def _half(folder: Path, path: Path) -> Path:
    return path.with_name(f".{folder.name}.half")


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
            mode = stat.S_IMODE(path.stat().st_mode) if change.before is not None else change.mode
        except FileNotFoundError:
            raise _edited(path) from None
        for when, data in (("before", change.before), ("after", change.after)):
            if data is not None:
                copy = folder / f"{when}-{number}"
                state.write_new(copy, data, 0o666 if mode is None else mode)
                if mode is not None:
                    copy.chmod(mode)
        entries.append({
            "path": name(vault, path),
            "before": None if change.before is None else state.sha256(change.before),
            "after": None if change.after is None else state.sha256(change.after),
        })
    state.sync_folder(folder)
    state.sync_folder(vault.transactions)
    state.sync_folder(vault.state)
    # Complete or absent, never half: this makes the transaction one that must be undone after a crash.
    state.replace_file(folder / JOURNAL, state.dump_json({
        "folder": folder.stat().st_ino, "project": vault.root.parent.stat().st_ino, "files": entries}))


def name(vault: Vault, path: Path) -> str:
    """Return the path for the journal. The files for the project's sessions are in the folder around the wiki."""
    if path.is_relative_to(vault.root):
        return path.relative_to(vault.root).as_posix()
    return f"../{path.relative_to(vault.root.parent).as_posix()}"


def link_on_the_way(vault: Vault, path: Path) -> Path | None:
    """Return a link among the folders that a file is in. Behind it would be files of somebody else.

    Only raw/ may be one, for people who keep their PDFs on another disk.
    """
    base = vault.root if path.is_relative_to(vault.root) else vault.root.parent
    folders = [base / folder for folder in path.relative_to(base).parents]
    return next((folder for folder in folders if folder not in {base, vault.raw} and folder.is_symlink()), None)


def _is_outside(path: PurePosixPath) -> bool:
    """Whether a journal may not name this file: it is neither in the wiki nor in the project's .claude folder."""
    parts = path.parts[1:] if path.parts[:2] == ("..", ".claude") else path.parts
    # Git's own folder can name programs to run, in letters of any size on some systems.
    return (path.is_absolute() or not parts or ".." in parts or "\0" in str(path)
            or any(part.lower() == ".git" for part in parts))


def _place(vault: Vault, path: PurePosixPath) -> Path:
    """Return the file that a journal means. If the wiki's folder is a link, `..` would lead somewhere else."""
    return vault.root.parent.joinpath(*path.parts[1:]) if path.parts[0] == ".." else vault.root / path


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


def _read_journal(vault: Vault, journal: Path) -> list[_Entry]:
    try:
        content = state.load_object(journal)
        files = content["files"]
        entries = [_Entry(PurePosixPath(file["path"]), file["before"], file["after"]) for file in files]
    except (KeyError, TypeError) as error:
        raise WikiError(f"{journal} is damaged") from error
    if any(_is_outside(entry.path) for entry in entries):
        raise WikiError(f"{journal} is damaged: it names a file outside the wiki")
    # Such a folder can also come with a clone, made up by somebody who means harm. Then it has another number here.
    if not any(entry.path.parts[0] == ".." for entry in entries):
        return entries
    if content.get("folder") != journal.parent.stat().st_ino:
        raise WikiError(f"{journal} was not written here: it came with a copy of the wiki, and it would change files "
                        "outside it. Compare those with your last version, then delete "
                        f"{journal.parent}")
    if content.get("project") != vault.root.parent.stat().st_ino:
        raise WikiError(f"an unfinished write also changed a project, and {vault.root.parent} is another one. Run "
                        "`llm-wiki recover` in the folder of that project. If that is gone, compare the wiki with "
                        f"your last version, then delete {journal.parent}")
    return entries


def _undo(vault: Vault, folder: Path) -> RolledBack | None:
    """Put back every file of an unfinished transaction. Safe to repeat after a crash half way."""
    journal = folder / JOURNAL
    if not journal.exists():
        _clear(folder)
        return None
    entries = _read_journal(vault, journal)
    for entry in entries:
        _refuse_elsewhere(vault, entry)
    restored = [str(entry.path) for number, entry in enumerate(entries) if _put_back(vault, folder, number, entry)]
    for parent in {_place(vault, entry.path).parent for entry in entries}:
        if parent.is_dir():
            state.sync_folder(parent)
    # Also names the copies that an earlier, interrupted undo made.
    kept = sorted(vault.conflicts.glob(f"{folder.name}-*"))
    journal.unlink()
    _clear(folder)
    return RolledBack(folder.name, restored, kept)


def _refuse_elsewhere(vault: Vault, entry: _Entry) -> None:
    """Refuse to undo what is in another place. A journal can come with a clone, made up by somebody who means harm."""
    path = _place(vault, entry.path)
    link = path if path.is_symlink() else link_on_the_way(vault, path)
    if link is None and vault.raw.is_symlink() and path.is_relative_to(vault.raw):
        # Sources are only ever added, so all there is to undo is a file that is just as it was written.
        is_ours = entry.before is None and _hash(state.read_bytes(path)) in {None, entry.after}
        link = None if is_ours else vault.raw
    if link:
        raise WikiError(f"{link} is a link to another place, and an unfinished write goes there; nothing was undone. "
                        f"If {path} is as you want it, delete {vault.transactions}")


def _put_back(vault: Vault, folder: Path, number: int, entry: _Entry) -> bool:
    """Restore one file if the transaction changed it. Return whether it did."""
    path = _place(vault, entry.path)
    now = _hash(state.read_bytes(path))
    _half(folder, path).unlink(missing_ok=True)
    never_touched = ((folder / f"after-{number}").exists() and now != entry.after if entry.after is not None
                     else not (folder / f"removed-{number}").exists())
    if never_touched or now == entry.before:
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
        _move(restoring, path, _half(folder, path))
    return True


def _hash(data: bytes | None) -> str | None:
    return None if data is None else state.sha256(data)


def _keep(vault: Vault, transaction: str, path: Path, data: bytes) -> None:
    if link := link_on_the_way(vault, vault.conflicts / path.name):
        raise WikiError(f"{link} is a link to another place, so {path} cannot be kept there; nothing was undone")
    vault.conflicts.mkdir(parents=True, exist_ok=True)
    number = 0
    while True:
        # Shortened, because a page name may already be as long as a file name can be.
        copy = vault.conflicts / f"{transaction}-{number}-{path.name[-100:]}"
        existing = state.read_bytes(copy)
        if existing is None:
            state.replace_file(copy, data, stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600)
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
    with keeper.writing(vault):
        for result in _undo_all(vault):
            print(f"llm-wiki: {result}", file=sys.stderr)
        yield Writer(vault)


def unfinished(vault: Vault) -> bool:
    """Return whether a write is under way or was cut off."""
    return any(vault.transactions.glob(f"*/{JOURNAL}"))


def recover(vault: Vault) -> list[RolledBack]:
    with keeper.writing(vault):
        return _undo_all(vault)
