"""Reads a shell command well enough to say which programs it runs, with which words, and what it writes to.

No shell is run. The result is a tree: lists, pipes, loops, conditions, functions and, at the ends, single commands.
What only a shell could know is marked UNKNOWN in a word.
"""

from __future__ import annotations

import functools
import itertools
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field

UNKNOWN = "\0"
MAX_WORDS = 1000
_VARIABLE = "\1{}\2"  # in quotes: \3{}\2
_CUT_HERE = "\5"  # where a value without quotes falls into several words
ZERO = "\6"  # the zero byte in what a program prints, which UNKNOWN is not
_SEVERAL = "\1#many\2"  # some words that nobody knows
_IN_WORD = re.compile("([\1\3])([^\2]*)\2")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_REDIRECT = re.compile(r"&>>|&>|<<<|<<-|<<|<>|<&|>&|>>|>\||>|<")
_ENDS = re.compile(r"&&|\|\||;;&|;;|;&|\|&|[;&|\n]")
_ESCAPE = re.compile(r"\\(x[0-9a-fA-F]{1,2}|u[0-9a-fA-F]{1,4}|U[0-9a-fA-F]{1,8}|[0-7]{1,3}|.)", re.DOTALL)
_BRACES = re.compile(r"\{([^{}]*,[^{}]*)\}|\{(-?\d+|[A-Za-z])\.\.(-?\d+|[A-Za-z])(?:\.\.-?\d+)?\}")
_ARRAY = re.compile(r"([A-Za-z_]\w*)(?:\[.*\])?\+?=")
_CUT = re.compile(r"([A-Za-z_]\w*|\d)(%%?|##?|:?[-=])([^\\'\"$`\1-\3]*)")
_SWAP = re.compile(r"([A-Za-z_]\w*|\d)(//?)([^/*?\[\\'\"$`\1-\3]+)/([^\\'\"$`\1-\3]*)")
_OPERATOR = re.compile(r"[^\W]*(?:\[[^\]]*\])?[@*]?:?[-+=?]")  # what stands before the default in ${name:-default}
_QUOTED = re.compile(r'"(?:[^"\\]|\\.)*"', re.DOTALL)
_STRING = re.compile(_QUOTED.pattern + r"|'[^']*'", re.DOTALL)
_LIST = re.compile("[\1\3](\\w+|@)\\[[@*]\\](?::(\\d+)(?::(\\d+))?)?\2")
ONE_TEXT = re.compile("[\1\3]((\\w*)\\*((?::\\d+)+))\2")  # "${name[*]:1:2}", all of these in one word
_BARE = re.compile(r"[^ \t\n;&|()<>'\"$\\`]+")
_FUNCTION = re.compile(r"([^ \t\n;&|()<>'\"$\\`=]+)[ \t]*\([ \t]*\)")
_SETS = re.compile(r"([A-Za-z_]\w*)\s*(?:\+\+|--|(?:[-+*/%&|^]|<<|>>)?=(?!=))|(?:\+\+|--)\s*([A-Za-z_]\w*)")
# A character that means something to the shell, but stood in quotes, is kept in this form until the end.
_SPECIAL = "*?[]{},~ \t\n\r\\="
_QUOTE = {ord(letter): 0xF0000 + ord(letter) for letter in _SPECIAL}
_PLAIN = {new: old for old, new in _QUOTE.items()}


# The classes in a pattern such as [[:space:]], for a regular expression.
_CLASSES = {
    "alpha": "^\\W\\d_", "digit": "\\d", "alnum": "^\\W_", "upper": "A-Z\\u00c0-\\u00de", "lower": "a-z\\u00df-\\u00ff",
    "space": "\\s", "blank": " \\t", "punct": "^\\w\\s", "xdigit": "0-9A-Fa-f", "word": "\\w", "cntrl": "\\x00-\\x1f",
    "print": "^\\x00-\\x1f", "graph": "^\\s"}


class Many(str):
    """A word that stands for several, or for none, because it came out of something unknown without quotes."""

    __slots__ = ()


class UnreadableError(Exception):
    """This is no complete shell command, or one that is too odd to be sure about."""


