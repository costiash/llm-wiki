"""Wrappers, sub-shells, interpreters, copy/find/fd/git analyzers."""

from __future__ import annotations

import contextlib
import glob
import itertools
import os
import re
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import replace
from pathlib import Path

from llm_wiki import code, programs, reading, shell
from llm_wiki.guard.helpers import (
    _as_path,
    _changes_files,
    _code_call,
    _code_of,
    _cut,
    _fd_command,
    _fd_places,
    _is_script,
    _many,
    _max_files,
    _not_left_out,
    _opened,
    _parts,
    _positional,
    _read_fd,
    _scripts,
    _shell_call,
    _unwrap,
    _whole_text,
    _with_braces,
    _without_task,
    _xargs_words,
)
from llm_wiki.guard.model import (
    _ANYTHING,
    _NOTHING,
    _NOWHERE,
    _RUNS_COMPOSED,
    _TEMPORARY,
    ASK,
    COMPOSED,
    DENY,
    MAYBE,
    WEAK,
    Decision,
    _as_script,
    _bounded,
    _fitting,
    _form,
    _join,
    _JudgeBase,
    _known,
    _State,
    _text,
    _TooMuchError,
    _Way,
)
from llm_wiki.guard.tables import (
    _ALIKE,
    _CLOSED,
    _COMMAND,
    _COPIERS,
    _EDITORS,
    _FAR,
    _GIT_COPIES,
    _GIT_QUIET,
    _GIT_READ_FORMS,
    _GIT_READS,
    _GIT_RUNS,
    _INPUT,
    _MAX_BLOCKS,
    _MENTION,
    _NAME,
    _NOBODY_KNOWS,
    _OPEN,
    _RAW_IN_SCRIPT,
    _RAW_IS_CLOSED,
    _RUNNERS,
    _STARTS,
    _SWEEPERS,
    _WITH_CODE,
    _WRITERS,
    _YOURS,
)
from llm_wiki.shell import UNKNOWN


