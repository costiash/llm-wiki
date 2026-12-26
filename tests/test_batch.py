"""A batch, with a Claude that is played but a real tool: every source gets its page once, whatever breaks."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import catchable, page, run

from llm_wiki import ingest, liveness, log, ops, pages, protocol, session, signoff, sources, state, status
from llm_wiki.batch import driver, record, view
from llm_wiki.batch.record import Batch, Choice
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.state import Wiki

NAMES = ("lee", "kim", "sato")
FOCUS = "# Charter\n\n## Focus question\n\nIs sourdough healthier than yeast bread?\n"
Behave = Callable[..., None]


def slug(name: str) -> str:
    return f"source-{name}2020-bread"


@pytest.fixture
def ids(installed: Wiki, claude: Callable[..., None], monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    """Return the ids of three sources without a page. Pauses are short, and the driver looks often."""
    claude()
    (tmp_path / "bin" / "systemd-run").write_text("#!/bin/sh\nexit 1\n")
    (tmp_path / "bin" / "systemd-run").chmod(0o755)
    found = []
    for name in NAMES:
        file = tmp_path / f"{name}.md"
        file.write_text(f"# Bread by {name}\n\n{name} baked bread.\n")
        added = run(installed, "add", str(file))
        assert added.returncode == 0, added.stderr
        found.append(sources.load(installed.vault)[-1].id)
    monkeypatch.setenv("FAKE_PAGES", json.dumps({
        source: {slug(name): page(slug(name), body=f"{name} baked bread.")}
        for source, name in zip(found, NAMES, strict=True)}))
    monkeypatch.setattr(driver, "LOOK_EVERY", 0.02)
    monkeypatch.setattr(driver, "PAUSES", (0.05, 0.05))
    return found


@pytest.fixture
def behave(ids: list[str], monkeypatch: pytest.MonkeyPatch) -> Behave:
    """Say what the sessions of each source do, by the name of the source."""
    def tell(**does: list[str]) -> None:
        monkeypatch.setenv("FAKE_AUTHOR", json.dumps({ids[NAMES.index(name)]: todo for name, todo in does.items()}))
    return tell


@pytest.fixture
def impatient(monkeypatch: pytest.MonkeyPatch) -> None:
    """Count a session as gone after a second or two."""
    monkeypatch.setattr(liveness, "PATIENCE", dict.fromkeys(liveness.PATIENCE, liveness.Patience(1.5, 0.05)))


def go(wiki: Wiki, **choice: Any) -> Batch:
    return driver.run(wiki, Choice(**choice), lambda _: None)


def states(batch: Batch) -> list[str]:
    return [item.state for item in batch.items]


def tries(wiki: Wiki, source: str) -> list[list[str]]:
    path = wiki.vault.root / f"fake-author-{source}"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def batches(wiki: Wiki) -> list[log.LoggedEntry]:
    return [entry for entry in log.parse(wiki.vault.log.read_text(), "UTC") if entry.operation == "batch"]


def assert_each_once(wiki: Wiki, names: tuple[str, ...] = NAMES) -> None:
    """Every source has one page, one commit and one entry in the log, and nothing is left open."""
    assert set(pages.files(wiki.vault)) == {slug(name) for name in names}
    done = [result["created"] for result in state.read_results(wiki.vault) if result["result"] == "committed"]
    assert sorted(done) == sorted([slug(name)] for name in names)
    entries = [entry for entry in log.parse(wiki.vault.log.read_text(), "UTC") if entry.operation == "ingest"]
    assert sorted(entry.subject for entry in entries) == sorted(slug(name) for name in names)
    assert state.holder(wiki.vault) is None
    assert status.page_differences(wiki.vault) == []


def leftovers(wiki: Wiki) -> list[str]:
    """Return the processes of sessions that still run in this wiki."""
    listing = subprocess.run(["ps", "-A", "-ww", "-o", "args="], capture_output=True, text=True, check=True).stdout
    return [line for line in listing.splitlines() if "fake_claude.py" in line and str(wiki.vault.root.parent) in line]


def until(true: Callable[[], object], seconds: float = 30) -> None:
    deadline = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < deadline, "it never happened"
        time.sleep(0.02)


def test_status_counts_the_sources_that_a_batch_would_take(installed: Wiki, ids: list[str]) -> None:
    go(installed)
    assert "Sources: 3 added, 0 without a page yet." in status.text(installed)
    installed.vault.page(slug("kim")).unlink()
    assert [row.id for row in record.waiting(installed)] == [ids[1]]
    assert "Sources: 3 added, 1 without a page yet." in status.text(installed)


def test_a_batch(installed: Wiki, ids: list[str]) -> None:
    batch = go(installed)
    assert (batch.state, states(batch)) == (protocol.FINISHED, [protocol.WRITTEN] * 3)
    assert_each_once(installed)
    (entry,) = batches(installed)
    assert entry.subject == "3 of 3 sources"
    assert entry.lines[:2] == ("Ended: finished", f"Ingested: {log.links([slug(name) for name in NAMES])}")
    assert status.last_lint(installed) == ["Last lint pass: none yet."]
    with pytest.raises(RefusedError, match="has a page already"):
        go(installed)
    first, last = tries(installed, ids[0])[0], tries(installed, ids[2])[0]
    assert first[first.index("--allowedTools") + 1] == (
        "Bash(.llm-wiki/bin/llm-wiki op *),Edit(.work/ops/*/staging/**),Agent(Explore)")
    assert first[first.index("--permission-mode") + 1] == "dontAsk"
    limits = json.loads(first[first.index("--settings") + 1])
    assert "disableAllHooks" not in limits
    assert limits["permissions"]["deny"][0].endswith("/raw/**)")
    hint = last[last.index("--append-system-prompt") + 1]
    assert "source 3 of 3" in hint
    assert f"{slug('lee')}, {slug('kim')}" in hint
    assert first[first.index("--session-id") + 1] != last[last.index("--session-id") + 1]


# What can go wrong in a session, and what the batch makes of it.


@pytest.mark.parametrize(("does", "why"), [
    ("nothing", "ended without a page. It said: [2JThis wiki works."), ("gives up", "ended without a page"),
    ("no verdict, then drift", "ended without a page"), ("limit, then too long", "Prompt is too long"),
    ("too long for the verifiers", "the verifiers could not work: coverage-verifier: the session failed"),
    ("bad form", "sent back 3 times, by validate, then validate, then validate"), ("too long", "Prompt is too long"),
])
def test_a_source_that_fails(installed: Wiki, ids: list[str], behave: Behave, does: str, why: str) -> None:
    behave(kim=[does])
    batch = go(installed)
    assert (batch.state, states(batch)) == (
        protocol.FINISHED, [protocol.WRITTEN, protocol.FAILED, protocol.WRITTEN]), "the others go on"
    assert why in batch.items[1].why
    assert len(tries(installed, ids[1])) == 1
    assert_each_once(installed, ("lee", "sato"))
    assert record.failures(installed.vault) == {ids[1]: 1}
    for text in (installed.vault.log.read_text(), view.show(installed)):
        assert not {"\x1b", "\u202e"} & set(text), "what a session says cannot steer a terminal"
    assert any(line.startswith("Failed: raw/kim.md: ") for line in batches(installed)[0].lines)


def test_a_source_that_failed_twice_needs_a_person(installed: Wiki, ids: list[str], behave: Behave) -> None:
    behave(kim=["nothing", "nothing", "good"])
    go(installed)
    assert [item.path for item in go(installed).items] == ["raw/kim.md"]
    with pytest.raises(RefusedError, match="--retry-failed"):
        go(installed)
    assert "Failed 2 times" in view.show(installed)
    assert states(go(installed, retry_failed=True)) == [protocol.WRITTEN]
    assert len(tries(installed, ids[1])) == 3
    assert_each_once(installed)


def test_drift_pauses_the_batch(installed: Wiki, ids: list[str], behave: Behave) -> None:
    behave(kim=["drift"])
    batch = go(installed)
    assert (batch.state, states(batch)) == (protocol.PAUSED, [protocol.WRITTEN, protocol.FAILED, protocol.WAITING])
    assert "neutrality-auditor" in batch.why
    assert "Not ingested yet: raw/sato.md" in batches(installed)[0].lines
    behave()
    assert states(go(installed)) == [protocol.WRITTEN] * 2
    assert_each_once(installed)
    hint = tries(installed, ids[1])[1]
    assert "in a batch" in hint[hint.index("--append-system-prompt") + 1]


def test_a_later_session_hears_who_sent_drafts_back(installed: Wiki, ids: list[str], behave: Behave) -> None:
    behave(lee=["bad form"])
    go(installed)
    told = tries(installed, ids[1])[0]
    assert "the code checks (3 times)" in told[told.index("--append-system-prompt") + 1]


@pytest.mark.parametrize(("does", "why"), [
    ("limit", "a usage limit is reached: "), ("verifiers at the limit", "a usage limit is reached: "),
    ("no access", "no access to Claude"), ("no hooks", "without its guard"),
])
def test_what_stops_a_batch_at_once(installed: Wiki, ids: list[str], behave: Behave, does: str, why: str) -> None:
    behave(kim=[does])
    batch = go(installed)
    assert (batch.state, states(batch)) == (protocol.STOPPED, [protocol.WRITTEN, protocol.GIVEN_BACK, protocol.WAITING])
    assert why in batch.why
    assert len(tries(installed, ids[1])) == 1
    assert record.failures(installed.vault) == {}, "that is not the fault of the source"
    assert leftovers(installed) == []


@pytest.mark.parametrize("does", ["offline", "failed verifiers"])
def test_trouble_on_the_way_to_claude(installed: Wiki, ids: list[str], behave: Behave, does: str) -> None:
    behave(lee=[does, "good"], kim=[does])
    batch = go(installed)
    assert (batch.state, states(batch)) == (protocol.STOPPED, [protocol.WRITTEN, protocol.GIVEN_BACK, protocol.WAITING])
    assert [len(tries(installed, source)) for source in ids] == [2, 3, 0]
    assert "(3 times)" in batch.why
    assert record.failures(installed.vault) == {}


def test_what_broke_the_way_to_claude_comes_last_the_next_time(
    installed: Wiki, ids: list[str], behave: Behave,
) -> None:
    behave(lee=["offline"])
    assert states(go(installed)) == [protocol.GIVEN_BACK, protocol.WAITING, protocol.WAITING]
    batch = go(installed)
    assert [item.id for item in batch.items] == [ids[1], ids[2], ids[0]]
    assert states(batch) == [protocol.WRITTEN, protocol.WRITTEN, protocol.GIVEN_BACK]


def test_two_sources_that_never_reach_claude_do_not_block_the_others(
    installed: Wiki, ids: list[str], behave: Behave,
) -> None:
    behave(lee=["offline"], kim=["offline"])
    orders = [[item.id for item in go(installed).items] for _ in range(4)]
    lee, kim, sato = ids
    assert orders == [[lee, kim, sato], [kim, sato, lee], [sato, lee, kim], [kim, lee]]
    assert_each_once(installed, ("sato",))


def test_the_words_of_a_source_do_not_say_what_went_wrong(installed: Wiki, ids: list[str], behave: Behave) -> None:
    behave(lee=["crashes over a text about limits"])
    batch = go(installed)
    assert (batch.state, states(batch)) == (protocol.FINISHED, [protocol.FAILED, protocol.WRITTEN, protocol.WRITTEN])
    assert len(tries(installed, ids[0])) == 3


def test_a_source_that_cannot_be_read_does_not_block_the_others(
    installed: Wiki, ids: list[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = ingest.look

    def refuse(wiki: Wiki, source: str) -> Any:
        if source == ids[0]:
            raise PermissionError(13, "Permission denied", "raw/lee.md")
        return real(wiki, source)

    monkeypatch.setattr(ingest, "look", refuse)
    assert states(go(installed)) == [protocol.GIVEN_BACK, protocol.WRITTEN, protocol.WRITTEN]


def test_sessions_that_break_without_a_word(installed: Wiki, ids: list[str], behave: Behave) -> None:
    behave(lee=["crashes"])
    batch = go(installed)
    assert (batch.state, states(batch)) == (protocol.FINISHED, [protocol.FAILED, protocol.WRITTEN, protocol.WRITTEN])
    assert "(exit code 134)" in batch.items[0].why
    assert len(tries(installed, ids[0])) == 3


def test_two_sources_in_a_row_that_break_stop_the_batch(installed: Wiki, ids: list[str], behave: Behave) -> None:
    behave(lee=["crashes"], kim=["crashes"])
    batch = go(installed)
    assert (batch.state, states(batch)) == (protocol.STOPPED, [protocol.FAILED, protocol.GIVEN_BACK, protocol.WAITING])
    assert "2 sources in a row" in batch.why
    assert record.failures(installed.vault) == {ids[0]: 1}


@pytest.mark.parametrize("does", ["dies while it verifies", "dies while it begins"])
def test_what_a_dead_session_started_is_stopped(
    installed: Wiki, ids: list[str], behave: Behave, monkeypatch: pytest.MonkeyPatch, does: str,
) -> None:
    behave(lee=[does, "good"])
    monkeypatch.setattr(driver, "PAUSES", (1.5, 0.05))
    running: list[str] = []

    def say(text: str) -> None:
        running.extend(leftovers(installed) if "once more in" in text else [])

    batch = driver.run(installed, Choice(), say)
    assert states(batch) == [protocol.WRITTEN] * 3
    assert (len(tries(installed, ids[0])), running) == (2, [])
    assert_each_once(installed)


def test_a_session_that_gave_its_result_and_does_not_end(
    installed: Wiki, ids: list[str], behave: Behave, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(session, "_AFTER_RESULT", 0.3)
    behave(kim=["stays"])
    assert states(go(installed)) == [protocol.WRITTEN] * 3
    assert len(tries(installed, ids[1])) == 1
    assert leftovers(installed) == []


@pytest.mark.usefixtures("impatient")
@pytest.mark.parametrize("does", ["silent", "hang in op begin", "hang after op begin", "hang after op validate",
                                  "hang in op commit"])
def test_a_session_that_falls_silent(installed: Wiki, ids: list[str], behave: Behave, does: str) -> None:
    behave(kim=[does, "good"])
    batch = go(installed)
    assert states(batch) == [protocol.WRITTEN] * 3
    assert len(tries(installed, ids[1])) == 2
    assert_each_once(installed)
    assert leftovers(installed) == []


@pytest.mark.usefixtures("impatient")
def test_a_session_that_falls_silent_after_its_work(installed: Wiki, ids: list[str], behave: Behave) -> None:
    behave(kim=["hang after op commit"])
    assert states(go(installed)) == [protocol.WRITTEN] * 3
    assert len(tries(installed, ids[1])) == 1, "its page is there, so nothing is done twice"
    assert_each_once(installed)


@pytest.mark.usefixtures("impatient")
def test_a_source_whose_sessions_always_fall_silent(installed: Wiki, ids: list[str], behave: Behave) -> None:
    behave(lee=["silent"])
    batch = go(installed)
    assert (batch.state, states(batch)) == (protocol.FINISHED, [protocol.FAILED, protocol.WRITTEN, protocol.WRITTEN])
    assert "fell silent and was stopped (3 times)" in batch.items[0].why
    assert len(tries(installed, ids[0])) == 3


def test_a_session_that_takes_too_long(installed: Wiki, behave: Behave) -> None:
    behave(lee=["silent"])
    quick = Wiki(installed.vault, installed.config)
    object.__setattr__(quick.config.limits, "ingest_minutes", 0.02)
    batch = go(quick, retry_failed=False)
    assert batch.items[0].state == protocol.FAILED
    assert "not done after 0.02 minutes" in batch.items[0].why


def test_no_way_to_claude_until_the_time_is_over(installed: Wiki, ids: list[str], behave: Behave) -> None:
    behave(lee=["cannot reach Claude"])
    object.__setattr__(installed.config.limits, "ingest_minutes", 0.02)
    batch = go(installed)
    assert (batch.state, batch.items[0].state) == (protocol.STOPPED, protocol.GIVEN_BACK)
    assert record.failures(installed.vault) == {}
    assert next(iter(go(installed).items)).id == ids[1], "it comes last the next time"


# What the batch asks before it begins, and before each session.


def test_sources_about_the_focus_question(installed: Wiki, ids: list[str]) -> None:
    installed.vault.charter.write_text(FOCUS)
    with pytest.raises(RefusedError, match="--near-focus") as refused:
        go(installed)
    assert all(source in str(refused.value) for source in ids)
    with pytest.raises(RefusedError, match="not the id of a source without a page: x"):
        go(installed, near_focus=["x"])
    with pytest.raises(RefusedError, match="2 of 3 sources are about the focus question"):
        go(installed, near_focus=ids[:2])
    go(installed, near_focus=ids[:2], over_balance=True)
    assert "and a person agreed: 2 of 3" in batches(installed)[0].lines[-1]
    assert signoff.checkpoint_due(installed), "one is due after every batch"
    signoff.checkpoint(installed, neutral=True)
    assert not signoff.checkpoint_due(installed)


def test_a_source_that_is_not_there_is_no_failure(installed: Wiki, ids: list[str]) -> None:
    (installed.vault.raw / "kim.md").unlink()
    batch = go(installed)
    assert batch.state == protocol.FINISHED
    assert states(batch) == [protocol.WRITTEN, protocol.GIVEN_BACK, protocol.WRITTEN]
    assert "raw: missing" in batch.items[1].why
    assert tries(installed, ids[1]) == []


def test_no_session_without_the_guard(installed: Wiki, ids: list[str]) -> None:
    path = installed.vault.settings
    good = path.read_text()
    for bad in ("{", good.replace("llm-wiki guard", "true"), json.dumps({**json.loads(good), "disableAllHooks": True})):
        path.write_text(bad)
        batch = go(installed)
        assert (batch.state, batch.items[0].state) == (protocol.STOPPED, protocol.GIVEN_BACK)
        assert "without its guard" in batch.why
    assert tries(installed, ids[0]) == []


def test_a_wiki_that_is_busy(installed: Wiki, ids: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    operation = ops.begin(installed, "query", "x", question="x")
    with pytest.raises(RefusedError, match="busy"):
        go(installed)
    ops.abandon(installed, operation.id, "test")
    begin = driver._Driver._attempt  # noqa: SLF001

    def attempt(self: Any, number: int, item: Any) -> Any:
        found = begin(self, number, item)
        ops.begin(installed, "query", "y", question="y")  # a person begins something between two sources
        return found

    monkeypatch.setattr(driver._Driver, "_attempt", attempt)  # noqa: SLF001
    batch = go(installed)
    assert (batch.state, states(batch)) == (protocol.STOPPED, [protocol.WRITTEN, protocol.GIVEN_BACK, protocol.WAITING])
    holder = state.holder(installed.vault)
    assert holder, "what somebody else began stays"
    assert holder.kind == "query"
    assert len(tries(installed, ids[0])) == 1


def by_hand(wiki: Wiki, source: str, name: str, monkeypatch: pytest.MonkeyPatch, *, commit: bool = True) -> str:
    """A person ingests a source in a chat of their own."""
    monkeypatch.setenv("FAKE_CLAUDE", "verdicts")
    monkeypatch.setenv("FAKE_VERDICTS", json.dumps({
        "neutrality-auditor": {"verdict": "CLEAN", "findings": []},
        "coverage-verifier": {"verdict": "PASS", "findings": []}}))
    begun = run(wiki, "op", "begin", "ingest", source)
    assert begun.returncode == 0, begun.stderr
    op_id = begun.stdout.split()[1]
    choices = wiki.vault.staging(op_id) / "dispositions.json"
    data = json.loads(choices.read_text())
    data["skip"] = {path.stem: "other" for path in wiki.vault.wiki.glob("*-*.md")}
    choices.write_text(json.dumps(data))
    (wiki.vault.staging(op_id) / f"{slug(name)}.md").write_text(page(slug(name), body=f"{name} baked bread."))
    for step in ("validate", "verify", "commit") if commit else ():
        done = run(wiki, "op", step, "--op", op_id)
        assert done.returncode == 0, done.stderr
    return op_id


def test_a_person_ingests_the_source_while_the_batch_waits(
    installed: Wiki, ids: list[str], behave: Behave, monkeypatch: pytest.MonkeyPatch,
) -> None:
    behave(lee=["offline"])

    def wait(self: Any, seconds: float) -> bool:  # noqa: ARG001 - it stands in for the real one
        by_hand(installed, ids[0], "lee", monkeypatch)
        return False

    monkeypatch.setattr(driver._Driver, "_wait", wait)  # noqa: SLF001
    batch = go(installed)
    assert states(batch) == [protocol.WRITTEN] * 3
    assert "somebody else" in batch.items[0].why
    assert len(tries(installed, ids[0])) == 1
    assert_each_once(installed)


@pytest.mark.usefixtures("no_leftovers")
@pytest.mark.parametrize("name", ["lee", "kim"])
def test_a_person_begins_while_a_session_starts(
    installed: Wiki, ids: list[str], behave: Behave, monkeypatch: pytest.MonkeyPatch, name: str,
) -> None:
    behave(lee=["waits for a person"])
    process = start(installed)
    until((installed.vault.root / "session-waits").exists)
    op_id = by_hand(installed, ids[NAMES.index(name)], name, monkeypatch, commit=False)
    (installed.vault.root / "person-has-begun").touch()
    process.communicate()
    batch = record.load(installed.vault)
    assert batch
    assert (batch.state, batch.items[0].state) == (protocol.STOPPED, protocol.GIVEN_BACK)
    assert "the wiki is busy" in batch.why
    assert record.failures(installed.vault) == {}
    holder = state.holder(installed.vault)
    assert holder
    assert holder.id == op_id, "what a person began stays, also for the same source"


@pytest.mark.usefixtures("no_leftovers")
def test_a_person_takes_the_wiki_from_a_session(
    installed: Wiki, ids: list[str], behave: Behave, monkeypatch: pytest.MonkeyPatch,
) -> None:
    behave(lee=["waits after op begin"])
    process = start(installed)
    until((installed.vault.root / "session-waits").exists)
    current = state.holder(installed.vault)
    assert current
    assert run(installed, "op", "abandon", "--op", current.id, "--reason", "I need the wiki").returncode == 0
    op_id = by_hand(installed, ids[2], "sato", monkeypatch, commit=False)
    (installed.vault.root / "person-has-begun").touch()
    process.communicate()
    batch = record.load(installed.vault)
    assert batch
    assert (batch.state, batch.items[0].state) == (protocol.STOPPED, protocol.GIVEN_BACK)
    assert record.failures(installed.vault) == {}
    holder = state.holder(installed.vault)
    assert holder
    assert holder.id == op_id


@pytest.mark.usefixtures("ids")
def test_a_stop_while_a_batch_without_a_terminal_cleans_up(installed: Wiki, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(driver, "_close_earlier", lambda wiki: (wiki.vault.batch / "stop").touch())
    with pytest.raises(RefusedError, match="a person stopped the batch"):
        driver.clean_up(installed, lambda _: None)


def test_a_stop_while_the_batch_cleans_up(
    installed: Wiki, ids: list[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    def close(wiki: Wiki) -> None:
        (wiki.vault.batch / "stop").touch()

    monkeypatch.setattr(driver, "_close_earlier", close)
    batch = go(installed)
    assert (batch.state, batch.why) == (protocol.STOPPED, "a person stopped the batch")
    assert tries(installed, ids[0]) == []


# The driver dies.


def start(wiki: Wiki, *more: str) -> subprocess.Popen[bytes]:
    with catchable(signal.SIGTERM):
        return subprocess.Popen([wiki.vault.launcher, "batch", "run", *more], cwd=wiki.vault.root,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                start_new_session=True)


@pytest.fixture
def no_leftovers(installed: Wiki) -> Iterator[None]:
    yield
    for line in subprocess.run(["ps", "-A", "-ww", "-o", "pid=,args="], capture_output=True, text=True,
                               check=True).stdout.splitlines():
        if "fake_claude.py" in line and str(installed.vault.root.parent) in line:
            os.kill(int(line.split()[0]), signal.SIGKILL)


@pytest.mark.usefixtures("no_leftovers")
@pytest.mark.parametrize("does", ["silent", "hang after op begin", "hang after op validate", "silent verifiers",
                                  "hang after op verify", "hang in op commit", "hang after op commit"])
def test_a_killed_batch_goes_on_without_doing_anything_twice(
    installed: Wiki, ids: list[str], behave: Behave, does: str,
) -> None:
    behave(kim=[does, "good"])
    process = start(installed)
    hangs = installed.vault.root / "fake-claude-pids-coverage-verifier"

    def stands_still() -> bool:
        there = installed.vault.batch / "sessions" / "2-1.jsonl"
        if does == "silent verifiers":
            return hangs.exists()
        if not there.exists() or "init" not in there.read_text():
            return False
        steps = there.read_text()
        step = does.removeprefix("hang ").partition(" ")
        return does == "silent" or f'"{"tool_use_id" if step[0] == "after" else "id"}": "{step[2]}"' in steps

    until(stands_still)
    process.kill()
    process.communicate()
    if does == "hang after op begin":  # what the command looks at before it starts a driver is not in the way
        assert run(installed, "batch", "run", "--detach").returncode == 0
        assert run(installed, "batch", "status", "--wait", "60").returncode == 0
        assert_each_once(installed)
        assert [entry.lines[0][:14] for entry in batches(installed)] == ["Ended: cut off", "Ended: finishe"]
        return
    assert "was cut off" in view.show(installed)
    assert any("A batch was cut off" in line for line in status.text(installed).splitlines())
    batch = go(installed)
    assert batch.state == protocol.FINISHED
    assert_each_once(installed)
    assert leftovers(installed) == []
    cut, whole = batches(installed)
    assert cut.lines[0].startswith("Ended: cut off")
    assert whole.lines[0] == "Ended: finished"
    assert len(tries(installed, ids[0])) == 1
    assert len(tries(installed, ids[1])) == (1 if does == "hang after op commit" else 2)
    assert record.failures(installed.vault) == {}


def retrying(wiki: Wiki) -> bool:
    path = record.run_file(wiki.vault)
    return path.exists() and json.loads(path.read_text())["items"][0]["state"] == protocol.RETRYING


@pytest.mark.usefixtures("no_leftovers")
@pytest.mark.parametrize("ends", [signal.SIGKILL, signal.SIGTERM])
def test_a_driver_ends_in_a_pause_in_which_a_person_did_the_work(
    installed: Wiki, ids: list[str], behave: Behave, monkeypatch: pytest.MonkeyPatch, ends: signal.Signals,
) -> None:
    behave(lee=["offline"])
    process = start(installed)
    until(lambda: retrying(installed))
    by_hand(installed, ids[0], "lee", monkeypatch)
    process.send_signal(ends)
    process.communicate()
    assert [item.id for item in go(installed).items] == ids[1:]
    assert_each_once(installed)
    assert batches(installed)[0].subject == "1 of 3 sources"


@pytest.mark.usefixtures("no_leftovers")
def test_the_clean_up_leaves_the_work_of_a_person_alone(
    installed: Wiki, ids: list[str], behave: Behave, monkeypatch: pytest.MonkeyPatch,
) -> None:
    behave(lee=["offline"])
    process = start(installed)
    until(lambda: retrying(installed))
    process.kill()
    process.communicate()
    op_id = by_hand(installed, ids[0], "lee", monkeypatch, commit=False)
    for more in ((), ("--detach",)):
        refused = run(installed, "batch", "run", *more)
        assert (refused.returncode, "busy" in refused.stderr) == (1, True)
    assert (installed.vault.staging(op_id) / f"{slug('lee')}.md").exists()
    holder = state.holder(installed.vault)
    assert holder
    assert holder.id == op_id


COMMIT_DIES = """
import os, sys
from pathlib import Path
from llm_wiki import ops, state
real = Path.unlink
def unlink(self, *arguments, **options):
    if self.name == "tx.json": os._exit(9)  # every file is replaced, and the journal is still there
    return real(self, *arguments, **options)
