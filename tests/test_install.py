"""init, the files it writes, status and doctor. Claude is a fake here; test_live.py asks the real one."""

from __future__ import annotations

import io
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
import zipfile
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from conftest import CONFIG, HOOKS, YEAST, HookCase, catchable, page, run
from pdf_file import BODY, build

from llm_wiki import child, cli, config, custody, log, ops, readers, sources, state, status, stopping, validate
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.install import bundle, doctor, files, init, upgrade
from llm_wiki.pages import parse
from llm_wiki.paths import Vault
from llm_wiki.state import Wiki

VAULT_FILES = {
    ".claude/agents/ask-author.md", ".claude/agents/ask-verifier.md", ".claude/skills/wiki-file-reviewed/SKILL.md",
    ".claude/agents/citation-verifier.md", ".claude/agents/coverage-verifier.md",
    ".claude/agents/lint-body-sweep.md", ".claude/agents/neutrality-auditor.md", ".claude/rules/citation-rubric.md",
    ".claude/rules/neutrality.md", ".claude/settings.json", ".claude/skills/wiki-batch-ingest/SKILL.md",
    ".claude/skills/wiki-ingest/SKILL.md", ".claude/skills/wiki-lint/SKILL.md", ".claude/skills/wiki-query/SKILL.md",
    ".gitattributes", ".gitignore", ".llm-wiki/bin/llm-wiki", ".llm-wiki/installed.json", ".llm-wiki/llm-wiki.pyz",
    ".obsidian/app.json", ".obsidian/core-plugins.json", ".obsidian/graph.default.json", ".obsidian/graph.json",
    "CHARTER.md", "CLAUDE.md", "guidance/ingest.md", "guidance/query.md", "guidance/selection.md", "llm-wiki.yaml",
    "raw/.gitkeep", "wiki/derived/.gitkeep", "wiki/index.md", "wiki/log.md", "wiki/.state/pages.json",
    "wiki/.state/sources.json",
}
PROJECT_FILES = {".claude/rules/llm-wiki.md", ".claude/settings.json", ".claude/skills/wiki-audit/SKILL.md",
                 ".claude/skills/wiki-consult/SKILL.md", ".claude/skills/wiki-queue/SKILL.md"}
# The first line of the history, and the lock that was held to write it.
FIRST_STEP = {".custody/ops.jsonl", "wiki/.state/history.json", "wiki/.state/ledger.lock"}
# What only a wiki in a project has: what was seen of it.
BESIDE_FILES = {".llm-wiki/project-profile.json", *FIRST_STEP}
IN_PROJECT = {"README.md", *PROJECT_FILES, *(f"llm-wiki/{path}" for path in VAULT_FILES | BESIDE_FILES)}
WELL = child.Question("Well?", {}, "sonnet")


def tree(folder: Path) -> set[str]:
    return {path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file()}


# init


def test_a_project_gets_both_sides(project: Path) -> None:
    (project / "src").mkdir()
    plan = init.plan(project / "src")
    assert tree(project) == {"README.md"}, "planning wrote something"
    init.write(plan)
    assert tree(project) == IN_PROJECT
    assert all(path in str(plan) for path in [*VAULT_FILES, *PROJECT_FILES])
    assert not list(project.glob(".llm-wiki-new-*"))


def test_an_empty_folder_gets_only_the_wiki(project: Path) -> None:
    folder = project.parent / "new"
    folder.mkdir()
    (folder / "llm-wiki").mkdir()
    (folder / ".llm-wiki-new-x").mkdir()
    init.write(init.plan(folder))
    assert tree(folder) == {f"llm-wiki/{path}" for path in VAULT_FILES | FIRST_STEP}


def test_vault_only_leaves_the_project_alone(project: Path) -> None:
    (project / ".claude").mkdir()
    (project / ".claude" / "settings.json").write_text("{}")
    init.write(init.plan(project, vault_only=True, folder="wiki notes"))
    assert tree(project) == {"README.md", ".claude/settings.json", "wiki notes/.llm-wiki/project-profile.json",
                             *(f"wiki notes/{path}" for path in VAULT_FILES | FIRST_STEP)}


def test_where_no_wiki_can_go(project: Path) -> None:
    home = project.parent
    (home / ".git").mkdir()
    for folder in (home, home.parent, Path("/")):
        with pytest.raises(RefusedError, match="no place for a wiki"):
            init.plan(folder)
    (home / "plain").mkdir()
    assert init.plan(home / "plain").project == home / "plain", "a home folder in git is not the project"
    (project / "llm-wiki").mkdir()
    assert init.plan(project).vault == project / "llm-wiki", "an empty folder is fine"
    (project / "llm-wiki" / "notes.txt").write_text("mine")
    with pytest.raises(RefusedError, match="exists already"):
        init.plan(project)
    (home / "plain" / "empty").mkdir()
    (home / "plain" / "link").symlink_to("empty")
    with pytest.raises(RefusedError, match="exists already"):
        init.plan(home / "plain", folder="link")
    for name in ("", ".", "..", "a/b", "/tmp/x", "-x", "a\nb", ".git", ".claude", "a[b]", "a*", 'a"b', "a\\b",  # noqa: S108
                 "{a,b}", "a ", " a", "a(b)"):
        with pytest.raises(WikiError, match="--dir takes"):
            init.plan(project, folder=name)


@pytest.mark.parametrize("name", ["my wiki", "हिन्दी", "Notes_v2.1"])
def test_other_names_for_the_folder(project: Path, name: str) -> None:
    init.write(init.plan(project, folder=name))
    rules = json.loads((project / ".claude" / "settings.json").read_text())["permissions"]["deny"]
    assert f"Read(/{name}/raw/**)" in rules
    line = next(line for line in (project / ".claude/rules/llm-wiki.md").read_text().splitlines() if "add <" in line)
    command = line.split("`")[1].replace("add <file or web address>", "status")
    assert subprocess.run(["sh", "-c", command], cwd=project, capture_output=True, check=False).returncode == 0


def test_accents_have_one_form(project: Path) -> None:
    assert init.plan(project, folder="cafe\u0301").folder == "caf\u00e9", "with the other form no rule would hold"


