"""What common programs write, read off their arguments. For the guard."""

from __future__ import annotations

import functools
import itertools
import math
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field

from llm_wiki import shell
from llm_wiki.shell import UNKNOWN

_DEEP = 10  # so many variables of a makefile can stand in each other


@dataclass
class Effect:
    """What a call does besides reading."""

    writes: list[str] = field(default_factory=list)
    fills: list[str] = field(default_factory=list)  # folders it puts files into, with names nobody can tell
    runs: list[str] = field(default_factory=list)  # shell commands
    runs_input: bool = False  # it runs lines of what it reads
    unsure: bool = False  # it can write to anything it is given
    asks: bool = False  # it can change files that it finds itself


def options(args: Sequence[str], takes: str = "", longs: Sequence[str] = ()) -> tuple[list[tuple[str, str]], list[str]]:
    """Split arguments as getopt does, into (option, value) and the rest.

    `takes` are the letters with a value, `longs` the long options with one. A long option may be shortened, and comes
    back with its whole name if it is one of `longs`. One with a ? behind it has a value only after a =.
    """
    found: list[tuple[str, str]] = []
    rest: list[str] = []
    todo = list(args)
    while todo:
        word = todo.pop(0)
        text = shell.plain(word)
        if text == "--":
            return found, rest + todo
        if text.startswith("--"):
            name, is_there, _ = text[2:].partition("=")
            whole = next((long for long in longs if long.rstrip("?") == name), None) or next(
                (long for long in longs if name and long.startswith(name)), "?")
            value = word[len(name) + 3:] if is_there else todo.pop(0) if whole[-1] != "?" and todo else ""
            found.append((whole.rstrip("?") or name, value))
        elif text.startswith("-") and text != "-":
            for number, letter in enumerate(text[1:], start=2):
                if letter in takes:
                    found.append((letter, word[number:] or (todo.pop(0) if todo else UNKNOWN)))
                    break
                found.append((letter, ""))
        else:
            rest.append(word)
    return found, rest


def _of(found: Sequence[tuple[str, str]], *names: str) -> list[str]:
    return [value for name, value in found if name in names]


def _has(found: Sequence[tuple[str, str]], *names: str) -> bool:
    return any(name in names for name, _ in found)


def _sort(args: Sequence[str]) -> Effect:
    found, _ = options(args, "kotST", ("output", "key", "field-separator", "buffer-size", "temporary-directory",
                                       "compress-program", "files0-from", "parallel", "batch-size"))
    return Effect(_of(found, "o", "output"), unsure=_has(found, "compress-program"))


def _output(takes: str, *longs: str, letters: str = "o") -> Callable[[Sequence[str]], Effect]:
    """Return a reader of programs that only write where an option says."""
    def read(args: Sequence[str]) -> Effect:
        found, _ = options(args, takes, longs)
        return Effect(_of(found, *letters, *longs))

    return read


def _second_file(takes: str, *longs: str) -> Callable[[Sequence[str]], Effect]:
    return lambda args: Effect(options(args, takes, longs)[1][1:])


def _lit(args: Sequence[str]) -> Effect:
    longs = ("output", "output-dir", "image-output-dir", "format", "image-mode", "table-model", "ocr-server-url",
             "ocr-backend", "ocr-server-header", "ocr-language", "tessdata-path", "config", "from", "bind",
             "max-concurrent", "max-pages", "target-pages", "dpi", "password", "num-workers", "extension")
    found, files = options(args, "o", longs)
    folders = _of(found, "output-dir", "image-output-dir")
    if files[:1] == ["batch-parse"]:
        return Effect(files[2:], fills=files[2:])
    if files[:1] == ["models"] and files[1:2] in (["pull"], ["rm"]):
        return Effect(unsure=True)
    if files[:1] == ["screenshot"]:
        outs = _of(found, "o", "output-dir") or ["screenshots"]
        return Effect(outs, fills=outs)
    return Effect([*_of(found, "o", "output"), *folders], fills=folders, unsure=_has(found, "config"),
                  asks=_has(found, "config"))


def _files(takes: str = "", *longs: str, first: int = 0) -> Callable[[Sequence[str]], Effect]:
    """Return a reader of programs that change every file they are given, from the `first` one on."""
    return lambda args: Effect(options(args, takes, longs)[1][first:])


def _packer(args: Sequence[str]) -> Effect:
    found, files = options(args, "Sb", ("suffix",))
    return Effect() if _has(found, "c", "stdout", "to-stdout", "l", "list", "t", "test", "help", "version"
                            ) else Effect([*files, *(  # `gunzip a.sh.gz` makes a.sh
                                re.sub(r"\.(?:gz|bz2|xz|zst|lzma|Z)$", "", file) for file in files)])