Path.unlink = unlink
ops.commit(state.open_wiki(Path.cwd()), sys.argv[1])
"""


@pytest.mark.usefixtures("no_leftovers")
@pytest.mark.parametrize("more", [(), ("--detach",)])
def test_everything_dies_at_the_end_of_a_commit(
    installed: Wiki, ids: list[str], behave: Behave, more: tuple[str, ...],
) -> None:
    behave(kim=["hang in op commit", "good"])
    process = start(installed)
    said = installed.vault.batch / "sessions" / "2-1.jsonl"
    until(lambda: said.exists() and '"op commit"' in said.read_text())
    process.kill()
    process.communicate()
    batch = record.load(installed.vault)
    assert batch
    session.stop_leftovers(batch.items[1].session)
    current = state.holder(installed.vault)
    assert current
    died = subprocess.run([sys.executable, "-c", COMMIT_DIES, current.id], cwd=installed.vault.root, check=False,
                          env={**os.environ, "PYTHONPATH": str(Path(liveness.__file__).parents[1])})
    assert (died.returncode, installed.vault.page(slug("kim")).exists()) == (9, True)
    assert run(installed, "batch", "run", *more).returncode == 0
    assert run(installed, "batch", "status", "--wait", "60").returncode == 0
    assert_each_once(installed)
    assert len(tries(installed, ids[1])) == 2, "the write was undone, so it is made once more"


@pytest.mark.usefixtures("ids")
def test_a_batch_without_a_terminal_cleans_up_before_it_refuses(installed: Wiki) -> None:
    go(installed)
    path = record.run_file(installed.vault)
    path.write_text(json.dumps({**json.loads(path.read_text()), "state": protocol.RUNNING, "id": "older"}))
    refused = run(installed, "batch", "run", "--detach")
    assert (refused.returncode, "has a page already" in refused.stderr) == (1, True)
    assert "A batch was cut off" not in run(installed, "status").stdout
    assert [entry.lines[0][:14] for entry in batches(installed)] == ["Ended: finishe", "Ended: cut off"]


SIGNAL_AT = """
import os, signal, subprocess, sys
from llm_wiki import cli, ops, session
if sys.argv[1] == "start":
    class Popen(subprocess.Popen):
        def __init__(self, command, *arguments, **options):
            super().__init__(command, *arguments, **options)
            if "--session-id" in command: os.kill(os.getpid(), signal.SIGTERM)
    session.subprocess.Popen = Popen