@dataclass(eq=False)
class Command:
    """One command, or several of them.

    What `parts` holds depends on `kind`:
      simple      nothing; `words` are the program and its arguments
      list        commands, with the operator before each of them in `links`: ; && or ||
      pipe        commands joined by |
      not, group, subshell, background   one command
      if          condition, body, condition, body, ..., and perhaps the body of `else`
      while, until   condition, body
      for         body; the variable is `name`, and `words` are its values (None: those of "$@")
      case        the bodies; `sure` if one of them runs in any case
      function    the body of the function `name`
    """

    kind: str = "simple"
    parts: list[Command] = field(default_factory=list)
    links: list[str] = field(default_factory=list)
    name: str = ""
    sure: bool = False
    words: list[str] | None = field(default_factory=list)
    writes: list[str] = field(default_factory=list)  # targets of > and the like, those of 2> included
    prints: list[str] = field(default_factory=list)  # those of them that get what it prints
    quiet: bool = False  # what it prints goes to a file, or to where errors go
    adds: bool = False  # one of them is a target of >>
    aside: bool = False  # what it prints goes to where errors go: >&2
    both: bool = False  # errors go to where it prints: 2>&1
    reads: list[str] = field(default_factory=list)
    arrays: list[tuple[str, list[str], bool]] = field(default_factory=list)  # name=(word word); the last for +=
    stdin: str | None = None  # the text of a here-document, as a word
    # The commands inside its words: the variable that stands for the output, "$", "<" or ">", and the command.
    inner: list[tuple[str, str, Command]] = field(default_factory=list)
    # The variables that ${name:=value} in its words gives a value, if they have none.
    given: list[tuple[str, str]] = field(default_factory=list)


def split(text: str, at: str = " \t\n") -> list[str]:
    """Cut a text as a shell does. Other spaces, such as a no-break space, are letters like any other."""
    return [part for part in re.split(f"[{re.escape(at)}]", text) if part] if at else [text]


@functools.lru_cache(maxsize=512)
def pattern(text: str, *, in_folder: bool = False) -> re.Pattern[str]:
    """Return a pattern of the shell as a regular expression for a whole text. `in_folder`: a * is not for a /."""
    found, at = "", 0
    any_letter = "[^/]" if in_folder else "."
    while at < len(text):
        letter = plain(text[at])
        if text[at] == "[" and (match := re.compile(r"\[([!^]?)(\]?(?:\[:\w+:\]|[^\]])*)\]").match(text, at)):
            at = match.end()
            parts = [part for part in re.split(r"(\[:\w+:\])", match[2]) if part]
            inner = [_CLASSES.get(part[2:-2], "") if part.startswith("[:") else _in_set(part) for part in parts]
            sets = [f"[{text}]" for text in inner if text]
            one = f"(?:{'|'.join(sets)})" if sets else "(?!)"
            found += f"(?!{one})." if match[1] else one
            continue
        found += {"*": f"{any_letter}*", "?": any_letter}.get(text[at], re.escape(letter))
        at += 1
    return re.compile(found, re.DOTALL)


def _in_set(text: str) -> str:
    # A range such as z-a holds nothing.
    text = re.sub("(.)-(.)", lambda match: match[0] if match[1] <= match[2] else "", plain(text), flags=re.DOTALL)
    return re.sub(r"([\\\[\]^&~|])", r"\\\1", text)


def deep_pattern(text: str, *, hidden: bool = False) -> re.Pattern[str]:
    """Return a pattern with **/ in it, which stands for any number of folders. Only if `hidden`, those count, too."""
    found, dots = list[str](), "" if hidden else r"(?!\.)"
    for part in text.split("/"):
        own = "" if part.startswith((".", quoted("."))) else dots
        found.append(rf"(?:{dots}[^/]+/)*" if part == "**" else f"{own}{pattern(part, in_folder=True).pattern}/")
    whole = "".join(found)
    return re.compile(whole[:-1] if whole.endswith("/") else f"{whole}{dots}[^/]+", re.DOTALL)


def quoted(text: str) -> str:
    return text.translate(_QUOTE)


def plain(word: str) -> str:
    return word.translate(_PLAIN)


@functools.lru_cache(maxsize=512)
def parse(text: str, *, unknown: bool = False) -> tuple[Command, list[str]]:
    """Return the tree of a script, and the text in it that stays unclear.

    `unknown`: the text can hold UNKNOWN, because it is made of words that were read before.
    """
    if re.search("[\1-\3\5\6\U000f0000-\U000fffff]", text) or (UNKNOWN in text and not unknown):
        raise UnreadableError("it holds characters that no command needs")
    reader = _Reader(text, [], itertools.count(1))
    try:
        found = reader.script()
    except RecursionError:
        raise UnreadableError("it is nested too deeply") from None
    return found, reader.unclear


def commands(tree: Command) -> Iterator[Command]:
    """Yield the single commands of a tree, also those inside words, in about the order they run."""
    for _, _, inner in tree.inner:
        yield from commands(inner)
    if tree.kind == "simple":
        yield tree
    for part in tree.parts:
        yield from commands(part)


