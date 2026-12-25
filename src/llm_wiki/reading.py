"""What a command would show: which words of it are files, and which files a search comes to.

This is for the guard in a session of the project, where raw/ is closed for reading. Nothing here looks at the disk.
"""

from __future__ import annotations

import ast
import fnmatch
import re
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass

from llm_wiki import programs, shell

SEARCHERS = frozenset(("grep", "egrep", "fgrep", "zgrep", "ugrep", "rg", "ag", "ack"))
_ALWAYS_DEEP = frozenset(("ugrep", "rg", "ag", "ack"))
_LONGS = ("regexp", "file", "max-count", "context", "after-context", "before-context", "include", "exclude",
          "exclude-dir", "exclude-from", "label", "binary-files", "devices", "directories", "glob", "iglob", "color?",
          "colour?")
_OWN_LONGS = ("regexp", "file", "max-count", "context", "after-context", "before-context", "glob", "iglob", "type",
              "type-not", "type-add", "type-clear", "threads", "max-columns", "max-filesize", "encoding", "engine",
              "replace", "max-depth", "sort", "sortr", "color", "colors", "context-separator", "path-separator",
              "field-match-separator", "field-context-separator", "dfa-size-limit", "regex-size-limit", "ignore-file",
              "ignore", "ignore-dir", "ignore-directory", "pre", "pre-glob", "hyperlink-format", "depth")
_TAKES = {"rg": "efgtTmABCjMErd", "ag": "ABCGgmpW", "ack": "ABCgm", "ugrep": "efgtOmABCDdJK"}
_NAMES = {"l", "c", "q", "files", "files-with-matches", "files-without-match", "files-without-matches", "count",
          "count-matches", "quiet"}
_TEXTS = {"md", "markdown", "txt", "json", "yaml", "yml"}
_BRACES = re.compile(r"\{([^{}]*,[^{}]*)\}")


@dataclass(frozen=True)
class Search:
    """A search for a text, as grep and its relatives do it."""

    files: list[str]  # where it looks, and what it reads its patterns from
    deep: bool  # whether it goes through folders
    names: bool  # whether it only says which files
    wanted: list[str]  # patterns of file names, if only such files count
    left_out: list[str]  # patterns of names and folders it leaves alone
    lines: list[re.Pattern[str]] | None  # what it looks for, or None if that cannot be read
    inverts: bool  # whether it passes on the other lines

    @classmethod
    def read(cls, name: str, args: Sequence[str]) -> Search:
        own = name in {"rg", "ag", "ack"}
        found, rest = programs.options(args, _TAKES.get(name, "efmABCDd"), _OWN_LONGS if own else _LONGS)
        said = {option for option, _ in found}
        values = {option: [shell.plain(value) for each, value in found if each == option] for option in said}
        patterns = [*values.get("e", []), *values.get("regexp", [])]
        by_name = name in {"ag", "ack"} and "g" in said  # it looks for names of files, and that is their pattern
        if not patterns and not by_name and not said & {"f", "file", "files"} and rest:
            patterns, rest = [shell.plain(rest[0])], rest[1:]
        globs = [*([] if by_name else values.get("g", [])), *values.get("glob", []), *values.get("iglob", [])]
        # With --type-add a kind can mean any files.
        kinds = [*values.get("t", []), *values.get("type", [])] if name == "rg" and "type-add" not in said else []
        return cls(
            [*rest, *(value for option, value in found if option in {"f", "file"} and value)],
            name in _ALWAYS_DEEP or bool(said & {"r", "R", "recursive", "dereference-recursive"}) or (
                "recurse" in {*values.get("d", []), *values.get("directories", [])}),
            by_name or bool(said & _NAMES) or ("L" in said and name != "rg"),  # there it means: follow links
            spread([*values.get("include", []), *(text for text in globs if not text.startswith("!")),
                    *(f"*.{kind}" for kind in kinds if kind not in _TEXTS)]),
            spread([*(text[1:] for text in globs if text.startswith("!")), *(
                value for option in ("exclude", "exclude-dir", "ignore", "ignore-dir", "ignore-directory")
                for value in values.get(option, []))]),
            _expressions(name, said, patterns), bool(said & {"v", "invert-match"}))

    def finds(self, file: str) -> bool:
        """Return whether it looks into a file, given its path from the folder where the search begins."""
        return passes(file, self.wanted) and not any(leaves_out(form, file) for form in self.left_out)

    def passes_on(self, line: str) -> bool:
        """Return whether a line of its input can come out again."""
        return self.lines is None or any(form.search(line) for form in self.lines) != self.inverts