def _split(args: Sequence[str]) -> Effect:
    found, files = options(args, "abnltC", ("suffix-length", "bytes", "number", "lines", "line-bytes", "filter",
                                            "separator", "additional-suffix"))
    return Effect(files[1:2] or ["x"], runs=[shell.plain(value) for value in _of(found, "filter")])


def _csplit(args: Sequence[str]) -> Effect:
    return Effect(_of(options(args, "fbn", ("prefix", "suffix-format", "digits"))[0], "f", "prefix") or ["xx"])


def _cpio(args: Sequence[str]) -> Effect:
    found, files = options(args, "FHDCEIMOR", ("file", "directory", "format", "owner"))
    if _has(found, "i", "extract"):
        return Effect() if _has(found, "t", "list") else Effect(fills=_of(found, "D", "directory") or ["."])
    return Effect([*files, *_of(found, "F", "O", "file")], fills=files)


def _chmod(args: Sequence[str]) -> Effect:
    rest = [arg for arg in args if not re.match(r"-[rwxXst]", arg)]  # `chmod -x file`
    found, files = options(rest, "", ("reference",))
    return Effect(files if _has(found, "reference") or len(rest) < len(args) else files[1:])


def _socat(args: Sequence[str]) -> Effect:
    texts = [shell.plain(arg) for arg in args]
    return Effect(unsure=True, runs=[text.partition(":")[2] for text in texts
                                     if re.match(r"(?i)(?:exec|system|shell):", text)])


def _mktemp(args: Sequence[str]) -> Effect:
    found, files = options(args, "p")
    folders = [folder for folder in _of(found, "p", "tmpdir") if folder]
    return Effect([] if folders else files, fills=folders)


_PDF_VALUES = {"-f", "-l", "-r", "-x", "-y", "-W", "-H", "-enc", "-eol", "-opw", "-upw", "-fixed", "-colspacing",
               "-rx", "-ry", "-scale-to", "-scale-to-x", "-scale-to-y", "-sz", "-jpegopt", "-tiffcompression", "-aa",
               "-aaVector", "-antialias", "-icc", "-paper", "-paperw", "-paperh", "-zoom", "-fmt", "-nup"}


def _pdf_files(args: Sequence[str]) -> list[str]:
    before = ["", *args]
    return [arg for number, arg in enumerate(args) if (arg == "-" or not arg.startswith("-"))
            and before[number] not in _PDF_VALUES]


def _pdf(args: Sequence[str]) -> Effect:
    """Read the programs that write what the last argument says, and beside the PDF if there is none."""
    files = _pdf_files(args)
    return Effect() if "-stdout" in args else Effect([file for file in files[1:] or files if file != "-"])


def _pdftoppm(args: Sequence[str]) -> Effect:
    return Effect(_pdf_files(args)[1:])


def _pdfimages(args: Sequence[str]) -> Effect:
    return Effect([] if "-list" in args else list(args[-1:]))


def _curl(args: Sequence[str]) -> Effect:
    longs = ("output", "dump-header", "cookie-jar", "trace", "trace-ascii", "stderr", "etag-save", "libcurl", "hsts",
             "alt-svc", "output-dir", "config", "data", "data-raw", "data-binary", "data-urlencode", "json", "header",
             "form", "user-agent", "request", "user", "url", "referer", "cookie", "proxy", "upload-file", "write-out",
             "max-time", "connect-timeout", "retry", "range")
    found, addresses = options(args, "oDcKXHduAeTbFmwrxQyYzCEtUP", longs)
    addresses = [shell.quoted(shell.plain(address)) for address in addresses + _of(found, "url")]
    writes = _of(found, "o", "D", "c", *longs[:10])
    if _has(found, "O", "remote-name", "remote-name-all", "J", "remote-header-name"):
        writes += [re.split(r"[?#]", address)[0].rstrip("/").rsplit("/", 1)[-1] for address in addresses]
    folders = _of(found, "output-dir")
    for text in _of(found, "w", "write-out"):
        writes += map(shell.quoted, re.findall(r"%output\{(?:>>)?([^}]*)\}", shell.plain(text)))
    hidden = _has(found, "K", "config")
    return Effect(writes, fills=folders, unsure=hidden, asks=hidden)


