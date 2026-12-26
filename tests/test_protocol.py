"""The states and what may follow, and how a silent session is told from a slow one."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import YEAST, catchable, page

from llm_wiki import child, liveness, ops, protocol, state, status, stopping
from llm_wiki.liveness import GONE, SUSPICIOUS, Clock, Detector
from llm_wiki.protocol import MACHINES, SESSION, STARTING, TOOL, WORKING, Machine, ProtocolError
from llm_wiki.session import MARK, Session, Stream, _marked, read_signs, stop_leftovers
from llm_wiki.state import Wiki

DOCS = Path(__file__).parents[1] / "docs" / "protocol.md"


@pytest.mark.parametrize("machine", MACHINES, ids=lambda machine: machine.name)
def test_every_state_is_reached_and_leads_to_an_end(machine: Machine) -> None:
    first, *_ = machine.states
    assert all(set(state.then) <= set(machine.states) for state in machine.states.values())

    def reached(start: str) -> set[str]:
        found, todo = {start}, [start]
        while todo:
            fresh = set(machine.states[todo.pop()].then) - found
            found |= fresh
            todo += fresh
        return found

    assert reached(first) == set(machine.states)
    assert all(any(machine.is_end(state) for state in reached(start)) for start in machine.states)


@pytest.mark.parametrize("machine", MACHINES, ids=lambda machine: machine.name)
def test_only_the_moves_in_the_table(machine: Machine) -> None:
    for now, about in machine.states.items():
        for to in machine.states:
            if to == now or to in about.then:
                assert machine.move(now, to) == to
            else:
                with pytest.raises(ProtocolError):
                    machine.move(now, to)


@pytest.mark.parametrize("machine", MACHINES, ids=lambda machine: machine.name)
def test_the_documentation_shows_the_same_tables(machine: Machine) -> None:
    assert protocol.table(machine) in DOCS.read_text()


def test_an_operation_goes_through_its_states(wiki: Wiki) -> None:
    def now() -> str:
        return ops.state_of(wiki.vault, state.load_operation(wiki.vault, operation.id))

    operation = ops.begin(wiki, "ingest", "x")
    draft = wiki.vault.staging(operation.id) / f"{YEAST}.md"
    ops.stage(wiki, operation.id, YEAST)
    draft.write_text(page(YEAST, body="Better."))
    assert now() == protocol.OPEN
    assert "drafts are being written; last change less than a minute ago" in status.text(wiki)
    ops.check(wiki, operation.id)
    assert now() == protocol.CHECKED
    record = state.load_operation(wiki.vault, operation.id)
    record.passed[ops.VERIFY] = record.passed[ops.VALIDATE]
    state.save_operation(wiki.vault, record)
    assert now() == protocol.PASSED
    draft.write_text(page(YEAST, body="Another word."))
    assert now() == protocol.OPEN, "a change needs new checks"
    for path in (draft.parent, draft):
        os.utime(path, (time.time() - 1000, time.time() - 1000))
    assert "last change 16 minutes ago" in status.text(wiki)
    ops.abandon(wiki, operation.id, "test")
    assert state.read_results(wiki.vault)[-1]["result"] == protocol.ABANDONED


# The detector.


def silent_until(detector: Detector, state: str, level: float, start: float) -> float:
    """Return after how many seconds of silence phi reaches this level."""
    now = start
    while detector.phi(state, now) < level:
        now += 1
    return now - start


def fed(state: str, gaps: list[float]) -> tuple[Detector, float]:
    detector, now = Detector(0), 0.0
    for gap in gaps:
        now += gap
        detector.beat(state, now)
    return detector, now


@pytest.mark.parametrize(("state", "gaps", "suspicious", "gone"), [
    (STARTING, [], 240, 370), (WORKING, [0.1] * 300, 240, 370), (TOOL, [30.0] * 5, 410, 670), (TOOL, [], 380, 640),
])
def test_the_numbers_in_the_documentation(state: str, gaps: list[float], suspicious: float, gone: float) -> None:
    detector, now = fed(state, gaps)
    assert silent_until(detector, state, SUSPICIOUS, now) == pytest.approx(suspicious, abs=8)
    assert silent_until(detector, state, GONE, now) == pytest.approx(gone, abs=8)


def test_no_silence_that_was_measured_is_suspicious() -> None:
    detector, now = fed(WORKING, [0.1] * 200)
    assert detector.phi(WORKING, now + 5) < 0.01
    detector, now = fed(TOOL, [28.0, 29.4, 30.3])
    assert detector.phi(TOOL, now + 31) < 0.01


def test_a_slow_session_gets_more_time() -> None:
    quick, slow = fed(WORKING, [0.1] * 50), fed(WORKING, [5.0, 60.0, 120.0, 20.0] * 10)
    assert silent_until(slow[0], WORKING, GONE, slow[1]) > silent_until(quick[0], WORKING, GONE, quick[1]) + 60


def test_phi_only_grows_and_a_sign_ends_it() -> None:
    detector, now = fed(WORKING, [0.1, 0.4, 2.0])
    values = [detector.phi(WORKING, now + second) for second in range(0, 5000, 10)]
    assert values == sorted(values)
    assert values[-1] == pytest.approx(99)
    detector.beat(WORKING, now + 5000)
    assert detector.phi(WORKING, now + 5001) < SUSPICIOUS


def test_a_pause_that_was_announced() -> None:
    detector, now = fed(WORKING, [0.1] * 10)
    detector.expect(600)
    assert detector.phi(WORKING, now + 700) < SUSPICIOUS
    assert detector.phi(WORKING, now + 1100) >= GONE
    detector.beat(WORKING, now + 700)
    assert detector.phi(WORKING, now + 1400) >= GONE, "it counted once"


def test_time_in_which_nobody_watched() -> None:
    there = [100.0]
    clock = Clock(longest_step=5, monotonic=lambda: there[0])
    detector = Detector(clock.tick())
    there[0] += 8 * 3600  # the computer slept
    assert detector.phi(WORKING, clock.tick()) < SUSPICIOUS
    for _ in range(90):
        there[0] += 5
        clock.tick()
    assert detector.phi(WORKING, clock.now) >= GONE
    there[0] -= 50
    assert clock.tick() == clock.now, "a clock that goes backwards does not"


# What a session says about itself.


def test_reading_a_session_in_pieces() -> None:
    text = b"".join(line + b"\n" for line in (
        b'{"type": "system", "subtype": "hook_response", "hook_event": "SessionStart"}',
        b'{"type": "system", "subtype": "init", "tools": ["Read", "Bash"]}', b"no json", b"[1]", b"[" * 5000,
        b'{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "a"}, 5]}}',
        b'{"type": "assistant", "parent_tool_use_id": "a", "message": {"content": [{"type": "tool_use", "id": "b"}]}}',
    ))
    for size in (1, 7, len(text)):
        stream = Stream()
        for start in range(0, len(text), size):
            stream.feed(text[start:start + size])
        assert (stream.greeted, stream.tools, stream.in_tool) == (True, ["Read", "Bash"], True)
        stream.feed(b'{"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "a"}]}}\n')
        assert not stream.in_tool, "what a helper does is part of the tool that waits for it"
        stream.feed(b'{"type": "result", "result": "\xc3\xa9"}')
        assert stream.result is None
        stream.close()
        assert stream.result == {"type": "result", "result": "é"}


def test_what_a_session_says_about_trouble() -> None:
    stream = Stream()
    stream.feed(b'{"type": "system", "subtype": "api_retry", "error": "overloaded", "retry_delay_ms": 4000, '
                b'"no_response": {"waited_ms": 1, "retry_wait_ms": 300000}}\n')
    assert (stream.trouble, stream.pause) == ("overloaded", 304)
    stream.feed(b'{"type": "assistant", "message": {"content": "x"}}\n')
    assert (stream.trouble, stream.pause) == (None, 0), "it is over"
    stream.feed(b'{"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "resetsAt": 5}}\n')
    assert stream.limited_until is None
    stream.feed(b'{"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": 5}}\n')
    assert stream.limited_until == 5
    stream.feed(b'{"type": "rate_limit_event", "rate_limit_info": {"status": "rejected"}}\n')
    assert stream.limited_until == 0, "it is a limit, also if nobody says until when"


# Real processes.


@pytest.fixture
def impatient(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(liveness, "PATIENCE", dict.fromkeys(liveness.PATIENCE, liveness.Patience(1.0, 0.05)))


def talk(tmp_path: Path, script: str) -> Session:
    files = [(tmp_path / name).open("w+b") for name in ("in", "out", "err")]
    return Session([sys.executable, "-uc", script], tmp_path, (files[0], files[1], files[2]), dict(os.environ))


def test_a_limit_without_a_time_is_a_limit(tmp_path: Path) -> None:
    said = '{"type": "rate_limit_event", "rate_limit_info": {"status": "rejected"}}'
    session = talk(tmp_path, f"print({said!r})\nraise SystemExit(1)")
    states_until(session, 20)
    assert (session.state, session.trouble()) == (protocol.TROUBLED, protocol.LIMIT)
    session.close()


def states_until(session: Session, seconds: float) -> list[str]:
    found: list[str] = []
    end = time.monotonic() + seconds
    while time.monotonic() < end and not session.ended:
        state = session.look()
        found += [state] if state not in found[-1:] else []
        time.sleep(0.02)
    return found


@pytest.mark.usefixtures("impatient")
def test_a_session_goes_through_its_states(tmp_path: Path) -> None:
    session = talk(tmp_path, """
