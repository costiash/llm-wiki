"""Guard decision types, shell state model, _JudgeBase, and state-combining functions."""

from __future__ import annotations

import contextlib
import functools
import os
import re
import tempfile
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, NamedTuple

from llm_wiki import programs, reading, shell
from llm_wiki.guard.tables import (
    _MANY_TEXTS,
    _MAX_BLOCKS,
    _MAX_FOLDERS,
    _MAX_SCRIPT,
    _MAX_SECONDS,
    _MAX_STEPS,
    _MAX_VALUES,
    _MAX_WAYS,
    _UNREADABLE,
    _YOURS_TO_SAY,
)
from llm_wiki.paths import Vault
from llm_wiki.shell import UNKNOWN, Command

DENY, ASK = "deny", "ask"

# About something nobody can tell. In the end this is a refusal if the command names a closed place, and otherwise a
# question: always for COMPOSED, for MAYBE only if the command can reach the wiki, and never for WEAK.
WEAK, MAYBE, COMPOSED = "weak", "maybe", "composed"

_ANYTHING, _NOTHING = frozenset({UNKNOWN}), frozenset({""})

_SPLITS = frozenset({" \t\n"})  # where a shell cuts a value, if IFS says nothing else

_TEMPORARY = f"{tempfile.gettempdir()}/llm-wiki.new"  # stands for what `mktemp` prints

_FOUND = f"{_TEMPORARY}/found"  # stands for what a pattern finds that nobody looked for

# A text that can be one of several has them all, with the first sign between them. After the second sign, the lines
# of a text can come in any order.
_OR, _MIXED = "\16", "\17"

_ROUND = "\35"  # before a form that holds what a single round of a loop has added

_PIPES = "/llm-wiki.pipes"  # and this for the files in <( )

@dataclass(frozen=True)
class Decision:
    kind: str
    reason: str
    kept: bool = False  # in a session of the project: whether this is known to be about the wiki, or can be

_RUNS_COMPOSED = "this runs something that is put together on the way, so it cannot be checked. Write it out"

_TOO_LONG = "it does so much that nobody can follow it"

_UNCLEAR = Decision(MAYBE, "this changes files whose names cannot be read off the command, and they can be files of "
                           "the wiki. Write the paths out")

def _strictest(decisions: Iterable[Decision | None]) -> Decision | None:
    """Return the first refusal, or else the first question, together with all others about the tool itself."""
    question = None
    for decision in decisions:
        if decision and decision.kind == DENY:
            return decision
        if question is None:
            question = decision
        elif decision and decision.reason not in question.reason and decision.reason.startswith(
                (_YOURS_TO_SAY, _UNREADABLE)):
            question = Decision(ASK, f"{question.reason}\n{decision.reason}")
    return question

@dataclass(eq=False)
class _Function:
    body: Command
    theirs: str | None  # the script it comes from, if that was there before
    text: str = ""  # of that script
    makes: bool = False  # whether it calls mktemp, so that every call gives another name

class _Block(NamedTuple):
    """What a file holds after a part of a round: what was in it before the loop, and the lines of this round."""

    outer: int  # the number of the loop
    round: int
    head: tuple[str, ...]
    forms: tuple[str, ...]

@dataclass
class _State:
    """What a shell remembers from one command to the next. Whatever is not certain is there in all its forms."""

    now: frozenset[str]  # the folders it can stand in
    variables: dict[str, frozenset[str]]
    lists: dict[str, tuple[tuple[str, ...], ...]] = field(default_factory=dict)  # arrays, and "@"
    functions: dict[str, tuple[_Function | None, ...]] = field(default_factory=dict)  # None: the program itself
    aliases: dict[str, str] = field(default_factory=dict)
    pushed: tuple[frozenset[str], ...] | None = ()  # None: nobody knows
    strict: bool = False  # after `set -e`
    # Files the command has written, with what can be known of their text. A name can hold UNKNOWN.
    files: dict[str, str] = field(default_factory=dict)
    made: dict[str, int] = field(default_factory=dict)  # folders it has surely made, and when
    blocks: dict[str, _Block] = field(default_factory=dict)  # what the round of a loop at hand adds to files

    def copy(self) -> _State:
        return replace(self, variables=dict(self.variables), lists=dict(self.lists), functions=dict(self.functions),
                       aliases=dict(self.aliases), files=dict(self.files), made=dict(self.made),
                       blocks=dict(self.blocks))

    def key(self) -> tuple[object, ...]:
        return (self.now, frozenset(self.variables.items()),
                frozenset((name, tuple(map(_form, ways))) for name, ways in self.lists.items()),
                frozenset(self.functions.items()), frozenset(self.aliases.items()), self.pushed, self.strict,
                frozenset(self.files.items()), frozenset(self.made))

