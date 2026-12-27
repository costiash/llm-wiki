"""Pure helper functions for path matching, shell/script parsing, and output modeling."""

from __future__ import annotations

import contextlib
import functools
import glob
import itertools
import os
import re
import signal
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path

from llm_wiki import programs, shell
from llm_wiki.guard.model import _ANYTHING, _MIXED, _NOTHING, _OR, _ROUND, _Piece, _TimeUpError
from llm_wiki.guard.tables import (
    _ADDRESS,
    _BEFORE_COMMAND,
    _CLASS,
    _INTERPRETERS,
    _LEAVES_OUT,
    _MAX_SCRIPT,
    _MAX_WAYS,
    _PACKAGES,
    _SHELLS,
    _STARTS,
    _TURNS,
    _WRAPPERS,
)
from llm_wiki.shell import UNKNOWN


def _max_files() -> int:
    from llm_wiki import guard  # noqa: PLC0415 - read live value so tests can monkeypatch guard._MAX_FILES

    return guard._MAX_FILES  # noqa: SLF001


def _hard_seconds() -> float:
    from llm_wiki import guard  # noqa: PLC0415 - read live value so tests can monkeypatch guard._HARD_SECONDS

    return guard._HARD_SECONDS  # noqa: SLF001


def _find_files(pattern: str) -> Iterator[str]:
    from llm_wiki import guard  # noqa: PLC0415 - read live value so tests can monkeypatch guard._files

    return guard._files(pattern)  # noqa: SLF001


@contextlib.contextmanager
def _in_time() -> Iterator[None]:
    """Stop what is done here when the time is up, wherever it is. Without an answer the hook blocks the call."""
    def stop(*_: object) -> None:
        raise _TimeUpError

    try:
        old = signal.signal(signal.SIGALRM, stop)
    except ValueError:  # only the main thread can do this
        yield
        return
    try:
        signal.setitimer(signal.ITIMER_REAL, _hard_seconds())
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)

def _repository(folder: str) -> str:
    """Return what `git rev-parse --show-toplevel` prints in a folder."""
    path = Path(_followed(folder))
    with contextlib.suppress(OSError):  # a folder this user may not read
        return next((str(above) for above in (path, *path.parents) if (above / ".git").exists()), UNKNOWN)
    return UNKNOWN

def _followed(path: str) -> str:
    """Return os.path.realpath, also where a link may not be read."""
    try:
        return os.path.realpath(path)
    except (OSError, ValueError):  # ValueError: a zero byte stands in it, which is our sign for something unknown
        return os.path.normpath(path)

def _files_below(folder: str, but: str) -> Iterator[str]:
    """Yield files and folders below a folder, without those of packages and of `but`. If there are many, some."""
    seen = 0
    for place, folders, files in os.walk(folder):
        front = place[len(folder.rstrip("/")) + 1:]
        folders[:] = [name for name in folders if name not in _PACKAGES and f"{place.rstrip('/')}/{name}" != but]
        yield from (f"{front}/{name}" if front else name for name in (*folders, *files))
        seen += 1 + len(files) // 10
        if seen > _max_files() // 2:
            yield f"{front}/{UNKNOWN}"
            return

def _with_dots(pattern: str) -> list[str]:
    """Return the patterns that find with a dot in front of a name what the shell finds after `shopt -s dotglob`."""
    parts = [[part, f".{part}"] if re.match(r"[*?\[]", part) else [part] for part in pattern.split("/")]
    return ["/".join(chosen) for chosen in itertools.islice(itertools.product(*parts), _MAX_WAYS)]

def _files(pattern: str) -> Iterator[str]:
    """Return the files a pattern of the shell stands for, with the settings that find the most."""
    text = _CLASS.sub("?", pattern).replace("[^", "[!")
    # What stood in quotes is no pattern.
    plain = "".join(letter if shell.plain(letter) == letter else glob.escape(shell.plain(letter)) for letter in text)
    return glob.iglob(plain, recursive=True)  # noqa: PTH207

