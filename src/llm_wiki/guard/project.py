"""Project-session guard checks for read-only wiki access and raw/ secrecy."""

from __future__ import annotations

import fnmatch
import glob
import itertools
import os
import re
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import replace
from pathlib import Path

from llm_wiki import code, programs, reading, shell
from llm_wiki.guard.helpers import _as_path, _fd_places, _max_files, _not_left_out, _parts, _read_fd, _unescaped
from llm_wiki.guard.model import _ANYTHING, _UNCLEAR, ASK, COMPOSED, DENY, MAYBE, WEAK, Decision, _JudgeBase, _strictest
from llm_wiki.guard.tables import (
    _CLOSED,
    _CLOSED_FILES,
    _CLOSED_NAMES,
    _IN_GIT,
    _MAX_NAME,
    _MAX_SCRIPT,
    _NAMES_ONLY,
    _OPEN,
    _SHELLS,
    _TAKE_NAMES,
    _UNCHECKED,
    _WRAPPERS,
    _YOURS,
)
from llm_wiki.shell import UNKNOWN


class _ProjectMixin(_JudgeBase):
    def _reads_raw(self, name: str, args: Sequence[str]) -> bool:
        """Return whether a program would show what is in raw/. Names, sizes and git's own business are no secret.

        It also notes which files a program lists, for the parts of the command that get the list.
        """
        if name == "git":
            return self._git_shows_raw(args)
        if name in reading.SEARCHERS:
            return self._search_shows_raw(reading.Search.read(name, args))
        if name in {"find", "fd", "fdfind"}:
            self._note_found(name, args)
            return False
        words = [part.removeprefix("@") for arg in _not_left_out(args) for part in dict.fromkeys([arg, *_parts(arg)])]
        named = any(self._is_raw(path) for word in words if not self._is_wide(word) for path in self._paths(word))
        if name == "diff" and not named:
            options = {option for option, _ in programs.options(args, "UCWxXIF", ("exclude", "exclude-from"))[0]}
            named = bool({"r", "recursive"} & options) and not {"q", "brief"} & options and any(
                self._inside(path) == "" for word in words for path in self._paths(word))
        if name in _NAMES_ONLY or name in _WRAPPERS or name in _SHELLS:
            deep = name == "tree" or (name == "ls" and any(re.match(r"-\w*R", shell.plain(arg)) for arg in args))
            self.listed = self.listed or named or (deep and any(
                self._inside(path) == "" for word in words or ["."] for path in self._paths(word)))
            return False
        return named or any(self._may_be_raw(word) for word in words if UNKNOWN in word)

    def _is_wide(self, word: str) -> bool:
        """Return whether a pattern such as **/*.md is about the whole project. Reading that is like `grep -r x .`."""
        if not glob.has_magic(word) or re.search(_CLOSED_NAMES, shell.plain(word), re.IGNORECASE):
            return False
        front = re.split(r"[*?\[]", word, maxsplit=1)[0].rpartition("/")[0] or ("/" if word.startswith("/") else ".")
        return all(self._inside(path) is None for path in self._paths(front))

    def _may_be_raw(self, word: str) -> bool:
        """Return whether a word that is not known to the end can be a file in raw/, after what was listed."""
        front = word.partition(UNKNOWN)[0].rpartition("/")[0]
        if glob.has_magic(shell.plain(front)) and not glob.has_magic(front):  # a pattern that a program read itself
            front = shell.quoted(re.split(r"[*?\[]", shell.plain(front))[0].rpartition("/")[0])
        places = [self._inside(path) for path in self._paths(front)] if front else []
        if any(_UNCHECKED.fullmatch(place or "") for place in places):
            return True
        return self.listed and (not front or "" in places or ".work" in places or any(
            map(self._is_around, self._paths(front))))

    def _search_shows_raw(self, search: reading.Search) -> bool:
        self._filter(search)
        paths = [path for word in search.files if not self._is_wide(word) for path in self._paths(word)]
        shows = any(map(self._is_raw, paths)) or any(self._may_be_raw(word) for word in search.files if UNKNOWN in word)
        if search.deep and not shows:
            aims = any(self.root.name in form or re.search(_CLOSED_NAMES, form) for form in search.wanted)
            for path in paths or [folder for folder in self.now if UNKNOWN not in folder]:
                inside, finds = self._inside(path), self._finder(search, path)
                if inside in {"", ".work"}:
                    front = f"{inside}/" if inside else ""
                    shows = shows or any(
                        finds(file[len(front):]) for file in _CLOSED_FILES if file.startswith(front))
                elif self._is_around(path):
                    # A search through the whole project is let through, but not one for just these files.
                    way = os.path.relpath(self.root, self._real(path))
                    shows = shows or (aims and any(finds(f"{way}/{file}") for file in _CLOSED_FILES))
                    if search.names and self._comes_to(path, finds):
                        self._lists_all()
        if search.names:
            self.listed = self.listed or shows
            return False
        return shows

    def _filter(self, search: reading.Search) -> None:
        """Take note if a search leaves out the files of the wiki that were listed before it: `| grep -v llm-wiki |`."""
        if not (self.found_all or self.listed) or search.files or search.lines is None or (
                search.deep and not search.inverts):
            return
        folder = next((folder for folder in self.now if UNKNOWN not in folder), str(self.root.parent))
        front = os.path.relpath(self.root, self._real(folder))
        front = "" if front == "." else f"{front}/"
        here = [file for file in {*self._files_here(), *_CLOSED_FILES} if "." in file.rpartition("/")[2][1:]]
        if not any(search.passes_on(front + file) for file in here if not _OPEN.fullmatch(file)):
            # What was asked about the longer list stays.
            self.touches = self.touches or (
                self.found_all and any(decision.kept for decision in self.found[self.all_since:]))
            self.found_all = False
        if not any(search.passes_on(front + file) for file in here if _UNCHECKED.fullmatch(file)):
            self.listed = False

    def _lists_all(self) -> None:
        """Note that files of the whole project were listed, those of the wiki among them."""
        if not self.found_all:
            self.found_all, self.all_since = True, len(self.found)

    def _comes_to(self, folder: str, finds: Callable[[str], bool]) -> bool:
        """Return whether a search from a folder around the wiki comes to a file of it that is not open."""
        front = os.path.relpath(self.root, self._real(folder))
        return any(finds(f"{front}/{file}") for file in self._files_here()
                   if "." in file.rpartition("/")[2][1:] and not _OPEN.fullmatch(file))

    def _note_found(self, name: str, args: Sequence[str]) -> None:
        """Note whether `find` lists files in raw/, or those of the whole project."""
        if name != "find":
            found, words = _read_fd(args)
            forms = [f"*.{shell.plain(value)}" for option, value in found if option in {"e", "extension"}]
            out = [shell.plain(value) for option, value in found if option in {"E", "exclude"}]
            search = reading.Search([], deep=True, names=True, rules=[
                reading.Rule(form, takes=False) for form in reading.spread(out)], kinds=reading.spread(forms),
                                    lines=None, inverts=False, anchors=True)
            for path in (path for word in _fd_places(found, words) for path in self._paths(word)):
                self.listed = self.listed or self._is_raw(path) or self._inside(path) == ""
                if self._is_around(path) and self._comes_to(path, search.finds):
                    self._lists_all()
            return
        first = next((number for number, arg in enumerate(args)
                      if re.match(r"[-(!]", arg) and not re.fullmatch(r"-[LHP]|-O\d", arg)), len(args))
        tests = [shell.plain(arg) for arg in args[first:]]
        does = {"-exec", "-execdir", "-ok", "-okdir", "-delete"} & set(tests)
        # What only prints says so for everything that passes the tests.
        found_by = reading.not_pruned(tests, programs.found_by(
            tests if does else ["(", *tests, ")", "-delete"] if tests else ["-delete"]))
        asks_for_raw = any(re.search(_CLOSED_NAMES, text, re.IGNORECASE) for text in tests)
        for place in [arg for arg in args[:first] if not arg.startswith("-")] or ["."]:
            shown = shell.plain(place).rstrip("/") or "/"

            def finds(file: str, shown: str = shown) -> bool:
                return found_by(file.rpartition("/")[2], f"{shown}/{file}", file.count("/") + 1)

            for path in self._paths(place):
                inside = self._inside(path)
                if self._is_around(path) and self._comes_to(path, finds):
                    self._lists_all()
                front = f"{os.path.relpath(self.root, self._real(path))}/" if self._is_around(path) else ""
                if inside is None and not (front and asks_for_raw):
                    continue
                below = f"{inside}/" if inside else ""
                self.listed = self.listed or any(
                    finds(front + file[len(below):]) for file in self._files_here()
                    if file.startswith(below) and "/" in file and _UNCHECKED.fullmatch(file))

    def _git_shows_raw(self, args: Sequence[str]) -> bool:
        git = reading.Git.read(args)
        folders = self._git_folders(git)
        named = any(map(self._is_raw, self._git_paths(git, folders))) or any(
            self._matches_raw(shell.plain(word), folder) for word in git.here if not self._opens(word)
            for folder in folders if UNKNOWN not in folder)
        # A word that is no file is the name of a commit. Git wants a -- before a file that is gone.
        sure = replace(git, here=[
            word for word in git.here if word not in git.unsure or glob.has_magic(shell.plain(word)) or any(
                map(os.path.lexists, self._git_paths(replace(git, here=[word], top=[]), folders)))])
        about = list(self._git_paths(sure, folders))
        given = bool(about)
        if not given:  # these are about the folder they run in, the others about all
            about = [folder if git.what in {"grep", "ls-files", "ls-tree"} else self._git_top(folder)
                     for folder in folders if UNKNOWN not in folder]
        out = reading.left_out(args)
        deep = any(self._inside(path) == "" for path in about) and not all(
            self._git_leaves_out(out, folders, f"{closed}x") for closed in _IN_GIT)
        if git.shows:
            return named or (deep and (given or git.what == "grep"))
        if git.lists:
            self.listed = self.listed or named or deep
            forms = [shell.plain(word) for word in (*sure.here, *sure.top)]
            wide = any(map(self._is_around, about)) or any("*" in form for form in forms)
            if wide and self._comes_to(
                    str(self.root.parent), lambda file: reading.passes(file, [form for form in forms if "*" in form])
                    and not self._git_leaves_out(out, folders, file.partition("/")[2])):
                self._lists_all()
        return False

    def _opens(self, word: str) -> bool:
        """Return whether the shell puts files in the place of a pattern, so that the program never sees it."""
        return not glob.has_magic(shell.plain(word)) or (glob.has_magic(word) and any(
            map(self._glob, self._absolute(word))))

    def _matches_raw(self, form: str, folder: str) -> bool:
        """Return whether a pattern that git reads itself is about raw/. There a * stands for a / as well."""
        front = re.split(r"[*?\[]", form)[0].rpartition("/")[0]
        if self._inside(f"{folder}/{front}") is None and not re.search(_CLOSED_NAMES, form):
            return False
        whole = os.path.normpath(f"{glob.escape(self._real(folder))}/{form}")
        matches = re.compile(fnmatch.translate(whole)).match
        return any(matches(f"{self.root}/{file}") for file in {*self._files_here(), *_CLOSED_FILES}
                   if _UNCHECKED.fullmatch(file) and "/" in file)

    def _git_top(self, folder: str) -> str:
        return str(next((above for above in (Path(folder), *Path(folder).parents) if (above / ".git").exists()),
                        self.root.parent))

    def _git_folders(self, git: reading.Git) -> frozenset[str]:
        if git.folder is None or not shell.plain(git.folder):  # for git, no name means: stay here
            return self.now
        return frozenset(shell.plain(path) for path in self._absolute(git.folder))

    def _git_paths(self, git: reading.Git, folders: frozenset[str]) -> Iterator[str]:
        """Yield the paths that a command of git names. commit:path counts from the top of the repository."""
        kept, self.now = self.now, folders
        try:
            yield from [path for word in git.here for path in self._paths(word)]
        finally:
            self.now = kept
        for folder in folders if git.top else ():
            if UNKNOWN not in folder:
                yield from (f"{self._git_top(folder)}/{shell.plain(word)}" for word in git.top)

    def _code_shows_raw(self, language: str, text: str, given: Sequence[str]) -> bool:
        """Return whether code would show what is in raw/, as far as its words tell."""
        words = [word for word in (*reading.texts(language, text), *given) if len(word) < _MAX_SCRIPT]
        paths = [path for word in words if UNKNOWN not in word for path in self._paths(_as_path(word))]
        if language == "python" and reading.only_asks(text):
            self.listed = self.listed or any(map(self._is_raw, paths))
            return False
        name = re.escape(self.root.name)
        if any(map(self._is_raw, paths)) or re.search(
                rf"""["'`/]{name}/?["'`]\s*[,/)\s+]+(?:\w+\()?["'`]/?(?:raw|\.custody)\b""", text):
            return True
        if language != "python" and re.search(
                rf"(?<![\w.-])(?:{name}|{re.escape(str(self.root))})/(?:raw|\.custody)(?![\w-])", text):
            return True
        if not reading.READS.search(text):
            return False
        starts = any(self._inside(path) == "" for path in paths)
        if starts and language == "python" and any(
                re.match(rf"/?(?:{_CLOSED_NAMES})(?:/|$)", piece) for piece in reading.pieces(text)):
            return True  # W = Path("llm-wiki"), and then W / "raw"
        forms = [word for word in words if glob.has_magic(word) and len(word) < _MAX_NAME and not re.search(
            r"[\0\n]", word)]
        looks = starts or any(self._is_deep_in_wiki(form) for form in forms)
        return bool(looks and code.searches(text) and "raw" not in text)

    def _is_deep_in_wiki(self, form: str) -> bool:
        """Return whether a pattern that a program opens itself finds files in raw/, such as llm-wiki/**/*.md."""
        front = re.split(r"[*?\[]", form)[0].rpartition("/")[0]
        rest = shell.deep_pattern(form[len(front):].lstrip("/"), hidden=False)
        return any(self._inside(path) == "" for path in self._paths(front or ".")) and any(
            map(rest.fullmatch, _CLOSED_FILES))

    def _names_wiki(self, name: str, args: Sequence[str]) -> bool:
        """Return whether one of the words that a program gets is a path in the wiki."""
        if name == "git":
            git = reading.Git.read(args)
            folders = self._git_folders(git)
            return any(self._inside(path) is not None for path in itertools.chain(
                (folder for folder in folders if UNKNOWN not in folder), self._git_paths(git, folders)))
        if name in reading.SEARCHERS:
            args = reading.Search.read(name, args).files
        elif name == "find":
            args = list(itertools.takewhile(lambda arg: not re.match(r"-[a-z]{2}|[(!]", arg), args))
        elif name in {"fd", "fdfind"}:
            args = _fd_places(*_read_fd(args))
        elif name in _TAKE_NAMES:
            args = [arg for arg in args if "/" in shell.plain(arg)]
        words = {part.partition(UNKNOWN)[0] for arg in _not_left_out(args) for part in (arg, *_parts(arg))
                 if not self._is_wide(part)}
        return any(self._inside(path) is not None for word in words if word for path in self._paths(word))

    def _keep_ours(self, mark: int, *, open_words: bool) -> None:
        """Drop the questions about a part of the command that has nothing to do with the wiki.

        With words that nobody can read off (`open_words`) they stay, and the rest of the command decides.
        """
        self.touches = self.touches or self.mine
        self.found[mark:] = [
            replace(decision, kept=True) for decision in self.found[mark:]
            if decision.kind == DENY or decision.kept or self.mine or open_words]

    def edit(self, path: str) -> Decision | None:
        return _strictest(self.place(os.path.join(cwd, os.path.expanduser(path))) for cwd in self.now)  # noqa: PTH111, PTH118

    def _absolute(self, word: str) -> Iterator[str]:
        """Yield what a word means in each folder the command can be in. Patterns stay in it."""
        for text in self._homes(word):
            if text.startswith(("/", UNKNOWN)):
                yield text
            elif text:  # nothing has an empty name
                for cwd in self.now:
                    yield f"{cwd if UNKNOWN in cwd else glob.escape(cwd)}/{text}"

    def _homes(self, word: str) -> Iterator[str]:
        if not word.startswith("~"):
            yield word
            return
        home, slash, rest = word.partition("/")
        if UNKNOWN in home or re.fullmatch(r"~[+-]?\d+", home):
            yield f"{UNKNOWN}{slash}{rest}"
            return
        name = {"~": "HOME", "~+": "PWD", "~-": "OLDPWD"}.get(home)
        for folder in sorted(self.variables.get(name, _ANYTHING)) if name else [os.path.expanduser(home)]:  # noqa: PTH111
            yield f"{folder}{slash}{rest}"

    def _paths(self, word: str) -> Iterator[str]:
        """Yield the paths a word can mean, as far as they are known to the end."""
        for text in self._absolute(word):
            if UNKNOWN in text:
                continue
            found = self._glob(text) if glob.has_magic(text) else []
            yield from found or [shell.plain(_unescaped(text))]

    def _hidden(self, word: str) -> Iterator[Decision | None]:
        """Judge the paths a word can mean that are not known to the end. _UNCLEAR stands for "could be anything"."""
        for text in self._absolute(word):
            if glob.has_magic(text) and UNKNOWN not in text and len(self._glob(text)) > _max_files():
                yield _UNCLEAR
            if UNKNOWN in text:
                yield self._unknown(text)

    def _unknown(self, text: str) -> Decision | None:  # noqa: PLR0911 - one step per place it can be
        front, _, behind = text.partition(UNKNOWN)
        folder, _, lead = shell.plain(_unescaped(front)).rpartition("/")
        if folder.startswith("/proc"):  # the folders of other processes are there too
            return _UNCLEAR
        climbs = ".." in behind.split("/")
        name, _, rest = f"{lead}{UNKNOWN}{shell.plain(behind)}".partition("/")
        if front and not climbs and not glob.has_magic(folder):
            folder = folder or "/"
            inside = self._inside(folder)
            if inside is None and not self._is_around(folder):
                return None
            if inside == ".work/ops" and re.match(r"staging(/|$)", rest):
                return None
            if inside:
                return self.place(f"{folder}/x")
            here = Path(os.path.realpath(folder))
            could_be = [*_CLOSED, *_YOURS] if inside == "" else [self.root.relative_to(here).parts[0].casefold()]
            form = ".*".join(map(re.escape, name.casefold().split(UNKNOWN)))
            found = [known for known in could_be if re.fullmatch(form, known)]
            if lead and not found:
                return None
            if lead and inside == "":
                return _strictest(self.place(f"{folder}/{known}") for known in found)
        parts = [part.replace(UNKNOWN, "").casefold() for part in [name, *rest.split("/")]]
        found_there = _strictest(self.place(f"{self.root}/{part}") for part in parts
                                 if part in _CLOSED or part in _YOURS)
        if self.project and found_there:  # the project has a .claude folder of its own, and may have a raw/ as well
            return replace(found_there, kind=COMPOSED)
        return found_there or _UNCLEAR

    def _write(self, word: str) -> Iterator[Decision | None]:
        """Judge a word that names something to be written."""
        self.wrote = self.wrote or word != "/dev/null"
        for path in self._paths(word):
            yield self.place(path)
            self.touches = self.touches or (self.project and self._inside(path) is not None)
            if path.startswith("/proc/") or re.match(r"/dev/fd/[3-9]", path):
                yield replace(_UNCLEAR, kind=MAYBE if path.startswith("/proc/") else WEAK)
        yield from self._hidden(word)

    def _all(self, words: Iterable[str]) -> Iterator[Decision | None]:
        for word in words:
            yield from self._write(word)

    def _fill(self, name: str, folders: Iterable[str]) -> Iterator[Decision | None]:
        """Judge a program that puts files with unknown names into folders."""
        for folder in folders:
            yield from self._write(f"{folder}/x" if folder else "x")
            if any(self._inside(path) == "" or self._is_around(path) for path in self._paths(folder)):
                yield Decision(ASK, f"`{name}` may write files into the wiki, and the command does not say which")

    def _closed(self, word: str) -> bool:
        return any(found is not None and found.kind == DENY
                   for found in itertools.chain(map(self.place, self._paths(word)), self._hidden(word)))
