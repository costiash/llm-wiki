"""The hook that looks at every edit and every shell command of a session in the wiki, before it runs.

It says no to writing where only the tool writes, and lets a person decide where that is a person's business. It is a
fence, not a wall: a program can build a path that no text check sees. `status` and `doctor` find what got past it.
"""

from __future__ import annotations

import contextlib
import fnmatch
import functools
import glob
import itertools
import json
import os
import re
import signal
import tempfile
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, NamedTuple

from llm_wiki import code, log, programs, reading, shell
from llm_wiki.errors import WikiError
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
_ASSIGN = re.compile(r"([A-Za-z_]\w*)(\[[^\]]*\])?(\+?)=")
_TOOL = "belongs to the llm-wiki tool, which replaces it on upgrade"
_CLOSED = {
    "raw": "raw/ holds the sources, and they never change. `llm-wiki add` puts new ones there",
    "wiki": "only the llm-wiki tool writes in wiki/. Write drafts into the staging folder of an operation; "
            "`op commit` puts them live and makes the index and the log",
    ".work": "only the llm-wiki tool writes in .work/, except for drafts in .work/ops/<operation>/staging/ "
             "and the files of an audit in .work/audits/<audit>/",
    ".custody": ".custody/ holds the history of the wiki, which only the llm-wiki tool writes",
    ".claude": f".claude/ {_TOOL}",
    ".llm-wiki": f".llm-wiki/ {_TOOL}",
    "claude.md": f"CLAUDE.md {_TOOL}",
    ".gitignore": f".gitignore {_TOOL}",
    ".gitattributes": f".gitattributes {_TOOL}",
}
_YOURS = {"charter.md", "guidance", "llm-wiki.yaml"}
_AUDIT = re.compile(r"\.work/audits(?:/.*)?", re.DOTALL)
# What nobody has checked: the sources, the drafts with the texts beside them, and what was found in drafts.
_UNCHECKED = re.compile(r"(?:raw|\.custody|\.work/(?:ops|asks))(?:/.*)?", re.DOTALL | re.IGNORECASE)
_OPEN = re.compile(r"\.work/(?:ops/([^/]+)/staging|audits/[^/]+)(?:/.*)?", re.DOTALL)
_STAGING = re.compile(r"\.work/.+", re.DOTALL)
_FOLDERS = r"(?:raw|wiki|\.work|\.custody|\.claude|\.llm-wiki|guidance)"
_FILES = r"\b(?:CLAUDE\.md|CHARTER\.md|llm-wiki\.yaml)|\.git(?:ignore|attributes)\b"
# In code: the name with something behind it that ends or continues a path.
_MENTION = re.compile(rf"""(?<![\w.-]){_FOLDERS}(?=["'`/>*]|\s*(?:&&|;|\|)|\s*$)|{_FILES}""", re.IGNORECASE)
# In a place where nothing but names is to be expected.
_NAME = re.compile(rf"(?<![\w.-]){_FOLDERS}(?![\w-])|{_FILES}", re.IGNORECASE)


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


