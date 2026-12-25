"""Reads a Python program well enough to say which files it writes, for the guard.

Nothing is run. A program that does something this module does not know is not understood, and the guard has to judge
it by its words. What only a run could show is marked UNKNOWN in a path.
"""

from __future__ import annotations

import ast
import itertools
import os
import re
import tempfile
import warnings
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TypeVar

from llm_wiki import scopes
from llm_wiki.shell import UNKNOWN

_MAX = 60  # values of one expression
_DEEP = 40
_STEPS = 40_000  # expressions that are looked at; a program that needs more is not understood


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


_MODULES = _words("""
    os sys json re pathlib glob csv collections datetime math itertools hashlib textwrap statistics
    unicodedata string functools random time operator base64 difflib html shutil zipfile tarfile tempfile fileinput io
    yaml typing dataclasses
    argparse contextlib decimal fractions bisect heapq enum pprint traceback codecs gzip fnmatch zlib struct copy
    urllib locale calendar platform uuid ast tokenize __future__ abc types secrets binascii shlex filecmp stat
""")
# What only reads or calculates, as a function or as a method.
_HARMLESS = _words("""
    print len range sorted enumerate zip map filter min max sum abs any all int str float bool list dict set tuple
    frozenset repr iter next isinstance issubclass reversed round type input format ord chr hash id hasattr divmod bytes
    bytearray memoryview slice super vars dir callable bin hex oct pow ascii property staticmethod classmethod
    Exception ValueError RuntimeError SystemExit KeyError TypeError AssertionError OSError FileNotFoundError
    read readline readlines read_text read_bytes write writelines close flush seek tell fileno getvalue
    split rsplit splitlines join strip lstrip rstrip lower upper title capitalize casefold swapcase startswith endswith
    find rfind index rindex count encode decode isdigit isalpha isalnum isspace isupper islower isnumeric isidentifier
    isdecimal zfill ljust rjust center partition rpartition expandtabs removeprefix removesuffix translate maketrans
    format_map append extend insert pop sort reverse clear update setdefault get items keys values add discard union
    intersection difference symmetric_difference issubset issuperset most_common elements total subtract popleft
    appendleft extendleft rotate move_to_end fromkeys popitem
    loads dumps load dump safe_load safe_dump safe_load_all full_load
    compile match fullmatch search findall finditer sub subn escape group groups groupdict start end span expand
    Path PurePath PurePosixPath exists is_file is_dir is_symlink is_absolute samefile stat lstat resolve absolute
    expanduser as_posix as_uri relative_to is_relative_to with_name with_suffix with_stem joinpath glob rglob iterdir
    match readlink cwd home owner parts
    basename dirname abspath realpath normpath splitext isfile isdir islink isabs getsize getmtime getatime getctime
    lexists commonpath commonprefix relpath expandvars getcwd listdir scandir walk getenv getpid cpu_count access
    get_terminal_size fsencode fsdecode iglob fnmatch fnmatchcase
    reader DictReader writer DictWriter writerow writerows writeheader field_size_limit
    Counter defaultdict OrderedDict namedtuple deque ChainMap
    date time timedelta now today utcnow strftime strptime isoformat fromisoformat fromtimestamp utcfromtimestamp
    timestamp toordinal weekday isocalendar combine total_seconds perf_counter monotonic process_time sleep ctime gmtime
    localtime mktime timezone
    sqrt floor ceil log log2 log10 exp sin cos tan gcd isnan isclose hypot prod fsum
    chain product permutations combinations islice groupby accumulate starmap takewhile dropwhile zip_longest cycle
    repeat tee pairwise batched from_iterable
    md5 sha1 sha256 sha512 sha384 blake2b new hexdigest digest file_digest crc32
    dedent indent fill wrap shorten mean median mode stdev pstdev variance quantiles
    normalize category combining name lookup east_asian_width
    lru_cache cache partial reduce wraps cached_property cmp_to_key itemgetter attrgetter methodcaller
    choice choices shuffle sample randint random uniform seed token_hex
    b64encode b64decode hexlify unhexlify unified_diff ndiff context_diff SequenceMatcher ratio get_close_matches
    get_opcodes get_matching_blocks unescape exit
    StringIO BytesIO TextIOWrapper reconfigure
    dataclass field asdict astuple replace_fields
    ArgumentParser add_argument parse_args add_argument_group add_mutually_exclusive_group add_subparsers
    add_parser set_defaults parse_known_args print_help error
    suppress contextmanager Decimal Fraction quantize bisect_left bisect_right insort heappush heappop heapify
    nlargest nsmallest pprint pformat print_exc format_exc deepcopy pack unpack calcsize decompress
    quote unquote quote_plus unquote_plus urlparse urlsplit urlunparse urljoin urlencode parse_qs
    namelist infolist getinfo testzip getnames getmembers getmember is_zipfile is_tarfile extractfile
    literal_eval parse get_docstring disk_usage which filename lineno filelineno isfirstline cmp cmpfiles uuid4
    TypeVar NamedTuple cast auto
""")
# What changes files: the numbers of the arguments that name them, or -1 for the object of a method.
_CHANGES: dict[str, tuple[int, ...]] = {
    "write_text": (-1,), "write_bytes": (-1,), "touch": (-1,), "symlink_to": (-1,), "hardlink_to": (-1,),
    "remove": (0,), "unlink": (-1, 0), "rmdir": (-1, 0), "mkdir": (-1, 0), "makedirs": (0,), "removedirs": (0,),
    "chmod": (-1, 0), "chown": (0,), "utime": (0,), "truncate": (0,), "mkfifo": (0,), "lchmod": (-1,),
    "rename": (-1, 0, 1), "renames": (0, 1), "link": (0, 1), "symlink": (0, 1),
    "rmtree": (0,), "move": (0, 1), "copy": (1,), "copy2": (1,), "copyfile": (1,), "copymode": (1,), "copystat": (1,),
    "make_archive": (0,),
}
_FILLS = {"copytree": ("dst", 1), "unpack_archive": ("extract_dir", 1), "extractall": ("path", 0),
          "extract": ("path", 1), "copy": ("dst", 1), "copy2": ("dst", 1), "move": ("dst", 1)}
