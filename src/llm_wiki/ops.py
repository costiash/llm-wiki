"""One operation from begin to commit. Agents write in staging; everything else happens here."""

from __future__ import annotations

import contextlib
import os
import shutil
import uuid
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from llm_wiki import clock, custody, index, log, pages, protocol, rules, schema, session, state, tx, validate, verdict
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.paths import SYSTEM_PAGES, Vault
from llm_wiki.state import Operation, Wiki
from llm_wiki.tx import Change, Changes

MAX_FAILED_ROUNDS = 3
_DROPPED = "dropped-"  # drafts that nobody has to look at any more
_DELETED = (f"the live page was deleted since it was staged. To go on without it, take it out of {rules.DISPOSITIONS}, "
            "and its draft out of staging with `op drop`; if it looks like a mistake, tell the person")
VALIDATE = "validate"
VERIFY = "verify"
NO_VERDICT = "no verdict"
KINDS = frozenset({"ingest", "query", "file", rules.LINT})
_LONG = 4000  # letters; what sent drafts back is kept for the history up to here


@dataclass(frozen=True)
class Commit:
    created: list[str]
    updated: list[str]
    traced: list[str] = field(default_factory=list)


def begin(  # noqa: PLR0913 - what an operation is about differs from kind to kind
    wiki: Wiki, kind: str, subject: str, *, source: str | None = None, supersedes: str | None = None,
    newer: str | None = None, question: str | None = None, queued: str | None = None,
    files: Mapping[str, bytes] | None = None, drafts: Mapping[str, bytes] | None = None,
) -> Operation:
    """Take the operation lock and make a staging folder. `files` go beside it, `drafts` into it."""
    vault = wiki.vault
    with tx.writing(vault):
        current = state.holder(vault)
        if current:
            raise RefusedError(f"the wiki is busy: {current}")
        if queued and not vault.queued(queued).is_file():  # somebody took it out since it was read
            raise RefusedError(f"no answer {queued} waits to be filed any more")
        # Without a lock, every folder here belongs to an operation that has ended.
        for folder in vault.ops.iterdir() if vault.ops.is_dir() else ():
            if folder.is_dir() and not folder.is_symlink():
                shutil.rmtree(folder, ignore_errors=True)  # old drafts must not stop new work
        now = wiki.now()
        operation = Operation(f"{now:%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}", kind, log.one_line(subject),
                              clock.stamp(now), source=source, supersedes=supersedes, newer=newer,
                              question=question, queued=queued, session=session.running_in(),
                              answer=next(iter(drafts)).removesuffix(".md") if queued and drafts else None)
        vault.staging(operation.id).mkdir(parents=True)
        for name, data in (files or {}).items():
            state.write_new(vault.staging(operation.id).parent / name, data)
        for name, data in (drafts or {}).items():
            state.write_new(vault.staging(operation.id) / name, data)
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
        slug = _slug(vault, op_id, slug)
        live = pages.files(vault).get(slug)
        if live is None:
            raise RefusedError(f"{slug}: {_DELETED}" if slug in operation.base else
                               f"there is no page {slug!r}; write a new page straight into staging")
        copy = state.staging_folder(vault, op_id) / f"{slug}.md"
        data = live.read_bytes()
        if why := rules.of(operation).stage_refusal(operation, pages.decode(slug, data)):
            raise RefusedError(f"{slug}: {why}")
        if live.is_symlink() and (why := rules.unusable(slug, live)):
            raise RefusedError(f"{slug}: {rules.to_repair(why)}")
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


