"""Static lookup tables, regex patterns, and limits for the shell guard."""

from __future__ import annotations

import re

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

_LEAVES_OUT = re.compile(r"--(?:ignore|exclude)(?:-(?:patterns?|paths?|words(?:-list)?|dirs?|files?|from|globs?|"
                         r"regex|tags?))?")  # those that take the next word

# These languages, and their options that take code.
_WITH_CODE = {"perl": "eE", "ruby": "e", "node": "ep", "bun": "ep", "deno": "e", "php": "r"}
