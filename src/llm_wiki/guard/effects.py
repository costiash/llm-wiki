"""Shell builtins, variable/array mutation, functions, and sourced scripts."""

from __future__ import annotations

import contextlib
import glob
import itertools
import os
import re
import time
from collections.abc import Iterable, Iterator, Sequence

from llm_wiki import code, programs, shell
from llm_wiki.guard.helpers import (
    _as_path,
    _cut,
    _fields,
    _is_vague,
    _like,
    _many,
    _parts,
    _slice,
    _told,
    _values_from,
    _whole_text,
)
from llm_wiki.guard.model import (
    _ANY_WORDS,
    _ANYTHING,
    _NOTHING,
    _NOWHERE,
    _OR,
    _RUNS_COMPOSED,
    _SPLITS,
    _TOO_LONG,
    ASK,
    COMPOSED,
    DENY,
    Decision,
    _All,
    _as_list,
    _as_script,
    _bounded,
    _few,
    _Function,
    _join,
    _JudgeBase,
    _State,
    _TooMuchError,
    _Way,
)
from llm_wiki.guard.tables import (
    _ALIKE,
    _ASSIGN,
    _CHANGES_STATE,
    _FAR,
    _INSTALLED,
    _INSTALLED_SECONDS,
    _MANY,
    _MANY_TEXTS,
    _MAX_STEPS,
    _MAX_VALUES,
    _NAME,
    _NO_SEARCH,
    _SEARCHES,
    _THEIR_SECONDS,
)
from llm_wiki.shell import UNKNOWN, Command


