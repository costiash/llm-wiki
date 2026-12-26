"""A small wiki in a temporary folder, new for every test."""

from __future__ import annotations

import json
import os
import shlex
import signal
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from llm_wiki import state
from llm_wiki.install import init
from llm_wiki.state import Wiki

CONFIG = "wiki_format: 1\nname: Bread\ntimezone: Asia/Tokyo\n"
SOURCE = "source-lee2020-sourdough"
YEAST = "entity-2026-01-02-yeast"
PROOFING = "concept-2026-01-02-proofing"
DERIVED = "derived-2026-01-03-why-bread-rises"
DONE = {"kind": "test", "result": "done"}  # a step for a write that a test makes itself
SECTIONS = {
    "source": ("Summary", "Content", "Traces"),
    "derived": ("Question", "Factual grounding", "Synthesis", "Caveats"),
}
# Files that say something about `disableAllHooks`, and whether Claude Code then runs the hooks of the wiki. Measured
# with the real one; test_live.py measures it again. "main" and "tree" are a git repository and a worktree of it; a lone
# worktree has lost its repository.
HOOKS: list[tuple[str, dict[str, bool], bool]] = [
    ("git", {}, True),
    ("git", {"user": True}, False),
    ("git", {"user local": True}, True),
    ("git", {"user": True, "user local": False}, False),
    ("git", {"user": True, "wiki": False}, False),
    ("git", {"user": False, "wiki": True}, False),
    ("git", {"user": True, "wiki local": False}, True),
    ("git", {"wiki": True, "wiki local": False}, True),
    ("git", {"wiki local": True}, False),
    ("git", {"main local": True}, False),
    ("git", {"main local": True, "wiki local": False}, False),
    ("git", {"main local": False, "wiki local": True}, True),
    ("git", {"user": True, "main local": False}, True),
    ("plain", {"main local": True}, True),
    ("home", {"main local": True}, True),
    ("home", {"main local": False, "wiki local": True}, False),
    ("worktree", {"main local": True, "tree local": False}, False),
    ("worktree", {"main local": False, "tree local": True}, True),
    ("home worktree", {"main local": True, "tree local": True}, True),
    ("bare worktree", {"main local": True, "tree local": True}, True),
    ("bare worktree", {"main local": False, "wiki local": True}, False),
    ("moved worktree", {"main local": True}, True),
    ("moved worktree", {"tree local": True}, False),
    ("lone worktree", {"tree local": True}, False),
]


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--part", metavar="N/M", help="run only every Mth test, beginning with the Nth")


