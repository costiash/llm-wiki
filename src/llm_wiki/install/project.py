"""The project's side: our files in its .claude folder, and our entries in the settings that are there."""

from __future__ import annotations

import contextlib
import json
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from llm_wiki import state
from llm_wiki.errors import RefusedError
from llm_wiki.install import merge
from llm_wiki.install.files import LAUNCHER, RULE, SETTINGS, Installation
from llm_wiki.paths import CONFIG_NAME, TOOL_FOLDER, Vault
from llm_wiki.tx import Change, Changes
from llm_wiki.watch import EVENTS

_OPT_OUT = "`llm-wiki init --vault-only` makes a wiki that leaves the project alone"
_NO_LINK = "Nothing was changed. Put a real one in its place first"


_FOLDER_RULE = re.compile(r"(?:Read|Edit)\(/([^/]+)/.+\)")
# Every version of our hook begins like this, and one that a person wrote does not. A name with a space is in quotes.
_OUR_HOOK = re.compile(rf"^tool=\"\$CLAUDE_PROJECT_DIR\"/'?([^/'\"]+)/{re.escape(LAUNCHER)}")


@dataclass(frozen=True)
class Side:
    """What to write in the project, and what installed.json has to say about it."""

    changes: Changes = field(default_factory=dict)
    merged: dict[str, Any] = field(default_factory=dict)
    folders: list[str] = field(default_factory=list)  # that were not there before
    is_cleaned: bool = False  # entries that an earlier wiki left behind go

    @property
    def record(self) -> dict[str, object]:
        return {"merged": self.merged, "folders": self.folders, "beside": {}}


def new(vault: Vault, made: Installation) -> Side:
    """Plan the project's side of a wiki that is not there yet."""
    if not made.project:
        return Side()
    project = vault.root.parent
    refuse_links(project, _OPT_OUT)
    refuse_clashes(project, made.for_project, {}, _OPT_OUT)
    before = state.read_bytes(project / SETTINGS)
    # Entries of an earlier wiki whose folder somebody deleted. They are ours, so an uninstall has to find them.
    without = take_out(project, before, claim(vault, before, made.project[SETTINGS]))
    if is_left := without != before:  # then the empty lists around them were ours, too
        without = without if merge.says_anything(without) else None
    merged = add_entries(project, without, made.project[SETTINGS])
    changes = {project / path: Change(state.read_bytes(project / path), data)
               for path, data in made.for_project.items()}
    changes[project / SETTINGS] = Change(before, merged.data)
    changes |= backup(vault, before)
    folders = all_folders(made.project) if is_left else missing_folders(project, made.project)
    return Side(changes, merged.record, folders, is_left)  # a folder only goes when it is empty


def claim(
    vault: Vault, now: bytes | None, ours: bytes, record: Mapping[str, Any] | None = None, *, fits: bool = False,
) -> dict[str, Any]:
    """Return a record of all entries that are ours, and of nothing else. The one from installed.json can be lost, or
    older than the settings, or for a folder that has another name now. `fits`: it is of this version and folder."""
    claimed: dict[str, Any] = json.loads(json.dumps(record or merge.claim(ours)))
    folder = vault.root.name
    names = {*_gone(vault, now), folder}
    known = claimed["lists"].get("permissions", {}).get("deny", [])
    wanted = {rule.replace(f"(/{folder}/", f"(/{name}/", 1) for name in names if name != folder or not fits
              for rule in json.loads(ours)["permissions"]["deny"]}
    rules = [rule for rule in merge.listed(now, "permissions", "deny")
             if isinstance(rule, str) and rule in wanted and rule not in known]
    found: list[tuple[str, str, list[Any]]] = [("permissions", "deny", rules)]
    for event in merge.HOOKS:
        known = [hook for group in claimed["lists"].get("hooks", {}).get(event, []) for hook in group["hooks"]]
        there = [hook for name, _, hook in merge.hooks_with(now, event, _OUR_HOOK) if name in names]
        found.append(("hooks", event, [{"hooks": [hook]} for hook in there if hook not in known]))
        is_told = event in (record or {}).get("lists", {}).get("hooks", {})
        if there and event in EVENTS and not is_told:  # few have a list for these without us, so it goes if empty
            claimed["made"].append(f"hooks.{event}")
    for part, key, more in found:
        if more:
            claimed["lists"].setdefault(part, {}).setdefault(key, []).extend(more)
    return claimed


