"""Kill the tool at every line it runs, then recover: the wiki is as before or as after, never a mix."""

from __future__ import annotations

import json
import os
import shutil
import signal
import sys
import traceback
from collections.abc import Callable, Iterator
from contextlib import suppress
from pathlib import Path
from types import FrameType
from typing import Any

import pytest
from conftest import DERIVED, PROOFING, SOURCE, YEAST, page

from llm_wiki import keeper, ops, pages, state, tx
from llm_wiki.errors import RefusedError
from llm_wiki.lint import apply, findings, passes
from llm_wiki.lint.apply import Choice
from llm_wiki.state import Wiki

# Deleting folders happens in shutil, so a crash in there counts too.
TRACED = {tx.__file__, state.__file__, keeper.__file__, ops.__file__, shutil.__file__}
Files = dict[str, bytes]
SECOND = "derived-2026-01-03-salt"


def killed_at(step: int, action: Callable[[], object]) -> bool:
    """Run the action in a child that is killed before its step-th line. Return False if it got to the end."""
    child = os.fork()
    if child == 0:
        left = step

        def trace(frame: FrameType, event: str, _: Any) -> Any:
            nonlocal left
            if frame.f_code.co_filename not in TRACED:
                return None
            if event == "line":
                left -= 1
                if left == 0:
                    os.kill(os.getpid(), signal.SIGKILL)
            return trace

        code = 1
        try:
            sys.settrace(trace)
            action()
            sys.settrace(None)
            code = 0
        except BaseException:  # noqa: BLE001 - a child must never return into pytest
            sys.settrace(None)
            traceback.print_exc()
        finally:
            os._exit(code)
    status = os.waitpid(child, 0)[1]
    if os.WIFSIGNALED(status):
        assert os.WTERMSIG(status) == signal.SIGKILL
        return True
    assert os.WEXITSTATUS(status) == 0, "the action failed by itself"
    return False


def every_step(action: Callable[[], object], reset: Callable[[], None], stride: int = 1) -> Iterator[int]:
    step = 1
    while True:
        reset()
        if not killed_at(step, action):
            return
        yield step
        step += stride


def files_in(folder: Path) -> Files:
    return {str(path.relative_to(folder)): path.read_bytes() for path in sorted(folder.rglob("*")) if path.is_file()}


def content(wiki: Wiki) -> Files:
    """Everything a commit may change. `ready` stops the clock, so two commits write the same bytes."""
    files = files_in(wiki.vault.wiki)
    files |= {f".custody/{name}": data for name, data in files_in(wiki.vault.ops_ledger.parent).items()}
    files.pop(".state/ledger.lock", None)
    return files


@pytest.fixture
def ready(wiki: Wiki, monkeypatch: pytest.MonkeyPatch) -> tuple[Wiki, str]:
    """An operation with one new and one changed page that passed its checks."""
    moment = wiki.now()
    monkeypatch.setattr(Wiki, "now", lambda _: moment)
    operation = ops.begin(wiki, "ingest", SOURCE)
    copy = ops.stage(wiki, operation.id, YEAST).copy
    copy.write_text(page(YEAST, body=f"More. [[{PROOFING}]]"), encoding="utf-8")
    copy.with_name(f"{PROOFING}.md").write_text(page(PROOFING), encoding="utf-8")
    ops.check(wiki, operation.id)
    pass_verify(wiki, operation.id)
    return wiki, operation.id


def pass_verify(wiki: Wiki, op_id: str) -> None:
    operation = state.load_operation(wiki.vault, op_id)
    operation.passed[ops.VERIFY] = state.digest(state.staged_files(wiki.vault, op_id))
    state.save_operation(wiki.vault, operation)


class Snapshot:
    def __init__(self, wiki: Wiki) -> None:
        self.root = wiki.vault.root
        self.copy = self.root.with_name("snapshot")
        shutil.copytree(self.root, self.copy)

    def restore(self) -> None:
        shutil.rmtree(self.root)
        shutil.copytree(self.copy, self.root)


