"""Adding sources: an unchanged copy in raw/, and a row in the ledger that says what it is and where it came from."""

from __future__ import annotations

import contextlib
import json
import os
import re
import unicodedata
import urllib.parse
from collections.abc import Iterable
from dataclasses import asdict, dataclass, fields
from pathlib import Path, PurePosixPath

from llm_wiki import clock, custody, readers, state, tx
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.paths import Vault
from llm_wiki.readers import Origin, web
from llm_wiki.state import Wiki
from llm_wiki.tx import Change

MAX_BYTES = 200_000_000
MAX_NAME = 120  # bytes, so there is room for a number behind it
# Agents read files with these names as instructions, and a source must never be one.
_INSTRUCTIONS = re.compile(r"(claude|agents)([._-].*)?", re.IGNORECASE)
# In a web address, what stands behind the last dot can also be a part of the name: /pdf/2401.01234
_FILE_ENDING = re.compile(r"\.(pdf|x?html?|shtml|md|markdown|txt|text|php\d?|aspx?|jsp|cgi)$", re.IGNORECASE)
_DIFFERENT = "If a person looked at both and wants this one too, add it again with --different"
_MEDIA_TYPES = {
    "application/pdf": ".pdf",
    "text/html": ".html", "application/xhtml+xml": ".html",
    "text/plain": ".txt", "text/markdown": ".md", "text/x-markdown": ".md",
}


@dataclass(frozen=True)
class Source:
    """One row of the ledger."""

    id: str
    path: str  # from the vault
    kind: str
    title: str
    # A web address; a path from the vault to a file of the same project; or only the name of any other file, because
    # the ledger is in git and the folders on somebody's computer are nobody's business.
    origin: str
    added: str
    sha256: str
    # Without these two, `adopt` took the row from the records of an older wiki.
    size: int | None = None
    text_sha256: str | None = None
    page_count: int | None = None
    charset: str | None = None
    replaces: str | None = None  # the id of the earlier copy from the same origin
    page: str | None = None  # the source page made from it

    def __str__(self) -> str:
        return f"{self.path} (added {self.added[:10]}" + (f", page [[{self.page}]])" if self.page else ", no page yet)")


@dataclass(frozen=True)
class Added:
    source: Source
    warnings: list[str]
    replaced: Source | None


@dataclass(frozen=True)
class _Found:
    data: bytes
    kind: str
    name: str
    origin: str
    details: Origin
    inside: str | None = None  # its path, if it is in raw/ already


def load(vault: Vault) -> list[Source]:
    return parse(vault, state.read_bytes(vault.sources_ledger))


def parse(vault: Vault, data: bytes | None) -> list[Source]:
    if data is None:
        return []
    rows = state.parse_object(vault.sources_ledger, data).get("sources")
    if not isinstance(rows, list):
        raise WikiError(f"{vault.sources_ledger} is damaged: it has no list of sources")
    try:
        sources = [Source(**row) for row in rows]
    except TypeError as error:
        raise WikiError(f"{vault.sources_ledger} is damaged: {error}") from error
    text = {"id", "path", "kind", "title", "origin", "added", "sha256"}
    for source in sources:
        for field in fields(source):
            value = getattr(source, field.name)
            wanted = (str,) if field.name in text else (int, type(None)) if field.name == "size" else (
                str, int, type(None))
            if not isinstance(value, wanted):
                raise WikiError(f"{vault.sources_ledger} is damaged: {field.name} of {source.id!r} is {value!r}")
        _check_raw_path(vault, source)
    try:
        dump(sources)
    except UnicodeEncodeError as error:
        raise WikiError(f"{vault.sources_ledger} is damaged: it holds half a letter: {error}") from error
    return sources


def _check_raw_path(vault: Vault, source: Source) -> None:
    raw = source.path
    posix = PurePosixPath(raw)
    if ("\0" in raw or "\\" in raw or raw.startswith("/") or posix.is_absolute()
            or len(posix.parts) < 2 or posix.parts[0] != "raw" or ".." in posix.parts):
        raise WikiError(f"{vault.sources_ledger} is damaged: path of {source.id!r} must stay under raw/ (got {raw!r})")