def drop(wiki: Wiki, op_id: str, name: str) -> Path | None:
    """Take a draft out of staging that is not needed, whatever it is called. Returns where it is now.

    Drafts of the page that were moved aside before count as not needed from then on. None means that there was nothing
    in the draft to keep, because the live page says the same.
    """
    vault = wiki.vault
    with tx.writing(vault):
        operation = state.load_operation(vault, op_id)
        staging = state.staging_folder(vault, op_id)
        there = {path.relative_to(staging).as_posix(): path for path in staging.rglob("*")
                 if path.is_symlink() or not path.is_dir()}
        name = name if name in there else _at(vault, name, there) or f"{_slug(vault, op_id, name)}.md"
        if not rules.of(operation).can_drop(operation, name):
            raise RefusedError(f"{name} is no draft; the operation needs it")
        slug = name.removesuffix(".md")
        aside = _aside(vault, op_id) / slug.replace("/", "_")
        waiting = _drafts(aside)
        if name not in there and not waiting:
            raise RefusedError(f"there is no draft of {slug!r} in staging")
        number = 1
        place: Path | None = None
        live = pages.files(vault).get(slug)
        # The copy of a page that was changed or deleted since can be the last one there is.
        on_live = live is not None and state.sha256(live.read_bytes()) == operation.base.get(slug)
        for draft in [*waiting, *([there[name]] if name in there else [])]:
            if on_live and draft is there.get(name) and _is_plain_copy(draft, operation.base.get(slug)):
                draft.unlink()
                continue
            aside.mkdir(parents=True, exist_ok=True)
            while os.path.lexists(aside / f"{_DROPPED}{number}{draft.suffix}"):
                number += 1
            place = draft.replace(aside / f"{_DROPPED}{number}{draft.suffix}")
        state.sync_folder(staging)
        # Without the record a live page counts as not staged. A crash before this line only leaves it there.
        operation.base.pop(slug, None)
        state.save_operation(vault, operation)
        return place


def _slug(vault: Vault, op_id: str, name: str) -> str:
    """Return the page that was meant by its name, its file, or the path of its file, as `ls` and Grep print it.

    A page can be meant that is not live yet, or not any more. Its path is one in wiki/ or in staging.
    """
    name = name.removesuffix(".md")
    if found := _at(vault, f"{name}.md", pages.files(vault)):
        return found
    homes = {os.path.realpath(folder) for folder in (vault.wiki, vault.derived, vault.staging(op_id))}
    return Path(name).name if "/" in name and any(str(path.parent) in homes for path in _seen(vault, name)) else name


def _at(vault: Vault, name: str, places: Mapping[str, Path]) -> str | None:
    """Return which of these files a path leads to."""
    asked = _seen(vault, name)
    return next((key for key, path in places.items() if _seen(vault, str(path))[0] in asked), None)


def _seen(vault: Vault, name: str) -> list[Path]:
    """Return what a path means from here and from the folder of the wiki. The file itself can be a link."""
    paths = [Path(os.path.normpath(folder / name)) for folder in (Path.cwd(), Path.cwd() / vault.root)]
    return [Path(os.path.realpath(path.parent), path.name) for path in paths]


def _aside(vault: Vault, op_id: str) -> Path:
    """Return the folder with the drafts that were moved out of staging: one folder per page.

    A number as a name means that somebody still has to look at the draft.
    """
    return vault.staging(op_id).parent / "earlier"


def _drafts(folder: Path) -> list[Path]:
    """Return the numbered drafts in a folder, oldest first."""
    return sorted((path for path in folder.glob("*.md") if path.stem.isdecimal()), key=lambda path: int(path.stem))


def _is_plain_copy(path: Path, base: str | None) -> bool:
    """Return whether nobody wrote in a staged copy, so there is nothing in it to keep."""
    return path.is_file() and not path.is_symlink() and state.sha256(path.read_bytes()) == base


