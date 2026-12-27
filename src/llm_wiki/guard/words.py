"""Command output modeling, tracked files, globbing, folders, and dispatch."""

from __future__ import annotations

import glob
import itertools
import os
import re
from collections.abc import Collection, Iterable, Iterator, Sequence
from pathlib import Path

from llm_wiki import log, programs, shell
from llm_wiki.errors import WikiError
from llm_wiki.guard.helpers import (
    _as_word,
    _can_be,
    _files_below,
    _find_files,
    _followed,
    _forms,
    _interpreter,
    _is_vague,
    _kind,
    _max_files,
    _printf,
    _repository,
    _scripts,
    _slice,
    _some_lines,
    _started,
    _text_from,
    _unescaped,
    _whole_text,
    _with_dots,
)
from llm_wiki.guard.model import (
    _ANYTHING,
    _FOUND,
    _MIXED,
    _NO_BLOCK,
    _NOTHING,
    _NOWHERE,
    _OR,
    _ROUND,
    _RUNS_COMPOSED,
    _TEMPORARY,
    ASK,
    COMPOSED,
    DENY,
    Decision,
    _as_script,
    _Block,
    _bounded,
    _fitting,
    _form,
    _join,
    _JudgeBase,
    _known,
    _Piece,
    _State,
)
from llm_wiki.guard.tables import (
    _ASK_COMMANDS,
    _ASK_OPTIONS,
    _CLOSED,
    _COPIERS,
    _DEEP_LINKS,
    _ELSEWHERE,
    _FAR,
    _FROM_OUTSIDE,
    _HARDLY_FAIL,
    _IN_FOLDER,
    _INPUT,
    _MANY_TEXTS,
    _MAX_BLOCKS,
    _MAX_FOLDERS,
    _MAX_SCRIPT,
    _MAX_VALUES,
    _MENTION,
    _RAW_IS_CLOSED,
    _READERS,
    _RUNNERS,
    _SHELLS,
    _SHOWN_ITEMS,
    _SILENT,
    _STAGING,
    _STARTS,
    _TURNS,
    _UNREADABLE,
    _WRAPPERS,
    _WRITERS,
    _YOURS_TO_SAY,
)
from llm_wiki.shell import UNKNOWN