class _Reader:
    def __init__(self, text: str, unclear: list[str], numbers: Iterator[int]) -> None:
        self.text, self.at, self.unclear, self.numbers = text, 0, unclear, numbers
        self.inner: list[tuple[str, str, Command]] = []  # of the command that is being read
        self.given: list[tuple[str, str]] = []  # and this
        self.waiting: list[tuple[Command, str, bool, bool]] = []  # here-documents whose text comes after this line

    # -- commands -------------------------------------------------------------------------------------------------

    def script(self) -> Command:
        found = self._list(frozenset())
        if self.at < len(self.text):
            raise UnreadableError("it has a closing bracket too many" if self.text[self.at] == ")" else
                                  f"nothing opens the `{self._bare() or self.text[self.at]}` in it")
        self._here_documents()
        return found

    def _list(self, stops: frozenset[str]) -> Command:
        """Read commands up to one of the words or signs that end them, and stay in front of it."""
        found, link, first = Command("list"), ";", 0
        while True:
            self._skip(lines=True)
            if self.at >= len(self.text) or self._is_at(stops) or self.text[self.at] == ")":
                if link != ";":
                    raise UnreadableError(f"nothing follows {link}")
                return found
            found.parts.append(self._pipe(stops))
            found.links.append(link)
            self._skip()
            match = _ENDS.match(self.text, self.at)
            if match is None or match[0] in {";;", ";&", ";;&"}:
                link = ";"
                if self.at < len(self.text) and not self._is_at(stops) and self.text[self.at] != ")":
                    raise UnreadableError(f"`{self.text[self.at:self.at + 10]}` stands where a command has to end")
                return found
            if match[0] != "\n":  # the next round goes over the end of a line
                self.at = match.end()
            if match[0] == "&":
                parts = Command("list", found.parts[first:], [";", *found.links[first + 1:]])
                found.parts[first:], found.links[first:] = [Command("background", [parts])], [";"]
            link = match[0] if match[0] in {"&&", "||"} else ";"
            first = len(found.parts) if link == ";" else first

    def _pipe(self, stops: frozenset[str]) -> Command:
        parts, no, beside = [], False, False
        while word := self._bare():
            if word not in {"!", "time", "coproc"}:
                break
            no = no != (word == "!")
            beside = beside or word == "coproc"
            self.at += len(word)
            self._skip()
            if word == "time" and re.compile(r"-p(?!\S)").match(self.text, self.at):
                self.at += 2
                self._skip()
        while True:
            parts.append(self._command(stops))
            self._skip()
            match = _ENDS.match(self.text, self.at)
            if match is None or match[0] not in {"|", "|&"}:
                break
            parts[-1].both = parts[-1].both or match[0] == "|&"
            self.at = match.end()
            self._skip(lines=True)
        found = parts[0] if len(parts) == 1 else Command("pipe", parts)
        found = Command("background", [found]) if beside else found
        return Command("not", [found]) if no else found

    def _command(self, stops: frozenset[str]) -> Command:
        outside, self.inner = self.inner, []
        before, self.given = self.given, []
        word = self._bare()
        found: Command | None = None
        if self.text.startswith("((", self.at) and (inside := self._arithmetic(self.at + 2)) is not None:
            found = Command(words=["let", *self._sets(inside)])
        elif self.text.startswith("(", self.at):
            self.at += 1
            found = Command("subshell", [self._until(")")])
        elif word == "{":
            self.at += 1
            found = Command("group", [self._until("}")])
        elif word in {"if", "while", "until", "for", "select", "case", "function"}:
            self.at += len(word)
            self._skip()
            found = {"if": self._if, "while": self._while, "until": self._while, "for": self._for, "select": self._for,
                     "case": self._case}[word]() if word != "function" else self._function(self._word())
            found.kind = word if word == "until" else found.kind
        elif match := _FUNCTION.match(self.text, self.at):
            self.at = match.end()
            found = self._function(match[1])
        if found is None:
            found = self._simple(stops)
        elif found.kind != "simple" or found.words:
            while True:
                self._skip()
                match = re.compile(r"\d*(?=[<>])|(?=&>)").match(self.text, self.at)
                if match is None:
                    break
                self.at = match.end()
                self._redirect(found, match[0])
        found.inner, self.inner = [*found.inner, *self.inner], outside
        found.given, self.given = [*found.given, *self.given], before
        return found

    def _until(self, *stops: str) -> Command:
        """Read commands up to a word or sign, and go behind it."""
        found = self._list(frozenset(stops))
        self._over(*stops)
        return found

    def _over(self, *stops: str) -> str:
        self._skip(lines=True)
        for stop in stops:
            if self._is_at(frozenset([stop])):
                self.at += len(stop)
                return stop
        raise UnreadableError("a bracket is not closed" if stops[0] in {")", "}"} else f"a `{stops[0]}` is missing")

    def _if(self) -> Command:
        found = Command("if")
        while True:
            found.parts += [self._until("then"), self._list(frozenset({"elif", "else", "fi"}))]
            word = self._over("elif", "else", "fi")
            if word == "else":
                found.parts.append(self._until("fi"))
            if word != "elif":
                return found

    def _while(self) -> Command:
        return Command("while", [self._until("do"), self._until("done")])

    def _for(self) -> Command:
        if self.text.startswith("((", self.at) and (inside := self._arithmetic(self.at + 2)) is not None:
            steps = Command(words=["let", *self._sets(inside)])
            self._separator()
            return Command("list", [steps, Command("while", [steps, self._body()])], [";", ";"])
        found = Command("for", name=self._word(), words=None)
        self._skip(lines=True)
        if self._is_at(frozenset({"in"})):
            self.at += 2
            found.words = []
            while True:
                self._skip()
                if self.at >= len(self.text) or self.text[self.at] in ";\n":
                    break
                start = self.at
                found.words.append(self._word())
                if self.at == start:
                    raise UnreadableError("a `for` is not complete")
        self._separator()
        found.parts = [self._body()]
        return found

    def _separator(self) -> None:
        self._skip()
        self.at += self.text.startswith(";", self.at)

    def _body(self) -> Command:
        return self._until("done") if self._over("do", "{") == "do" else self._until("}")

    def _case(self) -> Command:
        found = Command("case", words=[self._word()])
        self._over("in")
        while True:
            self._skip(lines=True)
            if self._is_at(frozenset({"esac"})):
                self.at += 4
                return found
            self.at += self.text.startswith("(", self.at)
            while not self.text.startswith(")", self.at):
                self._skip(lines=True)
                self.at += self.text.startswith("|", self.at)
                self._skip(lines=True)
                start = self.at
                found.sure = self._word() == "*" or found.sure
                if self.at == start:
                    raise UnreadableError("a `case` is not complete")
                self._skip(lines=True)
            self.at += 1
            found.parts.append(self._list(frozenset({";;", ";&", "esac"})))
            if re.compile(r";;&|;&").match(self.text, self.at):
                raise UnreadableError("a part of its `case` goes on into the next one")
            if match := re.compile(r";;&|;;|;&").match(self.text, self.at):
                self.at = match.end()

    def _function(self, name: str) -> Command:
        self._skip()
        if match := re.compile(r"\([ \t]*\)").match(self.text, self.at):
            self.at = match.end()
        self._skip(lines=True)
        return Command("function", [self._command(frozenset())], name=name)

    def _simple(self, stops: frozenset[str]) -> Command:
        found = Command()
        words: list[str] = []
        found.words = words
        while True:
            self._skip()
            letter = self.text[self.at:self.at + 1]
            if words[:1] == ["[["] and words[-1] != "]]" and letter and letter in "()<>&|\n" and (
                    not self.text.startswith(("<(", ">("), self.at)):
                self.at += 1  # a comparison, not an operator
                continue
            match = _REDIRECT.match(self.text, self.at)
            if letter in {"", ")"} or (match is None and _ENDS.match(self.text, self.at)):
                break
            if match and not self.text.startswith(("<(", ">("), self.at):
                self._redirect(found, "")
                continue
            if letter == "(":
                raise UnreadableError("a bracket stands where none can be")
            start = self.at
            word = self._word()
            # The number in 2>file is no word.
            number = self.text[start:self.at]
            if number.isdigit() and self.text[self.at:self.at + 1] in {"<", ">"} and (
                    not self.text.startswith(("<(", ">("), self.at)):
                self._redirect(found, number)
            elif (array := _ARRAY.fullmatch(word)) and self.text.startswith("(", self.at):
                found.arrays.append((array[1], self._array(), "+=" in array[0]))
            else:
                words.append(word)
        if not (words or found.writes or found.reads or found.arrays or found.stdin is not None):
            raise UnreadableError(f"a command is missing before `{self.text[self.at:self.at + 5]}`" if stops or
                                  self.at < len(self.text) else "it ends in the middle")
        return found

    # -- signs between words --------------------------------------------------------------------------------------

    def _bare(self) -> str:
        """Return the word that comes next, if it is one without quotes and the like. Stay in front of it."""
        match = _BARE.match(self.text, self.at)
        return match[0] if match and self.text[match.end():match.end() + 1] not in {"'", '"', "$", "\\", "`"} else ""

    def _is_at(self, stops: frozenset[str]) -> bool:
        return self._bare() in stops or any(self.text.startswith(stop, self.at) for stop in stops if stop[0] in ";)")

    def _skip(self, *, lines: bool = False) -> None:
        """Go over spaces and comments, and over ends of lines if `lines`."""
        while self.at < len(self.text):
            letter = self.text[self.at]
            if letter in " \t\r":
                self.at += 1
            elif self.text.startswith("\\\n", self.at):
                self.at += 2
            elif letter == "#" and (self.at == 0 or self.text[self.at - 1] in " \t\r\n;&|()"):
                end = self.text.find("\n", self.at)
                self.at = len(self.text) if end < 0 else end
            elif letter == "\n" and lines:
                self.at += 1
                self._here_documents()
            else:
                return

    def _array(self) -> list[str]:
        words: list[str] = []
        self.at += 1
        while True:
            self._skip(lines=True)
            if self.text.startswith(")", self.at):
                self.at += 1
                return words
            start = self.at
            words.append(self._word())
            if self.at == start:
                raise UnreadableError("a list in brackets is not complete")

    def _redirect(self, now: Command, number: str) -> None:
        match = _REDIRECT.match(self.text, self.at)
        if match is None:
            raise UnreadableError("a number stands where none can be")
        operator, self.at = match[0], match.end()
        self._skip()
        start = self.at
        target = self._word()
        if self.at == start:
            raise UnreadableError(f"nothing follows {operator}")
        if operator in {"<<", "<<-"}:
            raw = self.text[start:self.at]
            end = re.sub(r"\\(.)|['\"]", lambda match: match[1] or "", raw)  # nothing else in it has a meaning
            self.waiting.append((now, end, operator == "<<-", end != raw))
            now.stdin = ""
        elif operator == "<<<":
            now.stdin = target + quoted("\n")
        elif operator in {"<", "<&"}:
            now.reads.append(target)
        else:
            out = number in {"", "1"} or operator.startswith("&")
            now.quiet = now.quiet or out
            now.aside = now.aside or (number in {"", "1"} and (operator, target) in {(">&", "2"), (">", "/dev/stderr")})
            now.both = now.both or operator.startswith("&") or (number == "2" and (operator, target) in {
                (">&", "1"), (">", "/dev/stdout")}) or (operator == ">&" and not number and target not in {"1", "2"})
            if operator != ">&" or not re.fullmatch(r"\d*-?", target):
                now.writes.append(target)
                now.prints += [target] if out else []
                now.adds = now.adds or operator in {">>", "&>>"}

    def _here_documents(self) -> None:
        waiting, self.waiting = self.waiting, []
        for command, end, tabs, literal in waiting:
            lines = []
            while self.at < len(self.text):
                stop = self.text.find("\n", self.at)
                stop = len(self.text) if stop < 0 else stop
                line, self.at = self.text[self.at:stop], stop + 1
                line = line.lstrip("\t") if tabs else line
                if line == end:
                    break
                lines.append(line)
            text = "\n".join([*lines, ""] if lines else [])
            if literal:
                command.stdin = quoted(text)
            else:
                reader = _Reader(text, self.unclear, self.numbers)
                command.stdin = reader._in_quotes("")
                command.inner += reader.inner
                command.given += reader.given

    # -- words ----------------------------------------------------------------------------------------------------

    def _word(self) -> str:
        parts = []
        while self.at < len(self.text):
            letter = self.text[self.at]
            if self.text.startswith(("<(", ">("), self.at):
                self.at += 2
                name = self._nested(letter, self._until(")"))
                parts.append("/dev/null" if letter == ">" else _VARIABLE.format(name))
            elif letter in " \t\r\n;&|()<>":
                break
            elif letter == "'":
                end = self._find("'", self.at + 1)
                parts.append(quoted(self.text[self.at + 1:end]))
                self.at = end + 1
            elif self.text.startswith("\\\n", self.at):
                self.at += 2
            elif letter in "?*+@!" and self.text.startswith("(", self.at + 1):
                parts.append(self._extended_pattern())
            elif letter == '"':
                self.at += 1
                parts.append(self._in_quotes('"'))
                self.at += 1
            elif letter == "\\":
                parts.append(quoted(self.text[self.at + 1:self.at + 2]))
                self.at += 2
            elif letter in "$`":
                parts.append(self._expansion(in_quotes=False))
            else:
                parts.append(letter)
                self.at += 1
        return "".join(parts)

    def _extended_pattern(self) -> str:
        """Read !(a|b) and the like as *, which stands for all that and more."""
        depth, end = 0, self.at + 1
        while end == self.at + 1 or depth:
            if end >= len(self.text) or self.text[end] in "$`<>":
                raise UnreadableError("it holds a pattern in brackets that is not closed or too odd")
            depth += {"(": 1, ")": -1}.get(self.text[end], 0)
            end += 1
        self.at = end
        return "*"

    def _find(self, letter: str, start: int) -> int:
        end = self.text.find(letter, start)
        if end < 0:
            raise UnreadableError(f"a {letter} is not closed")
        return end

    def _in_quotes(self, end: str) -> str:
        """Read what stands between double quotes, or all of it if `end` is empty, as in a here-document."""
        parts = []
        special = {"\\", "$", "`", end}
        while self.text[self.at:self.at + 1] != end:
            if self.at >= len(self.text):
                raise UnreadableError('a " is not closed')
            letter = self.text[self.at]
            if self.text.startswith("\\\n", self.at):
                self.at += 2
            elif letter == "\\" and self.text[self.at + 1:self.at + 2] in special and self.at + 1 < len(self.text):
                parts.append(quoted(self.text[self.at + 1]))
                self.at += 2
            elif letter in "$`":
                parts.append(self._expansion(in_quotes=True))
            else:
                parts.append(quoted(letter))
                self.at += 1
        return "".join(parts)

    def _double(self, text: str) -> None:
        """Find the commands in text that is treated like text in double quotes."""
        reader = _Reader(text, self.unclear, self.numbers)
        reader._in_quotes("")
        self.inner += reader.inner
        self.given += reader.given

    def _nested(self, sign: str, command: Command) -> str:
        name = f"#{next(self.numbers)}"
        self.inner.append((name, sign, command))
        return name

    def _expansion(self, *, in_quotes: bool) -> str:  # noqa: C901, PLR0911 - one step per form
        """Read something that starts with $ or a backquote."""
        form = "\3{}\2" if in_quotes else _VARIABLE
        if self.text[self.at] == "`":
            match = re.compile(r"`((?:[^`\\]|\\.)*)`", re.DOTALL).match(self.text, self.at)
            if match is None:
                raise UnreadableError("a ` is not closed")
            self.at = match.end()
            reader = _Reader(re.sub(r"\\([`$\\])", r"\1", match[1]), self.unclear, self.numbers)
            return form.format(self._nested("$", reader.script()))
        self.at += 1
        rest = self.text[self.at:self.at + 2]
        if rest == "((" and (inside := self._arithmetic(self.at + 2)) is not None:
            self._double(inside)
            return UNKNOWN
        if rest[:1] == "(":
            self.at += 1
            return form.format(self._nested("$", self._until(")")))
        if rest[:1] == "{":
            return self._parameter(form)
        if rest[:1] == "'" and not in_quotes:
            match = re.compile(r"'((?:[^'\\]|\\.)*)'", re.DOTALL).match(self.text, self.at)
            if match is None:
                raise UnreadableError("a ' is not closed")
            self.at = match.end()
            return quoted(_ESCAPE.sub(_unescape, match[1]))
        if rest[:1] == '"' and not in_quotes:
            return ""
        if match := _NAME.match(self.text, self.at):
            self.at = match.end()
            return form.format(match[0])
        if re.match(r"[0-9@*#?$!-]", rest):
            self.at += 1
            if rest[0] in "0123456789@*":
                return form.format("@[@]" if rest[0] == "@" else rest[0])
            return "1" if rest[0] in "?$!" else UNKNOWN  # some number, and that of the arguments can count
        return "$"

    def _parameter(self, form: str) -> str:  # noqa: C901, PLR0911 - one step per form
        """Read ${…}. Only some forms have a value we can know."""
        depth, end = 1, self.at + 1
        while depth:
            if end >= len(self.text):
                raise UnreadableError("a { is not closed")
            depth += {"{": 1, "}": -1}.get(self.text[end], 0)
            if match := (_STRING if "\1" in form else _QUOTED).match(self.text, end):
                end = match.end()
            else:
                end += 2 if self.text[end] == "\\" else 1
        inside, self.at = self.text[self.at + 1:end - 1], end
        if (match := re.fullmatch(r"([A-Za-z_]\w*)\[\*\]|\*", inside)) and "\3" in form:
            return form.format(f"{match[1] or ''}*")  # all of them in one word
        if match := re.fullmatch(r"(?:([@*])|([A-Za-z_]\w*)\[([@*])\])(?::\s?(\d+)(?::(\d+))?)?", inside):
            part = "".join(f":{number}" for number in match.groups()[3:] if number)
            if "*" in {match[1], match[3]} and "\3" in form:  # a part of them, in one word
                return form.format(f"{match[2] or ''}*{part}")
            return form.format(f"{match[2] or '@'}[{match[1] or match[3]}]{part}")
        if match := re.fullmatch(r"([A-Za-z_]\w*|\d)(?:\[([^\]$`]*)\])?", inside):
            return form.format(match[1])
        self.unclear.append(_OPERATOR.sub(" ", inside, count=1) if _OPERATOR.match(inside) else inside)
        self._double(inside)
        if match := re.match(r"([A-Za-z_]\w*):?=(.*)", inside, re.DOTALL):
            self.given.append((match[1], match[2] if _CUT.fullmatch(inside) else UNKNOWN))
        if match := re.match(r"([A-Za-z_]\w*|\d):?\?", inside):
            return form.format(match[1])
        if re.match(r"!?[A-Za-z_]\w*(?:\[[@*]\]|@$)|[@*]", inside):  # "${name[@]%.md}" and the like
            return _SEVERAL
        return form.format(inside) if _CUT.fullmatch(inside) or _SWAP.fullmatch(inside) else UNKNOWN

    def _sets(self, inside: str) -> Iterator[str]:
        """Yield the variables that a calculation changes, as words that say so."""
        self._double(inside)
        for match in _SETS.finditer(inside):
            yield f"{match[1] or match[2]}={UNKNOWN}"

    def _arithmetic(self, start: int) -> str | None:
        """Return what is between (( and )), and go behind it. None if these are two brackets."""
        depth = 0
        for end in range(start, len(self.text)):
            if self.text.startswith("))", end) and not depth:
                self.at = end + 2
                return self.text[start:end]
            depth += {"(": 1, ")": -1}.get(self.text[end], 0)
            if depth < 0:
                break
        return None