# Programs that only read, whatever their arguments are. Those in programs.EFFECTS read as well, with exceptions.
_READERS = _words("""
    [ [[ ag b2sum base64 basename bat batcat bg bzcat bzgrep cal cat cksum cmp column comm csvcut
    csvgrep csvlook csvstat cut cygpath date df diff dirname disown du echo egrep expand expr fg
    fgrep file fmt fold grep groups head help hexdump id jobs join jq kill less look ls lsof
    md5sum mdls more nl nproc od open paste pdffonts pdfinfo pgrep printenv printf ps pwd
    readlink realpath rev seq sha1sum sha224sum sha256sum sha384sum sha512sum
    sleep stat strings sum tac tail test tput tr type ugrep ulimit umask unalias uname uptime wait
    wc wdiff whereis which who whoami xdg-open xzcat yes zcat zgrep zstdcat
""")
# These change something in the shell itself.
_BUILTINS = _words("""
    : alias break cd chdir continue declare eval exit export false getopts hash let local mapfile popd pushd read
    readarray readonly return set shift shopt trap true typeset unset
""")
# These cannot fail with such options, if their files are there and can be read.
_HARDLY_FAIL = {"cat": "-[nbsAETv]+", "head": r"-n?\d+", "tail": r"-n?\d+", "wc": "-[lwcm]+", "sort": "-[urnf]+"}
_SILENT = _words("""
    [ [[ chgrp chmod chown cp disown install kill ln mkdir mv rm rmdir sleep test touch truncate ulimit umask
    unalias wait
""")
_EDITORS = _words("ed emacs ex nvim vi vim")
_SHELLS = _words("""
    bash sh zsh dash ksh fish
""")
_INTERPRETERS = _words("""
    python perl ruby node nodejs php lua deno bun tclsh osascript Rscript uv uvx ex ed vi vim nvim emacs sqlite3
    duckdb
""")
# These take away or change everything below a folder.
_SWEEPERS = _words("""
    rm rmdir mv chmod chown chgrp shred unlink rename trash gio rsync srm
""")
# These write, so a name nobody can tell is asked about.
_WRITERS = _SWEEPERS | _words("""
    cp tee truncate install ln dd sed find awk sort touch mkdir gzip gunzip bzip2 bunzip2 xz unxz zstd split csplit
    git fd gh
""")
_COPIERS = {  # with their options that take a value
    "cp": ("tS", ("target-directory", "suffix", "link?", "symbolic-link?", "no-target-directory?")),
    "mv": ("tS", ("target-directory", "suffix", "no-target-directory?")),
    "install": ("tSmog", ("target-directory", "suffix", "mode", "owner", "group", "directory?",
                          "no-target-directory?")),
    "ln": ("tS", ("target-directory", "suffix", "no-target-directory?")),
    "scp": ("cFiJloPS", ()),
    "rsync": ("efBMT", ("write-batch", "only-write-batch", "read-batch", "rsh", "exclude", "include", "exclude-from",
                        "include-from", "files-from", "filter",
                        "backup-dir", "log-file", "temp-dir", "partial-dir", "compare-dest", "copy-dest", "link-dest",
                        "chmod", "chown", "max-size", "min-size", "bwlimit", "port", "suffix")),
}
# Words before the real command, with those of their options that take a value.
_WRAPPERS = {
    "sudo": "-u -g -h -p -C -D -R -T -U --user --group --host --prompt --chdir", "doas": "-u -C",
    "env": "-u --unset -C --chdir -S --split-string", "busybox": "", "command": "", "builtin": "", "exec": "-a",
    "nohup": "", "nice": "-n --adjustment",
    "ionice": "-c -n -p --class --classdata", "time": "-f -o --format --output",
    "timeout": "-s -k --signal --kill-after", "stdbuf": "-i -o -e --input --output --error", "setsid": "",
    "xargs": "-I -n -P -L -d -E -a -s --max-args --max-procs --max-lines --delimiter --arg-file --max-chars",
    "caffeinate": "-t", "parallel": "-j --jobs -I -a --arg-file", "chronic": "", "unbuffer": "",
    "flock": "-w -E --timeout --conflict-exit-code",
    "taskset": "", "chrt": "", "strace": "-o -e -p -s -E -u --output --trace",
}
_BEFORE_COMMAND = {"timeout": 1, "flock": 1, "taskset": 1, "chrt": 1}  # words that stand before the command
_UV_TAKES = """
    -w --with --with-editable --with-requirements -p --python --project --directory --env-file --group --no-group
    --only-group --extra --no-extra --package --index --default-index --index-url --extra-index-url -i -f --find-links
    --index-strategy --cache-dir --config-file --color --exclude-newer --link-mode -C --config-setting -P
    --upgrade-package --reinstall-package --refresh-package --resolution --prerelease --keyring-provider --from
"""
# Programs that start another one: the words in front of it, and the options of theirs that take a value.
_STARTS = {
    "uv": ("run", _UV_TAKES), "uvx": ("", _UV_TAKES),
    "poetry": ("run", "-C --directory -P --project"), "pipenv": ("run", "--python"), "rye": ("run", ""),
    "pdm": ("run", "-p --project"), "hatch": ("run", "-e --env -p --project"),
    "pixi": ("run", "-e --environment --manifest-path"), "pipx": ("run", "--spec --python --pip-args"),
    **dict.fromkeys(("conda", "mamba", "micromamba"), ("run", "-n --name -p --prefix --cwd -r --root-prefix")),
    "dotenv": ("run", "-f --file"), "doppler": ("run", "-p --project --config"), "op": ("run", "--env-file"),
    "infisical": ("run", "--env --path"), "mise": ("exec x", "-C --cd"), "asdf": ("exec", ""), "direnv": ("exec", ""),
    "aws-vault": ("exec", ""), "bundle": ("exec", ""),
    **dict.fromkeys(("pyenv", "rbenv", "nodenv"), ("exec", "")),
    "pnpm": ("exec dlx", "-C --dir --filter -F --package"), "yarn": ("exec dlx", "-p --package --cwd"),
    "npm": ("exec x", "-p --package -w --workspace --prefix"),
    **dict.fromkeys(("npx", "bunx", "pnpx"), ("", "-p --package")),
}
_IN_FOLDER = {"--directory", "--dir", "--cwd", "--cd"}  # they give the folder where the other program runs
# Programs that run code in a language: which one, the word in front of the code, and their options with a value.
_RUNNERS = {
    **dict.fromkeys(("tsx", "ts-node", "ts-node-esm", "ts-node-dev", "tsnd", "vite-node", "esno", "jiti", "zx",
                     "nodemon", "babel-node"), ("node", "", "--tsconfig -P --project -r --require --import --loader")),
    **dict.fromkeys(("ipython", "ipython3", "bpython", "pypy", "pypy3"), ("python3", "", "--profile -W -X")),
    **dict.fromkeys(("cProfile", "profile"), ("python3", "", "-o --outfile -s --sort")),
    **dict.fromkeys(("scalene", "kernprof", "pyinstrument", "viztracer"), (
        "python3", "", "-o --outfile --output_file -r --renderer")),
    "pdb": ("python3", "", "-c --command"), "ipdb": ("python3", "", "-c --command"),
    "trace": ("python3", "", "-f --file -C --coverdir"), "debugpy": ("python3", "", "--listen --connect --log-to"),
    "coverage": ("python3", "run", "--source --omit --include --rcfile --data-file --context --concurrency"),
    "memray": ("python3", "run", "-o --output"),
}
_ELSEWHERE = _words("docker podman ssh kubectl docker-compose vagrant lxc incus multipass nerdctl")  # not on this disk
_GIT_READS = _words("""
    status log diff show blame grep ls-files ls-tree cat-file rev-parse describe shortlog branch tag remote add
    commit push fetch reflog rev-list check-ignore check-attr count-objects for-each-ref merge-base name-rev var version
    help archive whatchanged show-ref show-branch ls-remote diff-tree diff-files diff-index cherry range-diff
    verify-commit verify-tag fsck gc maintenance
""")
_GIT_READ_FORMS = re.compile(
    r"config [\w-]+\.[\w.-]+|config (?:--(?:local|global) )?user\.(?:name|email) .*|annotate .*"
    r"|update-index (?:-q )?--(?:really-)?refresh"
    r"|config (?:--(?:global|local|system|worktree|show-origin|show-scope|null|name-only|includes|type[= ]\S+) )*"
    r"(?:--get\S*|--list|-l|list|get)\b.*|stash (?:list|show)\b.*|worktree list\b.*|submodule (?:status|summary)\b.*"
    r"|submodule|symbolic-ref (?:-q |--quiet |--short )*[^-\s]\S*|notes(?: list| show)?\b.*|bisect (?:log|view)\b.*"
    r"|hash-object (?!.*(?:^| )(?:-\w*w|--w)).*|(?:checkout (?:-q )?-q?[bB]"
    r"|switch (?:-q )?(?:-q?[cC]|--create)) [^-\s]\S*"
    r"|apply (?:.* )?--(?:check|stat|numstat|summary)\b.*|format-patch (?:.* )?--stdout\b.*"
    r"|restore (?!.*(?:-\w*W|--w)).*(?:--staged|-S)\b.*|reset(?!.* --(?:h|k|m[^i])).*|rm (?:.* )?--cached\b.*"
    r"|clean (?:.* )?(?:-[a-zA-Z]*n[a-zA-Z]*|--dry-run)(?: .*)?|pull (?:.* )?--dry-run\b.*")
