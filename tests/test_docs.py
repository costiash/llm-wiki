"""What the README says holds for the tool as it is."""

from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import Any

import pytest

from llm_wiki import __version__, cli, config, readers, yamlio
from llm_wiki.install import files

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text()
CHANGELOG = (ROOT / "CHANGELOG.md").read_text()
PYPROJECT = (ROOT / "pyproject.toml").read_text()
INSTALLER = (ROOT / "install.sh").read_text()


def commands(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    return next((dict(action.choices) for action in parser._actions  # noqa: SLF001
                 if isinstance(action, argparse._SubParsersAction)), {})  # noqa: SLF001


def test_every_command_and_option_is_there() -> None:
    named = re.findall(r"(?:`|^ *)llm-wiki ([a-z][^`\n]*)", README, re.MULTILINE)
    assert len(named) > 8
    for line in named:
        parser = cli._parser()  # noqa: SLF001
        for word in line.split():
            if word.startswith("--"):
                assert word in parser._option_string_actions, line  # noqa: SLF001
            elif below := commands(parser):
                assert word in below, line
                parser = below[word]


def test_the_options_of_the_installer_are_the_real_ones() -> None:
    table = README.partition("| Option |")[2].partition("\n\n")[0]
    listed = set(re.findall(r"`(--[a-z-]+)", table))
    cases = re.findall(r"^      (--[a-z| -]+)\)", INSTALLER.partition("while [ $# -gt 0 ]")[2], re.MULTILINE)
    assert listed == {option for case in cases for option in case.split(" | ")} - {"--from"}
    assert listed == set(commands(cli._parser())["init"]._option_string_actions) - {"-h", "--help", "--name"}  # noqa: SLF001


@pytest.mark.parametrize("side", ["project", "vault"])
def test_every_skill_is_there_and_none_is_missing(side: str) -> None:
    parts = re.split(r"In a session of (?:your|the) \*\*(project|wiki)\*\*:", README)
    table = parts[parts.index({"project": "project", "vault": "wiki"}[side]) + 1].partition("\n\n|")[2]
    listed = re.findall(r"^\| `/([a-z-]+)", "|" + table.partition("\n\n")[0], re.MULTILINE)
    assert sorted(listed) == sorted(path.name for path in (ROOT / "template" / side / ".claude" / "skills").iterdir())


def test_what_it_needs_is_what_the_installer_wants() -> None:
    git, claude = re.findall(r"at_least ([\d.]+) \"\$\{found", INSTALLER)
    assert f"git {git} or newer" in README
    assert f"Claude Code {claude} or newer" in README
    new = config.parse(files.settings_text("Bread"))
    assert (new.models.author, new.models.verifier) == ("opus", "sonnet")
    assert "writer uses Opus and the checkers use Sonnet" in README


def test_the_files_it_links_are_there() -> None:
    links = [link for link in re.findall(r"\]\(([^)]+)\)", README) if not link.startswith("https://")]
    assert links
    assert all((ROOT / link).is_file() for link in links)


def test_ci_runs_what_the_gate_runs() -> None:
    work: Any = yamlio.load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    job = work["jobs"]["gate"]
    gate = (ROOT / "scripts" / "gate.sh").read_text()
    default = re.search(r"GATE_PYTHONS:-([\d. ]+)", gate)
    assert default
    assert job["strategy"]["matrix"]["python"] == default[1].split()
    shards = job["strategy"]["matrix"]["shard"]
    assert shards == list(range(1, len(shards) + 1))
    gate_step = job["steps"][-1]
    assert gate_step["run"] == "scripts/gate.sh"
    assert gate_step["env"]["GATE_SHARD"] == f"${{{{ matrix.shard }}}}/{len(shards)}"
    assert next(step for step in job["steps"] if "checkout" in step.get("uses", ""))["with"]["fetch-depth"] == 0
    orders = "\n".join(step.get("run", "") for step in job["steps"])
    for tool in readers.TOOLS:
        package = re.findall(r"install (?:-g )?(\S+)", tool.install)[0]
        assert package in orders, "the tests of the readers want it"
        assert package in README
    assert all(re.fullmatch(r"[\w-]+/[\w-]+@[0-9a-f]{40}", step["uses"]) for step in job["steps"] if "uses" in step)
    assert work["permissions"] == {"contents": "read"}


def test_version_and_licence_match() -> None:
    project = PYPROJECT.partition("[project]")[2].partition("\n[")[0]
    assert f'version = "{__version__}"' in project
    assert 'license = "MIT"' in project
    assert "MIT License" in (ROOT / "LICENSE").read_text()
    assert f"v{__version__}" in README


def test_changelog_matches_the_tool() -> None:
    assert f"## v{__version__}" in CHANGELOG
    skills = {path.name for side in ("project", "vault")
              for path in (ROOT / "template" / side / ".claude" / "skills").iterdir()}
    listed = set(re.findall(r"`/(wiki-[a-z-]+)`", CHANGELOG))
    assert listed == skills
    named = re.findall(r"`llm-wiki ([a-z][^`]*)`", CHANGELOG)
    assert len(named) >= 8
    for line in named:
        parser = cli._parser()  # noqa: SLF001
        for word in line.split():
            below = commands(parser)
            assert word in below, line
            parser = below[word]
