"""Undoing a write while people edit the same files, and the record of `op stage`."""

from __future__ import annotations

import os
import signal
import stat
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import DONE, SOURCE, YEAST, page
from test_crash import Snapshot, content, every_step

from llm_wiki import ops, state, tx
from llm_wiki.errors import RefusedError
from llm_wiki.state import Wiki


def crash_just_before_the_commit_is_final(wiki: Wiki, changes: tx.Changes) -> None:
    """Run the real apply in a child that is killed when every file is in place and the journal is about to go."""
    child = os.fork()
    if child == 0:
        unlink = Path.unlink

        def die(self: Path, missing_ok: bool = False) -> None:  # noqa: FBT001, FBT002 - pathlib's signature
            if self.name == tx.JOURNAL:
                os.kill(os.getpid(), signal.SIGKILL)
            unlink(self, missing_ok=missing_ok)

        try:
            Path.unlink = die  # type: ignore[method-assign]
            with tx.writing(wiki.vault) as writer:
                writer.apply(changes, DONE)
        finally:
            os._exit(1)
    assert os.WIFSIGNALED(os.waitpid(child, 0)[1])


def half(path: Path) -> tx.Change:
    return tx.Change(path.read_bytes(), b"half")


def copies(wiki: Wiki) -> list[bytes]:
    folder = wiki.vault.conflicts
    return [path.read_bytes() for path in folder.iterdir() if not path.name.startswith(".")] if folder.is_dir() else []


def test_a_deleted_page_that_somebody_wrote_again_comes_back_and_the_new_text_is_kept(wiki: Wiki) -> None:
    live = wiki.vault.page(YEAST)
    old = live.read_bytes()
    crash_just_before_the_commit_is_final(wiki, {live: tx.Change(old, None)})
    assert not live.exists()
    live.write_bytes(b"written again by hand")
    (undone,) = tx.recover(wiki.vault)
    assert live.read_bytes() == old
    assert copies(wiki) == [b"written again by hand"]
    assert len(undone.kept) == 1


def test_an_edit_between_an_interrupted_undo_and_the_next_one_is_kept_too(wiki: Wiki) -> None:
    pages = [wiki.vault.page(YEAST), wiki.vault.page(SOURCE)]
    old = content(wiki)
    crash_just_before_the_commit_is_final(wiki, {path: half(path) for path in pages})
    for path in pages:
        path.write_bytes(path.read_bytes() + b" first words")
    snapshot = Snapshot(wiki)
    kills = 0
    for step in every_step(lambda: tx.recover(wiki.vault), snapshot.restore):
        kills += 1
        for path in pages:
            path.write_bytes(path.read_bytes() + b" second words")
        undone = tx.recover(wiki.vault)
        if undone:  # otherwise the first undo was complete, and the second words are an ordinary edit
            assert content(wiki) == old, f"not undone after a kill at step {step}"
            kept = copies(wiki)
            for words in (b"first words", b"second words"):
                assert sum(words in text for text in kept) >= len(pages), f"{words!r} are gone after step {step}"
    assert kills > 50


def test_an_undo_moves_a_file_into_place_that_is_on_the_disk(wiki: Wiki, monkeypatch: pytest.MonkeyPatch) -> None:
    live = wiki.vault.page(YEAST)
    crash_just_before_the_commit_is_final(wiki, {live: half(live)})
    events: list[str] = []
    names: dict[int, str] = {}
    open_, sync, replace, unlink = os.open, os.fsync, Path.replace, Path.unlink

    def log_open(path: Path, flags: int, mode: int = 0o777, **options: int) -> int:
        fd = open_(path, flags, mode, **options)
        names[fd] = Path(path).name
        return fd

    def log_sync(fd: int) -> None:
        events.append(f"sync {names[fd]}")
        sync(fd)

    def log_replace(self: Path, target: Path) -> Path:
        events.append(f"move {self.name} to {target.name}")
        return replace(self, target)

    def log_unlink(self: Path, missing_ok: bool = False) -> None:  # noqa: FBT001, FBT002 - pathlib's signature
        events.append(f"delete {self.name}")
        unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(os, "open", log_open)
    monkeypatch.setattr(os, "fsync", log_sync)
    monkeypatch.setattr(Path, "replace", log_replace)
    monkeypatch.setattr(Path, "unlink", log_unlink)
    tx.recover(wiki.vault)
    order = [events.index(event) for event in (
        "sync restoring-0", f"move restoring-0 to {live.name}", "sync wiki", "delete tx.json")]
    assert order == sorted(order)