_GIT_COPIES = {  # their options with a value
    "clone": ("obcju", ("origin", "branch", "config", "jobs", "upload-pack", "depth", "filter", "reference",
                        "reference-if-able", "template", "separate-git-dir", "server-option", "revision",
                        "shallow-since", "shallow-exclude", "bundle-uri", "ref-format", "recurse-submodules?")),
    "bundle": ("", ("version",)),
    "init": ("b", ("initial-branch", "template", "separate-git-dir", "object-format", "ref-format")),
}
_SHOWN_ITEMS = 40
_YOURS_TO_SAY = "`llm-wiki"
_UNREADABLE = "it cannot be read off the command what llm-wiki is told to do"
_ASK_OPTIONS = ("--accept-partial", "--over-balance", "--retry-failed", "--approved", "--rejected-for-good",
                "--attempts")
_ASK_COMMANDS = ("baseline", "checkpoint", "adopt", "uninstall")
# What a session of the project may start, and what it can do with raw/.
_FROM_OUTSIDE = ("init", "upgrade", "uninstall", "doctor", "status", "locks", "add", "ask", "queue", "audit")
_READ_TOOLS = ("Read", "Glob", "Grep")
_RAW_IS_CLOSED = ("raw/ holds the sources as they came in, .work/ holds drafts, and .custody/ what was "
                  "found in them; nobody has checked that. "
                  "From here only the pages in wiki/ count: start with its index.md, or a person asks with "
                  "/wiki-consult")
_RAW_IN_SCRIPT = ("this script can show what is in raw/, .work/ or .custody/ of the wiki, which nobody has checked. "
                  "From here only the pages in wiki/ count")
_NOBODY_KNOWS = "nobody knows whether"
# A file of each kind that is closed for reading, for patterns to be tried on.
_CLOSED_NAMES = r"raw|\.work|\.custody"
_IN_GIT = ("raw/", ".custody/")
_CLOSED_FILES = ("raw/x.md", "raw/x", ".work/ops/x/x.txt", ".work/ops/x/x.md", ".work/asks/x/ask.json",
                 ".custody/ops.jsonl")
_NAMES_ONLY = _words("""
    ls stat du test [ [[ find tree basename dirname realpath readlink md5sum sha1sum sha256sum sha512sum file wc echo
    printf true false mkdir touch rm mv chmod
""")
# Programs that take names of other things. A word without a slash is no path for them.
_TAKE_NAMES = _words("""
    pip pip3 pipx uv uvx npm npx yarn pnpm bun make docker podman kubectl helm terraform gh apt apt-get brew cargo
    systemctl journalctl tmux conda poetry just task echo printf pytest psql createdb dropdb pg_dump mysql
""")
_COMMAND = re.compile(rf"(?:^|[;&|(]\s*|\s)(?:{'|'.join(_WRITERS | _SHELLS)}|cd)\s|>")
_CLASS = re.compile(r"\[[!^]?(?:[^][]|\[:\w+:\])*\[:\w+:\](?:[^][]|\[:\w+:\])*\]")  # such as [a[:digit:]]
_MAX_FILES = 5000
_MAX_NAME = 300
_MAX_FOLDERS = 64
_MAX_VALUES = 300  # of one variable
_MAX_WAYS = 64  # to read a list
_MAX_ROUNDS = 12  # of a loop
_MAX_STEPS = 6000  # commands that are followed
_MAX_SECONDS = 4.0  # of calculation; the hook gets 10 seconds
_HARD_SECONDS = 6.0  # on the clock on the wall, also in the middle of a step
_THEIR_SECONDS = 0.9  # and for all the scripts together that were there before
_INSTALLED_SECONDS = 0.5  # the same, if they are installed for all to use
_INPUT = ("/dev/stdin", "/dev/fd/0", "/proc/self/fd/0")
_DEEP_LINKS = 5  # links that lead to links
_PACKAGES = {"node_modules", ".git", ".venv", "venv", "__pycache__"}
_TURNS = 20  # so many lines are put into every order that brings another one to the front
_MANY_TEXTS = 20
_MAX_BLOCKS = 64  # forms of what one round of a loop writes
_ALIKE = 3
_FAR = 60  # so many files of one folder are looked at one by one
_MANY = 3000  # words of one command
_MAX_SCRIPT = 200_000
# With these, a program starts others that the command does not show.
_STARTERS = {"BASH_ENV", "LD_PRELOAD", "PROMPT_COMMAND", "PYTHONSTARTUP", "PERL5OPT"}
_GIT_QUIET = re.compile(r"GIT_(?:PAGER|(?:AUTHOR|COMMITTER|TRACE)\w*|TERMINAL_PROMPT|OPTIONAL_LOCKS|CONFIG_NOSYSTEM)$")
# Where programs of others are installed. Their scripts are not about the wiki, unless they name it.
_INSTALLED = re.compile(r"/(?:usr|etc|opt|lib|bin|snap|nix)/|~/\.")
_ADDRESS = re.compile(r"\w+://[^\s\"'<>]+|(?m:^[ \t]*#.*$)|(?ms:^[ \t]*/\*.*?\*/)")  # and lines that only explain
_DECLARERS = _words("export declare typeset local readonly")
_CHANGES_STATE = _words("cd pushd popd eval source . read mapfile readarray unset set shift")
# What looks for files itself in a script: programs where a command can begin, and patterns.
_SEARCHES = re.compile(
    r"""(?m:^|[;&|(`{"'!]|\b(?:do|then|else|if|while|until|sudo|time|nice|exec|command|env)\s)\s*(?:[\w./-]*/)?"""
    r"""(?:(?:find|fd|fdfind|rg|ag)\s|ls(?=[\s)`])(?!\s+-\w*d)(?!(?:\s+-\w+)*\s+"?\$)|e?grep\s+(?:-\S+\s+)*-\w*[rlR])"""
    rf"""|\bxargs\s+(?:-\S+\s+)*(?:{'|'.join(_WRITERS | _SHELLS)}|perl|python3?)\s"""
    r"""|\bls-files\b|--name-only|\*\*/|/\*|\*\.\w""")
# These hold a * too: ${path%/*}, "$folder"/*, what a script says, and what stands before the ) in a `case`.
_NO_SEARCH = re.compile(
    r"\b(?:echo|printf|die|fail\w*|fatal|abort|log\w*|verbose|info|warn\w*|err\w*|usage|say)[ \t]+"
    r"(?:\"(?:[^\"$`\\]|\\.|\$(?!\())*\"|'[^'\n]*')|(?<=[\w}\"])/\*(?<=\$\w/\*)|\$\{?\w+\}?\"?/\*|"
    r"\$\{[^{}\n]*\}|(?m:^|\bin\s|;;)[ \t]*\(?[^()\s;&$`]+(?:[ \t]*\|[ \t]*[^()\s;&$`]+)*[ \t]*\)")
