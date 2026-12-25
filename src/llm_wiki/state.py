"""An opened wiki: its clock, its operation lock, its operation records and its ledgers."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import stat
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime
from functools import cached_property
from pathlib import Path
from typing import Any

from llm_wiki import clock, config, schema
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.paths import Vault, find_vault, own_vault

FLOCK_SECONDS = 60


@dataclass(frozen=True)
class Wiki:
    vault: Vault
    config: config.Config

    @cached_property
    def schema(self) -> schema.Schema:
        return schema.build(self.config)

    def now(self) -> datetime:
        return clock.now(self.config.timezone)


def open_wiki(start: Path) -> Wiki:
    """Open the wiki this tool is installed in, or else the one around `start`."""
    vault = own_vault() or find_vault(start)
    return Wiki(vault, config.load(vault.config))


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_bytes(path: Path) -> bytes | None:
    """Return the content, or None if there is no such file."""
    try:
        if stat.S_ISFIFO(path.stat().st_mode):
            raise WikiError(f"{path} is not a normal file")  # reading it would wait for ever
        return path.read_bytes()
    except FileNotFoundError:
        return None


def sync_folder(folder: Path) -> None:
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_new(path: Path, data: bytes, mode: int = 0o666) -> None:
    """Create a file that must not exist yet, and get its content onto the disk."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, "wb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())


def replace_file(path: Path, data: bytes, mode: int = 0o666) -> None:
    """Write a file so that a crash leaves the old content or the new. For a single file; tx.py does sets."""
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.unlink(missing_ok=True)
    write_new(temporary, data, mode)
    temporary.replace(path)
    sync_folder(path.parent)


@contextmanager
def exclusive(vault: Vault, seconds: float = FLOCK_SECONDS) -> Iterator[None]:
    """Hold the write lock. The system drops it when the process ends, however it ends."""
    if not vault.wiki.is_dir():
        raise WikiError(f"{vault.wiki} is missing, and with it all pages. Put it back, from git or from a copy. To go "
                        "on without them, make an empty folder there")
    # What is left of a write gets deleted, and through a link that would be files of somebody else. A clone can bring
    # such a link along.
    if link := next((path for path in (vault.wiki, vault.state, vault.transactions, vault.ledger_lock)
                     if path.is_symlink()), None):
        raise WikiError(f"{link} is a link to another place, so nothing is written")
    vault.state.mkdir(exist_ok=True)
    fd = os.open(vault.ledger_lock, os.O_RDWR | os.O_CREAT, 0o666)
    try:
        deadline = time.monotonic() + seconds
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise RefusedError("another llm-wiki command is writing; try again in a moment") from None
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)


def dump_json(data: object) -> bytes:
    return (json.dumps(data, indent=1, sort_keys=True, ensure_ascii=False) + "\n").encode()


def load_object(path: Path) -> dict[str, Any]:
    """Read a JSON file that holds an object. No file reads as an empty one."""
    return parse_object(path, read_bytes(path))


def parse_object(path: Path, data: bytes | None) -> dict[str, Any]:
    if data is None:
        return {}
    try:
        value = json.loads(data)
    except (ValueError, RecursionError) as error:
        raise WikiError(f"{path} is damaged: {error}") from error
    if not isinstance(value, dict):
        raise WikiError(f"{path} is damaged: it must hold a JSON object")
    return value


# The ledger of pages: slug -> sha256 of the page as the tool last wrote it.


def read_log(vault: Vault) -> tuple[bytes | None, str]:
    """Return the log as bytes and as text."""
    data = read_bytes(vault.log)
    try:
        return data, (data or b"").decode("utf-8")
    except UnicodeDecodeError as error:
        raise WikiError(f"{vault.log} is damaged: not UTF-8 text") from error


def load_pages_ledger(vault: Vault) -> dict[str, str]:
    return parse_pages_ledger(vault, read_bytes(vault.pages_ledger))


def parse_pages_ledger(vault: Vault, data: bytes | None) -> dict[str, str]:
    ledger = parse_object(vault.pages_ledger, data)
    if not all(isinstance(value, str) for value in ledger.values()):
        raise WikiError(f"{vault.pages_ledger} is damaged: every value must be a sha256")
    return ledger


def with_result(ledger: bytes | None, result: Mapping[str, object]) -> bytes:
    """Return the content of a file such as ops.jsonl with one more line."""
    existing = ledger or b""
    if existing and not existing.endswith(b"\n"):
        existing += b"\n"
    # Half a letter, from the title of a PDF, becomes `\udc80`, which JSON reads as the same half letter.
    return existing + (json.dumps(result, ensure_ascii=False) + "\n").encode("utf-8", "backslashreplace")


def read_results(vault: Vault) -> list[dict[str, Any]]:
    """Return the lines of ops.jsonl."""
    found = []
    for number, line in enumerate((read_bytes(vault.ops_ledger) or b"").splitlines(), 1):
        try:
            result = json.loads(line)
        except (ValueError, RecursionError):
            result = None
        if not isinstance(result, dict):
            raise WikiError(f"{vault.ops_ledger} is damaged: line {number} is not a JSON object")
        found.append(result)
    return found


# The operation lock: at most one ingest, filing or lint pass at a time.