_Way = tuple["_State | None", "_State | None"]  # the state if a command worked, and if it failed; None: cannot be

_Piece = frozenset[str]  # a part of what a command prints, in all the forms it can have

@dataclass
class _Loop:
    breaks: list[_State] = field(default_factory=list)
    continues: list[_State] = field(default_factory=list)

_NOWHERE = _State(frozenset(), {})  # after `exit` and the like

class _All(set[str]):
    """A set that holds every name."""

    def __contains__(self, _: object) -> bool:
        return True

_NO_BLOCK = _Block(0, 0, (), ())

class _TimeUpError(Exception):
    """The clock says that the guard has to answer now."""

class _TooMuchError(Exception):
    """The command does so much that following it takes too long."""

def _join(*states: _State | None) -> _State | None:  # noqa: C901, PLR0912 - one step per part of a state
    """Return a state that covers all of these."""
    found: _State | None = None
    for state in states:
        if state is None or state is found:
            continue
        if found is None:
            found = state
            continue
        both = found.copy()
        both.now = found.now | state.now
        if len(both.now) > _MAX_FOLDERS:
            both.now = _ANYTHING
        for name, values in state.variables.items():
            mine = found.variables.get(name)
            if mine != values:
                both.variables[name] = _bounded((mine or _ANYTHING) | values)
        for name in found.variables.keys() - state.variables.keys():
            both.variables[name] = _bounded(found.variables[name] | _ANYTHING)
        for name in found.lists.keys() | state.lists.keys():
            both.lists[name] = _few((*_as_list(found, name), *_as_list(state, name)))
        for name in found.functions.keys() | state.functions.keys():
            both.functions[name] = tuple(dict.fromkeys((
                *found.functions.get(name, (None,)), *state.functions.get(name, (None,)))))
        both.aliases |= state.aliases
        if found.files != state.files:
            both.files = {**state.files, **found.files}
            for path in both.files:
                if found.files.get(path) != state.files.get(path):
                    both.files[path] = _either(path, found.files, state.files)
        both.made = {path: min(when, state.made[path]) for path, when in found.made.items() if path in state.made}
        for path in found.blocks.keys() | state.blocks.keys():
            both.blocks[path] = _both_blocks(found.blocks.get(path), state.blocks.get(path))
        both.pushed = found.pushed if found.pushed == state.pushed else None
        both.strict = found.strict and state.strict
        found = both
    return found

def _both_blocks(one: _Block | None, other: _Block | None) -> _Block:
    """Return a block for two ways. In a way that has added nothing in this round, the file is as it was before."""
    new, old = sorted((one or _NO_BLOCK, other or _NO_BLOCK), key=lambda block: block.round, reverse=True)
    more = old.forms if old.round == new.round else new.head
    return new._replace(forms=tuple(dict.fromkeys([*new.forms, *more]))[:_MAX_BLOCKS])

def _as_list(state: _State, name: str) -> tuple[tuple[str, ...], ...]:
    """Return an array, or a plain variable as an array of one."""
    if name in state.lists:
        return state.lists[name]
    return tuple((shell.quoted(value),) for value in state.variables[name]) if name in state.variables else ((),)

def _form(way: Sequence[str]) -> tuple[tuple[str, bool], ...]:
    """Return a list in a form that differs if one of its words can stand for several."""
    return tuple((word, isinstance(word, shell.Many)) for word in way)

def _few(ways: Iterable[Sequence[str]]) -> tuple[tuple[str, ...], ...]:
    found = tuple({_form(way): tuple(way) for way in ways}.values())
    return found if len(found) <= _MAX_WAYS and all(len(way) <= _MAX_VALUES for way in found) else (_ANY_WORDS,)

@functools.lru_cache(maxsize=4096)
def _fitting(name: str) -> re.Pattern[str]:
    return re.compile(".*".join(map(re.escape, name.split(UNKNOWN))), re.DOTALL)

