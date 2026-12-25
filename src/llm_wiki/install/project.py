"""The project's side: our files in its .claude folder, and our entries in the settings that are there."""

from __future__ import annotations

import contextlib
import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from llm_wiki import state
from llm_wiki.errors import RefusedError
from llm_wiki.install import merge
from llm_wiki.install.files import LAUNCHER, RULE, SETTINGS, Installation
from llm_wiki.paths import Vault
from llm_wiki.tx import Change, Changes

_OPT_OUT = "`llm-wiki init --vault-only` makes a wiki that leaves the project alone"
_NO_LINK = "Nothing was changed. Put a real one in its place first"


@dataclass(frozen=True)
class Side:
    """What to write in the project, and what installed.json has to say about it."""

    changes: Changes = field(default_factory=dict)
    merged: dict[str, Any] = field(default_factory=dict)
    folders: list[str] = field(default_factory=list)  # that were not there before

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
    without = take_out(project, before, _claim(before, made, vault.root.name))
    if is_left := without != before:  # then the empty lists around them were ours, too
        without = without if merge.says_anything(without) else None
    merged = add_entries(project, without, made)
    changes = {project / path: Change(state.read_bytes(project / path), data)
               for path, data in made.for_project.items()}
    changes[project / SETTINGS] = Change(before, merged.data)
    changes |= backup(vault, before)
    folders = all_folders(made.project) if is_left else missing_folders(project, made.project)
    return Side(changes, merged.record, folders)  # a folder only goes when it is empty


def _claim(before: bytes | None, made: Installation, folder: str) -> dict[str, Any]:
    """Return a record of our entries, and of a hook that an older version wrote for a wiki in this folder."""
    record = merge.claim(made.project[SETTINGS])
    record["lists"]["hooks"]["PreToolUse"] += merge.groups_with(before, f"{folder}/{LAUNCHER}")
    return record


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
                               f"written. Give yours another name first. {advice}".rstrip())


def _is_only(place: Path, file: Path, data: bytes) -> bool:
    """Whether nothing but this very file of ours is there."""
    inside = [path for path in place.rglob("*") if not path.is_dir()] if place.is_dir() else [place]
    return not inside or (inside == [file] and file.is_file() and file.read_bytes() == data)


def is_set_up(project: Path, made: Installation) -> bool:
    """Whether something of ours is in the project already."""
    settings = state.read_bytes(project / SETTINGS) if (project / SETTINGS).is_file() else None
    try:
        return (project / RULE).exists() or merge.holds(settings, made.project[SETTINGS])
    except RefusedError:  # in a form that we never write to
        return False


def add_entries(project: Path, before: bytes | None, made: Installation) -> merge.Merged:
    try:
        return merge.add(before, made.project[SETTINGS])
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
