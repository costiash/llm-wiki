"""The lock, staging, the checks before a commit, and undoing."""

from __future__ import annotations

import errno
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from conftest import DERIVED, DONE, PROOFING, SOURCE, YEAST, page

from llm_wiki import cli, keeper, log, ops, pages, state, tx, validate
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.paths import Vault
from llm_wiki.state import Operation, Wiki
from llm_wiki.tx import Change

SRC = Path(ops.__file__).parents[1]


def write_draft(wiki: Wiki, operation: Operation, slug: str, text: str) -> Path:
    draft = wiki.vault.staging(operation.id) / f"{slug}.md"
    draft.write_text(text, encoding="utf-8")
    return draft


def pass_checks(wiki: Wiki, op_id: str) -> None:
    ops.check(wiki, op_id)
    operation = state.load_operation(wiki.vault, op_id)
    operation.passed[ops.VERIFY] = operation.passed[ops.VALIDATE]
    state.save_operation(wiki.vault, operation)


def results(wiki: Wiki) -> list[dict[str, object]]:
    return [json.loads(line) for line in (state.read_bytes(wiki.vault.ops_ledger) or b"").splitlines()]


def test_a_commit_writes_pages_index_log_and_ledgers(wiki: Wiki) -> None:
    operation = ops.begin(wiki, "ingest", SOURCE)
    write_draft(wiki, operation, PROOFING, page(PROOFING))
    ops.stage(wiki, operation.id, YEAST).copy.write_text(page(YEAST, index_summary="New words"), encoding="utf-8")
    ops.stage(wiki, operation.id, SOURCE)  # staged but not changed
    pass_checks(wiki, operation.id)
    assert ops.commit(wiki, operation.id, ["Coverage: PASS"]) == ops.Commit([PROOFING], [YEAST])

    vault = wiki.vault
    assert vault.page(PROOFING).read_text() == page(PROOFING)
    assert f"- [[{YEAST}]] — New words\n" in vault.index.read_text()
    (entry,) = log.parse(vault.log.read_text(), wiki.config.timezone)
    assert (entry.operation, entry.subject) == ("ingest", SOURCE)
    assert entry.lines == (f"Created: [[{PROOFING}]]", f"Updated: [[{YEAST}]]", "Coverage: PASS")
    ledger = state.load_pages_ledger(vault)
    assert ledger == {slug: state.sha256(vault.page(slug).read_bytes()) for slug in (PROOFING, YEAST)}
    (result,) = results(wiki)
    assert result["result"] == "committed"
    assert (result["id"], result["created"], result["updated"]) == (operation.id, [PROOFING], [YEAST])
    assert state.holder(vault) is None
    assert not vault.staging(operation.id).parent.exists()
    assert list(vault.transactions.iterdir()) == []


def test_a_derived_page_goes_to_its_own_folder(wiki: Wiki) -> None:
    operation = ops.begin(wiki, "query", "why?")
    slug = "derived-2026-01-05-new"
    write_draft(wiki, operation, slug, page(slug))
    pass_checks(wiki, operation.id)
    ops.commit(wiki, operation.id)
    assert (wiki.vault.derived / f"{slug}.md").is_file()


def test_only_one_operation_at_a_time(wiki: Wiki) -> None:
    first = ops.begin(wiki, "ingest", "one source")
    with pytest.raises(RefusedError, match=rf"busy: ingest 'one source', operation {first.id}"):
        ops.begin(wiki, "lint", "pass")
    ops.abandon(wiki, first.id, "changed my mind")
    assert results(wiki)[0]["reason"] == "changed my mind"
    assert wiki.vault.staging(first.id).is_dir()
    second = ops.begin(wiki, "lint", "pass")
    assert not wiki.vault.staging(first.id).exists()
    # What a leftover process of the first run would do.
    for late in (ops.check, ops.commit):
        with pytest.raises(RefusedError, match="not the open one"):
            late(wiki, first.id)
    with pytest.raises(RefusedError, match="not the open one"):
        ops.abandon(wiki, first.id, "late")
    assert state.holder(wiki.vault) == second.holder


def test_an_operation_that_ends_while_somebody_looks(wiki: Wiki, monkeypatch: pytest.MonkeyPatch) -> None:
    operation = ops.begin(wiki, "ingest", "one source")
    content = [wiki.vault.op_lock.read_bytes(), None]
    monkeypatch.setattr(state, "read_bytes", lambda _: content.pop(0))
    assert state.holder(wiki.vault) == operation.holder