def staged_pages(  # noqa: C901 - rule by rule
    wiki: Wiki, operation: Operation, files: Mapping[str, bytes], found: Sequence[str] = (),
) -> dict[str, tuple[pages.Page, bytes | None]]:
    """Return each staged page with the live content it replaces.

    Refuses files that are no page, and pages that no longer fit what is live.
    """
    live = pages.files(wiki.vault)
    own = rules.of(operation)
    problems = list(found)
    staged: dict[str, tuple[pages.Page, bytes | None]] = {}
    for name, data in files.items():
        if own.is_extra(name):
            continue
        slug = name.removesuffix(".md")
        before = state.read_bytes(wiki.vault.page(slug)) if slug in live else None
        if slug == name or not schema.SAFE_SLUG.fullmatch(slug) or wiki.schema.of_slug(slug) is None:
            forms = ", ".join(f"{kind.slug_form}.md" for kind in wiki.schema.kinds)
            problems.append(f"{name}: not a page name; pages are named {forms}. `op drop` takes a file out that is not "
                            "needed")
        elif slug in operation.base and before is None:
            problems.append(f"{slug}: {_DELETED}")
        elif wiki.vault.page(slug).is_symlink():
            why = rules.unusable(slug, live[slug]) if slug in live else None
            problems.append(f"{slug}: {own.blocked(operation, slug, why)}" if why else
                            f"{slug}: in wiki/ there is a link with this name, and it leads nowhere; give the page "
                            "another name, or a person deletes the link")
        elif slug in live and slug not in operation.base:
            problems.append(f"{slug}: {own.taken(operation, slug)}")
        elif before is not None and state.sha256(before) != operation.base[slug] and name in operation.made:
            problems.append(f"{slug}: the live page has changed; run `op validate` again, and the tool makes its copy "
                            "anew")
        elif before is not None and state.sha256(before) != operation.base[slug]:
            problems.append(f"{slug}: the live page has changed since it was staged; run `op stage` again, which "
                            "moves this draft aside, and put its changes into the new copy")
        else:
            staged[slug] = (pages.decode(slug, data), before)
    if all(map(own.is_extra, files)):
        problems.append("nothing is staged")
    problems += _unused_drafts(wiki.vault, operation, files, live)
    both = {slug: (page, pages.salvaged(slug, before) if before is not None else None)
            for slug, (page, before) in staged.items()}
    problems += _form(wiki, operation, both, live)
    problems += _code_blocks(operation, both)
    problems += own.problems(wiki, operation, rules.Staging(both, files, frozenset(live)))
    if problems:
        raise RefusedError("the staged pages are not right yet:", dict.fromkeys(problems))
    return staged


def _form(
    wiki: Wiki, operation: Operation, staged: Mapping[str, tuple[pages.Page, pages.Page | None]],
    live: Mapping[str, Path],
) -> list[str]:
    """Check the form of the drafts. What was wrong before, and is not the author's to change, is no reason to stop."""
    drafts, old, fields = {}, {}, {}
    for slug, (page, before) in staged.items():
        drafts[slug] = page
        if before and f"{slug}.md" in operation.made:
            # The tool sets this date, so a fault in it is gone, and the other faults must read the same without it.
            updated = pages.raw_field(page.text, "updated") or operation.started
            old[slug] = pages.parse(slug, pages.with_field(before.text, "updated", updated))
        elif before:
            fields[slug] = before.front
            drafts[slug] = page if page.error else pages.parse(slug, pages.without_traces(
                page.text, _kept_lines(page, before, live)))
    known = set(validate.check_set(old, live, wiki.schema, wiki.config.timezone))
    if rules.of(operation).leaves_links:
        there = {slug: before for slug, (_, before) in staged.items() if before and not before.error}
        known |= {problem for problem in validate.check_set(there, live, wiki.schema, wiki.config.timezone, fields)
                  if problem.about in {validate.LINK, validate.FRONT_LINK}}
    return [str(problem) for problem in validate.check_set(drafts, live, wiki.schema, wiki.config.timezone, fields)
            if problem not in known]


def _kept_lines(page: pages.Page, before: pages.Page, live: Collection[str]) -> set[str]:
    """Return the lines under the traces that a draft kept, and that may have the faults they have on the live page.

    Such a line can be written a little differently. One that had no fault may not get one that way.
    """
    fine = {*(slug for slug in live if not slug.startswith(f"{schema.DERIVED}-")), *SYSTEM_PAGES}
    faulty = {rules.wording(entry) for entry in pages.traces(before.text)
              if not (validate.is_trace(entry.text) and fine.issuperset(pages.wikilinks(entry.text)))}
    return {entry.text for entry in pages.traces(page.text) if rules.wording(entry) in faulty}


