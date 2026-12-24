"""One operation from begin to commit. Agents write in staging; everything else happens here."""

from __future__ import annotations

import os
import shutil
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from llm_wiki import clock, index, log, pages, schema, state, tx, validate
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.paths import Vault
from llm_wiki.state import Operation, Wiki
from llm_wiki.tx import Change, Changes

MAX_FAILED_ROUNDS = 3
_DELETED = "the live page was deleted since it was staged; ask whoever did that, or abandon the operation"
VALIDATE = "validate"
VERIFY = "verify"


@dataclass(frozen=True)
class Commit:
    created: list[str]
    updated: list[str]


def begin(wiki: Wiki, kind: str, subject: str) -> Operation:
    """Take the operation lock and make an empty staging folder."""
    vault = wiki.vault
    with tx.writing(vault):
        current = state.holder(vault)
        if current:
            raise RefusedError(f"the wiki is busy: {current}")
        # Without a lock, every folder here belongs to an operation that has ended.
        for folder in vault.ops.iterdir() if vault.ops.is_dir() else ():
            if folder.is_dir() and not folder.is_symlink():
                shutil.rmtree(folder, ignore_errors=True)  # old drafts must not stop new work
        now = wiki.now()
        operation = Operation(f"{now:%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}", kind, log.one_line(subject),
                              clock.stamp(now))
        vault.staging(operation.id).mkdir(parents=True)
        state.save_operation(vault, operation)
        # An empty lock file is a begin that died before it wrote its name.
        vault.op_lock.unlink(missing_ok=True)
        try:
            state.write_new(vault.op_lock, state.dump_json(vars(operation.holder)))
        except BaseException:
            vault.op_lock.unlink(missing_ok=True)
            raise
        state.sync_folder(vault.state)
        return operation


@dataclass(frozen=True)
class Staged:
    copy: Path
    # Drafts that were in the way. Their changes belong in the copy.
    earlier: list[Path]


def stage(wiki: Wiki, op_id: str, slug: str) -> Staged:
    """Copy a live page into staging, and remember what it looked like.

    A draft that was not made from the page as it is now is moved out of staging first, never thrown away.
    """
    vault = wiki.vault
    with tx.writing(vault):
        operation = state.load_operation(vault, op_id)
        live = pages.files(vault).get(slug)
        if live is None:
            raise RefusedError(f"{slug}: {_DELETED}" if slug in operation.base else
                               f"there is no page {slug!r}; write a new page straight into staging")
        copy = vault.staging(op_id) / f"{slug}.md"
        data = live.read_bytes()
        aside = _aside(vault, op_id) / slug
        if os.path.lexists(copy):
            drafts = _drafts(aside)
            if operation.base.get(slug) == state.sha256(data):
                todo = f"; put the changes of {', '.join(map(str, drafts))} into it" if drafts else ""
                raise RefusedError(f"{slug} is already staged{todo}")
            if _is_plain_copy(copy, operation.base.get(slug)):
                copy.unlink()
            else:
                aside.mkdir(parents=True, exist_ok=True)
                # Never a name that is in use, also when somebody deleted an earlier one.
                copy.replace(aside / f"{int(drafts[-1].stem) + 1 if drafts else 1}.md")
            state.sync_folder(copy.parent)
        # Never a new record beside an old copy: that would pass for up to date, and undo what a person typed.
        # So the old copy is gone by now. A crash from here on leaves no copy, and staging again repairs that.
        operation.base[slug] = state.sha256(data)
        state.save_operation(vault, operation)
        # Moved into staging when it is whole, so a half copy can never pass for a draft.
        whole = vault.staging(op_id).parent / "stage.tmp"
        whole.unlink(missing_ok=True)
        state.write_new(whole, data)
        whole.replace(copy)
        return Staged(copy, _drafts(aside))


def _aside(vault: Vault, op_id: str) -> Path:
    """Return the folder with the drafts `op stage` moved out of the way: one folder per page."""
    return vault.staging(op_id).parent / "earlier"


def _drafts(folder: Path) -> list[Path]:
    """Return the numbered drafts in a folder, oldest first."""
    return sorted((path for path in folder.glob("*.md") if path.stem.isdecimal()), key=lambda path: int(path.stem))