def test_an_undo_keeps_the_permissions_of_a_file(wiki: Wiki) -> None:
    live = wiki.vault.page(YEAST)
    live.chmod(0o600)
    crash_just_before_the_commit_is_final(wiki, {live: half(live)})
    tx.recover(wiki.vault)
    assert stat.S_IMODE(live.stat().st_mode) == 0o600


def test_the_record_of_an_operation_is_replaced_whole(wiki: Wiki) -> None:
    operation = ops.begin(wiki, "ingest", "x")
    record = wiki.vault.staging(operation.id).with_name("op.json")
    before = record.with_name("before.json")
    os.link(record, before)
    text = before.read_bytes()
    ops.stage(wiki, operation.id, YEAST)
    assert record.read_bytes() != text
    assert before.read_bytes() == text, "the record was written over in place, so a crash can cut it off"


def test_a_stage_killed_at_any_line_can_be_repeated(wiki: Wiki) -> None:
    operation = ops.begin(wiki, "ingest", "x")
    copy = wiki.vault.staging(operation.id) / f"{YEAST}.md"
    snapshot = Snapshot(wiki)
    kills = 0
    for step in every_step(lambda: ops.stage(wiki, operation.id, YEAST), snapshot.restore):
        kills += 1
        assert YEAST in state.load_operation(wiki.vault, operation.id).base or not copy.exists(), f"step {step}"
        if not copy.exists():
            assert ops.stage(wiki, operation.id, YEAST).earlier == []
        assert copy.read_bytes() == wiki.vault.page(YEAST).read_bytes()
        copy.write_text(page(YEAST, body="More."), encoding="utf-8")
        ops.check(wiki, operation.id)
    assert kills > 10


@pytest.mark.parametrize("edited_before", [False, True])
def test_a_text_saved_while_an_undo_runs_is_kept(
    wiki: Wiki, monkeypatch: pytest.MonkeyPatch, edited_before: bool,  # noqa: FBT001 - a test parameter
) -> None:
    live = wiki.vault.page(YEAST)
    old = live.read_bytes()
    crash_just_before_the_commit_is_final(wiki, {live: half(live)})
    if edited_before:
        live.write_bytes(b"first words")
    write_new: Callable[..., None] = state.write_new
    saved: list[int] = []

    def save_after_the_second_copy(path: Path, data: bytes, mode: int = 0o666) -> None:
        write_new(path, data, mode)
        if path.name.startswith("restoring-") and not saved:
            saved.append(live.write_bytes(b"second words"))

    monkeypatch.setattr(state, "write_new", save_after_the_second_copy)
    (undone,) = tx.recover(wiki.vault)
    assert saved
    assert live.read_bytes() == old
    # What a person replaced himself need not be kept, but what he saved last must be.
    assert b"second words" in copies(wiki)
    assert undone.kept


@pytest.mark.parametrize("after", [b"half", None])
def test_a_page_the_write_had_not_reached_stays_deleted(wiki: Wiki, after: bytes | None) -> None:
    live = wiki.vault.page(YEAST)
    folder = wiki.vault.transactions / "abc"
    wiki.vault.transactions.mkdir(parents=True)
    tx._prepare(wiki.vault, folder, [(live, tx.Change(live.read_bytes(), after))])  # noqa: SLF001
    live.unlink()
    (undone,) = tx.recover(wiki.vault)
    assert not live.exists()
    assert undone.files == []