else:
    abandon = ops.abandon
    def do(*arguments, **options):
        os.kill(os.getpid(), signal.SIGTERM)
        return abandon(*arguments, **options)
    ops.abandon = do
sys.exit(cli.main(["batch", "run"], is_program=True))
"""


@pytest.mark.usefixtures("no_leftovers")
@pytest.mark.parametrize("where", ["start", "abandon"])
def test_a_signal_at_a_bad_moment(installed: Wiki, behave: Behave, where: str) -> None:
    behave(lee=["hang after op begin" if where == "start" else "gives up"])
    with catchable(signal.SIGTERM):
        done = subprocess.run([sys.executable, "-c", SIGNAL_AT, where], cwd=installed.vault.root, capture_output=True,
                              env={**os.environ, "PYTHONPATH": str(Path(liveness.__file__).parents[1])}, check=False)
    assert done.returncode == 143, done.stderr
    batch = record.load(installed.vault)
    assert batch
    assert (batch.state, batch.items[0].state) == (protocol.STOPPED, protocol.GIVEN_BACK)
    assert (state.holder(installed.vault), leftovers(installed)) == (None, [])


DIES = """
import os, sys
from pathlib import Path
from llm_wiki import state, tx
from llm_wiki.batch import driver, record
from llm_wiki.batch.record import Choice
last, count = int(sys.argv[1]), 0
def step(real, after):
    def do(*arguments, **options):
        global count
        count += 1
        if count == last and not after: os._exit(9)
        found = real(*arguments, **options)
        if count == last: os._exit(9)
        return found
    return do