_OPENERS = _words("open ZipFile TarFile GzipFile fdopen")
_SAME = _words("""
    resolve absolute expanduser as_posix abspath realpath normpath expandvars str strip rstrip lstrip Path PurePath
    PurePosixPath sorted list set tuple reversed fspath iter
""")
_HANDS_ON = _words("fspath iter sorted list set tuple reversed str Path PurePath PurePosixPath as_posix")
_JOINS = _words("join joinpath")
_KINDS = _words("list set dict deque OrderedDict defaultdict Counter bytearray")
_NESTED = 8  # names of names, and lists in lists
_ROUNDS = 30
_Thing = TypeVar("_Thing")
_ALL = _words("chain from_iterable next enumerate zip")  # these give what is in any of their arguments
_GROWS = _words("append extend insert add appendleft extendleft update setdefault push")  # a list or the like
_GROWS_FIRST = _words("insort insort_left insort_right heappush")  # these put something into their first argument
# These only look at a list that they get, or give another one with what is in it.
_ONLY_LOOKS = _words("""
    print len range sorted enumerate zip map filter sum any all int str float bool list set tuple frozenset repr
    isinstance reversed type join format dumps chain writelines extend dump Counter islice sample choice fnmatch
    filterfalse takewhile dropwhile product permutations combinations groupby hash
""")
# These give a list or the like that is there already.
_GIVES_OLD = _words("next get setdefault pop popitem popleft max min reduce partial cast")
# What gives one text or path, and no list of them.
_ONE = _words("""
    str Path PurePath PurePosixPath joinpath join resolve absolute expanduser as_posix abspath realpath normpath strip
    rstrip lstrip lower upper replace format dirname basename with_name with_suffix with_stem getcwd cwd home gettempdir
    fspath read_text read strftime isoformat input getenv len int float round
""")
_PLAIN_BASES = _words("object Exception ValueError NamedTuple Enum IntEnum TypedDict Protocol ABC")
_HERE = "~+"  # as in a shell: the folder where the program runs
_PLACES = {"getcwd": _HERE, "cwd": _HERE, "home": "~", "gettempdir": tempfile.gettempdir()}
_TEMPORARY = _words("mkdtemp mkstemp NamedTemporaryFile TemporaryDirectory TemporaryFile mktemp gettempprefix")


class _Each(ast.expr):
    """What a loop gives, one after the other, out of `value`."""

    def __init__(self, value: ast.expr) -> None:
        super().__init__()
        self.value = value


class _Place(ast.expr):
    """What stands at one place of a pair or the like, as in `for name, title in value`."""

    def __init__(self, value: ast.expr, number: int) -> None:
        super().__init__()
        self.value, self.number = value, number


class _Put(ast.expr):
    """Something that was put into a list, or into a dictionary under a key."""

    def __init__(self, value: ast.expr, key: ast.expr | None = None) -> None:
        super().__init__()
        self.value, self.key = value, key


@dataclass
class Changes:
    writes: list[str] = field(default_factory=list)
    fills: list[str] = field(default_factory=list)  # folders that get files with names nobody knows
    sweeps: list[str] = field(default_factory=list)  # and those that go away with all that is in them
    links: list[tuple[str, str]] = field(default_factory=list)  # what a link says, and where the link is


# For code in any language: words of what may change files, and of what looks for files itself.
_MAY_CHANGE = re.compile(
    r"(?<!stdout\.)(?<!stderr\.)writ|append|unlink|remove|renam|delete|rmtree|\bmove|copy|truncate"
    r"|touch|\bfile_put|\bfopen\s*\([^\n]*,\s*['\"][rb]*[waxc+]|subprocess|retrieve|extract|\.save|mkdir|\w*link\(|\b(?:sym)?link\b|chmod|chown|\butime"
    r"|\bopen\b[^\n]*['\"][rb]*[wax+>]|\bopen\s*\(?\s*(?:my\s+)?[$A-Z]\w*\s*,(?!\s*['\"]<['\"])"
    r"|(?-i:\bFile\.(?!read|exist|basename|dirname|join|extname|expand|file|dir|size|foreach))"
    r"|system\b|\bexec|inplace|spawn|\bfork|popen|\brm|\bcp|sed -i|openSync|child_process|FileUtils|\bIO\.|`|\bqx\b"
    r"|\beval\b|__import__|importlib|\bdo\s+['\"]|\brequire\b(?!\s*\(?\s*['\"](?:node:)?(?:fs|path|json|util|os|url)['\"])"
    r"|\$\^I|\bsyscall|\bsysopen|%x|Kernel\.|^#!.*\s-\w*i|\w*link(?:Sync)?\b|runpy|ctypes|cffi|basicConfig|Handler"
    r"|\bto_\w+\(|\bsave|dump\(|connect\(|shelve|\bdbm\b|\[\s*open\s+[^\]]*\s[wa]", re.IGNORECASE)
# Calls that change a file, up to its name. It stands at the start, except in Perl's open().
_CALL = re.compile(
    r"(?:\b(?:writeFile|appendFile|copyFile|cp|rm|rmdir|unlink|rename|symlink|link|truncate|createWriteStream|mkdir"
    r"|chmod|utimes)(?:Sync)?\s*\(\s*|\b(?:unlink|rename|rmtree|make_path|mkdir|rmdir|symlink|link|truncate|copy|move)"
    r"\b\s*\(?\s*(?=[$@])|\bopen\b[^;\n]*,\s*['\"]\+?[>+]+\w*(?::[\w()-]+)?['\"]\s*,\s*"
    r"|\bFile\.(?:write|open|delete|rename|binwrite)\s*\(?\s*)(['\"]?)(\$?\w*)")
_AROUND = re.compile(r",\s*(['\"`])\.{0,2}/?\1\s*[,)]")
_SEARCHES = (r"glob|\bf?walk|opendir|\bFind\.|DirectoryIterator|listdir|scandir|iterdir|readdir|File::Find|\bDir\b"
             r"|<[\w$/.]*\*[\w$*/.]*>")
# Programs that print names of files, given as a list: ["grep", "-rl", …].
_LISTS = (r"""|['"](?:[\w./-]*/)?(?:(?:find|fd|fdfind|rg|ag|ls|tree|xargs)['"]\s*[,\])]"""
          r"""|e?grep['"]\s*,\s*\[?[^\])]*['"]-\w*[rRlL]|git['"]\s*,\s*\[?[^\])]*['"](?:ls-files|ls-tree|grep|"""
          r"""--name-only)['"])""")
_LOOKS = re.compile(_SEARCHES + _LISTS)
_WALKS = re.compile(_SEARCHES + r"|\$\^I|subprocess|os\.system|popen|\bexec|chdir|expanduser|runpy|importlib|__import__"
                    r"|stdin|<[\w$*/.]*>|\0")
_SHELL_CALL = re.compile(r"\b(?:system|exec|execSync|popen|shell_exec|passthru|spawn|check_call|check_output|run|call)"
                         r"\b\s*\(?\s*(['\"`])((?:(?!\1)[^\n])+)\1")
_ENVIRONMENT = re.compile(r"environ|getenv|\bENV\b|process\.env")
_AGAIN = "\4"  # the value of a name inside its own value
_LANGUAGES = _words("python perl ruby node nodejs php Rscript lua osascript deno bun tclsh")


def only_reads(language: str, text: str) -> bool:
    """Return whether code holds no word of something that changes files."""
    return language in _LANGUAGES and UNKNOWN not in text and not _MAY_CHANGE.search(text)


def walks(text: str) -> bool:
    """Return whether code may look for files itself."""
    return bool(_WALKS.search(text))


def places_unknown(text: str) -> bool:
    """Return whether code may change a file whose name does not stand in it."""
    for match in _CALL.finditer(text):
        name = match[2]
        if match[1]:
            continue
        given = re.findall(rf"(?<![\w.]){re.escape(name)}\s*=\s*(['\"][^'\"$`]*['\"]\s*[;,\n)])?", text)
        if not name or not given or not all(given):
            return True
    return bool(_CALL.search(text) and _AROUND.search(text))


def searches(text: str) -> bool:
    """Return whether code goes through folders itself."""
    return bool(_LOOKS.search(text))


