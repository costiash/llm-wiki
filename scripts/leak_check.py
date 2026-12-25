"""Fail if anything that would be committed names a person, a machine or a private project.

Looks for home paths, email addresses and the words in leak-words.local.txt in every tracked and
every new, not ignored, file (path, content on disk, staged content), and in the whole history
(messages, changes, branch and tag names). The word list is private, so git ignores it; without
it the check fails instead of passing with less, unless --without-words says that this is meant.

On GitHub it does not show what it found, only where, because anybody may be able to read the log there.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

WORDS_FILE = "leak-words.local.txt"
HOME_PATH = re.compile(
    r"""(?:
        (?: (?<![\w.]) | (?<=\\[nrt]) | (?<=\s-[A-Z]) )  # a path starts here, or after \n in JSON, or after -L
        (?: /home/ | /Users/ | [A-Za-z]:\\+Users\\+ )
      | (?<=/[a-z])/Users/                              # /mnt/c/Users/
      | %2F(?:home|Users)%2F
      | (?<=/)-(?:home|Users)-                          # Claude's project folders: projects/-home-<name>-<repo>
    )[A-Za-z0-9_][\w.-]*""",
    re.VERBOSE | re.ASCII,
)
# The lookahead wants a letter or digit before the @, so "+@pytest.fixture" in a diff is no address.
EMAIL = re.compile(r"(?<![\w.+-])(?=[.+-]*\w)[\w.+-]+@(?P<domain>[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})")
# Reserved for documentation and tests, so never a real address.
FAKE_DOMAIN = re.compile(r"(?:^|\.)(?:example\.(?:com|net|org)|example|invalid|test)$", re.IGNORECASE)
# Public addresses that name nobody: the SSH remote, and the co-author line Claude Code adds to commits.
ALLOWED_EMAILS = {"git@github.com", "noreply@anthropic.com"}


class Leak(NamedTuple):
    where: str
    kind: str
    text: str


def git(root: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=True)
    return result.stdout.decode("utf-8", "replace")


def load_words(path: Path) -> list[re.Pattern[str]]:
    lines = (line.strip() for line in path.read_text(encoding="utf-8").splitlines())
    words = [re.compile(line, re.IGNORECASE) for line in lines if line and not line.startswith("#")]
    if not words:
        raise ValueError(f"{path.name} lists no words")
    return words


def scan(text: str, where: str, words: list[re.Pattern[str]]) -> list[Leak]:
    leaks: list[Leak] = []
    # Without the NULs, UTF-16 text reads like any other.
    for number, line in enumerate(text.replace("\0", "").splitlines(), 1):
        spot = f"{where}:{number}"
        leaks += [Leak(spot, "home path", match[0]) for match in HOME_PATH.finditer(line)]
        leaks += [
            Leak(spot, "email", match[0])
            for match in EMAIL.finditer(line)
            if match[0] not in ALLOWED_EMAILS and not FAKE_DOMAIN.search(match["domain"])
        ]
        leaks += [Leak(spot, "private word", match[0]) for word in words for match in word.finditer(line)]
    return leaks


def scan_files(root: Path, words: list[re.Pattern[str]], *, is_public: bool) -> tuple[int, list[Leak]]:
    names = sorted(set(git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0")) - {""})
    leaks: list[Leak] = []
    shown: dict[str, str] = {}  # how to call a file: its name can be a leak itself
    for name in names:
        found = scan(name, name, words)
        shown[name] = "a file whose name is a leak" if found and is_public else name
        leaks += [leak._replace(where=f"path {shown[name]}") for leak in found]
        path = root / name
        if path.is_symlink():
            leaks += scan(str(path.readlink()), f"{shown[name]} (link target)", words)
        elif path.is_file():
            leaks += scan(path.read_bytes().decode("utf-8", "replace"), shown[name], words)
    # The staged version is what gets committed, so check it too where it differs from the disk.
    for name in git(root, "diff", "--name-only", "-z", "--ignore-submodules=all").split("\0"):
        if name:
            leaks += scan(git(root, "show", f":{name}"), f"{shown.get(name, name)} (staged)", words)
    return len(names), leaks


def scan_history(root: Path, words: list[re.Pattern[str]]) -> tuple[list[str], list[Leak]]:
    """Return everyone named as author, committer or tagger, and the leaks in the history."""
    if not git(root, "rev-list", "--all", "--max-count=1"):
        return [], []
    people = set(git(root, "log", "--all", "--format=%an <%ae>%n%cn <%ce>").splitlines())
    people |= set(git(root, "for-each-ref", "--format=%(taggername) %(taggeremail)", "refs/tags").splitlines())
    # On GitHub the branches are those of the remote, and the branch of a pull request only has a variable.
    branches = git(root, "for-each-ref", "--format=%(refname:short)", "refs/heads", "refs/remotes")
    leaks = scan(f"{branches}\n{os.environ.get('GITHUB_HEAD_REF', '')}", "branch names", words)
    leaks += scan(git(root, "for-each-ref", "--format=%(refname:short)%0a%(contents)", "refs/tags"), "tags", words)
    # Each commit is its message followed by its changes; -m also shows what a merge changed.
    log = git(root, "-c", "core.quotePath=false", "log", "--all", "-p", "-m", "--text", "--format=%x01%H%n%B")
    where = "a commit"
    for entry in log.split("\x01"):
        # A file can hold this sign too, and what comes behind it there is no number of a commit.
        number = entry.partition("\n")[0]
        where = f"commit {number[:10]}" if re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", number) else where
        leaks += scan(entry, where, words)
    return sorted(person for person in people if person.strip()), leaks


def main() -> int:
    parser = argparse.ArgumentParser(description="Look for leaks in this repository and its history.")
    parser.add_argument("--without-words", action="store_true", help="look for paths and addresses only")
    options = parser.parse_args()
    is_public = os.environ.get("GITHUB_ACTIONS") == "true"
    root = Path(git(Path.cwd(), "rev-parse", "--show-toplevel").rstrip("\n"))
    try:
        words = [] if options.without_words else load_words(root / WORDS_FILE)
    except (OSError, ValueError, re.error) as error:
        print(f"leak check: cannot use the private word list: {error}", file=sys.stderr)
        return 2
    count, leaks = scan_files(root, words, is_public=is_public)
    people, history_leaks = scan_history(root, words)
    leaks += history_leaks
    for leak in leaks:
        print(f"{leak.where}: {leak.kind}" + ("" if is_public else f": {leak.text}"))
    if not is_public:
        print("Identities in the git history (public once pushed):")
        for person in people or ["none yet"]:
            print(f"  {person}")
    print(f"leak check: {len(leaks)} leaks in {count} files and the git history"
          + ("; the private words were NOT looked for" if options.without_words else ""))
    return 1 if leaks else 0


if __name__ == "__main__":
    sys.exit(main())
