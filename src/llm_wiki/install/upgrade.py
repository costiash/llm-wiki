"""`llm-wiki upgrade`: bring the files of the tool in a wiki to this version, and put back what is missing.

What a person changed stays as it is. The new version of such a file goes beside it.
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from llm_wiki import __version__, custody, sources, state, tx
from llm_wiki.ask import record as asks
from llm_wiki.batch import record as batches
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.install import files, init, merge
from llm_wiki.install import project as project_side
from llm_wiki.install.files import LAUNCHER, SETTINGS, Installation
from llm_wiki.paths import PROGRAM, TOOL_FOLDER, Vault, own_vault
from llm_wiki.state import Wiki, sha256
from llm_wiki.tx import Change, Changes

NEW = ".new"
_PROGRAMS = (LAUNCHER, f"{TOOL_FOLDER}/{PROGRAM}")  # nobody edits these, so another content is damage
# What installed.json may name: never a source, a page, or what a person writes.
_OURS = re.compile(r"\.(?:llm-wiki|claude|obsidian)/.+|CLAUDE\.md|\.gitignore|\.gitattributes")
_OURS_IN_PROJECT = re.compile(r"\.claude/(?:rules/llm-wiki[\w.-]*|(?:skills|agents)/wiki-.+)")
# A folder's name goes into permission rules, JSON and the shell, and with these signs the rules would not hold.
_NO_NAME = re.compile(r"['\"\\*?\[\]{}$;\x00-\x1f\x7f]")
_NOTHING: dict[str, Any] = {"managed": {}, "project": {}, "merged": {}, "folders": [], "beside": {}, "guidance": []}


@dataclass
class _Plan:
    vault: Vault
    old: Mapping[str, Any]  # what installed.json said
    changes: Changes = field(default_factory=dict)
    said: list[str] = field(default_factory=list)
    beside: dict[str, str] = field(default_factory=dict)  # new versions beside changed files -> their hash

    def replace(self, root: Path, ours: Mapping[str, bytes], known: Mapping[str, str]) -> None:
        """Plan the new content of our files. `known` holds the hashes of what we wrote there before."""
        for path in sorted({*ours, *known}):
            now, new, beside = state.read_bytes(root / path), ours.get(path), root / f"{path}{NEW}"
            read = now and as_written(now)
            is_known = read is None or sha256(read) == known.get(path) or read == new
            if is_known:
                self.changes[root / path] = Change(now, now if read == new else new)
                if now is None and new is not None and path in known:
                    self.said.append(f"{path} was missing, and is back")
            elif new is None:
                self.said.append(f"{path} is not needed any more, but you changed it, so it stays")
            else:
                self.said.append(f"{path} was changed here, so it stays. The new version is beside it: {path}{NEW}")
            there, name = state.read_bytes(beside), tx.name(self.vault, beside)
            is_ours = there is not None and self.old["beside"].get(name) in {sha256(there), sha256(as_written(there))}
            if not is_known and new is not None:
                if there not in {None, new} and not is_ours:
                    raise RefusedError(f"{beside} is in the way, and it is not from llm-wiki. Nothing was changed; "
                                       "move it somewhere else first")
                self.changes[beside] = Change(there, new)
                self.beside[name] = sha256(new)
            elif is_ours:
                self.changes[beside] = Change(there, None)


def run(wiki: Wiki, *, with_project: bool = False) -> list[str]:
    """Upgrade a wiki, all of it or nothing. Returns what a person should know."""
    vault = wiki.vault
    from_the_installation()
    with tx.writing(vault) as writer:
        refuse_if_busy(vault)
        old = installed(vault)
        _refuse_older(old)
        made = files.render(vault.config.read_text(encoding="utf-8"), vault.root.name, f"{wiki.now():%Y-%m-%d}",
                            with_project=True)
        plan = _Plan(vault, old)
        side = _has_project(plan, made, wanted=with_project)
        made = made if side else replace(made, project={})
        _vault_side(plan, made)
        more = _project_side(plan, made) if side else {"merged": {}, "folders": []}
        if "profile" in old:  # made once, when the wiki was set up
            more["profile"] = old["profile"]
        ledger = state.read_bytes(vault.installed)
        plan.changes[vault.installed] = Change(ledger, files.record(made, {**more, "beside": plan.beside}))
        changed = [path for path, change in plan.changes.items() if change.before != change.after]
        before = old.get("version", "of an unknown version")
        if changed or not vault.ops_ledger.exists():
            writer.apply(plan.changes, _step(vault, before, wiki.now()))
        if not os.access(vault.launcher, os.X_OK):
            vault.launcher.chmod(0o755)
    done = f"{len(changed)} file{'s' * (len(changed) != 1)} written"
    return [f"{vault.root}: llm-wiki {before} -> {__version__}, {done}", *plan.said]


def _step(vault: Vault, before: str, now: datetime) -> custody.Step:
    try:
        is_new = not (vault.ops_ledger.exists() or state.load_pages_ledger(vault) or sources.load(vault))
    except WikiError:
        is_new = False
    if is_new:
        return custody.step("init", f"llm-wiki {__version__}", "made", now)  # `init` was killed before it wrote this
    return custody.step("upgrade", f"{before} -> {__version__}", "done", now)


def from_the_installation() -> None:
    if own_vault() is not None:
        raise WikiError("this copy of llm-wiki belongs to one wiki and cannot replace or remove itself. Use the "
                        "`llm-wiki` command of the installation")


def refuse_if_busy(vault: Vault) -> None:
    """Refuse while something runs from the files that would be replaced."""
    if current := state.holder(vault):
        raise RefusedError(f"the wiki is in use: {current}. Wait for it, or end it with `llm-wiki op abandon`")
    if running := asks.running(vault):
        raise RefusedError(f"questions are being answered: {', '.join(running)}. Try again when they are done")
    if batches.is_running(vault):
        raise RefusedError("a batch is running. Try again when it is done, or stop it with `llm-wiki batch stop`")


def installed(vault: Vault) -> dict[str, Any]:
    """Return what the tool wrote here before. If nobody knows, every file that differs counts as yours."""
    try:
        record = state.load_object(vault.installed)
    except WikiError:
        record = {}
    kinds = {name: type(value) for name, value in _NOTHING.items() if name != "beside"}
    if not all(isinstance(record.get(name), kind) for name, kind in kinds.items()):
        return dict(_NOTHING)
    record = {**_NOTHING, **record}
    if not isinstance(record["beside"], dict) or (record["merged"] and not _is_whole(record["merged"])):
        return dict(_NOTHING)
    # It is in git, so it can come from anybody. Whatever it names may be deleted.
    if record["project"]:
        project_side.refuse_second(vault)
    if not _names_only_ours(vault, record):
        _refuse_older(record)  # a newer version can bring files that this one does not know
        others = _other_folders(vault, record)
        advice = (f"If you renamed this wiki, {others[0]} has its old name now: give that folder another name for a "
                  "moment, and run `llm-wiki upgrade` here" if others else
                  "Put the file back from git, or delete it and run `llm-wiki upgrade`")
        raise RefusedError(f"{vault.installed} names files or rules that are not from llm-wiki. {advice}. "
                           "Nothing was changed")
    return record


def _is_whole(merged: Mapping[str, Any]) -> bool:
    """Whether the part about the project's settings has the form that merge.py gives it."""
    kinds = {"new": bool, "edits": list, "made": list, "lists": dict}
    return (all(isinstance(merged.get(name), kind) for name, kind in kinds.items())
            and {"before", "after"} <= set(merged)
            and all(name in ("permissions", "permissions.deny", "hooks", *(f"hooks.{event}" for event in merge.HOOKS))
                    for name in merged["made"])
            and all(isinstance(edit, list) and [type(part) for part in edit] == [int, str] for edit in merged["edits"])
            and all(isinstance(lists, dict) and all(isinstance(items, list) for items in lists.values())
                    for lists in merged["lists"].values()))