def _wget(args: Sequence[str]) -> Effect:
    found, addresses = options(args, "OPoaiUeTtwQlAR", ("output-document", "directory-prefix", "output-file",
                                                       "append-output", "input-file", "user-agent", "execute"))
    written = _of(found, "O", "o", "a", "output-document", "output-file", "append-output")
    folders = _of(found, "P", "directory-prefix")
    if not folders and not _has(found, "O", "output-document"):
        written += [shell.quoted(shell.plain(address)).rstrip("/").rsplit("/", 1)[-1] for address in addresses]
        folders = ["."] if _has(found, "i", "input-file", "r", "m", "recursive", "mirror", "p") else []
    return Effect([file for file in written if file != "-"], fills=folders, unsure=_has(found, "e", "execute"))


_GH_SAFE = re.compile(
    r"(?:pr|issue|search|api|auth|label|run|release|workflow|status|browse|org|project|ruleset|variable|secret|cache"
    r"|ssh-key|gpg-key)\b(?! (?:checkout|download|clone))"
    r"|repo (?:view|list|edit|create(?! .*--clone)|fork(?! .*--clone)|delete|archive|rename|set-default|deploy-key)\b"
    r"|gist (?:view|list|create|delete|edit)\b|config (?:get|list)\b|(?:extension|alias) list\b|help\b|version\b")


def _gh(args: Sequence[str]) -> Effect:
    """Titles and texts are no paths. Only what is known to stay on GitHub is let through."""
    if not args or {"--help", "--version"} & set(args) or _GH_SAFE.match(" ".join(args)):
        return Effect()
    found, words = options(args[2:], "ORpDAu", ("output", "dir", "repo", "pattern", "archive", "upstream-remote-name"))
    if list(args[:2]) in (["repo", "clone"], ["gist", "clone"]) and words:
        return Effect(fills=[words[1] if len(words) > 1 else shell.quoted(
            shell.plain(words[0]).rstrip("/").rpartition("/")[2].removesuffix(".git"))])
    if args[1:2] == ["download"]:
        return Effect(writes=_of(found, "O", "output"), fills=_of(found, "D", "dir") or (
            [] if _has(found, "O", "output") else ["."]))
    return Effect(unsure=True, asks=True)


def _tar(args: Sequence[str]) -> Effect:
    todo = list(args)
    if todo and re.fullmatch(r"[A-Za-z]+", todo[0]):  # the old form, where the values come later in one row
        letters = todo.pop(0)
        values = [letter for letter in letters if letter in "fCbTXIKLNVgF"]
        rest = todo[len(values):]
        todo = [f"-{letter}" for letter in letters if letter not in values]
        for letter, value in zip(values, args[1:], strict=False):
            todo += [f"-{letter}", value]
        todo += rest
    longs = ("file", "directory", "files-from", "exclude", "exclude-from", "transform", "strip-components",
             "to-command", "checkpoint-action", "use-compress-program", "info-script", "new-volume-script",
             "extract?", "get?", "list?", "to-stdout?", "create?", "append?", "update?", "checkpoint?", "remove-files?")
    found, _ = options(todo, "fCbTXIKLNVgF", longs)
    packers = {"gzip", "pigz", "bzip2", "pbzip2", "xz", "pixz", "zstd", "lz4", "lzma"}
    if _has(found, "to-command", "checkpoint-action", "F", "info-script", "new-volume-script", "remove-files") or any(
            shell.plain(value).split(" ")[0] not in packers for value in _of(found, "I", "use-compress-program")):
        starts = [shell.plain(value) for value in _of(found, "to-command", "checkpoint-action", "F", "info-script",
                                                      "new-volume-script", "I", "use-compress-program")]
        return Effect(runs=[re.sub("^exec=", "", start) for start in starts if not start.startswith(("dot", "echo"))],
                      fills=_of(found, "C", "directory")[-1:] or ["."] if _has(found, "x", "extract", "get") else [],
                      unsure=True)
    files = [file for file in _of(found, "f", "file") if file != "-"]
    if _has(found, "x", "extract", "get"):
        return Effect() if _has(found, "O", "to-stdout") else Effect(fills=_of(found, "C", "directory")[-1:] or ["."])
    return Effect() if _has(found, "t", "list") else Effect(files)


def _unzip(args: Sequence[str]) -> Effect:
    found, _ = options(args, "dxP")
    return Effect() if _has(found, *"lptvZcz") else Effect(fills=_of(found, "d") or ["."])


def _zip(args: Sequence[str]) -> Effect:
    found, files = options(args, "bntixPO", ("out", "output-file", "temp-path", "exclude", "include"))
    return Effect([*files[:1], *_of(found, "O", "out", "output-file")], unsure=_has(found, "m", "move", "T", "TT"))


