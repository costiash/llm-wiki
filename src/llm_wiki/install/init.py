"""`llm-wiki init`: a new wiki in a folder, and the project's side of it. Writes everything or nothing."""

from __future__ import annotations

import os
import shutil
import stat
import sys
import tempfile
import time
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from llm_wiki import __version__, clock, config, custody, state, tx
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.install import files, observe
from llm_wiki.install import project as project_side
from llm_wiki.install.align import Proposal
from llm_wiki.install.files import Installation
from llm_wiki.install.project import Side
from llm_wiki.paths import Vault, find_vault
from llm_wiki.watch import EVENTS

DEFAULT_FOLDER = "llm-wiki"
NEW = ".llm-wiki-new-"  # the start of the name of the folder where the files are made
_LEFT_OVER_SECONDS = 3600


@dataclass(frozen=True)
class Plan:
    project: Path
    folder: str
    installation: Installation
    side: Side
    profile: dict[str, Any] | None  # what was seen of the project; None for an empty folder
    now: datetime

    @property
    def vault(self) -> Path:
        return self.project / self.folder

    def __str__(self) -> str:
        count = len(self.installation.vault)
        lines = [f"New wiki in {self.vault} ({count} files):", *(f"  {self.folder}/{path}" for path in
                                                                 sorted(self.installation.vault))]
        if self.installation.project:
            lines += [f"For Claude sessions in {self.project}:",
                      *(f"  {path}" for path in sorted(self.installation.for_project)), *self._entries()]
        else:
            lines.append("Nothing outside that folder.")
        return "\n".join(lines)

    def _entries(self) -> list[str]:
        """Say what changes in the project's settings file."""
        gone = ["    What an earlier wiki, whose folder is gone, left in there is taken out."] * self.side.is_cleaned
        if self.side.merged["new"]:
            return [f"  {files.SETTINGS}", *gone]
        backup = f"{self.folder}/.llm-wiki/backup/"
        lines = [f"  {files.SETTINGS}, by adding only these entries ({backup} keeps a copy of the file as it is now):"]
        added = self.side.merged["lists"]
        lines += [f"    permissions.deny: {rule}" for rule in added["permissions"]["deny"]]
        lines += [f"    hooks.PreToolUse: `llm-wiki guard`, before {group['matcher'].replace('|', ', ')}"
                  for group in added["hooks"]["PreToolUse"]]
        lines += [f"    hooks.{event}: `llm-wiki guard --after`, after {group['matcher'].replace('|', ', ')}"
                  for event in EVENTS for group in added["hooks"][event]]
        return lines + gone


def plan(start: Path, *, folder: str = DEFAULT_FOLDER, name: str | None = None, vault_only: bool = False,
         proposal: Proposal | None = None) -> Plan:
    """Decide what would be written. Reads only."""
    project = _project(start.resolve())
    folder = unicodedata.normalize("NFC", folder)  # a rule for a name with loose accents would not hold
    # The name goes into permission rules, where signs such as [ and * have a meaning, and then a rule would not hold.
    plain = all(char in " ._-" or unicodedata.category(char)[0] in "LMN" for char in folder)
    if not plain or not folder or folder[0] in " .-" or folder[-1] == " ":
        raise WikiError(f"--dir takes the name of one folder inside the project, of letters, digits, spaces and . _ - "
                        f"only, and starting with a letter or digit; not {folder!r}")
    try:
        inside = find_vault(project).root
    except WikiError:
        inside = None
    if inside is not None:
        raise RefusedError(f"there is a wiki already: {inside}. If files of the tool are missing or old there, use "
                           "`llm-wiki upgrade`")
    vault = project / folder
    if os.path.lexists(vault) and not (vault.is_dir() and not vault.is_symlink() and not any(vault.iterdir())):
        raise RefusedError(f"{vault} exists already and is not an empty folder; pick another name with --dir")
    is_empty = not any(path != vault and not path.name.startswith(NEW) for path in project.iterdir())
    about = proposal or Proposal()
    settings = files.settings_text(about.name or name or f"{project.name} wiki", about.types)
    try:
        options = config.parse(settings)
    except ValueError as error:
        given = "--name does not work" if name else ("the name of this folder does not work as the name of the wiki. "
                                                     "Choose another one with --name")
        raise WikiError(f"{given}: {error}") from error
    now = clock.now(options.timezone)
    with_project = not (vault_only or is_empty)
    installation = files.render(settings, folder, f"{now:%Y-%m-%d}", with_project=with_project, charter={
        "purpose": about.purpose, "scope": about.scope, "focus_question": about.focus_question})
    side = project_side.new(Vault(vault), installation)
    record, profile = side.record, None if is_empty else observe.look(project, without=folder)
    if profile:
        seen = state.dump_json(profile)
        record["profile"] = state.sha256(seen)
    installation.vault[files.INSTALLED] = files.record(installation, record)
    if profile:
        installation.vault[files.PROFILE] = seen
    return Plan(project, folder, installation, side, profile, now)