def _names_only_ours(vault: Vault, record: Mapping[str, Any]) -> bool:
    beside = [name.removesuffix(NEW) for name in record["beside"]]
    in_wiki = [*record["managed"], *(name for name in beside if not name.startswith("../"))]
    in_project = [*record["project"], *(name[3:] for name in beside if name.startswith("../"))]
    folders = [f"{folder}/x" if isinstance(folder, str) else "" for folder in record["folders"]]
    return (all(_OURS.fullmatch(name) and ".." not in name.split("/") for name in in_wiki)
            and all(_OURS_IN_PROJECT.fullmatch(name) and ".." not in name.split("/") for name in in_project)
            and all(name.startswith(".claude/") and ".." not in name.split("/") for name in folders)
            and all(_is_our_entry(vault, item) and isinstance(item, str) == (part == "permissions")
                    for part, lists in record["merged"].get("lists", {}).items()
                    for items in lists.values() for item in items))


def _other_folders(vault: Vault, record: Mapping[str, Any]) -> list[Path]:
    """Return the other folders that the entries are for. This wiki was renamed, or is a copy of one still there."""
    rules = record["merged"].get("lists", {}).get("permissions", {}).get("deny", [])
    names = {name for rule in rules if (name := project_side.folder_in(rule))}
    places = [vault.root.parent / name for name in sorted(names)]
    return [place for place in places if place.exists() and not place.samefile(vault.root)]