def _patch(args: Sequence[str]) -> Effect:
    longs = ("directory", "input", "output", "reject-file", "strip", "prefix", "suffix", "fuzz")
    found, files = options(args, "dioprBzFDVgY", longs)
    written = files[:1] + _of(found, "o", "output", "r", "reject-file")
    return Effect(written) if files else Effect(written, fills=_of(found, "d", "directory") or ["."])


def _rg(args: Sequence[str]) -> Effect:
    return Effect(unsure=any(re.match(r"--pre(=|$)|--hostname-bin", arg) for arg in args))


# Programs that read, with what they write if they are told to.
EFFECTS: dict[str, Callable[[Sequence[str]], Effect]] = {
    "sort": _sort,
    "tree": _output("oLPIHT"),
    "lit": _lit,
    "liteparse": _lit,
    "trafilatura": _output("o", "output-dir", "backup-dir"),
    "iconv": _output("oft", "output"),
    "pandoc": _output("oftrwVMHABc", "output", "extract-media", "log"),
    "xmllint": _output("", "output"),
    "tee": _files(),
    "rm": _files(),
    "rmdir": _files(),
    "unlink": _files(),
    "shred": _files("ns", "iterations", "size", "random-source"),
    "touch": _files("drt", "date", "reference", "time"),
    "mkdir": _files("mZ", "mode"),
    "truncate": _files("sr", "size", "reference"),
    "chmod": _chmod,
    "chown": _files("", first=1),
    "chgrp": _files("", first=1),
    "gzip": _packer,
    "gunzip": _packer,
    "bzip2": _packer,
    "bunzip2": _packer,
    "xz": _packer,
    "unxz": _packer,
    "zstd": lambda _: Effect(unsure=True),
    "socat": _socat,
    "split": _split,
    "csplit": _csplit,
    "cpio": _cpio,
    "shuf": _output("ino", "output", "input-range", "head-count", "random-source"),
    "uniq": _second_file("fsw", "skip-fields", "skip-chars", "check-chars"),
    "xxd": _second_file("closgR"),
    "mktemp": _mktemp,
    "pdftotext": _pdf,
    "pdftohtml": _pdf,
    "pdftocairo": _pdf,
    "pdftoppm": _pdftoppm,
    "pdfseparate": _pdftoppm,
    "pdfunite": lambda args: Effect(list(args[-1:])),
    "yq": lambda args: Effect(unsure=any(re.match(r"-[a-zA-Z]*i|--in-?place", arg) for arg in args)),
    "pdfimages": _pdfimages,
    "curl": _curl,
    "wget": _wget,
    "gh": _gh,
    "tar": _tar,
    "bsdtar": _tar,
    "unzip": _unzip,
    "zip": _zip,
    "patch": _patch,
    "rg": _rg,
}


# make --------------------------------------------------------------------------------------------------------------

_RULE = re.compile(r"([^\s#=:][^#=:]*?)\s*::?(?![=:])([^;]*)(?:;(.*))?$")
_VARIABLE = re.compile(r"(?:export\s+|override\s+)?([\w.-]+)\s*(\?|\+|::?|!)?=\s*(.*)$")
_OWN = re.compile(r"[^\t#=:][^#=:]*::?\s*(?:export\s+|override\s+|private\s+)*([\w.-]+)\s*(\?|\+|::?|!)?=\s*(.*)$")
_MAX_CHOICES = 32
_ACTIONS = {"-delete", "-print", "-print0", "-ls", "-prune", "-quit", "-true"}
_TAKE_ONE = re.compile(r"-(?:[acm]?(?:min|time)|[ac]newer|newer\w*|size|type|xtype|perm|user|group|uid|gid|links|inum"
                       r"|i?lname|i?regex|regextype|fstype|samefile|used|printf|fprint0?|fls|context|(?:min|max)depth)$")
_Test = tuple[str, tuple["_Test", ...], str]  # what it is, its parts, and the pattern it compares with