def _expressions(name: str, said: set[str], patterns: Sequence[str]) -> list[re.Pattern[str]] | None:
    """Return what a search looks for, or None if that cannot be told."""
    if not patterns or said & {"f", "file"}:
        return None
    found = []
    for pattern in patterns:
        text = pattern
        if name == "fgrep" or said & {"F", "fixed-strings"}:
            text = re.escape(pattern)
        elif name in {"grep", "zgrep"} and not said & {"E", "P", "extended-regexp", "perl-regexp"}:
            # There these signs only have a meaning behind a backslash.
            text = re.sub(r"\\?[|+?(){}]", lambda match: match[0][1:] or f"\\{match[0]}", pattern)
        if shell.UNKNOWN in text or "[:" in text or len(text) > 200:
            return None
        try:
            found.append(re.compile(text, re.IGNORECASE if said & {"i", "y", "ignore-case"} else 0))
        except re.error:
            return None
    return found


def spread(forms: Iterable[str]) -> list[str]:
    """Return patterns without braces: `*.{md,txt}` is `*.md` and `*.txt`."""
    found, todo = list[str](), [*forms]
    while todo:
        form = todo.pop(0)
        match = _BRACES.search(form) if len(found) + len(todo) < 200 else None
        if match:
            todo[:0] = [form[:match.start()] + part + form[match.end():] for part in match[1].split(",")]
        else:
            found.append(form)
    return found


def passes(file: str, wanted: Sequence[str]) -> bool:
    return not wanted or any(fnmatch.fnmatch(file if "/" in form else file.rpartition("/")[2], form.lstrip("/")) or (
        "**/" in form and fnmatch.fnmatch(file, form.replace("**/", "").lstrip("/"))) for form in wanted)


def leaves_out(form: str, file: str) -> bool:
    """Return whether a pattern names a file, or a folder it is in."""
    form = re.sub(r"(?:/\*\*?)?/*$", "", form.removeprefix("./").removeprefix("**/")).lstrip("/")
    parts = file.removeprefix("./").split("/")
    return any(fnmatch.fnmatch("/".join(parts[:count]) if "/" in form else parts[count - 1], form)
               for count in range(1, len(parts) + 1))


def not_pruned(tests: Sequence[str], reaches: Callable[[str, str, int], bool]) -> Callable[[str, str, int], bool]:
    """Return a test like programs.found_by, but without the folders that `find` was told to skip."""
    forms = [form for at, word in enumerate(tests) if word == "-prune" and tests[at + 1:at + 2] in (
        ["-o"], ["-or"], [")"]) for form in _before(tests[:at])]

    def comes_to(name: str, path: str, depth: int) -> bool:
        parts = path.split("/")
        return reaches(name, path, depth) and not any(
            fnmatch.fnmatch(parts[count - 1] if kind == "-name" else "/".join(parts[:count]), form)
            for kind, form in forms for count in range(1, len(parts) + 1))

    return comes_to


