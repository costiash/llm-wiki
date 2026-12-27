"""Command dispatch, control-flow evaluation, and shell state joining."""

from __future__ import annotations

import functools
import glob
import re
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import replace

from llm_wiki import shell
from llm_wiki.guard.helpers import _forms, _in_time, _text_from, _turned, _values_from, _whole_text
from llm_wiki.guard.model import (
    _ANY_WORDS,
    _ANYTHING,
    _NOTHING,
    _NOWHERE,
    _PIPES,
    ASK,
    COMPOSED,
    DENY,
    MAYBE,
    WEAK,
    Decision,
    _bounded,
    _Function,
    _join,
    _JudgeBase,
    _Loop,
    _Piece,
    _State,
    _strictest,
    _TimeUpError,
    _TooMuchError,
    _Way,
)
from llm_wiki.guard.tables import (
    _ALIKE,
    _ASSIGN,
    _BUILTINS,
    _DECLARERS,
    _MANY,
    _MAX_ROUNDS,
    _NAME,
    _NOBODY_KNOWS,
    _RAW_IS_CLOSED,
    _STARTERS,
)
from llm_wiki.shell import UNKNOWN, Command


class _CommandsMixin(_JudgeBase):
    def command(self, text: str) -> Decision | None:
        try:
            with _in_time():
                tree, unclear = shell.parse(text)
                self.named = any(_NAME.search(part) for part in unclear)
                state = self.state
                self._whole(tree, state)
                for name, functions in list(state.functions.items()):  # called in a way nobody sees, perhaps
                    for function in functions:
                        if function and id(function) not in self.called and function.theirs is None:
                            self.state = state.copy()
                            self._call(name, [list(_ANY_WORDS)])
        except shell.UnreadableError as error:
            if self.project and not self._may_touch(text) and not self._is_here():
                return None
            return Decision(DENY, f"this command cannot be checked: {error}. Write it in a simpler way")
        except (RecursionError, _TooMuchError, _TimeUpError) as error:
            self.named = self.named or (isinstance(error, _TimeUpError) and bool(_NAME.search(text)))
            self.found.append(Decision(COMPOSED, "it does so much that following it takes too long. Split it into "
                                                 "several commands"))
            self.touches = self.touches or self._may_touch(text) or self._is_here()
        found = _strictest(map(self._resolved, self.found))
        if found and self.doubtful and "cd X && " not in found.reason:
            return replace(found, reason=f"{found.reason}. (A `cd` in it can fail, and then the rest runs in the "
                                         "folder before it. If this is about that folder, write `cd X && …`)")
        return found

    def _may_touch(self, text: str) -> bool:
        """Return whether a text that cannot be followed could be about the wiki: it names the folder."""
        return str(self.root) in text or bool(re.search(
            rf"""(?<![\w.-]){re.escape(self.root.name)}(?=/|["'`]|\\)|["'`\s=:/]{re.escape(self.root.name)}(?=[\s;&|)]|$)""",
            text))

    def _is_here(self) -> bool:
        return any(self._inside(folder) is not None for folder in self.now if UNKNOWN not in folder)

    def _resolved(self, decision: Decision) -> Decision | None:
        """Decide what to say about something nobody can tell, now that the whole command is known."""
        if self.project and decision.kind != DENY and not self.touches and (
                not self.found_all or _NOBODY_KNOWS in decision.reason):
            return None  # git, builds and scripts of the project
        if decision.kind not in {WEAK, MAYBE, COMPOSED}:
            return decision
        if self.named and not self.project:  # there it can as well be a place of the project
            return Decision(DENY, f"{decision.reason}. The command also names a place only the tool writes to")
        asks = decision.kind == COMPOSED or (decision.kind == MAYBE and self.near)
        return replace(decision, kind=ASK) if asks else None

    def _say(self, decisions: Iterable[Decision | None]) -> None:
        self.found.extend(decision for decision in decisions if decision is not None)

    def _whole(self, tree: Command, state: _State) -> _State:
        """Follow all that one shell does, from its first line to its end. Return the state at its end."""
        kept = self.ends, self.stopped, self.traps, self.loops, self.returns
        self.ends, self.stopped, self.traps, self.loops, self.returns = [], [], [], [], []
        try:
            ends = [*self._run(tree, state), *self.ends]
            end = _join(*(self._with_empty(ends) if self.traps else ends)) or state
            traps, self.traps = self.traps, []
            for text in traps:
                self.state = end.copy()
                self._again(text, child=False)
                end = _join(None if self.state is _NOWHERE else self.state, self.other) or end
            end = _join(end, *self.stopped) or end
        finally:
            self.ends, self.stopped, self.traps, self.loops, self.returns = kept
        return end

    def _with_empty(self, ends: Iterable[_State | None]) -> list[_State]:
        """Return the ends of a shell, with nothing in the variables that it sets only after some of them."""
        found = [state.copy() for state in ends if state is not None]
        for name in set[str]().union(*(state.variables for state in found)) - self.given.keys():
            for state in found:
                if re.fullmatch(r"[A-Za-z_]\w*", name):
                    state.variables.setdefault(name, _NOTHING)
        return found

    @staticmethod
    def _share(state: _State, end: _State | None, *, sure: bool = True) -> None:
        """Give a shell what another one, that it started, has done to files and folders."""
        if end is None or end is _NOWHERE or state is _NOWHERE or end is state:
            return
        both = end if sure else _join(state, end) or end
        state.files, state.made, state.blocks = dict(both.files), dict(both.made), dict(both.blocks)

    def _run(self, tree: Command, state: _State) -> _Way:
        """Follow a command. The state is changed in place where that is possible."""
        self.steps += 1
        if self.steps > self.limit or (not self.steps % 16 and time.process_time() > self.late):
            raise _TooMuchError
        if tree.kind == "simple":
            return self._one(tree, state)
        if tree.kind == "list":
            return self._list(tree, state)
        if tree.kind == "function":
            body, (path, text) = tree.parts[0], self.theirs or (None, "")
            makes = any("mktemp" in (command.words or []) for command in shell.commands(body))
            known = next((old for old in state.functions.get(tree.name, ()) if old and old.body is body), None)
            state.functions[tree.name] = (known or _Function(body, path, text, makes),)
            return state, None
        kept, errors, self.errors = (self.handed, self.prints), self.errors, []
        try:
            self.state = state
            self._inner(tree)
            written = list(self._each(tree.writes))
            self._say(self._all(written))
            for word in self._each(tree.reads):
                self._note_read(word)
            if tree.stdin is not None or tree.reads:
                self.handed = self._input(tree)
            if tree.quiet:
                self.prints = []
            into = self._targets(self._each(tree.prints))
            others = [*self._targets(written), *self._back_up(written)]
            ways: dict[str, Callable[[Command, _State], _Way]] = {
                "pipe": self._pipe, "not": self._not, "group": self._group, "subshell": self._subshell,
                "background": self._subshell, "if": self._if, "while": self._while, "until": self._while,
                "for": self._for, "case": self._case}
            before = state.copy() if self._can_fail(tree) else None
            there = {path: state.files.get(path) for path in into}
            found = ways[tree.kind](tree, state)
            twice = any(way.files.get(path) != text for way in found if way for path, text in there.items())
            if before is not None:
                found = found[0], _join(found[1], before)
            self._keep([path for path in others if path not in into], None, found)
            self._keep(into, _text_from([*self.prints, *(self.errors if tree.both else [])]), found, adds=tree.adds,
                       perhaps=self.careful or twice)
            return found
        finally:
            said, self.handed, self.prints = self.prints, kept[0], (kept[1] if tree.quiet else self.prints)
            self.errors = self._aside(tree, said, errors)

    def _aside(self, tree: Command, said: list[_Piece], errors: list[_Piece]) -> list[_Piece]:
        """Sort what went to where errors go: 2>&1 puts it with the rest, and >&2 puts the rest there."""
        if tree.both:
            if not tree.quiet and self.errors:  # nobody knows which of them comes first
                self.prints = [_bounded(frozenset(text for value in _values_from([*self.prints, *self.errors])
                                                  for text in _turned(value)))]
            return errors
        return [*errors, *self.errors, *(said if tree.aside else [])]

    def _list(self, tree: Command, state: _State) -> _Way:
        ok: _State | None = state
        fail: _State | None = None
        alone = False
        for link, part, after in zip(tree.links, tree.parts, [*tree.links, ";"][1:], strict=True):
            if link == ";":
                stops = alone and ok is not None and ok.strict and not self.lenient
                if stops and fail is not None:  # it ends here, and does what the trap says
                    if self.traps:
                        self.ends.append(fail.copy())
                    elif not self.stopped or self.stopped[-1].files != fail.files:
                        self.stopped.append(fail.copy())
                start = ok if stops else _join(ok, fail)
                if start is None:
                    return None, None
                ok, fail = self._run(part, start) if after == ";" else self._leniently(part, start)
                alone = part.kind == "simple"
                continue
            alone = False
            start, skip = (ok, fail) if link == "&&" else (fail, ok)
            if start is None:
                ok, fail = (None, skip) if link == "&&" else (skip, None)
                continue
            before, self.prints = self.prints, []
            new_ok, new_fail = self._run(part, start.copy()) if after == ";" else self._leniently(part, start.copy())
            said, self.prints = _values_from(self.prints), before
            self.prints.append(said | {""} if skip is not None else said)
            ok, fail = (new_ok, _join(skip, new_fail)) if link == "&&" else (_join(skip, new_ok), new_fail)
        return ok, fail

    def _leniently(self, tree: Command, state: _State) -> _Way:
        """Follow a command whose result is asked for. In it, `set -e` has no effect."""
        self.lenient += 1
        try:
            return self._run(tree, state)
        finally:
            self.lenient -= 1

    def _not(self, tree: Command, state: _State) -> _Way:
        ok, fail = self._leniently(tree.parts[0], state)
        return fail, ok

    def _group(self, tree: Command, state: _State) -> _Way:
        return self._run(tree.parts[0], state)

    def _subshell(self, tree: Command, state: _State) -> _Way:
        end = self._whole(tree.parts[0], state.copy())
        self._share(state, end, sure=tree.kind == "subshell")
        return state, state

    def _pipe(self, tree: Command, state: _State) -> _Way:
        """Every part runs in a shell of its own, and gets what the one before it prints."""
        kept, prints = self.handed, self.prints
        try:
            for part in tree.parts:
                self.prints = []
                self._share(state, self._whole(part, state.copy()))
                self.handed = _text_from(self.prints)
        finally:
            self.handed, last, self.prints = kept, self.prints, prints
        self.prints += last
        return state, state

    def _branches(self, ways: Iterable[Callable[[], _Way]]) -> _Way:
        """Follow ways of which only one is taken."""
        before, oks, fails, said = self.prints, [], [], frozenset[str]()
        for way in ways:
            self.prints = []
            ok, fail = way()
            oks.append(ok)
            fails.append(fail)
            said |= _values_from(self.prints)
        self.prints = [*before, said or _NOTHING]
        return _join(*oks), _join(*fails)

    def _if(self, tree: Command, state: _State) -> _Way:
        def ways() -> Iterator[Callable[[], _Way]]:
            rest: _State | None = state
            parts = list(tree.parts)
            while len(parts) > 1 and rest is not None:
                condition, body = parts.pop(0), parts.pop(0)
                ok, rest = self._leniently(condition, rest.copy())
                if ok is not None:
                    yield functools.partial(self._run, body, ok.copy())
            if rest is not None:
                yield functools.partial(self._run, parts[0], rest.copy()) if parts else lambda: (rest, None)
        return self._branches(ways())

    def _case(self, tree: Command, state: _State) -> _Way:
        ways = [functools.partial(self._run, part, state.copy()) for part in tree.parts]
        return self._branches([*ways, *([] if tree.sure else [lambda: (state, None)])])

    def _while(self, tree: Command, state: _State) -> _Way:
        condition, body = tree.parts

        def once(start: _State) -> tuple[_State | None, _State | None]:
            ok, fail = self._leniently(condition, start)
            ok, fail = (fail, ok) if tree.kind == "until" else (ok, fail)
            again = _join(*self._run(body, ok.copy())) if ok is not None else None
            return again, fail
        return self._repeat(once, state)

    def _for(self, tree: Command, state: _State) -> _Way:
        ways = self._sequences(tree.words) if tree.words is not None else [
            list(way) for way in state.lists.get("@", ((UNKNOWN,),))]
        every = frozenset(shell.plain(text) for way in ways for word in way for text in self._matched(word))
        values = _bounded(every)
        if self.project and values != every:  # what is done to them is asked about then, if the wiki is among them
            self.touches = self.touches or any(
                self._inside(path) is not None for value in every if self.root.name in value
                for path in self._paths(glob.escape(value)))
        for value in values:
            self._note(shell.quoted(value))
        if not values:
            return state, None

        def once(start: _State) -> tuple[_State | None, _State | None]:
            start.variables[tree.name] = values
            again = _join(*self._run(tree.parts[0], start))
            return again, again
        first = state.copy()
        first.variables[tree.name] = values
        first.lists.pop(tree.name, None)
        end, _ = self._repeat(once, first)
        end = _join(state, end) if not all(ways) or any(UNKNOWN in value for value in values) else end
        return end, end

    def _repeat(self, once: Callable[[_State], tuple[_State | None, _State | None]], state: _State) -> _Way:
        """Follow a loop until another round brings nothing new. `once` returns the states to go on with, or to stop."""
        head, stops = state, list[_State | None]()
        before, self.prints = self.prints, []
        last: object = None
        self.outer += not self.turns
        for number in range(_MAX_ROUNDS):
            if self._key(head) == last:
                break
            self.round += not self.turns
            last = self._key(head)
            loop = _Loop()
            self.loops.append(loop)
            self.turns += 1
            self.prints = []
            try:
                again, stop = once(head.copy())
            finally:
                self.loops.pop()
                self.turns -= 1
            again = _join(again, *loop.continues)
            stops += [stop, *loop.breaks, *loop.continues]
            new = _join(head, again)
            if new is None:
                break
            if number > _MAX_ROUNDS // 3:  # what still grows may become anything
                new = replace(new.copy(), now=new.now if new.now == head.now else _ANYTHING, variables={
                    name: values if head.variables.get(name) == values else _ANYTHING
                    for name, values in new.variables.items()}, files={
                    path: text if head.files.get(path) == text else UNKNOWN for path, text in new.files.items()})
            head = new
        else:
            raise _TooMuchError
        # How often each line is printed, nobody knows. As a script it is still worth reading.
        said = _text_from(self.prints)
        self.prints = [*before, frozenset({*_forms(said), UNKNOWN}) if said else _NOTHING]
        end = _join(*stops)
        return end, end  # it fails if the last command in it does

    def _inner(self, tree: Command) -> None:
        """Follow the commands inside the words of a command."""
        state = self.state
        for name, sign, command in tree.inner:
            prints, handed = self.prints, self.handed
            self.prints = []
            self.handed = UNKNOWN if sign == ">" else handed
            self.lenient += 1
            try:
                self._share(state, self._whole(command, state.copy()))
                if sign == "$" and command.kind == "list" and len(command.parts) == 1 and (
                        only := command.parts[0]).kind == "simple" and not only.words and only.reads:  # $(<file)
                    known = self._text_of(list(self._each(only.reads)))
                    self.prints = [_ANYTHING if known is None else _whole_text(known)]
                if sign == "$":
                    state.variables[name] = frozenset(value.replace(shell.ZERO, "").rstrip("\n")
                                                      for value in _values_from(self.prints))
                elif sign == "<":
                    path = f"{_PIPES}/{name}"
                    state.variables[name] = frozenset({path})
                    state.files[path] = _text_from(self.prints)
            finally:
                self.lenient -= 1
                self.prints, self.handed, self.state = prints, handed, state
        for name, value in tree.given:
            old = state.variables.get(name, _ANYTHING)
            state.variables[name] = _bounded(old | {value}) if {"", UNKNOWN} & old else old

    def _one(self, tree: Command, state: _State) -> _Way:  # noqa: C901 - one step per part of a command
        """Follow a single command."""
        self.state = state
        at, self.at = self.at, (*self.at[-_ALIKE * 2:], tree)
        self._inner(tree)
        written = list(self._each(tree.writes))
        self._say(self._all(written))
        into, others = self._targets(self._each(tree.prints)), [*self._targets(written), *self._back_up(written)]
        for word in self._each(tree.reads):
            self._note_read(word)
        first = (tree.words or [""])[0]
        for name, words, add in tree.arrays:
            if first in {"local", "declare", "typeset"} and "-g" not in (tree.words or []):
                self._keep_local(name)
            self._assign_list(name, words, add=add)
        handed, prints, errors = self.handed, self.prints, self.errors
        self.prints, self.errors = [], []
        try:
            if tree.stdin is not None or tree.reads:
                self.handed = self._input(tree)
                self._note_text(self.handed, written)
            before = state.copy() if self._can_fail(tree) else None
            found = self._words(tree.words or [], state, plain=not tree.inner)
            if before is not None:
                found = found[0], _join(found[1], before)
        finally:
            said, self.prints = self.prints, prints
            if tree.words != ["exec"]:  # `exec < file` counts for all that follows
                self.handed = handed
        self.at = at
        self._keep([path for path in others if path not in into], None, found)
        self._keep(into, None if first == "exec" else _text_from([*said, *(self.errors if tree.both else [])]), found,
                   adds=tree.adds, perhaps=self.careful)
        if not tree.quiet:
            self.prints += said
        self.errors = self._aside(tree, said, errors)
        for name, _, _ in tree.inner:
            for after in found:
                if after is not None:
                    after.variables.pop(name, None)
        return found

    @staticmethod
    def _can_fail(tree: Command) -> bool:
        """Return whether a file of a redirect can be missing. Then the command does not run at all."""
        return bool(tree.reads) or any(word != "/dev/null" for word in [*tree.writes, *tree.prints])

    def _words(self, words: Sequence[str], state: _State, *, plain: bool) -> _Way:  # noqa: C901
        """Judge a command in all the ways its words can be read."""
        sets, words = [], list(words)
        while words and (match := _ASSIGN.match(words[0])):
            # The value is not cut at spaces, and a pattern in it stays one.
            value = words.pop(0)[match.end():].replace("\1", "\3")
            sets.append((match[1], value, match[2] or "", bool(match[3])))
        if not words:
            for name, value, index, add in sets:  # one after the other: a later one can use an earlier one
                self._assign(name, self._values(value), index=index, add=add)
            return state, None if plain else state
        ways = self._declared(words, state) if words[0] in _DECLARERS else self._sequences(words)
        if not ways or not any(ways):
            return state, state
        kept = {name: state.variables.get(name) for name, *_ in sets}
        prefix, self.prefix = self.prefix, []
        self._starts_more(kept)
        for name, value, index, add in sets:
            values = self._values(value)
            self.prefix += map(shell.quoted, values)
            self._assign(name, values, index=index, add=add)
        found = self._ways([way for way in ways if way], state)
        self.prefix = prefix
        last = _bounded(frozenset(shell.plain(way[-1]) for way in ways if way))
        for after in found:
            if after is not None:
                after.variables["_"] = last
        for after in {id(way): way for way in found if way is not None}.values() if kept else ():
            for name, old in kept.items():
                after.variables.pop(name, None)
                if old is not None:
                    after.variables[name] = old
                if name == "IFS":
                    self._stars(after)
        return found

    def _starts_more(self, names: Iterable[str]) -> None:
        """Ask about variables that make other programs run something."""
        if _STARTERS & set(names):
            self._say([Decision(ASK, "this makes a program run something that the command does not show")])

    def _declared(self, words: list[str], state: _State) -> list[list[str]]:
        """Return the ways to read `local x=$1`. What stands behind the = is not cut at spaces, as without `local`."""
        given = {}
        for number, word in enumerate(words):
            if number and (match := _ASSIGN.match(word)):
                given[f"#{number}="] = self._values(word[match.end():].replace("\1", "\3"))
                words[number] = f"{match[0]}\3#{number}=\2"
        state.variables |= given
        ways = self._sequences(words)
        for name in given:
            del state.variables[name]
        return ways

    def _ways(self, ways: list[list[str]], state: _State) -> _Way:
        names = {shell.plain(way[0]) for way in ways}
        if len(names) == 1 and next(iter(names)) in state.functions:
            self.state, self.other = state, state
            self._call(next(iter(names)), [way[1:] for way in ways])
            return self._after()
        if len(ways) == 1:
            return self._simple(ways[0], state)
        found, before, said = [], self.prints, frozenset[str]()
        for way in ways:
            self.prints = []
            found.append(self._simple(way, state.copy()))
            said |= _values_from(self.prints)
        self.prints = [*before, _bounded(said)]
        return _join(*(ok for ok, _ in found)), _join(*(fail for _, fail in found))

    def _after(self) -> _Way:
        return (None if self.state is _NOWHERE else self.state), self.other

    def _simple(self, words: list[str], state: _State) -> _Way:
        """Judge a command whose words are known."""
        self.state = self.other = state
        self._step(words)
        return self._after()

    def _step(self, words: list[str], *, real: bool = False) -> None:
        """Judge a command in the state at hand. `real`: a function of that name does not count."""
        mark, around, self.mine = len(self.found), self.mine, self.project and self._is_here()
        for word in words[:_MANY]:
            self._note(word)
        self.named = self.named or (len(words) > _MANY and not self.project)
        self.near = self.near or any(UNKNOWN in folder or self._inside(folder) is not None or self._is_around(folder)
                                     for folder in self.now)
        name = shell.plain(words[0])
        if not real and name in self.state.functions:
            self._call(name, [words[1:]])
        elif name in _BUILTINS:
            self._builtin(name, words[1:])
        else:
            bare = name.rsplit("/", 1)[-1]
            if self.project and not self._is_launcher(words[0], starts=True):
                self.mine = self.mine or self._names_wiki(bare, words[1:_MANY])
                if self._reads_raw(bare, words[1:_MANY]):
                    self.found.append(Decision(DENY, _RAW_IS_CLOSED))
            self._say(self._program(words, real=real))
        if self.project:
            self._keep_ours(mark, open_words=UNKNOWN in "".join(words))
            self.mine = self.mine or around