def _is_our_entry(vault: Vault, item: object) -> bool:
    """Whether a rule or a hook in the project's settings can be from this wiki, also from before it was renamed."""
    if isinstance(item, str):
        name = project_side.folder_in(item)
        if name is None:
            return False
        place = vault.root.parent / name
        return name == vault.root.name or not place.exists() or place.samefile(vault.root)
    hooks = item.get("hooks") if isinstance(item, dict) else None
    return isinstance(hooks, list) and all(
        isinstance(hook, dict) and LAUNCHER in str(hook.get("command")) and isinstance(hook["command"], str)
        for hook in hooks)


def _refuse_name(name: str) -> None:
    """Refuse a folder that no rule can name. `init` lets nobody make one, but a wiki can be renamed later."""
    better = unicodedata.normalize("NFC", _NO_NAME.sub("", name))
    if sign := _NO_NAME.search(name):
        why = f"of the {sign[0]!r}"
    elif better != name:
        why = "its accents are signs of their own"
    else:
        return
    raise RefusedError(f"the rules for the project's sessions cannot name the folder {name!r}, because {why}. Rename "
                       f"it, for example to {better!r}. Nothing was changed")


def _refuse_older(old: Mapping[str, Any]) -> None:
    there = str(old.get("version", ""))
    if _number(there) > _number(__version__):
        raise RefusedError(f"this wiki was set up by llm-wiki {there}, which is newer than this one ({__version__}). "
                           "Update the installation first, by running install.sh again")


def _number(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split(".") if part.isdecimal())


def _has_project(plan: _Plan, made: Installation, *, wanted: bool) -> bool:
    """Whether the project's side is a part of this wiki."""
    vault, old, project = plan.vault, plan.old, plan.vault.root.parent
    is_known = "version" in old
    if not (wanted or old["project"] or (not is_known and project_side.is_set_up(project, made))):
        if not is_known:
            plan.said.append("nothing was set up for the project's sessions, because nobody knows whether you want "
                             "that. If you do, use `llm-wiki upgrade --with-project`")
        return False
    _refuse_name(vault.root.name)
    if project in init.no_project():
        raise RefusedError(f"{vault.root} is directly in {project}, and what belongs to a project cannot be set up "
                           "there. Move the wiki into the folder of its project first")
    if not wanted and is_known and not is_here(vault, old) and not _was_cut_off(vault):
        raise RefusedError(f"this wiki was set up for a project, and nothing of that is in {project}. If you moved the "
                           "wiki, move it back and use `llm-wiki uninstall` there first. To set it up here as it is, "
                           "use `llm-wiki upgrade --with-project`")
    return True


def _was_cut_off(vault: Vault) -> bool:
    """Whether init was stopped before the project's side, and the wiki is still where it was made."""
    project = vault.root.parent
    try:
        made_for = state.load_object(vault.profile).get("name")
    except WikiError:
        return False
    if made_for != project.name:
        return False
    # It could have been moved down into a folder of the same name. Then its entries are further up.
    above = [folder / SETTINGS for folder in project.parents]
    return not any(LAUNCHER.encode() in (state.read_bytes(path) or b"") for path in above if path.is_file())


def is_here(vault: Vault, record: Mapping[str, Any]) -> bool:
    """Whether anything that was written for the project is in the folder around the wiki."""
    project = vault.root.parent
    settings = state.read_bytes(project / SETTINGS) if (project / SETTINGS).is_file() else None
    return any((project / path).exists() for path in record["project"]) or LAUNCHER.encode() in (settings or b"")