def unescape(text: str) -> str:
    """Return a text with \\n, \\x41 and the like turned into what they stand for."""
    return _ESCAPE.sub(lambda match: ZERO if _unescape(match) == "\0" else _unescape(match), text)


def _unescape(match: re.Match[str]) -> str:
    code = match[1]
    if code[0] in "xuU" and len(code) > 1:
        return chr(int(code[1:], 16) % 0x110000)
    if code[0] in "01234567":
        return chr(int(code, 8) % 256)
    return {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "e": "\33", "E": "\33", "f": "\f",
            "v": "\v"}.get(code, code)


def list_part(word: str) -> tuple[str, int, int | None] | None:
    """Return the name in a word that is just "${name[@]:1:2}", how many values it leaves out, and how many it takes."""
    match = _LIST.fullmatch(word)
    return _part(match) if match else None


def _part(match: re.Match[str]) -> tuple[str, int, int | None]:
    left_out = int(match[2] or 0)
    return (match[1], max(0, left_out - 1) if match[1] == "@" else left_out, int(match[3]) if match[3] else None)


def around_list(word: str) -> tuple[str, str, str] | None:
    """Cut a word such as "x${name[@]}y" into what stands before its first list, the list, and what follows it."""
    match = _LIST.search(word)
    return (word[:match.start()], match[0], word[match.end():]) if match else None


