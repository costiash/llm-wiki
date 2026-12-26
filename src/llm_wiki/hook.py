"""The answers to the hooks of Claude Code. They run at every call of a tool, so they load only what they need."""

from __future__ import annotations

import contextlib
import json
import os
import sys
import warnings
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from llm_wiki.errors import WikiError
from llm_wiki.paths import Vault, find_vault, own_vault
from llm_wiki.protocol import MARK

_ONE_FILE = {"Read": "file_path", "Edit": "file_path", "Write": "file_path", "MultiEdit": "file_path",
             "NotebookEdit": "notebook_path"}


def run(*, project: bool) -> int:
    """Answer the call on the standard input. Exit code 2 refuses it, so no failure here can let one through."""
    try:
        vault = own_vault() or find_vault(Path.cwd())
        call = json.loads(sys.stdin.buffer.read())
        if project and is_elsewhere(vault, call):
            print("{}", flush=True)
            return 0
        from llm_wiki import guard  # noqa: PLC0415 - reading it takes most of the time

        warnings.simplefilter("ignore")  # Python has something to say about odd patterns in a command
        said = guard.answer(guard.decide(vault, call, project=project))
        _first_look(vault, call)
        print(said, end="", flush=True)
    except Exception as error:  # noqa: BLE001 - see above
        from llm_wiki.log import one_line  # noqa: PLC0415

        # The kind says more than the text of an error that nobody expected.
        said = str(error) if isinstance(error, (WikiError, OSError)) else f"{type(error).__name__}: {error}"
        print(f"llm-wiki: the guard cannot check this call: {one_line(said)[:500]}", file=sys.stderr)
        return 2
    return 0


def _first_look(vault: Vault, call: Mapping[str, Any]) -> None:
    if os.environ.get(MARK) or "command" not in call["tool_input"]:
        return
    with contextlib.suppress(Exception):  # the guard comes first, and `after` says what is wrong
        session = _session(call)
        try:
            os.utime(vault.seen_by(session), follow_symlinks=False)  # so that nobody takes this session for an old one
        except FileNotFoundError:
            from llm_wiki import watch  # noqa: PLC0415 - needed once in a session

            watch.begin(vault, session)


def _session(call: Mapping[str, Any]) -> str:
    """Return who hears the answer. An agent of a session has a context of its own."""
    return f"{call.get('session_id')} {call.get('agent_id')}"


def after() -> int:
    """Say what the command that just ran has changed, if only the tool may change it. It cannot be refused any more, so
    this never fails: a session goes on, and hears why nobody could look."""
    event = "PostToolUse"
    keep = None
    try:
        call = json.loads(sys.stdin.buffer.read())
        event = str(call["hook_event_name"])
        from llm_wiki import watch  # noqa: PLC0415 - so that a failure is said as well

        vault = own_vault() or find_vault(Path.cwd())
        said = ""
        if event not in watch.EVENTS:  # `doctor` asks whether this runs
            watch.try_out(vault)
        elif not os.environ.get(MARK):
            news = watch.after(vault, _session(call))
            said, keep = str(news), news.keep
    except Exception as error:  # noqa: BLE001 - see above
        from llm_wiki.log import one_line  # noqa: PLC0415

        said = f"nobody could look whether this command changed the wiki: {type(error).__name__}: {error}"
        said = one_line(said)[:500]
    print(json.dumps({"systemMessage": f"llm-wiki: {said}", "hookSpecificOutput": {
        "hookEventName": event, "additionalContext": f"llm-wiki: {said}"}}) if said else "{}", flush=True)
    if keep:  # only now: who stops this before gets the news again
        with contextlib.suppress(Exception):
            keep()
    return 0


def is_elsewhere(vault: Vault, call: Mapping[str, Any]) -> bool:
    """Return whether a call only opens one file that is not in the wiki. Then a session of the project may do it."""
    name = _ONE_FILE.get(str(call["tool_name"]))
    path, cwd = call["tool_input"].get(name), call.get("cwd")
    if not (isinstance(path, str) and path and not path.startswith("~") and isinstance(cwd, str) and cwd):
        return False  # the guard looks closer
    if "\0" in path + cwd:  # no file can have such a name
        return False
    if any(os.path.normpath(os.path.join(folder, path)).startswith(f"{root}/raw/")  # noqa: PTH118
           for folder in (cwd, os.path.realpath(cwd)) for root in (vault.root, vault.root.resolve())):
        return False  # raw/, or a link in it, can lead to another disk
    real = Path(os.path.realpath(os.path.join(cwd, path)))  # noqa: PTH118 - Path would take out a ..
    for folder in (real, *real.parents):  # through a mount, or in other capitals, it can have another path
        with contextlib.suppress(OSError, ValueError):
            if folder.samefile(vault.root) or (vault.raw.exists() and folder.samefile(vault.raw)):
                return False  # raw/ can be a link to another disk
    return True