def _can_be(pattern: str, file: str, *, anywhere: bool) -> bool:
    """Return whether a file whose name is known only in part can fit a pattern. In doubt it can."""
    begins, ends = file.partition(UNKNOWN)[0], file.rpartition(UNKNOWN)[2]
    if "/" in ends and not shell.pattern(pattern.rpartition("/")[2]).fullmatch(ends.rpartition("/")[2]):
        return False
    pattern = _unescaped(pattern)
    first = shell.plain(re.split(r"[*?\[]|[@+!]\(", pattern, maxsplit=1)[0])
    last = shell.plain(re.split(r"[*?\])]", pattern)[-1])
    if not (ends.endswith(last) or last.endswith(ends)):
        return False
    if not begins.startswith(first):
        return first.startswith(begins) and (anywhere or begins.rpartition("/")[0] == first.rpartition("/")[0])
    # A * does not go past a slash, but ** does.
    return "/" not in begins[len(first):] or glob.has_magic(pattern.rpartition("/")[0]) or "**" in pattern

def _unescaped(pattern: str) -> str:
    """Undo glob.escape."""
    return re.sub(r"\[([*?[])\]", r"\1", pattern)

@functools.lru_cache(maxsize=64)
def _told(text: str) -> str:
    """Return a script without what it only says to people. A web address can hold any word."""
    return _ADDRESS.sub(" ", text)

def _kind(text: str) -> str | None:
    """Return the program that runs a script, or None for one that is not known. Without a #! line it is the shell."""
    match = re.match(r"#!\s*(?:\S*/)?(?:env\s+(?:-\S+\s+)*)?(?:\S*/)?([\w.-]+)", text)
    if match is None or match[1] in _SHELLS:
        return "sh"
    return match[1] if _interpreter(match[1]) or match[1].endswith("awk") else None

def _is_script(path: str, text: str | None) -> bool:
    """Return whether a file is meant to run, as far as one can see."""
    return text is not None and (text.startswith("#!") or os.access(path, os.X_OK) or bool(
        re.search(r"\.(?:\w*sh|py|pl|rb|[cm]?[jt]s|php|lua|awk|mk)$", path)))

def _opened(word: str) -> list[str]:
    """Return the patterns that a program makes of a word that stood in quotes, or just the word."""
    plain = shell.plain(word)
    if word == "*" or not re.search(r"[*?\[{]|[+@!]\(", plain) or re.search(r"\s", plain):
        return [word]
    forms = shell.braces(shell.choices(plain))
    return [form for form in forms if glob.has_magic(form) or form != plain] or [word]

def _not_left_out(args: Sequence[str]) -> list[str]:
    """Return arguments without those that say what a program leaves alone."""
    rest, todo = list[str](), list(args)
    while todo:
        word = todo.pop(0)
        if re.match(r"--(?:ignore|exclude)", shell.plain(word)):
            todo = todo[1 if _LEAVES_OUT.fullmatch(shell.plain(word)) else 0:]
        elif not re.fullmatch(r"!.*|[\w@.-]+:[\w:.-]*\*[\w:*.-]*", shell.plain(word)):  # `run-s "build:*"`: tasks
            rest.append(word)
    return rest

def _slice(way: Sequence[str], word: str) -> list[str]:
    """Return the part of an array that "${name[@]:1:2}" stands for, or all of it if nobody can count in it."""
    _, left_out, count = shell.list_part(word) or ("", 0, None)
    end = None if count is None else left_out + count
    if not _is_vague(way[:left_out if end is None else end]):
        way = way[left_out:end]
    return [text for text in way if text or not isinstance(text, shell.Many)]

def _is_vague(way: Iterable[str]) -> bool:
    """Return whether a list holds a word that stands for several, so that nobody can count in it."""
    return any(isinstance(word, shell.Many) for word in way)

def _many(text: str) -> str:
    """Return a text as one word. If it is not known to the end, it can be more."""
    return shell.Many(shell.quoted(text)) if UNKNOWN in text else shell.quoted(text)

def _like(word: str, text: str) -> str:
    return shell.Many(text) if isinstance(word, shell.Many) else text