class _ExpansionsMixin(_JudgeBase):
    def _wrapped(self, name: str, args: list[str]) -> Iterator[Decision | None]:  # noqa: C901 - one step per option
        """Judge the command behind `env`, `sudo` and the like."""
        if name == "command" and args and re.fullmatch(r"-\w*[vV]\w*", shell.plain(args[0])):
            self.prints.append(_ANYTHING)
            return
        inner, given = _unwrap(name, args)
        if name == "flock" and (lock := next((arg for arg in _positional(name, args)), None)):
            yield from self._write(lock)
        if name in {"time", "strace"}:
            yield from self._all(value for option, value in given if option in {"-o", "--output"})
        state = self.state
        if name not in {"command", "builtin", "exec"}:  # it starts a program, which changes nothing in the shell
            self.state = state.copy()
        for option, value in given:
            if option in {"-S", "--split-string"} and name == "env":
                self._again(shell.plain(value))
            elif option == "=":
                variable, _, text = value.partition("=")
                self._starts_more([variable])
                self._assign(variable, self._homes_of(text))
        handed = self.handed
        if name == "parallel":  # it hands its words to a shell
            script = " ".join(shell.plain(word) for word in itertools.takewhile(lambda word: word[:3] != ":::", inner))
            self._again(re.sub(r"\{[^{}\s]*\}", UNKNOWN, script) + f" {UNKNOWN}")
            inner = []
        elif name == "xargs":
            inner = self._xargs(inner, given)
        folders = [value for option, value in given if option in {"-C", "--chdir", "-D"} and name in {"env", "sudo"}]
        if folders:
            self.now = frozenset(shell.plain(path) for path in self._absolute(folders[-1]))
            self.variables["PWD"] = self.now
        if inner:
            prefix, self.prefix = self.prefix, [*self.prefix, *(value.partition("=")[2] for option, value in given
                                                                if option == "=")]
            self._step(inner, real=True)
            self.prefix = prefix
        self.handed = handed
        if name not in {"command", "builtin", "exec"}:
            self._share(state, self.state)
            self.state = self.other = state

    def _xargs(self, inner: list[str], given: Sequence[tuple[str, str]]) -> list[str]:
        """Return the command that `xargs` runs with all the words it reads. Those with one word are judged here."""
        state = self.state
        files = [value for option, value in given if option in {"-a", "--arg-file"}]
        texts = sorted(_whole_text((self._text_of(files) or UNKNOWN) if files else self.handed or ""))
        named = dict(given)
        some = next((named[option] for option in ("-n", "--max-args", "-L", "--max-lines") if option in named), None)
        marks = [value or "{}" for option, value in given if option in {"-I", "-i", "--replace"}]
        signs = [shell.unescape(shell.plain(value)) for option, value in given if option in {"-d", "--delimiter"}]
        self.handed = None
        count = int(some) if some and some.isdigit() else 1
        calls, said = list[list[str]](), set[str]()
        null = named.keys() & {"-0", "--null"}
        for text in texts:
            # The words of each line, or each word alone if lines do not count.
            if signs or null:
                lines = [[part] for part in _cut(text, signs[-1] if signs else "") if part]
            else:
                lines = [_xargs_words(line, whole=bool(marks)) for line in text.split("\n")] if marks or (
                    named.keys() & {"-L", "--max-lines"}) else [[word] for word in _xargs_words(text)]
            lines = [line for line in lines if line]
            words = [word for line in lines for word in line]
            if len(words) > _FAR or UNKNOWN in words:
                lines, words = [[UNKNOWN]], [UNKNOWN]
            groups = [[word] for word in words] if marks else [
                [word for line in lines[at:at + count] for word in line] for at in range(0, len(lines), count)
            ] if some else [words]
            if not inner:
                said.add("".join(f"{' '.join(group)}\n" for group in groups))
                continue
            # Without a zero byte the text is a single word. But the names from `find -print0` stand on lines here.
            groups += [[text]] if null and "\n" in text and shell.ZERO not in text else []
            for group in groups:  # one call for each, or for so many of them
                call = [*inner, *([] if marks else map(_many, group))]
                for mark in map(shell.plain, marks):
                    call = [part.replace(mark, shell.quoted(group[0])).replace(
                        shell.quoted(mark), shell.quoted(group[0])) for part in call]
                calls.append(call)
        if said:
            self.prints.append(_bounded(frozenset(said)))
        calls = list({_form(call): call for call in calls}.values())
        if len(calls) == 1:
            return calls[0]
        for call in calls:
            self.state = state.copy()
            self._step(call, real=True)
            self._share(state, self.state)
        self.state = state
        return []

    def _in_ways(self, text: str, follow: Callable[[str], None]) -> None:
        """Follow a script in each of the forms that it can have."""
        texts = _scripts(text)
        if len(texts) == 1:
            follow(texts[0])
            return
        state, ends = self.state, list[_Way]()
        for form in texts:
            self.state = self.other = state.copy()
            follow(form)
            ends.append(self._after())
        self.state = _join(*(ok for ok, _ in ends)) or _NOWHERE
        self.other = _join(*(fail for _, fail in ends))

    def _again(self, script: str, *, child: bool = True, args: Sequence[str] = (), strange: bool = False) -> None:
        """Judge commands that stand inside this one.

        `child`: they run in a shell of their own. `strange`: perhaps they are no commands, so only a refusal counts.
        """
        mark, state, lenient = len(self.found), self.state, self.lenient
        try:
            tree, unclear = shell.parse(script, unknown=True)
            self.named = self.named or any(_NAME.search(part) for part in unclear)
            if child:
                inside = self._for_child(state)
                if args:
                    self._set_args(inside, [args[1:]], shell.plain(args[0]))
                self.lenient = 0
                self._share(state, self._whole(tree, inside))
            else:
                ok, self.other = self._run(tree, state)
                self.state = ok or _NOWHERE
        except shell.UnreadableError:
            if not strange:
                raise
        finally:
            self.lenient = lenient
            if child:
                self.state = self.other = state
        if strange:
            self.found[mark:] = [replace(decision, kind=DENY if decision.kind == DENY else WEAK)
                                 for decision in self.found[mark:] if decision.kind != ASK]

    def _for_child(self, state: _State) -> _State:
        """Return what a new shell gets: variables and functions that are exported, and no aliases or arrays."""
        inside = replace(state.copy(), strict=False, aliases={}, lists={})
        inside.functions = {name: found for name, found in state.functions.items() if name in self.exported}
        for name in self._changed() - {"PWD", "OLDPWD", "IFS"}:
            if name not in self.exported and not name.startswith("#"):
                inside.variables[name] |= _NOTHING
        return inside

    def _shell(self, name: str, args: Sequence[str]) -> Iterator[Decision | None]:
        """Judge `sh -c text`, `sh file`, `source file` and a shell that reads its commands."""
        inline, rest = (False, list(args)) if name in {"source", "."} else _shell_call(args)
        front = list(itertools.takewhile(lambda arg: re.match(r"[-+]\w", arg), map(shell.plain, args)))
        if name not in {"source", "."} and any("n" in word for word in front) and all(
                re.fullmatch(r"-[nvxeu]+", word) for word in front):
            self.prints.append(_ANYTHING)
            return  # it only checks the grammar
        if {"--rcfile", "--init-file"} & {arg.partition("=")[0] for arg in args}:
            yield Decision(ASK, "this makes a shell run a file first that the command does not show")
        if inline:
            self._again(shell.plain(rest[0]) if rest else "", args=rest[1:] or [name])
        elif rest and self._is_launcher(rest[0]):
            yield self._launcher([shell.plain(arg) for arg in rest[1:]])
        elif rest and rest[0] != "-s":
            if self._runs_a_draft(rest[0] if "/" in rest[0] else f"./{rest[0]}"):
                yield Decision(DENY, "drafts are text; nothing in .work/ is run as a program")
            else:
                yield from self._script(rest[0], rest[1:], "sh", child=name not in {"source", "."})
        elif not {"--version", "--help"} & set(args):
            self._in_ways(UNKNOWN if self.handed is None else self.handed, lambda text: self._again(
                text, args=["sh", *rest[1:]]))

    def _script(
        self, word: str, args: Sequence[str], kind: str, *, child: bool = True,
    ) -> Iterator[Decision | None]:
        """Judge a script like the lines that stand in it."""
        text, path = self._text_of([word]), shell.plain(word)
        if text is None and "/" not in path and (own := self._on_new_path(path)):
            word, path = shell.quoted(own), own
            text = self._text_of([word])
        shown = path.replace(UNKNOWN, "…")
        if text is None or UNKNOWN in path:
            self.prints.append(_ANYTHING)
            if UNKNOWN not in path and not self.unsure and not any(map(os.path.lexists, self._paths(word))):
                return  # there is no such file, and nothing here can have made it
            yield Decision(COMPOSED if UNKNOWN in path or self.theirs else ASK, f"what `{shown}` does cannot be read")
            yield from self._strict(path.rsplit("/", 1)[-1], args, known=False)
            return
        if kind != "sh":
            self.prints.append(_ANYTHING)
            if kind.endswith("awk"):
                yield from self._effect("awk", args, programs.awk([shell.quoted(_as_script(text))]))
            else:
                yield from self._interpreter(kind, [word, *args])
            return
        real = text if path in _INPUT else next(self._real(path) for path in self._paths(word))
        if real in self.open:
            return
        self.open.append(real)
        state, returns, done = self.state, self.returns, False
        name = min(self._homes_of(word))
        self.returns = [] if child else [[]]
        try:
            text = text if child or path in _INPUT else self._after_theirs(real, path, text, name, args)
            with self._in_theirs(None if self._is_own(word) else path, _as_script(text), args):
                try:
                    if child:
                        self._in_ways(text, lambda form: self._again(form, args=[shell.quoted(name), *args]))
                    else:
                        self._in_ways(text, lambda form: self._sourced(form, name, args))
                except shell.UnreadableError as error:
                    self.found.append(Decision(COMPOSED, f"the script `{shown}` cannot be checked: {error}"))
                    self.state = self.other = state
                done = True
        finally:
            self.open.pop()
            self.returns = returns
            if not done:  # it was too much: what is known so far has to do
                self.state = self.other = state

    def _after_theirs(self, real: str, path: str, text: str, name: str, args: Sequence[str]) -> str:
        """Follow the old part of a file that got new lines at its end, such as ~/.bashrc. Return the new ones."""
        before = _text(real)
        if not before or text == before or not text.startswith(before):
            return text
        with self._in_theirs(path, before, args):
            self._sourced(before, name, args)
        if self.state is _NOWHERE:
            self.state = self.other or _NOWHERE
        return text[len(before):]

    def _sourced(self, text: str, name: str, args: Sequence[str]) -> None:
        """Follow the lines of a file in the shell at hand. The arguments are $1 and so on in it, if there are any."""
        state, self.state = self.state, self.state.copy()
        self.state.variables["BASH_SOURCE"] = frozenset({name})
        if args:
            self._set_args(self.state, [args])
        before = self.state.lists.get("@")
        self._again(text, child=False)
        ok = _join(None if self.state is _NOWHERE else self.state, *self.returns[0])
        fail = _join(self.other, *self.returns[0])
        for after in {id(way): way for way in (ok, fail) if way is not None}.values():
            after.variables.pop("BASH_SOURCE", None)
            if "BASH_SOURCE" in state.variables:
                after.variables["BASH_SOURCE"] = state.variables["BASH_SOURCE"]
        if args:  # they go away again, unless the file has set others
            ok, fail = (after if after is None or after.lists.get("@") != before else self._with_args_of(state, after)
                        for after in (ok, fail))
        self.state, self.other = ok or _NOWHERE, fail

    def _is_own(self, word: str) -> bool:
        """Return whether the command itself writes a file."""
        paths = [self._real(path) for path in self._paths(word)]
        return shell.plain(word) in _INPUT or self._stands_for_new(word, paths) or any(
            _known(self.state.files, end) != _text(end) for path in paths for end in self._ends(path))

    def _make(self, args: Sequence[str]) -> Iterator[Decision | None]:
        """Judge the lines of a makefile that a call runs."""
        found, names = programs.options(args, "fCIojlW", ("file", "makefile", "directory"))
        wins = any(option in {"e", "environment-overrides"} for option, _ in found)
        folders = [value for option, value in found if option in {"C", "directory"}]
        state = self.state
        self.state = state.copy()
        for folder in folders:
            self.now = frozenset(shell.plain(path) for path in self._absolute(folder))
        named = [value for option, value in found if option in {"f", "file", "makefile"}]
        files = named or [name for name in ("GNUmakefile", "makefile", "Makefile") if self._text_of([name]) is not None]
        files = files if named else files[:1]
        forms = [""]
        for file in files:
            whole = (UNKNOWN if self.handed is None else self.handed) if file == "-" else self._text_of([file])
            forms = [f"{before}\n{form}" for before in forms for form in _scripts(whole or "")][:_MAX_BLOCKS]
        for _ in range(_ALIKE):
            found_more = [re.subn(r"(?m)^(-?)s?include[ \t]+(.+)$", self._included, form) for form in forms]
            forms = [form for form, _ in found_more]
            if not any(count for _, count in found_more):
                break
        text = "\n".join(forms).strip("\n")
        if not text:
            yield from self._strict("make", args)
        elif UNKNOWN in text:
            yield Decision(COMPOSED, "the command changes this makefile, so its lines cannot be checked")
        else:
            outside = {name: next(iter(values)) if len(values) == 1 else UNKNOWN
                       for name, values in self.variables.items()}
            lines = list(dict.fromkeys(line for form in forms for line in programs.recipes(
                form, list(map(shell.plain, names)), outside, wins=wins)))
            own = "-" in files or any(map(self._is_own, files))
            with self._in_theirs(None if own else shell.plain(files[0]), "\n".join(lines)):
                try:
                    for line in lines:
                        self._again(line)
                except shell.UnreadableError as error:
                    self.found.append(Decision(COMPOSED, f"a line of the makefile cannot be checked: {error}"))
        self._share(state, self.state)
        self.state = self.other = state

    def _included(self, match: re.Match[str]) -> str:
        """Return what `include file` brings into a makefile."""
        text = self._script_of([shell.quoted(word) for word in match[2].split()])
        if text is None and not match[1] and "$" in match[2]:
            self.found.append(Decision(MAYBE, "this makefile gets lines from a file that cannot be read"))
        return text or ""

    def _interpreter(  # noqa: C901, PLR0911, PLR0912, PLR0915 - one step per way to give a program
        self, name: str, args: list[str],
    ) -> Iterator[Decision | None]:
        """Judge Python, Perl and the like, with the program they are given."""
        bare = re.sub(r"[\d.]+$", "", name)
        if {"--version", "-V", "--help", "-h"} & set(map(shell.plain, args[:1])):
            return
        if name in {"uv", "uvx"}:
            if args[:1] == ["venv"]:
                yield from self._environment(name, args[1:])
            else:
                yield from self._strict(name, args)
            return
        if bare == "bun" and args[:1] == ["x"]:
            self._step(["bunx", *args[1:]], real=True)
            return
        if bare in {"bun", "deno"}:
            args = _without_task(bare, args)
        plain = [shell.plain(arg) for arg in args]
        if bare in _EDITORS:
            yield from self._strict(name, [arg for arg in args if not arg.startswith("-")], known=True)
            for word in re.findall(r"(?m)^[\d,$%. ]*(?:[wW]q?|e|E|edit|n|next|sp|vs|tabe\w*|args?|f|file|sav\w*)!?"
                                   r"[ \t]+(\S+)", self._handed()):
                yield from self._write(shell.quoted(word))
            if re.search(r"(?m)^[^/\n]*!", self._handed()) or UNKNOWN in self._handed():
                yield Decision(COMPOSED, _RUNS_COMPOSED)
            return
        inline, file = _code_call(args, bare)
        if bare == "python" and file is not None and self._is_archive(file) and "PYTHONPATH" not in self._changed():
            yield self._launcher(plain[args.index(file) + 1:])
            return
        module = next((at for at, arg in enumerate(plain[:3]) if re.fullmatch(r"-[a-zA-Z]*m", arg)), None)
        if bare == "python" and module is not None and all(arg.startswith("-") for arg in plain[:module]):
            yield from self._module(name, args[module + 1:])
            return
        if file is not None and file != "-" and self._runs_a_draft(file if "/" in file else f"./{file}"):
            yield Decision(DENY, "drafts are text; nothing in .work/ is run as a program")
            return
        text, rest, path = self._handed(), list(args), None
        if bare == "python" and not inline and file not in {None, "-"}:  # python3 folder
            started = f"{(file or '').rstrip('/')}/__main__.py"
            if self._text_of([started]) is not None:
                args = [*args[:args.index(file or "")], started, *args[args.index(file or "") + 1:]]
                file = started
        if inline and bare == "python":
            at = next(number for number, arg in enumerate(plain) if re.match(r"-[a-zA-Z]*c", arg))
            glued = plain[at].partition("c")[2]
            text, rest = glued or "".join(plain[at + 1:at + 2]), list(args[at + (1 if glued else 2):])
        elif inline and bare in _WITH_CODE:
            text, rest = _code_of(args, _WITH_CODE[bare])
        elif inline:
            text, rest = "\n".join(plain), []
        elif file is not None:
            rest = list(args[args.index(file) + 1:])
            if file != "-":
                text, path = self._script_of([file]) or "", file
        elif self.handed is None:
            return  # it waits for somebody to type
        if path is not None and (UNKNOWN in path or not text):
            if UNKNOWN in path:
                yield Decision(COMPOSED, _RUNS_COMPOSED)
            yield from self._strict(name, args)
            return
        whole = text if inline else (self.handed if path is None else self._text_of([path])) or text
        prefix, self.prefix = self.prefix, [*self.prefix, *(
            shell.quoted(value) for given in sorted(self._changed()) if given in self.exported
            and re.search(rf"\b{re.escape(given)}\b", whole) for value in sorted(self.variables[given]))]
        with self._in_theirs(None if path is None or self._is_own(path) else shell.plain(path), text, rest):
            self._in_ways(whole, lambda form: self._say(self._code(name, form, rest, args, path=path)))
        self.prefix = prefix

    def _code(  # noqa: C901, PLR0912 - one step per kind of thing that code can do
        self, name: str, text: str, rest: Sequence[str], args: Sequence[str], *, path: str | None = None,
    ) -> Iterator[Decision | None]:
        """Judge the text of a program that is no shell script. `rest` are the arguments it gets, `path` is its file."""
        bare = re.sub(r"[\d.]+$", "", name)
        given = [shell.plain(text) for arg in rest for text in self._matched(arg)]
        if self.project:
            forms = reading.walks_here(text) if bare == "python" and any(map(self._is_around, self.now)) else None
            self.mine = self.mine or self._may_touch(text) or (forms is not None and self.theirs is None and any(
                reading.passes(file, forms) for file in self._files_here() if "." in file.rpartition("/")[2][1:]))
            if self._code_shows_raw(bare, text, given):
                self.mine = True
                yield Decision(DENY, _RAW_IS_CLOSED) if self.theirs is None else Decision(ASK, _RAW_IN_SCRIPT)
        outside = {name: self.variables[name] for name in {*self._changed(), "HOME", "TMPDIR"} & self.variables.keys()}
        if path is not None:
            outside["__file__"] = frozenset({shell.plain(path)})
        changes = code.python(text, given, outside) if bare == "python" else None
        if changes is not None:
            yield from self._all(map(_as_path, changes.writes))
            yield from self._fill(name, map(_as_path, changes.fills))
            yield from self._above("rm", map(_as_path, changes.sweeps))
            self._take_away(map(_as_path, changes.sweeps))
            self._remember(map(_as_path, changes.writes), None)
            self._keep_below(map(_as_path, changes.fills))
            for says, place in changes.links:
                yield from self._link(_as_path(says), _as_path(place))
            return
        if UNKNOWN in text:
            yield Decision(COMPOSED, _RUNS_COMPOSED)
        if bare == "python":
            yield from self._imported(name, text, path)
        quiet = code.only_reads(bare, text)  # with -i it still changes the files it is given
        if quiet and not any(re.match(r"-\w*i", shell.plain(arg)) for arg in args):
            return
        for line in code.shell_lines(bare, text):
            with contextlib.suppress(shell.UnreadableError):
                self._again(line)
        self.unsure = True
        if code.takes_away(text):
            self._take_away(shell.quoted(word) for word in re.findall(r"""["']([^"'\s]+)["']""", text))
        # A file that it names can have another text now.
        named = [word for word in re.findall(r"""["']([^"'\s]+)["']""", text) if "/" in word or "." in word]
        self._remember([shell.quoted(word) for word in named if any(
            path in self.state.files or os.path.isfile(path)  # noqa: PTH113 - Path does not take any name
            for path in self._targets([shell.quoted(word)]))], None)
        yield from self._strict(name, args, here=not self._is_in_closed())
        if self._is_in_closed():
            yield Decision(DENY, f"`{name}` is given code that may write, and it would run inside a folder that only "
                                 "the tool writes in. Run it from the wiki's own folder")
        body = self._without_drafts(text)
        seen = body if bare == "python" else body.replace("\n", ";")  # here a name can stand without quotes
        if (_MENTION.search(seen) and (not self.project or self._may_touch(body))) or str(self.root) in body:
            yield Decision(DENY if self.theirs is None else ASK, f"`{name}` is given code that names a place in the "
                           "wiki, and nobody can tell from the text whether it writes there. Read with Read, Grep, cat "
                           "or jq, and write drafts with the Write tool")
        elif not quiet and body == text and not self._in_staging() and self.near and (
                code.walks(text) or code.places_unknown(text) or (bare in {"perl", "ruby"} and any(
                    re.match(r"-\w*[np]", arg) for arg in args)) or (
                    self.named and code.looks_outside(text))):
            yield Decision(MAYBE, f"`{name}` is given code that looks for files itself and may change them, and here "
                                  "it can find those of the wiki")

    def _imported(self, name: str, text: str, path: str | None) -> Iterator[Decision | None]:
        """Judge the files that a program imports. They run like the program."""
        above = shell.plain(path).rpartition("/")[0] or ("/" if path[0] == "/" else ".") if path else "."
        # Python looks beside the program that was started, also for what one of its modules imports.
        folders = [*(self.beside or [above, *(folder for value in self.variables.get("PYTHONPATH", ())
                                              for folder in value.split(":") if folder), "."]),
                   *code.folders(text, shell.plain(path) if path else UNKNOWN)]
        kept, self.beside = self.beside, list(dict.fromkeys(folders))
        try:
            for up, module in code.imports(text):
                for folder in self.beside if not up else [above + "/.." * (up - 1)]:
                    yield from self._import(name, folder, module)
        finally:
            self.beside = kept

    def _import(self, name: str, folder: str, module: str) -> Iterator[Decision | None]:
        """Judge a module, if it is in a folder. Of a.b.c, a and a.b are read as well."""
        parts = module.split(".") if module else []
        for count in range(1 if parts else 0, len(parts) + 1):
            for end in ("/__init__.py", ".py") if count else ("/__init__.py",):
                whole = "/".join([folder, *parts[:count]]) + end
                file = _as_path(whole if whole.startswith("~") else os.path.normpath(whole))
                text = self._text_of([file])
                if text and (self.now, file, text) not in self.imported:
                    self.imported.add((self.now, file, text))
                    if time.process_time() > self.late:
                        raise _TooMuchError
                    yield from self._interpreter(name, [file])

    def _module(self, name: str, args: Sequence[str]) -> Iterator[Decision | None]:  # noqa: C901 - one per module
        """Judge `python -m module`."""
        module, rest = shell.plain("".join(args[:1])), list(args[1:])
        places = [".", *(folder for value in self.variables.get("PYTHONPATH", ()) for folder in value.split(":")
                         if folder)]
        names = [f"{folder}/{module.replace('.', '/')}{end}" for folder in places for end in (".py", "/__main__.py")]
        own = next((file for file in map(shell.quoted, map(os.path.normpath, names)) if self._text_of([file])), None)
        if own and UNKNOWN not in module:  # a file of this folder
            for folder in map(shell.plain, places):
                yield from self._import(name, folder, module.rpartition(".")[0])
            yield from self._interpreter(name, [own, *rest])
        elif module in {"llm_wiki", "llm-wiki"}:
            yield self._launcher([shell.plain(arg) for arg in rest])
        elif module in _RUNNERS or module in _STARTS:
            self._step([module, *rest], real=True)
        elif module == "IPython":
            self._step(["ipython", *rest], real=True)
        elif module == "json.tool":
            yield from self._all(programs.options(rest, "", ("indent",))[1][1:])
        elif module in {"venv", "virtualenv"}:
            yield from self._environment(name, rest)
        elif module in {"tarfile", "zipfile"} and {"-e", "--extract"} & set(rest):
            yield from self._fill(module, [rest[-1], "."])
        elif module == "timeit":
            found, words = programs.options(rest, "nrsu", ("setup", "number", "repeat", "unit"))
            for word in [*(value for option, value in found if option in {"s", "setup"}), *words]:
                yield from self._code("python", shell.plain(word), [], [])
        elif module in {"http.server", "this", "calendar", "platform", "site"}:
            return
        else:
            yield from self._strict(name, rest)

    def _environment(self, name: str, args: Sequence[str]) -> Iterator[Decision | None]:
        """Judge a program that makes a folder with a Python of its own. What it puts there to be read is harmless."""
        yield from self._strict(name, args)
        folders = programs.options(args, "p", ("python", "prompt", "seed", "index", "upgrade-deps?"))[1]
        self._remember([f"{folder}/bin/activate" for folder in folders or [".venv"]], "")

    def _is_archive(self, word: str) -> bool:
        """Return whether a file is the llm-wiki of this wiki, which the launcher starts."""
        return self._real(f"{self.root}/.llm-wiki/llm-wiki.pyz") in map(self._real, self._paths(word))

    def _in_staging(self) -> bool:
        return all(self._unknown(f"{folder}/{UNKNOWN}") is None if UNKNOWN in folder else
                   bool(_OPEN.fullmatch(self._inside(folder) or "")) for folder in self.now)

    def _without_drafts(self, text: str) -> str:
        """Return code without the paths of drafts, which it may write."""
        if ".." in text:
            return text
        return re.sub(rf"(?:{re.escape(str(self.root))}/)?\.work/ops/[\w-]+/staging(?=[/'\"])",
                      lambda match: match[0] if self.place(f"{self.root}/{match[0]}".replace(
                          f"{self.root}/{self.root}/", f"{self.root}/")) else "", text)

    def _strict(
        self, name: str, args: Sequence[str], *, known: bool | None = None, here: bool = True,
    ) -> Iterator[Decision | None]:
        """Judge a program that may write to anything it is given, and if `here` also into its folder."""
        known = name in _WRITERS if known is None else known
        self.unsure = self.unsure or not known
        if here and not known and self._is_in_closed():
            yield Decision(DENY, f"`{name}` may write, and it would run inside a folder that only the tool writes in. "
                                 "Run it from the wiki's own folder")
        words = [part for arg in (*(args if known else _not_left_out(args)), *self.prefix) for part in _parts(arg)]
        if not known:  # it can read a pattern itself
            words = [form for word in words for form in _opened(word)]
        advice = "to read, use Read, Grep, cat or jq, or work on a copy in another folder"
        words = [word for word in words if re.search(r"[/.~*?\0]", word) or self._is_there(word)]
        before = self.dots
        self.dots = before or not known  # such a program finds hidden files, too
        judged = list(self._all(words))
        self.dots = before
        for found in judged:
            if known or found is None:
                yield found
            elif found.kind == MAYBE and self.project and _changes_files(name, args):
                yield Decision(found.kind, f"`{name}` changes the files it gets, and the command does not say which "
                                           "they are")
            elif found.kind == MAYBE:
                yield Decision(found.kind, f"{_NOBODY_KNOWS} `{name}` only reads, and the command does not say "
                                           f"which files it gets ({advice})")
            else:
                yield Decision(found.kind, f"{_NOBODY_KNOWS} `{name}` only reads, and it gets this: "
                                           f"{found.reason} ({advice})")
        yield from self._above(name, words)
        for arg in map(shell.plain, args):
            # A command for something like `watch`. A sentence is none, so only a clear one counts.
            if re.search(r"\s", arg) and _COMMAND.search(arg):
                self._again(arg, strange=True)

    def _is_there(self, word: str) -> bool:
        return self._closed(word) or any(os.path.lexists(path) for path in self._paths(word))

    def _is_in_closed(self) -> bool:
        return any(self._closed(folder) for folder in map(shell.quoted, self.now) if UNKNOWN not in folder)

    def _above(self, name: str, words: Iterable[str]) -> Iterator[Decision | None]:
        """Judge what is done to the wiki's folder as a whole, or to a folder around it."""
        asks = MAYBE if self.theirs else ASK  # `docker build .` in a script is no reason for a question
        for path in itertools.chain.from_iterable(map(self._paths, words)):
            around = self._is_around(path)
            if around and (name in _SWEEPERS or self.below):
                self.mine = True
                yield Decision(DENY if name in _SWEEPERS else asks, f"`{name}` on {path} would also reach the wiki "
                                                                   "inside it")
            if self._inside(path) == "":
                yield Decision(DENY if name in _SWEEPERS else asks, f"`{name}` may change everything in the wiki")

    def _copy(self, name: str, args: Sequence[str]) -> Iterator[Decision | None]:  # noqa: C901 - one step per option
        """Judge a program that copies, moves or links. Copying from a closed place is fine; a link to it is not."""
        found, files = programs.options(args, *_COPIERS[name])
        said = {option for option, _ in found}
        deep = bool({"parents"} & said if name == "cp" else {"R", "relative"} & said if name == "rsync" else ())
        targets = [value for option, value in found if option in {"t", "target-directory"}] or files[-1:]
        origins = files if len(files) == 1 or {"t", "target-directory"} & said else files[:-1]
        links = name == "ln" or (name == "cp" and bool({"l", "s", "link", "symbolic-link"} & said))
        if name == "install" and {"d", "directory"} & said:
            targets, origins = files, []
        writes = {"remove-source-files", "log-file", "backup-dir", "write-batch", "only-write-batch"}
        if name == "rsync" and (writes & said or any(
                option in {"e", "rsh"} and not shell.plain(value).startswith("ssh") for option, value in found)):
            yield from self._strict(name, args)
        yield from self._all(targets)
        for some, into in [([origin], [f"{target}/{origin.rpartition('/./')[2].lstrip('/')}" for target in targets])
                           for origin in origins] if deep else [(origins, targets)]:
            self._note_copies(into, some, links=links, moves=name == "mv", perhaps=bool(
                {"n", "no-clobber", "u", "update", "i", "interactive"} & said))
        if name in {"rsync", "scp"} and any(re.match(r"[^/]+:", shell.plain(origin)) for origin in origins):
            self._keep_below(targets)  # nobody knows what comes from another computer
        if "files-from" in said:
            yield from self._fill(name, targets)
        if name == "mv":
            self._take_away(origins)
        if name == "mv" or links:
            yield from self._all(origins)
            yield from self._above("mv" if name == "mv" else name, origins)
        if name == "rsync" and any(option.startswith("del") for option, _ in found):
            yield from self._above(name, targets)
            self._take_away(f"{target}/{UNKNOWN}" for target in targets)
        for target in targets:
            for origin in origins:
                if links:
                    yield from self._link(origin, target)
                yield from self._put(name, origin, target, whole=bool({"T", "no-target-directory"} & said),
                                     deep=deep)

    def _note_copies(
        self, targets: Sequence[str], origins: Sequence[str], *, links: bool = False, moves: bool = False,
        perhaps: bool = False,
    ) -> None:
        """Note what the files hold that a copy makes. `perhaps`: it leaves some of those that are there.

        `links`: they are links, and then a file is what the other one is, also later.
        """
        for target in targets:
            for origin in origins:
                last = shell.plain(origin).rstrip("/").rpartition("/")[2]
                files = [path for path in self._paths(origin) if links or not (self._is_folder(path) or any(
                    file.startswith(f"{self._real(path)}/") for file in self.state.files))]
                if len(files) != 1 or UNKNOWN in last or glob.has_magic(origin):  # a whole folder, or many
                    self._remember([target], None)
                    self._keep_below([target])
                    continue
                text = self._text_of([origin])
                ends = [self._is_folder(path) for path in self._paths(target)]  # none if the name is not known
                # A name that is not known mostly is that of a folder. But if what is copied can run, or comes from the
                # command, a name counts as that of a file and of a folder, as long as nobody can tell.
                counts = self._is_own(origin) or _is_script(files[0], text)
                into = [target] if (not all(ends) if ends else counts and not target.endswith(("/", "/."))) else []
                if counts or target.endswith("/") or not ends or any(ends):
                    into = [*into, f"{target}/{shell.quoted(last)}"]
                if not links:
                    self._remember(into, text, perhaps=perhaps, through=not moves)
                    if leads := self.follows.get(self._real(files[0])):  # it is a link, and can stay one
                        self.follows.update(dict.fromkeys(
                            [link for link in self._targets(into) if UNKNOWN not in link], leads))
                else:
                    self._keep(self._back_up(into), None, (self.state, self.other))
                    self._note_links(self._targets(into), origin, files[0], text)

    def _note_links(self, links: Sequence[str], origin: str, file: str, text: str | None) -> None:
        for link in links:
            if UNKNOWN in link:
                if not self._is_folder(file):
                    self._remember([link], text, through=False)
                continue
            end = self._real(file if origin.startswith(("/", "~")) else os.path.normpath(
                f"{os.path.dirname(link)}/{shell.plain(origin)}"))  # noqa: PTH120
            if end != link:
                self.follows[link] = tuple(dict.fromkeys([*self.follows.get(link, ()), end]))

    def _link(self, says: str, place: str) -> Iterator[Decision | None]:
        """Judge a link. What it says counts from where it stands."""
        seen = [f"{place}/{says}", f"{place}/../{says}"] if not says.startswith(("/", "~", UNKNOWN)) else [says]
        yield from self._all(seen)
        ends = [path for word in {says, *seen} for path in self._paths(word)]
        if any(self._inside(path) == "" or self._is_around(path) for path in ends):
            yield Decision(ASK, "a link to the wiki, or to a folder around it, gives its files other paths")

    def _put(
        self, name: str, origin: str, target: str, *, whole: bool = False, deep: bool = False,
    ) -> Iterator[Decision | None]:
        """Judge what a copy into the wiki's folder, or into one around it, replaces there.

        `whole`: the target gets what is in the origin. `deep`: the folders in the name of the origin are kept.
        """
        for path in self._paths(target):
            if self._inside(path) != "" and not self._is_around(path):
                continue
            if deep and UNKNOWN not in origin and not glob.has_magic(origin):
                below = shell.plain(origin).rpartition("/./")[2].lstrip("/")
                yield self.place(f"{path}/{below}")
                if self._inside(f"{path}/{below}") == "" or below in {".", ""}:
                    yield Decision(ASK, f"`{name}` may change everything in the wiki")
                continue
            last = shell.plain(origin).rsplit("/", 1)[-1]
            if whole or last in {".", "..", "~"} or UNKNOWN in last or glob.has_magic(origin) or self.below or (
                    not last and name == "rsync"):
                # Files a pattern stands for now are looked at, and the command may make more.
                for file in self._paths(origin):
                    yield self.place(f"{path}/{os.path.basename(file)}")  # noqa: PTH119
                yield Decision(ASK, f"`{name}` may write files into the wiki, and the command does not say which")
                continue
            names = [os.path.basename(file.rstrip("/")) for file in self._paths(origin)]  # noqa: PTH119
            yield from (self.place(f"{path}/{file}") for file in names)
            if any(self._inside(f"{path}/{file}") == "" or self._is_around(f"{path}/{file}") for file in names):
                yield Decision(ASK, f"`{name}` may change everything in the wiki")

    def _find(self, args: list[str]) -> Iterator[Decision | None]:
        front = re.compile(r"-[LHP]|-O\d")
        first = next((number for number, arg in enumerate(args)
                      if re.match(r"[-(!]", arg) and not front.fullmatch(arg)), len(args))
        places = [text for arg in args[:first] if not front.fullmatch(arg) for text in self._matched(arg)] or ["."]
        said = [shell.plain(arg) for arg in args[first:]]
        if {"rm", "rmdir", "mv", "-delete"} & set(said):
            self._take_found_away(places, said)
        found_by = reading.not_pruned(said, programs.found_by(said)) if self.project else programs.found_by(said)
        places = [place for place in places if self._can_find(place, found_by)] or [
            f"{_TEMPORARY}/found"]  # nothing in the wiki has such a name
        for number, arg in enumerate(args):
            if arg == "-delete":
                yield from self._all(places)
                yield from self._above("rm", places)
            elif arg.startswith(("-fprint", "-fls")):
                file = args[number + 1] if number + 1 < len(args) else UNKNOWN
                yield from self._write(file)
                self._remember([file], None)
            elif arg in {"-exec", "-execdir", "-ok", "-okdir"}:
                end = next((at for at in range(number, len(args)) if shell.plain(args[at]) in {";", "+"}), len(args))
                state = self.state
                for place in places:
                    for name in (place, f"{place}/{UNKNOWN}"):
                        self.below = name == place
                        self.state = state.copy()
                        if arg.endswith("dir"):
                            self.now = frozenset(shell.plain(path) for path in self._absolute(name))
                        inner = [word.replace(shell.quoted("{}"), "{}").replace("{}", name)
                                 for word in args[number + 1:end]]
                        if inner:
                            self._step(inner, real=True)
                            self._share(state, self.state)
                self.below = False
                self.state = self.other = state

    def _take_found_away(self, places: Iterable[str], tests: Sequence[str]) -> None:
        """Note that `find -delete` can take away folders."""
        if "-type f" in " ".join(tests):
            forms = self._targets(f"{place}/{UNKNOWN}" for place in places)
            self.emptied += forms
            for file in [file for file in self.state.files if any(_fitting(form).fullmatch(file) for form in forms)]:
                self._perhaps_empty(self.state, file)
            return
        name = "" if {"!", "-not", "-o", "-or"} & set(tests) or "-name" not in tests else (
            "".join(tests[tests.index("-name") + 1:][:1]))
        below = UNKNOWN + shell.quoted(re.sub(r"[*?]+|\[.*?\]", UNKNOWN, name))
        self._take_away([word for place in places for word in (
            f"{place}/{below}", *([] if "-mindepth" in tests else [place]))], sure=False)

    def _fd(self, args: list[str]) -> Iterator[Decision | None]:
        """Judge `fd pattern folder -x command`."""
        at = _fd_command(args)
        found, words = _read_fd(args)
        if any(option[:1] in {"x", "X"} or option.startswith("exec") for option, _ in found):  # glued to others
            yield from self._strict("fd", args, known=False)
            return
        places = _fd_places(found, words)
        inner = list(itertools.takewhile(lambda word: shell.plain(word) != ";", args[at + 1:]))
        state = self.state
        for place in places if inner else []:
            name = shell.Many(f"{place.rstrip('/') or '/'}/{UNKNOWN}")
            self.state = state.copy()
            marks = re.compile(r"\{(?:/?\.?|//)\}")
            told = [marks.sub(lambda _: name, _with_braces(word)) for word in inner]  # noqa: B023 - used at once
            self._step(told if told != [_with_braces(word) for word in inner] else [*inner, name], real=True)
            self._share(state, self.state)
        self.state = self.other = state

    def _can_find(self, place: str, found_by: Callable[[str, str, int], bool]) -> bool:
        """Return whether `find` can come to something that is not open. Its tests can rule that out."""
        paths = list(self._paths(place))
        if len(paths) != 1 or any(UNKNOWN in text for text in self._absolute(place)):
            return True
        start = self._real(paths[0])
        files = self._files_here()
        if len(files) > _max_files() * 4:
            return True
        inside = self._inside(start)
        if inside is None and not self._is_around(start):  # nothing there is the wiki's, but it can be copied into it
            return True
        front = "" if inside is not None else f"{os.path.relpath(self.root, start)}/"
        shown, whole = shell.plain(place), {f"{front}{file}".rstrip("/") for file in ("", *files)}
        if inside:
            whole = {file[len(inside):].lstrip("/") for file in files if f"{file}/".startswith(f"{inside}/")}
        elif front:  # the folders on the way to the wiki
            whole |= {str(above) for above in Path(front).parents} - {"."} | {""}
        return any(found_by(
            file.rpartition("/")[2] or os.path.basename(shown.rstrip("/")) or "/",  # noqa: PTH119
            f"{shown.rstrip('/') if file and shown != '/' else shown if not file else ''}{'/' if file else ''}{file}",
            file.count("/") + 1 if file else 0) for file in whole)

    def _files_here(self) -> set[str]:
        """Return the files and folders of the wiki, as paths from its folder, and what can be there one day."""
        if self._names is None:
            self._names = {*_CLOSED, *_YOURS, *map(str.upper, _YOURS), "CLAUDE.md", "CHARTER.md",
                           ".claude/settings.json", ".llm-wiki/installed.json"}
            for folder, folders, files in os.walk(self.root):
                front = folder[len(str(self.root)) + 1:]
                self._names |= {f"{front}/{name}" if front else name for name in (*folders, *files)}
                if len(self._names) > _max_files() * 4:
                    break
        return self._names

    def _git(self, args: list[str]) -> Iterator[Decision | None]:
        folders, number = self.now, 0
        odd = any((name.startswith("GIT_") and not _GIT_QUIET.match(name)) or name in {"EDITOR", "VISUAL"}
                  for name in self._changed())
        if odd:
            folders = folders | {str(self.root)}  # another repository than the one of the folder
        while number < len(args) and args[number].startswith("-"):
            option, is_there, value = shell.plain(args[number]).partition("=")
            if option in {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}:
                if not is_there:
                    number += 1
                    value = args[number] if number < len(args) else UNKNOWN
                if option in {"-C", "--git-dir", "--work-tree"}:
                    value = value if shell.plain(value) else "."
                    paths = frozenset(shell.plain(path) for path in self._absolute(value))
                    folders = paths if option == "-C" else folders | paths
                odd = odd or not (option == "-C" or (option == "-c" and UNKNOWN not in value and not _GIT_RUNS.match(
                    shell.plain(value))))
            else:
                odd = odd or bool(is_there) or option not in {
                    "--exec-path", "-p", "-P", "--no-pager", "--paginate", "--no-optional-locks", "--version", "--help"}
            number += 1
        what, rest = args[number:number + 1], args[number + 1:]
        takes, longs = _GIT_COPIES.get("".join(what), ("o" if what == ["archive"] else "",
                                                       ("output", "open-files-in-pager?")))
        found, files = programs.options(rest, takes, longs)
        yield from self._all(value for option, value in found
                             if option == "output" or (option == "o" and what == ["archive"]))
        if what == ["bundle"] and files[:1] == ["create"]:
            yield from self._all(files[1:2])
            return
        if what in (["clone"], ["init"]) and not odd and files:
            target = files[1] if len(files) > 1 else files[0] if what == ["init"] else re.sub(
                r"\.git/?$", "", shell.quoted(shell.plain(files[0])).rstrip("/")).rsplit("/", 1)[-1]
            here, self.now = self.now, folders
            yield from self._all([target, *(value for option, value in found if option == "separate-git-dir")])
            yield from self._put("git", target, target.rstrip("/").rpartition("/")[0] or "." if self.project else ".")
            yield from self._above("git", [target])
            if what == ["clone"]:
                self._keep_below([target])
            self.now = here
            return
        odd = odd or (what == ["grep"] and any(option in {"O", "open-files-in-pager"} for option, _ in found))
        odd = odd or any(option in {"upload-pack", "receive-pack", "exec"} for option, _ in found)
        near = self.mine if self.project else any(
            UNKNOWN in folder or self._inside(folder) is not None or self._is_around(folder) for folder in folders)
        said = " ".join(map(shell.plain, [*what, *rest]))
        self.unsure = self.unsure or bool(what and what[0] not in _GIT_READS)
        if near and (odd or (what and what[0] not in _GIT_READS and not _GIT_READ_FORMS.fullmatch(said))):
            why = "can make git run other programs" if what == ["config"] else (
                "can change files in the wiki behind the tool's back")
            yield Decision(ASK, f"`git {' '.join(map(shell.plain, args[:number + 1]))}` {why}".replace(UNKNOWN, "…"))