@contextmanager
def catchable(*numbers: int) -> Iterator[None]:
    """Turn ignored stop signals back on for one test or child process, then restore the runner's own setting."""
    before: dict[int, Any] = {}
    for number in numbers:
        if signal.getsignal(number) == signal.SIG_IGN:
            default: Any = signal.default_int_handler if number == signal.SIGINT else signal.SIG_DFL
            before[number] = signal.signal(number, default)
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Let several processes share the tests. Neighbours are often equally slow, so they go to different ones."""
    if part := config.getoption("--part"):
        number, of = map(int, part.split("/"))
        mine = items[number - 1::of]
        config.hook.pytest_deselected(items=[item for item in items if item not in set(mine)])
        items[:] = mine


class HookCase:
    """A wiki in a project of this kind, in a home folder of its own, with these settings."""

    def __init__(self, folder: Path, layout: str, says: dict[str, bool]) -> None:
        main, tree = folder / "main", folder / "tree"
        self.user = folder / "user"
        self.home = main if "home" in layout else folder / "home"
        for path in (self.user, self.home, main):
            path.mkdir(parents=True, exist_ok=True)
        bare = main / ".bare"
        if "bare" in layout:
            self._git(main, "init", "-q", "--separate-git-dir", str(bare))
            self._git(main, "config", "core.bare", "true")
        elif layout != "plain":
            self._git(main, "init", "-q")
        if "worktree" in layout:
            blank = subprocess.run(["git", "mktree"], cwd=main, input="", capture_output=True, text=True, check=True)
            start = self._git(main, "commit-tree", "-m", "Start", blank.stdout.strip())
            self._git(main, "worktree", "add", "-q", str(tree), start)
        else:
            tree = main
        if layout == "moved worktree":
            tree = tree.rename(folder / "moved")
        if layout == "lone worktree":
            main = main.rename(folder / "gone")
        project = main / "bakery" if layout == "home" else tree
        project.mkdir(exist_ok=True)
        with patch.dict(os.environ, HOME=str(self.home)):
            init.write(init.plan(project, name="Bread"))
        self.wiki = state.open_wiki(project)
        places = {"user": self.user, "wiki": self.wiki.vault.root / ".claude", "main": main / ".claude",
                  "tree": tree / ".claude"}
        for name, value in says.items():
            place, _, local = name.partition(" ")
            path = places[place] / ("settings.local.json" if local else "settings.json")
            path.parent.mkdir(exist_ok=True)
            before = json.loads(path.read_text()) if path.exists() else {}
            path.write_text(json.dumps({**before, "disableAllHooks": value}))

    @staticmethod
    def _git(folder: Path, *arguments: str) -> str:
        done = subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x", *arguments], cwd=folder, check=True,
                              capture_output=True, text=True)
        return done.stdout.strip()


def page(slug: str, *, body: str = "", extra: str = "", drop: str = "", **fields: str) -> str:
    """Return a correct page. Fields replace the usual ones, `drop` removes one, `body` goes into section two."""
    kind = slug.split("-", maxsplit=1)[0]
    front = {
        "type": kind,
        "created": "2026-01-02T10:00:00+09:00",
        "updated": "2026-01-02T10:00:00+09:00",
        "index_summary": f"About {slug}",
        "sources": "[]" if kind == "source" else f'["[[{SOURCE}]]"]',
        "tags": "[bread]",
        **fields,
    }
    front.pop(drop, None)
    names = SECTIONS.get(kind, ("Summary", "Across sources", "Traces"))
    text = "".join(f"\n## {name}\n{body if number == 1 else ''}\n" for number, name in enumerate(names))
    return "---\n" + "".join(f"{key}: {value}\n" for key, value in front.items()) + f"{extra}---\n# Title\n{text}"


@pytest.fixture
def wiki(tmp_path: Path) -> Wiki:
    root = tmp_path / "wiki-vault"
    (root / "wiki" / "derived").mkdir(parents=True)
    (root / "llm-wiki.yaml").write_text(CONFIG, encoding="utf-8")
    opened = state.open_wiki(root)
    for slug in (SOURCE, YEAST, DERIVED):
        opened.vault.page(slug).write_text(page(slug), encoding="utf-8")
    return opened


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return a git repository with one file in it, in a home folder of its own."""
    folder = tmp_path / "home" / "bakery"
    (folder / ".git").mkdir(parents=True)
    (folder / "README.md").write_text("bread\n")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return folder


@pytest.fixture
def installed(project: Path) -> Wiki:
    init.write(init.plan(project, name="Bread"))
    return state.open_wiki(project)


def _fake_claude(folder: Path) -> None:
    program = folder / "claude"
    command = shlex.join([sys.executable, str(Path(__file__).with_name("fake_claude.py"))])
    program.write_text(f'#!/bin/sh\nexec {command} "$@"\n')
    program.chmod(0o755)


@pytest.fixture(scope="session")
def _any_claude(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("claude")
    _fake_claude(folder)
    return folder


@pytest.fixture(autouse=True)
def _no_real_claude(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, _any_claude: Path) -> None:
    """Offline, no test starts the real one, and none needs it to be installed."""
    if request.node.get_closest_marker("live") is None:
        monkeypatch.setenv("PATH", f"{_any_claude}:{os.environ['PATH']}")


@pytest.fixture
def claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    folder = tmp_path / "bin"
    folder.mkdir()
    _fake_claude(folder)
    monkeypatch.setenv("PATH", f"{folder}:{os.environ['PATH']}")

    def behave(mode: str = "good", name: str = "Bread", version: str = "2.1.354 (Claude Code)") -> None:
        monkeypatch.setenv("FAKE_CLAUDE", mode)
        monkeypatch.setenv("FAKE_NAME", name)
        monkeypatch.setenv("FAKE_VERSION", version)

    behave()
    return behave


def run(wiki: Wiki, *arguments: str, folder: Path | None = None) -> subprocess.CompletedProcess[str]:
    """Run the installed copy, the way a person does."""
    return subprocess.run([wiki.vault.launcher, *arguments], cwd=folder or wiki.vault.root, capture_output=True,
                          text=True, check=False)