class _WordsMixin(_JudgeBase):
    def _said(self, name: str, args: Sequence[str]) -> _Piece:  # noqa: C901, PLR0911, PLR0912 - one step per program
        """Return what a program prints, as far as the command or a file shows it."""
        if name in {"echo", "printf"}:
            args = [text for arg in args for text in self._matched(arg)]
        plain = [shell.plain(arg) for arg in args]
        words = [arg for arg in plain if not arg.startswith("-")]
        if name == "echo":
            rest = list(itertools.dropwhile(lambda arg: re.fullmatch(r"-[neE]+", arg), plain))
            text = " ".join(rest)
            end = "" if any("n" in arg for arg in plain[:len(plain) - len(rest)]) else "\n"
            return frozenset({text + end, shell.unescape(text) + end})
        if name == "printf":
            return frozenset({_printf(plain[1:] if plain[:1] == ["--"] else plain)})
        if name == "cat":
            if any(arg.startswith("-") and arg not in {"-", "--", "-u"} for arg in plain):  # with numbers, perhaps
                return _ANYTHING
            files = [arg for arg in args if arg == "-" or not arg.startswith("-")]
            known = self.handed if files in ([], ["-"]) else self._text_of(files)
            return _ANYTHING if known is None else _whole_text(known)
        if name == "tee":
            return _ANYTHING if self.handed is None else _whole_text(self.handed)
        if name == "pwd":
            return frozenset(f"{folder}\n" for folder in self.now)
        if name == "mktemp":
            return self._temporary(args)
        if name == "git" and plain == ["rev-parse", "--show-toplevel"]:
            return frozenset(f"{UNKNOWN if UNKNOWN in folder else _repository(folder)}\n" for folder in self.now)
        if name == "dirname" and words:
            above = [os.path.dirname(word) or "." for word in words]  # noqa: PTH120
            above += [f"{folder}/{UNKNOWN}" for folder, word in zip(above, words, strict=True)
                      if UNKNOWN in word.rpartition("/")[2]]
            whole = "".join(f"{folder}\n" for folder in above)
            return _ANYTHING if UNKNOWN in {*words, *above} else frozenset({whole, *(f"{one}\n" for one in above)})
        if name == "basename" and words:
            found, files = programs.options(plain, "s", ("suffix",))
            ends = [value for option, value in found if option in {"s", "suffix"}]
            files, ends = (files, ends or [""]) if found else (files[:1], files[1:2] or [""])
            last = "".join(f"{file.rstrip('/').rpartition('/')[2].removesuffix(ends[-1])}\n" for file in files)
            # A name that is not known is still one without a folder.
            return frozenset({f"./{UNKNOWN}\n"}) if UNKNOWN in last + ends[-1] and len(files) == 1 else (
                _ANYTHING if UNKNOWN in last + ends[-1] else frozenset({last}))
        if name == "realpath" and any(arg.startswith("--rel") for arg in plain):
            starts = [arg.partition("=")[2] for arg in args if arg.startswith("--relative-to=")]
            if len(starts) != 1 or len(words) != 1 or sum(arg.startswith("-") for arg in plain) > 1:
                return _ANYTHING
            return frozenset(UNKNOWN if UNKNOWN in path + start else f"{os.path.relpath(path, start)}\n"
                             for start in self._absolute(starts[0].replace(shell.quoted("="), "="))
                             for path in self._absolute(args[-1])) or _ANYTHING
        if name in {"realpath", "readlink"} and len(words) == 1 and (name == "realpath" or "-f" in plain):
            return frozenset(f"{path}\n" for path in self._absolute(args[-1])) or _ANYTHING
        if name == "seq" and len(plain) in {1, 2} and all(word.isdigit() for word in plain):
            first, end_at = (1, int(words[0])) if len(words) == 1 else (int(words[0]), int(words[1]))
            return frozenset({"".join(f"{number}\n" for number in range(first, end_at + 1))
                              }) if end_at - first < _MAX_VALUES else _ANYTHING
        if name in {"ls", "find", "grep", "head", "tail", "sort", "uniq"}:
            return self._listed(name, args)
        if name in {"rg", "git"}:
            return self._named_below(name, args)
        return _NOTHING if name in _SILENT else _ANYTHING

    def _temporary(self, args: Sequence[str]) -> _Piece:
        """Return the new file or folder that mktemp prints. In a folder of the command's choice it has its name."""
        found, forms = programs.options(args, "p", ("tmpdir?", "suffix"))
        said = {option for option, _ in found}
        number = self.places.setdefault((self.at, *args), len(self.places) + 1)
        folders = [shell.plain(value) for option, value in found if option in {"p", "tmpdir"} and value][-1:]
        form = shell.plain((forms or ["tmp.XXXXXXXXXX"])[0])
        if not folders and (not forms or "t" in said):
            folders = sorted(self.variables["TMPDIR"]) if "TMPDIR" in self._changed() else [
                _TEMPORARY.rpartition("/")[0]]
        name = re.sub(r"X{3,}(?!.*X{3})", f"llm-wiki.new{number}", form)
        paths = [f"{folder}/{name}" for folder in folders] or [name]
        if not {"u", "dry-run"} & said:
            if {"d", "directory"} & said and name != form:
                self._make_folders(map(shell.quoted, paths), above=False)
            if self.turns:
                self.reused |= {self._real(path) for path in paths}
            self._remember([] if {"d", "directory"} & said else map(shell.quoted, paths), "")
        there = paths if {"d", "directory"} & said else map(os.path.dirname, paths)
        sure = {"u", "dry-run"} & said or all(map(self._is_folder, there))
        return frozenset({*(f"{path}\n" for path in paths), *([] if sure else [""])})

    def _listed(self, name: str, args: Sequence[str]) -> _Piece:  # noqa: PLR0911 - one step per program
        """Return the names a program lists. Of files below a folder nobody knows more than the folder."""
        plain = [shell.plain(arg) for arg in args]
        options = "".join(arg for arg in plain if arg.startswith("-"))
        words = [arg for arg in args if not arg.startswith("-")]
        if name in {"head", "tail", "sort", "uniq"}:
            passes = not re.search(r"[cDoTmz]|--", options) and all(word.isdigit() for word in words)
            if self.handed is None or not passes:
                return _ANYTHING
            return _bounded(frozenset(text for form in _forms(self.handed) for text in _some_lines(name, plain, form)))
        if name == "ls":
            files = [path for word in words for text in self._matched(word) for path in [shell.plain(text)]]
            fine = files and not options.strip("-1trd") and ("d" in options or all(
                UNKNOWN not in path and not any(map(self._is_folder, self._paths_of([path]))) for path in files))
            if not fine:
                return _ANYTHING
            whole = "".join(f"{path}\n" for path in files)
            # It sorts them in its own way, so each of them can stand anywhere.
            each = dict.fromkeys(re.sub(r"[^/]+(/?)$", rf"{UNKNOWN}\1", path) for path in files)
            return frozenset({whole, *(["".join(f"{path}\n" for path in each)] if len(files) > 1 else [])})
        if name == "grep":
            if not re.fullmatch(r"-(?=\w*l)[rRlinwEFPsI]+", options):
                return _ANYTHING
            folders = words[1:]
            if not re.search("[rR]", options):  # some of the files that it gets
                files = [f"{shell.plain(text)}\n" for word in folders for text in self._matched(word)]
                return _bounded(frozenset({"".join(files), *files})) if files else _ANYTHING
        else:
            folders = list(itertools.takewhile(lambda arg: not re.match(r"[-(!]", arg), args))
            if any(re.match(r"-(?:printf|fprint|exec|ok|ls|L|follow|H)", arg) for arg in plain):
                return _ANYTHING
        folders = [shell.plain(text) for word in folders for text in self._matched(word)]
        itself = [] if name == "grep" or {"-name", "-iname", "-mindepth"} & set(plain) or "-type f" in " ".join(plain
            ) else folders
        lines = [f"{line}\n" for line in (*itself, *(f"{path.rstrip('/')}/{UNKNOWN}" for path in folders))]
        return _bounded(frozenset({"".join(lines), *lines})) if folders else _ANYTHING

    def _named_below(self, name: str, args: Sequence[str]) -> _Piece:
        """Return the names that `rg -l` and git list, if the command says in which folders they are."""
        plain = [shell.plain(arg) for arg in args]
        if name == "rg":
            found, words = programs.options(args, "ABCEMTdefgjmrt", (
                "glob", "iglob", "type", "type-not", "max-count", "max-depth", "threads", "sort", "regexp", "file"))
            said = {option for option, _ in found}
            words = words if said & {"e", "regexp", "f", "file"} else words[1:]
            fine = said & {"l", "files-with-matches"} and not said & {"0", "null", "L", "follow", "path-separator"}
        else:
            words = [arg for arg in args[1:] if not arg.startswith("-")]
            if "--" in plain:
                words = list(args[plain.index("--") + 1:])
            what, shows = "".join(plain[:1]), "--name-only" in plain
            fine = (what == "ls-files" and not {"-z", "-s", "--stage", "--full-name"} & set(plain)) or (
                what == "grep" and "--" in plain and {"-l", "--files-with-matches", "--name-only"} & set(plain)) or (
                what in {"diff", "show", "log"} and shows and "--" in plain and "-z" not in plain and all(
                    UNKNOWN not in folder and _repository(folder) == self._real(folder) for folder in self.now))
        folders = [shell.plain(text) for word in words for text in self._matched(word)]
        if not fine or not folders or any(UNKNOWN in folder or ".." in folder.split("/") or (
                name == "git" and folder.startswith(":")) for folder in folders):  # `:!raw` is all but raw
            return _ANYTHING
        lines = [f"{folder}\n" if os.path.isfile(path) else f"{folder.rstrip('/')}/{UNKNOWN}\n"  # noqa: PTH113
                 for folder in folders for path in self._paths_of([folder])]
        return _bounded(frozenset({"".join(lines), *lines}))

    def _paths_of(self, files: Iterable[str]) -> list[str]:
        return [path for file in files for path in self._paths(shell.quoted(file))]

    def _targets(self, words: Iterable[str]) -> list[str]:
        """Return the files that words mean. A name that is not known to the end holds UNKNOWN."""
        found = []
        for word in words:
            found += [self._real(path) for path in self._paths(word)]
            found += [self._real(os.path.normpath(shell.plain(_unescaped(text)))) for text in self._absolute(word)
                      if UNKNOWN in text and not text.startswith(UNKNOWN) and "/../" not in text]
        return [path for path in dict.fromkeys(found) if path != "/dev/null"]

    def _remember(
        self, written: Iterable[str], says: str | None, *, adds: bool = False, perhaps: bool = False,
        through: bool = True,
    ) -> None:
        """Keep what a command writes into a file: it can be a script that runs later."""
        words, states = list(written), (self.state, self.other)
        self._keep(self._targets(words), says, states, adds=adds, perhaps=perhaps, through=through)
        self._keep(self._back_up(words), None, states)

    def _back_up(self, words: Iterable[str]) -> list[str]:
        """Return the files that words can mean which go up again from a folder that is not known: `scripts/$x/../y`."""
        found = []
        for text in [shell.plain(_unescaped(text)) for word in words for text in self._absolute(word)]:
            folder, name = text.partition(UNKNOWN)[0].rpartition("/")[0], text.rpartition("/")[2]
            if folder and UNKNOWN in text and "/../" in text and name:
                found += [f"{self._real(folder)}/{name}", f"{self._real(folder)}/{UNKNOWN}/{name}"]
        return found

    def _ends(self, path: str, deep: int = 0) -> list[str]:
        """Return a path, and all that it can mean because of the links that the command has made."""
        found = [path]
        for link, ends in self.follows.items() if deep < _DEEP_LINKS else ():
            if path == link or path.startswith(f"{link}/"):
                found += [one for end in ends for one in self._ends(end + path[len(link):], deep + 1)]
        return list(dict.fromkeys(found))

    def _keep(  # noqa: C901, PLR0913 - one step per way to write
        self, paths: Sequence[str], says: str | None, states: Iterable[_State | None], *, adds: bool = False,
        perhaps: bool = False, through: bool = True,
    ) -> None:
        """Note what is in files now.

        `perhaps`: a file that was there before can have kept its text. `through`: links are followed.
        """
        new = UNKNOWN if says is None else says
        places = [(end, perhaps or number > 0) for path in paths
                  for number, end in enumerate(self._ends(path) if through else [path])]
        for state in {id(state): state for state in states if state is not None and state is not _NOWHERE}.values():
            for path, unsure in places:
                old = self._known(state, path) if (adds or unsure or path in self.reused) and (
                    UNKNOWN not in path) else None
                if not adds:
                    state.blocks.pop(path, None)
                text = new
                if adds and self.turns:  # a line that is there already is not added again, so that the loop ends
                    rounds = self._round(state, path, old or "", _forms(new))
                    text = _as_script(old or "")
                    for form in _forms(new):
                        for line in form.splitlines(keepends=True):
                            there = line in text.splitlines(keepends=True) if line.endswith("\n") else (
                                line in text and set(line.split()) <= set(text.split()))
                            text += line if not there else ""
                    text = _OR.join([f"{_MIXED}{text}", *rounds])
                elif adds and old:
                    text = _text_from([frozenset(_forms(old)), frozenset(_forms(new))])
                    rounds = [f"{part}{form}" for part in old.split(_OR) if part.startswith(_ROUND)
                              for form in _forms(new)]
                    if text.count(_OR) > _MANY_TEXTS or (_OR not in text and len(_forms(old)) * len(_forms(new)) > 1):
                        text = f"{UNKNOWN}\n{_as_script(text)}"
                    text = _OR.join([text, *rounds[:_MAX_BLOCKS]])
                elif (unsure or path in self.reused) and old:
                    text = _OR.join(dict.fromkeys([*old.split(_OR), *new.split(_OR)]))
                if UNKNOWN in path:
                    for file in [file for file in state.files if _fitting(path).fullmatch(file)]:
                        state.files[file] = UNKNOWN
                    text = UNKNOWN
                state.files[path] = text if len(text) < _MAX_SCRIPT else UNKNOWN

    def _round(self, state: _State, path: str, old: str, new: Sequence[str]) -> list[str]:
        """Return what single rounds of a loop make of a file: the lines of one belong together, in their order."""
        block = state.blocks.get(path, _NO_BLOCK)
        if block.outer != self.outer:
            head = tuple(_ROUND + form for form in _scripts(old)[:_TURNS])
            block = _Block(self.outer, 0, head, head)
        rounds = {part for part in old.split(_OR) if part.startswith(_ROUND)}
        now = block.forms if block.round == self.round else block.head
        if self.turns > 1 and all(any(piece in form for form in now) for piece in new):
            return sorted(rounds)  # an inner loop that comes around again
        if block.round == self.round:
            rounds -= set(now)
        if len(now) * len(new) <= _MAX_BLOCKS:
            now = tuple(dict.fromkeys(form + piece for form in now for piece in new))
        else:  # each of them in one form at least
            most = max(len(now), len(new))
            now = (*(now[at % len(now)] + new[at % len(new)] for at in range(min(most, _MAX_BLOCKS))),
                   *([f"{_ROUND}{UNKNOWN}\n"] if most >= _MAX_BLOCKS else []))
        state.blocks[path] = block._replace(round=self.round, forms=now)
        return sorted({*rounds, *now})

    def _known(self, state: _State, path: str) -> str | None:
        """Return the text of a file, or nothing in it if the command has perhaps taken the file away before."""
        text = _known(state.files, path)
        if path in state.files or not (self._is_lost(path) or any(
                _fitting(name).fullmatch(path) for name in self.emptied)):
            return text
        return f"{text}{_OR}" if text else ""

    def _keep_below(self, folders: Iterable[str]) -> None:
        """Note that files in a folder may have got another text."""
        self._remember([f"{folder or '.'}/{UNKNOWN}" for folder in folders], None)

    def _text_of(self, words: Sequence[str]) -> str | None:
        """Return the text of files, or None if one cannot be read. It holds UNKNOWN where the command changed it."""
        found = []
        for word in words:
            paths = list(dict.fromkeys(self._real(path) for path in self._paths(word)))
            texts = [_known(self.state.files, end) for end in (self._ends(paths[0]) if len(paths) == 1 else [])]
            text = _OR.join(dict.fromkeys(part for text in texts if text is not None for part in text.split(_OR))
                            ) if any(text is not None for text in texts) else None
            if shell.plain(word) in _INPUT:
                text = self.handed
            elif self._stands_for_new(word, paths):
                text = UNKNOWN
            if text is None:
                return None
            found.append(text)
        return found[0] if len(found) == 1 else _text_from([frozenset(_forms(text)) for text in found]
                                                           ) if found else None

    def _stands_for_new(self, word: str, paths: Collection[str]) -> bool:
        """Return whether a pattern can stand for several files, and one of them comes from the command.

        As a script, only the first of them runs, and which one that is depends on the names.
        """
        return glob.has_magic(word) and (
            (len(paths) > 1 and not {*self.state.files, *self.follows}.isdisjoint(paths))
            or any(True for form in self._absolute(word) for _ in self._half_known(form)))

    def _script_of(self, words: Sequence[str]) -> str | None:
        """Return the text of files for reading it as a script."""
        text = self._text_of(words)
        return None if text is None else _as_script(text)

    def _note_text(self, text: str, written: Sequence[str]) -> None:
        """Look for closed places in a here-document, which can be a list of names. A draft is none."""
        if self.named or (written and all(self.place(path) is None and self._inside(path) for word in written
                                          for path in self._paths(word))):
            return
        for line in itertools.islice(_as_script(text).splitlines(), _max_files()):
            for part in re.split(r"[\s|,;:\"'\6]+", line)[:20]:
                if (("/" in part or "." in part) and self._closed(shell.quoted(part))) or (
                    part.casefold() in _CLOSED and _MENTION.search(f"{line};")):
                    self.named = True
                    return

    def _each(self, words: Sequence[str]) -> Iterator[str]:
        for word in words:
            for parts in shell.expand(word, self.variables):
                yield from parts

    def _sequences(self, words: Sequence[str]) -> list[list[str]]:
        """Return the ways to read a command. If there are many, each word still appears in all its meanings."""
        meanings: list[list[list[str]]] = []
        count = 1
        for word in words:
            around = shell.around_list(word)
            name, left_out, _ = (shell.list_part(around[1]) if around else None) or ("", 0, None)
            if around and name in self.state.lists:
                options = [found for way in self.state.lists[name]
                           for found in self._spread(_slice(way, around[1]), around)]
            else:
                options = self._expanded(word)
                unset = around and name != "@" and name not in self.variables  # then there is no word at all
                options += [[]] if left_out or unset else []
            meanings.append(options or [[]])
            count *= len(meanings[-1])
        chosen: Iterable[tuple[list[str], ...]] = itertools.product(*meanings) if count <= _MAX_FOLDERS else (
            tuple(meaning[number % len(meaning)] for meaning in meanings)
            for number in range(max(map(len, meanings))))
        found = [[word for part in parts for word in part] for parts in chosen]
        return list({_form(way): way for way in found}.values())

    def _spread(self, way: list[str], around: tuple[str, str, str]) -> list[list[str]]:
        """Return the words of "x${name[@]}y": the first gets what stands before it, and the last what follows."""
        if not around[0] and not around[2]:
            return [way]
        words = way or [""]
        words = [around[0] + words[0], *words[1:]]
        words[-1] += around[2]
        ends = self._sequences(words[:1]), self._sequences(words[-1:]) if len(words) > 1 else [[]]
        found = [[*first, *way[1:-1], *last] for first in ends[0] for last in ends[1]]
        return [list(map(shell.Many, words)) for words in found] if _is_vague(way) else found

    def _note_read(self, word: str) -> None:
        """Look at a file that a command gets on its standard input."""
        self._note(word)
        if self.project and any(map(self._is_raw, self._paths(word))):
            self.found.append(Decision(DENY, _RAW_IS_CLOSED))

    def _note(self, word: str) -> None:
        if not (self.named and self.near) and not self._is_launcher(word):
            self.named = self.named or self._closed(word)
            self.near = self.near or any(self._inside(path) is not None or self._is_around(path)
                                         for path in self._paths(word))

    def _matches(self, word: str) -> Iterator[str]:
        """Yield the names a pattern stands for. A few files are enough where all are treated the same.

        If there is none yet, the command may make them.
        """
        alike: dict[tuple[str, bool], int] = {}
        for cwd in self.now if not word.startswith(("/", "~")) else [""]:
            if UNKNOWN in cwd:
                yield UNKNOWN
                continue
            for text in self._homes(word):
                pattern = f"{glob.escape(cwd)}/{text}" if cwd else text
                # First, because then nobody can tell which file is the first one, or the second.
                yield from self._half_known(pattern, anywhere=False)
                found = self._glob(pattern)
                if not found:
                    above = _unescaped(pattern).rpartition("/")[0]
                    yield UNKNOWN if glob.has_magic(above) else f"{above}/{UNKNOWN}"
                for path in found:
                    folder = os.path.dirname(path.rstrip("/"))  # noqa: PTH120
                    where = self._inside(folder)
                    if folder not in {str(self.root), cwd} or where != "":
                        key = folder, self.place(path) is None
                        alike[key] = alike.get(key, 0) + 1
                        if alike[key] > _FAR:
                            if alike[key] == _FAR + 1:  # more of them, with names that can count
                                yield f"{folder}/{UNKNOWN}"
                            continue
                    yield path[len(cwd) + 1:] if cwd else path
                if len(found) > _max_files():
                    yield UNKNOWN

    def _half_known(self, pattern: str, *, anywhere: bool = True) -> Iterator[str]:
        """Yield the files that the command has made under names that are not known and that can fit a pattern.

        `anywhere`: also those of which not even the folder is known.
        """
        files = [file for file in self.state.files if UNKNOWN in file]
        ways = self._spelled(pattern) if files else []
        yield from (file for file in files if any(_can_be(way, file, anywhere=anywhere) for way in ways))

    def _spelled(self, pattern: str) -> list[str]:
        """Return a pattern as it is written, and with the real folders that its folder can mean.

        What a command makes is kept by its real path. On a Mac, /tmp is a link, and the command can make links too.
        """
        folder, _, name = pattern.rpartition("/")
        if not folder or UNKNOWN in folder:
            return [pattern]
        bare = _unescaped(folder)
        # Up to the first folder with a pattern the way is known, even if nothing is there yet.
        lead = re.split(r"[*?\[]", bare, maxsplit=1)[0]
        lead = lead.rpartition("/")[0] if lead != bare else lead
        found = [f"{glob.escape(end.rstrip('/'))}{bare[len(lead):]}"
                 for end in self._ends(self._real(shell.plain(lead)))] if lead else []
        if glob.has_magic(bare):
            front, deep, _ = f"{folder}/".partition("/**/")
            front = front if deep else folder
            if front not in self._leads_to:
                self._leads_to[front] = sorted({self._real(each) for each in itertools.islice(_find_files(front), _FAR)}
                                               ) if glob.has_magic(_unescaped(front)) else []
            found += [f"{glob.escape(end.rstrip('/'))}{folder[len(front):]}"
                      for real in self._leads_to[front] for end in self._ends(real)]
            found = self._through_links((folder, *found))
        return list(dict.fromkeys([pattern, *(f"{each}/{name}" for each in found)]))

    def _through_links(self, folders: tuple[str, ...]) -> list[str]:
        """Add to patterns of folders where they lead by the links that the command has made."""
        key = folders, tuple(self.follows.items())
        if key not in self._linked:
            found = list(dict.fromkeys(folders))
            for form in found if self.follows else ():  # this gets longer: a link can lead to another one
                parts = form.split("/")
                for count in range(1, len(parts) + 1) if len(found) < _FAR else ():
                    if parts[count - 1] == "**":
                        continue
                    front, deep = "/".join(parts[:count]), "**" in parts[:count]
                    fits = shell.deep_pattern(front, hidden=self.dots) if deep else shell.pattern(front, in_folder=True)
                    ways = ("/".join([glob.escape(end.rstrip("/")), *parts[count:]])
                            for link in self.follows if fits.fullmatch(link) for end in self._ends(link)[1:])
                    found += [way for way in dict.fromkeys(ways) if way not in found]
            self._linked[key] = found
        return self._linked[key]

    def _glob(self, pattern: str) -> list[str]:
        """Return the files a pattern stands for, and one too many if there are more than are looked at."""
        if UNKNOWN in pattern:
            return []
        if (pattern, self.dots) not in self._globbed:
            self._globbed[pattern, self.dots] = self._deep(pattern) if "**/" in pattern else sorted(itertools.islice((
                file for form in (_with_dots(pattern) if self.dots else [pattern]) for file in _find_files(form)),
                _max_files() + 1))
        last = shell.pattern(pattern.rpartition("/")[2])  # first the names, because folders take longer
        new = [file for file in (*self.state.files, *self.state.made, *self.follows)
               if UNKNOWN not in file and last.fullmatch(file.rpartition("/")[2])]
        if not new:
            return self._globbed[pattern, self.dots]
        forms = []  # for what the command has made
        for way in self._spelled(pattern):
            forms += [shell.pattern(way), *([shell.deep_pattern(way, hidden=self.dots)] if "**/" in way else [])]
        made = {file for file in new if any(form.fullmatch(file) for form in forms)}
        return sorted({*self._globbed[pattern, self.dots], *made} - ({_FOUND} if made else set()))

    def _deep(self, pattern: str) -> list[str]:
        """Return the files that a pattern with **/ stands for.

        Around the wiki it leaves out the packages of a project: they can be a hundred thousand files.
        """
        front, _, rest = pattern.partition("**/")
        start = shell.plain(_unescaped(front))
        if glob.has_magic(_unescaped(front)):
            return list(itertools.islice(_find_files(pattern), _max_files() + 1))
        real, files = self._real(start.rstrip("/") or "/"), self._files_here()
        inside, form = self._inside(real), shell.deep_pattern(f"**/{rest}", hidden=self.dots)
        others = [f"{start}{file}" for file in _files_below(real, str(self.root)) if form.fullmatch(file)
                  ] if inside is None else []
        somewhere = [*others, *([] if others else [_FOUND])]
        if inside is None and not self._is_around(real):
            return somewhere
        if len(files) > _max_files() * 4:
            return [*files][:_max_files() + 1]
        if inside is None:
            way = f"{os.path.relpath(self.root, real)}/"
            return [*(f"{start}{way}{file}" for file in files if form.fullmatch(f"{way}{file}")), *somewhere]
        front = f"{inside}/" if inside else ""
        return [f"{start}{file[len(front):]}" for file in files if file.startswith(front) and form.fullmatch(
            file[len(front):])] or somewhere

    def _change_folder(self, name: str, args: list[str]) -> None:
        state = self.state
        targets = [word for word in args if not re.fullmatch(r"-[LPe@]+|--", word)]
        if name in {"cd", "chdir"}:
            if len(targets) > 1 and UNKNOWN not in "".join(targets):  # that is an error
                self.state, self.other = _NOWHERE, state
                return
            targets = targets[:1] or ["~"]
        elif "-n" in targets:
            return
        there, certain, pushed = state.now, False, state.pushed
        if name == "popd":
            new = pushed[-1] if pushed else _ANYTHING
            certain, pushed = bool(pushed), pushed[:-1] if pushed else pushed
        elif targets == ["-"]:
            self.prints.append(frozenset(f"{path}\n" for path in state.variables.get("OLDPWD", _ANYTHING)))
            new = state.variables.get("OLDPWD", _ANYTHING)
            certain = "OLDPWD" in state.variables
        elif name == "pushd" and (not targets or re.match(r"[+-]\d", targets[0])):
            new, pushed = _ANYTHING, None
        else:
            real = any(re.match(r"-\w*P", word) for word in args)
            new = frozenset(self._real(path) if real else os.path.normpath(path)
                            for path in self._paths(targets[0] or "."))
            known = frozenset(path for path in new if self._is_folder(path))
            hidden = frozenset(shell.plain(path) for path in self._absolute(targets[0]) if UNKNOWN in path)
            certain = bool(known) and known == new and not hidden and "CDPATH" not in state.variables
            # A folder that is not there is one the command makes, or a mix of two readings that belong to others.
            new = known or frozenset(path for path in new if self._is_folder(os.path.dirname(path))) or new  # noqa: PTH120
            hidden = frozenset(UNKNOWN if "/.." in path.rpartition(UNKNOWN)[2] else path for path in hidden)
            new |= hidden | (_ANYTHING if "CDPATH" in state.variables else frozenset())
        if name == "pushd" and pushed is not None:
            pushed = (*pushed, there)
        after = state.copy()
        after.now, after.pushed = new, pushed
        after.variables |= {"PWD": new, "OLDPWD": there}
        self.state, self.other = after, None if certain else state
        self.doubtful = self.doubtful or not certain

    def _is_folder(self, path: str) -> bool:
        """Return whether a folder is there for certain, when the command comes to it."""
        if UNKNOWN in path:
            return False
        real = self._real(path)
        lost = self._is_lost(real)
        if real in self.state.made:
            return self.state.made[real] > lost
        return not lost and os.path.isdir(real) and os.access(real, os.X_OK)  # noqa: PTH112

    def _is_lost(self, path: str) -> int:
        """Return when the command took a file or folder away, or one around it. 0: it did not."""
        around, found = path, 0
        above = list[str]()
        while around and self.gone:
            above.append(around)
            found = max(found, self.gone.get(around, 0))
            around = around.rpartition("/")[0]
        return max((self.gone[form] for form in self.gone_forms if self.gone[form] > found and any(
            map(_fitting(form).fullmatch, above))), default=found)

    def _make_folders(self, words: Iterable[str], *, above: bool = True) -> None:
        """Note the folders that `mkdir` makes, and whether it can fail. `above`: also those around them."""
        before, sure = self.state.copy(), True
        for word in words:
            paths = [self._real(os.path.normpath(path)) for path in self._paths(word)]
            sure = sure and len(paths) == 1 and not any(UNKNOWN in text for text in self._absolute(word))
            for path in paths:
                self.clock += 1
                around = [path]
                while not self._is_folder(around[-1]) and around[-1] != "/":
                    around.append(os.path.dirname(around[-1]))  # noqa: PTH120
                if len(around) != 2 and not above:  # it is there already, or the folder around it is not
                    sure = False
                    continue
                if len(around) == 1:
                    continue
                there = around.pop()
                if any(new not in self.gone and (os.path.lexists(new) or new in self.state.files) for new in around):
                    sure = False  # there is something else with that name
                    continue
                sure = sure and (
                    there in self.state.made or os.access(there, os.W_OK))
                self.state.made |= dict.fromkeys(around, self.clock)
        self.other = None if sure else before

    def _program(self, words: list[str], *, real: bool) -> Iterator[Decision | None]:  # noqa: C901, PLR0911, PLR0912, PLR0915
        """Judge a program with its arguments."""
        def read(word: str) -> str | None:
            """Return the program in `awk -f file`."""
            text = self._handed() if word in {"-", *_INPUT} else self._script_of([word])
            return None if text is None or UNKNOWN in text else text

        name, args = shell.plain(words[0]).rsplit("/", 1)[-1], words[1:]
        if self._is_launcher(words[0], starts=True):
            self.prints.append(_ANYTHING)
            yield self._launcher([shell.plain(arg) for arg in args])
            return
        if not real and self.state.aliases.get(name):
            value, before, ways = self.state.aliases.pop(name), self.state.copy(), []
            scripts = [" ".join([value, *map(_as_word, args)])]
            if name in {*programs.EFFECTS, *_COPIERS, *_WRITERS, *_WRAPPERS, *_SHELLS, "git", "find", "sed", "awk"}:
                scripts.append(" ".join(map(_as_word, words)))  # not every shell knows aliases
            for script in scripts:
                self.state = self.other = before.copy()
                self._again(script, child=False)
                ways.append((None if self.state is _NOWHERE else self.state, self.other))
            ok, self.other = _join(*(way[0] for way in ways)), _join(*(way[1] for way in ways))
            for state in (ok, self.other):
                if state is not None:
                    state.aliases[name] = value
            self.state = ok or _NOWHERE
            return
        if UNKNOWN in words[0]:
            self.prints.append(_ANYTHING)
            yield Decision(COMPOSED, _RUNS_COMPOSED)
            return
        if self._runs_a_draft(words[0]):
            yield Decision(DENY, "drafts are text; nothing in .work/ is run as a program")
        elif "/" in words[0] and (code := self._script_of(words[:1])) and (kind := _kind(code)):
            yield from self._script(words[0], args, kind)
            return
        elif "/" not in words[0] and name not in _READERS and "PATH" in self._changed() and (
                own := next((path for path in self.state.files if path.endswith(f"/{name}")), None)):
            yield from self._script(shell.quoted(own), args, _kind(_as_script(self.state.files[own])) or "sh")
            return
        elif "/" not in words[0] and (own := self._on_new_path(name)):
            yield from self._script(shell.quoted(own), args, _kind(self._script_of([shell.quoted(own)]) or "") or "sh")
            return
        if name in _WRAPPERS:
            yield from self._wrapped(name, args)
            return
        if name in _SHELLS or name in {"source", "."}:
            yield from self._shell(name, args)
            return
        if name in {"make", "gmake"}:
            yield from self._make(args)
        elif name in _STARTS and (inner := _started(name, args)):
            self._start(name, args, inner)
        elif name in _RUNNERS:
            yield from self._run_code(name, args)
        elif _interpreter(name):
            yield from self._interpreter(name, args)
        elif name == "git":
            yield from self._git(args)
        elif name == "find":
            yield from self._find(args)
        elif name in {"sed", "gsed"}:
            yield from self._effect("sed", args, programs.sed(args, read))
        elif name in {"awk", "gawk", "mawk", "nawk"}:
            yield from self._effect("awk", args, programs.awk(args, read))
        elif name in _READERS:
            if self._must_work(name, [shell.plain(arg) for arg in args], args):
                self.other = None
        elif name == "mktemp" and "TMPDIR" in self._changed():
            yield from self._fill(name, map(shell.quoted, self.variables["TMPDIR"]))
            yield from self._effect(name, args, programs.EFFECTS[name](args))
        elif name in {"lit", "liteparse"} and "LITEPARSE_MODEL_DIR" in self._changed():
            yield from self._fill(name, map(shell.quoted, self.variables["LITEPARSE_MODEL_DIR"]))
            yield from self._effect(name, args, programs.EFFECTS[name](args))
        elif name in programs.EFFECTS:
            yield from self._effect(name, args, programs.EFFECTS[name](args))
            if name == "tee":
                found, files = programs.options(args)
                self._remember(files, self.handed, adds=any(option in {"a", "append"} for option, _ in found))
        elif name in _COPIERS:
            yield from self._copy(name, args)
        elif name == "dd":
            files = [arg.replace(shell.quoted("="), "=")[3:] for arg in args if shell.plain(arg).startswith("of=")]
            yield from self._all(files)
            self._remember(files, None)
        elif name in {"fd", "fdfind"}:
            yield from self._fd(args)
        elif name == "virtualenv":
            yield from self._environment(name, args)
        else:
            yield from self._strict(name, args)
            at = next((at for at, arg in enumerate(args) if self._starts_code(shell.plain(arg), args[at + 1:])), None)
            if at is not None and name not in _ELSEWHERE:
                self._step(args[at:], real=True)
        said = self._said(name, args)
        self.prints.append(said)
        if name == "printf" and args[:1] == ["-v"] and len(args) > 2:
            self._assign(shell.plain(args[1]), frozenset({_printf([shell.plain(arg) for arg in args[2:]])}))

    def _starts_code(self, word: str, args: Sequence[str]) -> bool:
        """Return whether an argument is a program that gets code here, as in `watch python3 job.py`."""
        name = word.rsplit("/", 1)[-1]
        if not args or not (_interpreter(name) or name in _SHELLS or name in _RUNNERS):
            return False
        code = "-[a-zA-Z]*[cs]|-" if name in _SHELLS else "-[a-zA-Z]*[cemprE]|-|--(?:eval|print)(?:=.*)?"
        file = next((arg for arg in args if not arg.startswith("-")), "")
        return bool(re.fullmatch(code, args[0], re.DOTALL)) or (bool(file) and self._script_of([file]) is not None)

    def _start(self, name: str, args: Sequence[str], inner: list[str]) -> None:
        """Judge the program that another one starts, as if it stood alone."""
        self.unsure = True
        state = self.state
        self.state = state.copy()
        front = list(map(shell.plain, args[:len(args) - len(inner)]))
        for at, arg in enumerate(front):
            option, is_there, value = arg.partition("=")
            if (option in _IN_FOLDER or (option == "-C" and name != "uv")) and (is_there or front[at + 1:]):
                word = shell.quoted(value) if is_there else args[at + 1]
                self.now = frozenset(shell.plain(path) for path in self._absolute(word))
                self.variables["PWD"] = self.now
        if name in {"uv", "uvx", "pipx"} and shell.plain(inner[0]) == "llm-wiki":
            self._say([self._launcher([shell.plain(arg) for arg in inner[1:]])])
        else:
            self._step(inner, real=True)
        self._share(state, self.state)
        self.state = self.other = state

    def _run_code(self, name: str, args: Sequence[str]) -> Iterator[Decision | None]:
        """Judge a program that runs code, such as `tsx job.ts` or `coverage run job.py`."""
        language, word, takes = _RUNNERS[name]
        rest = list(args)
        if word and shell.plain("".join(rest[:1])) != word:
            yield from self._strict(name, args)
            return
        rest = rest[1:] if word or rest[:1] == ["watch"] else rest
        while rest and (option := shell.plain(rest[0])).startswith("-") and option != "-":
            if option not in takes.split() and re.fullmatch(r"-[cemp]|--(?:eval|print)", option):
                break
            if option in {"-o", "--output", "--outfile", "--output_file", "--data-file"}:
                yield from self._all(rest[1:2])
            rest = rest[2 if option in takes.split() else 1:]
        if rest or self.handed is not None:
            yield from self._interpreter(language, rest)

    def _on_new_path(self, name: str) -> str | None:
        """Return the script of that name in a folder that the command has put into PATH."""
        old = self.given.get("PATH", _NOTHING)
        folders = [folder for value in self.variables.get("PATH", old) - old for folder in value.split(":")
                   if folder not in "".join(old).split(":") and UNKNOWN not in folder]
        return next((path for folder in folders for here in self.now if UNKNOWN not in here
                     for path in [os.path.normpath(f"{'' if folder[:1] == '/' else here}/{folder}/{name}")]
                     if self._script_of([shell.quoted(path)])), None)

    def _must_work(self, name: str, plain: Sequence[str], args: Sequence[str]) -> bool:
        """Return whether a program that reads cannot fail."""
        if UNKNOWN in "".join(args):  # a calculation can fail, and then nothing runs
            return False
        if name in {"echo", "pwd"}:
            return name == "echo" or not plain
        if name == "printf":
            return bool(plain) and not plain[0].startswith("-") and not re.search(r"%(?!s|%)", plain[0])
        files = [arg for arg, text in zip(args, plain, strict=True) if not re.fullmatch(
            _HARDLY_FAIL.get(name, "(?!)"), text)]
        if name not in _HARDLY_FAIL or (files and self.wrote):
            return False
        return all(os.path.isfile(path) and os.access(path, os.R_OK) for word in files  # noqa: PTH113
                   for path in [*self._paths(word), *([""] if word.startswith("-") else [])])

    def _changed(self) -> set[str]:
        """Return the variables that the command itself sets."""
        return {name for name, values in self.variables.items() if self.given.get(name) != values}

    def _handed(self) -> str:
        """Return what a command gets on its standard input, for reading it as a script."""
        return UNKNOWN if self.handed is None else _as_script(self.handed)

    def _effect(  # noqa: C901 - one step per thing it can do
        self, name: str, args: Sequence[str], effect: programs.Effect,
    ) -> Iterator[Decision | None]:
        yield from self._all(effect.writes)
        yield from self._above(name, effect.writes)
        yield from self._fill(name, effect.fills)
        if name == "mkdir":
            self._make_folders(effect.writes, above=any(re.match(r"-\w*p|--p", shell.plain(arg)) for arg in args))
        elif name in {"rmdir", "rm"} or (name == "chmod" and not any(re.fullmatch(
                r"[ugoa]*\+\w+|[0-7]*[1357][0-7]{2}", shell.plain(arg)) for arg in args)):
            self._take_away(effect.writes, gone=name != "chmod")
            self.careful = self.careful or name == "chmod"  # perhaps nobody may write to a file any more
        elif name == "tar" and any(arg.startswith("--remove-files") for arg in args):
            self._take_away(arg for arg in args if not arg.startswith("-"))
        elif name == "touch":
            self._remember(effect.writes, "", adds=True)
        if name not in {"chmod", "chown", "chgrp", "touch", "tee", "mkdir", "rmdir", "rm"}:
            self._remember(effect.writes, None)
        if name in {"split", "csplit"}:
            self._remember([f"{file}{UNKNOWN}" for file in effect.writes], None)
        self._keep_below(effect.fills)
        for script in effect.runs:
            self._again(script)
        if effect.runs_input:
            self._in_ways(UNKNOWN if self.handed is None else self.handed, self._again)
        if effect.asks and self.near:
            yield Decision(ASK, f"`{name}` can change files in the wiki here, and the command does not say which")
        if effect.unsure:
            yield from self._strict(name, args, known=False)

    def _take_away(self, words: Iterable[str], *, gone: bool = True, sure: bool = True) -> None:
        """Note that files and folders are gone, or if not `gone`, that nobody can be sure to get into them.

        A file only counts as gone for sure if it is named itself. Others keep their text as one of their forms.
        """
        self.clock += 1
        words = list(words)
        paths = [[self._real(os.path.normpath(path)) for path in self._paths(word)] for word in words]
        self.gone |= {path: self.clock for found in paths for path in found}
        forms = [path for path in self._targets(words) if UNKNOWN in path]
        self.gone |= dict.fromkeys(forms, self.clock)
        self.gone_forms = list(dict.fromkeys([*self.gone_forms, *forms]))
        if not gone:
            return
        for state in {id(state): state for state in (self.state, self.other) if state not in (None, _NOWHERE)}.values():
            for file in [file for file in state.files if self._is_lost(file) == self.clock] if state else []:
                if sure and [file] in paths:
                    del state.files[file]
                else:
                    self._perhaps_empty(state, file)

    @staticmethod
    def _perhaps_empty(state: _State, file: str) -> None:
        """Note that a file may be gone, and who adds to it begins with nothing. `find` and `rm` can also leave it."""
        state.files[file] += "" if state.files[file].endswith(_OR) else _OR

    def _is_launcher(self, word: str, *, starts: bool = False) -> bool:
        """Return whether a word means the wiki's own tool. `starts`: it is the name of a program to start."""
        path = shell.plain(word)
        if UNKNOWN in path or not path:
            return False
        folders = [folder for folder in self.now if UNKNOWN not in folder]
        return (starts and path == "llm-wiki") or (path.rsplit("/", 1)[-1] == "llm-wiki" and not any(
            Path(folder, os.path.expanduser(path)).is_dir() for folder in folders)) or any(  # noqa: PTH111
            Path(_followed(os.path.join(folder, path))) == self.launcher for folder in folders)  # noqa: PTH118

    def _runs_a_draft(self, word: str) -> bool:
        return "/" in word and any(_STAGING.fullmatch(self._inside(path) or "") for path in self._paths(word))

    def _is_open_file(self, word: str) -> bool:
        """Return whether a word is just the name of a file that may be written."""
        paths = [path for path in self._paths(word) if os.path.lexists(path)]
        return bool(paths) and not any(map(self.place, paths))

    def _launcher(self, args: list[str]) -> Decision | None:
        """Let a person decide about the commands that stand for a decision of theirs."""
        self.mine = True
        shown = " ".join(args).replace(UNKNOWN, "…")
        names = [arg for arg in args if not arg.startswith("-")]
        if {"-h", "--help"} & set(args) and "--" not in args and not any(UNKNOWN in arg for arg in args):
            return None  # it says what it can do, and does nothing
        if self.project and names[:1] and names[0] not in _FROM_OUTSIDE and UNKNOWN not in names[0]:
            return Decision(DENY, f"`llm-wiki {names[0]}` works on the wiki, and that needs a session of its own. A "
                                  f"person starts Claude in {self.root}. Do not look for a way around this")
        # These steps leave nothing to a person.
        harmless = names[:1] in (["status"], ["history"], ["locks"], ["doctor"]) or (
            names[:1] == ["op"] and names[1:2] and names[1] in {
            "validate", "verify", "stage", "figure", "drop", "begin", "decline"}) or (
            names[:1] == ["lint"] and names[1:2] and names[1] in {"begin", "detect", "finish"}) or (
            names[:2] == ["batch", "status"]) or names[:1] == ["ask"]
        if any(UNKNOWN in arg for arg in args) and not harmless:
            return Decision(ASK, f"{_UNREADABLE}: `{shown}`. Write it out")
        yours = (any(arg.split("=")[0] in _ASK_OPTIONS for arg in args) or (names[:1] and names[0] in _ASK_COMMANDS)
                 or (names[:1] == ["add"] and "--different" in args) or (names[:1] == ["op"] and "abandon" in names))
        items = self._items(args) if names[:2] == ["lint", "apply"] else ""
        return Decision(ASK, f"{_YOURS_TO_SAY} {shown}` records a decision that only a person can make{items}"
                        ) if yours else None

    def _items(self, args: list[str]) -> str:
        """Return the items of a lint pass that a command names, so that nobody says yes to a bare number."""
        from llm_wiki.lint import findings  # noqa: PLC0415 - no other command needs it, and the hook has to be quick

        words = [word for arg in args for word in (arg.split("=", 1) if arg.startswith("--") else [arg])]
        try:
            found = findings.load(self.vault, words[words.index("--op") + 1]).findings
        except (WikiError, OSError, ValueError, IndexError):
            return ""  # the command will say what is wrong
        numbers = {int(word) for word in words if word.isdecimal() and len(word) < 1000}
        named = [finding for finding in found if finding.number in numbers]
        return "".join(f"\n[{finding.number}] {finding.about.title}: {log.one_line(finding.text)[:300]}"
                       for finding in named[:_SHOWN_ITEMS]) + (
            f"\n… and {len(named) - _SHOWN_ITEMS} more" if len(named) > _SHOWN_ITEMS else "")