def _fields(line: str, splits: str, count: int = 0) -> list[str]:
    """Cut a line as `read` does: at every sign in `splits`, but at spaces only once. `count`: into so many parts."""
    if UNKNOWN in splits:
        return [UNKNOWN]
    spaces = "".join(letter for letter in splits if letter in " \t\n")
    others = "".join(letter for letter in splits if letter not in " \t\n")
    line = line.strip(spaces) if spaces else line
    if not splits or count == 1:
        return [line]
    space = f"[{re.escape(spaces)}]" if spaces else "(?!)"
    sign = f"{space}*[{re.escape(others)}]{space}*|{space}+" if others else f"{space}+"
    parts = re.split(sign, line, maxsplit=max(count - 1, 0))
    if others and len(parts) == count and sum(letter in others for letter in parts[-1]) == 1:
        parts[-1] = parts[-1].rstrip(others)
    return parts

def _xargs_words(text: str, *, whole: bool = False) -> list[str]:
    """Cut a text as xargs does. It has quotes and backslashes of its own. `whole`: only at the end of the line."""
    word = r"""(?:"[^"\n]*"|'[^'\n]*'|\\.|[^\\"' \t\n]%s)+""" % ("|[ \t]" if whole else "")
    if re.fullmatch(rf"\s*(?:{word}\s*)*", text, re.DOTALL) is None:
        return [UNKNOWN]
    return [re.sub(r"""["]([^"]*)["]|'([^']*)'|\\(.)""", lambda match: next(
        part for part in match.groups() if part is not None), found.strip(" \t") if whole else found)
        for found in re.findall(word, text, re.DOTALL)]

def _with_braces(word: str) -> str:
    """Return a word in which {} counts, also when it stood in quotes."""
    return word.replace(shell.quoted("{"), "{").replace(shell.quoted("}"), "}")

def _changes_files(name: str, args: Sequence[str]) -> bool:
    """Return whether a program that the guard does not know is surely told to change files."""
    words = {shell.plain(arg) for arg in args}
    if words & {"--check", "--dry-run", "--diff"}:
        return False
    return name in {"sd", "black", "isort"} or bool(words & {"--write", "--fix", "--in-place", "--inplace"}) or (
        name in {"perl", "ruby"} and any(re.match(r"-[a-zA-Z0-9]*i", word) for word in words)) or (
        name in {"prettier", "gofmt", "goimports", "shfmt"} and "-w" in words)

def _fd_command(args: Sequence[str]) -> int:
    """Return where the command stands that `fd` is told to run, or how many arguments there are."""
    starts = {"-x", "-X", "--exec", "--exec-batch"}
    return next((number for number, arg in enumerate(args) if arg in starts), len(args))

def _read_fd(args: Sequence[str]) -> tuple[list[tuple[str, str]], list[str]]:
    return programs.options(args[:_fd_command(args)], "etEdjcSo", (
        "extension", "type", "exclude", "max-depth", "min-depth", "exact-depth", "threads", "color", "size", "owner",
        "changed-within", "changed-before", "base-directory", "max-results", "search-path", "format"))

def _fd_places(found: Sequence[tuple[str, str]], words: Sequence[str]) -> list[str]:
    return [value for option, value in found if option in {"base-directory", "search-path"}] or list(words[1:]) or ["."]

def _scripts(text: str) -> list[str]:
    """Return the forms that a script can have. One without a line in it does nothing.

    Lines in any order can make a broken script. Then the rounds of the loop, one after the other, say more.
    """
    parts = text.split(_OR)
    rounds = [part.replace(_ROUND, "") for part in parts if part.startswith(_ROUND)]
    if rounds:
        others = [part.replace(_MIXED, "") for part in parts if not part.startswith(_ROUND)]
        whole = [part for part in others if _is_whole(part)]
        parts = [*whole, *(["".join(rounds)] if len(whole) < len(others) else []), *rounds]
    return [part for part in dict.fromkeys(part.replace(_MIXED, "") for part in parts) if part.strip()] or [""]

def _is_whole(text: str) -> bool:
    """Return whether a shell can read a script to its end."""
    try:
        shell.parse(text, unknown=True)
    except shell.UnreadableError:
        return False
    return True