def _before(tests: Sequence[str]) -> list[tuple[str, str]]:
    """Return the tests for a name that stand right before a word of `find`: one, or some with -o in brackets."""
    group = list(tests[-2:])
    if tests[-1:] == [")"] and "(" in tests:
        start = len(tests) - 1 - tests[::-1].index("(")
        group, tests = list(tests[start + 1:-1]), tests[:start + 2]
    if tests[-3:-2] in (["!"], ["-not"]) or any(word not in {"-o", "-or"} for word in group[2::3]) or any(
            kind not in {"-path", "-wholename", "-name"} for kind in group[::3]):
        return []
    return list(zip(group[::3], group[1::3], strict=False))


# -- git ------------------------------------------------------------------------------------------------------------

_LOG = ("SGOLnl", ("author", "committer", "grep", "since", "until", "after", "before", "max-count", "skip", "date",
                   "output", "diff-filter", "src-prefix", "dst-prefix", "find-object"))
_MESSAGE = ("mFCct", ("message", "file", "author", "date", "fixup", "squash", "template", "reuse-message",
                      "reedit-message", "trailer", "cleanup", "pathspec-from-file"))
# The options with a value of each command, as letters and as words.
_WITH_VALUE: dict[str, tuple[str, tuple[str, ...]]] = {
    **dict.fromkeys(("diff", "log", "show", "whatchanged", "difftool", "diff-tree", "diff-index", "diff-files"), _LOG),
    "format-patch": (f"{_LOG[0]}ov", (*_LOG[1], "output-directory", "reroll-count", "subject-prefix")),
    "grep": ("efABCm", ("max-depth", "threads", "context", "after-context", "before-context", "max-count")),
    "blame": ("LS", ("since", "contents", "ignore-rev", "ignore-revs-file", "date")),
    "annotate": ("LS", ("since", "contents", "ignore-rev", "ignore-revs-file", "date")),
    "archive": ("o", ("output", "remote", "exec", "add-file")),
    "ls-files": ("xX", ("exclude", "exclude-from", "exclude-per-directory", "with-tree")),
    "checkout": ("bB", ("orphan", "pathspec-from-file")), "worktree": ("bB", ("reason",)),
    "restore": ("s", ("source", "pathspec-from-file")), "clean": ("e", ("exclude",)),
}
_SHOWS = frozenset(("show", "diff", "difftool", "grep", "cat-file"))
_SHOWS_ALWAYS = frozenset(("blame", "annotate", "archive", "format-patch"))
_SHOWS_PATCHES = frozenset(("log", "whatchanged", "stash", "diff-tree", "diff-index", "diff-files"))
_ONLY_NAMES = {
    "grep": {"l", "L", "c", "q", "files-with-matches", "files-without-match", "name-only", "count", "quiet"},
    "cat-file": {"s", "t", "e", "batch-check"},
}
# --check is none of them: it prints the lines that it does not like.
_ONLY_STATS = {"s", "stat", "shortstat", "numstat", "dirstat", "name-only", "name-status", "summary", "quiet",
               "no-patch", "raw", "compact-summary", "cumulative"}
_PATCH = {"p", "u", "U", "L", "W", "c", "cc", "patch", "patch-with-raw", "patch-with-stat", "unified",
          "function-context", "word-diff", "color-words", "binary"}
# These take the names of branches. A word with a / can still be a path for the others.
_BRANCHES = frozenset(("switch", "merge", "rebase", "pull", "push", "fetch", "branch", "tag", "cherry-pick", "revert"))