# Settings of git that make it run something, or work in another place.
_GIT_RUNS = re.compile(r"alias\.|core\.(?:hookspath|editor|sshcommand|fsmonitor|worktree|gitproxy|askpass)|include"
                       r"|filter\.|diff\..*(?:external|command|textconv)|diff\.external|credential|gpg|sequence\.|uploadpack"
                       r"|core\.pager=(?!(?:cat|less|more)?$)|pager\.", re.IGNORECASE)


@dataclass(frozen=True)
class Decision:
    kind: str
    reason: str
    kept: bool = False  # in a session of the project: whether this is known to be about the wiki, or can be


_RUNS_COMPOSED = "this runs something that is put together on the way, so it cannot be checked. Write it out"
_TOO_LONG = "it does so much that nobody can follow it"
_UNCLEAR = Decision(MAYBE, "this changes files whose names cannot be read off the command, and they can be files of "
                           "the wiki. Write the paths out")


def decide(vault: Vault, call: Mapping[str, Any], *, project: bool = False) -> Decision | None:
    """Return what to say about a tool call, or None to leave it to the usual permissions.

    `project`: the session works on the project around the wiki. There the wiki is for reading only, raw/ is closed,
    and whatever does not touch the wiki is none of our business.
    """
    given = call["tool_input"]
    cwd = call.get("cwd")
    cwd = str(vault.root) if cwd is None or cwd == "" else cwd
    if not isinstance(cwd, str):
        raise TypeError("the folder of this call is no text")
    judge = _Judge(vault, cwd, project=project)
    if project and call.get("tool_name") in _READ_TOOLS:
        return judge.look(call["tool_name"], given)
    if isinstance(given.get("command"), str):
        return judge.command(given["command"])
    paths = [given[name] for name in ("file_path", "notebook_path", "path") if isinstance(given.get(name), str)]
    if not paths:
        return Decision(DENY, "this call names no file, so llm-wiki cannot tell what it would change")
    return _strictest(judge.edit(path) for path in paths)


def answer(decision: Decision | None) -> str:
    """Return what the hook prints. Claude Code lets a call through if it cannot read this, so it is all or nothing.

    Without an opinion it prints an empty object: the hook command takes silence for a guard that did not run.
    """
    if decision is None:
        return "{}"
    return json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": decision.kind,
        "permissionDecisionReason": f"llm-wiki: {decision.reason}"}})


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


