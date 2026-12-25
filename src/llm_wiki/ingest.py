"""Starting an ingest: find the source, read it, and lay out everything the author and the verifiers work from."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from llm_wiki import ops, pages, readers, rules, sources, state
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.paths import Vault
from llm_wiki.readers import Origin
from llm_wiki.sources import Source
from llm_wiki.state import Operation, Wiki

SOURCE_TEXT = "source.txt"
FIGURES = "figures"
FIGURE_SECONDS = 120
FIGURE_DPI = 200


@dataclass(frozen=True)
class Begun:
    operation: Operation
    source: Source
    warnings: list[str]
    key_hint: str
    text_size: int


@dataclass(frozen=True)
class _Ready:
    source: Source
    data: bytes
    older: str | None
    newer: str | None


def look(wiki: Wiki, item: str) -> _Ready:
    """Return what an ingest of this source starts from. Refuse if it cannot begin."""
    vault = wiki.vault
    rows = sources.load(vault)
    source = _find(vault, rows, item)
    live = pages.files(vault)
    if source.page in live:
        raise RefusedError(f"{source.path} has a page already: [[{source.page}]]")
    if current := state.holder(vault):  # before the slow part; ops.begin makes sure
        raise RefusedError(f"the wiki is busy: {current}")
    older, newer = _older_page(rows, source, live), _newer_page(rows, source, live)
    if older and (why := rules.unusable(older, live[older])):
        raise RefusedError(f"[[{older}]], the page of the older version, {why}. The tool has to mark it, so a person "
                           "repairs it first")
    return _Ready(source, content(vault, source), older, newer)


def begin(wiki: Wiki, item: str) -> Begun:
    """Open an ingest of one source from the ledger, named by its path or its id."""
    ready = look(wiki, item)
    source = ready.source
    document = readers.read(source.kind, ready.data, Origin(
        Path(source.path).name, source.origin if "://" in source.origin else None, source.charset,
        int(source.added[:4])))
    operation = ops.begin(
        wiki, "ingest", source.title, source=source.id, supersedes=ready.older, newer=ready.newer,
        files={
            SOURCE_TEXT: document.text.encode("utf-8", "replace"),
            f"staging/{rules.DISPOSITIONS}": _no_choices(),
        })
    return Begun(operation, source, document.warnings, document.key_hint, len(document.text))


def _no_choices() -> bytes:
    return (json.dumps({rules.UPDATE: {}, rules.TRACE: {}, rules.SKIP: {}}, indent=1) + "\n").encode()


def content(vault: Vault, source: Source) -> bytes:
    """Return the bytes of a source, if they are still what was added."""
    data = state.read_bytes(vault.root / source.path)
    if data is None:
        raise RefusedError(f"raw: missing. {source.path} is not on this computer; get it from where it came from, "
                           f"{source.origin}, or from somebody who has it")
    if state.sha256(data) != source.sha256:
        raise RefusedError(f"{source.path} has changed since it was added, so it is not the source the ledger names")
    return data


def _find(vault: Vault, rows: Sequence[Source], item: str) -> Source:
    here = Path(os.path.abspath(Path(item).expanduser()))  # noqa: PTH100 - a link in raw/ is not followed
    wanted = {item, item.removeprefix("./"), f"raw/{item}"}
    if here.is_relative_to(vault.root):
        wanted.add(here.relative_to(vault.root).as_posix())
    found = [row for row in rows if row.id == item or row.path in wanted]
    if len(found) != 1:
        raise RefusedError(f"{item} is not in the wiki as a source. Add it with `llm-wiki add`, and name it as that "
                           "command shows it")
    return found[0]


def _older_page(rows: Sequence[Source], source: Source, live: Mapping[str, Path]) -> str | None:
    """Return the page of the version before this one. If that one never got a page, look further back."""
    by_id = {row.id: row for row in rows}
    seen = {source.id}
    row = by_id.get(source.replaces or "")
    while row and row.id not in seen:
        if row.page and row.page in live:
            return row.page
        seen.add(row.id)
        row = by_id.get(row.replaces or "")
    return None


def _newer_page(rows: Sequence[Source], source: Source, live: Mapping[str, Path]) -> str | None:
    """Return the page of a later version, if somebody ingested that one first."""
    later, found = {source.id}, None
    for row in rows:  # in the order they were added
        if row.replaces in later:
            later.add(row.id)
            found = row.page if row.page in live else found
    return found


def figure(wiki: Wiki, op_id: str, page: int) -> Path:
    """Draw one page of the PDF, for the tables and figures its text does not show."""
    vault = wiki.vault
    operation = state.load_operation(vault, op_id)
    source = next((row for row in sources.load(vault) if row.id == operation.source), None)
    if source is None or source.kind != readers.PDF:
        raise RefusedError("only an ingest of a PDF has pages to draw")
    if not 1 <= page <= (source.page_count or 1):
        raise RefusedError(f"{source.path} has {source.page_count} pages, so there is no page {page}")
    content(vault, source)
    folder = vault.staging(op_id).parent / FIGURES
    folder.mkdir(exist_ok=True)
    before = set(folder.iterdir())
    result = readers.run_tool(["lit", "screenshot", str(vault.root / source.path), "--target-pages", str(page), "--dpi",
                               str(FIGURE_DPI), "--quiet", "-o", str(folder)], FIGURE_SECONDS)
    made = sorted(set(folder.iterdir()) - before) or sorted(folder.glob(f"*_{page}.png"))
    if result.returncode or not made:
        raise WikiError(f"lit could not draw page {page}: "
                        f"{readers.last_line((result.stderr + result.stdout).decode('utf-8', 'replace'))}")
    return made[0]