@dataclass(frozen=True)
class Holder:
    id: str
    kind: str
    subject: str
    started: str

    def __str__(self) -> str:
        return f"{self.kind} {self.subject!r}, operation {self.id}, started {self.started}"


def holder(vault: Vault) -> Holder | None:
    """Return who holds the operation lock. An empty lock file is a begin that died, so nobody does."""
    if not read_bytes(vault.op_lock):
        return None
    data = load_object(vault.op_lock)
    try:
        return Holder(**{name: str(data[name]) for name in Holder.__dataclass_fields__})
    except KeyError as error:
        raise WikiError(f"{vault.op_lock} is damaged: {error} is missing") from error


@dataclass
class Operation:
    """What the tool knows about the open operation. Lives beside staging/, where agents cannot write."""

    id: str
    kind: str
    subject: str
    started: str
    # Staged live pages: slug -> sha256 of the live page when it was staged.
    base: dict[str, str] = field(default_factory=dict)
    # Passed checks: name -> digest of the staged bytes it passed on.
    passed: dict[str, str] = field(default_factory=dict)
    failed_rounds: int = 0
    # Who sent the drafts back, one entry for each failed round: names of verifiers, or "validate".
    sent_back: list[str] = field(default_factory=list)
    # What was wrong with them, in the same order.
    objections: list[str] = field(default_factory=list)
    # Why the last `op verify` got no verdict from a verifier, and what kind of trouble that was.
    no_verdict: str = ""
    trouble: str = ""
    # The Claude session of a batch that began it. None for an operation that a person has begun.
    session: str | None = None
    # An ingest: the id of the source, the page of the version it replaces, and the page of a newer version.
    source: str | None = None
    supersedes: str | None = None
    newer: str | None = None
    # An answer: the question, word for word.
    question: str | None = None
    # The id of a queued answer that is being filed.
    queued: str | None = None
    # The page that the tool made of it, which keeps this name.
    answer: str | None = None
    # Files in staging that the tool wrote itself: name -> sha256.
    made: dict[str, str] = field(default_factory=dict)
    # The hashes such files had before, while they are being replaced. A crash can leave either in staging.
    earlier: dict[str, str] = field(default_factory=dict)
    # "<verifier> <digest of the staged bytes>" -> what it said about exactly these.
    verdicts: dict[str, str] = field(default_factory=dict)

    def is_sound(self) -> bool:
        """Whether a record read from disk has the right types."""
        texts = [self.base, self.passed, self.made, self.earlier, self.verdicts]
        if not all(isinstance(those, list) and all(isinstance(text, str) for text in those)
                   for those in (self.sent_back, self.objections)):
            return False
        return type(self.failed_rounds) is int and all(
            isinstance(part, dict) and all(isinstance(value, str) for value in part.values()) for part in texts
        ) and all(isinstance(value, (str, type(None))) for value in (
            self.source, self.supersedes, self.newer, self.question, self.queued, self.answer, self.session,
            self.no_verdict, self.trouble))

    @property
    def holder(self) -> Holder:
        return Holder(self.id, self.kind, self.subject, self.started)


def _record(vault: Vault, op_id: str) -> Path:
    return vault.staging(op_id).parent / "op.json"


def save_operation(vault: Vault, operation: Operation) -> None:
    replace_file(_record(vault, operation.id), dump_json(asdict(operation)))


def load_operation(vault: Vault, op_id: str) -> Operation:
    """Return the open operation. Refuse if the lock does not name this id."""
    current = holder(vault)
    if current is None:
        raise RefusedError(f"operation {op_id} is not open: it was finished or abandoned")
    if current.id != op_id:
        raise RefusedError(f"operation {op_id} is not the open one; the lock is held by {current}")
    path = _record(vault, op_id)
    try:
        operation = Operation(**load_object(path))
    except (TypeError, UnicodeEncodeError):  # the second: an id that cannot be the name of a folder
        operation = None
    if operation is None or not operation.is_sound():
        raise WikiError(f"{path} is missing or damaged; abandon operation {op_id}")
    return operation


def staging_folder(vault: Vault, op_id: str) -> Path:
    """Return the staging folder, if it is one. Behind a link there could be live pages."""
    staging = vault.staging(op_id)
    if staging.is_symlink() or not staging.is_dir():
        raise WikiError(f"{staging} is missing" + (": there is a link in its place" if staging.is_symlink() else ""))
    return staging


def staged_files(vault: Vault, op_id: str) -> dict[str, bytes]:
    """Read everything in staging once. Checks and commit use these bytes, never a second look at the disk."""
    staging = staging_folder(vault, op_id)
    found = {}
    for path in sorted(staging.rglob("*")):
        name = path.relative_to(staging).as_posix()
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise RefusedError(f"staging holds {name}, which is not a normal file")
        if path.is_file():
            found[name] = path.read_bytes()
    return found


def staged_marks(vault: Vault, op_id: str) -> dict[str, tuple[int, int]]:
    """Return something for each staged file that changes with every write, also one that is taken back."""
    staging = vault.staging(op_id)
    return {path.relative_to(staging).as_posix(): (found.st_ino, found.st_ctime_ns)
            for path in staging.rglob("*") if (found := path.lstat())}


def digest(files: Mapping[str, bytes]) -> str:
    """Return one hash for a set of files, so any change to a name or a byte shows."""
    return sha256(json.dumps([[name, sha256(files[name])] for name in sorted(files)]).encode())
