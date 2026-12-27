"""Path and vault-location checks for the guard."""

from __future__ import annotations

import contextlib
import os
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from llm_wiki import reading, shell
from llm_wiki.guard.helpers import _followed
from llm_wiki.guard.model import ASK, DENY, Decision, _JudgeBase
from llm_wiki.guard.tables import _AUDIT, _CLOSED, _CLOSED_NAMES, _IN_GIT, _OPEN, _RAW_IS_CLOSED, _UNCHECKED, _YOURS
from llm_wiki.shell import UNKNOWN


class _PlacesMixin(_JudgeBase):
    def _inside(self, path: str) -> str | None:
        """Return a path relative to the wiki, "" for the wiki itself, or None if it is somewhere else."""
        if (text := os.path.normpath(path)).startswith(f"{self.root}/raw/"):
            return text[len(str(self.root)) + 1:]  # also behind a link, which can lead to another disk
        text = self._real(path)
        if self.sources and f"{text}/".startswith(f"{self.sources}/"):
            return f"raw{text[len(self.sources):]}"
        above, root = text.rpartition("/")[0], str(self.root)
        if above in self._outside and text != root:  # a file beside others that are not in the wiki
            with contextlib.suppress(OSError, ValueError):
                if not os.path.samefile(text, root):  # noqa: PTH121 - this is asked for thousands of files
                    return None
        real = Path(text)
        try:
            return "/".join(real.relative_to(self.root).parts)
        except ValueError:
            pass
        # On a disk that ignores capitals, or through a mount, the same folder can have another path.
        for folder in (real, *real.parents):
            if UNKNOWN in str(folder):
                continue
            with contextlib.suppress(OSError, ValueError):  # ValueError: no file can have such a name
                if folder.samefile(self.root):
                    return "/".join(real.relative_to(folder).parts)
        self._outside.add(above)
        return None

    def _real(self, path: str) -> str:
        """Do what os.path.realpath does, but look at each folder only once. In a path that is only known in part, the
        folders before that are followed: on a Mac, /tmp is a link."""
        if UNKNOWN in path:
            known, sign, rest = path.partition(UNKNOWN)
            folder, _, name = known.rpartition("/")
            return f"{self._real(folder).rstrip('/')}/{name}{sign}{rest}" if folder else path
        folder, _, name = path.rpartition("/")
        if not folder or name in {"", ".", ".."}:
            return _followed(path)
        if folder not in self._folders:
            self._folders[folder] = _followed(folder)
        real = f"{self._folders[folder].rstrip('/')}/{name}"
        return _followed(real) if os.path.islink(real) else real  # noqa: PTH114

    def _is_around(self, path: str) -> bool:
        """Return whether the wiki lies somewhere inside a folder."""
        return Path(self._real(path)) in self.root.parents

    def place(self, path: str) -> Decision | None:
        """Return whether a file or folder may be written. The wiki's own folder is not decided here."""
        if path not in self._places:
            self._places[path] = self._place(path)
        return self._places[path]

    def _place(self, path: str) -> Decision | None:  # noqa: PLR0911 - one answer per kind of place
        inside = self._inside(path)
        if self.project:
            return self._from_outside(inside)
        if re.search(r"/\.git/(?:hooks/|config$)", self._real(path)):
            return Decision(ASK, f"{path} makes git run commands that nobody sees")
        if not inside:
            return None
        if match := _OPEN.fullmatch(inside):
            if match[1] is None or (self.root / ".work" / "ops" / match[1]).is_dir():
                return None
            return Decision(DENY, f"there is no operation {match[1]}, so nobody would find this draft. `llm-wiki "
                                  "status` names the open one, and `llm-wiki op begin` starts a new one")
        first = inside.split("/", maxsplit=1)[0].casefold()
        if first in _CLOSED:
            return Decision(DENY, f"{inside}: {_CLOSED[first]}. Do not look for a way around this")
        if first in _YOURS:
            return Decision(ASK, f"{inside} belongs to the people of this wiki, so a person decides about the change")
        return None

    def _from_outside(self, inside: str | None) -> Decision | None:
        """Return whether a session of the project may write a file, given its path in the wiki."""
        if not inside or _AUDIT.fullmatch(inside):
            return None
        first = inside.split("/", maxsplit=1)[0].casefold()
        if first == "raw":
            return Decision(DENY, f"{inside}: {_CLOSED['raw']}. Do not look for a way around this")
        if first in _CLOSED or first in _YOURS:
            return Decision(DENY, f"{inside}: from here the wiki is for reading only. To work on it, a person starts "
                                  f"Claude in {self.root}. Do not look for a way around this")
        return None

    def look(self, tool: object, given: Mapping[str, Any]) -> Decision | None:
        """Judge a tool that reads, in a session of the project."""
        folder = str(given.get("path") or ".")
        words = [str(given[name]) for name in ("file_path", "path") if isinstance(given.get(name), str)]
        # Of a pattern, only the part that names folders can be followed. The one of Grep is for the text of files.
        pattern = str(given.get("pattern" if tool == "Glob" else "glob") or "")
        # A pattern with ! leaves something out, and so it is about the whole folder.
        front = os.path.join(folder, re.split(r"[!*?\[{]", pattern)[0].rpartition("/")[0])  # noqa: PTH118
        words += [os.path.join(folder, re.split(r"[*?\[{]", pattern)[0])] if "/" in pattern else []  # noqa: PTH118
        closed = any(map(self._is_raw, self._places_of(words)))
        if tool == "Grep" and given.get("output_mode") == "content" and not closed:
            only = reading.Search.read("rg", ["--hidden", f"--glob={shell.quoted(pattern)}"] if pattern.startswith(
                "!") else ["--hidden"])
            for path in self._places_of([front]):
                inside, finds = self._inside(path), self._finder(only, path)
                closed = closed or inside == ".work" or (inside == "" and any(finds(f"{each}x") for each in _IN_GIT))
            if re.search(_CLOSED_NAMES, pattern) and not pattern.startswith("!"):  # such as **/raw/*.md
                closed = closed or self._search_shows_raw(reading.Search.read("rg", [
                    "--hidden", f"--glob={shell.quoted(pattern)}", "x", shell.quoted(folder)]))
        return Decision(DENY, _RAW_IS_CLOSED) if closed else None

    def _places_of(self, words: Iterable[str]) -> list[str]:
        return [os.path.join(cwd, os.path.expanduser(word)) for word in words for cwd in self.now]  # noqa: PTH111, PTH118

    def _finder(self, search: reading.Search, path: str) -> Callable[[str], bool]:
        """Return a test for the files below a path: whether the search looks into them."""
        starts = [os.path.relpath(path, folder) for folder in self.now]  # as it was written, because rg goes by that
        return lambda file: any(search.finds(file, start, path) for start in starts)

    def _git_leaves_out(self, out: Sequence[reading.LeftOut], folders: Iterable[str], file: str) -> bool:
        """Return whether git leaves out a file of the wiki, wherever it may run."""
        def is_out(folder: str) -> bool:
            top = self._real(self._git_top(folder))
            path, here = (os.path.relpath(each, top) for each in (f"{self.root}/{file}", self._real(folder)))
            return any(each.has(path, "" if here == "." else here) for each in out)

        folders = [*folders]
        return bool(folders) and all(UNKNOWN not in folder and is_out(folder) for folder in folders)

    def _is_raw(self, path: str) -> bool:
        return bool(_UNCHECKED.fullmatch(self._inside(path) or ""))