def test_of_many_begins_at_once_one_wins(wiki: Wiki) -> None:
    code = ("import sys; from pathlib import Path; from llm_wiki import ops, state\n"
            "ops.begin(state.open_wiki(Path(sys.argv[1])), 'ingest', 'x')")
    command = [sys.executable, "-c", code, str(wiki.vault.root)]
    environment = {**os.environ, "PYTHONPATH": str(SRC)}

    def run(_: int) -> int:
        return subprocess.run(command, env=environment, check=False, capture_output=True).returncode

    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(run, range(8)))
    assert sorted(codes) == [0] + [1] * 7
    assert len(list(wiki.vault.ops.iterdir())) == 1


def test_a_writer_waits_for_the_lock_and_gives_up_in_the_end(wiki: Wiki) -> None:
    with keeper.writing(wiki.vault):
        with pytest.raises(RefusedError, match="another llm-wiki command"), keeper.writing(wiki.vault, seconds=0.1):
            pass
        waiting = threading.Thread(target=ops.begin, args=(wiki, "ingest", "x"))
        waiting.start()
        waiting.join(0.2)
        assert waiting.is_alive()
        assert state.holder(wiki.vault) is None
    waiting.join(10)
    assert state.holder(wiki.vault) is not None


def test_commit_needs_both_checks_on_these_exact_bytes(wiki: Wiki) -> None:
    operation = ops.begin(wiki, "ingest", SOURCE)
    draft = write_draft(wiki, operation, PROOFING, page(PROOFING))
    with pytest.raises(RefusedError, match="op validate` first: it has not passed"):
        ops.commit(wiki, operation.id)
    ops.check(wiki, operation.id)
    with pytest.raises(RefusedError, match="op verify` first: it has not passed"):
        ops.commit(wiki, operation.id)
    pass_checks(wiki, operation.id)
    draft.write_text(page(PROOFING, body="one more word"), encoding="utf-8")
    with pytest.raises(RefusedError, match="op validate` first: staging changed"):
        ops.commit(wiki, operation.id)
    ops.check(wiki, operation.id)
    with pytest.raises(RefusedError, match="op verify` first: staging changed"):
        ops.commit(wiki, operation.id)
    assert not wiki.vault.page(PROOFING).exists()


def test_a_page_that_changed_while_it_was_staged_is_never_overwritten(wiki: Wiki) -> None:
    operation = ops.begin(wiki, "ingest", SOURCE)
    draft = ops.stage(wiki, operation.id, YEAST).copy
    draft.write_text(page(YEAST, body="mine"), encoding="utf-8")
    pass_checks(wiki, operation.id)
    live = wiki.vault.page(YEAST)
    live.write_text(page(YEAST, body="typed in Obsidian"), encoding="utf-8")
    with pytest.raises(RefusedError, match="changed since it was staged"):
        ops.commit(wiki, operation.id)
    assert "typed in Obsidian" in live.read_text()
    live.unlink()
    with pytest.raises(RefusedError, match="deleted since it was staged"):
        ops.commit(wiki, operation.id)


def test_following_the_advice_leads_to_a_commit(wiki: Wiki) -> None:
    operation = ops.begin(wiki, "ingest", SOURCE)
    mine = page(YEAST, body="mine")
    write_draft(wiki, operation, YEAST, mine)  # straight into staging, which is the mistake
    with pytest.raises(RefusedError, match="run `op stage`"):
        ops.check(wiki, operation.id)
    staged = ops.stage(wiki, operation.id, YEAST)
    assert [draft.read_text() for draft in staged.earlier] == [mine]
    with pytest.raises(RefusedError, match=f"already staged; put the changes of {re.escape(str(staged.earlier[0]))}"):
        ops.stage(wiki, operation.id, YEAST)
    assert staged.copy.read_bytes() == wiki.vault.page(YEAST).read_bytes()
    staged.copy.write_text(mine)
    wiki.vault.page(YEAST).write_text(page(YEAST, body="typed by hand"))
    with pytest.raises(RefusedError, match="run `op stage` again"):
        ops.check(wiki, operation.id)
    again = ops.stage(wiki, operation.id, YEAST)
    assert [draft.read_text() for draft in again.earlier] == [mine, mine]
    with pytest.raises(RefusedError, match="already staged") as refusal:
        ops.stage(wiki, operation.id, YEAST)
    assert all(str(draft) in str(refusal.value) for draft in again.earlier)
    again.copy.write_text(page(YEAST, body="typed by hand, and mine"))
    pass_checks(wiki, operation.id)
    ops.commit(wiki, operation.id)
    assert "typed by hand, and mine" in wiki.vault.page(YEAST).read_text()