def _code_blocks(
    operation: Operation, staged: Mapping[str, tuple[pages.Page, pages.Page | None]],
) -> Iterator[str]:
    """Report what the lines that were kept under the traces do to the rest of the page. `_form` does not see them."""
    for slug, (page, before) in staged.items():
        if before is None or page.error or f"{slug}.md" in operation.made:
            continue
        if page.open_code_block and not before.open_code_block:
            yield f"{slug}: {validate.OPEN_CODE_BLOCK}"
            continue
        then = {rules.wording(entry) for entry in pages.traces(before.text) if entry.code}
        for entry in pages.traces(page.text):
            if entry.code and entry.targets and rules.wording(entry) not in then:
                yield (f"{slug}: a line under ## {schema.TRACES} stands in a code block (```), where it is no link; "
                       f"put it above or below the block: {entry.text}")


def _unused_drafts(
    vault: Vault, operation: Operation, files: Mapping[str, bytes], live: Mapping[str, Path],
) -> Iterator[str]:
    """Yield the drafts that were moved aside and then left out, for example because a crash hid the message."""
    left_alone = rules.of(operation).left_alone(files, live)
    ingest = operation.source is not None
    for folder in sorted(_aside(vault, operation.id).glob("*")):
        drafts, slug = _drafts(folder), folder.name
        copy = files.get(f"{slug}.md")
        if not drafts or left_alone(slug) or (copy is not None and state.sha256(copy) != operation.base.get(slug)):
            continue
        if copy is not None:
            todo = "put the changes into the staged copy, or "
        elif slug in live:
            todo = "run `op stage` again and put the changes into the copy, or "
        else:
            todo = "the live page was deleted; "
        yield (f"{slug}: not used yet, and moved out of staging: {', '.join(map(str, drafts))}; {todo}" + (
            f"put the page under '{rules.SKIP}' and use `op drop` if it needs no change" if ingest else
            "use `op drop` if they are not needed"))


def check(wiki: Wiki, op_id: str) -> list[str]:
    """Complete staging, then run the code checks on it, and return the pages that will be written.

    A failure is one round; after the third the operation is abandoned.
    """
    with tx.writing(wiki.vault) as writer:
        operation = state.load_operation(wiki.vault, op_id)
        operation.passed.pop(VALIDATE, None)
        files: dict[str, bytes] = {}
        try:
            before = state.staged_files(wiki.vault, op_id)
            done = rules.of(operation).prepare(wiki, operation, before)
            _write_staging(wiki.vault, operation, before, done.files)
            files = done.files
            staged_pages(wiki, operation, files, done.problems)
        except rules.LivePageError:
            raise
        except RefusedError as error:
            fail_round(wiki, writer, operation, error, [VALIDATE])
        operation.passed[VALIDATE] = state.digest(files)
        state.save_operation(wiki.vault, operation)
        return sorted(name.removesuffix(".md") for name in files if name.endswith(".md"))


def _write_staging(
    vault: Vault, operation: Operation, before: Mapping[str, bytes], after: Mapping[str, bytes],
) -> None:
    """Write what the tool added. The record goes first: it must know every page the tool made."""
    if before == after:
        return
    state.save_operation(vault, operation)
    staging = vault.staging(operation.id)
    for name in set(before) - set(after):
        (staging / name).unlink()
    # Beside staging, so a half file can never pass for a draft.
    whole = staging.parent / "stage.tmp"
    for name, data in after.items():
        if before.get(name) != data:
            whole.unlink(missing_ok=True)
            state.write_new(whole, data)
            whole.replace(staging / name)
    operation.earlier = {}  # the caller saves this


class FailedRepairError(RefusedError):
    """The drafts of a repair did not pass. The lint pass goes on, and counts for each item by itself."""


def fail_round(
    wiki: Wiki, writer: tx.Writer, operation: Operation, error: RefusedError, who: Sequence[str],
) -> None:
    """Count a round that failed, and who sent the drafts back."""
    if operation.kind == rules.LINT:
        raise FailedRepairError(str(error)) from error
    operation.failed_rounds += 1
    operation.sent_back.append(" ".join(who))
    said = str(error).encode("utf-8", "backslashreplace").decode()  # it can quote the name of any file
    operation.objections.append(said if len(said) <= _LONG else f"{said[:_LONG]} …")
    operation.no_verdict = operation.trouble = ""  # there was one, or the code checks said enough
    state.save_operation(wiki.vault, operation)
    left = MAX_FAILED_ROUNDS - operation.failed_rounds
    if left > 0:
        raise RefusedError(f"{error}\nrounds left: {left}") from error
    _abandon(wiki, writer, operation.holder, f"{MAX_FAILED_ROUNDS} failed rounds", about(wiki, operation))
    drafts = wiki.vault.staging(operation.id)
    raise RefusedError(f"{error}\nThat was the last round. The operation is abandoned; the drafts are in {drafts} "
                       "until the next operation begins.") from error