@dataclass(frozen=True)
class Git:
    """A command of git: the folder it is told to run in, what it does, and the paths it names."""

    folder: str | None
    what: str
    here: list[str]  # paths from the folder where it runs
    top: list[str]  # paths from the top of the repository
    unsure: set[str]  # those of `here` that can as well be the name of a commit
    shows: bool  # whether it prints text of files
    lists: bool  # whether it prints names of files

    @classmethod
    def read(cls, args: Sequence[str]) -> Git:
        rest, folder, tree = list(args), None, None
        while rest and rest[0].startswith("-"):
            option, is_there, value = rest.pop(0).partition("=")
            option = shell.plain(option)
            if option in {"-C", "-c", "--git-dir", "--work-tree", "--namespace"} and (is_there or rest):
                value = value if is_there else rest.pop(0)
                folder = value if option == "-C" and folder is None else folder
                tree = value if option == "--work-tree" else tree
        what, rest = shell.plain("".join(rest[:1])), rest[1:]
        end = next((at for at, word in enumerate(rest) if shell.plain(word) == "--"), len(rest))
        found, words = programs.options(rest[:end], *_WITH_VALUE.get(what, _MESSAGE))
        after = rest[end + 1:]
        said = {option for option, _ in found}
        if what == "grep" and not said & {"e", "f"}:  # the first word is what it looks for
            words, after = (words[1:], after) if words else (words, after[1:])
        only_names = bool(said & _ONLY_NAMES.get(what, _ONLY_STATS))
        patch = what not in _ONLY_NAMES and bool(said & _PATCH)
        here, top, unsure = list[str](), list[str](), set[str]()
        for word in [*words, *after] if what not in _BRANCHES else ():
            _sort_path(word, here, top)
        unsure |= {word for word in words if word in here}
        if what in {"log", "show"}:  # -L 1,5:file
            here += [value.rpartition(":")[2] for option, value in found if option == "L" and ":" in value]
        return cls(
            tree if folder is None else folder, what, here, top, unsure,
            what in _SHOWS_ALWAYS or (what in _SHOWS and (patch or not only_names)) or (
                what in _SHOWS_PATCHES and patch),
            what in {"ls-files", "ls-tree"} or (what in _SHOWS_PATCHES and not patch) or (
                only_names and what in {"grep", "diff", "show"}))


def _sort_path(word: str, here: list[str], top: list[str]) -> None:
    """Put a path of git to those from the folder it runs in, or to those from the top. Some are neither."""
    text = shell.plain(word)
    if match := re.match(r":\(([^)]*)\)|:([!^/])", text):
        magic, path = (match[1] or match[2]).split(","), text[match.end():]
        if not {"exclude", "!", "^"} & {*magic}:
            (top if {"top", "/"} & {*magic} else here).append(path)
        return
    revision, colon, path = text.partition(":")
    if colon and not revision:  # :path and :0:path are what was added last
        path = re.sub(r"^[0-3]:", "", path)
    if colon and path:
        (here if path.startswith(("./", "../")) else top).append(shell.quoted(path))
    else:
        here.append(word)


def left_out(args: Sequence[str]) -> list[str]:
    """Return the paths that git leaves alone: `:!folder` and `:(exclude)folder`."""
    return [match[1] for match in (re.fullmatch(r":(?:[!^]|\([^)]*exclude[^)]*\))/?(.+)", shell.plain(word))
                                   for word in args) if match]


# -- code -----------------------------------------------------------------------------------------------------------

_NO_PATHS = {"replace", "sub", "subn", "write", "write_text", "writelines", "print", "startswith", "endswith", "append",
             "add_argument", "compile", "search", "match", "fullmatch", "findall", "split", "count", "index", "info"}
_QUOTED = re.compile(r"""(["'`])((?:(?!\1)[^\n\\])+)\1""")
READS = re.compile(r"open|read|\bcat\b|\bgrep\b|\blines\b|\bload|File\b", re.IGNORECASE)
_HERE = r"""(?:pathlib\.)?(?:Path\((?:["']\./?["'])?\)|Path\.cwd\(\))(?:\.(?:resolve|absolute)\(\))?"""
_HERE_AS_TEXT = r"""["']\./?["']|os\.getcwd\(\)"""
_WALK_HERE = re.compile(rf"""{_HERE}\.(?:r?glob|walk)|os\.walk\(\s*(?:{_HERE_AS_TEXT}|{_HERE})"""
                        r"""|glob\.i?glob\(\s*["'](?:\./)?\*\*""")
