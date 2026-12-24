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


def main() -> int:
    if sys.argv[1:] == ["--version"]:
        sys.stdout.buffer.write(os.fsencode(os.environ.get("FAKE_VERSION", "2.1.354 (Claude Code)")))
        return 0
    mode = os.environ.get("FAKE_CLAUDE", "good")
    Path("fake-claude-call.json").write_text(json.dumps({"arguments": sys.argv[1:], "stdin": sys.stdin.read(),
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
        Path("pids.tmp").write_text(started)
        Path("pids.tmp").rename("fake-claude-pids")
        time.sleep(300)
    if mode == "crash":
        print("API Error: no luck", file=sys.stderr)
        return 1
    tools = ["Read", "Glob", "Grep", "StructuredOutput", *(["Bash"] if mode == "extra tool" else [])]
    print(json.dumps({"type": "system", "subtype": "init", "tools": 5 if mode == "tools of a kind" else tools}))
    print("not json")
    if mode == "deep":
        print("[" * 300_000)
        return 0
    result: dict[str, Any] = {"type": "result", "subtype": "success", "is_error": False,
                              "structured_output": {"name": "" if mode == "no rules" else os.environ["FAKE_NAME"]}}
    if mode == "error":
        result |= {"is_error": True, "result": "Not logged in"}
    if mode == "cut":
        result |= {"subtype": "error_max_turns"}
    if mode == "no answer":
        del result["structured_output"]
    print(json.dumps(result))
    return 1 if mode == "bad exit" else 0


sys.exit(main())