def test_a_draft_that_was_moved_aside_is_used_or_deleted_on_purpose(wiki: Wiki) -> None:
    operation = ops.begin(wiki, "ingest", SOURCE)
    write_draft(wiki, operation, YEAST, page(YEAST, body="mine"))
    staged = ops.stage(wiki, operation.id, YEAST)
    ops.stage(wiki, operation.id, SOURCE).copy.write_text(page(SOURCE, index_summary="New words"))
    with pytest.raises(RefusedError, match="put the changes into the staged copy"):
        ops.check(wiki, operation.id)
    staged.copy.unlink()
    with pytest.raises(RefusedError, match="run `op stage` again"):
        ops.check(wiki, operation.id)
    staged.earlier[0].unlink()
    ops.check(wiki, operation.id)


def test_a_draft_is_not_forgotten_when_its_page_is_deleted(wiki: Wiki) -> None:
    operation = ops.begin(wiki, "ingest", SOURCE)
    write_draft(wiki, operation, YEAST, "mine")
    staged = ops.stage(wiki, operation.id, YEAST)
    ops.stage(wiki, operation.id, SOURCE).copy.write_text(page(SOURCE, index_summary="New words"))
    staged.copy.unlink()
    wiki.vault.page(YEAST).unlink()
    with pytest.raises(RefusedError, match="was deleted; use `op drop` if they are not needed") as refusal:
        ops.check(wiki, operation.id)
    assert str(staged.earlier[0]) in str(refusal.value)
    place = ops.drop(wiki, operation.id, YEAST)
    assert (place and place.read_text(), staged.earlier[0].exists()) == ("mine", False)
    assert ops.check(wiki, operation.id) == [SOURCE]


def test_dropping_drafts(wiki: Wiki) -> None:
    operation = ops.begin(wiki, "ingest", SOURCE)
    staging = wiki.vault.staging(operation.id)
    copy = ops.stage(wiki, operation.id, YEAST).copy
    assert ops.drop(wiki, operation.id, f"{YEAST}.md") is None, "nobody wrote in this one"
    assert not copy.exists()
    assert YEAST not in state.load_operation(wiki.vault, operation.id).base
    for text in ("first", "second"):
        write_draft(wiki, operation, PROOFING, text)
        place = ops.drop(wiki, operation.id, PROOFING)
        assert (place and place.read_text()) == text
    assert len(list((staging.parent / "earlier" / PROOFING).iterdir())) == 2
    (staging / "sub").mkdir()
    (staging / "sub" / "notes.txt").write_text("odd")
    (staging / "link.md").symlink_to(wiki.vault.page(SOURCE))
    ops.drop(wiki, operation.id, "sub/notes.txt")
    ops.drop(wiki, operation.id, "link")
    assert wiki.vault.page(SOURCE).is_file()
    assert state.staged_files(wiki.vault, operation.id) == {}
    for name in (PROOFING, "../op.json", "sub"):
        with pytest.raises(RefusedError, match="there is no draft of"):
            ops.drop(wiki, operation.id, name)
    # What was dropped is not asked about again, and does not stop another copy.
    ops.stage(wiki, operation.id, SOURCE).copy.write_text(page(SOURCE, index_summary="New words"))
    assert ops.check(wiki, operation.id) == [SOURCE]


def test_drafts_that_were_moved_aside_never_replace_each_other(wiki: Wiki) -> None:
    operation = ops.begin(wiki, "ingest", SOURCE)
    write_draft(wiki, operation, YEAST, "draft 0")
    for number in range(1, 12):
        staged = ops.stage(wiki, operation.id, YEAST)
        assert staged.earlier[-1].read_text() == f"draft {number - 1}"
        staged.copy.write_text(f"draft {number}")
        wiki.vault.page(YEAST).write_text(page(YEAST, body=f"typed {number}"))
        if number == 1:
            staged.earlier[0].unlink()  # a gap in the numbers, and then the last one is still there
        if number == 3:
            staged.earlier[0].unlink()
    assert [draft.read_text() for draft in staged.earlier] == [f"draft {number}" for number in range(2, 11)]


def test_staging_a_page_by_the_name_of_its_file(wiki: Wiki) -> None:
    operation = ops.begin(wiki, "ingest", SOURCE)
    assert ops.stage(wiki, operation.id, f"{YEAST}.md").copy == wiki.vault.staging(operation.id) / f"{YEAST}.md"
    assert set(state.load_operation(wiki.vault, operation.id).base) == {YEAST}
    with pytest.raises(RefusedError, match=f"^{YEAST} is already staged"):
        ops.stage(wiki, operation.id, YEAST)
    with pytest.raises(RefusedError, match="there is no page 'entity-x'"):
        ops.stage(wiki, operation.id, "entity-x.md")


