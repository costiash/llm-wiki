"""Programs that go on without the terminal."""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

from llm_wiki.paths import Vault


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
