"""What state the wiki is in. Looks only; changes nothing and takes no lock."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from pathlib import Path

from llm_wiki import ops, pages, signoff, sources, state, tx
from llm_wiki.ask import record as questions
from llm_wiki.batch import record
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.log import one_line
from llm_wiki.paths import Vault
from llm_wiki.protocol import BATCH, OPERATION
from llm_wiki.session import read_signs
from llm_wiki.state import Wiki

SHOWN = 10  # names in one line; the text goes into Claude's context, which has a limit
MAX_TEXT = 9000
MISSING = "raw: missing"
NEW = "Files in raw/ that were never added"


def text(wiki: Wiki) -> str:
    """Return a few lines for a person, and for Claude at the start of a session."""
    lines = _or_damage(lambda _: [f'Wiki "{one_line(wiki.config.name)}": {_counts(wiki)}.'], wiki)
    parts = (_broken, _waiting, last_lint, _queued, _baseline, _checkpoint, _open_work, _open_operation, _changed_pages,
             _changed_sources)
    for part in parts:
        lines += [line for line in _or_damage(part, wiki) if line not in lines]  # one file can stop two parts
    shown = "\n".join(lines)
    return shown if len(shown) <= MAX_TEXT else f"{shown[:MAX_TEXT]}\n(cut off)"


def _or_damage(part: Callable[[Wiki], list[str]], wiki: Wiki) -> list[str]:
    """One damaged file must not hide the rest."""
    try:
        return part(wiki)
    except Exception as error:  # noqa: BLE001 - a session start always gets its text, whatever is in the files
        return [f"Damaged: {describe(error)}"]


def describe(error: Exception) -> str:
    """Return one line about an error. The kind says more than the text of one that nobody expected."""
    known = isinstance(error, (WikiError, OSError))
    return one_line(str(error) if known else f"{type(error).__name__}: {error}")[:500]


def broken_parts(vault: Vault) -> list[str]:
    """Return the parts every wiki has that are missing here or cannot be opened."""
    folders = [vault.raw, vault.wiki, vault.derived, vault.state, vault.guidance]
    files = [vault.charter, vault.index, vault.log, vault.sources_ledger, vault.pages_ledger]
    found = [path for path in folders if not (path.is_dir() and os.access(path, os.R_OK | os.X_OK))]
    found += [path for path in files if not (path.is_file() and os.access(path, os.R_OK))]
    found += [path for path in (vault.transactions, vault.queue) if path.exists() and not os.access(path, os.R_OK)]
    return [path.relative_to(vault.root).as_posix() for path in found]


def _broken(wiki: Wiki) -> list[str]:
    found = broken_parts(wiki.vault)
    return [f"Missing, or cannot be opened: {shorten(found)}. `llm-wiki doctor` says more."] if found else []


def _counts(wiki: Wiki) -> str:
    found = [wiki.schema.of_slug(slug) for slug in pages.files(wiki.vault)]
    counts = [f"{sum(kind is of for of in found)} {kind.type}" for kind in wiki.schema.kinds]
    odd = found.count(None)
    return f"{len(found)} pages ({', '.join(counts)}{f', {odd} with a name of no type' if odd else ''})"


def _waiting(wiki: Wiki) -> list[str]:
    added, waiting = sources.load(wiki.vault), record.waiting(wiki)
    return [f"Sources: {len(added)} added, {len(waiting)} without a page yet."]


def last_lint(wiki: Wiki) -> list[str]:
    passes = [result.get("ended") for result in state.read_results(wiki.vault)
              if result.get("kind") == "lint" and result.get("result") == "committed"]
    last = passes[-1] if passes else None
    return [f"Last lint pass: {last or 'none yet'}."]


def _queued(wiki: Wiki) -> list[str]:
    count = sum(1 for _ in wiki.vault.queue.glob("*.json"))
    lines = [f"Answers waiting to be filed: {count}. `/wiki-file-reviewed` goes through them."] if count else []
    try:
        if asked := questions.running(wiki.vault):
            lines.append(f"Questions from the project being answered: {', '.join(asked)}.")
    except RefusedError as error:  # what waits is known all the same
        lines.append(f"Questions from the project: {one_line(str(error))}.")
    return lines


def _baseline(wiki: Wiki) -> list[str]:
    signoff.baseline_declared(wiki.vault)  # refuses a damaged record, also where the settings ask for none
    return ["Baseline: not declared yet, so no answers can be filed."] if signoff.filing_refusal(wiki) else []


def _checkpoint(wiki: Wiki) -> list[str]:
    if not signoff.checkpoint_due(wiki):
        return []
    count, _ = signoff.ingests_since_checkpoint(wiki.vault)
    return [(f"Checkpoint due: {count} sources were ingested since a person last looked whether the pages give away "
            "the focus question. `llm-wiki checkpoint --affirmed yes`, or `no`.")]


def _open_work(wiki: Wiki) -> list[str]:
    lines = []
    batch, runs = record.look(wiki.vault)
    if runs:
        lines.append("A batch is running: `llm-wiki batch status`.")
    elif batch and not BATCH.is_end(batch.state):
        lines.append("A batch was cut off. The next `llm-wiki batch run` cleans up and goes on.")
    if current := state.holder(wiki.vault):
        lines.append(f"In progress: {current}.")
    if tx.unfinished(wiki.vault):
        lines.append("A write is not finished: it is still running, or it was cut off. If it was cut off, the next "
                     "command that writes undoes it.")
    return lines


def _open_operation(wiki: Wiki) -> list[str]:
    lines = []
    if current := state.holder(wiki.vault):
        operation = state.load_operation(wiki.vault, current.id)
        meaning = OPERATION.states[ops.state_of(wiki.vault, operation)].meaning
        lines.append(f"  That operation: {meaning}; last change {_ago(wiki.vault.staging(current.id))}.")
        lines += [f"  {line}." for line in read_signs(wiki.vault.signs(current.id))]
    return lines


def _ago(folder: Path) -> str:
    """Return how long ago something in a folder changed."""
    last = max(path.lstat().st_mtime for path in (folder, *folder.rglob("*")))
    minutes = max(0, int(time.time() - last) // 60)
    return "less than a minute ago" if not minutes else (
        f"{minutes} minute{'s' * (minutes != 1)} ago" if minutes < 120 else f"{minutes // 60} hours ago")


def _changed_pages(wiki: Wiki) -> list[str]:
    return [f"{what}: {shorten(names)}." for what, names in page_differences(wiki.vault)]


def _changed_sources(wiki: Wiki) -> list[str]:
    return [f"{what}: {shorten(names)}." for what, names in raw_differences(wiki.vault, full=False)]


def shorten(names: list[str]) -> str:
    more = f" and {len(names) - SHOWN} more" if len(names) > SHOWN else ""
    return ", ".join(one_line(name)[:200] for name in names[:SHOWN]) + more


def page_differences(vault: Vault) -> list[tuple[str, list[str]]]:
    """Compare the pages with what the tool last wrote."""
    ledger, files = state.load_pages_ledger(vault), pages.files(vault)
    changed = [slug for slug in ledger if slug in files and _hash(files[slug]) not in {ledger[slug], None}]
    odd = [path.relative_to(vault.root).as_posix() for path in pages.misplaced(vault)]
    return _present([
        ("Pages changed outside the tool", changed),
        ("Pages deleted outside the tool", [slug for slug in ledger if slug not in files]),
        ("Pages the tool did not write", [slug for slug in files if slug not in ledger]),
        ("Files in wiki/ that are no page", odd),
    ])


def raw_differences(vault: Vault, *, full: bool) -> list[tuple[str, list[str]]]:
    """Compare raw/ with the ledger: sizes only, or every byte. A clone of the project has no PDFs, which is fine."""
    changed, missing = [], []
    rows = sources.load(vault)
    for source in rows:
        path = vault.root / source.path
        if not path.is_file():
            missing.append(source.path)
        elif path.stat().st_size != (source.size or path.stat().st_size) or (full and _hash(path) != source.sha256):
            changed.append(source.path)
    known = {source.path for source in rows}
    here = (path.relative_to(vault.root) for path in vault.raw.rglob("*") if path.is_file())
    # raw/assets is where Obsidian puts pictures.
    new = [path.as_posix() for path in here if path.as_posix() not in known and path.parts[1] != "assets"
           and not any(part.startswith(".") for part in path.parts)]
    return _present([("Sources changed since they were added", changed), (MISSING, missing), (NEW, new)])


def _hash(path: Path) -> str | None:
    data = state.read_bytes(path)
    return None if data is None else state.sha256(data)


def _present(found: list[tuple[str, list[str]]]) -> list[tuple[str, list[str]]]:
    return [(what, sorted(names)) for what, names in found if names]


def for_session(open_wiki: Callable[[], Wiki]) -> str:
    """Return the text for a session start. A wiki that cannot be opened is said, not hidden."""
    try:
        return text(open_wiki())
    except Exception as error:  # noqa: BLE001 - see _or_damage
        return f"This wiki cannot be opened, so do not write in it: {describe(error)}"