def takes_away(text: str) -> bool:
    """Return whether code may take a folder away, or give it another name."""
    return bool(re.search(r"\brm|rename|rmtree|remove|delete|\bmove", text))


def shell_lines(language: str, text: str) -> list[str]:
    """Return the commands that code hands to a shell, as far as they stand in it as they are."""
    found = [match[2] for match in _SHELL_CALL.finditer(text)]
    if language in {"perl", "ruby", "php"}:
        found += re.findall(r"`([^`\n]+)`", text)
    return [line for line in found if not re.search(r"[$\\]|#\{|" + UNKNOWN, line)]


def looks_outside(text: str) -> bool:
    """Return whether code may get names from the variables of the shell."""
    return bool(_ENVIRONMENT.search(text))


def imports(text: str) -> list[tuple[int, str]]:
    """Return the modules a program imports. The number says how many folders up a name such as `..x` starts."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            nodes = list(ast.walk(ast.parse(text)))
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return [(0, name) for name in re.findall(r"(?:^|[;\n])\s*(?:import|from)\s+([\w.]+)", text)]
    found = [(0, name.name) for node in nodes if isinstance(node, ast.Import) for name in node.names]
    for node in nodes:
        if isinstance(node, ast.ImportFrom):
            names = [node.module or "", *(".".join(filter(None, (node.module, name.name))) for name in node.names)]
            found += [(node.level, name) for name in names]
    return list(dict.fromkeys(found))


def folders(text: str, file: str) -> list[str]:
    """Return the folders that a program adds to those where Python looks for modules. `file` is the program."""
    if "sys.path" not in text and "addsitedir" not in text:
        return []
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(text)
        added, needed = list[ast.expr](), list[ast.stmt]()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [name.name for name in node.names] if isinstance(node, ast.Import) else [node.module or ""]
                needed += [node] if all(name in {"os", "os.path", "sys", "pathlib", "site"} for name in names) else []
            elif isinstance(node, ast.Assign) and all(isinstance(target, ast.Name) for target in node.targets):
                needed.append(node)
            elif isinstance(node, (ast.Assign, ast.AugAssign)):
                target = node.targets[0] if isinstance(node, ast.Assign) else node.target
                added += [node.value] if "sys.path" in ast.unparse(target) else []
            elif isinstance(node, ast.Call) and re.fullmatch(
                    r"sys\.path\.(?:insert|append|extend)|(?:site\.)?addsitedir", ast.unparse(node.func)):
                added += node.args[-1:]
        needed.sort(key=lambda node: node.lineno)
        last = [ast.copy_location(ast.Expr(one), one) for one in added]
        reader = _Program(ast.Module([*needed, *last], []), (), {"__file__": frozenset({file})})
        return [value for one in last for value in reader.values(one.value) if UNKNOWN not in value and value]
    except (SyntaxError, ValueError, RecursionError, MemoryError, _StrangeError):
        return []


def python(
    text: str, args: Sequence[str] = (), outside: Mapping[str, frozenset[str]] | None = None,
) -> Changes | None:
    """Return what a program changes, or None if it is not understood.

    `args` are those behind its name, and `outside` the variables that the command gives it.
    """
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(text)
        return _Program(tree, args, outside or {}).changes()
    except (SyntaxError, ValueError, RecursionError, MemoryError, _StrangeError):
        return None


class _StrangeError(Exception):
    """The program does something this module does not know."""


class _Program:
    def __init__(self, tree: ast.Module, args: Sequence[str], outside: Mapping[str, frozenset[str]]) -> None:
        several = scopes.rename(tree)
        self.nodes = list(ast.walk(tree))
        self.args, self.outside = args, outside
        self.modules: dict[str, str] = {}  # the names of modules here, and which they are
        self.imported: dict[str, str] = {}  # the same for what comes out of a module
        self.given: dict[str, list[ast.expr | str]] = {}  # what each name is set to, anywhere
        self.functions: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]] = {}
        self.classes = {node.name for node in self.nodes if isinstance(node, ast.ClassDef)}
        self.known: dict[str, frozenset[str]] = {}
        self.parameters: set[str] = set()
        self.open: list[str] = []
        self.lowest = _STEPS  # the first name in `open` that was asked for again
        self.steps = 0
        self.ones: dict[tuple[bool, str], bool] = {}
        self.called = {id(node.func) for node in self.nodes if isinstance(node, ast.Call)}
        self.stored: dict[int, ast.expr] = {}  # what x[…] = … puts there
        self.unsure: set[int] = set()  # lists without a name that can get more in a way that cannot be followed
        for node in self.nodes:
            self._note(node)
        self.members = several
        self.given |= {name: [ast.Name(one, ast.Load()) for one in ones] for name, ones in several.items()}
        self._parameters()
        self._growth()
        self.ones.clear()

    def _note(self, node: ast.AST) -> None:  # noqa: C901, PLR0912 - one step per way to set a name
        if isinstance(node, ast.Import):
            for name in node.names:
                self._module(name.name)
                self.modules[name.asname or name.name.partition(".")[0]] = name.name
        elif isinstance(node, ast.ImportFrom):
            self._module(node.module or "")
            for name in node.names:
                if name.name == "*":
                    raise _StrangeError
                self.imported[name.asname or name.name] = name.name
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            self.functions.setdefault(node.name, []).append(node)
        elif isinstance(node, ast.Assign):
            first = node.targets[0]
            for target in node.targets:  # in a = b = [] both are the same list
                self._set(target, first if target is not first and isinstance(first, ast.Name) else node.value)
                self.stored.update((id(part), node.value) for part in ast.walk(target)
                                   if isinstance(part, ast.Subscript))
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)):
            if node.value is not None:
                self._set(node.target, node.value)
        elif isinstance(node, ast.AugAssign):
            self._set(node.target, ast.Constant(UNKNOWN))
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
            if isinstance(node.iter, ast.Call) and self._called(node.iter.func) == "walk" and isinstance(
                    node.target, ast.Tuple) and node.target.elts and node.iter.args:
                self._set(node.target.elts[0], node.iter.args[0])
                for part in node.target.elts[1:]:
                    self._set(part, UNKNOWN)
                self.given.setdefault(getattr(node.target.elts[0], "id", ""), []).append(
                    ast.BinOp(node.iter.args[0], ast.Div(), ast.Constant(UNKNOWN)))
            else:
                self._set(node.target, _Each(node.iter))
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if item.optional_vars is not None:
                    self._set(item.optional_vars, item.context_expr)
        elif isinstance(node, ast.Lambda):
            given = node.args
            for arg in [*given.posonlyargs, *given.args, *given.kwonlyargs, given.vararg, given.kwarg]:
                self._set(ast.Name(arg.arg if arg else ""), UNKNOWN)
        elif isinstance(node, ast.ClassDef):
            if any(self._called(base) not in _PLAIN_BASES for base in node.bases):
                raise _StrangeError
        elif type(node).__name__ in {"Match", "TryStar"}:
            raise _StrangeError

    @staticmethod
    def _module(name: str) -> None:
        if name.partition(".")[0] not in _MODULES or name == "urllib.request":
            raise _StrangeError

    def _set(self, target: ast.expr, value: ast.expr | str) -> None:
        if isinstance(target, ast.Name):
            self.given.setdefault(target.id, []).append(value)
        elif isinstance(target, (ast.Tuple, ast.List)):
            plain = not any(isinstance(part, ast.Starred) for part in target.elts)
            for number, part in enumerate(target.elts):
                self._set(part, _Place(value, number) if plain and not isinstance(value, str) else value)
        elif isinstance(target, ast.Starred):
            self._set(target.value, value)

    def _growth(self) -> None:
        """Note what is put into lists after they were made.

        If a list has only one name, that is what the name stands for. A list that was handed on can grow under any
        other name, so if anything grows that is not such a list, nobody knows what is in those that were handed on.
        """
        loose, more = False, list[tuple[str, list[ast.expr]]]()
        own: dict[str, bool] = {}
        for node in self.nodes:
            for name, new in ((name, new) for lists, new in self._grown(node) for whole in _choices(lists)
                              for name in self._names_of(whole)):
                if name not in own:
                    given = self.given.get(name, [])
                    own[name] = bool(given) and all(not isinstance(one, str) and self._is_new(one) for one in given)
                loose = loose or not own[name]
                if name:
                    more.append((name, new))
        handed = [part for node in self.nodes for kept in self._keeps(node) for part in _choices(kept)] if loose else []
        names = {name for part in handed if isinstance(part, ast.Name) and not self._is_one(part)
                 for name in self._names_of(part)}
        self.unsure = {id(part) for part in handed if isinstance(part, (ast.List, ast.Set))}
        for name, new in more:
            self.given.setdefault(name, []).extend(new)
        for name in names:
            self.given.setdefault(name, []).append(UNKNOWN)

    def _kinds(self, node: ast.expr) -> set[type]:
        """Return whether a name stands for lists or for dictionaries, or both if that cannot be told."""
        found = set[type]()
        for one in (one for name in self._names_of(node) for one in self.given.get(name, [""])):
            made = self._called(one.func) if isinstance(one, ast.Call) else ""
            if isinstance(one, (ast.Dict, ast.DictComp)) or made in {"dict", "defaultdict", "OrderedDict", "Counter"}:
                found.add(dict)
            elif isinstance(one, (ast.List, ast.ListComp)) or made in {
                    "list", "sorted", "split", "splitlines", "readlines", "glob", "listdir"}:
                found.add(list)
            else:
                return {dict, list}
        return found

    def _names_of(self, node: ast.expr | None) -> list[str]:
        """Return the names a list has at this place, or an empty one if it has none."""
        return self.members.get(node.id, [node.id]) if isinstance(node, ast.Name) else [""]

    def _grown(  # noqa: C901 - one step per way to put something in
        self, node: ast.AST,
    ) -> Iterator[tuple[ast.expr, list[ast.expr]]]:
        """Yield the lists that a part of the program puts something into, and what that is."""
        if isinstance(node, ast.Call):
            new = [*node.args, *(keyword.value for keyword in node.keywords)]
            if isinstance(node.func, ast.Attribute) and node.func.attr in _GROWS:
                whole = node.func.value
                if isinstance(whole, ast.Name) and self._called(whole) in _KINDS and new:  # list.extend(files, …)
                    whole, new = new[0], new[1:]
                yield whole, _put_by(node.func.attr, new)
            elif self._called(node.func) in _GROWS_FIRST and node.args:
                yield node.args[0], [_Put(one) for one in new[1:]]
        elif isinstance(node, ast.Attribute) and node.attr in _GROWS and isinstance(node.ctx, ast.Load):
            if id(node) not in self.called:  # it is called under another name, as in map(files.append, …)
                yield node.value, [ast.Constant(UNKNOWN)]
        elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store):
            value = self.stored.get(id(node), ast.Constant(UNKNOWN))
            if isinstance(node.slice, ast.Slice):
                yield node.value, [value]
            elif isinstance(getattr(node.slice, "value", None), int):
                yield node.value, [_Put(value, None)]
            else:  # files[n] = … or titles[name] = …
                kinds = self._kinds(node.value) if not isinstance(node.slice, (ast.Constant, ast.JoinedStr)) else {dict}
                yield node.value, [
                    _Put(value, key) for kind, key in ((dict, node.slice), (list, None)) if kind in kinds]
        elif isinstance(node, ast.AugAssign) and isinstance(node.op, (ast.Add, ast.BitOr)) and not self._is_one(
                node.value):
            yield node.target, []

    def _keeps(self, node: ast.AST) -> Iterator[ast.expr | None]:  # noqa: C901 - one step per kind of expression
        """Yield the expressions that get another name in a part of the program, or a place in something else."""
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):  # `files = []` is the only name of that list
            yield from (part for part in _choices(node.value) if isinstance(part, ast.Name))
            if isinstance(node, ast.Assign) and len(node.targets) > 1:
                yield from (target for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, (ast.Return, ast.Yield)):
            yield node.value
        elif isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            yield from node.elts
        elif isinstance(node, ast.Dict):
            yield from node.values
        elif isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            yield node.elt
        elif isinstance(node, ast.DictComp):
            yield node.value
        elif isinstance(node, ast.Lambda):
            yield node.body
        elif isinstance(node, ast.arguments):
            yield from (*node.defaults, *node.kw_defaults)
        elif isinstance(node, ast.Call) and (self._called(node.func) not in _ONLY_LOOKS or self._called(
                node.func) in self.functions):
            yield from (*node.args, *(keyword.value for keyword in node.keywords))

    def _is_new(self, node: ast.expr) -> bool:
        """Return whether an expression makes something of its own, and does not give what has a name already."""
        if isinstance(node, ast.Call):
            return self._called(node.func) not in _GIVES_OLD | self.functions.keys()
        if isinstance(node, (ast.IfExp, ast.BoolOp)):
            return all(self._is_new(part) for part in _choices(node) if part is not None)
        return isinstance(node, (ast.Constant, ast.JoinedStr, ast.BinOp, ast.List, ast.Tuple, ast.Set, ast.Dict,
                                 ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp))

    def _parameters(self) -> None:  # noqa: C901 - one step per kind of argument
        """Give the parameters of the program's own functions the values they are called with."""
        makers = {id(function): node.name for node in self.nodes if isinstance(node, ast.ClassDef)
                  for function in node.body if isinstance(function, ast.FunctionDef) and function.name == "__init__"}
        each = [(makers.get(id(one), name), [one]) for name, same in self.functions.items() for one in same]
        for name, found in each:
            calls = [node for node in self.nodes if isinstance(node, ast.Call) and (
                getattr(node.func, "id", None) == name or getattr(node.func, "attr", None) == name)]
            uses = sum(isinstance(node, (ast.Name, ast.Attribute)) and name in {
                getattr(node, "id", None), getattr(node, "attr", None)} for node in self.nodes)
            for function in found:
                places = [*function.args.posonlyargs, *function.args.args]
                shift = bool(places) and scopes.first_name(places[0]) in {"self", "cls"}
                own = {scopes.first_name(place): place.arg for place in [*places, *function.args.kwonlyargs]}
                for place in [*places, *function.args.kwonlyargs, function.args.vararg, function.args.kwarg]:
                    if place is not None:
                        self.given.setdefault(place.arg, []).extend(
                            [] if uses == len(calls) and place in places else [UNKNOWN])
                for default in [*function.args.defaults, *function.args.kw_defaults]:
                    for place in places if default is not None else []:
                        self.given[place.arg].append(default or UNKNOWN)
                self.parameters |= {place.arg for place in places}
                for call in calls:
                    if any(isinstance(arg, ast.Starred) for arg in call.args) or any(
                            keyword.arg is None for keyword in call.keywords):
                        raise _StrangeError
                    for number, arg in enumerate(call.args, start=int(shift)):
                        if number < len(places):
                            self._set(ast.Name(places[number].arg), arg)
                    for keyword in call.keywords:
                        self._set(ast.Name(own.get(keyword.arg or "", "")), keyword.value)

    # -- values ---------------------------------------------------------------------------------------------------

    def _called(self, function: ast.expr) -> str:
        """Return the last part of the name of a function."""
        if isinstance(function, ast.Attribute):
            return function.attr
        return self.imported.get(function.id, function.id) if isinstance(function, ast.Name) else ""

    def values(self, node: ast.expr) -> frozenset[str]:
        """Return what an expression of the program can be."""
        return self._values(node)

    def _name(self, name: str) -> frozenset[str]:
        if name == "__file__" and name not in self.given:
            return self.outside.get(name, frozenset({UNKNOWN}))
        if name in self.known:
            return self.known[name]
        if name in self.open:
            self.lowest = min(self.lowest, self.open.index(name))
            return frozenset({_AGAIN})
        if not self.given.get(name) or len(self.open) > _DEEP:
            return frozenset({UNKNOWN})
        around, self.lowest, place = self.lowest, _STEPS, len(self.open)
        self.open.append(name)
        found = _bounded(value for given in self.given[name]
                         for value in ({given} if isinstance(given, str) else self._values(given)))
        self.open.pop()
        if self.lowest >= place:  # nothing in it waits for a name further out
            found -= {_AGAIN}  # what a name gets from itself is nothing new, unless something was done to it
            found = found if found and _AGAIN not in "".join(found) else frozenset({UNKNOWN})
            self.known[name] = found
            self.lowest = around
        else:
            self.lowest = min(self.lowest, around)
        return found

    def _values(self, node: ast.expr) -> frozenset[str]:
        """Return what an expression can be. For a list: what can be in it."""
        self._step()
        around, self.lowest = self.lowest, _STEPS
        found = self._meaning(node)
        if self.lowest < _STEPS and not self._hands_on(node):  # something is done to a value that is not known yet
            found = frozenset({UNKNOWN})
        self.lowest = min(self.lowest, around)
        return found

    def _step(self) -> None:
        self.steps += 1
        if self.steps > _STEPS:
            raise _StrangeError

    def _hands_on(self, node: ast.expr) -> bool:
        """Return whether the values in an expression come out of it unchanged, or with something around them."""
        if isinstance(node, ast.Call):
            return self._called(node.func) in _HANDS_ON | _ALL | _JOINS and self._called(
                node.func) not in self.functions
        return not isinstance(node, ast.Attribute) and not (isinstance(node, ast.BinOp) and isinstance(
            node.op, ast.Mod))

    def _meaning(self, node: ast.expr) -> frozenset[str]:  # noqa: C901, PLR0911, PLR0912 - one step per kind
        if isinstance(node, ast.Constant):
            return frozenset({os.fsdecode(node.value) if isinstance(node.value, bytes) else str(node.value)})
        if isinstance(node, ast.Name):
            return self._name(node.id)
        if isinstance(node, ast.JoinedStr):
            return self._joined([frozenset({UNKNOWN}) if isinstance(part, ast.FormattedValue) and (
                part.format_spec or part.conversion > 0) else self._values(
                    part.value if isinstance(part, ast.FormattedValue) else part) for part in node.values], "")
        if isinstance(node, ast.BinOp):
            if isinstance(node.op, (ast.Add, ast.Div)):
                sides = [self._values(node.left), self._values(node.right)]
                whole = self._joined(sides, "/" if isinstance(node.op, ast.Div) else "")
                fine = isinstance(node.op, ast.Div) or self._is_one(node.left) or self._is_one(node.right)
                return whole if fine else _bounded([*whole, *sides[0], *sides[1]])  # two lists, perhaps
            if isinstance(node.op, ast.Mod):
                return frozenset(re.sub(r"%[^%]*?[sdifr]", UNKNOWN, value) for value in self._values(node.left))
            return frozenset({UNKNOWN})
        if isinstance(node, (_Each, _Place)):
            ones = self._elements(node.value) if isinstance(node, _Each) else self._at(node)
            return self._values(node.value) if ones is None else _bounded(
                value for one in ones for value in self._values(one))
        if isinstance(node, _Put):
            return _bounded(value for part in (node.key, node.value) if part for value in self._values(part))
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            more = [UNKNOWN] if id(node) in self.unsure else []
            return _bounded([*more, *(value for part in node.elts for value in self._values(part))])
        if isinstance(node, ast.Dict):
            return _bounded(value for part in (*node.keys, *node.values)
                            for value in (self._values(part) if part is not None else {UNKNOWN}))
        if isinstance(node, ast.IfExp):
            return _bounded([*self._values(node.body), *self._values(node.orelse)])
        if isinstance(node, ast.BoolOp):
            return _bounded(value for part in node.values for value in self._values(part))
        if isinstance(node, ast.Starred):
            return self._values(node.value)
        if isinstance(node, ast.Subscript):
            return self._part(node)
        if isinstance(node, ast.Attribute):
            if node.attr == "parent":
                return frozenset(f"{value}/.." for value in self._values(node.value))
            if node.attr in {"sep", "curdir", "pardir"} and self._is_module(node.value):
                return frozenset({"/" if node.attr == "sep" else "." if node.attr == "curdir" else ".."})
            if node.attr == "path" and not self._is_module(node.value):  # of what os.scandir() gives
                return self._values(node.value)
            return self._arguments() if node.attr == "argv" else frozenset({UNKNOWN})
        if isinstance(node, (ast.ListComp, ast.GeneratorExp, ast.SetComp)):
            return self._values(node.elt)
        if isinstance(node, ast.DictComp):
            return _bounded([*self._values(node.key), *self._values(node.value)])
        return self._result(node) if isinstance(node, ast.Call) else frozenset({UNKNOWN})

    def _elements(self, node: ast.expr, deep: int = 0) -> list[ast.expr] | None:  # noqa: C901, PLR0911, PLR0912
        """Return what is in a list, one by one, or in a dictionary its keys. None: that cannot be told."""
        self._step()
        if deep > _NESTED or id(node) in self.unsure:
            return None
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return None if any(isinstance(part, ast.Starred) for part in node.elts) else list(node.elts)
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            return [node.elt]
        if isinstance(node, _Put):
            return [node.key or node.value]
        if isinstance(node, (ast.Dict, ast.DictComp)):
            pairs = self._pairs(node)
            return None if pairs is None else [key for key, _ in pairs]
        if isinstance(node, (_Each, _Place)):
            ones = self._elements(node.value, deep + 1) if isinstance(node, _Each) else self._at(node, deep + 1)
            return _all_of(self._elements(one, deep + 1) for one in ones) if ones is not None else None
        if isinstance(node, ast.Name):
            given = self.given.get(node.id)
            return _all_of(None if isinstance(one, str) else self._elements(one, deep + 1) for one in given
                           ) if given else None
        if isinstance(node, ast.IfExp):
            return _all_of(self._elements(part, deep + 1) for part in (node.body, node.orelse))
        if not isinstance(node, ast.Call) or (node.keywords and self._called(node.func) != "sorted"):
            return None
        name, args = self._called(node.func), node.args
        if name in self.functions or any(isinstance(arg, ast.Starred) for arg in args):
            return None
        if name in {"items", "keys", "values"} and isinstance(node.func, ast.Attribute) and not args:
            pairs = self._pairs(node.func.value, deep + 1)
            return None if pairs is None else [
                key if name == "keys" else value if name == "values" else ast.Tuple([key, value], ast.Load())
                for key, value in pairs]
        if name in {"sorted", "list", "set", "tuple", "reversed", "iter", "deque"} and isinstance(node.func, ast.Name):
            return self._elements(args[0], deep + 1) if args else []
        if name == "enumerate" and args:
            return [ast.Tuple([ast.Constant("0"), _Each(args[0])], ast.Load())]
        return [ast.Tuple([_Each(arg) for arg in args], ast.Load())] if name == "zip" and args else None

    def _pairs(self, node: ast.expr, deep: int = 0) -> list[tuple[ast.expr, ast.expr]] | None:
        """Return the keys and values of a dictionary, or None if they cannot be told."""
        if isinstance(node, ast.Dict):
            pairs = [(key, value) for key, value in zip(node.keys, node.values, strict=True) if key is not None]
            return pairs if len(pairs) == len(node.keys) else None
        if isinstance(node, ast.DictComp):
            return [(node.key, node.value)]
        if isinstance(node, _Put):
            return [(node.key, node.value)] if node.key else None
        if isinstance(node, ast.Call) and not node.args and not node.keywords and self._called(node.func) in {
                "dict", "OrderedDict"} - self.functions.keys():
            return []
        if isinstance(node, ast.Name) and deep <= _NESTED and self.given.get(node.id):
            return _all_of(None if isinstance(one, str) else self._pairs(one, deep + 1) for one in self.given[node.id])
        return None

    def _at(self, node: _Place, deep: int = 0) -> list[ast.expr] | None:
        """Return what can stand at one place of a pair, or None if that cannot be told."""
        ones = self._wholes(node.value, deep)
        if ones is None or not all(isinstance(one, (ast.Tuple, ast.List)) and len(one.elts) > node.number and not any(
                isinstance(part, ast.Starred) for part in one.elts) and id(one) not in self.unsure for one in ones):
            return None
        return [one.elts[node.number] for one in ones if isinstance(one, (ast.Tuple, ast.List))]

    def _wholes(self, node: ast.expr, deep: int) -> list[ast.expr] | None:
        """Return the expressions that a name or a turn of a loop can stand for."""
        self._step()
        if deep > _NESTED:
            return None
        if isinstance(node, _Each):
            ones = self._elements(node.value, deep + 1)
            return None if ones is None else _all_of(self._wholes(one, deep + 1) for one in ones)
        if isinstance(node, _Place):
            ones = self._at(node, deep + 1)
            return None if ones is None else _all_of(self._wholes(one, deep + 1) for one in ones)
        if isinstance(node, ast.Name):
            given = self.given.get(node.id)
            return _all_of(None if isinstance(one, str) else self._wholes(one, deep + 1) for one in given
                           ) if given else None
        return [node]

    def _of_name(self, name: str, *, inside: bool) -> bool:
        """Return whether a name stands for one text or path for certain. `inside`: whether it holds only such."""
        if (inside, name) in self.ones:
            return self.ones[inside, name]
        # All are taken for one until something says otherwise. That goes round until nothing changes.
        todo, seen = [name], {name}
        while todo:
            for one in self.given.get(todo.pop(), []):
                new = {part.id for whole in _unwrapped(one) for part in ast.walk(whole) if isinstance(part, ast.Name)}
                todo += new - seen
                seen |= new
        names = [(kind, one) for one in seen for kind in (False, True) if (kind, one) not in self.ones]
        self.ones |= dict.fromkeys(names, True)
        for _ in range(_ROUNDS):
            changed = False
            for kind, one in names:
                given = self.given.get(one, [])
                test = self._has_ones if kind else self._is_one
                if self.ones[kind, one] and not (given and all(not isinstance(value, str) and test(value)
                                                               for value in given)):
                    self.ones[kind, one], changed = False, True
            if not changed:
                break
        else:
            self.ones |= dict.fromkeys(names, False)
        return self.ones[inside, name]

    def _is_one(self, node: ast.expr) -> bool:
        """Return whether an expression is one text or path for certain, and no list."""
        if isinstance(node, (ast.Constant, ast.JoinedStr)):
            return True
        if isinstance(node, ast.BinOp):
            return isinstance(node.op, (ast.Div, ast.Mod)) or self._is_one(node.left) or self._is_one(node.right)
        if isinstance(node, ast.Name):
            return self._of_name(node.id, inside=False)
        if isinstance(node, _Place):
            ones = self._at(node)
            return self._has_ones(node.value) if ones is None else all(map(self._is_one, ones))
        if isinstance(node, _Each) or (isinstance(node, ast.Subscript) and not isinstance(node.slice, ast.Slice)):
            return self._has_ones(node.value)
        return isinstance(node, ast.Call) and self._called(node.func) in _ONE and self._called(
            node.func) not in self.functions

    def _has_ones(self, node: ast.expr) -> bool:  # noqa: PLR0911 - one step per kind of expression
        """Return whether all that is in an expression is one text or path for certain."""
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return all(map(self._is_one, node.elts))
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            return self._is_one(node.elt)
        if isinstance(node, _Put):
            return self._is_one(node.value) and (node.key is None or self._is_one(node.key))
        if isinstance(node, ast.Name):
            return self._of_name(node.id, inside=True)
        if isinstance(node, ast.Call) and self._called(node.func) not in self.functions:
            name = self._called(node.func)
            if name in {"sorted", "list", "set", "tuple", "reversed", "iter"} and node.args:
                return self._has_ones(node.args[0])
            if name in {"glob", "iglob", "rglob", "iterdir", "listdir", "split", "splitlines", "readlines", "range"}:
                return True
        return self._is_one(node)

    def _arguments(self) -> frozenset[str]:
        return _bounded(self.args) if self.args else frozenset({UNKNOWN})

    def _part(self, node: ast.Subscript) -> frozenset[str]:  # noqa: PLR0911 - one step per kind of whole
        if isinstance(node.value, ast.Attribute) and node.value.attr == "argv":
            number = getattr(node.slice, "value", None)
            if isinstance(number, int) and all(UNKNOWN not in arg for arg in self.args):
                return frozenset({self.args[number - 1]} if 0 < number <= len(self.args) else {UNKNOWN})
            return self._arguments()
        if self._called(node.value) == "environ":
            return self._from_outside(node.slice)
        if isinstance(node.value, ast.Attribute) and node.value.attr == "parents":
            up = getattr(node.slice, "value", None)
            return frozenset({UNKNOWN}) if not isinstance(up, int) or up < 0 else frozenset(
                value + "/.." * (up + 1) for value in self._values(node.value.value))
        if isinstance(node.value, (ast.List, ast.Tuple)) or (isinstance(node.value, ast.Name) and all(
                isinstance(given.value if isinstance(given, (_Each, _Put)) else given, (ast.List, ast.Tuple))
                for given in self.given.get(node.value.id, [""]))):
            return self._values(node.value)
        if self._has_ones(node.value) and not self._is_one(node.value):  # one of them, or some
            return self._values(node.value)
        return frozenset({UNKNOWN})

    def _from_outside(self, name: ast.expr) -> frozenset[str]:
        """Return what a variable can be that the command gives the program."""
        found = [value for one in self._values(name) for value in self.outside.get(one, {UNKNOWN})]
        for node in self.nodes:  # the program can set them, too
            if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store) and self._called(
                    node.value) == "environ":
                found += self._values(self.stored.get(id(node), ast.Constant(UNKNOWN)))
            elif isinstance(node, ast.Call) and (self._called(node.func) == "putenv" or (isinstance(
                    node.func, ast.Attribute) and self._called(node.func.value) == "environ" and node.func.attr in {
                        "update", "setdefault"})):
                found.append(UNKNOWN)
        return _bounded(found)

    def _joined(self, parts: Sequence[frozenset[str]], sign: str) -> frozenset[str]:
        count = 1
        for part in parts:
            count *= len(part)
        if count > _MAX:
            return frozenset({UNKNOWN})
        found = set()
        for chosen in itertools.product(*parts):
            whole = "".join(chosen[:1])
            for piece in chosen[1:]:
                whole = piece if sign and piece.startswith(("/", "~")) else f"{whole}{sign}{piece}"
            found.add(whole)
        return frozenset(found)

    def _result(  # noqa: C901, PLR0911, PLR0912 - one step per kind of function
        self, node: ast.Call,
    ) -> frozenset[str]:
        name = self._called(node.func)
        owner = node.func.value if isinstance(node.func, ast.Attribute) and not self._is_module(node.func.value
                                                                                               ) else None
        if name in self.functions or name in self.classes:  # its own, whatever the name says
            return frozenset({UNKNOWN})
        if any(isinstance(arg, ast.Starred) for arg in node.args) and name not in _ALL:
            return frozenset({UNKNOWN})
        if node.args and (name == "getenv" or (
                name == "get" and owner is not None and self._called(owner) == "environ")):
            return _bounded([*self._from_outside(node.args[0]), *(
                value for other in node.args[1:] for value in self._values(other))])
        if name in {"len", "int", "float", "round"}:
            return frozenset({"0"})  # any number: none is the name of a place
        if name in _PLACES:
            return frozenset({_PLACES[name]})
        if name in _TEMPORARY:
            return frozenset({f"{tempfile.gettempdir()}/llm-wiki.new"})
        if name in {"join", "joinpath", "Path", "PurePath", "PurePosixPath"} and not (
                name == "join" and owner is not None):
            parts = [*([owner] if owner is not None else []), *node.args]
            return self._joined([self._values(part) for part in parts], "/") if parts else frozenset({"."})
        if name in {"glob", "iglob", "rglob", "iterdir"}:
            if owner is not None:  # Path(folder).glob(pattern)
                below = frozenset({UNKNOWN}) if name == "iterdir" or not node.args else frozenset(
                    _filled(value, deep=name == "rglob") for value in self._values(node.args[0]))
                return self._joined([self._values(owner), below], "/")
            return frozenset(_found(value) for value in self._values(node.args[0])) if node.args and not (
                node.keywords and any(keyword.arg == "root_dir" for keyword in node.keywords)) else frozenset({UNKNOWN})
        if name == "scandir":
            return frozenset(f"{value}/{UNKNOWN}" for value in (self._values(node.args[0]) if node.args else ["."]))
        if name == "listdir":
            return frozenset({f"./{UNKNOWN}"})  # names without a folder
        if name in {"with_name", "with_suffix", "with_stem"} and owner is not None:
            return frozenset(f"{value.rpartition('/')[0] or '.'}/{UNKNOWN}" for value in self._values(owner))
        if name == "replace" and owner is not None and len(node.args) == 2:
            return frozenset(_exchanged(value, old, new) for value in self._values(owner)
                             for old in self._values(node.args[0]) for new in self._values(node.args[1]))
        if name == "dirname" and node.args:
            return frozenset(f"{value}/.." for value in self._values(node.args[0]))
        if name == "format" and owner is not None:
            return frozenset(re.sub(r"\{[^{}]*\}", UNKNOWN, value) for value in self._values(owner))
        if name in _ALL:
            return _bounded(value for part in node.args for value in self._values(part))
        if name in _SAME and (owner is not None or node.args):
            found = self._values(owner if owner is not None else node.args[0])
            if name in {"resolve", "absolute", "abspath", "realpath"}:
                return frozenset(value if value.startswith(("/", "~", UNKNOWN)) else f"{_HERE}/{value}"
                                 for value in found)
            if name.endswith("strip") and owner is not None and not node.args:
                return frozenset(getattr(value, name)() for value in found)
            if (name.endswith("strip") and node.args) or (name == "expandvars" and "$" in "".join(found)):
                return frozenset({UNKNOWN})
            return found
        return frozenset({UNKNOWN})

    def _is_module(self, node: ast.expr) -> bool:
        if isinstance(node, ast.Attribute):  # os.path
            return self._is_module(node.value)
        return isinstance(node, ast.Name) and node.id in self.modules

    # -- changes --------------------------------------------------------------------------------------------------

    def changes(self) -> Changes:
        found = Changes()
        called = self.called
        bases = {id(node.value) for node in self.nodes if isinstance(node, ast.Attribute)}
        for node in self.nodes:
            if isinstance(node, ast.Call):
                self._call(node, found)
            elif isinstance(node, (ast.Name, ast.Attribute)):
                name = self._called(node)
                if name == "modules" or (isinstance(node, ast.Name) and id(node) not in bases and (
                        node.id in self.modules and isinstance(node.ctx, ast.Load))):
                    raise _StrangeError  # a module under another name
                if id(node) not in called and isinstance(node.ctx, ast.Load) and (
                        name in _CHANGES or name in _FILLS or name in _OPENERS or (
                            isinstance(node, ast.Attribute) and self._is_module(node.value) and name == "system")
                ) and name not in self.given and name not in self.functions:
                    raise _StrangeError  # it can be called under another name
                if name == "argv" and isinstance(node, ast.Attribute) and not isinstance(node.ctx, ast.Load):
                    raise _StrangeError
                if name.startswith("__") and name not in {"__name__", "__file__", "__doc__", "__init__"}:
                    raise _StrangeError
            elif isinstance(node, ast.ClassDef) and node.keywords:
                raise _StrangeError
        return found

    def _call(self, node: ast.Call, found: Changes) -> None:  # noqa: C901 - one step per kind of function
        name = self._called(node.func)
        named = {keyword.arg: keyword.value for keyword in node.keywords}
        owner = node.func.value if isinstance(node.func, ast.Attribute) and not self._is_module(node.func.value
                                                                                               ) else None
        changes = name in _CHANGES or name in _FILLS or name in _OPENERS or name == "replace"
        if None in named:  # f(**options)
            raise _StrangeError
        if (name in self.functions or name in self.classes) and not (changes and isinstance(node.func, ast.Attribute)):
            return
        if name in self.functions and owner is not None:  # its own, or that of a path?
            raise _StrangeError
        if changes and isinstance(node.func, ast.Attribute) and not isinstance(node.func.value, ast.Call) and (
                self._called(node.func.value) in {"Path", "PosixPath"}):  # Path.unlink(path)
            raise _StrangeError
        if name in _OPENERS or (name == "input" and ("inplace" in named or len(node.args) > 1)):
            self._opens(node, name, named, owner, found)
        elif name == "replace":
            if len(node.args) == 1 or "target" in named or owner is None:  # that of a text has two
                found.writes += self._of([*([owner] if owner is not None else []), *node.args, *named.values()])
                found.sweeps += self._of([owner] if owner is not None else node.args[:1])
        elif changes and getattr(owner, "id", "") in self.imported:  # a module, or `Path.unlink(path)`
            raise _StrangeError
        elif name in {"copy", "remove"} and owner is not None:
            return  # those of a list or a dictionary
        elif name in _CHANGES or name in _FILLS:
            self._changes(node, name, named, owner, found)
        elif name in _TEMPORARY and "dir" in named:
            found.fills += self._of([named["dir"]])
        elif name not in _HARMLESS | _TEMPORARY or (isinstance(node.func, ast.Name) and name in self.given):
            raise _StrangeError

    def _opens(
        self, node: ast.Call, name: str, named: dict[str | None, ast.expr], owner: ast.expr | None, found: Changes,
    ) -> None:
        args = list(node.args)
        is_path = owner is not None and name == "open"  # Path(x).open("w")
        place = owner if is_path else args[0] if args else named.get("file", named.get("files"))
        rest = args if is_path else args[1:]
        mode = named.get("mode", rest[0] if rest else None)
        if name == "input":
            mode = ast.Constant("w")
        said = {"r"} if mode is None else self._values(mode)
        if place is None or "opener" in named:
            raise _StrangeError
        if any(set(text) & set("wax+" + UNKNOWN) for text in said):
            found.writes += self._of([place])

    def _changes(
        self, node: ast.Call, name: str, named: dict[str | None, ast.expr], owner: ast.expr | None, found: Changes,
    ) -> None:
        if name in _FILLS:
            keyword, number = _FILLS[name]
            place = named.get(keyword, node.args[number] if len(node.args) > number else None)
            found.fills += self._of([place]) if place is not None else ["."]
        places = [owner if number < 0 else node.args[number] if number < len(node.args) else None
                  for number in _CHANGES.get(name, ()) if number < 0 or owner is None or name == "rename"]
        found.writes += self._of([place for place in places if place is not None])
        if "link" in name and name != "unlink":
            says = [place for place in places if place is not None]
            says += node.args[:1] if len(says) == 1 else []
            says = says[::-1] if owner is not None else says
            if len(says) != 2:  # what it says, and where it is
                raise _StrangeError
            found.links += itertools.product(self._values(says[0]), self._values(says[1]))
        if name in {"rmtree", "move", "rename", "renames", "removedirs", "rmdir"}:
            found.sweeps += self._of([place for place in places if place is not None][:1])
        # Every argument by name can be a place, too. Texts that are none do no harm here.
        found.writes += self._of([value for key, value in named.items() if key in {
            "src", "dst", "path", "name", "target"}])

    def _of(self, places: Iterable[ast.expr]) -> list[str]:
        return [value for place in places for value in self._values(place)]