import json, time
def say(**event): print(json.dumps(event)); time.sleep(0.3)
time.sleep(0.3)
say(type="system", subtype="init")
say(type="stream_event")
say(type="assistant", message={"content": [{"type": "tool_use", "id": "a"}]})
for _ in range(6): say(type="tool_progress")
say(type="user", message={"content": [{"type": "tool_result", "tool_use_id": "a"}]})
print('{"type": "result", "subtype": "success", "is_error": false}', end="")
""")
    assert states_until(session, 20) == [STARTING, WORKING, TOOL, WORKING, protocol.ANSWERED]
    assert (session.failure(), session.phi) == (None, 0)
    session.close()
    assert session.state == protocol.ANSWERED, "an end stays"


@pytest.mark.usefixtures("impatient")
def test_a_session_that_is_only_slow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(liveness, "GONE", 1e9)
    session = talk(tmp_path, "import time; print(1); time.sleep(2.5); print(2); time.sleep(0.5)")
    found = states_until(session, 20)
    assert found == [STARTING, protocol.SILENT, STARTING, protocol.TROUBLED]
    session.close()


@pytest.mark.usefixtures("impatient")
def test_a_session_that_is_lost(tmp_path: Path) -> None:
    session = talk(tmp_path, "import time; print(1); time.sleep(60)")
    start = time.monotonic()
    assert states_until(session, 20)[-1] == protocol.LOST
    assert 1 < time.monotonic() - start < 8
    with pytest.raises(ProcessLookupError):
        os.kill(session.pid, 0)
    session.close()
    assert SESSION.is_end(session.state)


@pytest.mark.usefixtures("impatient")
def test_a_judge_that_falls_silent_is_asked_once_more(installed: Wiki, claude: Callable[..., None]) -> None:
    question = child.Question("Well?", {}, "sonnet")
    claude("silent once")
    assert child.judge(installed.vault, question, seconds=30).data == {"name": "Bread"}
    claude("hang politely")
    answer = child.judge(installed.vault, question, seconds=30)
    assert (answer.data, answer.problem) == (None, "the session fell silent and was stopped (asked 2 times)")


def test_a_program_that_ends_while_somebody_looks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("self", "11", "12"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "environ").write_bytes(f"{MARK}=x-1\0".encode())
    read, look = Path.read_bytes, Path.stat

    def there(path: Path) -> Path:
        if path.parent.name == "11":
            raise ProcessLookupError(3, "No such process")
        return path

    monkeypatch.setattr(Path, "read_bytes", lambda self: read(there(self)))
    monkeypatch.setattr(Path, "stat", lambda self, **how: look(there(self), **how))
    monkeypatch.setattr("llm_wiki.session._PROC", tmp_path)
    assert _marked(["x-1"]) == [12]


@pytest.mark.parametrize("proc", [True, pytest.param(False, marks=pytest.mark.skipif(
    not Path("/proc/self/environ").exists(), reason="the other case looks with the real ps"))])
def test_only_our_own_variable_names_a_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, proc: bool,  # noqa: FBT001 - both ways to look
) -> None:
    """A person can look at an old session with `claude --resume <id>`, and that chat is not ours to end."""
    script, name = "import time; time.sleep(300)", str(uuid.uuid4())
    clean = {"PATH": os.environ["PATH"]}
    ours = [subprocess.Popen([sys.executable, "-c", script], env={**clean, MARK: ids, "Z": "z"})
            for ids in (name, f"44444444-dddd {name}")]
    others = [subprocess.Popen([sys.executable, "-c", script, "--resume", name], env=environment)
              for environment in (clean, {**clean, "NOTE": f"see {name} again"}, {**clean, MARK: "55555555-eeee"})]
    time.sleep(0.2)
    if not proc:  # as on macOS, where `ps -E` shows the environment behind the command
        (tmp_path / "ps").write_text(f"""#!{sys.executable}
