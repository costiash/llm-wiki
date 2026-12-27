"""`llm-wiki history`: how a page came to be, and what was done in the wiki, read off the chain of custody."""

from __future__ import annotations

import itertools
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from llm_wiki import custody, pages, sources, state, tx, verdict
from llm_wiki.errors import RefusedError
from llm_wiki.log import one_line
from llm_wiki.ops import VALIDATE
from llm_wiki.state import Wiki

OUTSIDE = "somebody changed it, and not with the tool"
_HALF = ("! a write is not finished right now. If nothing runs, it was cut off, and `llm-wiki recover` undoes it; "
         "until then half of a step can be here")
_NOT_IN_GIT = re.compile(r"raw/.*\.(?:pdf|png|jpe?g|gif|webp)", re.DOTALL | re.IGNORECASE)  # as in .gitignore
_SHORT = 300  # letters of what sent drafts back; the history of the operation has all of it
_DID = {"created": "written", "updated": "changed", "traced": "got a line under ## Traces", "edited": "a link or a "
        "field was put right", "deleted": "deleted"}


@dataclass(frozen=True)
class _About:
    """What a history is about: a page, a source, or the source of a page."""

    title: str
    files: list[str]
    source: str | None

    @property
    def slug(self) -> str:
        return self.files[0].rpartition("/")[2].removesuffix(".md")

    def is_in(self, done: Mapping[str, Any]) -> bool:
        files = custody.changed(done)
        if not files and any(self.slug in _list(done.get(name)) for name in _DID):
            return True  # an older version wrote only the names down
        return (self.source is not None and done.get("source") == self.source) or any(
            name in files for name in self.files)


def latest(wiki: Wiki, count: int) -> list[str]:
    """Return one line for each of the last steps, and say whether the history holds together."""
    steps = state.read_results(wiki.vault)
    lines = [f"{_when(done)}  {_what(done)}  ({_text(done.get('id'))})" for done in steps[-count:]]
    if len(steps) > len(lines):
        lines.insert(0, f"{len(steps) - len(lines)} earlier steps; `--last {len(steps)}` shows them too")
    return _clean([*(lines or ["nothing was done in this wiki yet"]), *_gaps(wiki)])


def of(wiki: Wiki, name: str) -> list[str]:
    """Return the story of a page or a source, or everything about one step."""
    steps = state.read_results(wiki.vault)
    if mine := [done for done in steps if done.get("id") == name]:
        return _clean(line for done in mine for line in _whole(done))
    about = _find(wiki, name, steps)
    mine = [done for done in steps if about.is_in(done)]
    if not mine:
        raise RefusedError(f"nothing is written down about {one_line(name)}: it is older than the history of this "
                           "wiki, or the tool did not write it")
    return _clean([about.title, *_story(wiki, about, mine), *_gaps(wiki)])


def _clean(lines: Iterable[str]) -> list[str]:
    """Take out what a terminal obeys: a clone can bring any history along."""
    return [line[:len(line) - len(line.lstrip(" "))] + one_line(line) for line in lines]


def _gaps(wiki: Wiki) -> list[str]:
    found = gaps(wiki)
    return [_HALF] if found is None else [f"! {gap}" for gap in found]


def gaps(wiki: Wiki) -> list[str] | None:
    """Return where the history does not hold together, or None while half of a step is there."""
    found = list[str]()
    for _ in range(2):  # a step that is written while this looks can seem to be a gap, but only once
        if tx.unfinished(wiki.vault):
            return None
        found = list(custody.gaps(wiki.vault))
        if not found:
            break
    return found


def _find(wiki: Wiki, name: str, steps: Sequence[Mapping[str, Any]]) -> _About:
    slug = name.rpartition("/")[2].removesuffix(".md")
    rows = sources.load(wiki.vault)
    row = next((row for row in rows if name in {row.id, row.path} or row.page == slug), None)
    if row and row.page != slug:
        return _About(f"The source {row.path}: {one_line(row.title)}", [row.path], row.id)
    path = wiki.vault.page(slug).relative_to(wiki.vault.root).as_posix()
    if slug not in pages.files(wiki.vault) and not any(path in custody.changed(done) for done in steps):
        raise RefusedError(f"{one_line(name)} is no page, no source and no step of this wiki. `llm-wiki history` shows "
                           "the last steps with their ids")
    return _About(f"The page {slug}" + (f", about the source {row.path}" if row else ""),
                  [path, *([row.path] if row else [])], row.id if row else None)


def _story(wiki: Wiki, about: _About, steps: Sequence[Mapping[str, Any]]) -> Iterator[str]:
    left: dict[str, str | None] = {}
    seen: set[tuple[str, str | None]] = set()
    for done in steps:
        for name, (before, after) in custody.changed(done).items():
            if name not in about.files:
                continue
            if name in left and left[name] != before:
                yield ("  ! the next step goes on from an earlier version: two histories were brought together"
                       if (name, before) in seen else f"  ! before the next step: {OUTSIDE}")
            elif name not in left and before is not None:
                yield "  (it was there before this history began)"
            left[name] = after
            seen |= {(name, before), (name, after)}
        yield f"{_when(done)}  {_what(done, about)}  ({_text(done.get('id'))})"
        yield from (f"    {line}" for line in _details(done, _SHORT))
    if not tx.unfinished(wiki.vault):
        yield from how_it_is(wiki, left)