def test_staging_and_dropping_a_page_by_its_path(wiki: Wiki, monkeypatch: pytest.MonkeyPatch) -> None:
    operation = ops.begin(wiki, "ingest", SOURCE)
    live, copy = wiki.vault.page(YEAST), wiki.vault.staging(operation.id) / f"{YEAST}.md"
    monkeypatch.chdir(wiki.vault.derived)
    for path in (f"wiki/{YEAST}.md", f"./wiki/{YEAST}", str(live), f"../{YEAST}.md"):
        assert ops.stage(wiki, operation.id, path).copy == copy
        ops.drop(wiki, operation.id, path)
        assert not copy.exists()
    ops.stage(wiki, operation.id, YEAST)
    ops.drop(wiki, operation.id, str(copy.relative_to(wiki.vault.root)))
    assert not copy.exists()
    assert YEAST not in state.load_operation(wiki.vault, operation.id).base
    (wiki.vault.raw).mkdir(exist_ok=True)
    (wiki.vault.raw / f"{YEAST}.md").write_text("a source")
    for path in (f"raw/{YEAST}.md", f"{wiki.vault.root.parent}/wiki/{YEAST}.md"):
        with pytest.raises(RefusedError, match="there is no page"):
            ops.stage(wiki, operation.id, path)


def test_a_copy_of_a_page_that_became_a_link(wiki: Wiki, tmp_path: Path) -> None:
    operation = ops.begin(wiki, "ingest", SOURCE)
    ops.stage(wiki, operation.id, YEAST).copy.write_text(page(YEAST, body="mine"))
    write_draft(wiki, operation, SOURCE, page(SOURCE))
    for slug in (YEAST, SOURCE):
        wiki.vault.page(slug).rename(tmp_path / f"{slug}.md")
        wiki.vault.page(slug).symlink_to(tmp_path / f"{slug}.md")
    with pytest.raises(RefusedError) as caught:
        ops.check(wiki, operation.id)
    told = {line.strip(" -").split(":")[0]: line for line in str(caught.value).splitlines()}
    for slug in (YEAST, SOURCE):
        assert "until then take the draft out with `op drop`" in told[slug]
        assert ("another name" in told[slug]) == (slug == SOURCE)


def test_a_copy_nobody_wrote_in_is_no_draft(wiki: Wiki) -> None:
    operation = ops.begin(wiki, "ingest", SOURCE)
    ops.stage(wiki, operation.id, YEAST)
    wiki.vault.page(YEAST).write_text(page(YEAST, body="typed by hand"))
    staged = ops.stage(wiki, operation.id, YEAST)
    assert staged.earlier == []
    assert staged.copy.read_bytes() == wiki.vault.page(YEAST).read_bytes()
    ops.check(wiki, operation.id)


def test_a_page_deleted_after_it_was_staged_gives_the_same_advice_twice(wiki: Wiki) -> None:
    operation = ops.begin(wiki, "ingest", SOURCE)
    ops.stage(wiki, operation.id, YEAST)
    wiki.vault.page(YEAST).unlink()
    for command in (lambda: ops.stage(wiki, operation.id, YEAST), lambda: ops.check(wiki, operation.id)):
        with pytest.raises(RefusedError, match=r"deleted since it was staged\. To go on .*`op drop`"):
            command()


@pytest.mark.parametrize("change", ["deleted", "changed"])
def test_the_last_copy_of_a_page_is_kept(wiki: Wiki, change: str) -> None:
    operation = ops.begin(wiki, "ingest", SOURCE)
    live = wiki.vault.page(YEAST)
    before = live.read_text()
    ops.stage(wiki, operation.id, YEAST)
    if change == "deleted":
        live.unlink()
    else:
        live.write_text("nothing")
    place = ops.drop(wiki, operation.id, YEAST)
    assert place == wiki.vault.staging(operation.id).parent / "earlier" / YEAST / "dropped-1.md"
    assert place.read_text() == before


def test_staging_that_is_a_link(wiki: Wiki) -> None:
    """Behind it are live pages, and no command may take one away or put one there."""
    operation = ops.begin(wiki, "ingest", SOURCE)
    staging = wiki.vault.staging(operation.id)
    staging.rmdir()
    staging.symlink_to(wiki.vault.wiki)
    for command in (lambda: ops.drop(wiki, operation.id, YEAST), lambda: ops.stage(wiki, operation.id, YEAST),
                    lambda: ops.check(wiki, operation.id)):
        with pytest.raises(WikiError, match="is missing: there is a link in its place"):
            command()
    assert wiki.vault.page(YEAST).read_text() == page(YEAST)