def expand(word: str, variables: Mapping[str, frozenset[str]]) -> list[list[str]]:
    """Return what a word can turn into: for each possibility the words that come out of it.

    Patterns such as * are still in them; `plain` makes a word readable.
    """
    found: dict[tuple[str, ...], None] = {}
    alternatives = [_with_values(part, variables) for part in braces(word)]
    if _product([len(part) for part in alternatives]) > MAX_WORDS:
        alternatives = [[_IN_WORD.sub(UNKNOWN, part)] for part in braces(word)]
    open_to_many = "\1" in word
    vanishes = open_to_many and "\3" not in word  # without quotes, an empty value leaves no word behind
    for parts in itertools.product(*alternatives):
        pieces = [piece for part in parts for piece in (split(part, _CUT_HERE) or ([] if vanishes else [part]))]
        found[tuple(Many(piece) if open_to_many and UNKNOWN in piece else piece for piece in pieces)] = None
    return [list(words) for words in found]


def choices(word: str) -> str:
    """Return a pattern in which +(a|b), @(a|b) and ?(a) stand as {a,b}, as many programs read them."""
    before = ""
    while before != word:
        before = word
        word = re.sub(r"([+@?*!])\(([^()]*)\)", lambda match: "*" if match[1] in "*!" else (
            f"{{{',' if match[1] == '?' else ''}{match[2].replace('|', ',')}}}" if match[1] == "?" or "|" in match[2]
            else match[2]), word)
    return word