def test_a_commit_killed_at_any_line_is_all_or_nothing(ready: tuple[Wiki, str]) -> None:
    wiki, op_id = ready
    vault = wiki.vault

    def also() -> tx.Changes:
        return {vault.sources_ledger: tx.Change(None, b'{"a": 1}\n')}

    def commit() -> None:
        ops.commit(wiki, op_id, also=also)

    snapshot = Snapshot(wiki)
    old = content(wiki)
    commit()
    new = content(wiki)
    assert {name for name in new if new[name] != old.get(name)} == {
        f"{YEAST}.md", f"{PROOFING}.md", "index.md", "log.md",
        ".state/sources.json", ".state/pages.json", ".state/history.json", ".custody/ops.jsonl",
    }
    assert set(old) - set(new) == {".state/op-lock.json"}
    outcomes, unfinished = [], 0
    for step in every_step(commit, snapshot.restore):
        unfinished += len(tx.recover(vault))
        found = content(wiki)
        assert found in (old, new), f"a mix after a kill at step {step}"
        outcomes.append(found == new)
        if found == old:
            assert vault.staging(op_id).is_dir(), f"the drafts are gone after a kill at step {step}"
    # Old up to one point and new from there on, and the test did reach the dangerous middle.
    assert outcomes == sorted(outcomes)
    assert outcomes[0] is False
    assert outcomes[-1] is True
    assert unfinished > 20


def test_after_a_crash_the_same_commit_can_be_run_again(ready: tuple[Wiki, str]) -> None:
    wiki, op_id = ready
    snapshot = Snapshot(wiki)
    ops.commit(wiki, op_id)
    new = content(wiki)
    for _ in every_step(lambda: ops.commit(wiki, op_id), snapshot.restore, stride=7):
        # `commit` undoes the unfinished write first. If the write was final, only leftovers remain and it refuses.
        with suppress(RefusedError):
            ops.commit(wiki, op_id)
        assert content(wiki) == new


def test_a_recovery_killed_at_any_line_can_be_repeated(ready: tuple[Wiki, str]) -> None:
    wiki, op_id = ready
    old = content(wiki)
    snapshot = Snapshot(wiki)
    halfway = None
    for step in every_step(lambda: ops.commit(wiki, op_id), snapshot.restore):
        changed = wiki.vault.page(YEAST).read_bytes() != old[f"{YEAST}.md"]
        if changed and wiki.vault.log.exists() and not (wiki.vault.pages_ledger).exists():
            halfway = step
            break
    assert halfway
    shutil.rmtree(snapshot.copy)
    halfway_state = Snapshot(wiki)
    kills = 0
    for step in every_step(lambda: tx.recover(wiki.vault), halfway_state.restore):
        kills += 1
        tx.recover(wiki.vault)
        assert content(wiki) == old, f"a mix after a kill at step {step} of the recovery"
    assert kills > 50

    # Again, with a page and the index edited by hand after the crash. No kill may lose those words.
    halfway_state.restore()
    shutil.rmtree(halfway_state.copy)
    typed = {wiki.vault.page(YEAST): b"typed in the page", wiki.vault.index: b"typed in the index"}
    for path, text in typed.items():
        path.write_bytes(text)
    edited = Snapshot(wiki)
    for step in every_step(lambda: tx.recover(wiki.vault), edited.restore, stride=2):
        undone = tx.recover(wiki.vault)
        assert content(wiki) == old, f"a mix after a kill at step {step} of the recovery"
        copies = {path.read_bytes() for path in wiki.vault.conflicts.iterdir() if not path.name.startswith(".")}
        assert copies == set(typed.values())
        # Unless the first run got to the end, the second one names every copy.
        assert not undone or len(undone[0].kept) == 2