def test_a_draft_with_a_very_long_name_can_be_moved_aside(wiki: Wiki) -> None:
    slug = "entity-2026-01-02-" + "y" * 233
    wiki.vault.page(slug).write_text(page(slug))
    operation = ops.begin(wiki, "ingest", SOURCE)
    write_draft(wiki, operation, slug, "mine")
    assert [draft.read_text() for draft in ops.stage(wiki, operation.id, slug).earlier] == ["mine"]


def test_what_may_not_be_staged(wiki: Wiki) -> None:
    operation = ops.begin(wiki, "ingest", SOURCE)
    staging = wiki.vault.staging(operation.id)
    with pytest.raises(RefusedError, match="nothing is staged"):
        ops.check(wiki, operation.id)
    for name in ("index.md", "log.md", "notes.txt", "Concept-2026-01-01-x.md", "recipe-2026-01-01-x.md"):
        (staging / name).write_text(page(PROOFING), encoding="utf-8")
    (staging / "sub").mkdir()
    (staging / "sub" / f"{PROOFING}.md").write_text(page(PROOFING), encoding="utf-8")
    write_draft(wiki, operation, YEAST, page(YEAST))
    with pytest.raises(RefusedError) as caught:
        ops.check(wiki, operation.id)
    refusal = str(caught.value)
    assert refusal.count("not a page name") == 6
    assert f"{YEAST}: this page exists already" in refusal
    (staging / "link.md").symlink_to(wiki.vault.config)
    with pytest.raises(RefusedError, match=r"link\.md, which is not a normal file"):
        ops.check(wiki, operation.id)


def test_three_failed_rounds_end_the_operation_and_keep_the_drafts(wiki: Wiki) -> None:
    operation = ops.begin(wiki, "ingest", SOURCE)
    draft = write_draft(wiki, operation, PROOFING, "nonsense")
    for left in (2, 1):
        with pytest.raises(RefusedError, match=f"rounds left: {left}"):
            ops.check(wiki, operation.id)
    with pytest.raises(RefusedError, match="last round"):
        ops.check(wiki, operation.id)
    assert state.holder(wiki.vault) is None
    assert draft.is_file()
    assert results(wiki)[0]["reason"] == "3 failed rounds"


def test_staging_a_page(wiki: Wiki) -> None:
    operation = ops.begin(wiki, "ingest", SOURCE)
    assert ops.stage(wiki, operation.id, DERIVED).copy.read_bytes() == wiki.vault.page(DERIVED).read_bytes()
    with pytest.raises(RefusedError, match="already staged"):
        ops.stage(wiki, operation.id, DERIVED)
    for name in ("nobody", "../../llm-wiki", "index", ""):
        with pytest.raises(RefusedError, match="no page"):
            ops.stage(wiki, operation.id, name)


@pytest.mark.parametrize("damage", [b"{", b"[]", b"{}", b'{"id": "x"}'])
def test_a_damaged_lock_blocks_until_it_is_abandoned(wiki: Wiki, damage: bytes) -> None:
    ops.begin(wiki, "ingest", "x")
    wiki.vault.op_lock.write_bytes(damage)
    with pytest.raises(WikiError, match="damaged"):
        ops.begin(wiki, "ingest", "y")
    ops.abandon(wiki, "x", "damaged")
    ops.begin(wiki, "ingest", "y")


def test_an_empty_lock_is_a_begin_that_died(wiki: Wiki) -> None:
    wiki.vault.state.mkdir()
    wiki.vault.op_lock.touch()
    ops.begin(wiki, "ingest", "y")