def _known(files: Mapping[str, str], path: str) -> str | None:
    """Return the text of a file as the command has left it, or None if it cannot be read."""
    if path in files:
        return files[path]
    if any(UNKNOWN in name and _fitting(name).fullmatch(path) for name in files):
        return UNKNOWN
    return _text(path)

def _either(path: str, some: Mapping[str, str], others: Mapping[str, str]) -> str:
    """Return a text for a file that was written in two ways, with both of them."""
    if UNKNOWN in path:
        return UNKNOWN
    one, other = _known(some, path), _known(others, path)
    if (one is None or other is None) and os.path.exists(path):  # noqa: PTH110
        return UNKNOWN
    one, other = one or "", other or ""
    # What a loop adds stands for any number of its rounds.
    for less, more in ((one, other), (other, one)):
        if _MIXED in more and _as_script(more).startswith(_as_script(less)):
            return more
    whole = _OR.join(dict.fromkeys([*one.split(_OR), *other.split(_OR)]))
    if len(whole) <= _MAX_SCRIPT and whole.count(_OR) < _MANY_TEXTS:
        return whole
    whole = f"{UNKNOWN}\n{_as_script(whole)}"
    return whole if len(whole) <= _MAX_SCRIPT else UNKNOWN

def _text(path: str) -> str | None:
    """Return the text of a file, if it is one of a sensible size."""
    try:
        if not os.path.isfile(path):  # noqa: PTH113
            return None
        with open(path, "rb") as file:  # noqa: PTH123
            data = file.read(_MAX_SCRIPT + 1)
    except (OSError, ValueError):
        return None
    return None if len(data) > _MAX_SCRIPT or b"\0" in data else data.decode("utf-8", "replace")

_ANY_WORDS = (shell.Many(UNKNOWN),)

def _bounded(values: frozenset[str]) -> frozenset[str]:
    return values if len(values) <= _MAX_VALUES else _ANYTHING

def _as_script(text: str) -> str:
    """Return a text that can have several forms with all of them one after the other."""
    return "\n".join(part for part in text.split(_OR) if not part.startswith(_ROUND)).replace(_MIXED, "")