def no_project() -> set[Path]:
    """Return the folders that are never a project: what is set up there would count for every project below."""
    home = Path.home().resolve()
    return {home, *home.parents}


def _project(start: Path) -> Path:
    """Return the git repository around this folder, or else the folder itself."""
    forbidden = no_project()
    if start in forbidden:
        raise RefusedError(f"{start} is no place for a wiki; make a folder for it, go there and try again")
    # Some people keep their whole home folder in git. That is not the project.
    around = (folder for folder in (start, *start.parents) if (folder / ".git").exists() and folder not in forbidden)
    return next(around, start)


def somebody_is_there() -> bool:
    return sys.stdin is not None and sys.stdin.isatty()


def confirm(ask: Callable[[str], str] = input, question: str = "Write these files?") -> None:
    if not somebody_is_there():
        raise RefusedError("nothing was changed: there is nobody to ask. Look at the plan, then run it with --yes")
    try:
        answer = ask(f"{question} [y/N] ")
    except (EOFError, KeyboardInterrupt, UnicodeDecodeError):
        print()
        answer = ""
    if answer.strip().lower() not in {"y", "yes"}:
        raise RefusedError("nothing was changed")


def write(plan: Plan) -> None:
    """Make the wiki in a folder beside its place and move it there, then write the project's side.

    So a wiki that is there is complete. If a kill comes before the project's side, `llm-wiki upgrade` adds it.
    """
    _remove_leftovers(plan.project)
    with _work_folder(plan.project) as folder:
        new = folder / "vault"
        mode = stat.S_IMODE(plan.vault.stat().st_mode) if plan.vault.exists() else None
        _fill(new, plan.installation.vault)
        if mode is not None:
            new.chmod(mode)
        try:
            new.rename(plan.vault)  # onto nothing, or onto an empty folder
            with tx.writing(Vault(plan.vault)) as writer:
                writer.apply(plan.side.changes, custody.step(
                    "init", f"llm-wiki {__version__}", "made", plan.now,
                    files={path: (None, state.sha256(data)) for path, data in plan.installation.vault.items()}))
        except BaseException as error:
            if not new.exists():  # so it was moved, even if the interrupt came right behind that
                project_side.take_back(plan.project, plan.side)
                shutil.rmtree(plan.vault)
                if mode is not None:
                    plan.vault.mkdir()
                    plan.vault.chmod(mode)
            if isinstance(error, OSError):
                raise WikiError(f"cannot write in {plan.project}: {error.strerror}; nothing was written") from error
            raise


@contextmanager
def _work_folder(project: Path) -> Iterator[Path]:
    folder = Path(tempfile.mkdtemp(prefix=NEW, dir=project))
    try:
        yield folder
    finally:
        try:
            shutil.rmtree(folder)
        except BaseException:  # stopped just here; after that nothing can stop it again
            shutil.rmtree(folder, ignore_errors=True)
            raise


def _remove_leftovers(project: Path) -> None:
    """Remove what an init left behind that was killed. A new folder may belong to one that is running now."""
    for path in project.glob(f"{NEW}*"):
        if time.time() - path.stat().st_mtime > _LEFT_OVER_SECONDS:
            shutil.rmtree(path)


def _fill(root: Path, contents: dict[str, bytes]) -> None:
    root.mkdir()
    for path, data in contents.items():
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        state.write_new(file, data)  # onto the disk: an empty program would refuse nothing
        if Installation.is_program(path):
            file.chmod(0o755)