def test_a_full_disk_changes_nothing(wiki: Wiki, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = wiki.vault
    before = vault.page(YEAST).read_bytes()
    real, count = Path.replace, 0

    def fail_third(self: Path, target: Path) -> Path:
        nonlocal count
        count += 1
        if count == 3:  # the journal, the first page, then this
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(self, target)

    monkeypatch.setattr(Path, "replace", fail_third)
    with pytest.raises(OSError, match="No space"), tx.writing(vault) as writer:
        writer.apply({vault.page(YEAST): Change(before, b"new"), vault.page(PROOFING): Change(None, b"new")}, DONE)
    assert vault.page(YEAST).read_bytes() == before
    assert not vault.page(PROOFING).exists()
    assert list(vault.transactions.iterdir()) == []


def unfinished(wiki: Wiki, changes: dict[Path, bytes | None]) -> Path:
    """Leave a write as a crash would: everything moved into place, but not final."""
    vault = wiki.vault
    vault.transactions.mkdir(parents=True)
    folder = vault.transactions / "abc"
    todo = [(path, Change(state.read_bytes(path), after)) for path, after in changes.items()]
    tx._prepare(vault, folder, todo)  # noqa: SLF001
    for number, (path, after) in enumerate(changes.items()):
        if after is None:
            path.replace(folder / f"removed-{number}")
        else:
            (folder / f"after-{number}").replace(path)
    return folder


def test_undoing_keeps_a_copy_of_what_somebody_typed_after_the_crash(wiki: Wiki) -> None:
    live = wiki.vault.page(YEAST)
    before = live.read_bytes()
    unfinished(wiki, {live: b"half", wiki.vault.page(PROOFING): b"half", wiki.vault.page(SOURCE): None})
    live.write_bytes(b"typed after the crash")
    (undone,) = tx.recover(wiki.vault)
    assert live.read_bytes() == before
    assert not wiki.vault.page(PROOFING).exists()
    assert wiki.vault.page(SOURCE).is_file()
    (copy,) = undone.kept
    assert copy.read_bytes() == b"typed after the crash"
    assert str(copy) in str(undone)
    assert tx.recover(wiki.vault) == []


def edit_during(monkeypatch: pytest.MonkeyPatch, module: object, name: str, action: Callable[[], object]) -> None:
    """Let somebody save a file right after this function of the tool has run."""
    real = getattr(module, name)

    def wrapped(*args: object, **options: object) -> object:
        result = real(*args, **options)
        monkeypatch.setattr(module, name, real)
        action()
        return result

    monkeypatch.setattr(module, name, wrapped)


@pytest.mark.parametrize("moment", [(pages, "load_all"), (validate, "check_set"), (tx, "_prepare")])
@pytest.mark.parametrize("which", ["changed page", "new page", "log"])
def test_what_somebody_types_during_a_commit_stays_where_it_is(
    wiki: Wiki, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], moment: tuple[object, str],
    which: str,
) -> None:
    vault = wiki.vault
    vault.log.write_text(log.TITLE, encoding="utf-8")
    operation = ops.begin(wiki, "ingest", SOURCE)
    ops.stage(wiki, operation.id, YEAST).copy.write_text(page(YEAST, body="mine"), encoding="utf-8")
    write_draft(wiki, operation, PROOFING, page(PROOFING))
    pass_checks(wiki, operation.id)
    edited = {"changed page": vault.page(YEAST), "new page": vault.page(PROOFING), "log": vault.log}[which]
    typed = f"{log.TITLE}\ntyped by hand\n".encode()
    before = {path: path.read_bytes() for path in vault.wiki.rglob("*.md")}
    edit_during(monkeypatch, *moment, lambda: edited.write_bytes(typed))
    if which == "log" and moment[1] == "check_set":  # the log is read after this, so the line is simply kept
        ops.commit(wiki, operation.id)
        assert vault.log.read_bytes().startswith(typed)
        return
    with pytest.raises(RefusedError, match="edited just now; nothing was changed"):
        ops.commit(wiki, operation.id)
    assert {path: path.read_bytes() for path in vault.wiki.rglob("*.md")} == {**before, edited: typed}
    assert not vault.conflicts.exists()
    assert capsys.readouterr().err == ""


