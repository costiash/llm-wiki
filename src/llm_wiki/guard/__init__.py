"""The hook that looks at every edit and every shell command of a session in the wiki, before it runs.

It says no to writing where only the tool writes, and lets a person decide where that is a person's business. It is a
fence, not a wall: a program can build a path that no text check sees. `status` and `doctor` find what got past it.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from llm_wiki.guard.commands import _CommandsMixin
from llm_wiki.guard.effects import _EffectsMixin
from llm_wiki.guard.expansions import _ExpansionsMixin
from llm_wiki.guard.helpers import _files
from llm_wiki.guard.model import ASK, COMPOSED, DENY, MAYBE, WEAK, Decision, _strictest
from llm_wiki.guard.places import _PlacesMixin
from llm_wiki.guard.project import _ProjectMixin
from llm_wiki.guard.tables import _HARD_SECONDS, _MAX_FILES, _READ_TOOLS
from llm_wiki.guard.words import _WordsMixin
from llm_wiki.paths import Vault

__all__ = [
    "ASK",
    "COMPOSED",
    "DENY",
    "MAYBE",
    "WEAK",
    "_HARD_SECONDS",
    "_MAX_FILES",
    "Decision",
    "_Judge",
    "_files",
    "answer",
    "decide",
]


def decide(vault: Vault, call: Mapping[str, Any], *, project: bool = False) -> Decision | None:
    """Return what to say about a tool call, or None to leave it to the usual permissions.

    `project`: the session works on the project around the wiki. There the wiki is for reading only, raw/ is closed,
    and whatever does not touch the wiki is none of our business.
    """
    given = call["tool_input"]
    cwd = call.get("cwd")
    cwd = str(vault.root) if cwd is None or cwd == "" else cwd
    if not isinstance(cwd, str):
        raise TypeError("the folder of this call is no text")
    judge = _Judge(vault, cwd, project=project)
    if project and call.get("tool_name") in _READ_TOOLS:
        return judge.look(call["tool_name"], given)
    if isinstance(given.get("command"), str):
        return judge.command(given["command"])
    paths = [given[name] for name in ("file_path", "notebook_path", "path") if isinstance(given.get(name), str)]
    if not paths:
        return Decision(DENY, "this call names no file, so llm-wiki cannot tell what it would change")
    return _strictest(judge.edit(path) for path in paths)


def answer(decision: Decision | None) -> str:
    """Return what the hook prints. Claude Code lets a call through if it cannot read this, so it is all or nothing.

    Without an opinion it prints an empty object: the hook command takes silence for a guard that did not run.
    """
    if decision is None:
        return "{}"
    return json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": decision.kind,
        "permissionDecisionReason": f"llm-wiki: {decision.reason}"}})


class _Judge(_PlacesMixin, _ProjectMixin, _CommandsMixin, _EffectsMixin, _WordsMixin, _ExpansionsMixin):
    """Follows a command the way a shell runs it, and judges every place it writes to.

    What is not certain is taken in every way it can be meant: both branches of a condition, a loop until nothing new
    comes out of it, and a `cd` with the folder before and after it, if it can fail.

    """
