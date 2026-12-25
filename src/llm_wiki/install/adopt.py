"""`llm-wiki adopt`: take the pages of an older wiki over into a new one. The older wiki is only read.

Only pages that pass the checks of this tool come in, because everything here relies on them. Nobody verified them
again: that is why the guard asks a person first.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from llm_wiki import clock, custody, index, log, pages, readers, sources, state, status, tx, validate
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.pages import Page
from llm_wiki.paths import Vault
from llm_wiki.schema import SOURCE
from llm_wiki.sources import Source
from llm_wiki.state import Wiki
from llm_wiki.tx import Change, Changes

MANIFEST = "ingest-manifest.json"
BOOTSTRAP = "bootstrap.md"
_LEFT_OUT = "links to [[{}]], which is left out itself"
_TITLE = re.compile(r"^# +(\S.*)$", re.MULTILINE)
_DECLARED = re.compile(r"^declared:[ \t]*[\"']?([^\"'#\r\n]*)", re.MULTILINE)
_AFFIRMED = re.compile(r"^\d+\.[ \t]+\*\*(.+?)\*\*", re.MULTILINE | re.DOTALL)


@dataclass(frozen=True)
class Older(Vault):
    """An older wiki. A copy of only its folder with the pages counts as one, too."""

    folder: Path  # with the pages

    @property
    def wiki(self) -> Path:
        return self.folder


@dataclass
class Found:
    """What an older wiki holds, sorted into what comes in and what does not."""

    vault: Older
    pages: dict[str, Page] = field(default_factory=dict)
    data: dict[str, bytes] = field(default_factory=dict)  # of every page, as it was when it was checked
    refused: dict[str, list[str]] = field(default_factory=dict)  # page -> what is wrong with it
    rows: list[Source] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)  # entries of the manifest that make no row, and why
    files: dict[str, Path] = field(default_factory=dict)  # where the row says it is in raw/ -> the file
    others: list[str] = field(default_factory=list)  # files that nothing here says anything about
    log: bytes | None = None
    baseline: dict[str, Any] | None = None
    unread: str = ""  # why there is no baseline, if there should be one

    def __str__(self) -> str:
        lines = [f"From {self.vault.root}:", f"  {len(self.pages)} pages, {len(self.refused)} left out"]
        for slug, problems in sorted(self.refused.items()):
            lines += [f"    {log.one_line(slug)}", *(f"      {log.one_line(problem)}" for problem in problems)]
        gone = [row.path for row in self.rows if row.path not in self.files]
        lines.append(f"  {len(self.rows)} sources; the files of {len(self.files)} are there")
        if gone:
            lines.append(f"    {len(gone)} files are missing. To read them again, put them there yourself: "
                         f"{status.shorten(gone)}")
        lines += [f"    left out: {what}" for what in self.skipped]
        if self.others:
            lines.append(f"  {len(self.others)} other files are in no record, so they stay behind: "
                         f"{status.shorten(self.others)}")
        lines.append("  its log, with every entry" if self.log is not None else "  no log")
        if self.baseline:
            lines.append(f"  the sources were signed off on {self.baseline['declared'][:10]}")
        elif self.unread:
            lines.append(f"  the sources count as not signed off: {self.unread}")
        return "\n".join(lines)


def look(wiki: Wiki, folder: Path) -> Found:
    """Read the older wiki and sort it. Changes nothing."""
    _refuse_used(wiki.vault)
    with contextlib.suppress(RuntimeError):  # no user of that name
        folder = folder.expanduser()
    folder = folder.resolve()
    if folder.is_relative_to(wiki.vault.root):
        raise RefusedError(f"{folder} is this wiki itself, or a part of it")
    older = _find(folder)
    if older.config.is_file() or older.sources_ledger.is_file():
        raise RefusedError(f"{older.root} is a wiki of llm-wiki already. Copy its whole folder into the project "
                           "instead, go there and run `llm-wiki upgrade --with-project`")
    found = Found(older)
    _pages(wiki, found)
    _sources(wiki, found)
    _others(found)
    found.log = state.read_bytes(found.vault.log)
    if found.log is not None:
        try:
            found.log.decode("utf-8")
        except UnicodeDecodeError as error:
            raise RefusedError(f"{found.vault.log} is not UTF-8 text") from error
    _baseline(wiki, found)
    if not found.pages:
        raise RefusedError(f"no page of {older.root} can be taken over\n{found}")
    return found


def _find(folder: Path) -> Older:
    """Return the older wiki. The folder may be the wiki's, or the one in it with the pages, or a copy of that one."""
    if (folder / "wiki").is_dir():
        return Older(folder, folder / "wiki")
    if folder.is_dir() and any(folder.glob("*-*.md")):
        return Older(folder.parent if folder.name == "wiki" else folder, folder)
    raise RefusedError(f"{folder} is no older wiki: there are no pages in it, and no folder `wiki` with pages")