class _JudgeBase:
    """Shared state and method interface implemented across the guard mixins."""

    def __init__(self, vault: Vault, cwd: str, *, project: bool = False) -> None:  # noqa: PLR0915 - so much to remember
        self.vault = vault
        self.project = project
        self.touches = False  # whether any part of the command is about the wiki
        self.mine = False  # whether the part at hand is
        self.listed = False  # whether it lists the files in raw/, so that a later part could open them
        self.found_all = False
        self.all_since = 0  # whether it lists the files of the whole project, for a later part to change
        self.root = Path(os.path.realpath(vault.root))
        # Where the sources really are, if raw/ is a link to another disk.
        self.sources = os.path.realpath(vault.raw) if vault.raw.is_symlink() else None
        self.launcher = Path(os.path.realpath(vault.launcher))
        self.given = {
            "IFS": _SPLITS, "PWD": frozenset({cwd}),
            "CLAUDE_PROJECT_DIR": frozenset({str(vault.root), ""}),  # only hooks have it for certain
            **{name: frozenset({value}) for name, value in os.environ.items()
               if name not in {"_", "IFS", "PWD", "OLDPWD", "CLAUDE_PROJECT_DIR"}}}
        self.state = _State(frozenset({os.path.normpath(cwd)}), dict(self.given))
        self.other: _State | None = None  # the state if the command at hand fails
        self.found: list[Decision] = []
        self.handed: str | None = None  # what the command at hand gets on its standard input
        self.prints: list[_Piece] = []  # what the commands before it have printed
        self.returns: list[list[_State]] = []  # of the functions that are being read
        self.loops: list[_Loop] = []
        self.locals: list[dict[str, tuple[frozenset[str] | None, tuple[tuple[str, ...], ...] | None]]] = []
        self.errors: list[_Piece] = []  # what went to where errors go
        self.lenient = 1  # above 0 where a shell does not stop after an error, whatever `set -e` says
        self.ends: list[_State] = []  # where the shell can end before its last line
        self.stopped: list[_State] = []  # and where it can end without doing anything else
        self.traps: list[str] = []  # what it does at its end
        self.calls: dict[str, bool] = {}  # the functions that are being read; True: with arguments nobody knows
        self.called: set[int] = set()
        self.memory: dict[object, tuple[_Way, list[_Piece], list[_Piece]]] = {}
        self.steps, self.limit, self.late = 0, _MAX_STEPS, time.process_time() + _MAX_SECONDS
        self.theirs: tuple[str, str] | None = None  # the script that is being read, if it was there before
        self.spent = 0.0  # seconds, for such scripts
        self.ours: set[str] = set()  # the variables that the command itself sets, and not such a script
        self.prefix: list[str] = []  # the values in A=x B=y program
        self.named = False  # whether the command names a closed place anywhere
        self.near = False  # whether it looks at the wiki's folder, or at one around it
        self.below = False  # whether a place stands for every file below it, as in `find`
        self.doubtful = False  # whether a `cd` can fail, and the command goes on
        self.turns = 0  # the loops around the command at hand, also those outside of its $( )
        self.reused: set[str] = set()  # files that stand for one from each round of a loop
        self.round = self.outer = 0  # numbers of the round and of the loop, of the one that is around all others
        self.follows: dict[str, tuple[str, ...]] = {}  # links the command has made, and where they can lead
        self.emptied: list[str] = []  # names of files that it has perhaps taken away
        self.dots = False  # whether * stands for hidden files as well
        self.gone: dict[str, int] = {}  # files and folders it moves or takes away, and when
        self.gone_forms: list[str] = []  # those of them whose names are not known to the end
        self.clock = 0  # counts what is made and taken away
        self.unsure = False  # whether a program ran that can have made any file
        self.careful = False  # after `set -C`, where > does not replace a file
        self.at: tuple[Command, ...] = ()  # the commands that are being read, from the outside in
        self.places: dict[object, int] = {}  # the calls of mktemp, each with a number
        self.wrote = False  # whether it has changed any file, so that one may be gone
        self.odd: dict[str, str] = {}  # variables with an attribute: r never changes, l, u and i change what they get
        self.exported: set[str] = set(self.given)  # variables and functions that a shell started by this one gets, too
        self.open: list[str] = []  # the scripts that are being read
        self.beside: list[str] = []  # the folders where a running Python program looks for its modules
        self.imported: set[object] = set()  # the modules that were read, with the folder and the text
        self._places: dict[str, Decision | None] = {}
        self._folders: dict[str, str] = {}
        self._leads_to: dict[str, list[str]] = {}  # the real folders that a pattern of folders stands for
        self._linked: dict[object, list[str]] = {}  # where patterns of folders lead by links
        self._outside: set[str] = set()  # folders that are known to be neither the wiki nor in it
        self._globbed: dict[tuple[str, bool], list[str]] = {}
        self._names: set[str] | None = None  # all the names of files and folders in the wiki

    @property
    def now(self) -> frozenset[str]:
        return self.state.now

    @now.setter
    def now(self, folders: Iterable[str]) -> None:
        self.state.now = frozenset(folders)

    @property
    def variables(self) -> dict[str, frozenset[str]]:
        return self.state.variables

    def _inside(self, path: str) -> str | None:
        raise NotImplementedError

    def _real(self, path: str) -> str:
        raise NotImplementedError

    def _is_around(self, path: str) -> bool:
        raise NotImplementedError

    def place(self, path: str) -> Decision | None:
        raise NotImplementedError

    def _place(self, path: str) -> Decision | None:
        raise NotImplementedError

    def _from_outside(self, inside: str | None) -> Decision | None:
        raise NotImplementedError

    def look(self, tool: object, given: Mapping[str, Any]) -> Decision | None:
        raise NotImplementedError

    def _places_of(self, words: Iterable[str]) -> list[str]:
        raise NotImplementedError

    def _finder(self, search: reading.Search, path: str) -> Callable[[str], bool]:
        raise NotImplementedError

    def _git_leaves_out(self, out: Sequence[reading.LeftOut], folders: Iterable[str], file: str) -> bool:
        raise NotImplementedError

    def _is_raw(self, path: str) -> bool:
        raise NotImplementedError

    def _reads_raw(self, name: str, args: Sequence[str]) -> bool:
        raise NotImplementedError

    def _is_wide(self, word: str) -> bool:
        raise NotImplementedError

    def _may_be_raw(self, word: str) -> bool:
        raise NotImplementedError

    def _search_shows_raw(self, search: reading.Search) -> bool:
        raise NotImplementedError

    def _filter(self, search: reading.Search) -> None:
        raise NotImplementedError

    def _lists_all(self) -> None:
        raise NotImplementedError

    def _comes_to(self, folder: str, finds: Callable[[str], bool]) -> bool:
        raise NotImplementedError

    def _note_found(self, name: str, args: Sequence[str]) -> None:
        raise NotImplementedError

    def _git_shows_raw(self, args: Sequence[str]) -> bool:
        raise NotImplementedError

    def _opens(self, word: str) -> bool:
        raise NotImplementedError

    def _matches_raw(self, form: str, folder: str) -> bool:
        raise NotImplementedError

    def _git_top(self, folder: str) -> str:
        raise NotImplementedError

    def _git_folders(self, git: reading.Git) -> frozenset[str]:
        raise NotImplementedError

    def _git_paths(self, git: reading.Git, folders: frozenset[str]) -> Iterator[str]:
        raise NotImplementedError

    def _code_shows_raw(self, language: str, text: str, given: Sequence[str]) -> bool:
        raise NotImplementedError

    def _is_deep_in_wiki(self, form: str) -> bool:
        raise NotImplementedError

    def _names_wiki(self, name: str, args: Sequence[str]) -> bool:
        raise NotImplementedError

    def _keep_ours(self, mark: int, *, open_words: bool) -> None:
        raise NotImplementedError

    def edit(self, path: str) -> Decision | None:
        raise NotImplementedError

    def _absolute(self, word: str) -> Iterator[str]:
        raise NotImplementedError

    def _homes(self, word: str) -> Iterator[str]:
        raise NotImplementedError

    def _paths(self, word: str) -> Iterator[str]:
        raise NotImplementedError

    def _hidden(self, word: str) -> Iterator[Decision | None]:
        raise NotImplementedError

    def _unknown(self, text: str) -> Decision | None:
        raise NotImplementedError

    def _write(self, word: str) -> Iterator[Decision | None]:
        raise NotImplementedError

    def _all(self, words: Iterable[str]) -> Iterator[Decision | None]:
        raise NotImplementedError

    def _fill(self, name: str, folders: Iterable[str]) -> Iterator[Decision | None]:
        raise NotImplementedError

    def _closed(self, word: str) -> bool:
        raise NotImplementedError

    def command(self, text: str) -> Decision | None:
        raise NotImplementedError

    def _may_touch(self, text: str) -> bool:
        raise NotImplementedError

    def _is_here(self) -> bool:
        raise NotImplementedError

    def _resolved(self, decision: Decision) -> Decision | None:
        raise NotImplementedError

    def _say(self, decisions: Iterable[Decision | None]) -> None:
        raise NotImplementedError

    def _whole(self, tree: Command, state: _State) -> _State:
        raise NotImplementedError

    def _with_empty(self, ends: Iterable[_State | None]) -> list[_State]:
        raise NotImplementedError

    @staticmethod
    def _share(state: _State, end: _State | None, *, sure: bool = True) -> None:
        raise NotImplementedError

    def _run(self, tree: Command, state: _State) -> _Way:
        raise NotImplementedError

    def _aside(self, tree: Command, said: list[_Piece], errors: list[_Piece]) -> list[_Piece]:
        raise NotImplementedError

    def _list(self, tree: Command, state: _State) -> _Way:
        raise NotImplementedError

    def _leniently(self, tree: Command, state: _State) -> _Way:
        raise NotImplementedError

    def _not(self, tree: Command, state: _State) -> _Way:
        raise NotImplementedError

    def _group(self, tree: Command, state: _State) -> _Way:
        raise NotImplementedError

    def _subshell(self, tree: Command, state: _State) -> _Way:
        raise NotImplementedError

    def _pipe(self, tree: Command, state: _State) -> _Way:
        raise NotImplementedError

    def _branches(self, ways: Iterable[Callable[[], _Way]]) -> _Way:
        raise NotImplementedError

    def _if(self, tree: Command, state: _State) -> _Way:
        raise NotImplementedError

    def _case(self, tree: Command, state: _State) -> _Way:
        raise NotImplementedError

    def _while(self, tree: Command, state: _State) -> _Way:
        raise NotImplementedError

    def _for(self, tree: Command, state: _State) -> _Way:
        raise NotImplementedError

    def _repeat(self, once: Callable[[_State], tuple[_State | None, _State | None]], state: _State) -> _Way:
        raise NotImplementedError

    def _inner(self, tree: Command) -> None:
        raise NotImplementedError

    def _one(self, tree: Command, state: _State) -> _Way:
        raise NotImplementedError

    @staticmethod
    def _can_fail(tree: Command) -> bool:
        raise NotImplementedError

    def _words(self, words: Sequence[str], state: _State, *, plain: bool) -> _Way:
        raise NotImplementedError

    def _starts_more(self, names: Iterable[str]) -> None:
        raise NotImplementedError

    def _declared(self, words: list[str], state: _State) -> list[list[str]]:
        raise NotImplementedError

    def _ways(self, ways: list[list[str]], state: _State) -> _Way:
        raise NotImplementedError

    def _after(self) -> _Way:
        raise NotImplementedError

    def _simple(self, words: list[str], state: _State) -> _Way:
        raise NotImplementedError

    def _step(self, words: list[str], *, real: bool = False) -> None:
        raise NotImplementedError

    def _builtin(self, name: str, args: list[str]) -> None:
        raise NotImplementedError

    def _leave(self, name: str, args: list[str]) -> None:
        raise NotImplementedError

    def _set_options(self, args: list[str], plain: list[str]) -> None:
        raise NotImplementedError

    def _declare(self, name: str, args: list[str]) -> None:
        raise NotImplementedError

    def _keep_local(self, name: str) -> None:
        raise NotImplementedError

    def _read_lines(self, args: list[str]) -> None:
        raise NotImplementedError

    def _read(self, args: list[str]) -> None:
        raise NotImplementedError

    def _assign(self, name: str, values: frozenset[str], *, index: str = "", add: bool = False) -> None:
        raise NotImplementedError

    def _put_in_list(self, name: str, values: frozenset[str], index: str, *, add: bool) -> None:
        raise NotImplementedError

    @staticmethod
    def _stars(state: _State, names: Iterable[str] | None = None) -> None:
        raise NotImplementedError

    def _assign_list(self, name: str, words: Sequence[str], *, add: bool) -> None:
        raise NotImplementedError

    def _longer(self, before: Sequence[str], words: Sequence[str]) -> list[str]:
        raise NotImplementedError

    def _empty(self, name: str) -> None:
        raise NotImplementedError

    def _take_out(self, name: str, index: str) -> None:
        raise NotImplementedError

    def _store_list(self, name: str, ways: Iterable[Sequence[str]]) -> None:
        raise NotImplementedError

    def _set_args(self, state: _State, ways: Iterable[Sequence[str]], name: str | None = None) -> None:
        raise NotImplementedError

    def _matched(self, word: str) -> list[str]:
        raise NotImplementedError

    def _key(self, state: _State) -> object:
        raise NotImplementedError

    def _call(self, name: str, ways: list[list[str]]) -> None:
        raise NotImplementedError

    @staticmethod
    def _after_many_calls(function: _Function, state: _State) -> _State:
        raise NotImplementedError

    @staticmethod
    def _with_args_of(caller: _State, state: _State | None) -> _State | None:
        raise NotImplementedError

    @contextlib.contextmanager
    def _in_theirs(self, path: str | None, text: str, args: Iterable[str] = ()) -> Iterator[None]:
        raise NotImplementedError

    def _leads_here(self, text: str) -> bool:
        raise NotImplementedError

    def _input(self, tree: Command) -> str:
        raise NotImplementedError

    def _values(self, word: str) -> frozenset[str]:
        raise NotImplementedError

    def _expanded(self, word: str) -> list[list[str]]:
        raise NotImplementedError

    def _signs(self) -> set[str]:
        raise NotImplementedError

    def _homes_of(self, word: str) -> frozenset[str]:
        raise NotImplementedError

    def _said(self, name: str, args: Sequence[str]) -> _Piece:
        raise NotImplementedError

    def _temporary(self, args: Sequence[str]) -> _Piece:
        raise NotImplementedError

    def _listed(self, name: str, args: Sequence[str]) -> _Piece:
        raise NotImplementedError

    def _named_below(self, name: str, args: Sequence[str]) -> _Piece:
        raise NotImplementedError

    def _paths_of(self, files: Iterable[str]) -> list[str]:
        raise NotImplementedError

    def _targets(self, words: Iterable[str]) -> list[str]:
        raise NotImplementedError

    def _remember(
        self, written: Iterable[str], says: str | None, *, adds: bool = False, perhaps: bool = False,
        through: bool = True,
    ) -> None:
        raise NotImplementedError

    def _back_up(self, words: Iterable[str]) -> list[str]:
        raise NotImplementedError

    def _ends(self, path: str, deep: int = 0) -> list[str]:
        raise NotImplementedError

    def _keep(  # noqa: PLR0913 - matches _WordsMixin._keep signature
        self, paths: Sequence[str], says: str | None, states: Iterable[_State | None], *, adds: bool = False,
        perhaps: bool = False, through: bool = True,
    ) -> None:
        raise NotImplementedError

    def _round(self, state: _State, path: str, old: str, new: Sequence[str]) -> list[str]:
        raise NotImplementedError

    def _known(self, state: _State, path: str) -> str | None:
        raise NotImplementedError

    def _keep_below(self, folders: Iterable[str]) -> None:
        raise NotImplementedError

    def _text_of(self, words: Sequence[str]) -> str | None:
        raise NotImplementedError

    def _stands_for_new(self, word: str, paths: Collection[str]) -> bool:
        raise NotImplementedError

    def _script_of(self, words: Sequence[str]) -> str | None:
        raise NotImplementedError

    def _note_text(self, text: str, written: Sequence[str]) -> None:
        raise NotImplementedError

    def _each(self, words: Sequence[str]) -> Iterator[str]:
        raise NotImplementedError

    def _sequences(self, words: Sequence[str]) -> list[list[str]]:
        raise NotImplementedError

    def _spread(self, way: list[str], around: tuple[str, str, str]) -> list[list[str]]:
        raise NotImplementedError

    def _note_read(self, word: str) -> None:
        raise NotImplementedError

    def _note(self, word: str) -> None:
        raise NotImplementedError

    def _matches(self, word: str) -> Iterator[str]:
        raise NotImplementedError

    def _half_known(self, pattern: str, *, anywhere: bool = True) -> Iterator[str]:
        raise NotImplementedError

    def _spelled(self, pattern: str) -> list[str]:
        raise NotImplementedError

    def _through_links(self, folders: tuple[str, ...]) -> list[str]:
        raise NotImplementedError

    def _glob(self, pattern: str) -> list[str]:
        raise NotImplementedError

    def _deep(self, pattern: str) -> list[str]:
        raise NotImplementedError

    def _change_folder(self, name: str, args: list[str]) -> None:
        raise NotImplementedError

    def _is_folder(self, path: str) -> bool:
        raise NotImplementedError

    def _is_lost(self, path: str) -> int:
        raise NotImplementedError

    def _make_folders(self, words: Iterable[str], *, above: bool = True) -> None:
        raise NotImplementedError

    def _program(self, words: list[str], *, real: bool) -> Iterator[Decision | None]:
        raise NotImplementedError

    def _starts_code(self, word: str, args: Sequence[str]) -> bool:
        raise NotImplementedError

    def _start(self, name: str, args: Sequence[str], inner: list[str]) -> None:
        raise NotImplementedError

    def _run_code(self, name: str, args: Sequence[str]) -> Iterator[Decision | None]:
        raise NotImplementedError

    def _on_new_path(self, name: str) -> str | None:
        raise NotImplementedError

    def _must_work(self, name: str, plain: Sequence[str], args: Sequence[str]) -> bool:
        raise NotImplementedError

    def _changed(self) -> set[str]:
        raise NotImplementedError

    def _handed(self) -> str:
        raise NotImplementedError

    def _effect(
        self, name: str, args: Sequence[str], effect: programs.Effect,
    ) -> Iterator[Decision | None]:
        raise NotImplementedError

    def _take_away(self, words: Iterable[str], *, gone: bool = True, sure: bool = True) -> None:
        raise NotImplementedError

    @staticmethod
    def _perhaps_empty(state: _State, file: str) -> None:
        raise NotImplementedError

    def _is_launcher(self, word: str, *, starts: bool = False) -> bool:
        raise NotImplementedError

    def _runs_a_draft(self, word: str) -> bool:
        raise NotImplementedError

    def _is_open_file(self, word: str) -> bool:
        raise NotImplementedError

    def _launcher(self, args: list[str]) -> Decision | None:
        raise NotImplementedError

    def _items(self, args: list[str]) -> str:
        raise NotImplementedError

    def _wrapped(self, name: str, args: list[str]) -> Iterator[Decision | None]:
        raise NotImplementedError

    def _xargs(self, inner: list[str], given: Sequence[tuple[str, str]]) -> list[str]:
        raise NotImplementedError

    def _in_ways(self, text: str, follow: Callable[[str], None]) -> None:
        raise NotImplementedError

    def _again(self, script: str, *, child: bool = True, args: Sequence[str] = (), strange: bool = False) -> None:
        raise NotImplementedError

    def _for_child(self, state: _State) -> _State:
        raise NotImplementedError

    def _shell(self, name: str, args: Sequence[str]) -> Iterator[Decision | None]:
        raise NotImplementedError

    def _script(
        self, word: str, args: Sequence[str], kind: str, *, child: bool = True,
    ) -> Iterator[Decision | None]:
        raise NotImplementedError

    def _after_theirs(self, real: str, path: str, text: str, name: str, args: Sequence[str]) -> str:
        raise NotImplementedError

    def _sourced(self, text: str, name: str, args: Sequence[str]) -> None:
        raise NotImplementedError

    def _is_own(self, word: str) -> bool:
        raise NotImplementedError

    def _make(self, args: Sequence[str]) -> Iterator[Decision | None]:
        raise NotImplementedError

    def _included(self, match: re.Match[str]) -> str:
        raise NotImplementedError

    def _interpreter(
        self, name: str, args: list[str],
    ) -> Iterator[Decision | None]:
        raise NotImplementedError

    def _code(
        self, name: str, text: str, rest: Sequence[str], args: Sequence[str], *, path: str | None = None,
    ) -> Iterator[Decision | None]:
        raise NotImplementedError

    def _imported(self, name: str, text: str, path: str | None) -> Iterator[Decision | None]:
        raise NotImplementedError

    def _import(self, name: str, folder: str, module: str) -> Iterator[Decision | None]:
        raise NotImplementedError

    def _module(self, name: str, args: Sequence[str]) -> Iterator[Decision | None]:
        raise NotImplementedError

    def _environment(self, name: str, args: Sequence[str]) -> Iterator[Decision | None]:
        raise NotImplementedError

    def _is_archive(self, word: str) -> bool:
        raise NotImplementedError

    def _in_staging(self) -> bool:
        raise NotImplementedError

    def _without_drafts(self, text: str) -> str:
        raise NotImplementedError

    def _strict(
        self, name: str, args: Sequence[str], *, known: bool | None = None, here: bool = True,
    ) -> Iterator[Decision | None]:
        raise NotImplementedError

    def _is_there(self, word: str) -> bool:
        raise NotImplementedError

    def _is_in_closed(self) -> bool:
        raise NotImplementedError

    def _above(self, name: str, words: Iterable[str]) -> Iterator[Decision | None]:
        raise NotImplementedError

    def _copy(self, name: str, args: Sequence[str]) -> Iterator[Decision | None]:
        raise NotImplementedError

    def _note_copies(
        self, targets: Sequence[str], origins: Sequence[str], *, links: bool = False, moves: bool = False,
        perhaps: bool = False,
    ) -> None:
        raise NotImplementedError

    def _note_links(self, links: Sequence[str], origin: str, file: str, text: str | None) -> None:
        raise NotImplementedError

    def _link(self, says: str, place: str) -> Iterator[Decision | None]:
        raise NotImplementedError

    def _put(
        self, name: str, origin: str, target: str, *, whole: bool = False, deep: bool = False,
    ) -> Iterator[Decision | None]:
        raise NotImplementedError

    def _find(self, args: list[str]) -> Iterator[Decision | None]:
        raise NotImplementedError

    def _take_found_away(self, places: Iterable[str], tests: Sequence[str]) -> None:
        raise NotImplementedError

    def _fd(self, args: list[str]) -> Iterator[Decision | None]:
        raise NotImplementedError

    def _can_find(self, place: str, found_by: Callable[[str, str, int], bool]) -> bool:
        raise NotImplementedError

    def _files_here(self) -> set[str]:
        raise NotImplementedError

    def _git(self, args: list[str]) -> Iterator[Decision | None]:
        raise NotImplementedError