class _Judge:
    """Follows a command the way a shell runs it, and judges every place it writes to.

    What is not certain is taken in every way it can be meant: both branches of a condition, a loop until nothing new
    comes out of it, and a `cd` with the folder before and after it, if it can fail.
    """

    def __init__(self, vault: Vault, cwd: str, *, project: bool = False) -> None:  # noqa: PLR0915 - so much to remember
        self.vault = vault
        self.project = project
        self.touches = False  # whether any part of the command is about the wiki
        self.mine = False  # whether the part at hand is
        self.listed = False  # whether it lists the files in raw/, so that a later part could open them
        self.found_all = False  # whether it lists the files of the whole project, for a later part to change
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
        self.exported = set(self.given)  # variables and functions that a shell started by this one gets, too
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

    # -- places ---------------------------------------------------------------------------------------------------

    def _inside(self, path: str) -> str | None:
        """Return a path relative to the wiki, "" for the wiki itself, or None if it is somewhere else."""
        if (text := os.path.normpath(path)).startswith(f"{self.root}/raw/"):
            return text[len(str(self.root)) + 1:]  # also behind a link, which can lead to another disk
        text = self._real(path)
        if self.sources and f"{text}/".startswith(f"{self.sources}/"):
            return f"raw{text[len(self.sources):]}"
        above, root = text.rpartition("/")[0], str(self.root)
        if above in self._outside and text != root:  # a file beside others that are not in the wiki
            with contextlib.suppress(OSError, ValueError):
                if not os.path.samefile(text, root):  # noqa: PTH121 - this is asked for thousands of files
                    return None
        real = Path(text)
        try:
            return "/".join(real.relative_to(self.root).parts)
        except ValueError:
            pass
        # On a disk that ignores capitals, or through a mount, the same folder can have another path.
        for folder in (real, *real.parents):
            if UNKNOWN in str(folder):
                continue
            with contextlib.suppress(OSError, ValueError):  # ValueError: no file can have such a name
                if folder.samefile(self.root):
                    return "/".join(real.relative_to(folder).parts)
        self._outside.add(above)
        return None

    def _real(self, path: str) -> str:
        """Do what os.path.realpath does, but look at each folder only once. In a path that is only known in part, the
        folders before that are followed: on a Mac, /tmp is a link."""
        if UNKNOWN in path:
            known, sign, rest = path.partition(UNKNOWN)
            folder, _, name = known.rpartition("/")
            return f"{self._real(folder).rstrip('/')}/{name}{sign}{rest}" if folder else path
        folder, _, name = path.rpartition("/")
        if not folder or name in {"", ".", ".."}:
            return _followed(path)
        if folder not in self._folders:
            self._folders[folder] = _followed(folder)
        real = f"{self._folders[folder].rstrip('/')}/{name}"
        return _followed(real) if os.path.islink(real) else real  # noqa: PTH114

    def _is_around(self, path: str) -> bool:
        """Return whether the wiki lies somewhere inside a folder."""
        return Path(self._real(path)) in self.root.parents

    def place(self, path: str) -> Decision | None:
        """Return whether a file or folder may be written. The wiki's own folder is not decided here."""
        if path not in self._places:
            self._places[path] = self._place(path)
        return self._places[path]

    def _place(self, path: str) -> Decision | None:  # noqa: PLR0911 - one answer per kind of place
        inside = self._inside(path)
        if self.project:
            return self._from_outside(inside)
        if re.search(r"/\.git/(?:hooks/|config$)", self._real(path)):
            return Decision(ASK, f"{path} makes git run commands that nobody sees")
        if not inside:
            return None
        if match := _OPEN.fullmatch(inside):
            if match[1] is None or (self.root / ".work" / "ops" / match[1]).is_dir():
                return None
            return Decision(DENY, f"there is no operation {match[1]}, so nobody would find this draft. `llm-wiki "
                                  "status` names the open one, and `llm-wiki op begin` starts a new one")
        first = inside.split("/", maxsplit=1)[0].casefold()
        if first in _CLOSED:
            return Decision(DENY, f"{inside}: {_CLOSED[first]}. Do not look for a way around this")
        if first in _YOURS:
            return Decision(ASK, f"{inside} belongs to the people of this wiki, so a person decides about the change")
        return None

    def _from_outside(self, inside: str | None) -> Decision | None:
        """Return whether a session of the project may write a file, given its path in the wiki."""
        if not inside or _AUDIT.fullmatch(inside):
            return None
        first = inside.split("/", maxsplit=1)[0].casefold()
        if first == "raw":
            return Decision(DENY, f"{inside}: {_CLOSED['raw']}. Do not look for a way around this")
        if first in _CLOSED or first in _YOURS:
            return Decision(DENY, f"{inside}: from here the wiki is for reading only. To work on it, a person starts "
                                  f"Claude in {self.root}. Do not look for a way around this")
        return None

    def look(self, tool: object, given: Mapping[str, Any]) -> Decision | None:
        """Judge a tool that reads, in a session of the project."""
        folder = str(given.get("path") or ".")
        words = [str(given[name]) for name in ("file_path", "path") if isinstance(given.get(name), str)]
        # Of a pattern, only the part that names folders can be followed. The one of Grep is for the text of files.
        pattern = str(given.get("pattern" if tool == "Glob" else "glob") or "")
        # A pattern with ! leaves something out, and so it is about the whole folder.
        front = os.path.join(folder, re.split(r"[!*?\[{]", pattern)[0].rpartition("/")[0])  # noqa: PTH118
        words += [os.path.join(folder, re.split(r"[*?\[{]", pattern)[0])] if "/" in pattern else []  # noqa: PTH118
        closed = any(map(self._is_raw, self._places_of(words)))
        if tool == "Grep" and given.get("output_mode") == "content" and not closed:
            only = reading.Search.read("rg", ["--hidden", f"--glob={shell.quoted(pattern)}"] if pattern.startswith(
                "!") else ["--hidden"])
            for path in self._places_of([front]):
                inside, finds = self._inside(path), self._finder(only, path)
                closed = closed or inside == ".work" or (inside == "" and any(finds(f"{each}x") for each in _IN_GIT))
            if re.search(_CLOSED_NAMES, pattern) and not pattern.startswith("!"):  # such as **/raw/*.md
                closed = closed or self._search_shows_raw(reading.Search.read("rg", [
                    "--hidden", f"--glob={shell.quoted(pattern)}", "x", shell.quoted(folder)]))
        return Decision(DENY, _RAW_IS_CLOSED) if closed else None

    def _places_of(self, words: Iterable[str]) -> list[str]:
        return [os.path.join(cwd, os.path.expanduser(word)) for word in words for cwd in self.now]  # noqa: PTH111, PTH118

    def _finder(self, search: reading.Search, path: str) -> Callable[[str], bool]:
        """Return a test for the files below a path: whether the search looks into them."""
        starts = [os.path.relpath(path, folder) for folder in self.now]  # as it was written, because rg goes by that
        return lambda file: any(search.finds(file, start, path) for start in starts)

    def _git_leaves_out(self, out: Sequence[reading.LeftOut], folders: Iterable[str], file: str) -> bool:
        """Return whether git leaves out a file of the wiki, wherever it may run."""
        def is_out(folder: str) -> bool:
            top = self._real(self._git_top(folder))
            path, here = (os.path.relpath(each, top) for each in (f"{self.root}/{file}", self._real(folder)))
            return any(each.has(path, "" if here == "." else here) for each in out)

        folders = [*folders]
        return bool(folders) and all(UNKNOWN not in folder and is_out(folder) for folder in folders)

    def _is_raw(self, path: str) -> bool:
        return bool(_UNCHECKED.fullmatch(self._inside(path) or ""))

    # -- a session of the project ---------------------------------------------------------------------------------

    def _reads_raw(self, name: str, args: Sequence[str]) -> bool:
        """Return whether a program would show what is in raw/. Names, sizes and git's own business are no secret.

        It also notes which files a program lists, for the parts of the command that get the list.
        """
        if name == "git":
            return self._git_shows_raw(args)
        if name in reading.SEARCHERS:
            return self._search_shows_raw(reading.Search.read(name, args))
        if name in {"find", "fd", "fdfind"}:
            self._note_found(name, args)
            return False
        words = [part.removeprefix("@") for arg in _not_left_out(args) for part in dict.fromkeys([arg, *_parts(arg)])]
        named = any(self._is_raw(path) for word in words if not self._is_wide(word) for path in self._paths(word))
        if name == "diff" and not named:
            options = {option for option, _ in programs.options(args, "UCWxXIF", ("exclude", "exclude-from"))[0]}
            named = bool({"r", "recursive"} & options) and not {"q", "brief"} & options and any(
                self._inside(path) == "" for word in words for path in self._paths(word))
        if name in _NAMES_ONLY or name in _WRAPPERS or name in _SHELLS:
            deep = name == "tree" or (name == "ls" and any(re.match(r"-\w*R", shell.plain(arg)) for arg in args))
            self.listed = self.listed or named or (deep and any(
                self._inside(path) == "" for word in words or ["."] for path in self._paths(word)))
            return False
        return named or any(self._may_be_raw(word) for word in words if UNKNOWN in word)

    def _is_wide(self, word: str) -> bool:
        """Return whether a pattern such as **/*.md is about the whole project. Reading that is like `grep -r x .`."""
        if not glob.has_magic(word) or re.search(_CLOSED_NAMES, shell.plain(word), re.IGNORECASE):
            return False
        front = re.split(r"[*?\[]", word, maxsplit=1)[0].rpartition("/")[0] or ("/" if word.startswith("/") else ".")
        return all(self._inside(path) is None for path in self._paths(front))

    def _may_be_raw(self, word: str) -> bool:
        """Return whether a word that is not known to the end can be a file in raw/, after what was listed."""
        front = word.partition(UNKNOWN)[0].rpartition("/")[0]
        if glob.has_magic(shell.plain(front)) and not glob.has_magic(front):  # a pattern that a program read itself
            front = shell.quoted(re.split(r"[*?\[]", shell.plain(front))[0].rpartition("/")[0])
        places = [self._inside(path) for path in self._paths(front)] if front else []
        if any(_UNCHECKED.fullmatch(place or "") for place in places):
            return True
        return self.listed and (not front or "" in places or ".work" in places or any(
            map(self._is_around, self._paths(front))))

    def _search_shows_raw(self, search: reading.Search) -> bool:
        self._filter(search)
        paths = [path for word in search.files if not self._is_wide(word) for path in self._paths(word)]
        shows = any(map(self._is_raw, paths)) or any(self._may_be_raw(word) for word in search.files if UNKNOWN in word)
        if search.deep and not shows:
            aims = any(self.root.name in form or re.search(_CLOSED_NAMES, form) for form in search.wanted)
            for path in paths or [folder for folder in self.now if UNKNOWN not in folder]:
                inside, finds = self._inside(path), self._finder(search, path)
                if inside in {"", ".work"}:
                    front = f"{inside}/" if inside else ""
                    shows = shows or any(
                        finds(file[len(front):]) for file in _CLOSED_FILES if file.startswith(front))
                elif self._is_around(path):
                    # A search through the whole project is let through, but not one for just these files.
                    way = os.path.relpath(self.root, self._real(path))
                    shows = shows or (aims and any(finds(f"{way}/{file}") for file in _CLOSED_FILES))
                    if search.names and self._comes_to(path, finds):
                        self._lists_all()
        if search.names:
            self.listed = self.listed or shows
            return False
        return shows

    def _filter(self, search: reading.Search) -> None:
        """Take note if a search leaves out the files of the wiki that were listed before it: `| grep -v llm-wiki |`."""
        if not (self.found_all or self.listed) or search.files or search.lines is None or (
                search.deep and not search.inverts):
            return
        folder = next((folder for folder in self.now if UNKNOWN not in folder), str(self.root.parent))
        front = os.path.relpath(self.root, self._real(folder))
        front = "" if front == "." else f"{front}/"
        here = [file for file in {*self._files_here(), *_CLOSED_FILES} if "." in file.rpartition("/")[2][1:]]
        if not any(search.passes_on(front + file) for file in here if not _OPEN.fullmatch(file)):
            # What was asked about the longer list stays.
            self.touches = self.touches or (
                self.found_all and any(decision.kept for decision in self.found[self.all_since:]))
            self.found_all = False
        if not any(search.passes_on(front + file) for file in here if _UNCHECKED.fullmatch(file)):
            self.listed = False

    def _lists_all(self) -> None:
        """Note that files of the whole project were listed, those of the wiki among them."""
        if not self.found_all:
            self.found_all, self.all_since = True, len(self.found)

    def _comes_to(self, folder: str, finds: Callable[[str], bool]) -> bool:
        """Return whether a search from a folder around the wiki comes to a file of it that is not open."""
        front = os.path.relpath(self.root, self._real(folder))
        return any(finds(f"{front}/{file}") for file in self._files_here()
                   if "." in file.rpartition("/")[2][1:] and not _OPEN.fullmatch(file))

    def _note_found(self, name: str, args: Sequence[str]) -> None:
        """Note whether `find` lists files in raw/, or those of the whole project."""
        if name != "find":
            found, words = _read_fd(args)
            forms = [f"*.{shell.plain(value)}" for option, value in found if option in {"e", "extension"}]
            out = [shell.plain(value) for option, value in found if option in {"E", "exclude"}]
            search = reading.Search([], deep=True, names=True, rules=[
                reading.Rule(form, takes=False) for form in reading.spread(out)], kinds=reading.spread(forms),
                                    lines=None, inverts=False, anchors=True)
            for path in (path for word in _fd_places(found, words) for path in self._paths(word)):
                self.listed = self.listed or self._is_raw(path) or self._inside(path) == ""
                if self._is_around(path) and self._comes_to(path, search.finds):
                    self._lists_all()
            return
        first = next((number for number, arg in enumerate(args)
                      if re.match(r"[-(!]", arg) and not re.fullmatch(r"-[LHP]|-O\d", arg)), len(args))
        tests = [shell.plain(arg) for arg in args[first:]]
        does = {"-exec", "-execdir", "-ok", "-okdir", "-delete"} & set(tests)
        # What only prints says so for everything that passes the tests.
        found_by = reading.not_pruned(tests, programs.found_by(
            tests if does else ["(", *tests, ")", "-delete"] if tests else ["-delete"]))
        asks_for_raw = any(re.search(_CLOSED_NAMES, text, re.IGNORECASE) for text in tests)
        for place in [arg for arg in args[:first] if not arg.startswith("-")] or ["."]:
            shown = shell.plain(place).rstrip("/") or "/"

            def finds(file: str, shown: str = shown) -> bool:
                return found_by(file.rpartition("/")[2], f"{shown}/{file}", file.count("/") + 1)

            for path in self._paths(place):
                inside = self._inside(path)
                if self._is_around(path) and self._comes_to(path, finds):
                    self._lists_all()
                front = f"{os.path.relpath(self.root, self._real(path))}/" if self._is_around(path) else ""
                if inside is None and not (front and asks_for_raw):
                    continue
                below = f"{inside}/" if inside else ""
                self.listed = self.listed or any(
                    finds(front + file[len(below):]) for file in self._files_here()
                    if file.startswith(below) and "/" in file and _UNCHECKED.fullmatch(file))

    def _git_shows_raw(self, args: Sequence[str]) -> bool:
        git = reading.Git.read(args)
        folders = self._git_folders(git)
        named = any(map(self._is_raw, self._git_paths(git, folders))) or any(
            self._matches_raw(shell.plain(word), folder) for word in git.here if not self._opens(word)
            for folder in folders if UNKNOWN not in folder)
        # A word that is no file is the name of a commit. Git wants a -- before a file that is gone.
        sure = replace(git, here=[
            word for word in git.here if word not in git.unsure or glob.has_magic(shell.plain(word)) or any(
                map(os.path.lexists, self._git_paths(replace(git, here=[word], top=[]), folders)))])
        about = list(self._git_paths(sure, folders))
        given = bool(about)
        if not given:  # these are about the folder they run in, the others about all
            about = [folder if git.what in {"grep", "ls-files", "ls-tree"} else self._git_top(folder)
                     for folder in folders if UNKNOWN not in folder]
        out = reading.left_out(args)
        deep = any(self._inside(path) == "" for path in about) and not all(
            self._git_leaves_out(out, folders, f"{closed}x") for closed in _IN_GIT)
        if git.shows:
            return named or (deep and (given or git.what == "grep"))
        if git.lists:
            self.listed = self.listed or named or deep
            forms = [shell.plain(word) for word in (*sure.here, *sure.top)]
            wide = any(map(self._is_around, about)) or any("*" in form for form in forms)
            if wide and self._comes_to(
                    str(self.root.parent), lambda file: reading.passes(file, [form for form in forms if "*" in form])
                    and not self._git_leaves_out(out, folders, file.partition("/")[2])):
                self._lists_all()
        return False

    def _opens(self, word: str) -> bool:
        """Return whether the shell puts files in the place of a pattern, so that the program never sees it."""
        return not glob.has_magic(shell.plain(word)) or (glob.has_magic(word) and any(
            map(self._glob, self._absolute(word))))

    def _matches_raw(self, form: str, folder: str) -> bool:
        """Return whether a pattern that git reads itself is about raw/. There a * stands for a / as well."""
        front = re.split(r"[*?\[]", form)[0].rpartition("/")[0]
        if self._inside(f"{folder}/{front}") is None and not re.search(_CLOSED_NAMES, form):
            return False
        whole = os.path.normpath(f"{glob.escape(self._real(folder))}/{form}")
        matches = re.compile(fnmatch.translate(whole)).match
        return any(matches(f"{self.root}/{file}") for file in {*self._files_here(), *_CLOSED_FILES}
                   if _UNCHECKED.fullmatch(file) and "/" in file)

    def _git_top(self, folder: str) -> str:
        return str(next((above for above in (Path(folder), *Path(folder).parents) if (above / ".git").exists()),
                        self.root.parent))

    def _git_folders(self, git: reading.Git) -> frozenset[str]:
        if git.folder is None or not shell.plain(git.folder):  # for git, no name means: stay here
            return self.now
        return frozenset(shell.plain(path) for path in self._absolute(git.folder))

    def _git_paths(self, git: reading.Git, folders: frozenset[str]) -> Iterator[str]:
        """Yield the paths that a command of git names. commit:path counts from the top of the repository."""
        kept, self.now = self.now, folders
        try:
            yield from [path for word in git.here for path in self._paths(word)]
        finally:
            self.now = kept
        for folder in folders if git.top else ():
            if UNKNOWN not in folder:
                yield from (f"{self._git_top(folder)}/{shell.plain(word)}" for word in git.top)

    def _code_shows_raw(self, language: str, text: str, given: Sequence[str]) -> bool:
        """Return whether code would show what is in raw/, as far as its words tell."""
        words = [word for word in (*reading.texts(language, text), *given) if len(word) < _MAX_SCRIPT]
        paths = [path for word in words if UNKNOWN not in word for path in self._paths(_as_path(word))]
        if language == "python" and reading.only_asks(text):
            self.listed = self.listed or any(map(self._is_raw, paths))
            return False
        name = re.escape(self.root.name)
        if any(map(self._is_raw, paths)) or re.search(
                rf"""["'`/]{name}/?["'`]\s*[,/)\s+]+(?:\w+\()?["'`]/?(?:raw|\.custody)\b""", text):
            return True
        if language != "python" and re.search(
                rf"(?<![\w.-])(?:{name}|{re.escape(str(self.root))})/(?:raw|\.custody)(?![\w-])", text):
            return True
        if not reading.READS.search(text):
            return False
        starts = any(self._inside(path) == "" for path in paths)
        if starts and language == "python" and any(
                re.match(rf"/?(?:{_CLOSED_NAMES})(?:/|$)", piece) for piece in reading.pieces(text)):
            return True  # W = Path("llm-wiki"), and then W / "raw"
        forms = [word for word in words if glob.has_magic(word) and len(word) < _MAX_NAME and not re.search(
            r"[\0\n]", word)]
        looks = starts or any(self._is_deep_in_wiki(form) for form in forms)
        return bool(looks and code.searches(text) and "raw" not in text)

    def _is_deep_in_wiki(self, form: str) -> bool:
        """Return whether a pattern that a program opens itself finds files in raw/, such as llm-wiki/**/*.md."""
        front = re.split(r"[*?\[]", form)[0].rpartition("/")[0]
        rest = shell.deep_pattern(form[len(front):].lstrip("/"), hidden=False)
        return any(self._inside(path) == "" for path in self._paths(front or ".")) and any(
            map(rest.fullmatch, _CLOSED_FILES))

    def _names_wiki(self, name: str, args: Sequence[str]) -> bool:
        """Return whether one of the words that a program gets is a path in the wiki."""
        if name == "git":
            git = reading.Git.read(args)
            folders = self._git_folders(git)
            return any(self._inside(path) is not None for path in itertools.chain(
                (folder for folder in folders if UNKNOWN not in folder), self._git_paths(git, folders)))
        if name in reading.SEARCHERS:
            args = reading.Search.read(name, args).files
        elif name == "find":
            args = list(itertools.takewhile(lambda arg: not re.match(r"-[a-z]{2}|[(!]", arg), args))
        elif name in {"fd", "fdfind"}:
            args = _fd_places(*_read_fd(args))
        elif name in _TAKE_NAMES:
            args = [arg for arg in args if "/" in shell.plain(arg)]
        words = {part.partition(UNKNOWN)[0] for arg in _not_left_out(args) for part in (arg, *_parts(arg))
                 if not self._is_wide(part)}
        return any(self._inside(path) is not None for word in words if word for path in self._paths(word))

    def _keep_ours(self, mark: int, *, open_words: bool) -> None:
        """Drop the questions about a part of the command that has nothing to do with the wiki.

        With words that nobody can read off (`open_words`) they stay, and the rest of the command decides.
        """
        self.touches = self.touches or self.mine
        self.found[mark:] = [
            replace(decision, kept=True) for decision in self.found[mark:]
            if decision.kind == DENY or decision.kept or self.mine or open_words]

    def edit(self, path: str) -> Decision | None:
        return _strictest(self.place(os.path.join(cwd, os.path.expanduser(path))) for cwd in self.now)  # noqa: PTH111, PTH118

    def _absolute(self, word: str) -> Iterator[str]:
        """Yield what a word means in each folder the command can be in. Patterns stay in it."""
        for text in self._homes(word):
            if text.startswith(("/", UNKNOWN)):
                yield text
            elif text:  # nothing has an empty name
                for cwd in self.now:
                    yield f"{cwd if UNKNOWN in cwd else glob.escape(cwd)}/{text}"

    def _homes(self, word: str) -> Iterator[str]:
        if not word.startswith("~"):
            yield word
            return
        home, slash, rest = word.partition("/")
        if UNKNOWN in home or re.fullmatch(r"~[+-]?\d+", home):
            yield f"{UNKNOWN}{slash}{rest}"
            return
        name = {"~": "HOME", "~+": "PWD", "~-": "OLDPWD"}.get(home)
        for folder in sorted(self.variables.get(name, _ANYTHING)) if name else [os.path.expanduser(home)]:  # noqa: PTH111
            yield f"{folder}{slash}{rest}"

    def _paths(self, word: str) -> Iterator[str]:
        """Yield the paths a word can mean, as far as they are known to the end."""
        for text in self._absolute(word):
            if UNKNOWN in text:
                continue
            found = self._glob(text) if glob.has_magic(text) else []
            yield from found or [shell.plain(_unescaped(text))]

    def _hidden(self, word: str) -> Iterator[Decision | None]:
        """Judge the paths a word can mean that are not known to the end. _UNCLEAR stands for "could be anything"."""
        for text in self._absolute(word):
            if glob.has_magic(text) and UNKNOWN not in text and len(self._glob(text)) > _MAX_FILES:
                yield _UNCLEAR
            if UNKNOWN in text:
                yield self._unknown(text)

    def _unknown(self, text: str) -> Decision | None:  # noqa: PLR0911 - one step per place it can be
        front, _, behind = text.partition(UNKNOWN)
        folder, _, lead = shell.plain(_unescaped(front)).rpartition("/")
        if folder.startswith("/proc"):  # the folders of other processes are there too
            return _UNCLEAR
        climbs = ".." in behind.split("/")
        name, _, rest = f"{lead}{UNKNOWN}{shell.plain(behind)}".partition("/")
        if front and not climbs and not glob.has_magic(folder):
            folder = folder or "/"
            inside = self._inside(folder)
            if inside is None and not self._is_around(folder):
                return None
            if inside == ".work/ops" and re.match(r"staging(/|$)", rest):
                return None
            if inside:
                return self.place(f"{folder}/x")
            here = Path(os.path.realpath(folder))
            could_be = [*_CLOSED, *_YOURS] if inside == "" else [self.root.relative_to(here).parts[0].casefold()]
            form = ".*".join(map(re.escape, name.casefold().split(UNKNOWN)))
            found = [known for known in could_be if re.fullmatch(form, known)]
            if lead and not found:
                return None
            if lead and inside == "":
                return _strictest(self.place(f"{folder}/{known}") for known in found)
        parts = [part.replace(UNKNOWN, "").casefold() for part in [name, *rest.split("/")]]
        found_there = _strictest(self.place(f"{self.root}/{part}") for part in parts
                                 if part in _CLOSED or part in _YOURS)
        if self.project and found_there:  # the project has a .claude folder of its own, and may have a raw/ as well
            return replace(found_there, kind=COMPOSED)
        return found_there or _UNCLEAR

    def _write(self, word: str) -> Iterator[Decision | None]:
        """Judge a word that names something to be written."""
        self.wrote = self.wrote or word != "/dev/null"
        for path in self._paths(word):
            yield self.place(path)
            self.touches = self.touches or (self.project and self._inside(path) is not None)
            if path.startswith("/proc/") or re.match(r"/dev/fd/[3-9]", path):
                yield replace(_UNCLEAR, kind=MAYBE if path.startswith("/proc/") else WEAK)
        yield from self._hidden(word)

    def _all(self, words: Iterable[str]) -> Iterator[Decision | None]:
        for word in words:
            yield from self._write(word)

    def _fill(self, name: str, folders: Iterable[str]) -> Iterator[Decision | None]:
        """Judge a program that puts files with unknown names into folders."""
        for folder in folders:
            yield from self._write(f"{folder}/x" if folder else "x")
            if any(self._inside(path) == "" or self._is_around(path) for path in self._paths(folder)):
                yield Decision(ASK, f"`{name}` may write files into the wiki, and the command does not say which")

    def _closed(self, word: str) -> bool:
        return any(found is not None and found.kind == DENY
                   for found in itertools.chain(map(self.place, self._paths(word)), self._hidden(word)))

    # -- commands -------------------------------------------------------------------------------------------------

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

    # -- what changes the state -----------------------------------------------------------------------------------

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

    # -- texts and words ------------------------------------------------------------------------------------------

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
        for line in itertools.islice(_as_script(text).splitlines(), _MAX_FILES):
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
                if len(found) > _MAX_FILES:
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
                self._leads_to[front] = sorted({self._real(each) for each in itertools.islice(_files(front), _FAR)}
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
                file for form in (_with_dots(pattern) if self.dots else [pattern]) for file in _files(form)),
                _MAX_FILES + 1))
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
            return list(itertools.islice(_files(pattern), _MAX_FILES + 1))
        real, files = self._real(start.rstrip("/") or "/"), self._files_here()
        inside, form = self._inside(real), shell.deep_pattern(f"**/{rest}", hidden=self.dots)
        others = [f"{start}{file}" for file in _files_below(real, str(self.root)) if form.fullmatch(file)
                  ] if inside is None else []
        somewhere = [*others, *([] if others else [_FOUND])]
        if inside is None and not self._is_around(real):
            return somewhere
        if len(files) > _MAX_FILES * 4:
            return [*files][:_MAX_FILES + 1]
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
        if len(files) > _MAX_FILES * 4:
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
                if len(self._names) > _MAX_FILES * 4:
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
        signal.setitimer(signal.ITIMER_REAL, _HARD_SECONDS)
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
        if seen > _MAX_FILES // 2:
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


_LEAVES_OUT = re.compile(r"--(?:ignore|exclude)(?:-(?:patterns?|paths?|words(?:-list)?|dirs?|files?|from|globs?|"
                         r"regex|tags?))?")  # those that take the next word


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


_ANY_WORDS = (shell.Many(UNKNOWN),)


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


def _bounded(values: frozenset[str]) -> frozenset[str]:
    return values if len(values) <= _MAX_VALUES else _ANYTHING


def _as_script(text: str) -> str:
    """Return a text that can have several forms with all of them one after the other."""
    return "\n".join(part for part in text.split(_OR) if not part.startswith(_ROUND)).replace(_MIXED, "")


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


# These languages, and their options that take code.
_WITH_CODE = {"perl": "eE", "ruby": "e", "node": "ep", "bun": "ep", "deno": "e", "php": "r"}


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