def _exchanged(value: str, old: str, new: str) -> str:
    """Return a text in which `old` was replaced. Of a path that is not known to the end, the folder stays."""
    if UNKNOWN not in value + old + new:
        return value.replace(old, new)
    front = value.partition(UNKNOWN)[0]
    folder = front.replace(old, new).rpartition("/")[0] if old else ""
    if UNKNOWN in value[:1] + old + new or ".." in new or not folder or any(
            front.endswith(old[:length]) for length in range(1, len(old))):  # it can go on in what is not known
        return UNKNOWN
    return f"{folder}/{UNKNOWN}"


def _found(value: str) -> str:
    """Return what a pattern of `glob` finds, with UNKNOWN for all that can be anything."""
    found = _filled(value)
    front = found.partition(UNKNOWN)[0]
    return found if found == value or value.startswith(("/", UNKNOWN)) or "/" in front else f"./{found}"


def _filled(value: str, *, deep: bool = False) -> str:
    """Return a pattern with UNKNOWN for all that can be anything. `deep`: it counts in every folder below, too."""
    found = re.sub(r"(?:\*\*/?|\[[^\]/]*\]|[*?])+", UNKNOWN, value)
    if ("**" in value or deep) and ".." not in value.split("/"):  # any folders, so what is behind them says nothing
        found = UNKNOWN if deep else f"{value.partition('**')[0]}{UNKNOWN}" if not re.search(
            r"[*?\[]", value.partition("**")[0]) else found.partition(UNKNOWN)[0] + UNKNOWN
    return f"{UNKNOWN}/{found}" if deep and found != UNKNOWN else found


