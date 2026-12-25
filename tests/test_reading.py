"""What the guard thinks that a search shows, next to what the real programs show."""

from __future__ import annotations

import itertools
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from llm_wiki import reading

FILES = ("w/raw/a.md", "w/raw/deep/b.md", "w/raw/deep/c.txt", "w/.hid/o.md", "w/.hid/raw/p.md", "w/x.md",
         "w/wiki/raw.md",         "src/a.py", "raw/z.md", "README.md")
NAMES = ("raw", "raw/", "*raw*", "*w*", ".*", "*", "**", "*.md", "a.*", "RAW", "[r]aw", ".hid", "deep")
PATHS = ("w/raw", "/w/raw", "w/raw/", "w/raw/*", "w/raw/**", "raw/**", "raw/*", "**/raw", "**/raw/**", "w/*", "w/**",
         "w/**/b.md", "*/raw", "*/raw/*", "./w/raw", "../w/raw", "../w/raw/**", "w/.hid", ".hid/**", "**/*.md",
         "w/*/*.md")
PLACES = (("", "."), ("", "w"), ("", "w/raw"), ("w", "."), ("w", ".."), ("src", "../w"), ("src", ".."))


@pytest.fixture(scope="module")
def tree(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("tree")
    for name in FILES:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("rye\n")
    subprocess.run(["git", "init", "-q", root], check=True)
    subprocess.run(["git", "-C", root, "add", "."], check=True)
    return root


def shown(tree: Path, here: str, command: list[str]) -> set[str]:
    done = subprocess.run(command, cwd=tree / here, capture_output=True, text=True, check=False)
    assert not done.stderr or "not found" in done.stderr or "outside repository" in done.stderr, done.stderr
    return {os.path.relpath(tree / here / line, tree) for line in done.stdout.splitlines()}


def expected(here: str, place: str, name: str, options: list[str]) -> set[str]:
    """Return what the guard thinks that is shown."""
    search = reading.Search.read(name, [*options, "rye", place])
    start = os.path.normpath(f"{here}/{place}") if here else os.path.normpath(place)
    front = "" if start == "." else f"{start}/"
    return {file for file in FILES if file.startswith(front)
            and search.finds(file[len(front):], os.path.relpath(start, here or "."))}


def compare(tree: Path, name: str, choices: list[list[str]], *, in_doubt: str) -> None:
    """Compare them. A pattern with `in_doubt` in it may show less than the guard thinks, but never more."""
    missed, too_many = [], []
    assert shown(tree, "", [name, *(["-r"] if name == "grep" else []), "-l", "rye", "."]), "it does find something"
    for (here, place), options in itertools.product(PLACES, choices):
        real = shown(tree, here, [name, *(["-r"] if name == "grep" else []), "-l", *options, "rye", place])
        thought = expected(here, place, name, options)
        if real - thought:
            missed.append((here, place, options, sorted(real - thought)))
        if thought - real and in_doubt not in str(options):
            too_many.append((here, place, options, sorted(thought - real)))
    assert not missed, f"{len(missed)} searches show more than the guard thinks: {missed[:9]}"
    assert not too_many, f"{len(too_many)} searches show less than the guard thinks: {too_many[:9]}"


@pytest.mark.skipif(not shutil.which("rg"), reason="there is no rg here")
@pytest.mark.parametrize("part", range(4))
def test_rg(tree: Path, part: int) -> None:
    alone = [[f"--glob={sign}{form}"] for form in (*NAMES, *PATHS) for sign in ("!", "")]
    both = [["-g", first, "-g", second] for one, two in itertools.permutations(
        ("raw", "w/raw/**", "*.md", "w/raw", ".hid", "**/raw/**", "raw/**"), 2)
            for first, second in ((f"!{one}", two), (one, f"!{two}"), (f"!{one}", f"!{two}"))]
    more = [[*options, "--hidden"] for options in alone[::3]]
    more += [["-tpy", "-g", form] for form in ("*.md", "!*.md", "w/**", "!w/**", "*.py", "!*.py")]
    more += [["--iglob", "*.MD", "-g", "!w/raw/**"], ["-g", "!w/raw/**", "--iglob", "*.MD"], ["-g", "!{raw,src}"]]
    compare(tree, "rg", [[], ["--hidden"], ["-tpy"], *alone, *both, *more][part::4], in_doubt="..")


def test_grep(tree: Path) -> None:
    forms = ("{raw,.hid}", "raw", "raw/", "*raw*", "*.md", "a.*", "w/raw", ".hid", "[r]aw", "*")
    alone = [[f"--{option}={form}"] for option in ("include", "exclude", "exclude-dir") for form in forms]
    both = [[f"--{one}={first}", f"--{two}={second}"]
            for one, two in itertools.permutations(("include", "exclude", "exclude-dir"), 2)
            for first, second in itertools.product(("raw", "*.md", "a.*"), repeat=2)]
    compare(tree, "grep", [[], *alone, *both], in_doubt="exclude-dir")


def test_git(tree: Path) -> None:
    missed, too_many = [], []
    signs = (":!", ":^", ":(exclude)", ":(exclude,glob)", ":(top,exclude)", ":(exclude,literal)")
    forms = [f"{sign}{form}" for form in (*NAMES, *PATHS) for sign in signs if not form.startswith("/")]
    forms += [":!/w/raw", ":/!raw"]
    for (here, place), form in itertools.product((("", "."), ("w", "."), ("src", "../w")), forms):
        real = shown(tree, here, ["git", "ls-files", "--", place, form])
        (out,) = reading.left_out([form])
        front = os.path.normpath(f"{here}/{place}") if here else "."
        thought = {file for file in FILES if (front == "." or file.startswith(f"{front}/")) and not out.has(file, here)}
        if real - thought:
            missed.append((here, form, sorted(real - thought)))
        if thought - real and ".." not in form and "top" not in out.magic:  # git refuses these, or reads them oddly
            too_many.append((here, form, sorted(thought - real)))
    assert not missed, f"{len(missed)}: {missed[:9]}"
    assert not too_many, f"{len(too_many)}: {too_many[:9]}"