def _product(numbers: list[int]) -> int:
    result = 1
    for number in numbers:
        result *= number
        if result > MAX_WORDS:
            break
    return result


def braces(word: str) -> list[str]:
    """Return {a,b}c as ac and bc."""
    words, before = [word], 0
    while len(words) != before:
        before = len(words)
        words = [new for old in words for new in _open_first(old)]
        if len(words) > MAX_WORDS:
            raise UnreadableError("it stands for too many words")
    return words


def _open_first(word: str) -> Iterator[str]:
    match = _BRACES.search(word)
    if match is None:
        yield word
        return
    for part in match[1].split(",") if match[1] is not None else _range(match[2], match[3]):
        yield word[:match.start()] + part + word[match.end():]


def _range(first: str, last: str) -> list[str]:
    """Return the words of {1..9} or {a..z}."""
    if first.isalpha() != last.isalpha():
        return [UNKNOWN]
    low, high = sorted(map(ord, (first, last)) if first.isalpha() else map(int, (first, last)))
    if high - low > MAX_WORDS:
        return [UNKNOWN]
    if first.isalpha():
        return [chr(code) for code in range(low, high + 1)]
    padded = max(map(len, (first, last))) if any(re.match(r"-?0\d", end) for end in (first, last)) else 0
    return [f"{number:0{padded}d}" for number in range(low, high + 1)]