def found_by(  # noqa: C901 - one step per kind of test
    tests: Sequence[str],
) -> Callable[[str, str, int], bool]:
    """Return a function that says whether `find` can come to an action with a file: its name, path and depth.

    Only what a name, a path or the depth rules out for certain does not count.
    """
    words = list(tests)

    def number(option: str, default: int) -> int:
        value = "".join(words[words.index(option) + 1:][:1]) if option in words else ""
        return int(value) if value.isdigit() else default

    least, most = number("-mindepth", 0), number("-maxdepth", 10 ** 6)

    def either() -> _Test:
        parts = [both()]
        while words and words[0] in {"-o", "-or", ","}:
            parts.append(both() if words.pop(0) != "," else ("all", (both(),), ""))
        return "or", tuple(parts), ""

    def both() -> _Test:
        parts = list[_Test]()
        while words and words[0] not in {"-o", "-or", ",", ")"}:
            if words[0] in {"-a", "-and"}:
                words.pop(0)
            else:
                parts.append(one())
        return "and", tuple(parts), ""

    def one() -> _Test:
        word = words.pop(0)
        if word in {"!", "-not"}:
            return "not", (one(),) if words else (), ""
        if word == "(":
            inner = either()
            if words:
                words.pop(0)
            return inner
        if word in {"-name", "-iname", "-path", "-ipath", "-wholename", "-iwholename"} and words:
            return word, (), words.pop(0)
        if word in {"-exec", "-execdir", "-ok", "-okdir"}:
            while words and words.pop(0) not in {";", "+"}:
                pass
            return "act", (), ""
        if _TAKE_ONE.match(word):
            del words[:1]
            return "act" if word.startswith("-f") and word != "-fstype" else "?", (), ""
        return "act" if word == "-delete" or word not in _ACTIONS else "true", (), ""

    def test(tree: _Test, name: str, path: str, reached: list[bool]) -> tuple[bool, bool]:
        """Return whether a test can be true, and whether it can be false."""
        kind, parts, form = tree
        if kind == "not":
            return (test(parts[0], name, path, reached) if parts else (True, True))[::-1]
        if kind in {"and", "or"}:
            stops, goes = False, True  # `and` goes on while it is true, `or` while it is false
            for part in parts:
                if not goes and part[0] != "all":
                    break
                yes, no = test(part, name, path, reached)
                stops, goes = (stops or (no if kind == "and" else yes)), (yes if kind == "and" else no)
            return (goes, stops) if kind == "and" else (stops, goes)
        if kind == "all":
            return test(parts[0], name, path, reached)
        if kind.startswith("-"):
            found = _matches(form, name if kind.endswith("name") and "whole" not in kind else path, kind[1] == "i")
            return found, not found or shell.UNKNOWN in form
        reached[0] = reached[0] or kind == "act"
        return True, kind != "true"

    tree = either()

    def reaches(name: str, path: str, depth: int) -> bool:
        reached = [False]
        if least <= depth <= most:
            test(tree, name, path, reached)
        return reached[0]

    return reaches


def _matches(form: str, text: str, both: bool) -> bool:  # noqa: FBT001 - for small and capital letters
    return shell.UNKNOWN in form or bool(_as_regex(form, both).fullmatch(text))


@functools.lru_cache(maxsize=256)
def _as_regex(form: str, both: bool) -> re.Pattern[str]:  # noqa: FBT001
    pattern = shell.pattern(form)
    return re.compile(pattern.pattern, re.DOTALL | re.IGNORECASE) if both else pattern