def test_a_failed_write_names_the_copy_of_an_edit_it_had_to_move(
    wiki: Wiki, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    live, other = wiki.vault.page(YEAST), wiki.vault.page(SOURCE)
    before, other_before = live.read_bytes(), other.read_bytes()

    def fail(_: Path) -> None:
        live.write_bytes(b"typed after it was replaced")
        monkeypatch.undo()
        raise OSError(errno.EIO, "disk trouble")

    with tx.writing(wiki.vault) as writer:
        monkeypatch.setattr(state, "sync_folder", state.sync_folder)
        real = tx._prepare  # noqa: SLF001

        def prepare_then_break(*args: Any) -> None:
            real(*args)
            monkeypatch.setattr(state, "sync_folder", fail)

        monkeypatch.setattr(tx, "_prepare", prepare_then_break)
        with pytest.raises(OSError, match="disk trouble"):
            writer.apply({live: Change(before, b"new"), other: Change(other_before, None)}, DONE)
    assert (live.read_bytes(), other.read_bytes()) == (before, other_before)
    (copy,) = wiki.vault.conflicts.iterdir()
    assert copy.read_bytes() == b"typed after it was replaced"
    assert str(copy) in capsys.readouterr().err


def test_undoing_leaves_files_alone_that_were_never_touched(wiki: Wiki) -> None:
    vault = wiki.vault
    changes = {vault.page(YEAST): b"half", vault.page(SOURCE): None}
    vault.transactions.mkdir(parents=True)
    tx._prepare(vault, vault.transactions / "abc",  # noqa: SLF001
                [(path, Change(path.read_bytes(), new)) for path, new in changes.items()])
    for path in changes:
        path.write_bytes(b"typed after the crash")
    (undone,) = tx.recover(vault)
    assert (undone.files, undone.kept) == ([], [])
    assert {path.read_bytes() for path in changes} == {b"typed after the crash"}


def test_undoing_works_when_a_folder_is_gone_or_a_name_is_very_long(wiki: Wiki) -> None:
    vault = wiki.vault
    derived, long = vault.page(DERIVED), vault.page("concept-2026-01-02-" + "a" * 230)
    before = derived.read_bytes()
    unfinished(wiki, {derived: b"half", long: b"half"})
    shutil.rmtree(vault.derived)
    long.write_bytes(b"typed after the crash")
    (undone,) = tx.recover(vault)
    assert derived.read_bytes() == before
    assert not long.exists()
    assert undone.kept[0].read_bytes() == b"typed after the crash"


@pytest.mark.parametrize("command", [tx.recover, lambda vault: ops.begin(state.open_wiki(vault.root), "lint", "x")])
def test_a_running_write_is_never_undone_by_somebody_else(wiki: Wiki, command: Callable[[Vault], object]) -> None:
    live = wiki.vault.page(YEAST)
    wiki.vault.state.mkdir()
    with keeper.writing(wiki.vault):
        folder = unfinished(wiki, {live: b"half"})
        other = threading.Thread(target=command, args=(wiki.vault,))
        other.start()
        other.join(0.3)
        assert other.is_alive()
        assert live.read_bytes() == b"half"
        (folder / tx.JOURNAL).unlink()  # the running write ends well
    other.join(10)
    assert live.read_bytes() == b"half"


def test_a_commit_checks_the_pages_again(wiki: Wiki) -> None:
    operation = ops.begin(wiki, "ingest", SOURCE)
    draft = write_draft(wiki, operation, PROOFING, page(PROOFING, body=f"[[{YEAST}]]"))
    pass_checks(wiki, operation.id)
    text = wiki.vault.page(YEAST).read_bytes()
    wiki.vault.page(YEAST).unlink()
    with pytest.raises(RefusedError, match="does not exist"):
        ops.commit(wiki, operation.id)
    wiki.vault.page(YEAST).write_bytes(text)
    renamed = draft.rename(draft.with_name("concept-2026-01-02-other.md"))
    with pytest.raises(RefusedError, match="staging changed"):
        ops.commit(wiki, operation.id)
    renamed.rename(draft)
    ops.commit(wiki, operation.id)


def test_a_page_that_cannot_be_read_does_not_stop_other_commits(wiki: Wiki) -> None:
    for number, summary in enumerate(('"\\ud83d"', "!!int", "*x", "[")):
        slug = f"concept-2026-01-0{number + 1}-odd"
        wiki.vault.page(slug).write_text(page(slug, index_summary=summary), encoding="utf-8")
    operation = ops.begin(wiki, "ingest", "caf\udce9.pdf")
    write_draft(wiki, operation, PROOFING, page(PROOFING))
    pass_checks(wiki, operation.id)
    ops.commit(wiki, operation.id)
    assert wiki.vault.index.read_text().count("cannot be read") == 4


def test_staging_that_fails_half_way_leaves_no_draft(wiki: Wiki, monkeypatch: pytest.MonkeyPatch) -> None:
    operation = ops.begin(wiki, "ingest", SOURCE)
    real = state.write_new

    def half(path: Path, data: bytes, mode: int = 0o666) -> None:
        real(path, data[: len(data) // 2], mode)
        if not (path.name.startswith(".op.json.") and path.name.endswith(".tmp")):
            raise OSError(errno.ENOSPC, "No space left on device")
        path.write_bytes(data)

    monkeypatch.setattr(state, "write_new", half)
    with pytest.raises(OSError, match="No space"):
        ops.stage(wiki, operation.id, YEAST)
    monkeypatch.undo()
    assert ops.stage(wiki, operation.id, YEAST).copy.read_bytes() == wiki.vault.page(YEAST).read_bytes()


@pytest.mark.parametrize("field", ["base", "passed", "failed_rounds"])
def test_a_damaged_operation_record_can_be_abandoned(wiki: Wiki, field: str) -> None:
    operation = ops.begin(wiki, "ingest", SOURCE)
    record = wiki.vault.staging(operation.id).parent / "op.json"
    record.write_text(json.dumps({**json.loads(record.read_text()), field: None}))
    with pytest.raises(WikiError, match="damaged; abandon"):
        ops.check(wiki, operation.id)
    ops.abandon(wiki, operation.id, "damaged")


def test_the_next_command_undoes_a_crash_and_says_so(wiki: Wiki, capsys: pytest.CaptureFixture[str]) -> None:
    live = wiki.vault.page(YEAST)
    before = live.read_bytes()
    unfinished(wiki, {live: b"half"})
    live.write_bytes(b"typed after the crash")
    ops.begin(wiki, "ingest", "x")
    assert live.read_bytes() == before
    said = capsys.readouterr().err
    assert "undid unfinished write abc" in said
    assert str(wiki.vault.conflicts) in said


def test_stray_files_among_the_operations_do_no_harm(wiki: Wiki, tmp_path: Path) -> None:
    wiki.vault.ops.mkdir(parents=True)
    (wiki.vault.ops / ".DS_Store").touch()
    keep = tmp_path / "mine"
    keep.mkdir()
    (wiki.vault.ops / "link").symlink_to(keep)
    ops.begin(wiki, "ingest", "x")
    assert keep.is_dir()


def test_a_damaged_journal_stops_everything_and_deletes_nothing(wiki: Wiki) -> None:
    folder = unfinished(wiki, {wiki.vault.page(YEAST): b"half"})
    journal = (folder / tx.JOURNAL).read_text()
    for damaged in ("{", journal.replace("wiki/", "wiki\\u0000/"), '{"files": 5}',
                    journal.replace("wiki/", "../wiki/"), journal.replace("wiki/", "/wiki/")):
        (folder / tx.JOURNAL).write_text(damaged)
        with pytest.raises(WikiError, match="damaged"):
            tx.recover(wiki.vault)
        assert (folder / "before-0").is_file()
    (folder / tx.JOURNAL).write_text(journal)
    (folder / "before-0").write_text("damaged")
    with pytest.raises(WikiError, match="cannot undo"):
        ops.begin(wiki, "ingest", "x")


def test_a_write_keeps_file_permissions_and_refuses_links(wiki: Wiki, tmp_path: Path) -> None:
    live = wiki.vault.page(YEAST)
    live.chmod(0o640)
    with tx.writing(wiki.vault) as writer:
        writer.apply({live: Change(live.read_bytes(), b"new")}, DONE)
        assert live.stat().st_mode & 0o777 == 0o640
        outside = tmp_path / "outside.md"
        outside.write_text("mine")
        live.unlink()
        live.symlink_to(outside)
        with pytest.raises(RefusedError, match="link to another file"):
            writer.apply({live: Change(b"mine", b"new")}, DONE)
    assert outside.read_text() == "mine"


def test_the_recover_command(wiki: Wiki) -> None:
    command = [sys.executable, "-m", "llm_wiki", "recover"]
    environment = {**os.environ, "PYTHONPATH": str(SRC)}

    def run(folder: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(command, cwd=folder, env=environment, check=False, capture_output=True, text=True)

    unfinished(wiki, {wiki.vault.page(YEAST): b"half"})
    done = run(wiki.vault.derived)
    assert (done.returncode, done.stderr) == (0, "")
    assert done.stdout == f"undid unfinished write abc: wiki/{YEAST}.md\n"
    assert "nothing to recover" in run(wiki.vault.root).stdout
    assert "nothing to recover" in run(wiki.vault.root.parent).stdout
    elsewhere = wiki.vault.root.parent / "elsewhere"
    elsewhere.mkdir()
    lost = run(elsewhere)
    assert (lost.returncode, lost.stdout) == (2, "")
    assert lost.stderr.startswith("llm-wiki: no wiki here")


def test_exit_codes(wiki: Wiki, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(wiki.vault.root)
    assert cli.main(["recover"]) == 0
    monkeypatch.setattr(keeper, "WAIT_TO_WRITE", 0)
    for error, code in ((RefusedError("no", ["why"]), 1), (WikiError("broken"), 2), (PermissionError("denied"), 2),
                        (KeyError("a bug"), 2)):
        def fail(_: object, error: Exception = error) -> None:
            raise error
        monkeypatch.setattr(tx, "recover", fail)
        assert cli.main(["recover"]) == code
        assert "llm-wiki: " in capsys.readouterr().err
    with pytest.raises(SystemExit) as caught:
        cli.main(["nonsense"])
    assert caught.value.code == 2
