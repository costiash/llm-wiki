"""Programs that go on without the terminal, and the locks that show whether they still run."""

from __future__ import annotations

import fcntl
import os
import shutil
import subprocess
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path

from llm_wiki.errors import RefusedError
from llm_wiki.paths import Vault

_WAIT = 2.0


@contextmanager
def holding(lock: Path, busy: str) -> Iterator[None]:
    """Hold a lock. The system drops it when this process ends, however it ends. `busy`: what to say if it is taken."""
    lock.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o666)  # a clone can bring a link along
    try:
        deadline = time.monotonic() + _WAIT  # somebody who looks holds it for a moment
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise RefusedError(busy) from None
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)


def is_held(lock: Path) -> bool:
    try:
        fd = os.open(lock, os.O_RDWR)
    except FileNotFoundError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


def start(
    vault: Vault, arguments: Sequence[str], output: Path, environment: Mapping[str, str] | None = None,
) -> subprocess.Popen[bytes]:
    """Start the tool so that it outlives this terminal. What it says goes into a file."""
    command = [str(vault.launcher), *arguments]
    # In a scope of its own the system does not end it together with the terminal, for example when memory runs out.
    scope = ["systemd-run", "--user", "--scope", "--quiet", "--collect"]
    if shutil.which(scope[0]) and _works([*scope, "true"]):
        command = [*scope, *command]
    with output.open("wb") as file:
        return subprocess.Popen(command, cwd=vault.root, stdin=subprocess.DEVNULL, stdout=file, stderr=file,
                                start_new_session=True, env=environment)


def last_words(output: Path) -> str:
    """Return what such a program said before it ended."""
    said = output.read_text(encoding="utf-8", errors="replace").strip() if output.is_file() else ""
    return said[-1000:].removeprefix("llm-wiki: ") or "it said nothing"


def _works(command: Sequence[str]) -> bool:
    try:
        return subprocess.run(command, capture_output=True, timeout=10, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False