def commit(
    wiki: Wiki,
    op_id: str,
    lines: Sequence[str] = (),
    also: Callable[[], Changes] | None = None,
    *,
    accept_partial: bool = False,
) -> Commit:
    """Put the staged pages live, with index, log, ledgers and the release of the lock, as one transaction.

    `lines` go into the log entry. `also` returns more files to change, and runs while the write lock is held.
    """
    vault = wiki.vault
    with tx.writing(vault) as writer:
        operation = state.load_operation(vault, op_id)
        files = state.staged_files(vault, op_id)
        now_staged = state.digest(files)
        for step in (VALIDATE, VERIFY):
            if operation.passed.get(step) != now_staged:
                reason = "staging changed after it passed" if step in operation.passed else "it has not passed"
                raise RefusedError(f"run `op {step}` first: {reason}")
        own = rules.of(operation)
        if why := own.commit_refusal(wiki):
            raise RefusedError(why)
        said = {name: operation.verdicts.get(f"{name} {now_staged}") for name in own.judges(files)}
        if any(each in {None, rules.VERIFIERS[name].bad} for name, each in said.items()):
            raise RefusedError("run `op verify` first: the verifiers have not passed exactly these drafts")
        if said.get("citation-verifier") == rules.PARTIAL and not accept_partial:
            raise RefusedError("the citation check found small gaps. A person decides whether the page is filed with "
                               "them: show them the findings, and if they agree, use --accept-partial")
        staged = staged_pages(wiki, operation, files)
        pairs = {slug: Change(before, files[f"{slug}.md"]) for slug, (_, before) in sorted(staged.items())}
        created = [slug for slug, pair in pairs.items() if pair.before is None]
        changed = [slug for slug, pair in pairs.items() if pair.before is not None and pair.after != pair.before]
        # A page of an older version is made by the tool as well, but `stale` is a real change.
        traced = [slug for slug in changed if f"{slug}.md" in operation.made and slug != operation.supersedes]
        updated = [slug for slug in changed if slug not in traced]
        if not created and not changed:
            raise RefusedError("no staged page differs from the live one, so there is nothing to commit")
        changes = {vault.page(slug): pairs[slug] for slug in [*created, *changed]}
        changes |= {**own.also(wiki, operation, created), **(also() if also else {})}
        verdicts = [f"{name.split('-')[0].capitalize()}: {each}" for name, each in said.items()]
        entry = log.Entry(operation.kind, own.subject(operation, created),
                          [*own.lines(operation, created, updated, traced), *verdicts, *lines])
        record: dict[str, object] = {"created": created, "updated": updated}
        record |= {"traced": traced} if traced else {}
        record |= about(wiki, operation) | verdict.for_history(vault, operation, now_staged, said)
        record |= {"accepted": True} if said.get("citation-verifier") == rules.PARTIAL else {}
        record |= own.origin(wiki, operation)
        # A line the tool adds does not vouch for the rest of a page that somebody changed by hand.
        ledger = state.load_pages_ledger(vault)
        by_hand = {slug for slug in changed if f"{slug}.md" in operation.made
                   and ledger.get(slug) != state.sha256(pairs[slug].before or b"")}
        changes |= bookkeeping(wiki, {slug: staged[slug][0] for slug in [*created, *changed]}, entry, by_hand)
        end, done = closing(wiki, operation.holder, protocol.COMMITTED, record)
        writer.apply(changes | end, done)
        clear(vault, op_id)
        return Commit(created, updated, traced)


def state_of(vault: Vault, operation: Operation) -> str:
    """Return the state of an open operation: how far exactly the drafts got that are in staging now."""
    now = state.digest(state.staged_files(vault, operation.id))
    if operation.passed.get(VALIDATE) != now:
        return protocol.OPEN
    return protocol.PASSED if operation.passed.get(VERIFY) == now else protocol.CHECKED