class _EffectsMixin(_JudgeBase):
    def _builtin(self, name: str, args: list[str]) -> None:  # noqa: C901, PLR0912, PLR0915 - one branch per command
        state, plain = self.state, [shell.plain(arg) for arg in args]
        if name in {"cd", "chdir", "pushd", "popd"}:
            self._change_folder(name, args)
        elif name in {"export", "declare", "typeset", "local", "readonly"}:
            self._declare(name, args)
        elif name in {"true", ":", "false"}:
            self.other = None
            if name == "false":
                self.state, self.other = _NOWHERE, state
        elif name in {"exit", "return", "break", "continue"}:
            self._leave(name, plain)
        elif name == "shift":
            count = int(plain[0]) if plain and plain[0].isdigit() else 0 if plain else 1
            ways = state.lists.get("@", (_ANY_WORDS,))
            sure = count and not self.loops
            self._set_args(state, [way[number:] for way in ways for number in (
                [count] if sure and not _is_vague(way[:count]) else range(len(way) + 1))])
        elif name == "set":
            if any(re.match(r"-\w*P", word) for word in plain) or "physical" in plain:
                raise shell.UnreadableError("it changes what `cd ..` means")
            if any(re.match(r"-\w*a", word) for word in plain) or "allexport" in plain:
                self.exported = _All()
            self._set_options(args, plain)
        elif name == "read":
            self._read(args)
        elif name in {"mapfile", "readarray"}:
            self._read_lines(args)
        elif name == "getopts":
            for variable in (*plain[1:2], "OPTARG", "OPTIND"):
                state.variables[variable] = _bounded(_ANYTHING | state.variables.get("@", frozenset()))
        elif name == "unset":
            for variable in plain:
                name, bracket, index = variable.partition("[")
                if bracket and name in state.lists:
                    self._take_out(name, index[:-1])
                    continue
                self._empty(name)
                state.functions.pop(name, None)
        elif name == "let":
            for word in plain:
                state.variables[re.split(r"\W", word)[0]] = _ANYTHING
            self.other = state.copy()
        elif name == "alias":
            for alias, _, value in (word.partition("=") for word in plain):
                state.aliases[alias] = value
                self._again(value, strange=True)
        elif name == "eval":
            self._again(" ".join(plain), child=False)
        elif name == "trap":
            words = [word for word in plain if word != "--"]
            if words and not words[0].startswith("-") and len(words) > 1:
                self.traps.append(words[0])
                if set(words[1:]) - {"EXIT", "0"}:  # it runs somewhere in between, and can leave the folder
                    before = state.copy()
                    self._again(words[0], child=False)
                    self.state = _join(before, None if self.state is _NOWHERE else self.state) or state
                    self.other = None
        elif name == "hash" and any(word != "-r" for word in plain):
            self._say([Decision(DENY, "this changes which program a name stands for")])
        elif name == "shopt" and "dotglob" in plain:
            self.dots = self.dots or "-s" in plain
        elif name == "shopt" and "nocaseglob" in plain:
            raise shell.UnreadableError("it changes what patterns such as *.md stand for")
        elif name == "shopt" and "lastpipe" in plain:
            raise shell.UnreadableError("it changes in which shell the end of a pipe runs")

    def _leave(self, name: str, args: list[str]) -> None:
        state = self.state
        if name == "exit":
            self.ends.append(state)
        elif name == "return":
            if not self.returns:
                return
            self.returns[-1].append(state)
        else:
            if not self.loops:
                return
            count = int(args[0]) if args and args[0].isdigit() else 1
            loop = self.loops[-min(max(count, 1), len(self.loops))]
            (loop.breaks if name == "break" else loop.continues).append(state)
        self.state, self.other = _NOWHERE, None

    def _set_options(self, args: list[str], plain: list[str]) -> None:
        state, rest = self.state, list(args)
        for number, word in enumerate(plain):
            if word in {"-", "--"} or not re.match(r"[-+]\w", word):
                self._set_args(state, [args[number + (word in {"-", "--"}):]])
                break
            if word in {"-o", "+o"} or re.fullmatch(r"[-+]\w*o", word):
                self.careful = self.careful or plain[number + 1:number + 2] == ["noclobber"]
                if plain[number + 1:number + 2] == ["errexit"]:
                    state.strict = word[0] == "-"
                rest = args[number + 2:]
                if "e" in word:
                    state.strict = word[0] == "-"
                self.careful = self.careful or (word[0] == "-" and "C" in word)
                self._set_options(rest, [shell.plain(arg) for arg in rest])
                break
            if "e" in word:
                state.strict = word[0] == "-"
            self.careful = self.careful or (word[0] == "-" and "C" in word)

    def _declare(self, name: str, args: list[str]) -> None:  # noqa: C901 - one step per option
        options = "".join(shell.plain(arg)[1:] for arg in args if re.match(r"-\w", arg))
        if "n" in options and name != "export":
            raise shell.UnreadableError("it gives a variable a second name")
        odd = "".join(letter for letter in options if letter in "lui") if name != "export" else ""
        fine = name != "local" or bool(self.locals)
        for arg in args:
            match = re.fullmatch("([A-Za-z_]\\w*)(\\+?[=\U000f003d](.*))?", arg, re.DOTALL)
            if match is None:
                fine = fine and arg.startswith("-") and UNKNOWN not in arg
                if UNKNOWN in re.split("[=\U000f003d]", arg)[0]:  # any variable can get a new value
                    for variable in self._changed():
                        self.variables[variable] = _bounded(self.variables[variable] | _ANYTHING)
                continue
            fine = fine and "r" not in self.odd.get(match[1], "")
            if odd:
                self.odd[match[1]] = odd
            if name == "export" or "x" in options:
                self.exported.add(match[1])
                self._starts_more([match[1]])
            if self.locals and name in {"local", "declare", "typeset"} and "g" not in options and (
                    match[1] not in self.locals[-1]):
                self._keep_local(match[1])
                if match[2] is not None or "a" in options or "A" in options:
                    self.state.lists.pop(match[1], None)
            if match[2] is not None:
                self._assign(match[1], self._homes_of(match[3]), add=match[2][0] == "+")
            elif self.locals and name in {"local", "declare", "typeset"} and match[1] not in self.state.lists:
                self._empty(match[1])
            if name == "readonly" or "r" in options:
                self.odd[match[1]] = self.odd.get(match[1], "") + "r"
        self.other = None if fine else self.other

    def _keep_local(self, name: str) -> None:
        """Remember what a variable was before a function made one of its own with that name."""
        if self.locals:
            self.locals[-1].setdefault(name, (self.variables.get(name), self.state.lists.get(name)))

    def _read_lines(self, args: list[str]) -> None:
        """Follow `mapfile`."""
        found, names = programs.options(args, "dnOsuCc")
        given = {option: shell.plain(value) for option, value in found}
        texts = [_cut(text, given.get("d", "\n")[:1]) for text in _whole_text(self.handed or UNKNOWN)]
        skips, count = given.get("s", "0"), given.get("n", "0")
        if "O" in given or not (skips + count).isdigit():
            texts = [[UNKNOWN]]
        else:
            texts = [lines[int(skips):int(skips) + int(count) if int(count) else None] for lines in texts]
        self._store_list(shell.plain((names or ["MAPFILE"])[-1]), [
            [_many(line) for line in lines] if len(lines) <= _MAX_VALUES else _ANY_WORDS for lines in texts])

    def _read(self, args: list[str]) -> None:
        found, names = programs.options(args, "adinNptu")
        ends = next((shell.plain(value) for option, value in found if option == "d"), "\n")[:1]
        lines = list[str]()
        for text in _whole_text(UNKNOWN if self.handed is None else self.handed):
            # Without a sign it reads up to the end, or cuts where `-print0` and the like cut.
            lines += [*_cut(text, ends), *([text] if ends in {"", UNKNOWN} and shell.ZERO not in text else [])]
        lines = list(dict.fromkeys(lines)) or [""]
        cut = any(option in {"n", "N"} for option, _ in found)  # it stops after so many letters
        lines = lines if len(lines) <= _MAX_VALUES and not cut else [UNKNOWN]
        ways = [(line, splits) for line in lines for splits in self.variables.get("IFS", _NOTHING)]
        for name in [shell.plain(value) for option, value in found if option == "a"]:
            self._store_list(name, [[_many(word) for word in _fields(line, splits)] for line, splits in ways])
        for number, name in enumerate(map(shell.plain, names or ["REPLY"])):
            values = set()
            for line, splits in ways:
                parts = _fields(line, splits, max(1, len(names)))
                values.add(UNKNOWN if any(UNKNOWN in part for part in parts[:number]) else
                           parts[number] if number < len(parts) else "")
            self._assign(name, frozenset(values or {""}))

    def _assign(self, name: str, values: frozenset[str], *, index: str = "", add: bool = False) -> None:
        for value in itertools.islice(values, _ALIKE * 20):
            self._note(shell.quoted(value))
        name, bracket, inside = name.partition("[")
        index = index or bracket + inside
        old, odd = self.variables.get(name), self.odd.get(name, "")
        if odd:
            values = _ANYTHING if "i" in odd else values | {form for value in values for form in (
                value.lower(), value.upper()) if odd.strip("r")} | ((old or _ANYTHING) if "r" in odd else frozenset())
        if self.theirs is None:
            self.ours.add(name)
        else:
            self.ours.discard(name)
        if not index and not add and name in self.state.lists:  # only the first of the array changes
            self._store_list(name, [(shell.quoted(value), *way[0 if _is_vague(way[:1]) else 1:])
                                    for way in self.state.lists[name] for value in values])
            return
        if index:
            self._put_in_list(name, values, index.strip("[]"), add=add)
            return
        if add and name in self.state.lists:
            self._store_list(name, [self._longer(way, [shell.quoted(value)])
                                    for way in self.state.lists.get(name, ((),)) for value in values])
            return
        if add:
            values = frozenset(before + value for before in old or _NOTHING for value in values)
        self.variables[name] = _bounded(values)
        self.variables.pop(f"{name}*", None)
        if name == "IFS":
            self._stars(self.state)

    def _put_in_list(self, name: str, values: frozenset[str], index: str, *, add: bool) -> None:
        """Follow `name[2]=x`."""
        ways = list[Sequence[str]]()
        for way in self.state.lists.get(name) or _as_list(self.state, name):
            sure = re.fullmatch(r"-?\d+", index) and not add and not _is_vague(way) and int(index) < _MAX_VALUES
            at = int(index) % max(len(way), 1) if sure and index[0] == "-" else int(index) if sure else 0
            holes = [shell.Many("")] * (at - len(way))
            ways += [[*way[:at], *holes, shell.quoted(value), *way[at + 1:]] if sure else
                     [*map(shell.Many, way), shell.Many(shell.quoted(value))] if value not in map(shell.plain, way) else
                     [*map(shell.Many, way)] for value in values]
        self._store_list(name, ways)

    @staticmethod
    def _stars(state: _State, names: Iterable[str] | None = None) -> None:
        """Set what "$*" and "${name[*]}" stand for: all the words in one, with the first sign of IFS between them."""
        signs = {value[:1] for value in state.variables.get("IFS", frozenset({" "}))}
        for name in list(state.lists) if names is None else names:
            ways = [list(map(shell.plain, _slice(way, ""))) for way in state.lists[name]]
            state.variables["*" if name == "@" else f"{name}*"] = _bounded(frozenset(
                sign.join(way) for way in ways for sign in signs)) or _NOTHING

    def _assign_list(self, name: str, words: Sequence[str], *, add: bool) -> None:
        numbered = re.compile(r"\[[^][]*\]\+?=")  # ([5]=x [1]=y), and then they are in another order
        mixed = any(map(numbered.match, words))
        words = [numbered.sub("", word, count=1) for word in words]
        ways = [[text for word in way for text in self._matched(word)] for way in self._sequences(words)]
        ways = [list(map(shell.Many, way)) for way in ways] if mixed else ways
        for word in {word for way in ways for word in way}:
            self._note(word)
        if add:
            state = self.state
            old = [*(state.lists.get(name) or _as_list(state, name))]
            if name not in state.lists and state.variables.get(name) == _NOTHING:  # it can have been taken away
                old.append(())
            ways = [self._longer(before, way) for before in old for way in ways]
        self._store_list(name, ways)

    def _longer(self, before: Sequence[str], words: Sequence[str]) -> list[str]:
        """Return an array with more words. In a loop, one that is there already can be there several times."""
        found = list(before)
        for word in words:
            if self.loops and word in found:
                found[found.index(word)] = shell.Many(word)
            else:
                found.append(word)
        return found

    def _empty(self, name: str) -> None:
        """Take a variable away. Without IFS, a shell cuts at spaces and at the ends of lines."""
        self.variables[name] = _SPLITS if name == "IFS" else _NOTHING
        self.variables[f"{name}*"] = _NOTHING
        self.state.lists.pop(name, None)
        if name == "IFS":
            self._stars(self.state)

    def _take_out(self, name: str, index: str) -> None:
        """Follow `unset name[1]`. The others keep their numbers, so something without a value stays in its place."""
        ways = list[tuple[str, ...]]()
        for way in self.state.lists[name]:
            sure = re.fullmatch(r"-?\d+", index) and not _is_vague(way) and way
            for at in [int(index) % len(way) if index[0] == "-" else int(index)] if sure else range(len(way) + 1):
                ways.append((*way[:at], *([shell.Many("")] if at < len(way) else []), *way[at + 1:]))
        self._store_list(name, ways)

    def _store_list(self, name: str, ways: Iterable[Sequence[str]]) -> None:
        self.state.lists[name] = _few(ways) or ((),)
        self._stars(self.state, [name])
        if self.theirs is None:
            self.ours.add(name)
        self.variables[name] = _bounded(frozenset(
            shell.plain(word) for way in self.state.lists[name] for word in way)) or _NOTHING

    def _set_args(self, state: _State, ways: Iterable[Sequence[str]], name: str | None = None) -> None:
        """Set $1, $2 and so on."""
        found = _few([text for word in way for text in self._matched(word)] for way in ways)
        state.lists["@"] = found
        state.variables["@"] = _bounded(frozenset(shell.plain(word) for way in found for word in way)) or _NOTHING
        self._stars(state, ["@"])
        for number in range(1, 10):  # $10 is $1 with a 0 behind it
            values = set()
            for way in found:
                values.add(shell.plain(way[number - 1]) if len(way) >= number else "")
                if _is_vague(way[:number]):  # one that stands for several, or for none
                    values |= {UNKNOWN, *map(shell.plain, way)}
            state.variables[str(number)] = _bounded(frozenset(values))
        if name is not None:
            state.variables["0"] = state.variables["BASH_SOURCE"] = frozenset({name})

    def _matched(self, word: str) -> list[str]:
        """Return the words that a word with a pattern becomes."""
        if not glob.has_magic(word):
            return [word if text == word else _like(word, shell.quoted(shell.plain(text)))
                    for text in self._homes(word)]
        return [*([shell.Many(word)] if UNKNOWN in word else []), *map(_many, self._matches(word))]

    def _key(self, state: _State) -> object:
        """Return what tells whether a state is new. That a folder is gone since it was made counts as well."""
        return state.key(), frozenset((path, state.made.get(path, 0) > when) for path, when in self.gone.items())

    def _call(self, name: str, ways: list[list[str]]) -> None:  # noqa: C901, PLR0912, PLR0915 - it is one path
        """Follow a function with the arguments of a call."""
        state, found = self.state, list[_Way]()
        for word in {word for way in ways for word in way[:_MANY]}:
            self._note(word)
        before_all, all_said = self.prints, frozenset[str]()
        for function in state.functions[name]:
            self.prints = []
            if function is None:  # it is not defined in every case, and then this is the program of that name
                for way in ways:
                    self.state = self.other = state.copy()
                    self.prints = []
                    self._step([shell.quoted(name), *way], real=True)
                    all_said |= _values_from(self.prints)
                    found.append(self._after())
                continue
            self.called.add(id(function))
            inside = state.copy()
            ways_here: list[list[str]] = ways
            if name in self.calls:
                if self.calls[name]:
                    after = self._after_many_calls(function, state)
                    found.append((after, after))
                    all_said |= _ANYTHING
                    continue
                ways_here = [list(_ANY_WORDS)]
            self._set_args(inside, ways_here)
            key = (id(function), self._key(inside), self.at if function.makes else (), self.handed,
                   tuple(self.calls.items()), bool(self.lenient))
            if key not in self.memory:
                kept, errors, before = self.calls, self.errors, (self.returns, self.locals, self.loops)
                self.calls, self.errors = {**kept, name: ways_here is not ways}, []
                self.returns, self.locals, self.loops = [[]], [{}], []
                ok: _State | None = state
                fail: _State | None = state
                try:
                    given = [] if self.theirs else [word for way in ways for word in way]
                    with self._in_theirs(function.theirs, function.text, given):
                        ok, fail = self._run(function.body, inside)
                        ok, fail = _join(ok, *self.returns[0]), _join(fail, *self.returns[0])
                        for after in {id(way): way for way in (ok, fail) if way is not None}.values():
                            for local, (old, old_list) in self.locals[0].items():
                                after.variables.pop(local, None)
                                after.variables.pop(f"{local}*", None)
                                after.lists.pop(local, None)
                                if old is not None:
                                    after.variables[local] = old
                                if old_list is not None:
                                    after.lists[local] = old_list
                            if self.locals[0]:
                                self._stars(after)
                    self.memory[key] = (ok and ok.copy(), fail and fail.copy()), self.prints, self.errors
                finally:
                    self.calls, self.errors = kept, errors
                    self.returns, self.locals, self.loops = before
            after_it, said, aside = self.memory[key]
            all_said |= _values_from(said)
            self.errors += aside
            found.append((self._with_args_of(state, after_it[0]), self._with_args_of(state, after_it[1])))
        self.prints = [*before_all, _bounded(all_said) or _NOTHING]
        self.state = _join(*(ok for ok, _ in found)) or _NOWHERE
        self.other = _join(*(fail for _, fail in found))

    @staticmethod
    def _after_many_calls(function: _Function, state: _State) -> _State:
        """Return a state for a function that calls itself again and again: what it changes can be anything."""
        after = state.copy()
        own: set[str] = set()
        for command in shell.commands(function.body):
            words = command.words or []
            name = "".join(words[:1])
            if name in {"local", "declare", "typeset"}:
                own |= {re.split(r"\W", word)[0] for word in words[1:]}
            if name in _CHANGES_STATE or UNKNOWN in name or "\1" in name or "\3" in name:
                after.now = _ANYTHING
            for word in words:
                if (match := _ASSIGN.match(word)) and match[1] not in own:
                    after.variables[match[1]] = _bounded(after.variables.get(match[1], _ANYTHING) | _ANYTHING)
        return after

    @staticmethod
    def _with_args_of(caller: _State, state: _State | None) -> _State | None:
        """Give a state the arguments back that it had before a call."""
        if state is None:
            return None
        state = state.copy()
        for name in (*map(str, range(10)), "@", "*", "BASH_SOURCE"):
            state.variables.pop(name, None)
            if name in caller.variables:
                state.variables[name] = caller.variables[name]
        state.lists.pop("@", None)
        if "@" in caller.lists:
            state.lists["@"] = caller.lists["@"]
        return state

    @contextlib.contextmanager
    def _in_theirs(self, path: str | None, text: str, args: Iterable[str] = ()) -> Iterator[None]:
        """Read a script that was there before.

        What nobody can tell about it only counts if it names the wiki, if it looks for files and the wiki is where it
        looks, or if it is the command that gives it a name nobody knows. A program that is installed for all to use
        may look for files.
        """
        if path is None:
            yield
            return
        mark, named, limit, late, theirs = len(self.found), self.named, self.limit, self.late, self.theirs
        told, start = _told(text), time.process_time()
        reals = list(self._paths(_as_path(path)))
        here = any(self._inside(real) is not None for real in reals) or any(
            UNKNOWN in folder or self._inside(folder) is not None or self._is_around(folder) for folder in self.now)
        installed = any(_INSTALLED.match(real.replace(f"{os.path.expanduser('~')}/", "~/", 1)) for real in reals)  # noqa: PTH111
        names = bool(_NAME.search(told)) or str(self.root) in told or UNKNOWN in "".join(args) or bool(
            re.search(rf"(?<![\w.-]){re.escape(self.root.name)}(?=[/\"'`\s;&|)]|$)", told))
        self.mine = self.mine or (self.project and self._may_touch(told))
        looks = (
            here and (bool(_SEARCHES.search(_NO_SEARCH.sub(" ", told))) or code.searches(told)) and not installed)
        if theirs is None and not names:  # what the command gives it
            gets = [*map(shell.plain, args), *self.prefix, *_as_script(self.handed or "").split(), *(
                value for name in self.ours for value in self.variables.get(name, ())
                if re.search(rf"\b{re.escape(name)}\b", told))]
            names = UNKNOWN in "".join(gets) or any(map(self._leads_here, gets[:_FAR * 2]))
        self.named, self.theirs = False, (path, text)
        self.limit = min(limit, self.steps + _MAX_STEPS // 4)
        self.late = min(late, start + max((_INSTALLED_SECONDS if installed else _THEIR_SECONDS) - self.spent, 0.05))
        try:
            yield
        except (_TooMuchError, RecursionError):
            if self.steps > limit or time.process_time() > late:
                raise
            self.found.append(Decision(COMPOSED, _TOO_LONG))
        finally:
            self.named, self.limit, self.late, self.theirs = named, limit, late, theirs
            if theirs is None:
                self.spent += time.process_time() - start
        found = self.found[mark:]
        del self.found[mark:]
        shown = path.replace(UNKNOWN, "…")
        for decision in found:
            reason = decision.reason if decision.reason.startswith("in `") else f"in `{shown}`: {decision.reason}"
            # That it runs something nobody knows says nothing about the files it looks for.
            if decision.kind in {DENY, ASK} or names or (looks and _RUNS_COMPOSED not in reason):
                self.found.append(Decision(decision.kind if decision.kind == DENY else ASK, reason))

    def _leads_here(self, text: str) -> bool:
        """Return whether a text names something that is there, and that is in the wiki or around it."""
        return any(os.path.lexists(path) and (self._inside(path) is not None or self._is_around(path))
                   for part in _parts(shell.quoted(text)) for path in self._paths(_as_path(shell.plain(part))))

    def _input(self, tree: Command) -> str:
        """Return the text that is handed to a command on its standard input, as far as that is known."""
        if tree.stdin is not None:
            texts = sorted(self._values(tree.stdin))
            return _OR.join(texts) if len(texts) <= _MANY_TEXTS else UNKNOWN
        text = self._text_of(list(self._each(tree.reads)))
        return UNKNOWN if text is None else text

    def _values(self, word: str) -> frozenset[str]:
        """Return what a word can be that is not cut at spaces."""
        around = shell.around_list(word)
        if around and (name := (shell.list_part(around[1]) or ("",))[0]) in self.state.lists:  # one text of them all
            signs = self._signs() if "[*]" in around[1] else {" "}
            return _bounded(frozenset(
                value for way in self.state.lists[name] for sign in signs for value in self._values(
                    around[0] + shell.quoted(sign).join(_slice(way, around[1])) + around[2])))
        return frozenset(text for words in self._expanded(word) for part in words or [""]
                         for text in self._homes_of(part))

    def _expanded(self, word: str) -> list[list[str]]:
        """Return what a word can turn into, also with a part of a list in it that stands in one word."""
        more = {}
        for match in shell.ONE_TEXT.finditer(word):
            ways = self.state.lists.get(match[2] or "@")
            more[match[1]] = _ANYTHING if ways is None else _bounded(frozenset(
                sign.join(map(shell.plain, _slice(way, f"\3{match[2] or '@'}[@]{match[3]}\2")))
                for way in ways for sign in self._signs()))
        return shell.expand(word, {**self.variables, **more} if more else self.variables)

    def _signs(self) -> set[str]:
        """Return what can stand between the words of "$*"."""
        return {value[:1] for value in self.variables.get("IFS", frozenset({" "}))}

    def _homes_of(self, word: str) -> frozenset[str]:
        return frozenset(shell.plain(text) for text in self._homes(word))
