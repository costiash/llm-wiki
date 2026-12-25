"""Who holds which lock, in which order, and that no lock outlives a crash."""

from __future__ import annotations

import fcntl
import os
import signal
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from llm_wiki import cli, keeper, ops, protocol
from llm_wiki.ask import record
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.protocol import BATCH_LOCK, LOCKS, OPERATION_LOCK, QUESTION_LOCK, WRITE_LOCK, Lock, ProtocolError
from llm_wiki.state import Wiki

DOCS = Path(__file__).parents[1] / "docs" / "protocol.md"
ASK = "20260102-030405-abcdef"
BY_PROGRAMS = (BATCH_LOCK, QUESTION_LOCK, WRITE_LOCK)


@pytest.fixture
def wiki(wiki: Wiki) -> Wiki:
    wiki.vault.state.mkdir()
    return wiki


@contextmanager
def another_program(wiki: Wiki, lock: Lock) -> Iterator[int]:
    """Let another process hold a lock until it is killed."""
    ready, tell = os.pipe()
    pid = os.fork()
    if not pid:
        try:
            with keeper.holding(wiki.vault, lock, "busy", question=ASK):
                os.write(tell, b"x")
                signal.pause()
        finally:
            os._exit(1)
    os.close(tell)
    try:
        assert os.read(ready, 1) == b"x"
        yield pid
    finally:
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
        os.close(ready)


def test_the_documentation_shows_the_same_locks() -> None:
    assert protocol.locks() in DOCS.read_text()


def test_only_the_keeper_locks() -> None:
    source = Path(keeper.__file__).parent
    assert [path.name for path in source.rglob("*.py") if "fcntl" in path.read_text()] == [
        "keeper.py"]