def _with_values(word: str, variables: Mapping[str, frozenset[str]]) -> list[str]:
    names = list(dict.fromkeys(match[2] for match in _IN_WORD.finditer(word)))
    values = [_values(name, variables) for name in names]
    if _product([len(options) for options in values]) > MAX_WORDS:
        return [_IN_WORD.sub(UNKNOWN, word)]
    splits = "".join(variables.get("IFS", (" \t\n",)))
    return [_filled(word, dict(zip(names, chosen, strict=True)), splits) for chosen in itertools.product(*values)]


def _values(name: str, variables: Mapping[str, frozenset[str]]) -> list[str]:
    """Return what ${name} can be, also in the forms ${name%end}, ${name#start} and ${name:-default}."""
    name = re.split(r"\[[@*]\]", name)[0]
    if match := _SWAP.fullmatch(name):
        return sorted({_swapped(value, match) for value in variables.get(match[1], {UNKNOWN})})
    match = _CUT.fullmatch(name)
    if match is None:
        return sorted(variables.get(name) or variables.get(name.rstrip("*"), frozenset({UNKNOWN})))
    values, kind, default = variables.get(match[1]), match[2], match[3]
    if kind == "%" and default == "/*":  # of a path that is not known to the end, this can be any folder in it
        return sorted({_without(value, kind, default) for value in values or {UNKNOWN}} | {
            f"{_known_folder(value)}{UNKNOWN}" for value in values or () if UNKNOWN in value})
    if kind[-1] in "-=":
        homes = {home + default[1:] for home in variables.get("HOME", ()) if re.match(r"~(/|$)", default)}
        return sorted({*(values or ()), default, *homes})
    return sorted({_without(value, kind, default) for value in values or {UNKNOWN}})


