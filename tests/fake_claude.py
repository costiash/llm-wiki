"""Stands in for the `claude` command in the offline tests. FAKE_CLAUDE in the environment says how it behaves."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any


def say(**event: object) -> None:
    print(json.dumps(event), flush=True)


def author(source: str) -> int:  # noqa: C901, PLR0912, PLR0915 - one step per way to behave
    """Ingest a source as `/wiki-ingest` does, with the real tool. FAKE_AUTHOR: source -> what its sessions do, one
    after the other; the last one goes on for ever. FAKE_PAGES: source -> page -> text."""
    tries = Path(f"fake-author-{source}")
    before = tries.read_text().splitlines() if tries.exists() else []
    tries.write_text("\n".join([*before, json.dumps(sys.argv[1:])]))
    todo = json.loads(os.environ.get("FAKE_AUTHOR", "{}")).get(source, ["good"])
    does = todo[min(len(before), len(todo) - 1)]
    if does != "no hooks":
        say(type="system", subtype="hook_response", hook_event="SessionStart")
    say(type="system", subtype="init", tools=["Bash"])
    if does == "silent":
        time.sleep(300)
    say(type="stream_event")
    if does == "no hooks":
        time.sleep(300)
    if does.startswith("crashes over"):
        say(type="user", message={"content": [{"type": "tool_result", "content": "Usage limits. Prompt is too long."}]})
    if does.startswith("crashes"):
        os._exit(134)

    def wait_for_a_person() -> None:
        Path("session-waits").touch()
        while not Path("person-has-begun").exists():
            time.sleep(0.02)

    if does == "waits for a person":
        wait_for_a_person()
    if does == "dies while it begins":  # and its command has not begun yet
        subprocess.Popen(["sh", "-c", f"sleep 1; exec .llm-wiki/bin/llm-wiki op begin ingest {source}"],
                         start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.kill(os.getpid(), signal.SIGKILL)
    while does == "cannot reach Claude":
        say(type="system", subtype="api_retry", retry_delay_ms=100, error="server_error")
        time.sleep(0.1)

    def tool(*arguments: str, **changed: str) -> str:
        name = " ".join(arguments[:2])
        say(type="assistant", message={"content": [{"type": "tool_use", "id": name}]})
        if does == f"hang in {name}":
            time.sleep(300)
        done = subprocess.run([".llm-wiki/bin/llm-wiki", *arguments], capture_output=True, text=True, check=False,
                              env={**os.environ, **changed}, start_new_session=True)
        say(type="user", message={"content": [{"type": "tool_result", "tool_use_id": name}]})
        if does == f"hang after {name}":
            time.sleep(300)
        return done.stdout

    ends: dict[str, dict[str, object]] = {
        "limit": {"result": "You've hit your session limit"}, "offline": {"result": "API Error: Connection error."},
        "no access": {"result": "Not logged in"}, "too long": {"result": "Prompt is too long", "api_error_status": 400}}
    if does.startswith("limit"):
        say(type="rate_limit_event", rate_limit_info={"status": "rejected", "resetsAt": 1})
    if does == "limit, then too long":  # it went on, on extra credit
        say(type="assistant", message={"content": []})
        does = "too long"
    if does in ends:
        say(type="result", subtype="success", is_error=True, **ends[does])
        return 1
    if does != "nothing":
        verdicts: dict[str, dict[str, Any]] = {"neutrality-auditor": {"verdict": "CLEAN", "findings": []},
                                               "coverage-verifier": {"verdict": "PASS", "findings": []}}
        if does == "drift":
            verdicts["neutrality-auditor"] = {"verdict": "DRIFT", "findings": [
                {"severity": "critical", "page": "", "problem": "slanted", "evidence": "x"}]}
        trouble = {"failed verifiers": "API Error: Connection error.", "no verdict, then drift": "Overloaded",
                   "verifiers at the limit": "usage limit reached",
                   "too long for the verifiers": "Prompt is too long"}.get(does)
        judges = {"FAKE_CLAUDE": "verdicts", "FAKE_VERDICTS": json.dumps(
            dict.fromkeys(verdicts, trouble) if trouble else verdicts)}
        if does == "silent verifiers":
            judges["FAKE_CLAUDE"] = "hang"
        begun = tool("op", "begin", "ingest", source).split()
        if not begun:
            say(type="result", subtype="success", is_error=False, result="The wiki is busy.")
            return 0
        op_id = begun[1]
        if does == "waits after op begin":
            wait_for_a_person()
            say(type="result", subtype="success", is_error=False, result="My operation is gone.")
            return 0
        staging = Path(".work", "ops", op_id, "staging")
        choices = json.loads((staging / "dispositions.json").read_text())
        choices["skip"] = {path.stem: "other" for path in Path("wiki").glob("*-*.md")}
        (staging / "dispositions.json").write_text(json.dumps(choices))
        for slug, text in json.loads(os.environ["FAKE_PAGES"])[source].items():
            (staging / f"{slug}.md").write_text("" if does == "bad form" else text)
        if does == "dies while it verifies":
            tool("op", "validate", "--op", op_id)
            subprocess.Popen([".llm-wiki/bin/llm-wiki", "op", "verify", "--op", op_id], start_new_session=True,
                             env={**os.environ, "FAKE_CLAUDE": "hang"}, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
            while not all(Path(f"fake-claude-pids-{judge}").exists() for judge in verdicts):
                time.sleep(0.02)
            os.kill(os.getpid(), signal.SIGKILL)
        for _ in range(3 if does in {"drift", "bad form"} else 1):
            tool("op", "validate", "--op", op_id)
            tool("op", "verify", "--op", op_id, **judges)
        if does == "no verdict, then drift":
            drift = {"verdict": "DRIFT", "findings": [
                {"severity": "critical", "page": "", "problem": "x", "evidence": "x"}]}
            tool("op", "verify", "--op", op_id, FAKE_CLAUDE="verdicts",
                 FAKE_VERDICTS=json.dumps({**verdicts, "neutrality-auditor": drift}))
        elif does != "gives up":
            tool("op", "commit", "--op", op_id)
    does_what = "\x1b[2JThis wiki works.\u202e" if does == "nothing" else "This is what I did."
    say(type="result", subtype="success", is_error=False, result=does_what)
    if does == "stays":
        time.sleep(300)
    return 0


def asked(agent: str) -> int:
    """Play a part in answering a question. FAKE_ASK: agent -> what its sessions do, one after the other; the last one
    goes on for ever. Each is a set of fields for the result, and `exit`, `hang`, `kill` and `run` (a command)."""
    calls = Path(f"fake-ask-{agent}")
    before = calls.read_text().splitlines() if calls.exists() else []
    calls.write_text("\n".join([*before, json.dumps({"arguments": sys.argv[1:], "stdin": sys.stdin.read()})]))
    todo = json.loads(os.environ["FAKE_ASK"])[agent]
    does = todo[min(len(before), len(todo) - 1)]
    say(type="system", subtype="init", model="fake-model-5", tools=["Read", "Glob", "Grep", "StructuredOutput"])
    if "run" in does:
        subprocess.run(["sh", "-c", does.pop("run")], check=True)
    if does.pop("kill", False):  # the worker, which started this
        os.kill(os.getppid(), signal.SIGKILL)
        time.sleep(300)
    if does.pop("hang", False):
        Path(f"fake-ask-hangs-{agent}").write_text(str(os.getpid()))
        time.sleep(300)
    code = does.pop("exit", 0)
    say(**{"type": "result", "subtype": "success", "is_error": False, **does})
    return int(code)


def main() -> int:  # noqa: C901, PLR0912 - one step per way to behave
    if sys.argv[1:] == ["--version"]:
        sys.stdout.buffer.write(os.fsencode(os.environ.get("FAKE_VERSION", "2.1.354 (Claude Code)")))
        return 0
    if len(sys.argv) > 2 and sys.argv[2].startswith("/wiki-ingest "):
        return author(sys.argv[2].split()[1])
    mode = os.environ.get("FAKE_CLAUDE", "good")
    agent = f"-{sys.argv[sys.argv.index('--agent') + 1]}" if "--agent" in sys.argv else ""
    if mode == "ask":
        return asked(agent.removeprefix("-"))
    Path(f"fake-claude-call{agent}.json").write_text(json.dumps({"arguments": sys.argv[1:], "stdin": sys.stdin.read(),
                                                         "memory": os.environ.get("CLAUDE_CODE_DISABLE_AUTO_MEMORY")}))
    if mode.startswith("hang"):
        # Like Claude: its command runs in a process group of its own, and is still there after a hard kill.
        command = subprocess.Popen(["sh", "-c", "sleep 300 & echo $!; wait"], start_new_session=True,
                                   stdout=subprocess.PIPE, text=True)
        if mode == "hang politely":  # Claude stops its commands when it is asked to end
            def end(*_: object) -> None:
                os.killpg(command.pid, signal.SIGKILL)
                command.wait()
                sys.exit(1)

            signal.signal(signal.SIGTERM, end)
        started = f"{os.getpid()} {command.pid} {command.stdout.readline().strip()}" if command.stdout else ""
        Path(f"pids{agent}.tmp").write_text(started)
        Path(f"pids{agent}.tmp").rename(f"fake-claude-pids{agent}")
        time.sleep(300)
    if mode == "silent once" and not (once := Path(f"fake-claude-was-here{agent}")).exists():
        once.touch()
        time.sleep(300)
    if mode == "crash":
        print("API Error: no luck", file=sys.stderr)
        return 1
    tools = ["Read", "Glob", "Grep", "StructuredOutput", *(["Bash"] if mode == "extra tool" else [])]
    print(json.dumps({"type": "system", "subtype": "init", "model": "fake-model-5",
                      "tools": 5 if mode == "tools of a kind" else tools}))
    print("not json")
    if mode == "deep":
        print("[" * 300_000)
        return 0
    result: dict[str, Any] = {"type": "result", "subtype": "success", "is_error": False,
                              "structured_output": {"name": "" if mode == "no rules" else os.environ.get("FAKE_NAME")}}
    if mode == "verdicts":  # agent -> its answer; none is a failed session
        answer = json.loads(os.environ["FAKE_VERDICTS"])[agent.removeprefix("-")]
        result |= {"structured_output": answer} if isinstance(answer, dict) else {
            "is_error": True, "result": answer or "usage limit reached"}
    if mode == "error":
        result |= {"is_error": True, "result": "Not logged in"}
    if mode == "cut":
        result |= {"subtype": "error_max_turns"}
    if mode == "no answer":
        del result["structured_output"]
    print(json.dumps(result), flush=True)
    if mode == "stays":
        time.sleep(300)
    return 1 if mode == "bad exit" else 0


sys.exit(main())