def _forms(text: str) -> list[str]:
    """Return the forms that a text can have."""
    return list(dict.fromkeys(form for part in text.split(_OR) if not part.startswith(_ROUND) for form in (
        _turned(part.replace(_MIXED, "")) if _MIXED in part else [part])))

def _whole_text(text: str) -> _Piece:
    """Return what is printed when a text is passed on. A shell can get it, so what one round adds counts as well."""
    rounds = [part.replace(_ROUND, "") for part in text.split(_OR) if part.startswith(_ROUND)]
    return frozenset([*_forms(text), *rounds])

def _turned(text: str) -> list[str]:
    """Return a text with its lines in other orders, so that each of them stands in every place once."""
    lines = text.splitlines()
    if len(lines) <= _TURNS:
        return ["".join(f"{line}\n" for line in (*lines[at:], *lines[:at])) for at in range(max(len(lines), 1))]
    each = dict.fromkeys(re.sub(r"[^/]+(/?)$", rf"{UNKNOWN}\1", line) for line in lines)
    return [text, "".join(f"{line}\n" for line in each)]

def _cut(text: str, sign: str) -> list[str]:
    """Cut a text into lines, or at another sign. Without one, zero bytes are meant, or what stands for them here."""
    parts = re.split(f"[\n{shell.ZERO}]", text) if sign in {"", UNKNOWN, shell.ZERO} else text.split(sign)
    return parts if parts[-1] else parts[:-1]

def _some_lines(name: str, args: Sequence[str], text: str) -> list[str]:
    """Return what `head`, `tail`, `sort` or `uniq` can make of a text."""
    lines = text.splitlines(keepends=True)
    number = re.fullmatch(r"(?:-n ?)?-?([-+]?)(\d+)", " ".join(args)) if args else re.fullmatch("()(10)", "10")
    if name in {"head", "tail"} and number and UNKNOWN not in text:
        count = int(number[2])
        if name == "head":
            return ["".join(lines[:-count or None] if number[1] == "-" or "-n -" in " ".join(args) else lines[:count])]
        return ["".join(lines[max(count - 1, 0):] if number[1] == "+" else lines[-count:] if count else [])]
    if name == "uniq" and not args and UNKNOWN not in text:
        return ["".join(line for line, _ in itertools.groupby(lines))]
    orders = [*_turned(text), *_turned("".join(dict.fromkeys(lines)))]
    return orders if name == "sort" and UNKNOWN not in text else [*orders, *lines]

def _values_from(pieces: Iterable[_Piece]) -> frozenset[str]:
    """Return all that the output made of these pieces can be."""
    found = _NOTHING
    for piece in pieces:
        found = frozenset(before + text for before in found for text in piece)
        if len(found) > _MAX_WAYS or sum(map(len, found)) > _MAX_SCRIPT:
            return _ANYTHING
    return found

def _text_from(pieces: Iterable[_Piece]) -> str:
    """Return an output as one text, with all the forms that it can have."""
    pieces = list(pieces)
    values = _values_from(pieces)
    if values is not _ANYTHING and sum(map(len, values)) < _MAX_SCRIPT:
        return _OR.join(sorted(values))
    text = "".join(piece if len(forms) == 1 else f"{piece}\n" for forms in pieces for piece in sorted(forms))
    return text if len(text) <= _MAX_SCRIPT else UNKNOWN

def _printf(args: Sequence[str]) -> str:
    """Return what printf prints."""
    def one(match: re.Match[str]) -> str:
        if match[0] == "%%":
            return "%"
        word = rest.pop(0) if rest else ""
        return word if match[0] in {"%s", "%d", "%i"} else shell.unescape(word) if match[0] == "%b" else UNKNOWN

    if not args:
        return ""
    form, rest = shell.unescape(args[0]), list(args[1:])
    found = ""
    while True:
        count = len(rest)
        found += re.sub(r"%(?:%|[^%a-zA-Z]*[a-zA-Z])", one, form)
        if not rest or len(rest) == count or len(found) > _MAX_SCRIPT:
            return found