_NAMED_HERE = re.compile(rf"""^[ \t]*(\w+)\s*=\s*({_HERE}|{_HERE_AS_TEXT})[ \t]*(?:#.*)?$""", re.MULTILINE)
_READS_OR_RUNS = re.compile(r"\b(?:open|read\w*|exec\w*|eval|system|popen|subprocess|run|getattr|__\w+__)\b")
# What only asks for names and sizes.
_ASKS = frozenset(("listdir", "scandir", "walk", "glob", "iglob", "rglob", "iterdir", "exists", "lexists", "isfile",
    "isdir", "islink", "is_file", "is_dir", "is_symlink", "stat", "lstat", "getsize", "getmtime", "join", "joinpath",
    "Path", "PurePath", "basename", "dirname", "splitext", "relpath", "abspath", "realpath", "resolve", "absolute",
    "relative_to", "as_posix", "with_suffix", "print", "len", "sorted", "sum", "list", "set", "dict", "tuple", "str",
    "int", "float", "max", "min", "any", "all", "enumerate", "zip", "range", "round", "format", "append", "add",
    "startswith", "endswith", "strip", "split", "lower", "upper", "items", "keys", "values", "get", "Counter",
    "defaultdict", "fromtimestamp", "isoformat", "strftime", "most_common", "count", "partition", "rpartition", "map",
    "filter"))


def texts(language: str, code: str) -> list[str]:
    """Return the texts in quotes that can be paths. For Python, not those that are only compared or written."""
    if language == "python":
        try:
            tree = ast.parse(code)
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            tree = None
        if tree is not None:
            return list(_python_texts(tree))
    return [match[2] for match in _QUOTED.finditer(code)]


def _python_texts(tree: ast.AST) -> Iterator[str]:
    other: set[int] = set()
    for node in ast.walk(tree):
        parts: Iterable[ast.expr] = ()
        if isinstance(node, ast.Call):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            parts = node.args if name in _NO_PATHS else ()
        elif isinstance(node, ast.Compare):
            parts = [node.left, *node.comparators]
        other |= {id(part) for part in parts}
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in other:
            yield node.value


def only_asks(program: str) -> bool:
    """Return whether Python code only looks at names, sizes and dates of files."""
    try:
        tree = ast.parse(program)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    return not _READS_OR_RUNS.search(program) and all(
        (node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")) in _ASKS
        for node in ast.walk(tree) if isinstance(node, ast.Call))


def pieces(program: str) -> list[str]:
    """Return the texts that Python code puts behind a folder: base / "raw", join(base, "raw"), f"{base}/raw"."""
    try:
        tree = ast.parse(program)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return []
    parts: list[ast.expr] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Div, ast.Add)):
            parts += [node.left, node.right]
        elif isinstance(node, ast.JoinedStr):
            parts += node.values
        elif isinstance(node, ast.Call):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            parts += node.args if name in {"join", "joinpath", "Path", "PurePath", "glob", "rglob"} else []
    return [part.value for part in parts if isinstance(part, ast.Constant) and isinstance(part.value, str)]


def walks_here(code: str) -> list[str] | None:
    """Return the patterns of names that Python code looks for from its folder down, or None if it does not."""
    for name, folder in _NAMED_HERE.findall(code):  # ROOT = Path(".")
        code = re.sub(rf"(?<![\w.]){name}(?=\.(?:r?glob|walk)\b)|(?<=os\.walk\(){name}\b", lambda _: folder, code)  # noqa: B023 - used at once
    if not _WALK_HERE.search(code):
        return None
    ends = re.findall(r"""(?:endswith\(\(?|suffix\s*==)\s*["'](\.\w+)["']""", code)
    forms = [form.rpartition("/")[2] for form in re.findall(r"""glob\(\s*["']([^"'\n]*)["']""", code)]
    return [f"*{end}" for end in ends] or forms