def test_a_page_deleted_while_a_commit_refuses_stays_deleted(wiki: Wiki, monkeypatch: pytest.MonkeyPatch) -> None:
    live = wiki.vault.page(YEAST)
    prepare = tx._prepare  # noqa: SLF001

    def delete_after_the_copies(*arguments: object) -> None:
        prepare(*arguments)  # type: ignore[arg-type]
        live.unlink()

    monkeypatch.setattr(tx, "_prepare", delete_after_the_copies)
    with tx.writing(wiki.vault) as writer, pytest.raises(RefusedError, match="edited just now"):
        writer.apply({live: half(live)}, DONE)
    assert not live.exists()


def test_a_page_deleted_just_before_the_copies_are_made_is_refused_too(
    wiki: Wiki, monkeypatch: pytest.MonkeyPatch,
) -> None:
    live = wiki.vault.page(YEAST)
    prepare = tx._prepare  # noqa: SLF001

    def delete_before_the_copies(*arguments: object) -> None:
        live.unlink()
        prepare(*arguments)  # type: ignore[arg-type]

    monkeypatch.setattr(tx, "_prepare", delete_before_the_copies)
    with tx.writing(wiki.vault) as writer, pytest.raises(RefusedError, match="edited just now"):
        writer.apply({live: half(live)}, DONE)
    assert not live.exists()
    assert tx.recover(wiki.vault) == []


def test_a_draft_in_the_way_is_never_forgotten_after_a_kill(wiki: Wiki) -> None:
    operation = ops.begin(wiki, "ingest", "x")
    copy = ops.stage(wiki, operation.id, YEAST).copy
    draft = page(YEAST, body="the draft")
    copy.write_text(draft, encoding="utf-8")
    live = wiki.vault.page(YEAST)
    live.write_text(page(YEAST, body="typed by hand"), encoding="utf-8")
    snapshot = Snapshot(wiki)
    kills = moved = 0
    for step in every_step(lambda: ops.stage(wiki, operation.id, YEAST), snapshot.restore):
        kills += 1
        with pytest.raises(RefusedError, match=r"run `op stage` again|put the changes into the staged copy"):
            ops.check(wiki, operation.id)
        if copy.exists() and copy.read_bytes() == live.read_bytes():
            with pytest.raises(RefusedError, match="put the changes of") as refusal:
                ops.stage(wiki, operation.id, YEAST)
            folder = copy.parent.parent / "earlier" / YEAST
            earlier = [path for path in folder.iterdir() if str(path) in str(refusal.value)]
        else:
            moved += not copy.exists()
            earlier = ops.stage(wiki, operation.id, YEAST).earlier
        assert [path.read_text(encoding="utf-8") for path in earlier] == [draft], f"step {step}"
        assert copy.read_bytes() == live.read_bytes()
    assert kills > 10
    assert moved > 1


def test_a_stage_killed_at_any_line_never_undoes_a_hand_edit(wiki: Wiki) -> None:
    operation = ops.begin(wiki, "ingest", "x")
    copy = ops.stage(wiki, operation.id, YEAST).copy  # nobody writes in it
    live = wiki.vault.page(YEAST)
    live.write_text(page(YEAST, body="typed by hand"), encoding="utf-8")
    snapshot = Snapshot(wiki)
    kills = 0
    for step in every_step(lambda: ops.stage(wiki, operation.id, YEAST), snapshot.restore):
        kills += 1
        old = copy.exists() and copy.read_bytes() != live.read_bytes()
        if old:
            base = state.load_operation(wiki.vault, operation.id).base[YEAST]
            assert base != state.sha256(live.read_bytes()), f"an old copy passes for a new one after step {step}"
        if old or not copy.exists():
            assert ops.stage(wiki, operation.id, YEAST).earlier == []
        assert copy.read_bytes() == live.read_bytes()
    assert kills > 10