def _choices(node: ast.expr | None) -> Iterator[ast.expr | None]:
    """Yield the expressions of which one is the value of this one."""
    if isinstance(node, ast.IfExp):
        yield from (*_choices(node.body), *_choices(node.orelse))
    elif isinstance(node, ast.BoolOp):
        for part in node.values:
            yield from _choices(part)
    elif isinstance(node, ast.NamedExpr):
        yield from _choices(node.value)
    else:
        yield node


def _all_of(groups: Iterable[list[_Thing] | None]) -> list[_Thing] | None:
    """Return what is in several lists, or None if one of them is not known or if it is too much."""
    found = list[_Thing]()
    for group in groups:
        if group is None or len(found) > _MAX * 20:
            return None
        found += group
    return found


def _put_by(name: str, new: list[ast.expr]) -> list[ast.expr]:
    """Return what a method of a list or a dictionary puts into it."""
    if name in {"append", "add", "appendleft", "insert"}:
        return [_Put(one) for one in new[-1:]]
    return [_Put(new[1], new[0])] if name == "setdefault" and len(new) == 2 else new


def _unwrapped(node: ast.expr | str) -> Iterator[ast.expr]:
    """Yield what stands in the marks of this module, which `ast.walk` does not know."""
    while isinstance(node, (_Each, _Place, _Put)):
        if isinstance(node, _Put) and node.key:
            yield node.key
        node = node.value
    if not isinstance(node, str):
        yield node


def _bounded(values: Iterable[str]) -> frozenset[str]:
    found = frozenset(itertools.islice(values, _MAX * 20))
    return found if len(found) <= _MAX else frozenset({UNKNOWN})