def _is_plain_copy(path: Path, base: str | None) -> bool:
    """Return whether nobody wrote in a staged copy, so there is nothing in it to keep."""
    return path.is_file() and not path.is_symlink() and state.sha256(path.read_bytes()) == base


def _staged_pages(
    wiki: Wiki, operation: Operation, files: Mapping[str, bytes],
) -> dict[str, tuple[pages.Page, bytes | None]]:
    """Return each staged page with the live content it replaces.

    Refuses files that are no page, and pages that no longer fit what is live.
    """
    live = pages.files(wiki.vault)
    problems = []
    staged: dict[str, tuple[pages.Page, bytes | None]] = {}
    for name, data in files.items():
        slug = name.removesuffix(".md")
        before = state.read_bytes(wiki.vault.page(slug)) if slug in live else None
        if slug == name or not schema.SAFE_SLUG.fullmatch(slug) or wiki.schema.of_slug(slug) is None:
            forms = ", ".join(f"{kind.slug_form}.md" for kind in wiki.schema.kinds)
            problems.append(f"{name}: not a page name; pages are named {forms}")
        elif slug in live and slug not in operation.base:
            problems.append(f"{slug}: this page exists already; run `op stage`, which moves this draft aside, "
                            "and put its changes into the copy")
        elif slug in operation.base and before is None:
            problems.append(f"{slug}: {_DELETED}")
        elif before is not None and state.sha256(before) != operation.base[slug]:
            problems.append(f"{slug}: the live page has changed since it was staged; run `op stage` again, which "
                            "moves this draft aside, and put its changes into the new copy")
        else:
            staged[slug] = (pages.decode(slug, data), before)
    if not files:
        problems.append("nothing is staged")
    problems += _unused_drafts(wiki.vault, operation, files, live)
    drafts = {slug: page for slug, (page, _) in staged.items()}
    problems += [str(problem) for problem in validate.check_set(drafts, live, wiki.schema, wiki.config.timezone)]
    if problems:
        raise RefusedError("the staged pages are not right yet:", problems)
    return staged


def _unused_drafts(
    vault: Vault, operation: Operation, files: Mapping[str, bytes], live: Mapping[str, Path],
) -> Iterator[str]:
    """Yield the drafts that were moved aside and then left out, for example because a crash hid the message."""
    for folder in sorted(_aside(vault, operation.id).glob("*")):
        drafts, slug = _drafts(folder), folder.name
        copy = files.get(f"{slug}.md")
        if not drafts or (copy is not None and state.sha256(copy) != operation.base.get(slug)):
            continue
        if copy is not None:
            todo = "put the changes into the staged copy, or "
        elif slug in live:
            todo = "run `op stage` again and put the changes into the copy, or "
        else:
            todo = "the live page was deleted; "
        yield (f"{slug}: not used yet, and moved out of staging: {', '.join(map(str, drafts))}; {todo}delete {folder} "
               "if they are not needed")


def check(wiki: Wiki, op_id: str) -> None:
    """Run the code checks on staging. A failure is one round; after the third the operation is abandoned."""
    with tx.writing(wiki.vault) as writer:
        operation = state.load_operation(wiki.vault, op_id)
        operation.passed.pop(VALIDATE, None)
        files = {}
        try:
            files = state.staged_files(wiki.vault, op_id)
            _staged_pages(wiki, operation, files)
        except RefusedError as error:
            _fail_round(wiki, writer, operation, error)
        operation.passed[VALIDATE] = state.digest(files)
        state.save_operation(wiki.vault, operation)


def _fail_round(wiki: Wiki, writer: tx.Writer, operation: Operation, error: RefusedError) -> None:
    operation.failed_rounds += 1
    state.save_operation(wiki.vault, operation)
    left = MAX_FAILED_ROUNDS - operation.failed_rounds
    if left > 0:
        raise RefusedError(f"{error}\nrounds left: {left}") from error
    _abandon(wiki, writer, operation.holder, f"{MAX_FAILED_ROUNDS} failed rounds")
    drafts = wiki.vault.staging(operation.id)
    raise RefusedError(f"{error}\nThat was the last round. The operation is abandoned; the drafts are in {drafts} "
                       "until the next operation begins.") from error