after = sys.argv[2] == "after"
driver.save = step(driver.save, after)
tx.Writer.apply = step(tx.Writer.apply, after)
driver.LOOK_EVERY = 0.02
driver.run(state.open_wiki(Path.cwd()), Choice(), lambda _: None)
print(count)
"""


@pytest.mark.usefixtures("no_leftovers")
@pytest.mark.parametrize("when", ["before", "after"])
def test_a_driver_that_dies_at_any_step(installed: Wiki, behave: Behave, when: str) -> None:
    """Every step the driver writes down, with a source that is written, one that fails, and one that waits."""
    behave(kim=["nothing", "good"])
    environment = {**os.environ, "PYTHONPATH": str(Path(liveness.__file__).parents[1])}
    keep = installed.vault.root.parent / "keep"
    subprocess.run(["cp", "-a", installed.vault.root, keep], check=True)
    step = 0
    while True:
        step += 1
        subprocess.run(["rm", "-rf", installed.vault.root], check=True)
        subprocess.run(["cp", "-a", keep, installed.vault.root], check=True)
        done = subprocess.run([sys.executable, "-c", DIES, str(step), when], cwd=installed.vault.root, text=True,
                              env=environment, capture_output=True, check=False)
        if done.returncode == 0:
            break
        assert done.returncode == 9, done.stderr
        for _ in range(2):  # kim may have failed before the driver died, and gets another try
            if record.waiting(installed):
                go(installed)
        assert_each_once(installed)
        ended = [result["id"] for result in state.read_results(installed.vault)
                 if result["kind"] == "batch" and result["result"] in protocol.BATCH.states]
        assert len(ended) == len(set(ended)), "no batch is closed twice"
        assert len(batches(installed)) == len(ended)
    assert step > 8, "or this test dies nowhere"


@pytest.mark.usefixtures("no_leftovers")
def test_a_session_that_outlives_its_driver_and_finishes(installed: Wiki, ids: list[str], behave: Behave) -> None:
    behave(kim=["hang in op commit"])
    process = start(installed)
    until(lambda: '"op commit"' in (installed.vault.batch / "sessions" / "2-1.jsonl").read_text()
          if (installed.vault.batch / "sessions" / "2-1.jsonl").exists() else False)
    process.kill()
    process.communicate()
    current = state.holder(installed.vault)
    assert current
    assert run(installed, "op", "commit", "--op", current.id).returncode == 0
    batch = go(installed)
    assert [item.path for item in batch.items] == ["raw/sato.md"]
    assert_each_once(installed)
    assert len(tries(installed, ids[1])) == 1


@pytest.mark.usefixtures("no_leftovers")
def test_a_person_ends_the_command(installed: Wiki, behave: Behave) -> None:
    behave(kim=["hang after op begin"])
    process = start(installed)
    until(lambda: state.holder(installed.vault) and (installed.vault.batch / "sessions" / "2-1.jsonl").exists())
    process.send_signal(signal.SIGTERM)
    process.communicate()
    assert process.returncode == 143
    batch = record.load(installed.vault)
    assert batch
    assert (batch.state, states(batch)) == (protocol.STOPPED, [protocol.WRITTEN, protocol.GIVEN_BACK, protocol.WAITING])
    assert state.holder(installed.vault) is None
    assert leftovers(installed) == []
    assert len(batches(installed)) == 1


# From another terminal.


@pytest.mark.usefixtures("no_leftovers")
def test_a_batch_without_a_terminal(installed: Wiki, behave: Behave) -> None:
    behave(kim=["hang after op begin"])
    started = run(installed, "batch", "run", "--detach")
    assert started.returncode == 0, started.stderr
    until(lambda: "raw/kim.md: in a tool" in run(installed, "batch", "status").stdout
          or "raw/kim.md: working" in run(installed, "batch", "status").stdout)
    shown = run(installed, "batch", "status", "--wait", "0.1")
    assert shown.returncode == view.STILL_RUNNING
    assert "is running: 1 of 3 sources done" in shown.stdout
    assert "last sign of life" in shown.stdout
    assert "A batch is running" in run(installed, "status").stdout
    second = run(installed, "batch", "run")
    assert (second.returncode, "a batch is running already" in second.stderr) == (1, True)
    assert run(installed, "batch", "stop").returncode == 0
    ended = run(installed, "batch", "status", "--wait", "30")
    assert ended.returncode == 0
    assert "stopped, because a person stopped the batch" in ended.stdout
    assert run(installed, "batch", "stop").returncode == 1
    assert_each_once(installed, ("lee",))


@pytest.mark.usefixtures("no_leftovers")
def test_two_that_begin_at_once_know_which_batch_is_theirs(installed: Wiki, behave: Behave) -> None:
    behave(lee=["hang after op begin"])
    command = [str(installed.vault.launcher), "batch", "run", "--detach"]
    both = [subprocess.Popen(command, cwd=installed.vault.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True) for _ in range(2)]
    said = [(*process.communicate(), process.returncode) for process in both]
    batch = record.load(installed.vault)
    assert batch
    assert sorted(code for _, _, code in said) == [0, 1], said
    for out, error, code in said:
        assert batch.id in out if code == 0 else "running" in error or "busy" in error, said
    run(installed, "batch", "stop")
    assert run(installed, "batch", "status", "--wait", "30").returncode == 0


@pytest.mark.parametrize("text", [
    "", "{}", "null", '{"id": "x", "started": "", "lines": "0", "items": [], "state": "running"}',
    '{"id": "x", "started": "", "lines": 0, "items": [], "state": "running", "why": null}',
    ('{"id": "x", "started": "", "lines": 0, "state": "running", '
     '"items": [{"id": "a", "path": "b", "state": "running", "session": 5}]}'),
])
@pytest.mark.usefixtures("ids")
def test_a_damaged_state_file(installed: Wiki, text: str) -> None:
    installed.vault.batch.mkdir(parents=True, exist_ok=True)
    record.run_file(installed.vault).write_text(text)
    for command in (("batch", "status"), ("batch", "run"), ("batch", "run", "--detach")):
        done = run(installed, *command)
        assert done.returncode in {1, 2}
        assert "Delete it, and the next batch" in done.stderr


@pytest.mark.usefixtures("ids")
def test_a_batch_begins_between_the_two_looks(installed: Wiki, monkeypatch: pytest.MonkeyPatch) -> None:
    go(installed)
    path = record.run_file(installed.vault)
    path.write_text(json.dumps({**json.loads(path.read_text()), "state": protocol.RUNNING}))
    answers = iter([False, True])
    monkeypatch.setattr(record, "is_running", lambda _: next(answers))
    assert record.look(installed.vault)[1], "it runs, and was not cut off"


def test_a_title_cannot_steer_the_terminal(installed: Wiki, tmp_path: Path) -> None:
    (tmp_path / "bad.md").write_text("# Bread \x1b[2J\x1b]0;x\x07 baked\n\nText.\n")
    added = run(installed, "add", str(tmp_path / "bad.md"))
    assert added.returncode == 0
    assert "\x1b" not in added.stdout + run(installed, "batch", "status").stdout


def test_a_detached_batch_says_why_it_does_not_start(installed: Wiki, ids: list[str]) -> None:
    installed.vault.charter.write_text(FOCUS)
    refused = run(installed, "batch", "run", "--detach")
    assert refused.returncode == 1
    assert ids[0] in refused.stderr
    run(installed, "batch", "run", "--detach", "--near-focus")
    assert run(installed, "batch", "status", "--wait", "60").returncode == 0
    assert_each_once(installed)


def test_a_damaged_record(installed: Wiki) -> None:
    installed.vault.batch.mkdir(parents=True)
    for text in ("{", '{"id": 1}', '{"id": "x", "started": "", "lines": 0, "items": [], "state": "odd"}'):
        record.run_file(installed.vault).write_text(text)
        with pytest.raises(WikiError, match="is damaged"):
            record.load(installed.vault)
        assert "is damaged" in status.text(installed)


def test_signs_that_nobody_wrote_lately(tmp_path: Path) -> None:
    path = tmp_path / "signs.json"
    sign = {"state": "working", "quiet": 3.2, "phi": 0.0}
    for seen, there in ((time.time(), True), (time.time() - 60, False), (time.time() + 60, False), ("x", False)):
        path.write_text(json.dumps({"seen": seen, "sessions": {"a": sign}}))
        assert session.read_signs(path) == (["a: working, last sign of life 3 seconds ago"] if there else [])
    for text in ("", "[]", '{"seen": 1}'):
        path.write_text(text)
        assert session.read_signs(path) == []