import sys
from pathlib import Path
assert sys.argv[1:] == ["-A", "-ww", "-E", "-o", "pid=", "-o", "command="], sys.argv
for pid in {[each.pid for each in (*ours, *others)]}:
    parts = [Path(f"/proc/{{pid}}/{{name}}").read_bytes() for name in ("cmdline", "environ")]
    print(pid, b" ".join(parts).replace(b"\\0", b" ").decode())
""")
        (tmp_path / "ps").chmod(0o755)
        monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
        monkeypatch.setattr("llm_wiki.session._PROC", tmp_path / "nothing")
    try:
        assert sorted(_marked([name])) == sorted(each.pid for each in ours)
    finally:
        for each in (*ours, *others):
            each.kill()
            each.wait()


def test_a_judge_that_answers_and_does_not_end(
    installed: Wiki, claude: Callable[..., None], monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("llm_wiki.session._AFTER_RESULT", 0.3)
    claude("stays")
    assert child.judge(installed.vault, child.Question("Well?", {}, "sonnet"), seconds=30).data == {"name": "Bread"}


def test_a_signal_waits_until_the_outer_block_ends() -> None:
    steps = []
    with catchable(signal.SIGTERM), stopping.stoppable(), pytest.raises(stopping.StoppedError):  # noqa: PT012 - the order is what counts
        with stopping.held():
            with stopping.held():
                os.kill(os.getpid(), signal.SIGTERM)
                steps.append("inner")
            steps.append("outer")
        steps.append("never")
    assert steps == ["inner", "outer"]


def test_status_shows_the_verifiers_at_work(
    installed: Wiki, claude: Callable[..., None], tmp_path: Path,
) -> None:
    claude("hang politely")
    signs, seen = tmp_path / "signs.json", list[str]()
    over = threading.Event()

    def watch() -> None:
        while not over.wait(0.02):
            seen.extend(read_signs(signs))

    watcher = threading.Thread(target=watch)
    watcher.start()
    child.judge_all(installed.vault, [child.Question("Well?", {}, "sonnet", "x")], seconds=2, signs=signs)
    over.set()
    watcher.join()
    assert "x: starting, last sign of life 0 seconds ago" in seen
    assert not signs.exists()


def test_nothing_is_left_of_a_session_whose_driver_died() -> None:
    script = ("import subprocess, sys, time; subprocess.Popen(['sleep', '300'], start_new_session=True); "
              "print(1, flush=True); time.sleep(300)")
    mark, other = "11111111-aaaa", "22222222-bbbb"
    started = [subprocess.Popen([sys.executable, "-c", script, "--session-id", each], stdout=subprocess.PIPE)
               for each in (mark, other)]
    for process in started:
        assert process.stdout
        process.stdout.readline()
        # The system does this for a process whose parent died.
        threading.Thread(target=process.wait, daemon=True).start()
    listing = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True, check=True).stdout
    below = [int(line.split()[0]) for line in listing.splitlines() if int(line.split()[1]) == started[0].pid]
    stop_leftovers(mark)
    assert started[0].wait(10) != 0
    assert started[1].poll() is None, "another session goes on"
    assert len(below) == 1
    with pytest.raises(ProcessLookupError):
        os.kill(below[0], 0)
    stop_leftovers(other)
    started[1].wait(10)