def recipes(  # noqa: C901, PLR0912, PLR0915 - one step per kind of line
    text: str, called: Sequence[str], outside: Mapping[str, str], *, wins: bool = False,
) -> list[str]:
    """Return the commands of a makefile that `make` runs for these targets, as scripts for the shell.

    A value nobody can tell becomes UNKNOWN. Words with a = are variables, as in `make all DIR=x`. `outside` are those
    of the shell, and `wins` says that they count more than those of the makefile. A variable that can have several
    values, because of `ifeq` or because a target has its own, gives a command for each of them.
    """
    given = {**(outside if wins else {}), **dict(word.split("=", 1) for word in called if "=" in word)}
    names, whole = {**outside, **given}, ".ONESHELL" in text
    several: dict[str, list[str]] = {}
    rules: dict[str, tuple[list[str], list[str]]] = {}
    first, now, deep = "", list[str](), 0
    own = set(given)  # what the shell of a line can get from here

    def give(name: str, sign: str, value: str, *, perhaps: bool, wins: bool = False) -> None:
        old = names.get(name)
        if (name in given and not wins) or (sign == "?" and old):
            return
        own.add(name)
        new = f"{old or ''} {value}" if sign == "+" else UNKNOWN if sign == "!" else value
        if perhaps:
            several.setdefault(name, [old or ""]).append(new)
        elif sign == "+" and name in several:
            several[name] = [f"{one} {value}" for one in several[name]]
        else:
            several.pop(name, None)
        names[name] = new

    lines_left = re.sub(r"\\\n[ \t]*", " ", text).split("\n")
    while lines_left:
        line = lines_left.pop(0)
        if line.startswith("\t"):
            for target in now:
                rules[target][1].append(line[1:])
        elif match := re.match(r"\s*(?:override\s+)?define\s+([\w.-]+)", line):
            body = list(itertools.takewhile(lambda one: not re.match(r"\s*endef\b", one), lines_left))
            lines_left = lines_left[len(body) + 1:]
            give(match[1], "", "\n".join(body), perhaps=deep > 0)
        elif match := _VARIABLE.match(line.strip()):
            give(match[1], match[2] or "", match[3], perhaps=deep > 0, wins=line.lstrip().startswith("override"))
        elif match := _OWN.match(line):  # target: name = value
            give(match[1], match[2] or "", match[3], perhaps=True)
        elif match := _RULE.match(line):
            now = _made(match[1], names).split()
            for target in now:
                needs, lines = rules.setdefault(target, ([], []))
                needs += _made(match[2], names).replace("|", " ").split()
                lines += [match[3]] if match[3] else []
                first = first or ("" if re.match(r"\.[^/]*$", target) or "%" in target else target)
        elif line.strip() and not line.startswith("#"):
            deep += bool(re.match(r"\s*if", line)) - bool(re.match(r"\s*endif", line))
            now = now if re.match(r"\s*(?:if|else|endif)", line) else []
    found, seen = list[str](), set[str]()
    goals = [_made(one, names) for one in several.get(".DEFAULT_GOAL", [names.get(".DEFAULT_GOAL", "")])]
    todo = [word for word in called if "=" not in word] or [goal.strip() or first for goal in goals]
    while todo:
        target = todo.pop(0)
        name = target if target in rules else next(
            (rule for rule in rules if "%" in rule and re.fullmatch(re.escape(rule).replace("%", ".+"), target)), None)
        if UNKNOWN in target:  # any of them, perhaps
            todo += [rule for rule in rules if rule not in seen]
            continue
        if name is None or target in seen:
            continue
        seen.add(target)
        needs, lines = rules[name]
        todo += needs
        automatic = {"@": target.replace("%", UNKNOWN), "<": " ".join(needs[:1]), "^": " ".join(needs),
                     "*": UNKNOWN, "?": UNKNOWN, "+": " ".join(needs)}
        for chosen in _choices(several, "\n".join(lines), names):
            bodies = [re.sub(r"(?m)^[\s@+-]+", "", _made(line, {**names, **chosen, **automatic})) for line in lines]
            now_all = {**names, **chosen}
            values = {name: _made(value, now_all) for name, value in now_all.items() if name in own}
            found += [_with_values(body, values) for body in (["\n".join(bodies)] if whole else bodies)]
    return list(dict.fromkeys(found))


def _with_values(line: str, values: Mapping[str, str]) -> str:
    """Return a line for the shell with those variables set before it that it takes from the makefile."""
    needed = [name for name in values if re.search(rf"\${{?{re.escape(name)}\b", line) and re.fullmatch(r"\w+", name)]
    return "".join(f"{name}='{values[name]}'\n" for name in needed if "'" not in values[name]) + line


def _choices(several: Mapping[str, list[str]], text: str, names: Mapping[str, str]) -> Iterator[dict[str, str]]:
    """Yield all the ways to choose a value for the variables that a text needs, directly or through others."""
    needed, todo = set[str](), [text]
    while todo:
        for name in re.findall(r"\$[({]?([\w.-]+)", todo.pop()):
            if name not in needed:
                needed.add(name)
                todo += [names.get(name, ""), *several.get(name, [])]
    used = {name: list(dict.fromkeys(several[name])) for name in needed & several.keys()}
    if math.prod(map(len, used.values())) > _MAX_CHOICES:
        yield dict.fromkeys(used, UNKNOWN)
        return
    for values in itertools.product(*used.values()):
        yield dict(zip(used, values, strict=True))


def _made(text: str, names: Mapping[str, str], deep: int = 0) -> str:
    """Return a line of a makefile with its variables filled in."""
    def one(match: re.Match[str]) -> str:
        inside = match[1] or match[2] or match[3]
        if inside == "$":
            return "$"
        if inside.startswith("wildcard "):
            return _made(inside[9:], names, deep + 1)
        if inside in {"MAKE", "CURDIR", "SHELL"}:
            return {"MAKE": "make", "CURDIR": ".", "SHELL": "sh"}[inside]
        return _made(names[inside], names, deep + 1) if inside in names and deep < _DEEP else (
            UNKNOWN if re.search(r"[^\w.-]", inside) else "")
    return re.sub(r"\$(?:\(((?:[^()]|\([^()]*\))*)\)|\{([^{}]*)\}|(.))", one, text)