def _as_word(word: str) -> str:
    """Return a word that has been read in a form that can be read again."""
    return "".join("\\" + shell.plain(letter) if shell.plain(letter) != letter or letter in "'\"$`;&|()<>#!" else letter
                   for letter in word)

def _as_path(path: str) -> str:
    """Return a path out of a program as a word, in which only a ~ in front has a meaning."""
    return "~" + shell.quoted(path[1:]) if path.startswith("~") else shell.quoted(path)

def _interpreter(name: str) -> bool:
    return re.sub(r"[\d.]+$", "", name) in _INTERPRETERS

def _shell_call(args: Sequence[str]) -> tuple[bool, list[str]]:
    """Return whether a shell gets its commands as an argument, and what follows its options."""
    todo, inline, reads = list(args), False, False
    while todo and re.match(r"-|[+].", todo[0]):
        word = todo.pop(0)
        if word in {"--rcfile", "--init-file"}:
            todo = todo[1:]
        elif word in {"-", "--"}:
            break
        elif not word.startswith("--"):
            inline = inline or (word[0] == "-" and "c" in word)
            reads = reads or (word[0] == "-" and "s" in word)
            todo = todo[len(re.findall("[oO]", word)):]
    return inline, ["-s", *todo] if reads and not inline else todo

def _started(name: str, args: Sequence[str]) -> list[str]:  # noqa: C901, PLR0912 - one step per kind of word
    """Return the command behind `poetry run` and the like, or nothing if there is none that can be told."""
    words, takes = _STARTS[name]
    rest, seen = list(args), not words
    if name == "uv" and list(map(shell.plain, rest[:2])) == ["tool", "run"]:
        rest = rest[1:]
    while rest:
        word = shell.plain(rest[0])
        if seen and name == "uv" and word in {"-m", "--module", "-s", "--script", "-"}:
            return ["python3", *(["-m", *rest[1:]] if word in {"-m", "--module"} else rest[word != "-":])]
        if word == "--":
            rest = rest[1:]
            break
        if word in {"-c", "--call", "--command", "--shell-mode"}:
            return []
        if word.startswith("-"):
            rest = rest[2 if word in takes.split() else 1:]
        elif seen:
            break
        elif word in words.split():
            seen, rest = True, rest[1:]
        else:
            return []
    if name in {"mise", "direnv", "aws-vault"}:  # the tool or the folder stands before it
        rest = rest[rest.index("--") + 1:] if "--" in rest else rest[1:] if name != "mise" else rest
    if not rest or not seen:
        return []
    first = shell.plain(rest[0])
    if name == "hatch":
        first = re.sub(r"^[\w.+-]+:(?=\w)", "", first)
    elif name in {"npx", "bunx", "pnpx", "pnpm", "npm", "yarn", "uv", "uvx"} and "/" not in first[1:]:
        first = re.sub(r"(?<=\w)@[\w.^~-]+$", "", first)
    return [*(["python3"] if name == "uv" and re.search(r"\.py[wz]?$", first) else []),
            rest[0] if first == shell.plain(rest[0]) else shell.quoted(first), *rest[1:]]

def _without_task(name: str, args: Sequence[str]) -> list[str]:
    """Return what follows `deno run` or `bun run`, or the arguments as they are."""
    task, rest = shell.plain("".join(args[:1])), list(args[1:])
    if task not in {"run", "eval"}:
        return list(args)
    takes = {"-c", "--config", "--import-map", "--cert", "--location", "--env-file", "--cwd", "--preload", "-r"}
    while rest and rest[0].startswith("-") and rest[0] != "-" and (name == "deno" or rest[0] not in {"-e", "-p"}):
        rest = rest[2 if rest[0] in takes else 1:]
    return ["-e", *rest] if task == "eval" else rest