def commit(
    wiki: Wiki,
    op_id: str,
    lines: Sequence[str] = (),
    also: Callable[[], Changes] | None = None,
) -> Commit:
    """Put the staged pages live, with index, log, ledgers and the release of the lock, as one transaction.

    `lines` go into the log entry. `also` returns more files to change, and runs while the write lock is held.
    """
    vault = wiki.vault
    with tx.writing(vault) as writer:
        operation = state.load_operation(vault, op_id)
        files = state.staged_files(vault, op_id)
        now_staged = state.digest(files)
        for name in (VALIDATE, VERIFY):
            if operation.passed.get(name) != now_staged:
                why = "staging changed after it passed" if name in operation.passed else "it has not passed"
                raise RefusedError(f"run `op {name}` first: {why}")
        staged = _staged_pages(wiki, operation, files)
        pairs = {slug: Change(before, files[f"{slug}.md"]) for slug, (_, before) in sorted(staged.items())}
        created = [slug for slug, pair in pairs.items() if pair.before is None]
        updated = [slug for slug, pair in pairs.items() if pair.before is not None and pair.after != pair.before]
        if not created and not updated:
            raise RefusedError("no staged page differs from the live one, so there is nothing to commit")
        changes = {vault.page(slug): pairs[slug] for slug in [*created, *updated]}
        changes |= also() if also else {}
        summary = [f"{label}: {log.links(slugs)}"
                   for label, slugs in (("Created", created), ("Updated", updated)) if slugs]
        entry = log.Entry(operation.kind, operation.subject, [*summary, *lines])
        record = {"created": created, "updated": updated}
        changes |= bookkeeping(wiki, {slug: staged[slug][0] for slug in [*created, *updated]}, entry)
        changes |= _closing(wiki, operation.holder, "committed", record)
        writer.apply(changes)
        shutil.rmtree(vault.staging(op_id).parent, ignore_errors=True)
        return Commit(created, updated)


def bookkeeping(wiki: Wiki, changed: Mapping[str, pages.Page | None], entry: log.Entry) -> Changes:
    """Return the new index, log and page ledger for a set of changed pages. None marks a deleted page."""
    vault = wiki.vault
    old_index, old_log, old_ledger = (state.read_bytes(path) for path in (vault.index, vault.log, vault.pages_ledger))
    all_pages = pages.load_all(vault)
    ledger = state.parse_pages_ledger(vault, old_ledger)
    for slug, page in changed.items():
        all_pages.pop(slug, None)
        ledger.pop(slug, None)
        if page is not None:
            all_pages[slug] = page
            ledger[slug] = state.sha256(page.text.encode())
    try:
        entries = (old_log or b"").decode("utf-8")
    except UnicodeDecodeError as error:
        raise WikiError(f"{vault.log} is damaged: not UTF-8 text") from error
    return {
        vault.index: Change(old_index, index.render(all_pages, wiki.schema).encode()),
        vault.log: Change(old_log, log.append(entries, entry, wiki.now()).encode()),
        vault.pages_ledger: Change(old_ledger, state.dump_json(ledger)),
    }


def _closing(wiki: Wiki, current: state.Holder, result: str, details: Mapping[str, object]) -> Changes:
    """Return the changes that end an operation: its line in ops.jsonl, and no lock."""
    line = {**vars(current), "ended": clock.stamp(wiki.now()), "result": result, **details}
    ledger, lock = (state.read_bytes(path) for path in (wiki.vault.ops_ledger, wiki.vault.op_lock))
    return {
        wiki.vault.ops_ledger: Change(ledger, state.with_result(ledger, line)),
        wiki.vault.op_lock: Change(lock, None),
    }


def _abandon(wiki: Wiki, writer: tx.Writer, current: state.Holder, reason: str) -> None:
    writer.apply(_closing(wiki, current, "abandoned", {"reason": log.one_line(reason)}))


def abandon(wiki: Wiki, op_id: str, reason: str) -> None:
    """End an operation without changing a page. Its drafts stay until the next begin."""
    with tx.writing(wiki.vault) as writer:
        try:
            current = state.holder(wiki.vault)
        except WikiError:
            # A lock nobody can read would otherwise block the wiki for good.
            current = state.Holder(op_id, "unknown", "the lock was damaged", clock.stamp(wiki.now()))
        if current is None:
            raise RefusedError(f"operation {op_id} is not open: it was finished or abandoned")
        if current.id != op_id:
            raise RefusedError(f"operation {op_id} is not the open one; the lock is held by {current}")
        _abandon(wiki, writer, current, reason)