def with_more_tools(vault: Vault, now: bytes | None, ours: bytes, before: Mapping[str, Any]) -> bytes:
    """Return our entries, and each hook once more for all that a person had it run for besides. `before`: our hooks as
    we wrote them, for each event."""
    settings = json.loads(ours)
    names, is_same = {*_gone(vault, now), vault.root.name}, True
    for event in merge.HOOKS:
        groups, old = settings["hooks"][event], before.get(event)
        whole = [group.get("matcher") for group in [*(old if isinstance(old, list) else []), *groups]
                 if isinstance(group, dict)]
        known = {tool for matcher in whole for tool in str(matcher).split("|")}
        more: list[object] = []
        for name, matcher, _ in merge.hooks_with(now, event, _OUR_HOOK):
            left = merge.without_tools(matcher, known)
            if name in names and matcher not in whole and left not in ("|", *more):
                more.append(left)
        groups += [{**({} if matcher is None else {"matcher": matcher}), "hooks": groups[0]["hooks"]}
                   for matcher in more]
        is_same = is_same and not more
    return ours if is_same else (json.dumps(settings, indent=2, ensure_ascii=False) + "\n").encode()


def _gone(vault: Vault, now: bytes | None) -> set[str]:
    """Return the names of wikis that have entries, but no folder any more."""
    return {name for name in _named(now) if not os.path.lexists(vault.root.parent / name)}


def dead_rules(vault: Vault, before: bytes | None, after: bytes | None) -> list[str]:
    """Return the rules of a person that stay and are for a wiki whose folder is gone."""
    gone = _gone(vault, before)
    return [rule for rule in merge.listed(after, "permissions", "deny") if folder_in(rule) in gone]


def folder_in(rule: object) -> str | None:
    """Return the folder in the project that a rule is for."""
    match = _FOLDER_RULE.fullmatch(rule) if isinstance(rule, str) else None
    return match[1] if match else None


def _named(settings: bytes | None) -> set[str]:
    """Return the folders of the wikis that the settings have entries for."""
    return _hooked(settings) | {str(folder_in(rule)) for rule in merge.listed(settings, "permissions", "deny")
                    if rule == f"Edit(/{folder_in(rule)}/{TOOL_FOLDER}/**)"}


def _hooked(settings: bytes | None) -> set[str]:
    """Return the folders of the wikis whose hooks the settings have. A rule can also be from a person."""
    return {name for event in merge.HOOKS for name, _, _ in merge.hooks_with(settings, event, _OUR_HOOK)}


def refuse_second(vault: Vault) -> None:
    """Refuse if the project's settings are for another wiki. The rule and the skills there can only be for one."""
    settings = vault.root.parent / SETTINGS
    for name in sorted(_named(state.read_bytes(settings) if settings.is_file() else None)):
        place = vault.root.parent / name
        if (place / CONFIG_NAME).is_file() and not place.samefile(vault.root):
            raise RefusedError(f"the entries of llm-wiki in the project's settings are for {place}, which is another "
                               "wiki, and a project can have only one. To keep that one, move this one out of the "
                               "project. To keep this one, run `llm-wiki uninstall` in that one, move it out, and run "
                               "`llm-wiki upgrade --with-project` here. Nothing was changed")


def refuse_links(project: Path, advice: str = _NO_LINK) -> None:
    """Refuse a .claude folder that is somewhere else: what we write there would change other projects, too."""
    for name in (".claude", ".claude/rules", ".claude/skills", SETTINGS):
        if (project / name).is_symlink():
            raise RefusedError(f"{project / name} is a link, so this would write into another place. {advice}")
    if os.path.lexists(project / ".claude") and not (project / ".claude").is_dir():
        raise RefusedError(f"{project / '.claude'} is no folder. {advice}")