def _code_call(args: Sequence[str], language: str) -> tuple[bool, str | None]:
    """Return whether Python, Perl and the like get their program as an argument, and otherwise its file."""
    todo = list(args)
    while todo:
        word = todo.pop(0)
        if word == "-r" and language == "php":
            return True, None
        if re.match("-[a-zA-Z]*[cm]" if language == "python" else r"-[a-zA-Z]*[ceEpnm]|--(?:eval|print)", word):
            return True, None
        if word in {"-W", "-X", "-r", "--require", "--import"}:
            todo = todo[1:]
        elif word == "-" or not word.startswith("-"):
            return False, word
    return False, None

def _code_of(args: Sequence[str], letters: str) -> tuple[str, list[str]]:
    """Return the code that is given as an argument, and the other arguments."""
    code_found, rest, todo = list[str](), list[str](), list(args)
    while todo:
        word = todo.pop(0)
        name, is_there, value = shell.plain(word).partition("=")
        if re.match(r"-[mM]\w", word):  # a module of Perl
            code_found.append(f"use {shell.plain(word)[2:]};")
        elif name in {"--eval", "--print"}:
            code_found.append(value if is_there else shell.plain("".join(todo[:1])))
            todo = todo[0 if is_there else 1:]
        elif match := re.match(rf"-[a-zA-Z0-9]*?[{letters}](.*)", shell.plain(word), re.DOTALL):
            code_found.append(match[1] or shell.plain("".join(todo[:1])))
            todo = todo[0 if match[1] else 1:]
        elif word == "--":
            rest += todo
            break
        elif not word.startswith("-"):
            rest.append(word)
    return "\n".join(code_found), rest

def _positional(name: str, args: Sequence[str]) -> list[str]:
    """Return the words of `flock file command` that are no options."""
    return programs.options(args, "".join(option[1] for option in _WRAPPERS[name].split() if len(option) == 2))[1]

def _unwrap(  # noqa: C901, PLR0912 - one step per kind of word
    name: str, args: Sequence[str],
) -> tuple[list[str], list[tuple[str, str]]]:
    """Return the command behind `env`, `sudo` and the like, and the options before it."""
    takes_value = set(_WRAPPERS[name].split())
    given: list[tuple[str, str]] = []
    rest, before = list(args), _BEFORE_COMMAND.get(name, 0)
    while rest:
        word = shell.plain(rest[0])
        if word == "--":
            rest = rest[1:]
            break
        if word in takes_value:
            given.append((word, rest[1] if len(rest) > 1 else UNKNOWN))
            rest = rest[2:]
        elif word.startswith("--") and not (name == "flock" and word == "--command"):
            option, _, value = word.partition("=")
            given.append((option, shell.quoted(value)))
            rest = rest[1:]
        elif word.startswith("-") and word != "-":
            if name == "flock" and word in {"-c", "--command"}:
                break
            used = 1
            for at, letter in enumerate(word[1:], start=2):
                value = rest[0][at:]
                if f"-{letter}" in takes_value:
                    if not value:
                        value, used = rest[1] if len(rest) > 1 else UNKNOWN, 2
                    given.append((f"-{letter}", value))
                    break
                given.append((f"-{letter}", value))
                if name == "xargs" and letter in "eil":  # these take what is glued to them
                    break
            rest = rest[used:]
        elif name in {"env", "sudo"} and "=" in word:
            given.append(("=", rest[0].replace(shell.quoted("="), "=")))
            rest = rest[1:]
        elif before:
            before, rest = before - 1, rest[1:]
        else:
            break
    if name == "flock" and rest[:1] in (["-c"], ["--command"]):
        rest = ["sh", "-c", *rest[1:]]
    return rest[before:] if rest[:1] != ["sh"] else rest, given

def _parts(arg: str) -> Iterator[str]:
    """Yield everything in an argument that can be a path: --into=x, -Cx, of=x and a:b hold one."""
    if ":/" not in arg or "://" in arg:  # and not a list of folders, such as PATH
        yield arg
    if "://" in arg:
        return
    if re.match(r"-[A-Za-z].", arg):
        yield arg[2:]
    if not re.search(r"\s", shell.plain(arg)):
        parts = re.split(r"[=:,\U000f003d\U000f002c]", arg)
        for part in parts[1:] if re.match("[^:,\U000f002c]*[=\U000f003d]", arg) else parts:
            if part and part != arg:
                yield part