def _refuse_used(vault: Vault) -> None:
    if pages.files(vault) or sources.load(vault) or log.parse(state.read_log(vault)[1], "UTC"):
        raise RefusedError("this wiki is in use already, and only a new one can take over the pages of another")


def _pages(wiki: Wiki, found: Found) -> None:
    """Drop pages until those that are left pass together. Without one page, another may point to nothing."""
    raw = found.vault.root / "raw"  # is inside, if this is a copy of the folder with the pages only
    misplaced = [path for path in pages.misplaced(found.vault) if not path.is_relative_to(raw)]
    lost = {path.stem for path in misplaced}
    for path in misplaced:
        found.refused[path.relative_to(found.vault.wiki).as_posix()] = [
            "no page can have this name or be in this folder"]
    for slug, path in pages.files(found.vault).items():
        if path.is_symlink():
            found.refused[slug] = ["it is a link to another file"]
        else:
            found.data[slug] = path.read_bytes()
            found.pages[slug] = pages.decode(slug, found.data[slug])
    while problems := validate.check_set(found.pages, (), wiki.schema, wiki.config.timezone):
        for problem in problems:
            is_out = problem.target in found.refused or problem.target in lost
            why = _LEFT_OUT.format(problem.target) if is_out else problem.message
            found.refused.setdefault(problem.slug, []).append(why)
        found.pages = {slug: page for slug, page in found.pages.items() if slug not in found.refused}


def _sources(wiki: Wiki, found: Found) -> None:
    path = found.vault.state / MANIFEST
    data = state.read_bytes(path)
    if data is None:
        return
    try:
        entries = json.loads(data)
    except (ValueError, RecursionError) as error:
        raise RefusedError(f"{path} is damaged: {error}") from error
    if not isinstance(entries, list):
        raise RefusedError(f"{path} is damaged: it holds no list")
    rows = []
    for number, entry in enumerate(entries, 1):
        given = entry.get("path") if isinstance(entry, dict) else None
        try:
            rows.append(_row(wiki, found, _texts(entry)))
        except (ValueError, WikiError, OSError) as error:
            found.skipped.append(log.one_line(f"{given if isinstance(given, str) else f'entry {number}'}: {error}"))
    seen: set[str] = set()
    # Of two entries for one file, the better one comes in: with the file, and with a page.
    for row, file in sorted(rows, key=lambda each: (each[1] is None, each[0].page is None)):
        if {row.id, row.path.casefold()} & seen:
            found.skipped.append(log.one_line(f"{row.path}: the same file is there twice"))
            continue
        seen |= {row.id, row.path.casefold()}
        found.rows.append(row)
        if file:
            found.files[row.path] = file


def _others(found: Found) -> None:
    """Name the files that stay behind, because a person may delete the older wiki after this."""
    older, known = found.vault, {*found.files.values()}
    folders = {older.root / "raw", older.wiki}
    paths = {path for folder in folders if folder.is_dir() for path in folder.rglob("*") if path.is_file()}
    for path in sorted(paths - known):
        name = path.relative_to(older.root)
        is_page = path.suffix == ".md" and not path.is_relative_to(older.root / "raw")
        if not is_page and not any(part.startswith(".") for part in name.parts):
            found.others.append(name.as_posix())


def _texts(entry: object) -> dict[str, str]:
    """Return the texts of one entry of the manifest."""
    given = {key: value for key, value in entry.items() if isinstance(value, str)} if isinstance(entry, dict) else {}
    if gone := [name for name in ("path", "sha256") if name not in given]:
        raise ValueError(f"it does not say its {' and '.join(gone)}")
    if any(unicodedata.category(char) in {"Cc", "Cs"} for char in given["path"]):
        raise ValueError("its name holds signs that cannot be written")
    return {key: value.encode("utf-8", "replace").decode() for key, value in given.items()}


def _row(wiki: Wiki, found: Found, entry: dict[str, str]) -> tuple[Source, Path | None]:
    """Return the row for one entry, and the file of the source if it is there."""
    path, digest = PurePosixPath(entry["path"]), entry["sha256"].lower()
    if entry.get("status") != "ingested":
        raise ValueError(f"the older wiki did not take it ({entry.get('status')})")
    if len(path.parts) < 2 or path.parts[0] != "raw" or ".." in path.parts:
        raise ValueError("it is not in raw/")
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("what it gives as sha256 is none")
    slug = entry.get("source_slug", "")
    page = found.pages.get(slug) if slug.startswith(f"{SOURCE}-") else None
    heading = _TITLE.search(page.body) if page else None
    title = (heading and heading[1]) or entry.get("title_normalized") or path.stem
    when = next((stamp for stamp in (page and page.front.get("created"), entry.get("last_attempt")) if stamp), None)
    file = found.vault.root / path
    if file.is_symlink():
        raise ValueError("it is a link to another file")
    is_there = file.is_file()
    if is_there and _digest(file) != digest:
        raise ValueError("the file is another one than the page was made from")
    # The older wiki did not write down where a file came from.
    row = Source(id=digest[:12], path=sources.harmless(str(path)), kind=readers.kind_of(path.name),
                 title=log.one_line(str(title)), origin=path.name,
                 added=clock.stamp(clock.parse(when, wiki.config.timezone) if when else wiki.now()),
                 size=file.stat().st_size if is_there else None, sha256=digest, page=slug if page else None)
    return row, file if is_there else None


