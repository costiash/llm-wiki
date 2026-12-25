"""A batch from outside: start it, watch it, stop it."""

from __future__ import annotations

import shutil
import subprocess
import time
import uuid
from collections.abc import Sequence

from llm_wiki import protocol
from llm_wiki.batch.record import MAX_FAILURES, Choice, failures, is_running, load, look, names, signs, waiting
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.paths import Vault
from llm_wiki.protocol import BATCH
from llm_wiki.session import read_signs
from llm_wiki.state import Wiki

START_SECONDS = 90
STILL_RUNNING = 75
LOOK_EVERY = 0.5


def show(wiki: Wiki) -> str:
    vault = wiki.vault
    batch, runs = look(vault)
    lines = []
    if batch and runs and not BATCH.is_end(batch.state):
        lines += [f"Batch {batch.id} is running: {len(batch.of(protocol.WRITTEN))} of {len(batch.items)} sources done."]
        lines += [f"  {line}." for line in read_signs(signs(vault))]
    elif runs:
        lines.append("A batch is starting.")
    elif batch and not BATCH.is_end(batch.state):
        lines.append(f"Batch {batch.id} was cut off. The next `batch run` cleans up and goes on.")
    elif batch:
        lines.append(f"The last batch, {batch.id}: {batch.state}{f', because {batch.why}' if batch.why else ''}.")
    if batch:
        lines += [f"  {item.state}: {item.path}{f' ({item.why})' if item.why else ''}" for item in batch.items]
    if not runs:
        rows, failed = waiting(wiki), failures(vault)
        lines.append(f"Sources without a page: {len(rows)}.")
        if rows:
            lines.append(names(rows))
        if often := [row.path for row in rows if failed[row.id] >= MAX_FAILURES]:
            lines.append(f"Failed {MAX_FAILURES} times, and only tried again with --retry-failed: {', '.join(often)}")
    return "\n".join(lines)


def wait(vault: Vault, seconds: float) -> bool:
    """Wait for the batch to end, but not longer than this. Return whether it still runs."""
    until = time.monotonic() + seconds
    while is_running(vault) and time.monotonic() < until:
        time.sleep(LOOK_EVERY)
    return is_running(vault)


def ask_to_stop(vault: Vault) -> None:
    if not is_running(vault):
        raise RefusedError("no batch is running")
    (vault.batch / "stop").touch()


def detach(wiki: Wiki, arguments: Sequence[str]) -> str:
    """Start the driver so that it outlives this terminal, and return the id of the batch."""
    vault = wiki.vault
    vault.batch.mkdir(parents=True, exist_ok=True)
    name = uuid.uuid4().hex[:12]
    output = vault.batch / f"run-{name}.log"
    command = [str(vault.launcher), "batch", "run", "--name", name, *arguments]
    # In a scope of its own the system does not end it together with the terminal, for example when memory runs out.
    scope = ["systemd-run", "--user", "--scope", "--quiet", "--collect"]
    if shutil.which(scope[0]) and _works([*scope, "true"]):
        command = [*scope, *command]
    with output.open("wb") as file:
        process = subprocess.Popen(command, cwd=vault.root, stdin=subprocess.DEVNULL, stdout=file, stderr=file,
                                   start_new_session=True)
    until = time.monotonic() + START_SECONDS
    while time.monotonic() < until:
        over = process.poll() is not None
        batch = load(vault)
        if batch and batch.id == name:  # and not another one that began at the same moment
            return name
        if over:
            break
        time.sleep(0.1)
    said = output.read_text(encoding="utf-8", errors="replace").strip()
    why = said[-1000:].removeprefix("llm-wiki: ") or "it said nothing"
    raise (RefusedError if process.poll() == 1 else WikiError)(f"the batch did not start: {why}")


def _works(command: Sequence[str]) -> bool:
    try:
        return subprocess.run(command, capture_output=True, timeout=10, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def arguments(choice: Choice) -> list[str]:
    """Return a choice as options for the command line. The ids stand last, because any number of them can follow."""
    return [*(["--over-balance"] if choice.over_balance else []), *(["--retry-failed"] if choice.retry_failed else []),
            *(["--near-focus", *choice.near_focus] if choice.near_focus is not None else [])]