def dump(sources: Iterable[Source]) -> bytes:
    rows = [{key: value for key, value in asdict(source).items() if value is not None} for source in sources]
    return (json.dumps({"sources": rows}, indent=1, ensure_ascii=False) + "\n").encode()


def add(wiki: Wiki, item: str, *, different: bool = False) -> Added:
    """Copy one file or web page into raw/. `different` means: a person says it is not the source it looks like."""
    vault = wiki.vault
    found = _fetch(wiki, item) if web.is_url(item) else _open(vault, item)
    digest = state.sha256(found.data)
    _refuse_copy(load(vault), found, digest)  # before the slow part, and again below when nobody else can write
    document = readers.read(found.kind, found.data, found.details)
    text_digest = state.sha256(document.text.encode("utf-8", "surrogatepass"))
    with tx.writing(vault) as writer:
        ledger = state.read_bytes(vault.sources_ledger)
        sources = parse(vault, ledger)
        _refuse_copy(sources, found, digest)
        earlier = _earlier(sources, found.origin)
        if not different:
            _refuse_same_text(sources, text_digest, earlier)
            if earlier is None:
                _refuse_same_title(sources, document.title)
        source = Source(
            id=digest[:12],
            path=found.inside or _free_path(vault, found, sources),
            kind=found.kind,
            title=document.title,
            origin=found.origin,
            added=clock.stamp(wiki.now()),
            size=len(found.data),
            sha256=digest,
            text_sha256=text_digest,
            page_count=document.page_count,
            charset=found.details.charset,
            replaces=earlier.id if earlier else None,
        )
        changes = {} if found.inside else {vault.root / source.path: Change(None, found.data)}
        writer.apply({**changes, vault.sources_ledger: Change(ledger, dump([*sources, source]))},
                     custody.step("source", source.path, "added", wiki.now(), source=source.id, origin=source.origin))
    return Added(source, document.warnings, earlier)


def _fetch(wiki: Wiki, url: str) -> _Found:
    fetched = web.fetch(url)
    address = web.clean_url(fetched.url)
    parts = urllib.parse.urlsplit(address)
    name = Path(urllib.parse.unquote(parts.path)).name
    suffix = ".pdf" if fetched.data.startswith(b"%PDF-") else _MEDIA_TYPES.get(fetched.media_type)
    if suffix is None:
        raise RefusedError(f"{url} is {fetched.media_type}; sources are PDF, HTML, Markdown or text")
    if suffix == ".txt" and Path(name).suffix.lower() in {".md", ".markdown"}:
        suffix = ".md"
    kind = readers.KINDS[suffix]
    stem = _FILE_ENDING.sub("", name)
    if kind == readers.WEB:
        stem = "-".join(part for part in (parts.hostname, stem) if part)
    name = f"{stem or parts.hostname}{suffix}"
    return _Found(fetched.data, kind, name, address,
                  Origin(name, address, fetched.charset, wiki.now().year))


def _open(vault: Vault, item: str) -> _Found:
    path = Path(item)
    if not os.path.lexists(path):
        with contextlib.suppress(RuntimeError):  # no user of that name
            path = path.expanduser()
    try:
        real = path.resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise RefusedError(f"cannot open {item}: {getattr(error, 'strerror', None) or error}") from None
    if not real.is_file():
        raise RefusedError(f"{item} is not a file; add the files in a folder one by one")
    kind = readers.kind_of(path.name)
    if real.stat().st_size > MAX_BYTES:
        raise RefusedError(f"{item} is larger than {MAX_BYTES // 1_000_000} MB")
    try:
        str(real).encode()
        path.name.encode()
    except UnicodeEncodeError:
        raise RefusedError(f"{item} has a name, or is in a folder with a name, that is not UTF-8; rename it") from None
    root, raw = vault.root.resolve(), vault.raw.resolve()
    inside = None
    if real.is_relative_to(raw):
        inside = f"{vault.raw.name}/{real.relative_to(raw).as_posix()}"
        if harmless(inside) != inside:
            raise RefusedError(f"{inside} has a name that programs give a meaning; rename it and add it again")
    elif real.is_relative_to(root):
        raise RefusedError(f"{item} is a file of the wiki itself, and those are never sources")
    project = next((folder for folder in (root, *root.parents) if (folder / ".git").exists()), None)
    origin = path.name
    if inside is None and project and real.is_relative_to(project):
        origin = Path(os.path.relpath(real, root)).as_posix()
    return _Found(real.read_bytes(), kind, path.name, origin, Origin(path.name), inside)