def test_a_begin_or_abandon_killed_at_any_line_leaves_a_usable_wiki(wiki: Wiki) -> None:
    snapshot = Snapshot(wiki)
    for _ in every_step(lambda: ops.begin(wiki, "ingest", "x"), snapshot.restore):
        holder = state.holder(wiki.vault)
        if holder:  # the lock names an operation that can be used and ended
            state.load_operation(wiki.vault, holder.id)
            ops.abandon(wiki, holder.id, "killed")
        ops.begin(wiki, "ingest", "y")
    shutil.rmtree(snapshot.copy)
    snapshot.restore = Snapshot(wiki).restore  # type: ignore[method-assign]
    holder = state.holder(wiki.vault)
    assert holder
    for _ in every_step(lambda: ops.abandon(wiki, holder.id, "stop"), snapshot.restore):
        tx.recover(wiki.vault)
        assert bool(state.holder(wiki.vault)) == (b"stop" not in (state.read_bytes(wiki.vault.ops_ledger) or b""))


def test_everything_is_on_the_disk_before_the_first_live_file_changes(
    ready: tuple[Wiki, str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SIGKILL cannot show a power cut, so check the order of the writes instead."""
    wiki, op_id = ready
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
        events.append(f"move {target.name}")
        return replace(self, target)

    def log_unlink(self: Path, missing_ok: bool = False) -> None:  # noqa: FBT001, FBT002 - pathlib's signature
        events.append(f"delete {self.name}")
        unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(os, "open", log_open)
    monkeypatch.setattr(os, "fsync", log_sync)
    monkeypatch.setattr(Path, "replace", log_replace)
    monkeypatch.setattr(Path, "unlink", log_unlink)
    ops.commit(wiki, op_id)
    journal, first = events.index("move tx.json"), events.index(f"move {PROOFING}.md")
    folder = events[journal + 1].removeprefix("sync ")
    # Seven files: two pages, index, log, the ledgers of pages and results, and the lock. Only the changed page
    # and the lock existed before, and the lock is only deleted.
    copies = {event for event in events if event.startswith(("sync before-", "sync after-"))}
    assert copies == {"sync before-1", "sync before-7", *(f"sync after-{number}" for number in range(7))}
    assert copies <= set(events[:journal])
    assert {f"sync {folder}", "sync tx"} <= set(events[:journal])
    assert any(event.startswith("sync .tx.json.") and event.endswith(".tmp") for event in events[:journal])
    assert events[journal + 1] == f"sync {folder}"
    assert journal + 1 < first
    done = events.index("delete tx.json")
    assert {"sync wiki", "sync .state"} <= set(events[first:done])
    assert events[done - 1].startswith("sync ")
    assert events[done + 1] == f"sync {folder}"


def test_a_recovery_is_on_the_disk_before_its_journal_goes(
    ready: tuple[Wiki, str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    wiki, _ = ready
    live = wiki.vault.page(YEAST)
    folder = wiki.vault.transactions / "abc"
    wiki.vault.transactions.mkdir()
    tx._prepare(wiki.vault, folder, [(live, tx.Change(live.read_bytes(), b"half"))])  # noqa: SLF001
    (folder / "after-0").replace(live)
    synced: list[Path] = []
    unlink = Path.unlink

    def check_first(self: Path, missing_ok: bool = False) -> None:  # noqa: FBT001, FBT002 - pathlib's signature
        if self.name == tx.JOURNAL:
            assert wiki.vault.wiki in synced
        unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(state, "sync_folder", synced.append)
    monkeypatch.setattr(Path, "unlink", check_first)
    assert len(tx.recover(wiki.vault)) == 1
    assert not folder.exists()


# A lint pass: a repair, the list of what was found and the log go together.


@pytest.fixture
def linted(wiki: Wiki, monkeypatch: pytest.MonkeyPatch) -> tuple[Wiki, str]:
    """A pass with two repairs that wait: an answer goes, and a page gets a draft that its verifier has passed."""
    moment = wiki.now()
    monkeypatch.setattr(Wiki, "now", lambda _: moment)
    many = [f"source-kim{year}-rye" for year in range(2015, 2021)]
    rest = "[" + ", ".join(f'"[[{slug}]]"' for slug in many) + "]"
    texts = {**{slug: page(slug) for slug in many}, DERIVED: page(DERIVED, sources=rest),
             SECOND: page(SECOND, sources=rest), YEAST: page(YEAST, body="a\n\nb", drop="tags")}
    for slug, text in texts.items():
        wiki.vault.page(slug).write_text(text)
    ledger = {slug: state.sha256(path.read_bytes()) for slug, path in pages.files(wiki.vault).items()}
    wiki.vault.state.mkdir(exist_ok=True)
    wiki.vault.pages_ledger.write_bytes(state.dump_json(ledger))
    operation, _ = passes.begin(wiki)
    this = passes.look(wiki, operation.id)
    numbers = {finding.kind: finding.number for finding in this.open()}
    assert (numbers["form"], numbers["near-duplicate"]) == (2, 3)
    apply.automatic(wiki, operation.id)
    ops.stage(wiki, operation.id, YEAST).copy.write_text(page(YEAST, body="a\n\nb"))
    ops.check(wiki, operation.id)
    staged = state.digest(state.staged_files(wiki.vault, operation.id))
    record = state.load_operation(wiki.vault, operation.id)
    record.verdicts[f"neutrality-auditor {staged}"] = "CLEAN"
    record.passed[ops.VERIFY] = staged
    state.save_operation(wiki.vault, record)
    folder = wiki.vault.staging(operation.id).parent / "verdicts"
    folder.mkdir()
    (folder / f"neutrality-auditor-{staged[:12]}.json").write_text(
        json.dumps({"agent": "neutrality-auditor", "verdict": "CLEAN", "findings": []}))
    return wiki, operation.id


@pytest.mark.parametrize(("number", "choice"), [(2, Choice()), (3, Choice(delete=[SECOND]))])
def test_a_repair_killed_at_any_line_is_all_or_nothing(
    linted: tuple[Wiki, str], monkeypatch: pytest.MonkeyPatch, number: int, choice: Choice,
) -> None:
    wiki, op_id = linted
    monkeypatch.setattr(sys.modules[__name__], "TRACED", {
        tx.__file__, state.__file__, keeper.__file__, apply.__file__, passes.__file__})

    def repair() -> None:
        apply.approved(wiki, op_id, [number], choice)

    def there() -> tuple[Files, str]:
        return content(wiki), findings.load(wiki.vault, op_id).find(number).state

    snapshot = Snapshot(wiki)
    old = there()
    repair()
    new = there()
    assert (old[1], new[1]) == (findings.OPEN, findings.DONE)
    seen = []
    for step in every_step(repair, snapshot.restore, stride=5):
        tx.recover(wiki.vault)
        found = there()
        assert found in (old, new), f"a mix after a kill at step {step}"
        seen.append(found == new)
        if found == old:
            repair()
            assert there() == new, f"the pass cannot go on after a kill at step {step}"
        passes.look(wiki, op_id)
        if number != 2:
            ops.drop(wiki, op_id, YEAST)  # the draft of the other item
        passes.finish(wiki, op_id)
        assert state.holder(wiki.vault) is None
    assert {True, False} == set(seen)


def test_a_pass_killed_while_it_ends(linted: tuple[Wiki, str]) -> None:
    wiki, op_id = linted
    ops.drop(wiki, op_id, YEAST)
    snapshot = Snapshot(wiki)
    old = content(wiki)
    passes.finish(wiki, op_id)
    new = content(wiki)
    for step in every_step(lambda: passes.finish(wiki, op_id), snapshot.restore, stride=5):
        tx.recover(wiki.vault)
        assert content(wiki) in (old, new), f"a mix after a kill at step {step}"
        if content(wiki) == old:
            passes.finish(wiki, op_id)
        passes.begin(wiki)