def how_it_is(wiki: Wiki, left: Mapping[str, str | None]) -> Iterator[str]:
    """Yield whether each file is still as the last step left it."""
    root = wiki.vault.root.resolve()
    for name, after in left.items():
        target = _inside_vault(wiki.vault.root, root, name)
        if target is None:
            yield f"Now: {name} is outside the wiki, so it was not read"
            continue
        data = state.read_bytes(target)
        now = None if data is None else state.sha256(data)
        if now == after:
            yield f"Now: {name} is " + ("gone, as the tool left it" if now is None else "as the tool left it")
        elif now:
            yield f"Now: {name}: {OUTSIDE}"
        elif _NOT_IN_GIT.fullmatch(name):
            yield f"Now: {name} is not here. Git does not keep PDF files and pictures, so a clone has none"
        else:
            yield f"Now: {name} is missing, and the tool did not delete it"


def _inside_vault(vault_root: Path, resolved_root: Path, name: str) -> Path | None:
    if not name or "\0" in name or "\\" in name or name.startswith("/"):
        return None
    posix = PurePosixPath(name)
    if posix.is_absolute() or not posix.parts or ".." in posix.parts:
        return None
    target = vault_root.joinpath(*posix.parts)
    try:
        if target.is_symlink() or not target.resolve().is_relative_to(resolved_root):
            return None
    except OSError:
        return None
    return target


def _when(done: Mapping[str, Any]) -> str:
    return _text(done.get("ended"))[:16].replace("T", " ")


def _what(done: Mapping[str, Any], about: _About | None = None) -> str:
    kind, result = (_text(done.get(name)) for name in ("kind", "result"))
    subject = _text(done.get("subject") or "", "")
    if about:
        did = [_DID[name] for name in _DID if about.slug in _list(done.get(name))]
        if did:
            return f"{kind}: {', '.join(did)}" + (f" ({_text(done['item'])})" if done.get("item") else "")
        subject = "" if kind in {"source", "ingest"} else subject
    item = f" {_text(done['item'])}" if done.get("item") else ""
    return f"{kind}: {result}{item}" + (f", {subject}" if subject else "")


def _details(done: Mapping[str, Any], most: int | None) -> Iterator[str]:
    yield from _writing(done)
    for by, why in itertools.zip_longest(_list(done.get("sent_back")), _list(done.get("objections")), fillvalue=""):
        who = "the checks of the code" if by == VALIDATE else _text(by)
        yield f"sent back by {who}: {_cut(_text(why).removeprefix(f'{who}: '), most)}"
    yield from _checks(done)
    if done.get("decided"):
        yield _text(done["decided"])
    if done.get("accepted"):
        yield "a person agreed to these findings"
    if done.get("reason"):
        yield f"reason: {_cut(_text(done['reason']), most)}"


def _writing(done: Mapping[str, Any]) -> Iterator[str]:
    answer = _dict(done.get("answer"))
    if done.get("question"):
        yield f"question: {_text(done['question'])}"
    if done.get("origin"):
        yield f"from: {_text(done['origin'])}"
    if answer:
        by = _dict(answer.get("models"))
        yield (f"answered on {_text(answer.get('answered'))[:16].replace('T', ' ')} by a session of its own "
               f"({_text(by.get('author'))}), checked by another one ({_text(by.get('verifier'))}), after "
               f"{_text(answer.get('attempts'))} draft(s)")
        yield from (f"it was given out with this remark: {_text(remark)}" for remark in _list(answer.get("remarks")))
    elif done.get("queued"):
        yield "a session of its own wrote it, as an answer to the project"
    elif done.get("session") and done.get("kind") == "ingest":
        yield f"written in a batch, by a session that was set to {_text(done.get('author'))}"
    elif done.get("verdicts") or done.get("sent_back"):
        yield "written in a chat"


def _checks(done: Mapping[str, Any]) -> Iterator[str]:
    models = _dict(done.get("models"))
    yield from (f"checked by {agent}: {said}" + (f" ({_text(models[agent])})" if agent in models else "")
                for agent, said in _dict(done.get("verdicts")).items())
    for finding in _list(done.get("findings")):
        if isinstance(finding, dict) and {*verdict.FINDING_FIELDS} <= {*finding}:
            yield f"found {one_line(verdict.in_words(finding)).removeprefix('- ')}"
    yield from (f"what {_text(agent)} found is lost" for agent in _list(done.get("lost")))


def _whole(done: Mapping[str, Any]) -> Iterator[str]:
    yield f"{_when(done)}  {_what(done)}  ({_text(done.get('id'))})"
    yield from (f"  {line}" for line in _details(done, None))
    for name, (before, after) in custody.changed(done).items():
        how = "new" if before is None else "deleted" if after is None else "changed"
        yield f"  {how}: {name}"


def _cut(text: str, most: int | None) -> str:
    return text if most is None or len(text) <= most else f"{text[:most].rsplit(' ', 1)[0]} …"


def _text(value: object, nothing: str = "unknown") -> str:
    return one_line(str(value)) if value is not None and value != "" else nothing


def _list(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def _dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}
