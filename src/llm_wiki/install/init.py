"""`llm-wiki init`: a new wiki in a folder, and the project's side of it. Writes everything or nothing."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from llm_wiki import clock, config, state
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.install import files
from llm_wiki.install.files import Installation
from llm_wiki.paths import find_vault

DEFAULT_FOLDER = "llm-wiki"
NEW = ".llm-wiki-new-"  # the start of the name of the folder where the files are made
_LEFT_OVER_SECONDS = 3600


@dataclass(frozen=True)
class Plan:
    project: Path
    folder: str
    installation: Installation

    @property
    def vault(self) -> Path:
        return self.project / self.folder

    def __str__(self) -> str:
        count = len(self.installation.vault)
        lines = [f"New wiki in {self.vault} ({count} files):", *(f"  {self.folder}/{path}" for path in
                                                                 sorted(self.installation.vault))]
        if self.installation.project:
            lines += [f"For Claude sessions in {self.project}:", *(f"  {path}" for path in
                                                                  sorted(self.installation.project))]
        else:
            lines.append("Nothing outside that folder.")
        return "\n".join(lines)


def plan(start: Path, *, folder: str = DEFAULT_FOLDER, name: str | None = None, vault_only: bool = False) -> Plan:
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
        raise RefusedError(f"there is a wiki already: {inside}")
    vault = project / folder
    if os.path.lexists(vault) and not (vault.is_dir() and not vault.is_symlink() and not any(vault.iterdir())):
        raise RefusedError(f"{vault} exists already and is not an empty folder; pick another name with --dir")
    alone = vault_only or not any(path != vault and not path.name.startswith(NEW) for path in project.iterdir())
    settings = files.settings_text(name or f"{project.name} wiki")
    try:
        options = config.parse(settings)
    except ValueError as error:
        given = "--name does not work" if name else ("the name of this folder does not work as the name of the wiki. "
                                                     "Choose another one with --name")
        raise WikiError(f"{given}: {error}") from error
    today = f"{clock.now(options.timezone):%Y-%m-%d}"
    installation = files.render(settings, folder, today, with_project=not alone)
    claude = project / ".claude"
    if not alone and os.path.lexists(claude) and not _is_ours(project, installation):
        raise RefusedError(f"{project} has a .claude folder already, and this version cannot add to one yet. "
                           "With --vault-only you get the wiki without the project's side")
    return Plan(project, folder, installation)


def _is_ours(project: Path, installation: Installation) -> bool:
    """Whether .claude holds exactly what this would write: an init that was killed between its two steps."""
    there = {path.relative_to(project).as_posix() for path in (project / ".claude").rglob("*") if not path.is_dir()}
    return there == set(installation.project) and all(
        state.read_bytes(project / path) == data for path, data in installation.project.items())


def _project(start: Path) -> Path:
    """Return the git repository around this folder, or else the folder itself."""
    home = Path.home().resolve()
    forbidden = {home, *home.parents}
    if start in forbidden:
        raise RefusedError(f"{start} is no place for a wiki; make a folder for it, go there and try again")
    # Some people keep their whole home folder in git. That is not the project.
    around = (folder for folder in (start, *start.parents) if (folder / ".git").exists() and folder not in forbidden)
    return next(around, start)


def confirm(ask: Callable[[str], str] = input) -> None:
    if sys.stdin is None or not sys.stdin.isatty():
        raise RefusedError("nothing was written: there is nobody to ask. Look at the plan, then run it with --yes")
    try:
        answer = ask("Write these files? [y/N] ")
    except (EOFError, KeyboardInterrupt, UnicodeDecodeError):
        print()
        answer = ""
    if answer.strip().lower() not in {"y", "yes"}:
        raise RefusedError("nothing was written")


def write(plan: Plan) -> None:
    """Make both sides in a folder beside their place, then move them there. The wiki goes last.

    So a wiki that is there is complete, and after a kill between the two moves the next init goes on.
    """
    _remove_leftovers(plan.project)
    with _work_folder(plan.project) as folder:
        new_vault, new_claude = folder / "vault", folder / "project"
        _fill(new_vault, plan.installation.vault)
        _fill(new_claude, plan.installation.project)
        moves = [(new_vault, plan.vault)]
        if plan.installation.project and not (plan.project / ".claude").exists():
            moves.insert(0, (new_claude / ".claude", plan.project / ".claude"))
        try:
            for new, target in moves:
                new.rename(target)  # onto nothing, or onto an empty folder
        except BaseException as error:
            for new, target in moves:
                if not new.exists():  # so it was moved, even if the interrupt came right behind that
                    shutil.rmtree(target)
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