# sed --------------------------------------------------------------------------------------------------------------


def sed(args: Sequence[str], read: Callable[[str], str | None] = lambda _: None) -> Effect:
    """Return what sed does. `read` returns the text of a file with a script, or None."""
    longs = ("expression", "file", "line-length", "in-place")
    glued = [arg if not re.match(r"--i[a-z-]*$", shell.plain(arg)) else f"{arg}=" for arg in args]
    # -i takes its value only when it is glued on: -i.bak, and never the next word.
    split = [part for arg in glued for part in _apart(arg)]
    found, files = options(split, "efl", longs)
    scripts = _of(found, "e", "expression")
    if not scripts and not _has(found, "f", "file"):
        scripts, files = files[:1], files[1:]
    texts = [read(file) for file in _of(found, "f", "file")]
    effect = Effect(unsure=None in texts)
    scripts += [shell.quoted(text) for text in texts if text is not None]
    if _has(found, "i", "in-place"):
        effect.writes += files
    for script in scripts:
        if not _sed_script(shell.plain(script), effect):
            effect.unsure = True
    return effect


def _apart(arg: str) -> list[str]:
    match = re.match(r"-[nErsuz]*i", shell.plain(arg))
    return [arg[:match.end()]] if match else [arg]


_SET = r"\[\^?\]?(?:\[:\w+:\]|(?!\[:\w+:\])[^]\n])*\]"  # such as [^]a-z[:digit:]]


def _sed_script(text: str, effect: Effect) -> bool:  # noqa: C901, PLR0912 - one step per command of sed
    """Collect what a script writes and runs. Returns False if it cannot be read."""
    # A part of an address that is not known is a number, because anything else would stand in the script.
    address = re.compile(rf"[\s;{{}}]*(?:(?:[\d\0]+|\$|/(?:\\.|{_SET}|[^/\\\[])*/|\\(.)(?:\\.|(?!\1).)*\1)[IM]*"
                         r"\s*(?:[,~]\s*[+~]?|(?=[^\d\0]|$)))*\s*[!\s]*", re.DOTALL)
    if text.strip() == UNKNOWN:
        return False
    at = 0
    while at < len(text):
        match = address.match(text, at)
        at = match.end() if match else at
        letter, at = text[at:at + 1], at + 1
        line = text[at:].split("\n", 1)[0]
        if letter in {"s", "y"}:
            sign, parts, made = text[at:at + 1], 0, ""
            at += 1
            while parts < 2:
                if at >= len(text):
                    return False
                part = re.compile(rf"\\.|{_SET}|." if not parts and letter == "s" else r"\\.|.",
                                  re.DOTALL).match(text, at)
                at = part.end() if part else len(text)
                made += part[0] if part and parts else ""
                parts += part is not None and part[0] == sign
            flags = re.compile(r"[gpiImM0-9]*").match(text, at)
            at = flags.end() if flags else at
            if text[at:at + 1] == "e":
                effect.runs.append(re.sub(r"\\(\D)|\\\d|&", lambda found: found[1] or UNKNOWN, made[:-1]))
                effect.runs_input = True
                return False  # what comes after this is not read
            if text[at:at + 1] == "w":
                line = text[at + 1:].split("\n", 1)[0]
                effect.writes.append(shell.quoted(line.strip()))
                at += 1 + len(line)
        elif letter in {"w", "W"}:
            effect.writes.append(shell.quoted(line.strip()))
            at += len(line)
        elif letter == "e":
            if line.strip():
                effect.runs.append(line)
            else:
                effect.runs_input = True
            at += len(line)
        elif letter in {"a", "i", "c"}:
            added = re.compile(r"(?:\\.|[^\\\n]|\\$)*", re.DOTALL).match(text, at)
            at = added.end() if added else len(text)
        elif letter in {"r", "R", "#"}:
            at += len(line)
        elif letter in {"b", "t", "T", "v", ":", "q", "Q", "l", "L"}:
            at += len(re.split(r"[;\n}]", line, maxsplit=1)[0])
        elif letter and letter not in "=dDgGhHnNpPxzF{};\n":
            return False
    return True


# awk --------------------------------------------------------------------------------------------------------------

_AWK_TOKEN = re.compile(r"""
    (?P<space>[ \t\r]+|\#[^\n]*|\\\n) | (?P<string>"(?:\\.|[^"\\])*") | (?P<name>[A-Za-z_]\w*) | (?P<number>[\d.]+)
    | (?P<sign>\|\||&&|>>|>=|<=|==|!=|\|&|[-+*/%^]=|\+\+|--|.|\n)""", re.VERBOSE | re.DOTALL)