def _refuse_copy(sources: list[Source], found: _Found, digest: str) -> None:
    same = [source for source in sources if source.sha256 == digest]
    if same:
        raise RefusedError(f"{found.name} is in the wiki already, byte for byte: {_list(same)}")
    if any(source.path == found.inside for source in sources):
        raise RefusedError(f"{found.inside} is not the file that was added under this name. Sources never change: put "
                           "the old file back, and add the new one from outside raw/")
    for source in sources:
        if found.inside and _same_file(source.path) == _same_file(found.inside):
            raise RefusedError(f"{found.inside} and {source.path} are one file on some systems; rename it and add it "
                               "again")


def _earlier(sources: list[Source], origin: str) -> Source | None:
    """Return the last copy from the same place. A bare file name is no place: many papers are called paper.pdf."""
    return next((source for source in reversed(sources) if "/" in origin and source.origin == origin), None)


def _refuse_same_text(sources: list[Source], text_digest: str, earlier: Source | None) -> None:
    same = [source for source in sources if source.text_sha256 == text_digest]
    if same:
        raise RefusedError(f"nothing new: its text is the same as when it was added, {earlier}" if earlier in same else
                           f"its text is in the wiki already, word for word: {_list(same)}. {_DIFFERENT}")


def _refuse_same_title(sources: list[Source], title: str) -> None:
    wanted = normal_title(title)
    same = [source for source in sources if wanted and normal_title(source.title) == wanted]
    if same:
        raise RefusedError(f"it has the same title, {title!r}, as {_list(same)}. {_DIFFERENT}")


def _list(sources: list[Source]) -> str:
    return "; ".join(map(str, sources))


def normal_title(title: str) -> str:
    """Return the letters and digits of a title, in any script, so spelling details do not matter."""
    text = unicodedata.normalize("NFKC", title).casefold()
    return " ".join("".join(char if unicodedata.category(char)[0] in "LMN" else " " for char in text).split())


def harmless(path: str) -> str:
    """Return a path in raw/ that no program gives a meaning. For most paths that is the path itself."""
    *folders, name = [part.lstrip(".") or "source" for part in path.split("/")]
    return "/".join([*folders, f"source-{name}" if _INSTRUCTIONS.fullmatch(name) else name])


def _free_path(vault: Vault, found: _Found, sources: list[Source]) -> str:
    """Return a path no source has, on the disk or in the ledger: a clone of the project lacks the PDFs."""
    folder = vault.raw / "web" if found.kind == readers.WEB else vault.raw
    suffix = Path(found.name).suffix.lower()
    stem = unicodedata.normalize("NFC", Path(found.name).stem)
    stem = "".join(char if char in "_.-" or unicodedata.category(char)[0] in "LMN" else " " for char in stem)
    stem = "-".join(stem.split()).strip("-.") or "source"
    stem = stem.encode()[:MAX_NAME].decode("utf-8", "ignore")
    if _INSTRUCTIONS.fullmatch(stem):
        stem = f"source-{stem}"
    # On some systems A.md and a.md are the same file.
    taken = {_same_file(source.path) for source in sources}
    taken |= {_same_file(path.relative_to(vault.root).as_posix()) for path in folder.glob("*")}
    path, number = folder / f"{stem}{suffix}", 2
    while _same_file(path.relative_to(vault.root).as_posix()) in taken:
        path, number = folder / f"{stem}-{number}{suffix}", number + 1
    return path.relative_to(vault.root).as_posix()


def _same_file(path: str) -> str:
    return unicodedata.normalize("NFC", path.casefold())