def test_the_options_of_init_arrive(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(project)
    assert cli.main(["init", "--yes", "--dir", "notes", "--name", "Oats", "--vault-only"]) == 0
    assert state.open_wiki(project).config.name == "Oats"
    assert sorted(path.name for path in project.iterdir()) == [".git", "README.md", "notes"]


def test_only_one_wiki_in_a_project(installed: Wiki) -> None:
    for folder in (installed.vault.root, installed.vault.wiki, installed.vault.root.parent):
        with pytest.raises(RefusedError, match="there is a wiki already"):
            init.plan(folder, folder="another")


@pytest.mark.parametrize("name", ['Bread "at" home: a #1 wiki', "庭の鳥 {{folder}}", "null", "\\n '"])
def test_any_name_works(project: Path, name: str) -> None:
    init.write(init.plan(project, name=name))
    wiki = state.open_wiki(project)
    assert wiki.config.name == name
    assert wiki.vault.root.joinpath("CLAUDE.md").read_text().startswith(f"# {name}\n")


@pytest.mark.parametrize("name", ["  ", "two\nlines"])
def test_a_name_that_does_not_work(project: Path, name: str) -> None:
    with pytest.raises(WikiError, match="--name does not work"):
        init.plan(project, name=name)


def test_a_folder_whose_name_cannot_be_the_name_of_a_wiki(project: Path) -> None:
    folder = project.parent / "two\nlines"
    folder.mkdir()
    with pytest.raises(WikiError, match=r"the name of this folder does not work .* --name"):
        init.plan(folder)


@pytest.mark.parametrize("target", ["llm-wiki", ".claude"])
def test_a_failure_leaves_nothing_behind(project: Path, monkeypatch: pytest.MonkeyPatch, target: str) -> None:
    plan = init.plan(project)
    rename = Path.rename

    def fail(self: Path, to: Path) -> Path:
        if target in Path(to).parts[-2:]:
            raise OSError(13, "Permission denied")
        return rename(self, to)

    monkeypatch.setattr(Path, "rename", fail)
    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(WikiError, match="nothing was written"):
        init.write(plan)
    assert tree(project) == {"README.md"}
    assert sorted(path.name for path in project.iterdir()) == [".git", "README.md"]


@pytest.mark.parametrize("moves", range(7))
def test_an_interrupt_leaves_nothing_behind(project: Path, monkeypatch: pytest.MonkeyPatch, moves: int) -> None:
    plan, rename = init.plan(project), Path.rename
    done: list[Path] = []

    def interrupted(self: Path, to: Path) -> Path:
        if len(done) < moves:
            done.append(rename(self, to))
        if len(done) >= moves:
            raise KeyboardInterrupt
        return to

    monkeypatch.setattr(Path, "rename", interrupted)
    monkeypatch.setattr(Path, "replace", interrupted)
    with pytest.raises(KeyboardInterrupt):
        init.write(plan)
    assert sorted(path.name for path in project.iterdir()) == [".git", "README.md"]


def test_after_a_kill_a_wiki_alone_has_a_beginning(project: Path) -> None:
    init.write(init.plan(project, vault_only=True))
    vault = state.open_wiki(project).vault
    shutil.rmtree(vault.ops_ledger.parent)
    vault.history_end.unlink()
    for _ in range(2):
        upgrade.run(state.open_wiki(project))
        assert [done["kind"] for done in state.read_results(vault)] == ["init"]
    assert list(custody.gaps(vault)) == []


def test_after_a_kill_upgrade_goes_on(project: Path) -> None:
    """The wiki goes first, so a kill between the two leaves a whole wiki, and a record of what is missing."""
    init.write(init.plan(project))
    shutil.rmtree(project / ".claude")
    vault = state.open_wiki(project).vault
    shutil.rmtree(vault.ops_ledger.parent)
    vault.history_end.unlink()
    old, new = project / ".llm-wiki-new-old", project / ".llm-wiki-new-new"
    old.mkdir()
    new.mkdir()
    os.utime(old, (1, 1))
    with pytest.raises(RefusedError, match="llm-wiki upgrade"):
        init.plan(project)
    upgrade.run(state.open_wiki(project))
    assert tree(project) == IN_PROJECT
    assert list(custody.gaps(vault)) == []
    shutil.rmtree(project / "llm-wiki")
    shutil.rmtree(project / ".claude")
    init.write(init.plan(project))
    assert not old.exists()
    assert new.exists(), "another init may be at work there"


@pytest.mark.parametrize(("number", "code"), [(signal.SIGTERM, 143), (signal.SIGHUP, 129), (signal.SIGINT, 130)])
def test_a_command_that_is_asked_to_end_cleans_up(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], number: int, code: int,
) -> None:
    monkeypatch.chdir(project)
    monkeypatch.setattr(Path, "chmod", lambda *_, **__: os.kill(os.getpid(), number))
    with catchable(number):
        before = signal.getsignal(number)
        assert cli.main(["init", "--yes"]) == code
        assert capsys.readouterr().err.strip() == "llm-wiki: stopped"
        assert signal.getsignal(number) == before
    assert sorted(path.name for path in project.iterdir()) == [".git", "README.md"]