def _known_folder(value: str) -> str:
    """Return the start of a path that is known, with the / at its end."""
    before = value.partition(UNKNOWN)[0]
    return before[:before.rfind("/") + 1]


def _swapped(value: str, match: re.Match[str]) -> str:
    """Return a value in the form ${name/old/new}."""
    old, new = match[3], match[4]
    if UNKNOWN in value:  # its folder stays what it is, or gets the change as well
        folder = _known_folder(value) if "/" not in old + new else ""
        if old[0] not in "#%" and old in folder:
            folder = folder.replace(old, new, -1 if match[2] == "//" else 1)
        elif old[0] == "#" and folder.startswith(old[1:]):
            folder = new + folder[len(old) - 1:]
        return f"{folder}{UNKNOWN}"
    if match[2] == "/" and old[0] in "#%":  # only at the start, or only at the end
        if old[0] == "#":
            return new + value[len(old) - 1:] if value.startswith(old[1:]) else value
        return value.removesuffix(old[1:]) + new if value.endswith(old[1:]) else value
    return value.replace(old, new, -1 if match[2] == "//" else 1)


def _without(value: str, kind: str, cut_off: str) -> str:
    form = pattern(cut_off)
    if UNKNOWN in value:
        folder = _known_folder(value)
        if kind == "%" and cut_off == "/*":
            return folder.rstrip("/") or UNKNOWN
        # An ending without a / and a * is in the last part of a path.
        return f"{folder}{UNKNOWN}" if kind[0] == "%" and not re.search(r"[/*?\[]", cut_off) else UNKNOWN
    cuts = range(len(value) + 1)
    if kind in {"%", "##"}:  # the shortest end, or the longest start
        cuts = cuts[::-1]
    for cut in cuts:
        part, rest = (value[cut:], value[:cut]) if kind[0] == "%" else (value[:cut], value[cut:])
        if form.fullmatch(part):
            return rest
    return value


def _filled(word: str, values: Mapping[str, str], splits: str) -> str:
    apart = {ord(space): quoted(space) for space in " \t\n"} | {ord(letter): _CUT_HERE for letter in splits}
    return _IN_WORD.sub(lambda match: quoted(values[match[2]]) if match[1] == "\3" else
                        values[match[2]].translate(apart), word)
