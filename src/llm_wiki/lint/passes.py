"""The start and the end of a lint pass, and what has to be read in it."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from llm_wiki import log, ops, schema, state, status, tx
from llm_wiki.errors import RefusedError
from llm_wiki.lint import detect, findings
from llm_wiki.lint.detect import Look
from llm_wiki.lint.findings import AUTOMATIC, DONE, KINDS, LEFT, OPEN, REPORT, Finding, Pass
from llm_wiki.paths import Vault
from llm_wiki.rules import LINT
from llm_wiki.state import Operation, Wiki

ALL, TOUCHED = "all", "touched"
EVERY = 5  # each fifth pass reads all pages
# What one agent can read and still look closely.
PART_PAGES = 25
PART_BYTES = 200_000
_PAGE_LISTS = ("created", "updated", "traced", "edited")


@dataclass(frozen=True)
class Scope:
    pages: list[str]
    all_pages: bool
    why: str


def scope(look: Look) -> Scope:
    """Decide which pages about sources somebody has to read: what changed since the last time, and its neighbours."""
    layer = [slug for slug in look.pages if not slug.startswith(f"{schema.DERIVED}-")]
    passes = [(number, result) for number, result in enumerate(look.results)
              if result.get("kind") == LINT and result.get("result") == "committed"]
    read = [(number, result.get("read")) for number, result in passes if result.get("read") in {ALL, TOUCHED}]
    whole = [number for number, how in read if how == ALL]
    if not whole:
        return Scope(layer, all_pages=True, why="no pass has read all of them yet")
    if len([number for number, _ in passes if number > whole[-1]]) >= EVERY - 1:
        return Scope(layer, all_pages=True, why=f"every {EVERY}th pass reads all of them")
    last = look.results[read[-1][0]]
    # The readers of a pass see the pages before that pass repairs them.
    later = [result for number, result in enumerate(look.results)
             if number > read[-1][0] or (last.get("id") and result.get("id") == last["id"] and result is not last)]
    if any(result.get("kind") == "batch" and result.get("ingested") for result in later):
        return Scope(layer, all_pages=True, why="there was a batch since the last pass")
    touched = {slug for result in later for name in _PAGE_LISTS for slug in detect.names_in(result, name)}
    touched |= {slug for _, names in status.page_differences(look.wiki.vault) for slug in names}
    near = {link for slug in touched & set(look.pages) for link in look.pages[slug].links}
    near |= {slug for slug, page in look.pages.items() if touched & set(page.links)}
    chosen = [slug for slug in layer if slug in touched | near]
    return Scope(chosen, all_pages=False, why="what changed since the last pass, and the pages next to it")


def _parts(look: Look, slugs: Sequence[str]) -> list[list[str]]:
    parts: list[list[str]] = []
    size = 0
    for slug in slugs:
        length = len(look.pages[slug].text.encode())
        if not parts or len(parts[-1]) >= PART_PAGES or size + length > PART_BYTES:
            parts.append([])
            size = 0
        parts[-1].append(slug)
        size += length
    return parts


def part_file(number: int) -> str:
    return f"part-{number}.md"


def _to_read(look: Look, number: int, part: Sequence[str]) -> bytes:
    """Return the list one reader gets. The first one also looks at the tags of the whole wiki."""
    lines = [f"# Part {number}", "", "Pages to read:", ""]
    lines += [f"- wiki/{slug}.md" for slug in part]
    if number == 1:
        used = detect.tags_in_use(look)
        lines += ["", "Tags whose spelling is close:", ""]
        lines += [f"- {one}, {other}" for one, other in detect.alike(look)] or ["None."]
        lines += ["", "All tags, with the number of pages that have them:", ""]
        lines += [f"- {tag}: {len(slugs)}" for tag, slugs in used.items()] or ["None."]
    return ("\n".join(lines) + "\n").encode()


def begin(wiki: Wiki) -> tuple[Operation, Pass]:
    look = Look(wiki)
    chosen = scope(look)
    parts = _parts(look, chosen.pages)
    this = Pass(parts, chosen.all_pages, chosen.why)
    files = {part_file(number): _to_read(look, number, part) for number, part in enumerate(parts, 1)}
    operation = ops.begin(wiki, LINT, "pass", files={findings.FILE: findings.dump(this), **files})
    return operation, this


def look(wiki: Wiki, op_id: str) -> Pass:
    """Look for everything, and keep the list."""
    with tx.writing(wiki.vault):
        opened(wiki.vault, op_id)
        this = findings.load(wiki.vault, op_id)
        detect.run(wiki, op_id, this)
        findings.save(wiki.vault, op_id, this)
        return this


def opened(vault: Vault, op_id: str) -> Operation:
    """Return the open lint pass, and take away the drafts that a crash left behind after they went live."""
    operation = state.load_operation(vault, op_id)
    if operation.kind != LINT:
        raise RefusedError(f"operation {op_id} is no lint pass, but an open {operation.kind}")
    for draft in _drafts(vault, op_id):
        live, copy = state.read_bytes(vault.page(draft.stem)), draft.read_bytes()
        # A copy that nobody wrote in is the same as well, but then it was made from this very page.
        if live == copy and operation.base.get(draft.stem) != state.sha256(copy):
            draft.unlink()
    return operation


def _drafts(vault: Vault, op_id: str) -> list[Path]:
    return sorted(path for path in state.staging_folder(vault, op_id).rglob("*.md")
                  if path.is_file() and not path.is_symlink())


def finish(wiki: Wiki, op_id: str) -> list[str]:
    """Write what the pass came to, and give the lock back. Returns the lines of the log entry."""
    vault = wiki.vault
    with tx.writing(vault) as writer:
        operation = opened(vault, op_id)
        this = findings.load(vault, op_id)
        if not this.looked:
            raise RefusedError("run `lint detect` first: this pass has not looked at anything yet")
        if left := [finding for finding in this.open() if finding.about.group == AUTOMATIC]:
            raise RefusedError(f"run `lint apply` first; it repairs these without asking: {findings.counts(left)}")
        if drafts := [path.name for path in _drafts(vault, op_id)]:
            raise RefusedError(f"there are drafts that were never used: {', '.join(drafts)}. Use them, or take them "
                               "out with `op drop`")
        whole = len(this.read) == len(this.parts)
        lines = _summary(this, whole=whole)
        record: dict[str, object] = {
            "read": (ALL if this.all_pages else TOUCHED) if whole else None,
            "open": len(_undecided(this)),
            "told": [finding.pages[0] for finding in this.findings if finding.kind == "unknown-in-log"],
        }
        changes = ops.bookkeeping(wiki, {}, log.Entry(LINT, "summary", lines))
        end, step = ops.closing(wiki, operation.holder, "committed", record)
        writer.apply(changes | end, step)
        ops.clear(vault, op_id)
        return lines


def _undecided(this: Pass) -> list[Finding]:
    return [finding for finding in this.open() if finding.about.group != REPORT]


def _summary(this: Pass, *, whole: bool) -> list[str]:
    lines = []
    states = dict.fromkeys(finding.state for finding in this.findings)
    for name in (DONE, *(name for name in states if name not in {DONE, OPEN, LEFT}), LEFT):
        some = [finding for finding in this.findings if finding.state == name and finding.about.group != REPORT]
        if some:
            lines.append(f"{'Repaired' if name == DONE else name.capitalize()}: {findings.counts(some)}")
    lines += [f"Not decided: {findings.counts(some)}"] if (some := _undecided(this)) else []
    lines += [f"To know: {finding.plain}" for finding in this.findings if KINDS[finding.kind].group == REPORT]
    count = sum(map(len, this.parts))
    many = "all pages about sources" if this.all_pages else f"{count} page{'s' * (count != 1)}"
    lines.append(f"Read: {many} ({this.why})" if whole else
                 f"Not read: {len(this.parts) - len(this.read)} of {len(this.parts)} parts, so the next pass does it")
    return lines or ["Nothing found"]