def _vault_side(plan: _Plan, made: Installation) -> None:
    vault, old = plan.vault, plan.old
    for path in _PROGRAMS:
        now, new = state.read_bytes(vault.root / path), made.vault[path]
        plan.changes[vault.root / path] = Change(now, new, mode=0o755 if path == LAUNCHER else None)
        if now is not None and sha256(now) not in {sha256(new), old["managed"].get(path)}:
            plan.said.append(f"{path} was damaged or changed, and is replaced")
    ours = {path: data for path, data in made.managed.items() if path not in _PROGRAMS}
    known = {path: digest for path, digest in old["managed"].items() if path not in _PROGRAMS}
    plan.replace(vault.root, ours, known)
    for path, data in made.vault.items():  # yours, and new in this version
        if path.startswith("guidance/") and path not in old["guidance"] and not (vault.root / path).exists():
            plan.changes[vault.root / path] = Change(None, data)


def _project_side(plan: _Plan, made: Installation) -> dict[str, Any]:
    vault, old = plan.vault, plan.old
    project = vault.root.parent
    project_side.refuse_links(project)
    project_side.refuse_second(vault)
    is_lost = "version" not in old and project_side.is_set_up(project, made)  # nobody knows, but these are ours
    known = dict.fromkeys(made.for_project, "") if is_lost else old["project"]
    project_side.refuse_clashes(project, made.for_project, known)
    folders = sorted({*old["folders"], *project_side.missing_folders(project, made.project)})
    plan.replace(project, made.for_project, old["project"])
    now = state.read_bytes(project / SETTINGS)
    ours, record = made.project[SETTINGS], old["merged"]
    fits = bool(record) and same_entries(old, ours)
    claimed = project_side.claim(vault, now, ours, record, fits=fits)
    is_changed = bool(record or is_lost) and now is not None and merge.is_changed(now, claimed)
    # A lost record is written anew if it can be whole.
    if ((fits or (not record and is_changed)) and claimed["lists"] == (record or merge.claim(ours))["lists"]
            and project_side.has_entries(project, now, ours)):
        return {"merged": claimed, "folders": folders}  # all of it is there, and a person may have added to it
    without = project_side.take_out(project, now, claimed)
    wider = project_side.with_more_tools(vault, now, ours, _our_hooks(old))
    merged = project_side.add_entries(project, without, wider)
    copy = project_side.backup(vault, now)
    if merged.data != now:
        plan.changes[project / SETTINGS] = Change(now, merged.data)
        if is_changed or now is None or sha256(now) != record.get("after"):  # else nobody changed what we wrote
            plan.changes |= copy
        if is_changed:
            stays = " The tools that you added to its hook stay." if wider != ours else ""
            plan.said.append(f"the entries of llm-wiki in {SETTINGS} were changed, gone or old, and are now those of "
                             f"this version.{stays} {', '.join(tx.name(vault, path) for path in copy)} has the file as "
                             "it was")
    plan.said += [f"your own rule {rule} is for a folder that is gone, so it protects nothing any more"
                  for rule in project_side.dead_rules(vault, now, merged.data)]
    return {"merged": merged.record, "folders": folders}


def all_ours(vault: Vault, now: bytes | None, record: dict[str, Any]) -> dict[str, Any]:
    """Return the record of our entries with those that it does not know, because the settings are newer."""
    try:
        made = files.render(vault.config.read_text(encoding="utf-8"), vault.root.name, "", with_project=True)
    except (OSError, ValueError, WikiError):  # an uninstall also works with damaged settings
        return record
    ours = made.project[SETTINGS]
    return project_side.claim(vault, now, ours, record, fits=same_entries(installed(vault), ours))


def same_entries(old: Mapping[str, Any], ours: bytes) -> bool:
    settings, rules = json.loads(ours), old.get("deny")
    return (isinstance(rules, dict) and rules.get("project") == settings["permissions"]["deny"]
            and _our_hooks(old) == settings["hooks"])


def _our_hooks(old: Mapping[str, Any]) -> dict[str, Any]:
    """Return the hooks for the project that installed.json knows, for each event."""
    guard, after = (part.get("project") if isinstance(part := old.get(name), dict) else None
                    for name in ("guard", "after"))
    return {"PreToolUse": guard, **(after if isinstance(after, dict) else {})}


def as_written(data: bytes) -> bytes:
    """Return a text file of ours as we wrote it. Git may have given it the line ends of Windows."""
    return data.replace(b"\r\n", b"\n")