@pytest.mark.parametrize("lock", BY_PROGRAMS, ids=lambda lock: lock.name)
def test_a_lock_ends_with_its_program_however_that_ends(
    wiki: Wiki, lock: Lock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("sys.argv", ["llm-wiki", "op", "commit", "--reason", "secret"])
    with another_program(wiki, lock) as pid:
        assert keeper.is_held(wiki.vault, lock, ASK)
        who = rf"busy \(held by `llm-wiki op commit` \(process {pid}\)"
        with pytest.raises(RefusedError, match=who), keeper.holding(
                wiki.vault, lock, "busy", question=ASK, seconds=0):
            pass
        (held,) = keeper.everything_held(wiki.vault)
        assert held.lock is lock
        assert held.about == (ASK if lock is QUESTION_LOCK else "")
        assert f"by `llm-wiki op commit` (process {pid})" in str(held)
        assert "secret" not in keeper.path_of(wiki.vault, lock, ASK).read_text()
    assert not keeper.is_held(wiki.vault, lock, ASK)
    assert keeper.everything_held(wiki.vault) == []
    with keeper.holding(wiki.vault, lock, "busy", question=ASK, seconds=0):
        pass
    assert keeper.path_of(wiki.vault, lock, ASK).read_bytes() == b"", "who let go leaves nothing behind"


@pytest.mark.parametrize(("words", "shown"), [
    (["add", "salary-list"], "llm-wiki add"), (["add", "salaries"], "llm-wiki add"),
    (["lint", "begin"], "llm-wiki lint begin"), (["upgrade"], "llm-wiki upgrade"), ([], "llm-wiki"),
])
def test_a_card_names_the_command_and_no_file(
    wiki: Wiki, monkeypatch: pytest.MonkeyPatch, words: list[str], shown: str,
) -> None:
    monkeypatch.setattr("sys.argv", ["llm-wiki", *words])
    with keeper.writing(wiki.vault):
        assert f"by `{shown}` (process" in str(*keeper.everything_held(wiki.vault))


def test_something_odd_in_the_place_of_a_lock_hides_no_other(wiki: Wiki) -> None:
    path = keeper.path_of(wiki.vault, BATCH_LOCK)
    path.parent.mkdir(parents=True)
    path.symlink_to("somewhere")
    with keeper.writing(wiki.vault):
        odd, held = keeper.everything_held(wiki.vault)
    assert (odd.lock, held.lock) == (BATCH_LOCK, WRITE_LOCK)
    assert "nobody can tell whether it is held (" in str(odd)
    assert "held since" not in str(odd)


@pytest.mark.skipif(os.geteuid() == 0, reason="root may write everywhere")
def test_a_look_needs_no_right_to_write(wiki: Wiki) -> None:
    with keeper.writing(wiki.vault):
        wiki.vault.ledger_lock.chmod(0o444)
        (held,) = keeper.everything_held(wiki.vault)
        assert "held since 2" in str(held)
    assert keeper.everything_held(wiki.vault) == []


@pytest.mark.parametrize("name", ["../../wiki/new", "foo", "x" * 300, ""])
def test_what_is_no_question_gets_no_lock(wiki: Wiki, name: str) -> None:
    before = sorted(wiki.vault.root.rglob("*"))
    for use in (record.is_worked_on, lambda vault, ask: record.working(vault, ask).__enter__()):
        with pytest.raises(WikiError, match="not the id of a question"):
            use(wiki.vault, name)
    assert sorted(wiki.vault.root.rglob("*")) == before


def test_the_order_of_the_locks(wiki: Wiki) -> None:
    for first in BY_PROGRAMS:
        for second in BY_PROGRAMS:
            if LOCKS.index(second) >= LOCKS.index(first):
                continue
            with keeper.holding(wiki.vault, first, "busy", question=ASK):
                with pytest.raises(ProtocolError, match="must not be taken"), keeper.holding(
                        wiki.vault, second, "busy", question=ASK):
                    pass
                assert not keeper.is_held(wiki.vault, second, ASK)
    with keeper.holding(wiki.vault, BATCH_LOCK, "busy"), keeper.holding(
            wiki.vault, QUESTION_LOCK, "busy", question=ASK), keeper.writing(wiki.vault):
        assert [held.lock for held in keeper.everything_held(wiki.vault)] == list(BY_PROGRAMS)
        other = []
        thread = threading.Thread(target=lambda: other.append(keeper.is_held(wiki.vault, BATCH_LOCK)))
        thread.start()
        thread.join()
        assert other == [True]


def test_what_goes_wrong_inside_gives_the_lock_back(wiki: Wiki) -> None:
    for _ in range(2):
        with pytest.raises(KeyError), keeper.writing(wiki.vault, seconds=0):
            raise KeyError
    with keeper.holding(wiki.vault, BATCH_LOCK, "busy"):
        pass


def test_a_lock_that_was_deleted_meanwhile_is_not_taken(wiki: Wiki, monkeypatch: pytest.MonkeyPatch) -> None:
    path, flock, tries = keeper.path_of(wiki.vault, BATCH_LOCK), fcntl.flock, []

    def deleted_once(fd: int, how: int) -> None:
        tries.append(how)
        if len(tries) == 1:
            path.unlink()
        flock(fd, how)

    monkeypatch.setattr(fcntl, "flock", deleted_once)
    with keeper.holding(wiki.vault, BATCH_LOCK, "busy"):
        assert path.exists()
        assert len(tries) == 2


@pytest.mark.parametrize("card", [b"", b"{", b"[]", b'{"pid": "x", "since": 1, "command": 2}', b"\xff",
                                  b'{"pid": Infinity, "since": "x", "command": "y"}'])
def test_a_card_that_nobody_can_read(wiki: Wiki, card: bytes) -> None:
    with keeper.holding(wiki.vault, BATCH_LOCK, "busy"):
        keeper.path_of(wiki.vault, BATCH_LOCK).write_bytes(card)
        assert str(*keeper.everything_held(wiki.vault)).startswith("batch: held since an unknown time\n")


def test_the_command(wiki: Wiki, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(wiki.vault.root)
    assert cli.main(["locks"]) == 0
    assert "nobody holds a lock" in capsys.readouterr().out
    operation = ops.begin(wiki, "ingest", "rye \x1b[2J")
    assert cli.main(["locks"]) == 0
    said = capsys.readouterr().out
    assert f"operation {operation.id}, ingest 'rye" in said
    assert operation.started in said
    assert "op abandon" in said
    assert "\x1b" not in said
    wiki.vault.op_lock.write_text("{")
    assert cli.main(["locks"]) == 0
    assert "is damaged" in capsys.readouterr().out
    assert [held.lock for held in keeper.everything_held(wiki.vault)] == [OPERATION_LOCK]