def refuse_clashes(project: Path, ours: Mapping[str, bytes], known: Mapping[str, str], advice: str = "") -> None:
    """Refuse if somebody else has a skill or a rule with a name of ours. `known` holds what we wrote before."""
    for path, data in ours.items():
        there = [project / path]
        if path.endswith("/SKILL.md"):
            skill = (project / path).parent
            there = [skill, project / ".claude" / "commands" / f"{skill.name}.md"]
        for place in there:
            if path in known or not os.path.lexists(place) or _is_only(place, project / path, data):
                continue
            raise RefusedError(f"{place} is there already, and llm-wiki brings one with this name. Nothing was "
                               "written. Give yours another name first, or delete it if it is left over from an "
                               f"earlier wiki. {advice}".rstrip())


def _is_only(place: Path, file: Path, data: bytes) -> bool:
    """Whether nothing but this very file of ours is there."""
    inside = [path for path in place.rglob("*") if not path.is_dir()] if place.is_dir() else [place]
    return not inside or (inside == [file] and file.is_file() and file.read_bytes() == data)


def is_set_up(project: Path, made: Installation) -> bool:
    """Whether something of ours is in the project already."""
    settings = state.read_bytes(project / SETTINGS) if (project / SETTINGS).is_file() else None
    try:
        ours = made.project[SETTINGS]
        return ((project / RULE).exists() or merge.holds(settings, ours) or bool(_hooked(settings) & _hooked(ours)))
    except (RefusedError, ValueError):  # in a form that we never write to, or a name that fits into no settings
        return False


def add_entries(project: Path, before: bytes | None, ours: bytes) -> merge.Merged:
    try:
        return merge.add(before, ours)
    except RefusedError as error:
        raise _unusable(project, error) from error


def take_out(project: Path, now: bytes | None, record: Mapping[str, Any]) -> bytes | None:
    """Return the project's settings without our entries."""
    try:
        return None if now is None else merge.remove(now, record)
    except RefusedError as error:
        raise _unusable(project, error) from error


def has_entries(project: Path, now: bytes | None, ours: bytes) -> bool:
    try:
        return merge.holds(now, ours)
    except RefusedError as error:
        raise _unusable(project, error) from error


def _unusable(project: Path, error: RefusedError) -> RefusedError:
    return RefusedError(f"{project / SETTINGS} cannot be changed: {error}. Nothing was written")


def backup(vault: Vault, before: bytes | None) -> Changes:
    """Keep the project's settings as they were. Git ignores the copy."""
    if before is None:
        return {}
    copy = vault.backup / f"settings-{state.sha256(before)[:12]}.json"
    return {copy: Change(state.read_bytes(copy), before, mode=0o600)}  # there can be keys in it


def take_back(project: Path, side: Side) -> None:
    """Undo a write that went through, because something behind it failed. What failed itself is undone already."""
    for path, change in side.changes.items():
        if path.is_relative_to(project / ".claude") and state.read_bytes(path) == change.after:
            if change.before is None:
                path.unlink()
            else:
                mode = stat.S_IMODE(path.stat().st_mode)
                state.replace_file(path, change.before)
                path.chmod(mode)
    drop_folders(project, side.folders)


def all_folders(files: Mapping[str, bytes]) -> list[str]:
    return sorted({str(folder) for path in files for folder in Path(path).parents if str(folder) != "."})


def missing_folders(project: Path, files: Mapping[str, bytes]) -> list[str]:
    return [folder for folder in all_folders(files) if not (project / folder).exists()]


def drop_folders(root: Path, folders: list[str]) -> None:
    """Remove those of our folders that are empty by now, the inner ones first."""
    for folder in sorted(folders, reverse=True):
        with contextlib.suppress(OSError):  # somebody put something there, or removed it
            (root / folder).rmdir()