def test_a_stop_during_the_clean_up_leaves_nothing_behind(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Twice: the second signal must not count, or nothing would clean up."""
    monkeypatch.chdir(project)
    rmtree: Any = shutil.rmtree
    stops: list[int] = []

    def stopped(*arguments: object, **options: object) -> None:
        if len(stops) < 2:
            stops.append(1)
            os.kill(os.getpid(), signal.SIGTERM)
        rmtree(*arguments, **options)

    monkeypatch.setattr(shutil, "rmtree", stopped)
    with catchable(signal.SIGTERM):
        assert cli.main(["init", "--yes"]) == 143
    assert len(stops) == 2
    assert sorted(path.name for path in project.iterdir()) == [".git", "README.md"]


def test_nohup_stays(monkeypatch: pytest.MonkeyPatch) -> None:
    before = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        monkeypatch.setattr(cli, "_status", lambda _: os.kill(os.getpid(), signal.SIGHUP))
        assert cli.main(["status"]) == 0
        assert signal.getsignal(signal.SIGHUP) == signal.SIG_IGN
    finally:
        signal.signal(signal.SIGHUP, before)


def test_signal_tests_hold_under_ignored_parent_signals() -> None:
    """Even when the runner ignores SIGINT/SIGTERM/SIGHUP (e.g. `nohup` or `&`), catchable restores them scoped."""
    signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    ambient = {number: signal.signal(number, signal.SIG_IGN) for number in signals}
    try:
        with catchable(*signals):
            assert signal.getsignal(signal.SIGINT) == signal.default_int_handler
            assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL
            assert signal.getsignal(signal.SIGHUP) == signal.SIG_DFL
            with stopping.stoppable(), pytest.raises(stopping.StoppedError) as caught:
                os.kill(os.getpid(), signal.SIGHUP)
            assert caught.value.args == (signal.SIGHUP,)
        assert {number: signal.getsignal(number) for number in signals} == dict.fromkeys(signals, signal.SIG_IGN)
    finally:
        for number, handler in ambient.items():
            signal.signal(number, handler)


def test_somebody_has_to_agree(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(project)
    assert cli.main(["init", "--dry-run"]) == 0
    for nobody in (io.StringIO(), None):
        monkeypatch.setattr(sys, "stdin", nobody)
        assert cli.main(["init"]) == 1, "nobody to ask"
        assert "run it with --yes" in capsys.readouterr().err
    monkeypatch.setattr(sys, "stdin", io.StringIO())
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    for answer in ("", "n", "yes please"):
        with pytest.raises(RefusedError, match="nothing was changed"):
            init.confirm(lambda _, answer=answer: answer)  # type: ignore[misc]
    for error in (KeyboardInterrupt(), EOFError(), UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad")):
        with pytest.raises(RefusedError, match="nothing was changed"):
            init.confirm(Mock(side_effect=error))
    init.confirm(lambda _: " Y ")
    assert tree(project) == {"README.md"}
    assert cli.main(["init", "--yes"]) == 0
    assert (project / "llm-wiki").is_dir()


# The files


def test_every_file_is_filled_in_and_parses(installed: Wiki) -> None:
    root = installed.vault.root
    for folder in (root, root.parent / ".claude"):
        for path in folder.rglob("*"):
            if path.is_file() and path.suffix in {".md", ".json", ".yaml"}:
                text = path.read_text(encoding="utf-8")
                assert "{{" not in text, path
                assert path.suffix != ".json" or isinstance(json.loads(text), dict), path
    assert installed.config == config.Config("Bread"), "the settings file shows the defaults"
    assert log.parse(installed.vault.log.read_text(), "UTC") == []


def test_the_instructions_name_only_what_exists(installed: Wiki) -> None:
    root = installed.vault.root
    text = "\n".join(path.read_text() for path in [*root.rglob("*.md"), *(root.parent / ".claude").rglob("*.md")])
    assert len((root / "CLAUDE.md").read_text().splitlines()) < 200
    named = set(re.findall(r"`(/wiki-[a-z-]+)", text))
    skills = [*root.glob(".claude/skills/*/SKILL.md"), *root.parent.glob(".claude/skills/*/SKILL.md")]
    assert named | {"/wiki-queue"} == {f"/{path.parent.name}" for path in skills}


def test_every_command_in_the_skills_is_one(installed: Wiki, capsys: pytest.CaptureFixture[str]) -> None:
    """Read each command as the tool does. A skill with a wrong option would only fail in the middle of the work."""
    seen = set()
    commands = r"(?:\.llm-wiki/bin/llm-wiki |`)((?:op|lint|batch|add|checkpoint|ask|audit|queue)\b[^`\n]*)"
    root = installed.vault.root
    for path in [*root.glob(".claude/skills/*/SKILL.md"), *root.parent.glob(".claude/skills/*/SKILL.md")]:
        for found in re.findall(commands, path.read_text().split("\n---\n", 1)[1]):
            line = re.sub(r"\s*<<'QUESTION'|…|\.$", "", found)
            words = shlex.split(re.sub(r"<[^<>]*>", "7", line))
            if len(words) < 2:
                continue  # only the name of a command
            try:  # two words are only the name of a command, so it is enough that there is help for it
                cli._parser().parse_args([*words, *(["--help"] if len(words) == 2 else [])])  # noqa: SLF001
            except SystemExit as error:
                if error.code == 0:
                    continue
                pytest.fail(f"{path.parent.name}: {found}: {capsys.readouterr().err}")
            finally:
                seen.add(" ".join(words[:2]))
    assert {"op commit", "lint begin", "lint apply", "lint guidance", "batch run", "batch status", "ask start",
            "ask wait", "ask show", "queue list", "queue show", "queue drop", "op begin"} <= seen


def test_the_conventions_agree_with_the_checks() -> None:
    """The table in CLAUDE.md comes from the schema, also for page types somebody added."""
    settings = files.settings_text("Bread").replace(
        "- {name: concept, ", "- {name: concept-map, heading: Maps}\n  - {name: concept, ")
    text = files.render(settings, "llm-wiki", "2026-01-02", with_project=True).vault["CLAUDE.md"].decode()
    assert "| `concept-map` | `wiki/concept-map-<YYYY-MM-DD>-<name>.md` | Summary, Across sources, Traces |" in text
    assert "(`entity`, `methodology`, `concept-map`, `concept`)" in text
    for name in ("type", "created", "updated", "index_summary", "sources", "tags"):
        assert f"`{name}`" in text


def test_the_examples_in_the_conventions_pass_the_checks(installed: Wiki) -> None:
    text = (installed.vault.root / "CLAUDE.md").read_text()
    fields = dict(re.findall(r"^- `(\w+)`.*?: `([^`]+)`", text, re.MULTILINE))
    assert {"tags", "sources", "derived_citations", "stale_by_citation", "supersedes"} <= set(fields)
    slugs = re.findall(r"\[\[([a-z]+-[^\]]+)\]\]", " ".join(fields.values()))
    pages = {slug: page(slug) for slug in slugs}
    cites = {name: fields[name] for name in ("tags", "sources", "derived_citations", "stale_by_citation")}
    pages["derived-2026-05-01-rye"] = page("derived-2026-05-01-rye", **cites)
    pages["source-lee2020-rye"] = page("source-lee2020-rye", supersedes=fields["supersedes"])
    parsed = {slug: parse(slug, content) for slug, content in pages.items()}
    assert validate.check_set(parsed, (), installed.schema, "UTC") == []


def test_the_graph_has_a_colour_for_every_type() -> None:
    settings = CONFIG + "types:\n" + "".join(f"  - {{name: t{n}, heading: H{n}}}\n" for n in range(10))
    graph = json.loads(files.render(settings, "w", "2026-01-02", with_project=False).vault[".obsidian/graph.json"])
    groups = {group["query"]: group["color"]["rgb"] for group in graph["colorGroups"]}
    assert len(groups) == 12
    assert len(set(groups.values())) == 10, "eight free colours, then they come round again"
    assert groups[r"path:/^wiki\/t0-\d{4}-/"] == groups[r"path:/^wiki\/t8-\d{4}-/"], "a date, so t0-x is another type"


def test_the_bundle_is_the_same_every_time_and_holds_the_licence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = bundle.build()
    copy = tmp_path / "llm_wiki"
    shutil.copytree(bundle.PACKAGE, copy)
    (copy / "__pycache__").mkdir(exist_ok=True)
    (copy / "__pycache__" / "cli.cpython-310.pyc").write_bytes(b"x")
    for path in copy.rglob("*"):
        os.utime(path, (1, 1))
    monkeypatch.setattr(bundle, "PACKAGE", copy)
    assert bundle.build() == first
    names = zipfile.ZipFile(io.BytesIO(first)).namelist()
    assert "llm_wiki/_vendor/yaml/LICENSE" in names
    assert "llm_wiki/guard/__init__.py" in names
    assert "llm_wiki/guard/tables.py" in names
    assert not [name for name in names if "__pycache__" in name or name.endswith(".pyc")]


def test_git_ignores_working_files_and_keeps_records(installed: Wiki) -> None:
    vault, project = installed.vault, installed.vault.root.parent
    shutil.rmtree(project / ".git")
    ignored = [vault.op_lock, vault.ledger_lock, vault.transactions / "x" / "tx.json", vault.queue / "a.json",
               vault.state / ".pages.json.tmp", vault.staging("x") / "a.md", vault.tool / "backup" / "x",
               vault.raw / "a.pdf", vault.raw / "deep" / "er" / "B.PDF", vault.raw / "assets" / "x.PNG",
               vault.root / ".obsidian" / "graph.json", vault.root / ".obsidian" / "workspace-mobile.json",
               vault.root / ".claude" / "settings.local.json", vault.raw / "photo.JPG", vault.root / "CLAUDE.local.md"]
    kept = [vault.sources_ledger, vault.pages_ledger, vault.ops_ledger, vault.baseline, vault.launcher, vault.program,
            vault.installed, vault.raw / "a.md", vault.raw / "web" / "a.html", vault.raw / ".gitkeep", vault.index,
            vault.root / ".obsidian" / "graph.default.json", vault.settings, vault.page(YEAST),
            vault.state / "queue-drops.log"]
    for repository in (project, vault.root):  # inside a project, and standing alone
        subprocess.run(["git", "init", "-q"], cwd=repository, check=True)
        checked = subprocess.run(["git", "check-ignore", *map(str, [*ignored, *kept])], cwd=repository,
                                 capture_output=True, text=True, check=False)
        assert checked.stdout.splitlines() == [str(path) for path in ignored]
        shutil.rmtree(repository / ".git")


def test_a_wiki_that_came_through_git_works(installed: Wiki, tmp_path: Path) -> None:
    project = installed.vault.root.parent
    shutil.rmtree(project / ".git")
    source = tmp_path / "a.md"
    source.write_text("# Rye\n")
    assert run(installed, "add", str(source)).returncode == 0
    git = ["git", "-c", "user.name=x", "-c", "user.email=x@example.com"]
    for command in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "x"]):
        subprocess.run([*git, *command], cwd=project, check=True)
    subprocess.run(["git", "clone", "-q", str(project), str(tmp_path / "clone")], check=True)
    clone = state.open_wiki(tmp_path / "clone")
    done = run(clone, "doctor", "--no-claude")
    assert "every file of the tool is as it was installed" in done.stdout
    source.write_text("# Wheat\n")
    assert run(clone, "add", str(source)).returncode == 0


def test_a_clone_keeps_every_byte(installed: Wiki, tmp_path: Path) -> None:
    """Also when git is told to change line ends. And a clone has no PDFs, which is no problem."""
    project = installed.vault.root.parent
    shutil.rmtree(project / ".git")
    (project / ".gitattributes").write_text("* text=auto\n")
    (tmp_path / "a.md").write_bytes(b"# Rye\r\nfrom Windows\r\n")
    (tmp_path / "b.pdf").write_bytes(build([(72, 720, 20, "How Long Rye Rests"), *BODY]))
    assert run(installed, "add", str(tmp_path / "a.md"), str(tmp_path / "b.pdf")).returncode == 0
    git = ["git", "-c", "user.name=x", "-c", "user.email=x@example.com"]
    for command in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "x"]):
        subprocess.run([*git, *command], cwd=project, check=True, capture_output=True)
    subprocess.run(["git", "clone", "-q", "-c", "core.autocrlf=true", str(project), str(tmp_path / "clone")],
                   check=True)
    clone = state.open_wiki(tmp_path / "clone")
    assert b"\r\n" in (clone.vault.root.parent / ".claude" / "settings.json").read_bytes(), "git did change line ends"
    done = run(clone, "doctor", "--no-claude")
    assert "raw: missing: raw/b.pdf" in done.stdout
    assert "changed" not in done.stdout
    assert "Sources changed" not in run(clone, "status").stdout
    assert [found for found in levels(clone, doctor.PROBLEM) if "Claude Code" not in found] == []


def test_the_launcher(installed: Wiki, tmp_path: Path) -> None:
    root = installed.vault.root
    assert run(installed, "status", folder=tmp_path).stdout.startswith('Wiki "Bread"'), "it finds its own wiki"
    (tmp_path / "json.py").write_text("raise SystemExit('wrong file')")
    environment = {**os.environ, "PYTHONPATH": str(tmp_path), "LC_ALL": "C", "PYTHONIOENCODING": "ascii"}
    done = subprocess.run([installed.vault.launcher, "status"], cwd=tmp_path, env=environment, capture_output=True,
                          text=True, check=False)
    assert (done.returncode, done.stderr) == (0, ""), "nothing around it changes what it does"
    (tmp_path / "links").mkdir()
    (tmp_path / "links" / "first").symlink_to(installed.vault.launcher)
    (tmp_path / "second").symlink_to("links/first")
    linked = subprocess.run([tmp_path / "second", "status"], cwd="/", capture_output=True, text=True, check=False)
    assert linked.stdout.startswith('Wiki "Bread"')
    assert run(installed, "recover", folder=tmp_path).returncode == 0
    old = tmp_path / "old"
    old.mkdir()
    for name in ("python3", "python3.14", "python3.13", "python3.12", "python3.11", "python3.10"):
        (old / name).write_text("#!/bin/sh\nexit 1\n")
        (old / name).chmod(0o755)
    env = {"PATH": f"{old}:{Path(str(shutil.which('dirname'))).parent}"}
    if shutil.which("python3", path=env["PATH"]) == str(old / "python3"):
        failed = subprocess.run([installed.vault.launcher, "status"], env=env, capture_output=True, text=True,
                                check=False)
        assert (failed.returncode, "needs Python 3.10" in failed.stderr) == (2, True)
    refused = run(installed, "init", "--yes", folder=old)
    assert (refused.returncode, "has no templates" in refused.stderr) == (2, True)
    assert os.access(root / ".llm-wiki" / "bin" / "llm-wiki", os.X_OK)


# add, on the command line


def test_adding_several_goes_on_after_a_failure(installed: Wiki, tmp_path: Path) -> None:
    for name, text in (("a.md", "# Rye\n"), ("b.md", "# Wheat\n"), ("c.docx", "x")):
        (tmp_path / name).write_text(text)
    names = [str(tmp_path / name) for name in ("a.md", "c.docx", "nothing.md", "b.md")]
    done = run(installed, "add", *names)
    assert done.returncode == 1
    assert done.stdout.count("added: raw/") == 2
    assert done.stderr.count("not added: ") == 2
    assert run(installed, "add", names[0]).returncode == 1


def test_what_add_says(installed: Wiki, tmp_path: Path) -> None:
    login = "<html><body><main><p>Sign in</p></main></body></html>"
    for name, text in (("a.md", "# 庭の鳥\n"), ("b.md", "# 庭の鳥\nmore\n"), ("c.html", login)):
        (tmp_path / name).write_text(text)
    (tmp_path / "d.pdf").write_bytes(build([(72, 720, 20, "How Long Rye Rests"), *BODY]))
    first, second, page_, pdf = (str(tmp_path / name) for name in ("a.md", "b.md", "c.html", "d.pdf"))
    environment = {**os.environ, "PYTHONIOENCODING": "ascii", "PYTHONUTF8": "0"}
    done = subprocess.run([sys.executable, installed.vault.program, "add", first, pdf], env=environment,
                          capture_output=True, text=True, check=False)
    assert (done.returncode, done.stderr) == (0, ""), "a terminal that cannot show a title is no reason to fail"
    assert "'How Long Rye Rests', 1 page, id" in done.stdout
    assert run(installed, "add", second).returncode == 1
    assert run(installed, "add", "--different", second).returncode == 0
    assert "  warning: only 7 characters" in run(installed, "add", page_).stdout
    (installed.vault.root.parent / "a.md").write_text("# Mine\n")
    run(installed, "add", "../a.md")
    (installed.vault.root.parent / "a.md").write_text("# Mine\nnew\n")
    assert "  this is a new version of raw/a-2.md" in run(installed, "add", "../a.md").stdout


# status


def finish(wiki: Wiki, slug: str, text: str) -> None:
    operation = ops.begin(wiki, "ingest", "x")
    (wiki.vault.staging(operation.id) / f"{slug}.md").write_text(text)
    ops.check(wiki, operation.id)
    operation = state.load_operation(wiki.vault, operation.id)
    operation.passed["verify"] = operation.passed["validate"]
    state.save_operation(wiki.vault, operation)
    ops.commit(wiki, operation.id)


def test_status_of_a_new_wiki(installed: Wiki) -> None:
    assert status.text(installed).splitlines() == [
        'Wiki "Bread": 0 pages (0 source, 0 entity, 0 methodology, 0 concept, 0 derived).',
        "Sources: 0 added, 0 without a page yet.",
        "Last lint pass: none yet.",
    ]


def test_status_shows_what_is_wrong(installed: Wiki, tmp_path: Path) -> None:
    vault = installed.vault
    slug, deleted = "source-lee2020-rye", "source-lee2021-rye"
    finish(installed, slug, page(slug))
    finish(installed, deleted, page(deleted))
    vault.page(deleted).unlink()
    vault.config.write_text(vault.config.read_text().replace("baseline: none", "baseline: declared"))
    installed = state.open_wiki(vault.root)
    vault.queue.mkdir()
    (vault.queue / "a.json").write_text("{}")
    vault.page("odd-name").write_text("x")
    (vault.raw / "new.md").write_text("x")
    (vault.raw / "assets").mkdir()
    (vault.raw / "assets" / "x.png").write_text("x")
    vault.charter.unlink()
    for name in ("a.md", "b.md"):
        (tmp_path / name).write_text(f"# {name}\n")
        sources.add(installed, str(tmp_path / name))
    (vault.raw / "a.md").write_text("# a.md, longer\n")
    (vault.raw / "b.md").unlink()
    (vault.wiki / "My notes.md").write_text("x")
    vault.page(slug).write_text("typed by hand")
    vault.page("source-kim2021-oats").write_text(page("source-kim2021-oats"))
    vault.ops_ledger.write_text('{"kind": "lint", "result": "committed", "ended": "2026-01-05"}\n'
                                '{"kind": "lint", "result": "abandoned", "ended": "2026-01-06"}\n')
    open_operation = ops.begin(installed, "ingest", "a\nb")
    (vault.transactions / "x").mkdir(parents=True)
    (vault.transactions / "x" / "tx.json").write_text("{}")
    before = {path: path.stat().st_mtime_ns for path in vault.root.rglob("*")}
    text = status.text(installed)
    for part in ("3 pages (2 source", "1 with a name of no type", "Sources: 2 added, 2 without",
                 "Last lint pass: 2026-01-05.",
                 f"In progress: ingest 'a b', operation {open_operation.id}", "A write is not finished",
                 f"Pages changed outside the tool: {slug}.",
                 "Pages the tool did not write: odd-name, source-kim2021-oats.",
                 f"Pages deleted outside the tool: {deleted}.", "Baseline: not declared yet",
                 "Answers waiting to be filed: 1.", "Files in raw/ that were never added: raw/new.md.",
                 "Missing, or cannot be opened: CHARTER.md.", "Files in wiki/ that are no page: wiki/My notes.md.",
                 "Sources changed since they were added: raw/a.md.", "raw: missing: raw/b.md."):
        assert part in text
    assert {path: path.stat().st_mtime_ns for path in vault.root.rglob("*")} == before, "status only looks"


def test_status_fits_into_a_session(installed: Wiki) -> None:
    for number in range(300):
        installed.vault.page(f"source-lee{number}-{'x' * 200}").write_text("x")
    text = status.text(installed)
    assert len(text) < 10_000
    assert "and 290 more" in text


def test_parts_that_cannot_be_opened(installed: Wiki) -> None:
    if os.geteuid() == 0:
        pytest.fail("run the tests as a normal user: root can open everything")
    vault = installed.vault
    vault.queue.mkdir()
    closed = [vault.derived, vault.log, vault.transactions, vault.queue]
    for path in closed:
        path.chmod(0)
    try:
        assert status.broken_parts(vault) == ["wiki/derived", "wiki/log.md", "wiki/.state/tx", "wiki/.state/queue"]
    finally:
        for path in closed:
            path.chmod(0o700)


def test_a_long_status_is_cut(installed: Wiki, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(status, "MAX_TEXT", 50)
    assert status.text(installed).endswith("\n(cut off)")


def test_a_session_start_always_says_something(installed: Wiki) -> None:
    vault = installed.vault
    vault.sources_ledger.write_text("{")
    vault.pages_ledger.unlink()
    os.mkfifo(vault.pages_ledger)
    vault.op_lock.write_text(r'{"id": "\ud800", "kind": "ingest", "subject": "x", "started": "x"}')
    vault.ops_ledger.write_text("[" * 200_000)
    damaged = run(installed, "status", "--session")
    assert (damaged.returncode, damaged.stderr, damaged.stdout.count("Damaged: ")) == (0, "", 4)
    assert "is missing or damaged; abandon operation" in damaged.stdout
    assert "operation \\ud800" in damaged.stdout
    vault.config.unlink()
    os.mkfifo(vault.config)
    assert "is not a normal file" in run(installed, "status", "--session").stdout
    vault.config.unlink()
    vault.config.write_text("name: [\n")
    broken = run(installed, "status", "--session")
    assert (broken.returncode, "cannot be opened" in broken.stdout, broken.stdout.count("\n")) == (0, True, 1)
    assert run(installed, "status").returncode == 2
    assert run(installed, "recover").returncode == 0, "a mistake in the settings must not stop a recovery"


# doctor


def levels(wiki: Wiki, level: str, *, ask_claude: bool = False) -> list[str]:
    return [finding.text for finding in doctor.run(wiki.vault, ask_claude=ask_claude) if finding.level == level]


@pytest.mark.usefixtures("claude")
def test_a_fresh_wiki_passes(installed: Wiki) -> None:
    assert levels(installed, doctor.PROBLEM, ask_claude=True) == []
    assert levels(installed, doctor.NOTE, ask_claude=True) == []
    done = run(installed, "doctor")
    assert (done.returncode, done.stdout.splitlines()[-1]) == (0, "This wiki works.")
    call = json.loads((installed.vault.root / "fake-claude-call-citation-verifier.json").read_text())["arguments"]
    assert call[call.index("--model") + 1] == "sonnet", "the model of the verifiers"
    assert "did not start a Claude session" in levels(installed, doctor.NOTE)[0]
    (installed.vault.root.parent / ".llm-wiki-new-x").mkdir()
    assert "you can delete it" in levels(installed, doctor.NOTE)[0]


@pytest.mark.usefixtures("claude")
def test_doctor_finds_what_changed(installed: Wiki, tmp_path: Path) -> None:
    vault, project = installed.vault, installed.vault.root.parent
    (tmp_path / "a.md").write_text("# aa\n")
    sources.add(installed, str(tmp_path / "a.md"))
    (vault.raw / "a.md").write_text("# bb\n")  # the same length, so only the hash shows it
    (vault.root / "CLAUDE.md").write_text("mine")
    (vault.root / ".claude" / "rules" / "neutrality.md").unlink()
    (project / ".claude" / "settings.json").unlink()
    vault.settings.write_text("{}")
    vault.config.write_text(vault.config.read_text().replace("opus", "sonnet"))
    vault.page("source-kim2021-oats").write_text("x")
    (project / ".claude" / "settings.local.json").write_text('{"sandbox": {"enabled": true}}')
    changed = state.open_wiki(project)
    problems = "\n".join(levels(changed, doctor.PROBLEM))
    for part in ("missing file of the tool: .claude/rules/neutrality.md", "has a new models",
                 "no longer holds these rules, which protect the wiki: Edit(/raw/**), Edit(/wiki/**)",
                 "no longer runs `llm-wiki status --session`", "no longer runs `llm-wiki guard`",
                 "settings.json is missing, and it kept the project's sessions from changing the wiki",
                 "Pages the tool did not write: source-kim2021-oats",
                 "Sources changed since they were added: raw/a.md"):
        assert part in problems
    notes = "\n".join(levels(changed, doctor.NOTE))
    assert "changed file of the tool: .claude/settings.json, CLAUDE.md" in notes
    assert "turns on Claude Code's sandbox" in notes
    assert run(changed, "doctor", "--no-claude").returncode == 1


@pytest.mark.usefixtures("claude")
def test_doctor_goes_on_when_a_check_cannot_run(installed: Wiki, monkeypatch: pytest.MonkeyPatch) -> None:
    installed.vault.installed.unlink()
    installed.vault.settings.write_text("{")
    monkeypatch.setattr(readers, "tool_problem", lambda _: "not installed")
    assert "installed.json is missing" in "".join(levels(installed, doctor.PROBLEM))
    assert "npm install" in levels(installed, doctor.NOTE)[0], "a missing reader is no fault of the wiki"
    assert any("every page is as" in text for text in levels(installed, doctor.OK))


@pytest.mark.usefixtures("claude")
@pytest.mark.parametrize("content", [
    '{"permissions": null, "hooks": null}', '{"permissions": {"deny": ["x"]}, "hooks": 3}', "[]", '{"sandbox": true}',
    '{"permissions": {"deny": {}}, "hooks": {"SessionStart": []}}',
])
@pytest.mark.parametrize("side", ["vault", "project"])
def test_settings_that_protect_nothing(installed: Wiki, content: str, side: str) -> None:
    folder = installed.vault.root if side == "vault" else installed.vault.root.parent
    (folder / ".claude" / "settings.json").write_text(content)
    problems = levels(installed, doctor.PROBLEM)
    assert any(str(folder / ".claude" / "settings.json") in text for text in problems)
    assert not any("Error" in text for text in problems), "said in words, not as a crash"


@pytest.mark.usefixtures("claude")
@pytest.mark.parametrize(("layout", "says", "runs"), HOOKS)
def test_switched_off_hooks_are_a_problem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, layout: str, says: dict[str, bool], runs: bool,  # noqa: FBT001
) -> None:
    case = HookCase(tmp_path / "case", layout, says)
    monkeypatch.setenv("HOME", str(case.home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(case.user))
    # The same files can say something else for a session of the project; that is a problem of its own.
    problems = [problem for problem in levels(case.wiki, doctor.PROBLEM) if "nothing keeps a session of the project"
                not in problem]
    assert ["switches off all hooks" in problem for problem in problems] == ([] if runs else [True])


@pytest.mark.usefixtures("claude")
@pytest.mark.parametrize("content", [b"gitdir: /caf\xe9/.git/worktrees/bakery\n", b"gitdir: /a\0b\n", b"\0\0", b""])
def test_an_odd_git_file_is_no_problem(installed: Wiki, content: bytes) -> None:
    git = installed.vault.root.parent / ".git"
    git.rmdir()
    git.write_bytes(content)
    assert levels(installed, doctor.PROBLEM) == []


@pytest.mark.usefixtures("claude")
def test_the_usual_place_of_the_settings(installed: Wiki, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    settings = Path.home() / ".claude" / "settings.json"
    settings.parent.mkdir()
    settings.write_text('{"disableAllHooks": true}')
    assert f"{settings} switches off" in levels(installed, doctor.PROBLEM)[0]


@pytest.mark.usefixtures("claude")
def test_hooks_that_only_the_project_switches_off(installed: Wiki) -> None:
    settings = installed.vault.root.parent / ".claude" / "settings.json"
    settings.write_text(json.dumps({**json.loads(settings.read_text()), "disableAllHooks": True}))
    [problem] = levels(installed, doctor.PROBLEM)
    assert problem.startswith(f"{settings} switches off all hooks: nothing keeps a session of the project")


@pytest.mark.usefixtures("claude")
def test_one_damaged_file_is_one_problem(installed: Wiki) -> None:
    local = installed.vault.settings.with_name("settings.local.json")
    local.write_text("{")
    assert len(levels(installed, doctor.PROBLEM)) == 1
    local.write_text('{"disableAllHooks": "true"}')
    assert levels(installed, doctor.PROBLEM) == [
        f"{local} is ignored by Claude Code, because disableAllHooks in it is not true or false"]
    for blank in ("", "\n"):
        local.write_text(blank)
        assert levels(installed, doctor.PROBLEM) == [], "Claude Code takes an empty file for one that is not there"
    local.unlink()
    os.mkfifo(local)
    assert levels(installed, doctor.PROBLEM) == [f"{local} is not a normal file"]


@pytest.mark.usefixtures("claude")
def test_a_launcher_that_cannot_run(installed: Wiki) -> None:
    launcher = installed.vault.launcher
    launcher.write_bytes(launcher.read_bytes().replace(b"\n", b"\r\n"))
    assert "has the line ends of Windows" in levels(installed, doctor.PROBLEM)[0]
    assert "changed file of the tool: .llm-wiki/bin/llm-wiki" in levels(installed, doctor.NOTE)[0]


@pytest.mark.usefixtures("claude")
@pytest.mark.parametrize(("gone", "named"), [
    ("wiki/.state/sources.json", "wiki/.state/sources.json"), ("wiki", "wiki, wiki/derived, wiki/.state"),
    ("CHARTER.md", "CHARTER.md"), ("guidance", "guidance"), ("raw", "raw"), ("wiki/log.md", "wiki/log.md"),
])
def test_missing_parts_are_a_problem(installed: Wiki, gone: str, named: str) -> None:
    path = installed.vault.root / gone
    shutil.rmtree(path) if path.is_dir() else path.unlink()
    assert f"missing, or cannot be opened: {named}" in levels(installed, doctor.PROBLEM)[0]


@pytest.mark.parametrize(("launcher", "said"), [
    ("", "it said nothing (exit code 2)"), ("#!/bin/sh\nexit 0\n", "it said nothing (exit code 2)"),
    ("#!/bin/sh\necho '{}'\n", "{}"), ("#!/bin/sh\necho broken >&2\nexit 1\n", "broken"),
])
def test_a_guard_that_does_not_work(installed: Wiki, launcher: str, said: str) -> None:
    installed.vault.launcher.write_text(launcher)
    wanted = f"the guard does not work, so a session in the wiki cannot run a command: {said}"
    assert wanted in levels(installed, doctor.PROBLEM)


def test_doctor_starts_the_guard_as_the_settings_do(installed: Wiki, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", "/nowhere")  # doctor can run inside a session of another folder
    real: Any = subprocess.run
    started = []

    def start(command: list[str], **options: Any) -> object:
        started.append((command, (options.get("env") or {}).get("CLAUDE_PROJECT_DIR")))
        return real(command, **options)

    monkeypatch.setattr(subprocess, "run", start)
    assert "the guard refuses writes where only the tool writes" in levels(installed, doctor.OK)
    settings = json.loads((installed.vault.root / ".claude" / "settings.json").read_text())
    hook = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    assert (["/bin/sh", "-c", hook], str(installed.vault.root)) in started


@pytest.mark.parametrize("data", ["", "{", "[]", "{}", '{"declared": "yes"}'])
def test_a_damaged_record_of_the_baseline_is_none(installed: Wiki, data: str) -> None:
    vault = installed.vault
    vault.baseline.write_text(data)
    assert any(f"{vault.baseline} is damaged" in text for text in levels(installed, doctor.PROBLEM))
    assert f"Damaged: {vault.baseline} is damaged" in status.text(installed), "whatever the settings ask for"
    vault.config.write_text(vault.config.read_text().replace("baseline: none ", "baseline: declared "))
    refused = subprocess.run([vault.launcher, "op", "begin", "query"], cwd=vault.root, input="Rye?\n",
                             capture_output=True, text=True, check=False)
    assert (refused.returncode, "baseline.json is damaged" in refused.stderr) == (2, True)


def test_a_line_in_the_ledger_that_is_no_result(installed: Wiki) -> None:
    ledger = installed.vault.ops_ledger
    ledger.write_text('{"kind": "ingest", "result": "committed"}\n[]\n')
    wanted = f"{ledger} is damaged: line 2 is not a JSON object"
    assert wanted in levels(installed, doctor.PROBLEM)
    charter = installed.vault.charter
    charter.write_text(charter.read_text().replace("## Focus question\n", "## Focus question\n\nIs rye better?\n"))
    assert status.text(installed).count(wanted) == 1, "two parts need this file, and it is said once"


@pytest.mark.usefixtures("claude")
def test_other_problems_doctor_names(installed: Wiki, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = installed.vault
    vault.launcher.chmod(0o644)
    vault.ops_ledger.write_text("{\n")
    (vault.transactions / "x").mkdir(parents=True)
    (vault.transactions / "x" / "tx.json").write_text("{}")
    problems = "\n".join(levels(installed, doctor.PROBLEM))
    shutil.rmtree(vault.transactions)
    for part in ("use `chmod +x` on it", "is damaged: line 1 is not a JSON object", "a write is not finished"):
        assert part in problems
    ops.begin(installed, "ingest", "rye")
    record = json.loads(vault.installed.read_text())
    vault.installed.write_text(json.dumps({**record, "version": "0.0.9"}))
    (vault.raw / "new.md").write_text("x")
    home = tmp_path / "other home"
    (home / ".claude").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    for path in (home / ".claude" / "settings.json", vault.root / ".claude" / "settings.local.json"):
        path.write_text('{"sandbox": {"enabled": true}}')
    notes = "\n".join(levels(installed, doctor.NOTE))
    for part in ("in progress: ingest 'rye'", "set up by llm-wiki 0.0.9", "never added: raw/new.md",
                 str(home / ".claude"), str(vault.root / ".claude")):
        assert part in notes


@pytest.mark.usefixtures("claude")
def test_a_wiki_that_stands_alone(project: Path) -> None:
    init.write(init.plan(project, vault_only=True))
    wiki = state.open_wiki(project)
    assert levels(wiki, doctor.PROBLEM) == []
    assert "stands alone" in levels(wiki, doctor.NOTE)[0]


@pytest.mark.usefixtures("claude")
def test_your_own_files_are_yours(installed: Wiki) -> None:
    for path in (installed.vault.charter, installed.vault.guidance / "query.md"):
        path.write_text("mine")
    assert not any("changed" in text for text in [*levels(installed, doctor.PROBLEM), *levels(installed, doctor.NOTE)])


@pytest.mark.usefixtures("claude")
def test_a_mistake_in_the_settings_is_one_problem_of_several(installed: Wiki) -> None:
    installed.vault.config.write_text("typo: 1\n")
    installed.vault.settings.unlink()
    done = run(installed, "doctor")
    assert done.returncode == 1
    assert "typo" in done.stdout.splitlines()[0]
    assert "missing file of the tool: .claude/settings.json" in done.stdout


def test_doctor_without_claude(installed: Wiki, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda *_, **__: None)
    assert "Claude Code is not installed" in levels(installed, doctor.PROBLEM)[0]


@pytest.mark.parametrize(("mode", "problem"), [
    ("crash", "ended without a result (exit code 1): API Error: no luck"), ("error", "Not logged in"),
    ("cut", "error_max_turns"), ("bad exit", "exit code 1"), ("no answer", "no answer in the form"),
    ("extra tool", "only have tools for reading, but it has: Read, Glob, Grep, StructuredOutput, Bash"),
    ("tools of a kind", "but it has: "), ("deep", "ended without a result"),
    ("no rules", "was not given this wiki's CLAUDE.md"),
])
def test_doctor_does_not_trust_a_bad_session(
    installed: Wiki, claude: Callable[..., None], mode: str, problem: str,
) -> None:
    claude(mode)
    found = levels(installed, doctor.PROBLEM, ask_claude=True)
    assert len(found) == 1
    assert problem in found[0]


@pytest.mark.parametrize(("version", "problem"), [
    ("2.1.353 (Claude Code)", "needs 2.1.354 or newer"), ("?", "gave no version"), ("\udcff\udcfe", "gave no version"),
])
def test_an_old_claude(installed: Wiki, claude: Callable[..., None], version: str, problem: str) -> None:
    claude(version=version)
    assert problem in levels(installed, doctor.PROBLEM)[0]


# The judge


@pytest.mark.usefixtures("claude")
def test_how_a_judge_is_started(installed: Wiki, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    answer = child.judge(installed.vault, child.Question("Well?", {"type": "object"}, "sonnet", "x"), seconds=30)
    assert answer.data == {"name": "Bread"}
    call = json.loads((installed.vault.root / "fake-claude-call-x.json").read_text())
    arguments = call["arguments"]
    assert arguments[:3] == ["-p", "--agent", "x"]
    assert (call["stdin"], call["memory"]) == ("Well?", "1")
    options = {name: arguments[number + 1] for number, name in enumerate(arguments[:-1]) if name.startswith("--")}
    assert options["--tools"] == "Read,Glob,Grep"
    assert options["--model"] == "sonnet"
    assert options["--disallowedTools"] == "mcp__*"
    assert "--strict-mcp-config" in arguments
    assert json.loads(options["--json-schema"]) == {"type": "object"}
    assert options["--permission-mode"] == "dontAsk"
    assert options["--setting-sources"] == "project"
    settings = json.loads(options["--settings"])
    assert settings["permissions"]["deny"] == [
        f"Read(/{installed.vault.root}/raw/**)", f"Read(/{installed.vault.root}/.custody/**)"]
    assert settings["disableAllHooks"] is True
    assert settings["autoMemoryEnabled"] is False
    project = installed.vault.root.parent
    for path in (project / "CLAUDE.md", project / "CLAUDE.local.md", project / "AGENTS.md",
                 project / ".claude/rules/**", Path.home() / ".claude/CLAUDE.md",
                 Path("/CLAUDE.md"), tmp_path / "config/CLAUDE.md"):
        assert str(path) in settings["claudeMdExcludes"]
    assert str(installed.vault.root / "CLAUDE.md") not in settings["claudeMdExcludes"]


def test_a_judge_that_hangs_is_stopped_with_everything_it_started(
    installed: Wiki, claude: Callable[..., None],
) -> None:
    claude("hang")
    start = time.monotonic()
    answer = child.judge(installed.vault, WELL, seconds=5)
    assert answer.problem == "no answer after 5 seconds"
    assert time.monotonic() - start < 30
    assert_all_gone(installed)


def assert_all_gone(wiki: Wiki) -> None:
    pids = [pid for path in wiki.vault.root.glob("fake-claude-pids*") for pid in path.read_text().split()]
    assert len(pids) == 3
    for pid in pids:
        with pytest.raises(ProcessLookupError):
            os.kill(int(pid), 0)


@pytest.mark.parametrize(("number", "code", "mode"), [
    (signal.SIGTERM, 143, "hang politely"), (signal.SIGHUP, 129, "hang politely"),
    (signal.SIGINT, 130, "hang politely"), (signal.SIGTERM, 143, "hang"),
])
def test_ending_doctor_ends_its_claude(
    installed: Wiki, claude: Callable[..., None], number: int, code: int, mode: str,
) -> None:
    claude(mode)
    with catchable(number):
        process = subprocess.Popen([installed.vault.launcher, "doctor"], stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        pids = installed.vault.root / "fake-claude-pids-citation-verifier"
        deadline = time.monotonic() + 30
        while not pids.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert pids.exists(), "doctor never started its judge"
        os.killpg(process.pid, number)  # to all of them, as `timeout` and a terminal do
        stop_by = time.monotonic() + 30
        while process.poll() is None and time.monotonic() < stop_by:  # and again and again, because it takes a while
            time.sleep(0.005)
            process.send_signal(number)
        _, errors = process.communicate(timeout=30)
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
    assert (process.returncode, errors.strip()) == (code, "llm-wiki: stopped")
    assert_all_gone(installed)


def test_a_signal_while_a_judge_that_took_too_long_is_stopped(installed: Wiki, claude: Callable[..., None]) -> None:
    claude("hang")  # its commands do not end when it is asked to
    code = ("from pathlib import Path; from llm_wiki import child, stopping; from llm_wiki.paths import Vault\n"
            "with stopping.stoppable(): child.judge(Vault(Path.cwd()), child.Question('x', {}, 'sonnet'), seconds=2)")
    with catchable(signal.SIGTERM):
        process = subprocess.Popen([sys.executable, "-c", code], cwd=installed.vault.root, stderr=subprocess.DEVNULL,
                                   env={**os.environ, "PYTHONPATH": str(Path(child.__file__).parents[1])})
    time.sleep(4)  # the time is over, and the judge has 10 seconds to end
    process.send_signal(signal.SIGTERM)
    process.wait(timeout=30)
    assert_all_gone(installed)


def test_what_the_settings_of_the_wiki_hold(installed: Wiki) -> None:
    """Each of these protects something that no other test would miss."""
    settings = json.loads(installed.vault.settings.read_text())
    minutes = str(30 * 60 * 1000)
    assert settings["env"] == {"BASH_DEFAULT_TIMEOUT_MS": minutes, "BASH_MAX_TIMEOUT_MS": minutes,
                               "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1"}
    assert settings["autoMemoryEnabled"] is False
    assert set(settings["permissions"]["allow"]) == {
        "Bash(.llm-wiki/bin/llm-wiki op *)", "Bash(.llm-wiki/bin/llm-wiki status*)",
        "Bash(.llm-wiki/bin/llm-wiki history*)", "Bash(.llm-wiki/bin/llm-wiki locks*)",
        "Bash(.llm-wiki/bin/llm-wiki doctor*)",
        "Edit(/.work/ops/*/staging/**)"}
    assert set(settings["permissions"]["ask"]) == {"Edit(/CHARTER.md)", "Edit(/guidance/**)", "Edit(/llm-wiki.yaml)"}
    assert set(settings["permissions"]["deny"]) == {"WebFetch", "WebSearch", *(f"Edit(/{path})" for path in (
        "raw/**", "wiki/**", ".custody/**", ".claude/**", ".llm-wiki/**", "CLAUDE.md", ".gitignore", ".gitattributes",
        ".work/ops/*/*.*", ".work/ops/*/figures/**", ".work/ops/*/verdicts/**", ".work/ops/*/earlier/**",
        ".work/asks/**", ".work/batch/**"))}
    (group,) = settings["hooks"]["PreToolUse"]
    assert set(group["matcher"].split("|")) == {"Edit", "Write", "MultiEdit", "NotebookEdit", "Bash", "Monitor"}
    (hook,) = group["hooks"]
    assert (hook["type"], hook["timeout"], hook["onFailure"]) == ("command", 10, "block")
    assert "/.llm-wiki/bin/llm-wiki guard" in hook["command"]
    (group,) = settings["hooks"]["SessionStart"]
    assert "matcher" not in group
    assert "/.llm-wiki/bin/llm-wiki status --session)" in group["hooks"][0]["command"]


def _first(settings: dict[str, Any]) -> dict[str, Any]:
    group: dict[str, Any] = settings["hooks"]["PreToolUse"][0]
    return group


@pytest.mark.parametrize(("change", "runs"), [
    (lambda settings: _first(settings)["hooks"].append({"type": "command", "command": "true"}), True),
    (lambda settings: _first(settings).update(matcher="*"), True),
    (lambda settings: _first(settings).pop("matcher"), True),
    (lambda settings: _first(settings).update(matcher="Read|Bash,Edit, Write|MultiEdit|NotebookEdit|Monitor"), True),
    (lambda settings: _first(settings).update(matcher="Edit$|^(Write|Bash|Monitor)$"), True),
    (lambda settings: _first(settings).update(matcher="Edit|Write|MultiEdit|NotebookEdit"), False),
    (lambda settings: _first(settings).update(matcher="(Bash"), False),
    (lambda settings: _first(settings).update(matcher=["Bash"]), False),
    (lambda settings: _first(settings)["hooks"][0].update(onFailure="allow"), False),
    (lambda settings: _first(settings).update(hooks=[]), False),
])
def test_doctor_finds_the_guard_among_other_hooks(
    installed: Wiki, change: Callable[[dict[str, Any]], object], *, runs: bool,
) -> None:
    settings = json.loads(installed.vault.settings.read_text())
    change(settings)
    installed.vault.settings.write_text(json.dumps(settings))
    found = [text for text in levels(installed, doctor.PROBLEM) if "no longer runs `llm-wiki guard`" in text]
    assert (not found) == runs


def test_a_verifier_whose_file_is_damaged(installed: Wiki) -> None:
    path = installed.vault.root / ".claude" / "agents" / "neutrality-auditor.md"
    path.write_text(path.read_text().replace("name: neutrality-auditor", "name: neutrality: auditor: 2"))
    assert any("cannot start these agents: neutrality-auditor" in text for text in levels(installed, doctor.PROBLEM))


# Whether Claude Code loads an agent with this description. Measured with 2.1.358.
DESCRIPTIONS = [
    ("[Read only] checks", True), ("{strict} checks", True), ("[[coverage]] checks", True), ("[a, b] and [c]", True),
    ("> checks the pages", True), ("| checks", True), ("%x", True), ("@page checks", True), ("*checks* it", True),
    ("- checks it", False), ("- a: b", True), ("!checks it", True), ("!x", False), ("checks #1", True),
    ("yes", True), ("2026-01-02", True), ("12:30", True), ('"Coverage: all" checks', True), ('"  "', True),
    ("[a", True), ("{} x", True), ('"Coverage" checks the pages', False), ("'Coverage' checks the pages", False),
    ("'a' & 'b'", False), ('"unclosed', False), ("'it's'", False), ("1.5", False), ("1e3", False),
    ("0x10", False), (".inf", False),
    ("null", False), ("~", False), ("# x", False), ("[a] # x", False), ("a:", False), ("? checks", False),
    ("a\ndescription: 5", False), ("5\ndescription: a", True), ("\n  - a", False), ("a\n  b", True),
]


def _with_description(value: str, text: str) -> str:
    return re.sub("description: .*", lambda _: f"description: {value}", text)


@pytest.mark.parametrize(("change", "starts"), [
    (lambda text: text.replace("description: ", "about: "), False),
    (lambda text: re.sub("description: .*", "description:", text), False),
    (lambda text: re.sub("description: .*", 'description: ""', text), False),
    (lambda text: text.replace("---\n", "", 1), False),
    (lambda text: text.replace("description: ", "description: this: "), True),
    (lambda text: text.replace("\n", "\r\n"), True),
    (lambda text: f"\ufeff{text}", True),
    (lambda text: text.replace("name: ", "name:\t"), True),
    (lambda text: re.sub("(description: .*)", r"\1\n\1", text), True),
    (lambda text: re.sub("description: .*", "description: >\n  Checks\n  pages", text), True),
    (lambda text: re.sub("description: .*", "description: >-", text), False),
    (lambda text: re.sub("description: .*", "description: 5", text), False),
    (lambda text: re.sub("description: .*", "description: true", text), False),
    (lambda text: re.sub("description: .*", "description: [a]", text), False),
    (lambda text: re.sub("description: .*", "description: {a: b}", text), False),
    (lambda text: re.sub("description: .*", "description: '5'", text), True),
    *((partial(_with_description, value), starts) for value, starts in DESCRIPTIONS),
    (lambda text: _with_description("[a]", text).replace("model: ", "model: x: "), False),
    (lambda text: _with_description("[a] b", text).replace("model: ", "model: x: "), True),
    (lambda text: text.replace("model: ", 'model: "x" '), False),
    (lambda text: re.sub("(name: .*)", r"\1: other", text, count=1), False),
    (lambda text: re.sub("(name: .*)", r"\1\nname: other", text, count=1), False),
    (lambda text: re.sub("(name: .*)", r"name: other\n\1", text, count=1), True),
])
def test_a_verifier_file_is_read_like_claude_code_reads_it(
    installed: Wiki, change: Callable[[str], str], *, starts: bool,
) -> None:
    path = installed.vault.root / ".claude" / "agents" / "coverage-verifier.md"
    path.write_bytes(change(path.read_text()).encode() + b"\xff")
    found = [text for text in levels(installed, doctor.PROBLEM) if "cannot start these agents" in text]
    assert (not found) == starts


def test_a_second_signal_changes_nothing_any_more() -> None:
    code = ("import os, signal, sys, time; from llm_wiki import stopping\n"
            "assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL\n"
            "assert signal.getsignal(signal.SIGHUP) == signal.SIG_DFL\n"
            "try:\n    with stopping.stoppable(for_good=True): os.kill(os.getpid(), signal.SIGTERM); time.sleep(5)\n"
            "except stopping.StoppedError: pass\n"
            "os.kill(os.getpid(), signal.SIGTERM); os.kill(os.getpid(), signal.SIGHUP); time.sleep(0.2); sys.exit(7)")
    with catchable(signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        done = subprocess.run([sys.executable, "-c", code], check=False,
                              env={**os.environ, "PYTHONPATH": str(Path(child.__file__).parents[1])})
    assert done.returncode == 7


def test_the_time_limit_is_for_all_judges_together(installed: Wiki, claude: Callable[..., None]) -> None:
    claude("hang politely")
    start = time.monotonic()
    answers = child.judge_all(installed.vault, [replace(WELL, agent="a"), replace(WELL, agent="b")], seconds=6)
    assert [answer.problem for answer in answers] == ["no answer after 6 seconds"] * 2
    assert time.monotonic() - start < 12


def test_a_claude_that_cannot_start(installed: Wiki, claude: Callable[..., None], tmp_path: Path) -> None:
    claude("hang")
    (tmp_path / "bin" / "claude").write_bytes(b"\x7fELF nonsense")
    with pytest.raises(OSError, match="Exec format error"):
        child.judge(installed.vault, WELL, seconds=5)


def test_a_signal_while_claude_starts(
    installed: Wiki, claude: Callable[..., None], monkeypatch: pytest.MonkeyPatch,
) -> None:
    claude("hang")
    monkeypatch.chdir(installed.vault.root)
    real: Any = subprocess.Popen
    started = []

    def start(*arguments: object, **options: object) -> object:
        process = real(*arguments, **options)
        if options.get("start_new_session"):
            started.append(process)
            os.kill(os.getpid(), signal.SIGTERM)
        return process

    monkeypatch.setattr(subprocess, "Popen", start)
    with catchable(signal.SIGTERM):
        assert cli.main(["doctor"]) == 143
    assert [process.poll() is None for process in started] == [False]


def test_a_system_without_ps(
    installed: Wiki, claude: Callable[..., None], monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    claude("hang politely")
    tools = tmp_path / "few tools"
    tools.mkdir()
    for name in ("sh", "sleep"):
        (tools / name).symlink_to(str(shutil.which(name)))
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{tools}")
    assert child.judge(installed.vault, WELL, seconds=5).problem == "no answer after 5 seconds"
    assert_all_gone(installed)


@pytest.mark.usefixtures("claude")
def test_a_long_question(installed: Wiki) -> None:
    question = "Rye? " * 100_000
    assert child.judge(installed.vault, child.Question(question, {}, "sonnet"), seconds=30).data == {"name": "Bread"}
    assert json.loads((installed.vault.root / "fake-claude-call.json").read_text())["stdin"] == question


@pytest.mark.parametrize(("path", "wanted"), [
    ("/a/My [2024] notes", "/a/My *2024* notes"), ("/a/draft (v2) {x,y}", "/a/draft *v2* *x,y*"),
    ("/a/हिन्दी/b\\c!", "/a/*/b*c*"), ("/a/books \U0001f4da/x", "/a/books */x"), ("/", ""),
    ("/a/caf\u00e9/x", "/a/caf*/x"), ("/a/cafe\u0301/x", "/a/caf*/x"), ("/\u00e9t\u00e9/x", "/*t*/x"),
])
def test_paths_in_patterns(path: str, wanted: str) -> None:
    assert child.pattern(Path(path)) == wanted


def test_a_backslash_in_the_exclude_list(tmp_path: Path) -> None:
    excludes = child.settings(tmp_path / "a\\b" / "w")["claudeMdExcludes"]
    assert isinstance(excludes, list)
    assert {f"{tmp_path}/a*b/CLAUDE.md", f"{tmp_path}/a/b/CLAUDE.md"} <= set(excludes)


def test_new_pages_pass_in_a_new_wiki(installed: Wiki) -> None:
    slug = "source-lee2020-rye"
    finish(installed, slug, page(slug))
    assert levels(installed, doctor.PROBLEM) == []
    assert "[[source-lee2020-rye]]" in installed.vault.index.read_text()


def test_verifying_must_fit_into_one_command() -> None:
    assert config.parse(CONFIG + "limits: {verify_minutes: 25, ingest_minutes: 90}\n").limits.verify_minutes == 25
    with pytest.raises(ValueError, match="at most 25"):
        config.parse(CONFIG + "limits: {verify_minutes: 26, ingest_minutes: 99}\n")


def test_vault_paths() -> None:
    assert Vault(Path("/v")).launcher == Path("/v") / files.LAUNCHER
    assert Vault(Path("/v")).installed == Path("/v") / files.INSTALLED