def clear(vault: Vault, op_id: str) -> None:
    """Delete the folder of an operation that is finished."""
    shutil.rmtree(vault.staging(op_id).parent, ignore_errors=True)


def bookkeeping(
    wiki: Wiki, changed: Mapping[str, pages.Page | None], entry: log.Entry, by_hand: Collection[str] = (),
) -> Changes:
    """Return the new index, log and page ledger for a set of changed pages. None marks a deleted page.

    The ledger keeps what it says about pages `by_hand`, so `status` goes on naming them.
    """
    vault = wiki.vault
    old_log, entries = state.read_log(vault)
    old_index, old_ledger = state.read_bytes(vault.index), state.read_bytes(vault.pages_ledger)
    all_pages = pages.load_all(vault)
    ledger = state.parse_pages_ledger(vault, old_ledger)
    for slug, page in changed.items():
        all_pages.pop(slug, None)
        if page is not None:
            all_pages[slug] = page
        if slug not in by_hand:
            ledger.pop(slug, None)
            if page is not None:
                ledger[slug] = state.sha256(page.text.encode())
    return {
        vault.index: Change(old_index, index.render(all_pages, wiki.schema).encode()),
        vault.log: Change(old_log, log.append(entries, entry, wiki.now()).encode()),
        vault.pages_ledger: Change(old_ledger, state.dump_json(ledger)),
    }


def closing(
    wiki: Wiki, current: state.Holder, result: str, details: Mapping[str, object],
) -> tuple[Changes, custody.Step]:
    """Return what ends an operation: no lock any more, and the step for the history."""
    lock = state.read_bytes(wiki.vault.op_lock)
    return {wiki.vault.op_lock: Change(lock, None)}, _step(wiki, current, result, details)


def _step(wiki: Wiki, current: state.Holder, result: str, details: Mapping[str, object]) -> custody.Step:
    return {**vars(current), "ended": clock.stamp(wiki.now()), "result": result, **details}


def about(wiki: Wiki, operation: Operation) -> dict[str, object]:
    """Return what the line in ops.jsonl says about the way an operation went. A batch reads it."""
    return {**({"source": operation.source} if operation.source else {}),
            **({"sent_back": operation.sent_back, "objections": operation.objections} if operation.sent_back else {}),
            **({"session": operation.session, "author": wiki.config.models.author} if operation.session else {}),
            **({"queued": operation.queued} if operation.queued else {}),
            **({"question": operation.question} if operation.question else {}),
            **({"no_verdict": operation.no_verdict, "trouble": operation.trouble} if operation.no_verdict else {})}


def _abandon(
    wiki: Wiki, writer: tx.Writer, current: state.Holder, reason: str, known: Mapping[str, object],
) -> None:
    writer.apply(*closing(wiki, current, protocol.ABANDONED, {"reason": log.one_line(reason), **known}))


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
        known: dict[str, object] = {}
        with contextlib.suppress(WikiError):  # a damaged record is one of the reasons to end an operation
            known = about(wiki, state.load_operation(wiki.vault, op_id))
        _abandon(wiki, writer, current, reason, known)


def decline(wiki: Wiki, question: str, why: str) -> None:
    """Log a question whose answer was not filed. The log shows what was asked, also when nothing came of it."""
    vault = wiki.vault
    with tx.writing(vault) as writer:
        entry = log.Entry("query", short(question), [f"Question: {question}", f"Filed: {why}"])
        old_log, entries = state.read_log(vault)
        writer.apply({vault.log: Change(old_log, log.append(entries, entry, wiki.now()).encode())},
                     custody.step("query", short(question), "declined", wiki.now(), question=question, reason=why))


def noting(wiki: Wiki, operation: Operation, result: str, details: Mapping[str, object]) -> custody.Step:
    """Return a step of an operation that goes on."""
    return _step(wiki, operation.holder, result, details)


def short(question: str) -> str:
    """Return the start of a question, for a heading."""
    text = log.one_line(question)
    return text if len(text) <= 60 else f"{text[:60].rsplit(' ', 1)[0]} …"