_AWK_REGEX = re.compile(r"/(?:\\.|\[(?:\\.|[^]\\])*\]|[^/\\\n])+/")


def awk(args: Sequence[str], read: Callable[[str], str | None] = lambda _: None) -> Effect:
    """Return what awk does. `read` returns the text of a file with a program, or None."""
    prints = ("dump-variables?", "pretty-print?", "profile?", "debug?")
    found, files = options(args, "fFvieEl", ("file", "field-separator", "assign", "include", "source", "load", *prints))
    texts = [read(file) for file in _of(found, "f", "file")]
    if None in texts or _has(found, "i", "include", "E", "l", "load", "o", "d", "p", "D",
                             *(name[:-1] for name in prints)):
        return Effect(unsure=True)
    effect = Effect()
    values = dict(shell.plain(value).split("=", 1) for value in _of(found, "v", "assign") if "=" in shell.plain(value))
    values = {name: value for name, value in values.items() if not any(
        shell.plain(file).startswith(f"{name}=") for file in files)}
    given = [*_of(found, "e", "source"), *(shell.quoted(text) for text in texts if text is not None)]
    for program in given or files[:1]:
        _awk_program(shell.plain(program), effect, values)
    return effect


def _awk_program(text: str, effect: Effect, values: Mapping[str, str]) -> None:  # noqa: C901, PLR0912 - one step per kind of token
    """Collect the files that `print >` writes and the commands that `|` and system() run."""
    tokens: list[tuple[str, str]] = []
    at = 0
    while at < len(text):
        before = tokens[-1] if tokens else ("sign", "")
        value = before[0] in {"string", "number"} or before[1] in {")", "]", "$"} or (
            before[0] == "name" and before[1] not in {"print", "printf", "return", "in", "case", "getline"})
        if text[at] == "/" and not value and (match := _AWK_REGEX.match(text, at)):
            tokens.append(("regex", ""))
        elif match := _AWK_TOKEN.match(text, at):
            if match.lastgroup and match.lastgroup != "space":
                tokens.append((match.lastgroup, match[0]))
        else:
            break
        at = match.end()
    if any(word in {"sub", "gsub", "gensub", "split", "getline", "function", "func", "match"} for _, word in tokens):
        values = {}  # these can change a variable
    values = {name: value for name, value in values.items() if not any(
        word == name and any(sign in {"++", "--"} or re.fullmatch(r"[-+*/%^]?=", sign) for _, sign in (
            tokens[max(at - 1, 0)], *tokens[at + 1:at + 2])) for at, (_, word) in enumerate(tokens))}
    tokens = [("string", f'"{values[word]}"') if kind == "name" and word in values and not re.search(
        r'["\\]', values[word]) else (kind, word) for kind, word in tokens]
    depth, printing = 0, None
    for number, (kind, word) in enumerate(tokens):
        if kind == "name" and word in {"print", "printf"}:
            printing = depth
        elif kind == "sign" and word in {"(", "[", "{"}:
            depth += 1
        elif kind == "sign" and word in {")", "]", "}"}:
            depth -= 1
        if kind == "sign" and word in {";", "\n", "}"}:
            printing = None
        if printing == depth and word in {">", ">>"}:
            effect.writes.append(_awk_text(tokens[number + 1:]))
        elif word in {"|", "|&"} and kind == "sign":
            into = tokens[number + 1:]
            if into[:1] == [("name", "getline")]:
                start = next((at for at in range(number - 1, -1, -1) if tokens[at][0] == "sign" and tokens[at][1] in
                              {";", "\n", "{", "}", "(", "&&", "||", "!"}), -1)
                into = tokens[start + 1:number]
            effect.runs.append(shell.plain(_awk_text(into)))
        elif kind == "name" and word == "system":
            effect.runs.append(shell.plain(_awk_text(tokens[number + 2:])))
        elif word == "@":
            effect.unsure = True


def _awk_text(tokens: Sequence[tuple[str, str]]) -> str:
    """Return the text an expression stands for, as far as it is written out."""
    parts = []
    for kind, word in tokens:
        if kind == "sign" and word in {";", "\n", "}", ")", ",", "|"}:
            break
        parts.append(shell.quoted(re.sub(r"\\(.)", r"\1", word[1:-1])) if kind == "string" else
                     "" if word == "(" else UNKNOWN)
    return re.sub(f"{UNKNOWN}+", UNKNOWN, "".join(parts)) or UNKNOWN