def _digest(file: Path) -> str:
    return state.sha256(file.read_bytes())


def _baseline(wiki: Wiki, found: Found) -> None:
    data = state.read_bytes(found.vault.state / BOOTSTRAP)
    if data is None:
        return
    text = data.decode("utf-8", "replace")
    match = _DECLARED.search(text)
    try:
        declared = clock.parse(match[1].strip() if match else None, wiki.config.timezone)
    except ValueError:
        found.unread = f"no date can be read behind `declared:` in {BOOTSTRAP}"
        return
    rows = [row for row in found.rows if row.page and clock.parse(
        found.pages[row.page].front["created"], wiki.config.timezone) <= declared]
    found.baseline = {
        "declared": clock.stamp(declared), "affirmed": [log.one_line(what) for what in _AFFIRMED.findall(text)],
        "sources": [{"id": row.id, "title": row.title, "page": row.page} for row in rows]}


def take(wiki: Wiki, found: Found) -> None:
    """Write what was found: the files of the sources first, then everything else at once."""
    vault = wiki.vault
    copied: list[Path] = []
    half = vault.raw / ".adopting"  # so that a file in raw/ is whole, also after a kill
    with tx.writing(vault) as writer:
        _refuse_used(vault)
        for name in found.files:
            if link := tx.link_on_the_way(vault, vault.root / name):
                raise RefusedError(f"{link} is a link to another folder; nothing was changed")
        half.unlink(missing_ok=True)
        try:
            for row in found.rows:
                if row.path in found.files:
                    _copy(found.files[row.path], vault.root / row.path, row.sha256, half, copied)
            writer.apply(_changes(wiki, found), custody.step(
                "adopt", f"{len(found.pages)} pages, {len(found.rows)} sources", "taken over", wiki.now(),
                files={row.path: (None, row.sha256) for row in found.rows if row.path in found.files}))
        except BaseException:
            if not sources.load(vault):  # else it was all written, and a stop came right behind that
                for path in [half, *copied]:
                    path.unlink(missing_ok=True)
            raise


def _copy(file: Path, target: Path, digest: str, half: Path, copied: list[Path]) -> None:
    if os.path.lexists(target):
        if not target.is_symlink() and target.is_file() and _digest(target) == digest:
            return  # from an adoption that was cut off
        raise RefusedError(f"{target} is there already; nothing was changed")
    data = file.read_bytes()
    if state.sha256(data) != digest:
        raise RefusedError(f"{file} was changed just now; nothing was changed here")
    state.write_new(half, data)
    target.parent.mkdir(parents=True, exist_ok=True)
    copied.append(target)
    half.replace(target)


def _changes(wiki: Wiki, found: Found) -> Changes:
    vault = wiki.vault
    changes: Changes = {vault.page(slug): Change(None, found.data[slug])
                        for slug in sorted(found.pages)}
    ledger = {path.stem: state.sha256(change.after or b"") for path, change in changes.items()}
    live = {path: state.read_bytes(path) for path in (vault.index, vault.log, vault.sources_ledger, vault.pages_ledger)}
    entry = log.Entry("adopt", f"{len(found.pages)} pages, {len(found.rows)} sources",
                      [f"Left out: {', '.join(sorted(found.refused))}"] if found.refused else [])
    before = (live[vault.log] or b"").decode("utf-8")
    if found.log is not None:
        mine = before.removeprefix(log.TITLE).strip()  # a note that somebody wrote there already
        before = found.log.decode("utf-8") + (f"\n{mine}\n" if mine else "")
    after = {
        vault.index: index.render(found.pages, wiki.schema).encode(),
        vault.log: log.append(before, entry, wiki.now()).encode(),
        vault.sources_ledger: sources.dump(found.rows),
        vault.pages_ledger: state.dump_json(ledger),
    }
    changes |= {path: Change(live[path], data) for path, data in after.items()}
    if found.baseline:
        changes[vault.baseline] = Change(None, state.dump_json(found.baseline))
    return changes
