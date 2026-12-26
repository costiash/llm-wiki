"""`llm-wiki uninstall`: take out what the tool wrote. Sources, pages and everything a person changed stay."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from llm_wiki import __version__, clock, custody, state, tx, watch
from llm_wiki.errors import RefusedError
from llm_wiki.install import project as project_side
from llm_wiki.install import upgrade
from llm_wiki.install.files import SETTINGS
from llm_wiki.paths import Vault
from llm_wiki.state import sha256
from llm_wiki.tx import Change, Changes

# Without these, `git add` would take the PDFs in raw/ and the drafts in .work/.
_FOR_GIT = (".gitignore", ".gitattributes")


@dataclass
class Plan:
    vault: Vault
    changes: Changes = field(default_factory=dict)
    kept: list[str] = field(default_factory=list)  # files of the tool that somebody changed
    folders: list[str] = field(default_factory=list)  # of the project, that we made
    had_project: bool = False
    was_moved: bool = False

    @property
    def way_back(self) -> str:
        """Say how to set the wiki up again."""
        command = f"`llm-wiki upgrade{' --with-project' * self.had_project}`"
        if all(path.startswith(f"{self.vault.root.name}/") for path in self.kept):
            return command
        return f"{command}, after you have moved the files away that stayed in the project"

    def __str__(self) -> str:
        project = self.vault.root.parent
        gone = sorted(path for path, change in self.changes.items() if change.after is None)
        lines = [f"These {len(gone)} files go:", *(f"  {path.relative_to(project)}" for path in gone)]
        if any(change.after is not None for change in self.changes.values()):
            lines.append(f"The entries of llm-wiki are taken out of {SETTINGS}. The rest of it stays as it is.")
        if self.kept:
            lines += ["These stay, because you changed them, or because they are copies of settings that you had:",
                      *(f"  {path}" for path in self.kept)]
        if self.was_moved:
            lines.append(f"Nothing of llm-wiki is in {project / '.claude'}. If you moved the wiki, its files and "
                         "entries are still in the old project: move it back and run `llm-wiki uninstall` there.")
        lines.append(f"Everything else in {self.vault.root} stays: the sources, the pages, their history, your "
                     "settings and guidance, and .gitignore, which keeps the PDFs out of git.")
        return "\n".join(lines)


def plan(vault: Vault) -> Plan:
    """Decide what goes. Reads only."""
    upgrade.from_the_installation()
    upgrade.refuse_if_busy(vault)
    if tx.unfinished(vault):
        raise RefusedError("a write was cut off. Run `llm-wiki recover` first, which undoes it")
    record = upgrade.installed(vault)
    if not record["managed"]:
        raise RefusedError(f"{vault.installed} is missing or damaged, so nobody knows which files are from llm-wiki. "
                           "`llm-wiki upgrade` writes it anew")
    project = vault.root.parent
    found = Plan(vault, folders=record["folders"], had_project=bool(record["project"]))
    found.was_moved = found.had_project and not upgrade.is_here(vault, record)
    for root, hashes in ((vault.root, record["managed"]), (project, record["project"])):
        for path, digest in hashes.items():
            if root != vault.root or path not in _FOR_GIT:
                _remove(found, root / path, digest)
    for name, digest in record["beside"].items():
        _remove(found, vault.root / name if not name.startswith("../") else project / name[3:], digest)
    if "profile" in record:
        _remove(found, vault.profile, record["profile"])
    if record["project"]:
        project_side.refuse_links(project)
    if record["merged"]:
        _settings(found, project, record["merged"])
    found.changes[vault.installed] = Change(state.read_bytes(vault.installed), None)
    return found


def _remove(found: Plan, path: Path, digest: str) -> None:
    now = state.read_bytes(path)
    if now is None:
        return
    if path.is_symlink() or digest not in {sha256(now), sha256(upgrade.as_written(now))}:
        found.kept.append(str(path.relative_to(found.vault.root.parent)))
    else:
        found.changes[path] = Change(now, None)


def _settings(found: Plan, project: Path, merged: dict[str, Any]) -> None:
    now = state.read_bytes(project / SETTINGS)
    after = project_side.take_out(project, now, upgrade.all_ours(found.vault, now, merged))
    if now is not None:
        found.changes[project / SETTINGS] = Change(now, after)
    for copy in sorted(found.vault.backup.glob("settings-*.json")):
        if after is None or copy.read_bytes() != after:
            found.kept.append(str(copy.relative_to(project)))
        else:
            found.changes[copy] = Change(after, None)


def run(planned: Plan) -> None:
    vault = planned.vault
    with tx.writing(vault) as writer:
        upgrade.refuse_if_busy(vault)
        # Refuses if a file is different by now. The time is that of this machine: the settings can be damaged.
        writer.apply(planned.changes, custody.step("uninstall", f"llm-wiki {__version__}", "done",
                                                   clock.now(clock.LOCAL)))
    watch.forget(vault)
    inside = {folder for path in planned.changes if path.is_relative_to(vault.root)
              for folder in path.relative_to(vault.root).parents if str(folder) != "."}
    project_side.drop_folders(vault.root, [str(folder) for folder in inside])
    project_side.drop_folders(vault.root.parent, planned.folders)
