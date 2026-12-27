"""`llm-wiki doctor`: check everything the wiki depends on. Changes nothing and installs nothing."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from llm_wiki import __version__, child, config, history, readers, rules, signoff, state, status, tx, yamlio
from llm_wiki.ask import worker
from llm_wiki.config import Config
from llm_wiki.errors import WikiError
from llm_wiki.install import files, init, merge, upgrade
from llm_wiki.log import one_line
from llm_wiki.paths import Vault
from llm_wiki.state import Wiki

OK = "ok"
NOTE = "note"
PROBLEM = "PROBLEM"
CHILD_SECONDS = 180
GUARD_SECONDS = 10
_T = TypeVar("_T", dict[str, Any], list[Any])
_LOCAL = "settings.local.json"
_REPAIR = "`llm-wiki upgrade` puts it right"
_VAULT_GUARD_CMD = (
    'said=$("$CLAUDE_PROJECT_DIR"/.llm-wiki/bin/llm-wiki guard) && case $said in \'{\'*) '
    'printf \'%s\\n\' "$said"; exit 0 ;; esac; echo \'llm-wiki: the guard gave no answer, so nothing is let through. '
    "To find out why, a person runs this in the folder of the wiki: python3 .llm-wiki/llm-wiki.pyz doctor. If that "
    "says nothing or fails, `llm-wiki upgrade` puts the files back' >&2; exit 2"
)
_VAULT_AFTER_CMD = '"$CLAUDE_PROJECT_DIR"/.llm-wiki/bin/llm-wiki guard --after 2>/dev/null || :'
_PROJECT_GUARD_TMPL = (
    'tool="$CLAUDE_PROJECT_DIR"/{{command}}; said=$("$tool" guard --project) && case $said in \'{\'*) '
    'printf \'%s\\n\' "$said"; exit 0 ;; esac; case $(printf \'{"tool_name":"Bash","tool_input":'
    '{"command":"true"},"cwd":"/"}\' | "$tool" guard --project 2>/dev/null) in \'{\'*) '
    "echo 'llm-wiki: the guard of the wiki could not check this call, so it is not let through' >&2; exit 2 ;; "
    'esac; printf \'%s\\n\' \'{"systemMessage": "llm-wiki does not run here, so nothing keeps this session from '
    "changing the wiki in {{folder}}/ with a command. The project itself is not affected. To find out why, run this: "
    'python3 \\"{{folder}}/.llm-wiki/llm-wiki.pyz\\" doctor"}\''
)
_PROJECT_AFTER_TMPL = 'tool="$CLAUDE_PROJECT_DIR"/{{command}}; "$tool" guard --after 2>/dev/null || :'


def _is_expected_hook_command(wiki: Wiki, side: str, command: object, *, after: bool) -> bool:
    if not isinstance(command, str):
        return False
    if side == "vault":
        return command == (_VAULT_AFTER_CMD if after else _VAULT_GUARD_CMD)
    folder = wiki.vault.root.name
    if not folder or upgrade._NO_NAME.search(folder):  # noqa: SLF001 - shared folder name policy
        return False
    quoted = shlex.quote(f"{folder}/{files.LAUNCHER}")
    template = _PROJECT_AFTER_TMPL if after else _PROJECT_GUARD_TMPL
    return command == template.replace("{{command}}", quoted).replace("{{folder}}", folder)
_QUESTION = ("What is this wiki called? Its name is in the project instructions you were given at the start "
             "(CLAUDE.md). Take it from there, word for word, and do not open any file. If you were given no such "
             "instructions, answer with an empty name.")
_ANSWER = {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"],
           "additionalProperties": False}


@dataclass(frozen=True)
class Finding:
    level: str
    text: str

    def __str__(self) -> str:
        return f"{self.level:<8}{self.text}"


def run(vault: Vault, *, ask_claude: bool = True) -> Iterator[Finding]:
    """Yield the findings one by one, because the last check takes a while."""
    checks: list[Callable[[Wiki], Iterator[Finding]]] = [
        _versions, _readers, _parts, _installed, _rules, _agents, _guard, _after, _hooks, _project_side, _pages, _raw,
        _history, _baseline, _open_work, _sandbox,
    ]
    try:
        wiki = Wiki(vault, config.load(vault.config))
        checks += [_written_settings, *([_judge] if ask_claude else [])]
    except WikiError as error:
        yield Finding(PROBLEM, one_line(str(error)))
        wiki = Wiki(vault, Config("unknown"))  # the other checks do not look at the settings
    said = set()
    for check in checks:
        for finding in _guarded(check, wiki):
            if finding not in said:  # two checks can stumble over the same damaged file
                yield finding
            said.add(finding)
    if not ask_claude:
        yield Finding(NOTE, "did not start a Claude session, as you asked; so its sign-in and tools are not checked")


def _guarded(check: Callable[[Wiki], Iterator[Finding]], wiki: Wiki) -> Iterator[Finding]:
    """One check that cannot run is a finding, and the others still run."""
    try:
        yield from check(wiki)
    except Exception as error:  # noqa: BLE001 - any file can hold anything
        yield Finding(PROBLEM, status.describe(error))


def _versions(_: Wiki) -> Iterator[Finding]:
    yield Finding(OK, f"llm-wiki {__version__}, Python {'.'.join(map(str, sys.version_info[:3]))}")
    found = child.version()
    shown, needed = (".".join(map(str, number)) for number in (found, child.MINIMUM_VERSION))
    if found < child.MINIMUM_VERSION:
        yield Finding(PROBLEM, f"Claude Code is {shown}, and llm-wiki needs {needed} or newer: run `claude update`")
    else:
        yield Finding(OK, f"Claude Code {shown}")


def _readers(_: Wiki) -> Iterator[Finding]:
    yield Finding(OK, "reader for Markdown and text")
    for tool in readers.TOOLS:
        problem = readers.tool_problem(tool)
        if problem:
            yield Finding(NOTE, f"cannot read {tool.needed_for}: `{tool.command}` {problem}. Install: {tool.install}")
        else:
            yield Finding(OK, f"reader for {tool.needed_for.split(' (')[0]}")


def _parts(wiki: Wiki) -> Iterator[Finding]:
    if broken := status.broken_parts(wiki.vault):
        yield Finding(PROBLEM, f"missing, or cannot be opened: {', '.join(broken)}")


def _installed(wiki: Wiki) -> Iterator[Finding]:
    record = _record(wiki)
    if record["version"] != __version__:
        yield Finding(NOTE, f"this wiki was set up by llm-wiki {record['version']}, and this is {__version__}. "
                            "`llm-wiki upgrade` brings its files to the version of the installation; if that one is "
                            "older, run install.sh first")
    yield from _compare(wiki.vault.root, record["managed"], "file of the tool")
    if waiting := [path for path in record["beside"] if (wiki.vault.root / path).exists()]:
        yield Finding(NOTE, f"newer versions of files you changed: {status.shorten(waiting)}. Take over what you need "
                            "and delete them")
    if (state.read_bytes(wiki.vault.launcher) or b"").startswith(b"#!/bin/sh\r"):
        yield Finding(PROBLEM, f"{wiki.vault.launcher} has the line ends of Windows, and cannot run")
    for left in sorted(wiki.vault.root.parent.glob(f"{init.NEW}*")):
        yield Finding(NOTE, f"{left} was left behind by an `llm-wiki init` that was cut off; you can delete it")
    if wiki.vault.launcher.is_file() and not os.access(wiki.vault.launcher, os.X_OK):
        yield Finding(PROBLEM, f"{wiki.vault.launcher} may not be run: use `chmod +x` on it")


def _written_settings(wiki: Wiki) -> Iterator[Finding]:
    record = _record(wiki)
    now = json.loads(json.dumps(files.written_settings(wiki.config)))
    changed = [name for name, value in now.items() if record["settings"].get(name) != value]
    if changed:
        yield Finding(PROBLEM, f"{wiki.vault.config.name} has a new {' and '.join(changed)}, which the files of the "
                               "tool do not have yet. Run `llm-wiki upgrade`")


def unguarded(wiki: Wiki) -> list[str]:
    """Return why a session that the tool starts here would run without the guard."""
    try:
        found = [*_rules(wiki, ("vault",)), *_guard(wiki, ("vault",))]
        if _json(wiki.vault.settings).get("disableAllHooks"):  # the only settings that such a session reads
            found.append(Finding(PROBLEM, f"{wiki.vault.settings} switches off all hooks"))
    except (WikiError, OSError, subprocess.TimeoutExpired) as error:
        return [status.describe(error)]
    return [finding.text for finding in found if finding.level == PROBLEM]


def _rules(wiki: Wiki, sides: Collection[str] = ("vault", "project")) -> Iterator[Finding]:
    """Check what the settings files must hold. A session does not say that it skipped a broken one."""
    root = wiki.vault.root
    for side in sides:
        folder = root if side == "vault" else root.parent
        path, wanted = folder / files.SETTINGS, _record(wiki)["deny"].get(side)
        if not wanted:
            continue
        if side == "project" and not path.exists():
            yield Finding(PROBLEM, f"{path} is missing, and it kept the project's sessions from changing the wiki. "
                                   f"{_REPAIR}")
            continue
        settings = _json(path)
        there = _part(_part(settings, "permissions", dict), "deny", list)
        if gone := [rule for rule in wanted if rule not in there]:
            yield Finding(PROBLEM, f"{path} no longer holds these rules, which protect the wiki: {', '.join(gone)}")
        hooks = _part(settings, "hooks", dict)
        if side == "vault" and "status --session" not in json.dumps(_part(hooks, "SessionStart", list)):
            yield Finding(PROBLEM, f"{path} no longer runs `llm-wiki status --session` when a session starts")
        if not merge.runs(_part(hooks, "PreToolUse", list), _record(wiki)["guard"].get(side, [])):
            yield Finding(PROBLEM, f"{path} no longer runs `llm-wiki guard` before every edit and command")


def _guard(wiki: Wiki, sides: Collection[str] = ("vault", "project")) -> Iterator[Finding]:
    """Start the hook the way Claude Code does, with a call it has to refuse. _rules says if the settings lack it."""
    guards = _record(wiki)["guard"]
    for side in sides:
        root = wiki.vault.root if side == "vault" else wiki.vault.root.parent
        call = {"tool_name": "Write", "tool_input": {"file_path": str(wiki.vault.index)}, "cwd": str(root)}
        environment = {**os.environ, "CLAUDE_PROJECT_DIR": str(root)}
        for command in [hook["command"] for group in guards.get(side, []) for hook in group["hooks"]]:
            if not _is_expected_hook_command(wiki, side, command, after=False):
                yield Finding(PROBLEM, f"{wiki.vault.installed} holds an unexpected guard command and was not run. "
                                       f"{_REPAIR}")
                continue
            done = subprocess.run(["/bin/sh", "-c", command], input=json.dumps(call), capture_output=True, text=True,
                                  cwd=root, env=environment, timeout=GUARD_SECONDS, check=False)
            if done.returncode == 0 and '"deny"' in done.stdout:
                yield Finding(OK, "the guard refuses writes where only the tool writes" if side == "vault" else
                              "and the same from a session of the project")
                continue
            errors = "\n".join(line for line in done.stderr.splitlines() if "the guard gave no answer" not in line)
            said = one_line(errors or done.stdout)[:300] or f"it said nothing (exit code {done.returncode})"
            yield Finding(PROBLEM, f"the guard does not work, so a session in the wiki cannot run a command: {said}"
                          if side == "vault" else
                          f"the guard does not work for sessions of the project, so they can change the wiki: {said}")


def _after(wiki: Wiki) -> Iterator[Finding]:
    """Check the second net: that the settings have the look after each command, and that it runs."""
    record = _record(wiki)
    if not isinstance(record.get("after"), dict):
        yield Finding(PROBLEM, f"nothing looks after a command whether it changed the wiki. {_REPAIR}")
        return
    for side, events in record["after"].items():
        root = wiki.vault.root if side == "vault" else wiki.vault.root.parent
        if not (root / files.SETTINGS).exists():
            continue  # _rules says so
        hooks = _part(_json(root / files.SETTINGS), "hooks", dict)
        if gone := [event for event, groups in events.items() if not merge.runs(_part(hooks, event, list), groups)]:
            yield Finding(PROBLEM, f"{root / files.SETTINGS} no longer runs `llm-wiki guard --after` after every "
                                   f"command ({', '.join(gone)}). " + (_REPAIR if side == "project" else
                                   f"`llm-wiki upgrade` puts the file of this version beside it, as {files.SETTINGS}"
                                   ".new: take the hooks over from there"))
            continue
        commands = {hook["command"] for groups in events.values() for group in groups for hook in group["hooks"]}
        for command in sorted(commands):
            if not _is_expected_hook_command(wiki, side, command, after=True):
                yield Finding(PROBLEM, f"{wiki.vault.installed} holds an unexpected post-command hook and was not run. "
                                       f"{_REPAIR}")
                continue
            done = subprocess.run(["/bin/sh", "-c", command], input='{"hook_event_name": "doctor"}', cwd=root,
                                  capture_output=True, text=True, timeout=GUARD_SECONDS, check=False,
                                  env={**os.environ, "CLAUDE_PROJECT_DIR": str(root)})
            if done.stdout.strip() == "{}":
                yield Finding(OK, "after each command it looks whether the wiki is as the tool left it"
                              if side == "vault" else "and the same in a session of the project")
            else:
                yield Finding(PROBLEM, "the look after each command does not work"
                              f"{' in sessions of the project' * (side == 'project')}: "
                              f"{one_line(done.stdout)[:300] or 'it said nothing'}")


def _hooks(wiki: Wiki) -> Iterator[Finding]:
    root = wiki.vault.root
    path, ignored = _switched_off(root)
    if path:
        yield Finding(PROBLEM, f"{path} switches off all hooks: the guard does not run, and a session is not told what "
                               "state the wiki is in")
    if _record(wiki)["project"]:
        outside, more = _switched_off(root.parent)
        ignored = list(dict.fromkeys([*ignored, *more]))
        if outside and outside != path:
            yield Finding(PROBLEM, f"{outside} switches off all hooks: nothing keeps a session of the project from "
                                   "changing the wiki")
    for path in ignored:
        yield Finding(PROBLEM, f"{path} is ignored by Claude Code, because disableAllHooks in it is not true or false")


def _switched_off(root: Path) -> tuple[Path | None, list[Path]]:
    """Return the file that switches off the hooks of a session in this folder, and the files that count for nothing."""
    said = [(path, settings["disableAllHooks"]) for path in _settings_files(root)
            if "disableAllHooks" in (settings := _json(path))]
    # The last of the local files decides. If they say nothing, one of the others is enough to switch the hooks off.
    local = [(path, value) for path, value in said if path.name == _LOCAL and isinstance(value, bool)]
    return (next((path for path, value in local[-1:] or said if value is True), None),
            [path for path, value in said if not isinstance(value, bool)])


def _settings_files(root: Path) -> list[Path]:
    """Return the settings files that Claude Code reads for a session in this folder, and that hold something."""
    own = os.environ.get("CLAUDE_CONFIG_DIR")
    paths = [(Path(own) if own else Path.home() / ".claude") / "settings.json", root / ".claude" / "settings.json",
             root / ".claude" / _LOCAL]
    if repository := _repository(root):
        paths.append(repository / ".claude" / _LOCAL)
    return [path for path in dict.fromkeys(paths)
            if path.exists() and not (path.is_file() and not path.read_bytes().strip())]


def _repository(root: Path) -> Path | None:
    """Return the git repository whose local settings count here: for a worktree the main one, never the home folder."""
    around = next((folder for folder in (root, *root.parents) if (folder / ".git").exists()), None)
    if around is None:
        return None
    git = around / ".git"
    if git.is_file():
        # Claude Code reads this as UTF-8, damaged or not.
        place = around / git.read_text(encoding="utf-8", errors="replace").removeprefix("gitdir:").strip()
        back = state.read_bytes(place / "gitdir") if (place / "gitdir").is_file() else None
        # Only a worktree names its .git there. If that is another path, somebody moved it, and it counts for itself.
        if back is not None and Path(place, os.fsdecode(back).strip()).resolve() == git.resolve():
            shared = place.resolve().parents[1]
            if shared.name != ".git":
                return None  # its main repository has no files beside it
            around = shared.parent
    return None if around == Path.home().resolve() else around


def _part(settings: dict[str, Any], name: str, kind: type[_T]) -> _T:
    """Return one part of a settings file, or an empty one if it is missing or something else."""
    value = settings.get(name)
    return value if isinstance(value, kind) else kind()


def _project_side(wiki: Wiki) -> Iterator[Finding]:
    record, project = _record(wiki), wiki.vault.root.parent
    if not record["project"]:
        yield Finding(NOTE, "this wiki stands alone: Claude sessions in the folder above it know nothing about it")
        return
    # Git may have written these with the line ends of Windows, and there they do no harm.
    yield from _compare(project, record["project"], "file for the project's sessions", any_line_ends=True)


def _record(wiki: Wiki) -> dict[str, Any]:
    record = _json(wiki.vault.installed)
    parts = {"version": str, "settings": dict, "managed": dict, "project": dict, "deny": dict, "guard": dict,
             "merged": dict, "folders": list, "beside": dict}
    if not all(isinstance(record.get(name), kind) for name, kind in parts.items()):
        raise WikiError(f"{wiki.vault.installed} is missing or damaged, so the files of the tool cannot be checked")
    return record


def _json(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise WikiError(f"{path} is missing")
    return state.load_object(path)


def _compare(root: Path, hashes: dict[str, str], what: str, *, any_line_ends: bool = False) -> Iterator[Finding]:
    data = {path: state.read_bytes(root / path) for path in hashes}
    if any_line_ends:
        data = {path: content and content.replace(b"\r\n", b"\n") for path, content in data.items()}
    missing = [path for path, content in data.items() if content is None]
    changed = [path for path, content in data.items() if content is not None and state.sha256(content) != hashes[path]]
    if missing:
        yield Finding(PROBLEM, f"missing {what}: {status.shorten(sorted(missing))}. {_REPAIR}")
    if changed:
        yield Finding(NOTE, f"changed {what}: {status.shorten(sorted(changed))}")
    if not missing and not changed:
        yield Finding(OK, f"every {what} is as it was installed ({len(hashes)})")


def _pages(wiki: Wiki) -> Iterator[Finding]:
    found = status.page_differences(wiki.vault)
    yield from (Finding(PROBLEM, f"{what}: {status.shorten(names)}") for what, names in found)
    if not found:
        yield Finding(OK, f"every page is as the tool wrote it ({len(state.load_pages_ledger(wiki.vault))})")


def _raw(wiki: Wiki) -> Iterator[Finding]:
    found = status.raw_differences(wiki.vault, full=True)
    for what, names in found:
        level = NOTE if what in {status.MISSING, status.NEW} else PROBLEM
        yield Finding(level, f"{what}: {status.shorten(names)}")
    if not found:
        yield Finding(OK, "every source is as it was added")


def _history(wiki: Wiki) -> Iterator[Finding]:
    steps = state.read_results(wiki.vault)  # refuses a damaged file
    found = history.gaps(wiki)
    if found is None:
        return  # half of a step is there
    # Nobody can put back what is missing, so it is nothing to repair, but a person should know.
    yield from (Finding(NOTE, gap) for gap in found)
    if steps and not found:
        yield Finding(OK, f"the history has no gap ({len(steps)} steps)")


def _baseline(wiki: Wiki) -> Iterator[Finding]:
    signoff.baseline_declared(wiki.vault)
    yield from ()


def _open_work(wiki: Wiki) -> Iterator[Finding]:
    if current := state.holder(wiki.vault):
        yield Finding(NOTE, f"in progress: {current}")
    if tx.unfinished(wiki.vault):
        yield Finding(PROBLEM, "a write is not finished. If no command is running, `llm-wiki recover` undoes it")


def _sandbox(wiki: Wiki) -> Iterator[Finding]:
    root = wiki.vault.root
    for path in dict.fromkeys([*_settings_files(root), *_settings_files(root.parent)]):
        if _part(_json(path), "sandbox", dict).get("enabled"):
            yield Finding(NOTE, f"{path} turns on Claude Code's sandbox for commands. In a sandbox llm-wiki cannot "
                                "write pages")


def _agents(wiki: Wiki) -> Iterator[Finding]:
    """Claude Code finds an agent by the name in its file, and says nothing about a file it cannot read."""
    folder = wiki.vault.root / ".claude" / "agents"
    broken = [name for name in (*rules.VERIFIERS, "lint-body-sweep", worker.AUTHOR, worker.VERIFIER)
              if not _is_agent(name, state.read_bytes(folder / f"{name}.md") or b"")]
    if broken:
        yield Finding(PROBLEM, f"Claude Code cannot start these agents: {', '.join(broken)}. The head of their file "
                               "in .claude/agents/ is damaged or the file is missing")


def _is_agent(name: str, data: bytes) -> bool:
    """Read the head of an agent file as Claude Code does, which is less strict than YAML: it needs these two."""
    text = data.decode("utf-8-sig", "replace").replace("\r\n", "\n")
    match = re.match(r"---\s*\n(.*?)---", text, re.DOTALL)
    head = re.sub(r"^([\w-]+:)[ \t]+", r"\1 ", match[1], flags=re.MULTILINE) if match else ""
    # If the head is no YAML, Claude Code puts quotes around odd values and tries once more.
    for tried in (head, re.sub(r"^([A-Za-z_-]+): (.+)$", _quoted, head, flags=re.MULTILINE)):
        try:
            found = yamlio.load_text(tried)
        except ValueError:
            continue
        about = found.get("description") if isinstance(found, dict) else None
        return isinstance(found, dict) and found.get("name") == name and isinstance(about, str) and bool(about)
    return False


def _quoted(line: re.Match[str]) -> str:
    """Return a line `name: value` with quotes around the value, if Claude Code would put them there."""
    name, value = line.groups()
    if re.fullmatch(r"\".*\"|'.*'|\[[^\[\]]*\]", value) or not re.search(r"[{}\[\]*&#!|>%@`]|: ", value):
        return line[0]
    return f"{name}: {json.dumps(value, ensure_ascii=False)}"


def _judge(wiki: Wiki) -> Iterator[Finding]:
    # With an agent, as `op verify` does it: a later Claude Code may treat agents in another way.
    question = child.Question(_QUESTION, _ANSWER, wiki.config.models.verifier, rules.Answer.verifiers[0])
    answer = child.judge(wiki.vault, question, seconds=CHILD_SECONDS)
    if answer.data is None:
        why = one_line(answer.problem or "")
        yield Finding(PROBLEM, f"a Claude session started by llm-wiki gives no answer: {why}")
        return
    yield Finding(OK, "a Claude session started by llm-wiki signs in and answers")
    if set(answer.tools) == {*child.JUDGE_TOOLS, "StructuredOutput"}:
        yield Finding(OK, "it can read, and nothing else")
    else:
        yield Finding(PROBLEM, f"it should only have tools for reading, but it has: {', '.join(answer.tools)}")
    if " ".join(str(answer.data.get("name")).split()) == " ".join(wiki.config.name.split()):
        yield Finding(OK, "it knows the rules of this wiki")
    else:
        # Claude Code plans to make its bare mode the usual one, and that mode loads no instructions.
        yield Finding(PROBLEM, "it was not given this wiki's CLAUDE.md, so it would judge without the rules")
