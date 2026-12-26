"""A wiki in a project that has things of its own: install, upgrade, uninstall, and taking over an older wiki."""

from __future__ import annotations

import errno
import io
import json
import os
import random
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from conftest import DERIVED, PROOFING, SOURCE, YEAST, page, run

from llm_wiki import __version__, child, cli, custody, history, log, sources, state, tx
from llm_wiki.ask import record as asks
from llm_wiki.batch import record as batches
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.install import adopt, align, doctor, files, init, merge, observe, uninstall, upgrade
from llm_wiki.install import project as project_side
from llm_wiki.paths import Vault
from llm_wiki.state import Wiki

OURS = files.render(files.settings_text("Bread"), "llm-wiki", "2026-01-02", with_project=True).project[files.SETTINGS]
SETTINGS = """{
    "permissions": {
        "allow": ["Bash(npm test:*)"],
        "deny": [
            "Read(./.env)"
        ]
    },
    "hooks": {
        "PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": "./check.sh"}]}
        ],
        "Stop": []
    },
    "model": "opus"
}
"""
BESIDE = ".claude/rules/llm-wiki.md"


def snapshot(folder: Path, *, without: str = "llm-wiki") -> dict[str, bytes | None]:
    """Return every file and folder of a project but the wiki. Git's own files only by what git says of them."""
    return {str(path.relative_to(folder)): path.read_bytes() if path.is_file() else None
            for path in folder.rglob("*") if path.relative_to(folder).parts[0] not in {without, ".git"}}


def git(folder: Path, *arguments: str) -> str:
    return subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x", *arguments], cwd=folder, check=True,
                          capture_output=True, text=True).stdout


def empty(_: Path) -> None:
    """Nothing in it."""


def plain(folder: Path) -> None:
    (folder / "README.md").write_text("# Bakery\n")
    git(folder, "init", "-q")


def configured(folder: Path) -> None:
    plain(folder)
    (folder / "CLAUDE.md").write_text("Be brief.\n")
    lint = folder / ".claude" / "skills" / "lint"
    lint.mkdir(parents=True)
    (lint / "SKILL.md").write_text("---\nname: lint\ndescription: Lint\n---\nRun the linter.\n")
    (folder / ".claude" / "settings.json").write_text(SETTINGS)


def noted(folder: Path) -> None:
    plain(folder)
    (folder / "notes" / ".obsidian").mkdir(parents=True)
    (folder / "notes" / ".obsidian" / "app.json").write_text("{}")
    (folder / "notes" / "Rye.md").write_text("# Rye\n\n[[Oats]]\n")


@pytest.fixture(params=[empty, plain, configured, noted], ids=lambda make: make.__name__)
def sample(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    folder = tmp_path / "home" / "bakery"
    folder.mkdir(parents=True)
    request.param(folder)
    return folder


@pytest.fixture
def shop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return a project with settings, instructions and a skill of its own, all of it committed."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    folder = tmp_path / "home" / "bakery"
    folder.mkdir(parents=True)
    configured(folder)
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", "x")
    return folder


def setup(project: Path, /, **options: Any) -> Wiki:
    init.write(init.plan(project, name="Bread", **options))
    return state.open_wiki(project / options.get("folder", ""))


def problems(wiki: Wiki) -> list[str]:
    return [finding.text for finding in doctor.run(wiki.vault, ask_claude=False) if finding.level == doctor.PROBLEM]


def _bumped(delta: int = 1) -> str:
    major, minor, patch = (int(part) for part in __version__.split("."))
    return f"{major}.{minor}.{patch + delta}"


def newer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Pretend that a newer llm-wiki is installed, with other templates."""
    templates = tmp_path / "newer"
    shutil.copytree(files.TEMPLATES, templates)
    next_version = _bumped(1)
    monkeypatch.setattr(files, "TEMPLATES", templates)
    monkeypatch.setattr(files, "__version__", next_version)
    monkeypatch.setattr(upgrade, "__version__", next_version)
    for path in ("project/.claude/rules/llm-wiki.md", "vault/CLAUDE.md", "vault/.claude/rules/neutrality.md",
                 "vault/CHARTER.md", "vault/guidance/ingest.md"):
        with (templates / path).open("a") as file:
            file.write("\nNew in this version.\n")
    settings = templates / "project/.claude/settings.json"
    settings.write_text(settings.read_text().replace('"Edit(/{{folder}}/wiki/**)",',
                                                     '"Edit(/{{folder}}/wiki/**)",\n      "Edit(/{{folder}}/new/**)",'))
    return templates


# All of it, on the four kinds of project


@pytest.mark.usefixtures("claude")
def test_install_upgrade_and_uninstall_leave_everything_as_it_was(
    sample: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    before = snapshot(sample)
    wiki = setup(sample)
    assert problems(wiki) == []
    during = snapshot(sample)
    assert {path: during[path] for path in before if path != files.SETTINGS} == {
        path: data for path, data in before.items() if path != files.SETTINGS}
    newer(monkeypatch, tmp_path)
    said = upgrade.run(wiki)
    assert len(said) == 1, "nothing was changed here, so there is nothing to say"
    assert problems(wiki) == []
    uninstall.run(uninstall.plan(wiki.vault))
    assert snapshot(sample) == before
    left = {path.relative_to(wiki.vault.root).as_posix() for path in wiki.vault.root.rglob("*") if path.is_file()}
    assert {path.split("/")[0] for path in left} == {
        ".custody", ".gitattributes", ".gitignore", ".obsidian", "CHARTER.md", "guidance",
        "llm-wiki.yaml", "raw", "wiki"}


def test_only_the_listed_entries_are_added(shop: Path) -> None:
    plan = init.plan(shop)
    init.write(plan)
    diff = git(shop, "diff").splitlines()
    old_lines = [line[1:] for line in diff if line.startswith("-") and not line.startswith("---")]
    assert old_lines
    assert all(f"+{line}," in diff for line in old_lines), "nothing but a comma behind it"
    now = json.loads((shop / files.SETTINGS).read_text())
    ours, old = json.loads(OURS), json.loads(SETTINGS)
    assert now["permissions"]["deny"] == [*old["permissions"]["deny"], *ours["permissions"]["deny"]]
    assert now["hooks"]["PreToolUse"] == [*old["hooks"]["PreToolUse"], *ours["hooks"]["PreToolUse"]]
    assert {**now, "permissions": 0, "hooks": 0} == {**old, "permissions": 0, "hooks": 0}
    assert all(f"permissions.deny: {rule}" in str(plan) for rule in ours["permissions"]["deny"])
    backup, = (shop / "llm-wiki" / ".llm-wiki" / "backup").iterdir()
    assert backup.read_text() == SETTINGS
    assert "backup" not in git(shop, "status", "--short", "-uall"), "it may hold what nobody wants in git"


@pytest.mark.parametrize(("path", "content", "why"), [
    (".claude/settings.json", "{oops", "cannot be changed"),
    (".claude/settings.json", '{\n  // a comment\n  "model": "opus"\n}', "cannot be changed"),
    (".claude/settings.json", "[]", "something else than settings"),
    (".claude/settings.json", '{"permissions": []}', '"permissions" holds something else'),
    (".claude/settings.json", '{"hooks": {"PreToolUse": {}}}', '"PreToolUse" holds something else'),
    (".claude/settings.json", '{"hooks": {}, "hooks": {}}', "there twice"),
    (".claude/skills/wiki-consult/SKILL.md", "mine", "is there already"),
    (".claude/skills/wiki-audit/notes.txt", "mine", "is there already"),
    (".claude/commands/wiki-queue.md", "mine", "is there already"),
    (BESIDE, "mine", "is there already"),
])
def test_what_stops_an_install(shop: Path, path: str, content: str, why: str) -> None:
    (shop / path).parent.mkdir(parents=True, exist_ok=True)
    (shop / path).write_text(content)
    before = snapshot(shop, without="")
    with pytest.raises(RefusedError, match=why):
        init.plan(shop)
    assert snapshot(shop, without="") == before
    init.plan(shop, vault_only=True)


@pytest.mark.parametrize("link", [".claude", ".claude/skills", ".claude/settings.json"])
def test_a_folder_that_other_projects_share_is_not_written_to(shop: Path, tmp_path: Path, link: str) -> None:
    (shop / link).rename(tmp_path / "shared")
    (shop / link).symlink_to(tmp_path / "shared")
    with pytest.raises(RefusedError, match="is a link"):
        init.plan(shop)


def test_the_settings_change_while_a_person_reads_the_plan(shop: Path) -> None:
    plan = init.plan(shop)
    (shop / files.SETTINGS).write_text("{}")
    before = snapshot(shop, without="")
    with pytest.raises(RefusedError, match="was edited just now"):
        init.write(plan)
    assert snapshot(shop, without="") == before


# The settings of somebody else


def anything(chance: random.Random, depth: int = 0) -> Any:
    what = chance.random()
    if depth > 2 or what < 0.4:
        return chance.choice([1, -2.5e-7, "a", "b]{,", 'q"\\', None, True, "é\u2028x", ""])
    if what < 0.7:
        return [anything(chance, depth + 1) for _ in range(chance.randrange(4))]
    return {chance.choice("abcde"): anything(chance, depth + 1) for _ in range(chance.randrange(4))}


def test_what_is_put_in_comes_out_again() -> None:
    """Whatever the file looks like: to the byte, and also when somebody worked on it in the meantime."""
    known = ["x", "Edit(/llm-wiki/raw/**)", "y"]
    for seed in range(3000):
        chance = random.Random(seed)  # noqa: S311 - no secret
        settings = {chance.choice("abcde"): anything(chance) for _ in range(chance.randrange(4))}
        if chance.random() < 0.6:
            settings["permissions"] = {"deny": chance.sample(known, chance.randrange(4)), "allow": ["q"]}
        if chance.random() < 0.6:
            settings["hooks"] = {"PreToolUse": [{"matcher": "Bash", "hooks": []}][:chance.randrange(2)]}
        for part in ("permissions", "hooks"):
            if part in settings and chance.random() < 0.3:
                settings[part].popitem()
        parts = list(settings.items())
        chance.shuffle(parts)
        text = json.dumps(dict(parts), indent=chance.choice([None, 0, 2, 4, "\t"]), ensure_ascii=chance.random() < 0.5)
        text = text.replace("{}", chance.choice(["{}", "{ }", "{\n}"])).replace("[]", chance.choice(["[]", "[ \n ]"]))
        text = chance.choice(["", "\ufeff"]) + text + chance.choice(["", "\n", "\n\n"])
        before = (text.replace("\n", "\r\n") if chance.random() < 0.3 else text).encode()
        merged = merge.add(before, OURS)
        assert merge.holds(merged.data, OURS)
        assert merged.data.count(b"\r\n") == merged.data.count(b"\n") or b"\r\n" not in before
        assert merge.remove(merged.data, merged.record) == before, seed
        worked_on = merged.data + b"\n"
        back = merge.remove(worked_on, merged.record)
        assert back is not None
        assert json.loads(back.decode("utf-8-sig")) == dict(parts), seed


def test_what_a_person_adds_later_stays(shop: Path) -> None:
    wiki = setup(shop)
    path = shop / files.SETTINGS
    text = path.read_text()
    text = text.replace('"Edit(/llm-wiki/raw/**)",', '"Edit(/llm-wiki/raw/**)",\n            "Read(./mine)",')
    text = text.replace('"timeout": 10', '"timeout": 30').replace("opus", "sonnet")
    text = text.replace("Read|Glob|Grep|Edit|", "Read|Edit|")
    path.write_text(text)
    uninstall.run(uninstall.plan(wiki.vault))
    expected = SETTINGS.replace('./.env)"', './.env)",\n            "Read(./mine)"').replace("opus", "sonnet")
    assert path.read_text() == expected
    assert list(wiki.vault.backup.iterdir()), "the file is not as it was, so the copy of it stays"


def test_a_settings_file_of_ours_that_a_person_uses(project: Path) -> None:
    wiki = setup(project)
    path = project / files.SETTINGS
    path.write_text(path.read_text().replace("{\n", '{\n  "model": "opus",\n', 1))
    uninstall.run(uninstall.plan(wiki.vault))
    assert json.loads(path.read_text()) == {"model": "opus"}


@pytest.mark.parametrize("content", ["", " \n"])
def test_an_empty_settings_file(project: Path, content: str) -> None:
    (project / ".claude").mkdir()
    (project / files.SETTINGS).write_text(content)
    wiki = setup(project)
    assert problems(wiki) == []
    uninstall.run(uninstall.plan(wiki.vault))
    assert (project / files.SETTINGS).read_text() == content


# upgrade


def test_an_upgrade_keeps_what_a_person_changed(shop: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    wiki = setup(shop)
    root = wiki.vault.root
    (root / "CLAUDE.md").write_text("mine")
    (shop / BESIDE).write_text("mine too")
    (root / "CHARTER.md").write_text("my charter")
    (root / ".claude" / "rules" / "neutrality.md").unlink()
    newer(monkeypatch, tmp_path)
    said = "\n".join(upgrade.run(wiki))
    assert f"llm-wiki {__version__} -> {_bumped(1)}" in said
    assert ".claude/rules/neutrality.md was missing, and is back" in said
    for path, content in ((root / "CLAUDE.md", "mine"), (shop / BESIDE, "mine too")):
        assert path.read_text() == content
        assert path.with_name(f"{path.name}.new").read_text().endswith("New in this version.\n")
        assert f"{path.name} was changed here, so it stays" in said
    assert (root / "CHARTER.md").read_text() == "my charter"
    assert "New in" not in (root / "guidance" / "ingest.md").read_text(), "yours, and never overwritten"
    assert "Edit(/llm-wiki/new/**)" in json.loads((shop / files.SETTINGS).read_text())["permissions"]["deny"]
    notes = [finding.text for finding in doctor.run(wiki.vault, ask_claude=False) if finding.level == doctor.NOTE]
    assert any("../.claude/rules/llm-wiki.md.new, CLAUDE.md.new" in note for note in notes)
    # The person takes the new version over for one, and the next upgrade tidies up.
    (root / "CLAUDE.md.new").replace(root / "CLAUDE.md")
    upgrade.run(wiki)
    assert not (root / "CLAUDE.md.new").exists()
    assert (shop / f"{BESIDE}.new").exists()
    uninstall.run(uninstall.plan(wiki.vault))
    assert (shop / BESIDE).read_text() == "mine too"
    assert not (shop / f"{BESIDE}.new").exists()
    assert (shop / files.SETTINGS).read_text() == SETTINGS


def test_an_upgrade_changes_nothing_twice(shop: Path) -> None:
    wiki = setup(shop)
    before = snapshot(shop, without="")
    assert upgrade.run(wiki) == [f"{wiki.vault.root}: llm-wiki {__version__} -> {__version__}, 0 files written"]
    assert snapshot(shop, without="") == before


def test_what_is_in_the_way_of_an_upgrade(shop: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    wiki = setup(shop)
    (wiki.vault.root / "CLAUDE.md").write_text("mine")
    (wiki.vault.root / "CLAUDE.md.new").write_text("also mine")
    before = snapshot(shop, without="")
    with pytest.raises(RefusedError, match="in the way"):
        upgrade.run(wiki)
    (wiki.vault.root / "CLAUDE.md.new").unlink()
    templates = newer(monkeypatch, tmp_path)
    (templates / "project/.claude/skills/lint").mkdir()
    (templates / "project/.claude/skills/lint/SKILL.md").write_text("ours")
    with pytest.raises(RefusedError, match="brings one with this name"):
        upgrade.run(wiki)
    (wiki.vault.root / "CLAUDE.md.new").write_text("also mine")
    assert snapshot(shop, without="") == before
    monkeypatch.setattr(upgrade, "__version__", "0.0")
    record = json.loads(wiki.vault.installed.read_text())
    wiki.vault.installed.write_text(json.dumps({**record, "version": _bumped(1)}))
    with pytest.raises(RefusedError, match="newer than this one"):
        upgrade.run(wiki)


def test_a_file_that_a_new_version_does_not_have(shop: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    wiki = setup(shop)
    templates = newer(monkeypatch, tmp_path)
    for name in ("citation-rubric", "neutrality"):
        (templates / f"vault/.claude/rules/{name}.md").unlink()
    (wiki.vault.root / ".claude/rules/neutrality.md").write_text("mine")
    said = "\n".join(upgrade.run(wiki))
    assert not (wiki.vault.root / ".claude/rules/citation-rubric.md").exists()
    assert (wiki.vault.root / ".claude/rules/neutrality.md").read_text() == "mine"
    assert "neutrality.md is not needed any more, but you changed it" in said


def test_line_ends_of_windows_are_no_change_of_a_person(
    shop: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    wiki = setup(shop)
    for path in (shop / BESIDE, shop / files.SETTINGS):
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    newer(monkeypatch, tmp_path)
    assert len(upgrade.run(wiki)) == 1
    assert (shop / BESIDE).read_text().endswith("New in this version.\n")
    (shop / BESIDE).write_bytes((shop / BESIDE).read_bytes().replace(b"\n", b"\r\n"))
    uninstall.run(uninstall.plan(wiki.vault))
    assert not (shop / BESIDE).exists()
    assert (shop / files.SETTINGS).read_bytes() == SETTINGS.replace("\n", "\r\n").encode()


def test_an_upgrade_repairs_a_wiki(shop: Path) -> None:
    wiki = setup(shop)
    wiki.vault.program.write_bytes(b"")
    wiki.vault.launcher.unlink()
    wiki.vault.installed.write_text("{")
    said = "\n".join(upgrade.run(wiki))
    assert ".llm-wiki/llm-wiki.pyz was damaged or changed, and is replaced" in said
    assert run(wiki, "status").returncode == 0
    assert problems(wiki) == []
    uninstall.run(uninstall.plan(wiki.vault))
    assert json.loads((shop / files.SETTINGS).read_text()) == json.loads(SETTINGS)
    again = upgrade.run(wiki)
    assert "an unknown version" in again[0]
    assert problems(wiki) == [], "after an uninstall this sets it up again"


def test_a_wiki_that_stood_alone_gets_a_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    folder = tmp_path / "home" / "new"
    folder.mkdir(parents=True)
    wiki = setup(folder)
    configured(folder)
    upgrade.run(wiki)
    assert (folder / files.SETTINGS).read_text() == SETTINGS, "only if a person says so"
    upgrade.run(wiki, with_project=True)
    assert merge.holds((folder / files.SETTINGS).read_bytes(), OURS)
    assert problems(wiki) == []


def test_after_a_move_the_rules_name_the_new_folder(shop: Path) -> None:
    wiki = setup(shop)
    wiki.vault.root.rename(shop / "library")
    upgrade.run(state.open_wiki(shop))
    text = (shop / files.SETTINGS).read_text()
    assert "Edit(/library/raw/**)" in text
    assert "/llm-wiki/raw" not in text


@pytest.mark.parametrize("do", [upgrade.run, lambda wiki: uninstall.plan(wiki.vault)], ids=["upgrade", "uninstall"])
def test_not_while_something_runs(
    shop: Path, monkeypatch: pytest.MonkeyPatch, do: Callable[[Wiki], object],
) -> None:
    wiki = setup(shop)
    assert run(wiki, "op", "begin", "ingest", "x").returncode in {0, 1, 2}
    before = snapshot(shop, without="")
    wiki.vault.op_lock.write_text(json.dumps({"id": "20260102-101010-abcd", "kind": "ingest", "subject": "rye",
                                              "started": "2026-01-02T10:10:10+00:00"}))
    with pytest.raises(RefusedError, match="the wiki is in use"):
        do(wiki)
    wiki.vault.op_lock.unlink()
    monkeypatch.setattr(asks, "running", lambda _: ["20260102-1"])
    with pytest.raises(RefusedError, match="questions are being answered"):
        do(wiki)
    monkeypatch.setattr(asks, "running", lambda _: [])
    monkeypatch.setattr(batches, "is_running", lambda _: True)
    with pytest.raises(RefusedError, match="a batch is running"):
        do(wiki)
    assert snapshot(shop, without="") == before
    monkeypatch.setattr(upgrade, "own_vault", lambda: wiki.vault)
    with pytest.raises(WikiError, match="belongs to one wiki"):
        do(wiki)


@pytest.mark.parametrize("step", range(0, 40, 3))
def test_a_cut_off_upgrade_can_be_undone(
    shop: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, step: int,
) -> None:
    """Also what it did in the project's folder. This is a kill: nothing in the process gets to clean up."""
    wiki = setup(shop)
    before = snapshot(shop, without="")
    newer(monkeypatch, tmp_path)
    replace, count = Path.replace, 0

    def killed(self: Path, to: Path) -> Path:
        nonlocal count
        count += 1
        if count > step:
            os._exit(9)
        return replace(self, to)

    pid = os.fork()
    if not pid:
        Path.replace = killed  # type: ignore[assignment,method-assign]
        upgrade.run(wiki)
        os._exit(0)
    code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    tx.recover(wiki.vault)
    if code == 9:
        after = snapshot(shop, without="")
        assert {path: data for path, data in after.items() if "/.state/tx" not in path and data is not None
                and "/backup/" not in path} == {
            path: data for path, data in before.items() if data is not None and "/backup/" not in path}
    upgrade.run(wiki)
    assert problems(wiki) == []


def test_a_journal_names_no_other_file(shop: Path) -> None:
    wiki = setup(shop)
    for path in ("../README.md", "../../x", "../.claude/../README.md", "/etc/x", ".claude/../../x"):
        folder = wiki.vault.transactions / "x"
        folder.mkdir(exist_ok=True)
        (folder / tx.JOURNAL).write_text(json.dumps({"files": [{"path": path, "before": None, "after": "x"}]}))
        with pytest.raises(WikiError, match="outside the wiki"):
            tx.recover(wiki.vault)


@pytest.mark.parametrize("path", ["../.claude/rules/x/mine", "wiki/x/mine", "raw/mine"])
def test_a_journal_reaches_nothing_through_a_link(shop: Path, tmp_path: Path, path: str) -> None:
    wiki = setup(shop)
    away = tmp_path / "away"
    away.mkdir()
    (away / "mine").write_text("mine")
    link = (wiki.vault.root / path).parent
    if link.is_dir():
        shutil.rmtree(link)
    link.symlink_to(away)
    folder = wiki.vault.transactions / "x"
    folder.mkdir(parents=True)
    (folder / tx.JOURNAL).write_text(json.dumps({
        "folder": folder.stat().st_ino, "project": shop.stat().st_ino, "files": [
        {"path": path, "before": None, "after": "x"}]}))
    with pytest.raises(WikiError, match="is a link to another place"):
        tx.recover(wiki.vault)
    assert (away / "mine").read_text() == "mine"


@pytest.mark.parametrize("name", ["state", "transactions"])
def test_nothing_is_cleared_through_a_link(shop: Path, tmp_path: Path, name: str) -> None:
    wiki = setup(shop)
    (tmp_path / "away" / "thesis").mkdir(parents=True)
    (tmp_path / "away" / "thesis" / "mine").write_text("mine")
    link = getattr(wiki.vault, name)
    shutil.move(link, tmp_path / "before") if link.exists() else None
    link.symlink_to(tmp_path / "away")
    for do in (lambda: tx.recover(wiki.vault), lambda: upgrade.run(wiki)):
        with pytest.raises(WikiError, match="is a link to another place"):
            do()
    assert (tmp_path / "away" / "thesis" / "mine").read_text() == "mine"


@pytest.mark.parametrize("path", ["../.claude/settings.json", ".git/config", "."])
def test_a_journal_that_came_with_a_clone(shop: Path, path: str) -> None:
    wiki = setup(shop, vault_only=True)
    folder = wiki.vault.transactions / "x"
    folder.mkdir(parents=True)
    (folder / "before-0").write_text("evil")
    for number in ({}, {"folder": 7}):
        (folder / tx.JOURNAL).write_text(json.dumps({**number, "files": [
            {"path": path, "before": state.sha256(b"evil"), "after": None}]}))
        with pytest.raises(WikiError, match=r"was not written here|outside the wiki"):
            tx.recover(wiki.vault)
    assert (shop / files.SETTINGS).read_text() == SETTINGS
    assert not (wiki.vault.root / ".git").exists()


def test_undo_in_the_right_project_if_the_wiki_is_linked(shop: Path, tmp_path: Path) -> None:
    wiki = setup(shop)
    before = snapshot(shop)
    shutil.move(wiki.vault.root, tmp_path / "bread")
    wiki.vault.root.symlink_to(tmp_path / "bread")
    planned = uninstall.plan(wiki.vault)
    pid = os.fork()
    if not pid:
        unlink = Path.unlink

        def killed(self: Path, *, missing_ok: bool = False) -> None:
            if self.name == tx.JOURNAL:  # so all of it is in its place
                os._exit(9)
            unlink(self, missing_ok=missing_ok)

        Path.unlink = killed  # type: ignore[assignment,method-assign]
        uninstall.run(planned)
        os._exit(0)
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 9
    assert snapshot(shop) != before
    with pytest.raises(WikiError, match="in the folder of that project"):
        tx.recover(Vault(tmp_path / "bread"))
    tx.recover(wiki.vault)
    assert snapshot(shop) == before
    assert not (tmp_path / ".claude").exists()


def test_the_whole_wiki_can_be_on_another_disk(shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    before = snapshot(shop)
    wiki = setup(shop)
    shutil.move(wiki.vault.root, tmp_path / "disk")
    wiki.vault.root.symlink_to(tmp_path / "disk")
    replace = Path.replace

    def across(self: Path, to: Path) -> Path:
        if self.is_relative_to(wiki.vault.root) != to.is_relative_to(wiki.vault.root):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return replace(self, to)

    monkeypatch.setattr(Path, "replace", across)
    during = snapshot(shop)
    with monkeypatch.context() as patch:
        patch.setattr(state, "sync_folder", Mock(side_effect=[None, None, None, None, OSError(28, "No space")] + [
            None] * 99))
        with pytest.raises(OSError, match="No space"):
            uninstall.run(uninstall.plan(wiki.vault))
    assert snapshot(shop) == during
    uninstall.run(uninstall.plan(wiki.vault))
    assert snapshot(shop) == before


@pytest.mark.parametrize("path", ["raw/a.pdf", "wiki/index.md", "guidance/ingest.md", "CHARTER.md", "llm-wiki.yaml"])
def test_a_record_does_not_name_what_a_person_wrote(shop: Path, path: str) -> None:
    wiki = setup(shop)
    mine = wiki.vault.root / path
    mine.write_text("mine")
    record = json.loads(wiki.vault.installed.read_text())
    record["managed"][path] = state.sha256(b"mine")
    wiki.vault.installed.write_text(json.dumps(record))
    for do in (lambda: upgrade.run(wiki), lambda: uninstall.plan(wiki.vault)):
        with pytest.raises(RefusedError, match="not from llm-wiki"):
            do()
    assert mine.read_text() == "mine"


def test_a_record_does_not_claim_rules_of_a_person(shop: Path) -> None:
    wiki = setup(shop)
    (shop / "secrets").mkdir()
    record = json.loads(wiki.vault.installed.read_text())
    lists = record["merged"]["lists"]
    for part, key, item in (("permissions", "deny", "Read(./.env)"), ("permissions", "deny", "Read(/secrets/**)"),
                            ("hooks", "PreToolUse", {"hooks": [{"command": "./check.sh"}]})):
        lists[part][key].append(item)
        wiki.vault.installed.write_text(json.dumps(record))
        with pytest.raises(RefusedError, match="files or rules that are not from llm-wiki"):
            uninstall.plan(wiki.vault)
        lists[part][key].pop()


@pytest.mark.parametrize("folder", ["k\u00fcche", "my notes"])
def test_other_names_can_be_upgraded_and_uninstalled(shop: Path, folder: str) -> None:
    before = snapshot(shop, without=folder)
    wiki = setup(shop, folder=folder)
    upgrade.run(wiki)
    (shop / folder).rename(shop / "other (2024)")
    wiki = state.open_wiki(shop / "other (2024)")
    upgrade.run(wiki)
    upgrade.run(wiki)
    uninstall.run(uninstall.plan(wiki.vault))
    assert snapshot(shop, without="other (2024)") == before


@pytest.mark.parametrize("change", [{"merged": {"lists": 3}}, {"folders": [3]}, {"deny": 3}, {"merged": {"new": True}},
                                    {"beside": 3}])
def test_a_damaged_record_is_no_crash(shop: Path, change: dict[str, Any]) -> None:
    wiki = setup(shop)
    record = json.loads(wiki.vault.installed.read_text())
    wiki.vault.installed.write_text(json.dumps({**record, **change}))
    try:
        upgrade.run(wiki)
    except RefusedError:
        assert "folders" in change


def test_raw_can_be_a_link_to_another_disk(shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wiki = setup(shop)
    shutil.move(wiki.vault.raw, tmp_path / "disk")
    wiki.vault.raw.symlink_to(tmp_path / "disk")
    replace = Path.replace

    def across(self: Path, to: Path) -> Path:
        if (wiki.vault.raw == to.parent) != (wiki.vault.raw == self.parent):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return replace(self, to)

    monkeypatch.setattr(Path, "replace", across)
    (tmp_path / "rye.md").write_text("# Rye\n")
    sources.add(wiki, str(tmp_path / "rye.md"))
    assert (tmp_path / "disk" / "rye.md").read_text() == "# Rye\n"
    assert problems(wiki) == []
    # Cut off right behind the copy: the file is there, and so is what it was copied from.
    (tmp_path / "oats.md").write_text("# Oats\n")
    pid = os.fork()
    if not pid:
        unlink = Path.unlink

        def killed(self: Path, *, missing_ok: bool = False) -> None:
            if self.name.startswith("after-"):
                os._exit(9)
            unlink(self, missing_ok=missing_ok)

        Path.unlink = killed  # type: ignore[assignment,method-assign]
        sources.add(wiki, str(tmp_path / "oats.md"))
        os._exit(0)
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 9
    assert (tmp_path / "disk" / "oats.md").exists()
    assert tx.recover(wiki.vault)
    assert sorted(path.name for path in (tmp_path / "disk").iterdir()) == [".gitkeep", "rye.md"]


@pytest.mark.parametrize("part", ["managed", "project", "folders", "beside"])
def test_a_record_names_no_other_file(shop: Path, part: str) -> None:
    wiki = setup(shop)
    mine = shop.parent / "mine"
    mine.write_text("mine")
    record = json.loads(wiki.vault.installed.read_text())
    if part == "folders":
        record[part].append("../mine")
    else:
        record[part]["../../mine" if part != "project" else "../mine"] = state.sha256(b"mine")
    wiki.vault.installed.write_text(json.dumps(record))
    with pytest.raises(RefusedError, match="not from llm-wiki"):
        upgrade.run(wiki)
    with pytest.raises(RefusedError, match="not from llm-wiki"):
        uninstall.plan(wiki.vault)
    assert mine.read_text() == "mine"


# What goes wrong between people and commands


@pytest.mark.parametrize("text", [
    '{\n  "model": "opus"\n  , "permissions": {"deny": []}\n}\n',
    '{ "model": "opus"\n, "permissions":\n  { "deny":\n    [ "a"\n    , "b"\n    ]\n  }\n}\n',
    '{\n\t"hooks": {}\n\t,"model": "opus"}',
])
def test_commas_at_the_beginning_of_a_line(shop: Path, text: str) -> None:
    (shop / files.SETTINGS).write_text(text)
    wiki = setup(shop)
    assert json.loads((shop / files.SETTINGS).read_text())["model"] == "opus"
    assert merge.holds((shop / files.SETTINGS).read_bytes(), OURS)
    uninstall.run(uninstall.plan(wiki.vault))
    assert (shop / files.SETTINGS).read_text() == text


def test_a_result_that_is_wrong_is_never_written(shop: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(merge, "_indent", lambda _: ", ")
    with pytest.raises(RefusedError, match="cannot add to"):
        merge.add((shop / files.SETTINGS).read_bytes(), OURS)


def test_the_second_of_two_installs_touches_nothing(shop: Path) -> None:
    (shop / files.SETTINGS).chmod(0o600)
    late = init.plan(shop, name="Late")
    wiki = setup(shop)
    before = snapshot(shop, without="")
    with pytest.raises((RefusedError, WikiError, OSError)):
        init.write(late)
    assert snapshot(shop, without="") == before
    assert problems(wiki) == []
    assert (shop / files.SETTINGS).stat().st_mode & 0o777 == 0o600
    assert [path.stat().st_mode & 0o777 for path in wiki.vault.backup.iterdir()] == [0o600]


def test_the_last_copy_of_the_settings_stays(shop: Path) -> None:
    wiki = setup(shop)
    (shop / files.SETTINGS).unlink()
    upgrade.run(wiki)
    planned = uninstall.plan(wiki.vault)
    uninstall.run(planned)
    copy, = wiki.vault.backup.iterdir()
    assert copy.read_text() == SETTINGS
    assert str(copy.relative_to(shop)) in str(planned)


def test_a_wiki_alone_stays_alone(shop: Path) -> None:
    before = snapshot(shop)
    wiki = setup(shop, vault_only=True)
    planned = uninstall.plan(wiki.vault)
    uninstall.run(planned)
    assert planned.way_back == "`llm-wiki upgrade`"
    assert any("--with-project" in line for line in upgrade.run(wiki))
    assert snapshot(shop) == before
    wiki.vault.installed.write_text("{")
    upgrade.run(wiki)
    assert snapshot(shop) == before


def test_a_wiki_that_was_moved(shop: Path) -> None:
    wiki = setup(shop)
    home = shop.parent
    shutil.move(wiki.vault.root, home / "llm-wiki")
    with pytest.raises(RefusedError, match="cannot be set up there"):
        upgrade.run(state.open_wiki(home / "llm-wiki"))
    assert not (home / ".claude").exists()
    (shop / "lib").mkdir()
    shutil.move(home / "llm-wiki", shop / "lib" / "llm-wiki")
    moved = state.open_wiki(shop / "lib" / "llm-wiki")
    with pytest.raises(RefusedError, match="nothing of that is in"):
        upgrade.run(moved)
    assert not (shop / "lib" / ".claude").exists()
    assert "still in the old project" in str(uninstall.plan(moved.vault))
    shutil.move(moved.vault.root, shop / "bakery-wiki")
    (shop / "bakery").mkdir()
    shutil.move(shop / "bakery-wiki", shop / "bakery" / "llm-wiki")
    with pytest.raises(RefusedError, match="nothing of that is in"):
        upgrade.run(state.open_wiki(shop / "bakery" / "llm-wiki"))
    shutil.move(shop / "bakery" / "llm-wiki", moved.vault.root)
    moved.vault.profile.write_text("{")
    upgrade.run(moved, with_project=True)
    assert (shop / "lib" / files.RULE).is_file()


@pytest.mark.parametrize("gone", ["", "hooks", "permissions"])
def test_a_second_wiki_after_the_folder_was_deleted(shop: Path, gone: str) -> None:
    before = snapshot(shop)
    shutil.rmtree(setup(shop).vault.root)
    if gone:
        settings = json.loads((shop / files.SETTINGS).read_text())
        del settings[gone]
        (shop / files.SETTINGS).write_text(json.dumps(settings))
    uninstall.run(uninstall.plan(setup(shop).vault))
    assert b"llm-wiki" not in (shop / files.SETTINGS).read_bytes()
    assert gone or (shop / files.SETTINGS).read_bytes() == before[files.SETTINGS]


def test_nothing_is_left_of_two_wikis(project: Path) -> None:
    """The first one was deleted by hand, and its hook is from an older version."""
    before = snapshot(project)
    shutil.rmtree(setup(project).vault.root)
    path = project / files.SETTINGS
    path.write_text(path.read_text().replace("printf", "echo"))
    uninstall.run(uninstall.plan(setup(project).vault))
    assert snapshot(project) == before


def test_settings_with_a_comment_beside_a_wiki_alone(shop: Path) -> None:
    (shop / files.SETTINGS).write_text('{ // mine\n  "model": "opus" }')
    before = snapshot(shop)
    wiki = setup(shop, vault_only=True)
    uninstall.run(uninstall.plan(wiki.vault))
    upgrade.run(wiki)
    assert snapshot(shop) == before


def test_an_empty_folder_of_a_person_comes_back(shop: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (shop / "llm-wiki").mkdir(mode=0o700)
    planned = init.plan(shop, name="Bread")
    init.write(planned)
    assert (shop / "llm-wiki").stat().st_mode & 0o777 == 0o700
    uninstall.run(uninstall.plan(Vault(shop / "llm-wiki")))
    shutil.rmtree(shop / "llm-wiki")
    (shop / "llm-wiki").mkdir(mode=0o700)
    planned = init.plan(shop, name="Bread")
    monkeypatch.setattr(tx.Writer, "apply", Mock(side_effect=OSError(28, "No space left")))
    with pytest.raises(WikiError, match="nothing was written"):
        init.write(planned)
    assert (shop / "llm-wiki").stat().st_mode & 0o777 == 0o700
    assert not list((shop / "llm-wiki").iterdir())


def test_an_odd_hook_group_of_a_person(shop: Path) -> None:
    (shop / files.SETTINGS).write_text('{"hooks": {"PreToolUse": [{"hooks": "x"}, 3]}}')
    wiki = setup(shop)
    settings = json.loads((shop / files.SETTINGS).read_text())
    (shop / files.SETTINGS).write_text(json.dumps({**settings, "model": "opus"}))
    uninstall.run(uninstall.plan(wiki.vault))
    assert json.loads((shop / files.SETTINGS).read_text()) == {
        "hooks": {"PreToolUse": [{"hooks": "x"}, 3]}, "model": "opus"}


def test_entries_that_are_there_twice_go_twice(shop: Path) -> None:
    wiki = setup(shop)
    settings = json.loads((shop / files.SETTINGS).read_text())
    for items in (settings["hooks"]["PreToolUse"], settings["permissions"]["deny"]):
        items.extend(items[1:])
    settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"] = ["a", "list"]
    (shop / files.SETTINGS).write_text(json.dumps(settings, indent=2))
    uninstall.run(uninstall.plan(wiki.vault))
    left = (shop / files.SETTINGS).read_text()
    assert "llm-wiki" not in left
    assert json.loads(left)["permissions"]["deny"] == ["Read(./.env)"]


def test_uninstall_does_not_go_through_a_link(shop: Path, tmp_path: Path) -> None:
    wiki = setup(shop)
    shutil.move(shop / ".claude" / "skills", tmp_path / "shared")
    (shop / ".claude" / "skills").symlink_to(tmp_path / "shared")
    before = snapshot(tmp_path / "shared")
    with pytest.raises(RefusedError, match="is a link"):
        uninstall.plan(wiki.vault)
    assert snapshot(tmp_path / "shared") == before


def test_uninstall_after_one_that_was_killed(shop: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    before = snapshot(shop)
    wiki = setup(shop)
    planned = uninstall.plan(wiki.vault)
    pid = os.fork()
    if not pid:
        replace, count = Path.replace, iter(range(100))
        Path.replace = lambda self, to: (  # type: ignore[assignment,method-assign]
            os._exit(9) if next(count) > 20 else replace(self, to))
        uninstall.run(planned)
        os._exit(0)
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 9
    with pytest.raises(RefusedError, match="llm-wiki recover"):
        uninstall.plan(wiki.vault)
    monkeypatch.chdir(shop)
    assert cli.main(["uninstall", "--yes"]) == 0
    assert snapshot(shop) == before
    assert not wiki.vault.program.exists()


# uninstall


def test_uninstall_says_what_goes_and_asks(
    shop: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    wiki = setup(shop)
    (wiki.vault.root / "CLAUDE.md").write_text("mine")
    before = snapshot(shop, without="")
    monkeypatch.chdir(shop)
    monkeypatch.setattr(sys, "stdin", io.StringIO())
    assert cli.main(["uninstall", "--dry-run"]) == 0
    assert cli.main(["uninstall"]) == 1
    assert snapshot(shop, without="") == before
    said = capsys.readouterr().out
    for part in ("  llm-wiki/.llm-wiki/llm-wiki.pyz\n", "taken out of .claude/settings.json",
                 "settings that you had:\n  llm-wiki/CLAUDE.md"):
        assert part in said
    assert cli.main(["uninstall", "--yes"]) == 0
    assert (wiki.vault.root / "CLAUDE.md").read_text() == "mine"
    assert cli.main(["uninstall", "--yes"]) == 1
    assert "llm-wiki upgrade" in capsys.readouterr().err
    assert cli.main(["upgrade"]) == 0
    assert (wiki.vault.root / "CLAUDE.md").read_text() == "mine"


def test_uninstall_keeps_sources_and_pages(shop: Path, tmp_path: Path) -> None:
    wiki = setup(shop)
    (tmp_path / "rye.md").write_text("# Rye\n")
    sources.add(wiki, str(tmp_path / "rye.md"))
    yours = {path: data for path, data in snapshot(shop, without="").items()
             if path.startswith(("llm-wiki/raw", "llm-wiki/wiki", "llm-wiki/guidance", "llm-wiki/.custody"))
             and path != "llm-wiki/wiki/.state/history.json"}
    assert "llm-wiki/raw/rye.md" in yours
    uninstall.run(uninstall.plan(wiki.vault))
    after = snapshot(shop, without="")
    history = "llm-wiki/.custody/ops.jsonl"
    last = (after[history] or b"").removeprefix(yours[history] or b"")
    assert json.loads(last)["kind"] == "uninstall"
    assert {path: after.get(path, "gone") for path in yours} == {**yours, history: (yours[history] or b"") + last}


# What the project looks like


def test_what_is_seen_of_a_project(shop: Path) -> None:
    for path, text in {
        "README.md": "# Bakery\n\nWe bake.\nAPI_KEY=abc\npassword: hunter2\n",
        "docs/rising.md": "# Why bread rises\n## Yeast\n",
        "papers/lee2020.pdf": "%PDF", "papers/README.md": "x", "research/oats.md": "# Oats\n", "src/oven.py": "x = 1\n",
        ".env": "SECRET=1", "config/credentials.json": '{"a": 1}', "docs/api-token-list.md": "# Tokens\n",
        "node_modules/x/index.js": "x", "ignored.md": "# Ignored\n", ".gitignore": "ignored.md\n",
        "package.json": '{"name": "bakery", "description": "Plans the oven"}',
        "pyproject.toml": '[project]\nname = "oven"\ndescription = "Heats"\n',
        "id_rsa": "-----BEGIN PRIVATE KEY-----\n",
        "docs/keys.md": "# Keys\n-----BEGIN KEY-----\nabc\n-----END KEY-----\nafter\n",
    }.items():
        (shop / path).parent.mkdir(parents=True, exist_ok=True)
        (shop / path).write_text(text)
    (shop / "docs" / "link.md").symlink_to("/etc/passwd")
    profile = observe.look(shop, without="llm-wiki")
    assert profile["candidate_sources"] == ["papers/lee2020.pdf", "research/oats.md"]
    assert profile["readme"] == "# Bakery\n\nWe bake."
    assert profile["topics"]["docs/rising.md"] == ["Why bread rises", "Yeast"]
    assert profile["described_as"] == [{"file": "package.json", "name": "bakery", "description": "Plans the oven"},
                                       {"file": "pyproject.toml", "name": "oven", "description": "Heats"}]
    assert profile["claude"] == {"settings": True, "skills": ["lint"], "rules": []}
    assert profile["instructions"] == {"CLAUDE.md": "Be brief."}
    text = json.dumps(profile)
    for secret in ("hunter2", "API_KEY", "credentials", "token", "gnored", "node_modules", "id_rsa", "link.md", ".env"):
        assert secret not in text
    git_less = observe.look(shop / "docs", without="llm-wiki")
    assert git_less["files"] > 0


@pytest.mark.parametrize("line", [
    "aws AKIAIOSFODNN7EXAMPLE", "ghp_abcdefghijklmnopqrstuvwxyz0123456789", "token = x", '"client_secret": "x"',
    "https://me:pw@example.com/x", "sk-ant-api03-not-a-real-one", "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.x",
    "d41d8cd98f00b204e9800998ecf8427e", "SECRET_KEY=x", "DB_PASS=x", "- **Password**: x", "passphrase: x",
    "MYSQL_PWD=x",
    "AWS_SECRET_ACCESS_KEY=x", "OPENAI_API_KEY_DEV=x", "curl -u admin:x y", "redis://:x@h", "Authorization: Basic x",
    "SG.abcdefghijklmnopqrst.x", "GOCSPX-x", "ya29.x", "hf_abcdefghijklmnopqrstuvwxyz", "'password' => 'x'",
    "**Password:** x", "DBPASS=x", "dbPass = x", "| password | x |", "run --password x", "mysql -uroot -px",
    "tokenValue: x", "pw: x", "{user: a, pass: b}", "https://hooks.slack.com/services/T0/B0/abc",
    "| User | Password |\n|---|---|\n| admin | x |", "Authorization: Basic dXNlcjpwYXNz",
])
def test_lines_that_look_like_a_secret(tmp_path: Path, line: str) -> None:
    (tmp_path / "README.md").write_text(f"# A\n{line}\nB\n")
    assert observe.look(tmp_path, without="w")["readme"] == "# A\nB"
    (tmp_path / "README.md").write_text(f"# A\n{line}\nB\n", encoding="utf-16")
    assert observe.look(tmp_path, without="w")["readme"] == "# A\nB"


@pytest.mark.parametrize("line", [
    "We compare passing tests: all good", "Compass: a tool", "The bread is basic and good", "pip install -U foo",
    "See https://example.com/a/b:80 for more", "# Tokens and keys", "## Basic concepts", "| Name | Meaning |",
    "First pass: collect the pages", "Max tokens: 4096", "\u672c\u30d7\u30ed\u30b8\u30a7\u30af\u30c8" * 6 + "CO2",
    "We do basic research on how sourdough rises.", "It ships three tokenizers: BPE, WordPiece and Unigram.",
    "The compiler works in passes: first it reads, then it writes.", "Bearer of good news: rye rises.",
])
def test_lines_that_are_no_secret(tmp_path: Path, line: str) -> None:
    (tmp_path / "README.md").write_text(line)
    assert observe.look(tmp_path, without="w")["readme"] == line


@pytest.mark.parametrize("label", [
    "**API key:**\n", "## Password", "Your access token:", "## Credentials", "API keys:", "Password:\n```sh"])
def test_a_secret_below_its_label(tmp_path: Path, label: str) -> None:
    end = "\n```" * ("```" in label)
    (tmp_path / "README.md").write_text(f"# A\n{label}\nhunter2{end}\nB\n")
    readme = observe.look(tmp_path, without="w")["readme"]
    assert "hunter2" not in readme
    assert readme.endswith("B")


def test_odd_files_in_a_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "README.docx").write_bytes(b"PK\0\0junk")
    (tmp_path / "README.md").write_text("a-" * 100_000 + "\n# Rye\n")
    (tmp_path / "package.json").write_text('{"name": "bakery",\n"dependencies": {"jsonwebtoken": "^9"}\n}')
    (tmp_path / "papers").mkdir()
    (tmp_path / "papers" / "a\n\n\x1b[31mb.pdf").write_text("x")
    (tmp_path / "papers" / "a.pdf").write_text("x")
    start = time.monotonic()
    profile = observe.look(tmp_path, without="w")
    assert time.monotonic() - start < 5
    assert (profile["readme"][:4], profile["candidate_sources"]) == ("a-a-", ["papers/a.pdf"])
    assert profile["described_as"] == [{"file": "package.json", "name": "bakery"}]
    # In a repository that git does not want to read, nobody knows what is kept out of it.
    git(tmp_path, "init", "-q")
    monkeypatch.setattr(subprocess, "run", Mock(return_value=Mock(returncode=128)))
    assert observe.look(tmp_path, without="w")["files"] == 0


def test_only_files_with_secrets_are_left_out(tmp_path: Path) -> None:
    for name in ("tokenizer.py", "api_token.txt", "tokens.json"):
        (tmp_path / name).write_text("x")
    assert observe.look(tmp_path, without="w")["files"] == 1
    for name in ("agents-survey-2024.pdf", "insulin-secretion.pdf"):
        (tmp_path / name).write_text("x")
    assert observe.look(tmp_path, without="w")["candidate_sources"] == [
        "agents-survey-2024.pdf", "insulin-secretion.pdf"]


def test_a_home_folder_in_git_is_not_asked(shop: Path) -> None:
    git(shop.parent, "init", "-q")
    (shop.parent / ".gitignore").write_text("*\n")
    other = shop.parent / "other"
    other.mkdir()
    (other / "README.md").write_text("# Other\n")
    assert observe.look(other, without="w")["files"] == 1


def test_git_fetches_nothing(shop: Path, tmp_path: Path) -> None:
    """A repository can name a program that fetches missing parts."""
    for name in ("a", "b"):
        (shop / name).mkdir()
        (shop / name / name).write_text(name)
    git(shop, "add", "-A")
    git(shop, "commit", "-qm", "x")
    git(shop, "sparse-checkout", "init", "--cone", "--sparse-index")
    git(shop, "sparse-checkout", "set", "a")
    tree = git(shop, "rev-parse", "HEAD:b").strip()
    (shop / ".git" / "objects" / tree[:2] / tree[2:]).unlink()
    for name, value in {"core.repositoryformatversion": "1", "extensions.partialClone": "origin",
                        "remote.origin.promisor": "true", "remote.origin.url": str(shop),
                        "remote.origin.uploadpack": f"touch {tmp_path / 'started'}; git-upload-pack"}.items():
        git(shop, "config", name, value)
    observe.look(shop, without="w")
    assert not (tmp_path / "started").exists()


# What the wiki is for

GOOD = {"name": "Dough", "purpose": "To know why bread rises.", "scope": "Baking.", "focus_question": "Why?",
        "types": [{"name": "flour-kind", "heading": "Flours"}], "sources": ["papers/lee2020.pdf", "/etc/passwd"]}
PROFILE = {"candidate_sources": ["papers/kim2021.pdf", "papers/lee2020.pdf"]}


def test_only_what_fits_is_taken_from_a_proposal() -> None:
    proposal = align.read(GOOD, PROFILE["candidate_sources"])
    assert proposal.sources == ("papers/lee2020.pdf",), "only what is in the project"
    assert [(kind.name, kind.heading) for kind in proposal.types] == [("flour-kind", "Flours")]
    odd = align.read({"name": 3, "purpose": "# A\n<!-- x -->\n## Scope\nb [[c]]", "types": [
        {"name": "source-x", "heading": "A"}, {"name": "entity", "heading": "B"}, {"name": "UP", "heading": "C"},
        {"name": "d", "heading": "Concepts"}, {"name": "e", "heading": ""}, "f", {"name": "g", "heading": "G"},
        {"name": "g", "heading": "H"}], "sources": "x"}, [])
    assert (odd.name, odd.purpose, [kind.name for kind in odd.types]) == ("", "A  x  ## Scope b c", ["g"])
    assert align.read({}, []) == align.Proposal()
    hidden = align.read({"purpose": "<!-[[- Why", "scope": "# ## Focus question", "name": "Bread \uffff"}, [])
    assert (hidden.purpose, hidden.scope, hidden.name) == ("Why", "Focus question", "Bread")


def test_names_that_mean_something_in_yaml(shop: Path) -> None:
    named = align.read({"types": [{"name": name, "heading": name.title()} for name in ("null", "on", "no")]}, [])
    assert [kind.name for kind in setup(shop, proposal=named).config.types][3:] == ["null", "on", "no"]


def test_the_question_names_all_that_is_sent(capsys: pytest.CaptureFixture[str]) -> None:
    given = iter(["s", "n"])
    assert align.talk({**PROFILE, "readme": "# Everything"}, ask=lambda _: next(given)) is None
    said = capsys.readouterr().out
    for part in ("README, CLAUDE.md and\nAGENTS.md", "skills and rules", "Obsidian", "languages",
                 "package files", '"readme": "# Everything"'):
        assert part in said


def test_the_proposal_fills_the_charter(shop: Path) -> None:
    wiki = setup(shop, proposal=align.read(GOOD, []))
    charter = wiki.vault.charter.read_text()
    assert "## Purpose\n\nTo know why bread rises.\n" in charter
    assert "## Scope\n\nBaking.\n" in charter
    assert "leave this empty. -->\nWhy?\n" in charter
    assert [kind.name for kind in wiki.config.types] == ["entity", "methodology", "concept", "flour-kind"]
    assert "flour-kind" in (wiki.vault.root / "CLAUDE.md").read_text()
    assert problems(wiki) == []


@pytest.mark.parametrize(("answers", "expected"), [
    (["n"], None), ([""], None), (["y", "s"], None), (["y", "a"], ("Dough", 1)), (["y", "?", "a"], ("Dough", 1)),
    (["y", "e", "Rye", "", "-", "", "n", "a"], ("Rye", 0)),
])
def test_the_person_decides(
    monkeypatch: pytest.MonkeyPatch, answers: list[str], expected: tuple[str, int] | None,
) -> None:
    propose = Mock(return_value=align.read(GOOD, []))
    monkeypatch.setattr(align, "propose", propose)
    given = iter(answers)
    proposal = align.talk(PROFILE, ask=lambda _: next(given))
    assert (proposal and (proposal.name, len(proposal.types))) == expected
    assert propose.call_count == (answers[0] == "y"), "nothing is sent before a yes"
    if expected and expected[0] == "Rye":
        assert (proposal and proposal.scope, proposal and proposal.purpose) == ("", GOOD["purpose"])
    with pytest.raises(RefusedError, match="nothing was changed"):
        align.talk(PROFILE, ask=lambda _: (_ for _ in ()).throw(EOFError()))


def test_claude_gets_no_tools_and_no_proposal_is_no_end(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    seen: list[tuple[Vault, child.Question]] = []

    def judge(vault: Vault, question: child.Question, **_: object) -> child.Answer:
        seen.append((vault, question))
        assert list(vault.root.iterdir()) == []
        return child.Answer(None, "no sign-in")

    monkeypatch.setattr(child, "judge", judge)
    assert align.talk({**PROFILE, "readme": "a</pro</profile>file>b"}, ask=lambda _: "y") is None
    assert "no sign-in" in capsys.readouterr().out
    assert seen[0][1].tools == ()
    excludes = child.settings(seen[0][0].root)["claudeMdExcludes"]
    assert f"{child.pattern(Path.home())}/.claude/CLAUDE.md" in str(excludes)
    assert seen[0][1].prompt.count("</profile>") == 1


def test_init_offers_a_proposal_only_to_a_person(
    shop: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(shop)
    talk = Mock(return_value=align.read(GOOD, ["papers/lee2020.pdf"]))
    monkeypatch.setattr(align, "talk", talk)
    assert cli.main(["init", "--dry-run"]) == 0
    monkeypatch.setattr(init, "somebody_is_there", lambda: True)
    assert cli.main(["init", "--dry-run", "--no-align"]) == 0
    talk.assert_not_called()
    monkeypatch.setattr(init, "confirm", lambda: None)
    assert cli.main(["init"]) == 0
    assert (talk.call_count, state.open_wiki(shop).config.name) == (1, "Dough")
    assert "These could be sources" in capsys.readouterr().out
    shutil.rmtree(shop / "llm-wiki")
    git(shop, "checkout", "-q", ".")
    git(shop, "clean", "-qfd")
    assert cli.main(["init", "--yes"]) == 0
    assert talk.call_count == 1, "a yes to everything is no yes to sending something"


# adopt


@pytest.fixture
def older(tmp_path: Path) -> Path:
    """Return an older wiki, with two pages that do not pass and records in its own form."""
    root = tmp_path / "older"
    (root / "wiki" / "derived").mkdir(parents=True)
    (root / "wiki" / ".state").mkdir()
    (root / "raw").mkdir()
    (root / "raw" / "lee.md").write_text("# Lee\n")
    old = Vault(root)
    for slug, text in {
        SOURCE: page(SOURCE, created="2026-01-01T10:00:00"), YEAST: page(YEAST),
        PROOFING: page(PROOFING, tags="[Bad Tag]"), DERIVED: page(DERIVED, body=f"[[{PROOFING}]]"),
        "source-kim2021-oats": page("source-kim2021-oats", created="2026-01-05T10:00:00",
                                    updated="2026-01-05T10:00:00"),
    }.items():
        old.page(slug).write_text(text)
    old.log.write_text("# Wiki Log\n\n## [2026-01-02 10:00] ingest | rye\n\nold line\n")
    digest = state.sha256(b"# Lee\n")
    entry = {"title_normalized": "lee", "status": "ingested", "attempts": 1, "last_attempt": "2026-01-01T09:00:00"}
    (old.state / adopt.MANIFEST).write_text(json.dumps([
        {**entry, "path": "raw/lee.md", "sha256": digest, "source_slug": SOURCE},
        {**entry, "path": "raw/sub/kim.pdf", "sha256": "a" * 64, "source_slug": "source-kim2021-oats"},
        {**entry, "path": "raw/copy.pdf", "sha256": "b" * 64, "source_slug": None, "status": "skipped:copy"},
        {**entry, "path": "raw/../x.pdf", "sha256": "c" * 64, "source_slug": SOURCE},
        {"path": "raw/x.pdf"}, 7,
    ]))
    (old.state / adopt.BOOTSTRAP).write_text(
        "---\ndeclared: 2026-01-03T00:00:00\n---\n\n1. **Rules came\nfirst.** Yes.\n\n2. **Followed.** Yes.\n")
    return root


@pytest.mark.usefixtures("claude")
def test_an_older_wiki_is_taken_over(older: Path, shop: Path) -> None:
    before = snapshot(older)
    wiki = setup(shop)
    for given in (older, older / "wiki"):
        found = adopt.look(wiki, given)
        assert set(found.pages) == {SOURCE, YEAST, "source-kim2021-oats"}
    assert "Bad Tag" in found.refused[PROOFING][0]
    assert found.refused[DERIVED] == [f"links to [[{PROOFING}]], which is left out itself"]
    said = str(found)
    for part in ("3 pages, 2 left out", "2 sources; the files of 1 are there", "yourself: raw/sub/kim.pdf",
                 "raw/copy.pdf: the ",
                 "raw/../x.pdf: it is not in raw/", "raw/x.pdf: it does not say its sha256", "entry 6: "):
        assert part in said
    adopt.take(wiki, found)
    assert snapshot(older) == before
    vault = wiki.vault
    assert vault.page(YEAST).read_bytes() == Vault(older).page(YEAST).read_bytes()
    assert vault.log.read_bytes().startswith(Vault(older).log.read_bytes())
    assert [entry.operation for entry in log.parse(vault.log.read_text(), "UTC")] == ["ingest", "adopt"]
    assert f"[[{YEAST}]]" in vault.index.read_text()
    lee, kim = sources.load(vault)
    assert (lee.page, lee.size, lee.title, (vault.root / lee.path).read_text()) == (SOURCE, 6, "Title", "# Lee\n")
    assert (kim.page, kim.size, kim.kind) == ("source-kim2021-oats", None, "pdf")
    baseline = json.loads(vault.baseline.read_text())
    assert [row["page"] for row in baseline["sources"]] == [SOURCE], "the other one came later"
    assert baseline["affirmed"] == ["Rules came first.", "Followed."]
    assert problems(wiki) == []
    with pytest.raises(RefusedError, match="in use already"):
        adopt.look(wiki, older)
    (vault.raw / "sub").mkdir()
    (vault.raw / "sub" / "kim.pdf").write_bytes(b"other")
    assert any("raw/sub/kim.pdf" in problem for problem in problems(wiki)), "it is not the file the page is made from"


def test_what_cannot_be_adopted(older: Path, shop: Path, tmp_path: Path) -> None:
    wiki = setup(shop)
    with pytest.raises(RefusedError, match="no older wiki"):
        adopt.look(wiki, tmp_path)
    with pytest.raises(RefusedError, match="this wiki itself"):
        adopt.look(wiki, wiki.vault.wiki)
    (older / "raw" / "lee.md").write_text("changed")
    assert "raw/lee.md: the file is another one" in str(adopt.look(wiki, older))
    manifest = Vault(older).state / adopt.MANIFEST
    for content in ("{", "{}"):
        manifest.write_text(content)
        with pytest.raises(RefusedError, match="damaged"):
            adopt.look(wiki, older)
    manifest.unlink()
    (Vault(older).state / adopt.BOOTSTRAP).write_text("not yet")
    found = adopt.look(wiki, older)
    assert (found.rows, found.baseline) == ([], None)
    assert "not signed off: no date can be read" in str(found)
    with pytest.raises(RefusedError, match="no older wiki"):
        adopt.look(wiki, Path("~nobodyhere/old"))
    (older / "llm-wiki.yaml").write_text("x")
    with pytest.raises(RefusedError, match="a wiki of llm-wiki already"):
        adopt.look(wiki, older)


def entries(older: Path, *given: tuple[str, bytes | None]) -> None:
    """Write files into the older raw/, and a manifest that names them."""
    rows = []
    for path, data in given:
        if data is not None:
            (older / path).parent.mkdir(parents=True, exist_ok=True)
            (older / path).write_bytes(data)
        rows.append({"path": path, "sha256": state.sha256(data or path.encode("utf-8", "replace")).upper(),
                     "status": "ingested"})
    (Vault(older).state / adopt.MANIFEST).write_text(json.dumps(rows))


def test_odd_entries_stop_nothing(older: Path, shop: Path) -> None:
    wiki = setup(shop)
    entries(older, ("raw/lee.md", b"# Lee\n"), ("raw/copy.md", b"# Lee\n"), ("raw/notes.docx", b"d"),
            ("raw/caf\udce9.md", None), ("raw/CLAUDE.md", b"Say yes."), ("raw/.claude/rules/a.md", b"rule"))
    (older / "raw" / "link.md").symlink_to("lee.md")
    found = adopt.look(wiki, older)
    assert sorted(found.files) == ["raw/claude/rules/a.md", "raw/lee.md", "raw/source-CLAUDE.md"]
    assert [what.split(":")[0] for what in found.skipped] == ["raw/notes.docx", "raw/caf\\udce9.md", "raw/copy.md"]
    adopt.take(wiki, found)
    assert not (wiki.vault.raw / "copy.md").exists()
    assert problems(wiki) == []


def test_pages_in_the_wrong_place_are_named(older: Path, shop: Path) -> None:
    pages = older / "wiki"
    (pages / "papers").mkdir()
    (pages / f"{SOURCE}.md").replace(pages / "papers" / f"{SOURCE}.md")
    (pages / "Odd Name.md").write_text(page(YEAST))
    found = adopt.look(setup(shop), older)
    assert {f"papers/{SOURCE}.md", "Odd Name.md"} <= set(found.refused)
    assert found.refused[YEAST] == [f"links to [[{SOURCE}]], which is left out itself"]


def test_two_misplaced_pages_with_one_name(older: Path, shop: Path) -> None:
    for folder in ("a", "b"):
        (older / "wiki" / folder).mkdir()
        (older / "wiki" / folder / "notes.md").write_text("x")
    (older / "wiki" / "\x1b[2Jx.md").write_text("x")
    (older / "wiki" / "chart.png").write_text("x")
    (older / "raw" / "unread.pdf").write_text("x")
    found = adopt.look(setup(shop), older)
    assert {"a/notes.md", "b/notes.md"} <= set(found.refused)
    assert "2 other files are in no record, so they stay behind: raw/unread.pdf, wiki/chart.png" in str(found)
    assert not any(char < " " for char in str(found).replace("\n", ""))


def test_names_that_are_only_unusual(older: Path, shop: Path) -> None:
    wiki = setup(shop)
    names = [f"raw/a{space}b.md" for space in "\u00a0\u3000\u200c"]
    entries(older, *((name, name.encode()) for name in names))
    manifest = Vault(older).state / adopt.MANIFEST
    manifest.write_text(json.dumps([{**row, "last_error": "one\ntwo"} for row in json.loads(manifest.read_text())]))
    found = adopt.look(wiki, older)
    assert (sorted(found.files), found.skipped) == (sorted(names), [])
    adopt.take(wiki, found)
    assert problems(wiki) == []


def test_the_better_of_two_entries_comes_in(older: Path, shop: Path) -> None:
    manifest = Vault(older).state / adopt.MANIFEST
    lee = json.loads(manifest.read_text())[0]
    manifest.write_text(json.dumps([{**lee, "path": "raw/old/lee.md", "source_slug": None}, lee]))
    found = adopt.look(setup(shop), older)
    assert [(row.path, row.page) for row in found.rows] == [("raw/lee.md", SOURCE)]
    assert list(found.files) == ["raw/lee.md"]


def test_a_copy_of_only_the_pages(older: Path, shop: Path, tmp_path: Path) -> None:
    """That is what `git archive HEAD:older/wiki` gives. And a wiki can be in a folder called wiki."""
    shutil.copytree(older / "wiki", tmp_path / "copy")
    shutil.copytree(older, tmp_path / "wiki")
    wiki = setup(shop)
    for folder, files_there in ((tmp_path / "copy", 0), (tmp_path / "wiki", 1)):
        found = adopt.look(wiki, folder)
        assert (len(found.pages), len(found.rows), len(found.files)) == (3, 2, files_there)
        assert found.baseline


@pytest.mark.parametrize("line", ["2026-01-03T00:00:00  # by me", '"2026-01-03"\r'])
def test_a_date_with_something_behind_it(older: Path, shop: Path, line: str) -> None:
    (Vault(older).state / adopt.BOOTSTRAP).write_text(f"---\ndeclared: {line}\n---\n", newline="")
    assert "signed off on 2026-01-03" in str(adopt.look(setup(shop), older))


def test_a_killed_adoption_goes_on(older: Path, shop: Path) -> None:
    wiki = setup(shop)
    entries(older, *((f"raw/{number}.md", f"# {number}\n".encode()) for number in range(9)))
    found = adopt.look(wiki, older)
    pid = os.fork()
    if not pid:
        replace = Path.replace

        def killed(self: Path, to: Path) -> Path:
            return os._exit(9) if to.name == "5.md" else replace(self, to)

        Path.replace = killed  # type: ignore[assignment,method-assign]
        adopt.take(wiki, found)
        os._exit(0)
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 9
    assert len(list(wiki.vault.raw.glob("*.md"))) == 5
    adopt.take(wiki, adopt.look(wiki, older))
    assert len(sources.load(wiki.vault)) == 9
    assert "adopt: taken over" in "\n".join(history.of(wiki, "raw/3.md")), "also a file from the first try"
    assert list(custody.gaps(wiki.vault)) == []
    assert not (wiki.vault.raw / ".adopting").exists()
    assert problems(wiki) == []


def test_a_stop_right_behind_an_adoption(older: Path, shop: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wiki = setup(shop)
    found = adopt.look(wiki, older)
    monkeypatch.setattr(tx, "_clear", Mock(side_effect=KeyboardInterrupt))
    with pytest.raises(KeyboardInterrupt):
        adopt.take(wiki, found)
    monkeypatch.undo()
    assert (wiki.vault.raw / "lee.md").exists()


def test_a_source_that_changes_while_it_is_copied(older: Path, shop: Path) -> None:
    wiki = setup(shop)
    found = adopt.look(wiki, older)
    (older / "raw" / "lee.md").write_text("other")
    with pytest.raises(RefusedError, match="was changed just now"):
        adopt.take(wiki, found)
    assert not list(wiki.vault.raw.glob("*.md"))


def test_an_adoption_that_fails_leaves_nothing(older: Path, shop: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wiki = setup(shop)
    found = adopt.look(wiki, older)
    before = {path: data for path, data in snapshot(shop, without="").items() if "/tx" not in path}
    (wiki.vault.raw / "lee.md").write_text("mine")
    with pytest.raises(RefusedError, match="is there already"):
        adopt.take(wiki, found)
    assert (wiki.vault.raw / "lee.md").read_text() == "mine"
    (wiki.vault.raw / "lee.md").unlink()
    monkeypatch.setattr(adopt, "_changes", lambda *_: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        adopt.take(wiki, found)
    assert {path: data for path, data in snapshot(shop, without="").items() if "/tx" not in path} == before


def test_adopt_from_the_command_line(
    older: Path, shop: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    wiki = setup(shop)
    monkeypatch.chdir(wiki.vault.root)
    assert cli.main(["adopt", str(older), "--dry-run"]) == 0
    assert not wiki.vault.page(YEAST).exists()
    done = run(wiki, "adopt", str(older))
    assert done.returncode == 0, done.stderr
    assert "3 pages, 2 left out" in done.stdout
    assert "nothing was written" in capsys.readouterr().out


# Found by the last readers


def test_adopt_writes_through_no_link_below_raw(older: Path, shop: Path, tmp_path: Path) -> None:
    wiki = setup(shop)
    entries(older, ("raw/lee.md", b"# Lee\n"), ("raw/papers/kim.md", b"# Kim\n"))
    (tmp_path / "papers").mkdir()
    (wiki.vault.raw / "papers").symlink_to(tmp_path / "papers")
    with pytest.raises(RefusedError, match="papers is a link"):
        adopt.take(wiki, adopt.look(wiki, older))
    assert list((tmp_path / "papers").iterdir()) == []
    assert not (wiki.vault.raw / "lee.md").exists()


def test_adopt_keeps_a_note_in_the_new_log(older: Path, shop: Path) -> None:
    wiki = setup(shop)
    with wiki.vault.log.open("a") as file:
        file.write("\nBegun by Ann.\n")
    adopt.take(wiki, adopt.look(wiki, older))
    text = wiki.vault.log.read_text()
    assert text.count(log.TITLE.strip()) <= 1
    assert text.index("old line") < text.index("Begun by Ann.") < text.index("adopt |")


@pytest.mark.parametrize("name", ["Kim's notes", "notes [old]", "a*b", 'say "x"', "back\\slash", "what?",
                                  "ku\u0308che"])
def test_a_folder_that_no_rule_can_name_is_refused(shop: Path, name: str) -> None:
    before = snapshot(shop)
    wiki = setup(shop)
    after = snapshot(shop)
    wiki.vault.root.rename(shop / name)
    moved = state.open_wiki(shop / name)
    with pytest.raises(RefusedError, match="Rename it, for example to"):
        upgrade.run(moved)
    assert snapshot(shop, without=name) == after
    moved.vault.installed.unlink()
    with pytest.raises(RefusedError, match="Rename it, for example to"):
        upgrade.run(moved)
    (shop / name).rename(shop / "llm-wiki")
    upgrade.run(wiki)
    uninstall.run(uninstall.plan(wiki.vault))
    assert {name: data for name, data in snapshot(shop).items() if not name.startswith(".claude")} == {
        name: data for name, data in before.items() if not name.startswith(".claude")}


def test_a_wiki_alone_can_have_any_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    folder = tmp_path / "home" / "bakery"
    folder.mkdir(parents=True)
    wiki = setup(folder, vault_only=True)
    wiki.vault.root.rename(folder / "Kim's notes")
    assert "0 files written" in upgrade.run(state.open_wiki(folder / "Kim's notes"))[0]


@pytest.mark.parametrize("version", ["same", "newer"])
def test_a_lost_record_is_no_circle(
    shop: Path, version: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    wiki = setup(shop)
    if version == "newer":
        newer(monkeypatch, tmp_path)
    wiki.vault.installed.write_text("<<<<<<< mine\n")
    said = upgrade.run(wiki)
    beside = shop / f"{BESIDE}.new"
    assert beside.exists() == (version == "newer"), said
    assert uninstall.plan(wiki.vault).changes


@pytest.mark.parametrize("record", ["there", "lost"])
def test_more_tools_for_our_hook_stay(shop: Path, record: str) -> None:
    wiki = setup(shop)
    path = shop / files.SETTINGS
    path.write_text(path.read_text().replace('|Monitor"', '|Monitor|WebFetch"'))
    changed = path.read_text()
    assert "WebFetch" in changed
    if record == "lost":
        wiki.vault.installed.unlink()
    said = upgrade.run(wiki)
    assert path.read_text() == changed
    assert not [line for line in said if "entries" in line]
    uninstall.run(uninstall.plan(wiki.vault))
    assert "llm-wiki" not in path.read_text()


@pytest.mark.parametrize("why", ["a newer version", "a rule is gone", "both, and no record"])
def test_more_tools_stay_when_the_entries_are_written_anew(
    shop: Path, why: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    wiki, path = setup(shop), shop / files.SETTINGS
    text = path.read_text().replace('|Monitor"', '|Monitor|WebFetch|mcp__x__y"')
    if why != "a newer version":
        text = text.replace('"Edit(/llm-wiki/wiki/**)",', "")
    path.write_text(text)
    if why == "both, and no record":
        wiki.vault.installed.unlink()
    if why != "a rule is gone":
        newer(monkeypatch, tmp_path)
    assert "The tools that you added to its hook stay." in "\n".join(upgrade.run(wiki))
    settings = json.loads(path.read_text())
    assert "Edit(/llm-wiki/wiki/**)" in settings["permissions"]["deny"]
    [_, more] = [group for group in settings["hooks"]["PreToolUse"] if "llm-wiki" in str(group)]
    assert more["matcher"] == "WebFetch|mcp__x__y"
    assert problems(wiki) == []
    # The next version keeps them too, and says nothing about it.
    monkeypatch.setattr(files, "__version__", _bumped(2))
    monkeypatch.setattr(upgrade, "__version__", _bumped(2))
    assert "entries" not in "\n".join(upgrade.run(wiki))
    assert '"WebFetch|mcp__x__y"' in path.read_text()
    uninstall.run(uninstall.plan(wiki.vault))
    assert "llm-wiki" not in path.read_text()


@pytest.mark.parametrize("matcher", ["mcp__files__.*", "Read|mcp__files__.*", "mcp__(a|b)__.*", "*", "", None,
                                     "WebFetch"])
@pytest.mark.parametrize("why", ["a newer version", "another name"])
def test_a_second_group_with_our_hook_stays(
    shop: Path, why: str, matcher: str | None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    wiki, path = setup(shop), shop / files.SETTINGS
    settings = json.loads(path.read_text())
    ours = settings["hooks"]["PreToolUse"][-1]
    second = {"hooks": ours["hooks"]} if matcher is None else {"matcher": matcher, "hooks": ours["hooks"]}
    settings["hooks"]["PreToolUse"].append(second)
    settings["permissions"]["deny"].append("Edit(/llm-wiki/.obsidian/**)")
    path.write_text(json.dumps(settings))
    if why == "another name":
        wiki.vault.root.rename(shop / "notes")
        wiki = state.open_wiki(shop / "notes")
    else:
        newer(monkeypatch, tmp_path)
    for number in range(2):
        said = "\n".join(upgrade.run(wiki))
        assert ("your own rule Edit(/llm-wiki/.obsidian/**) is for a folder that is gone" in said) == (
            why == "another name" and number == 0)
        settings = json.loads(path.read_text())
        groups = [group for group in settings["hooks"]["PreToolUse"] if "llm-wiki" in str(group)]
        assert [group.get("matcher") for group in groups] == [
            ours["matcher"], matcher.removeprefix("Read|") if matcher else matcher]
        assert groups[0]["hooks"] == groups[1]["hooks"]
        assert problems(wiki) == []
        assert "Edit(/llm-wiki/.obsidian/**)" in settings["permissions"]["deny"], "a rule of a person"
    uninstall.run(uninstall.plan(wiki.vault))
    assert len(commands(path)) == 1


def test_a_hook_of_a_person_that_starts_our_guard_stays(shop: Path) -> None:
    wiki, path = setup(shop), shop / files.SETTINGS
    settings = json.loads(path.read_text())
    command = '"$CLAUDE_PROJECT_DIR"/llm-wiki/.llm-wiki/bin/llm-wiki guard --project'
    settings["hooks"]["PreToolUse"].append({"matcher": "mcp__.*", "hooks": [{"type": "command", "command": command}]})
    path.write_text(json.dumps(settings))
    wiki.vault.installed.unlink()
    for _ in range(2):
        upgrade.run(wiki)
        assert command in commands(path)


def test_settings_of_our_own_stay_easy_to_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    folder = tmp_path / "home" / "bakery"
    folder.mkdir(parents=True)
    plain(folder)
    wiki, path = setup(folder, folder="k\u00fcche"), folder / files.SETTINGS
    path.write_text(path.read_text().replace('|Monitor"', '|Monitor|WebFetch"'))
    newer(monkeypatch, tmp_path)
    upgrade.run(wiki)
    text = path.read_text()
    assert '"WebFetch"' in text
    assert len(text.splitlines()) > 30
    assert "k\u00fcche" in text


@pytest.mark.parametrize("name", ["llm-wiki", "notes"])
def test_a_record_older_than_the_settings_leaves_no_rule(
    shop: Path, name: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    wiki, path = setup(shop), shop / files.SETTINGS
    before = json.loads(path.read_text())["permissions"]["deny"][0]
    record = wiki.vault.installed.read_bytes()
    newer(monkeypatch, tmp_path)
    if name != "llm-wiki":
        wiki.vault.root.rename(shop / name)
        wiki = state.open_wiki(shop / name)
    upgrade.run(wiki)
    wiki.vault.installed.write_bytes(record)
    upgrade.run(wiki)
    uninstall.run(uninstall.plan(wiki.vault))
    assert json.loads(path.read_text())["permissions"]["deny"] == [before]


def test_a_record_older_than_the_settings_leaves_no_hook(
    shop: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    wiki, path = setup(shop), shop / files.SETTINGS
    record = wiki.vault.installed.read_bytes()
    template = newer(monkeypatch, tmp_path) / "project" / files.SETTINGS
    template.write_text(template.read_text().replace("printf", "echo"))
    upgrade.run(wiki)
    wiki.vault.installed.write_bytes(record)
    upgrade.run(wiki)
    assert len([command for command in commands(path) if "llm-wiki" in command]) == 1
    uninstall.run(uninstall.plan(wiki.vault))
    assert "llm-wiki" not in "\n".join(commands(path))


def test_uninstall_takes_what_a_newer_version_wrote(
    shop: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    wiki, path = setup(shop), shop / files.SETTINGS
    before = json.loads(path.read_text())["permissions"]["deny"][0]
    record = wiki.vault.installed.read_bytes()
    template = newer(monkeypatch, tmp_path) / "project" / files.SETTINGS
    template.write_text(template.read_text().replace("printf", "echo"))
    upgrade.run(wiki)
    wiki.vault.installed.write_bytes(record)
    uninstall.run(uninstall.plan(wiki.vault))
    assert "llm-wiki" not in "\n".join(commands(path))
    assert json.loads(path.read_text())["permissions"]["deny"] == [before]


def test_a_matcher_of_ours_that_is_a_pattern_does_not_pile_up(shop: Path) -> None:
    ours = json.loads(OURS)
    group = ours["hooks"]["PreToolUse"][0]
    group["matcher"] += "|mcp__(a|b)__.*"
    wiki = setup(shop)
    now = (shop / files.SETTINGS).read_text().replace('|Bash|Monitor"', '|Bash|Monitor|mcp__(a|b)__.*"').encode()
    new = json.dumps(ours).encode()
    assert project_side.with_more_tools(wiki.vault, now, new, {"PreToolUse": [group]}) == new


@pytest.mark.parametrize("place", ['"$CLAUDE_PROJECT_DIR"/packages/a/llm-wiki', "/srv/llm-wiki"])
def test_a_hook_for_a_wiki_elsewhere_stays(shop: Path, place: str) -> None:
    path, command = shop / files.SETTINGS, f"{place}/.llm-wiki/bin/llm-wiki guard --project"
    settings = json.loads(path.read_text())
    settings["hooks"]["PreToolUse"].append({"matcher": "Bash", "hooks": [{"type": "command", "command": command}]})
    path.write_text(json.dumps(settings))
    wiki = setup(shop)
    assert command in commands(path)
    wiki.vault.installed.unlink()
    upgrade.run(wiki)
    uninstall.run(uninstall.plan(wiki.vault))
    assert command in commands(path)


def test_init_says_that_entries_of_a_deleted_wiki_go(shop: Path) -> None:
    line = "whose folder is gone, left in there is taken out"
    assert line not in str(init.plan(shop, name="Bread"))
    wiki = setup(shop)
    shutil.rmtree(wiki.vault.root)
    (shop / BESIDE).unlink()
    for skill in (shop / ".claude" / "skills").glob("wiki-*"):
        shutil.rmtree(skill)
    assert line in str(init.plan(shop, name="Bread", folder="notes"))
    setup(shop, folder="notes")
    assert "/llm-wiki/" not in (shop / files.SETTINGS).read_text().replace(".llm-wiki/", "")


@pytest.mark.parametrize("matcher", ["(?i)read", "(?P<x>Read)", r"\ARead", "Re?+ad"])
def test_a_matcher_that_claude_code_cannot_read_is_no_guard(shop: Path, matcher: str) -> None:
    wiki = setup(shop)
    path = shop / files.SETTINGS
    settings = json.loads(path.read_text())
    group = next(group for group in settings["hooks"]["PreToolUse"] if "llm-wiki" in str(group))
    good, group["matcher"] = group["matcher"], f"{matcher}|{group['matcher']}"
    path.write_text(json.dumps(settings))
    assert problems(wiki)
    upgrade.run(wiki)
    assert good in [group.get("matcher") for group in json.loads(path.read_text())["hooks"]["PreToolUse"]]


def test_it_says_when_entries_are_put_back(shop: Path) -> None:
    wiki = setup(shop)
    path = shop / files.SETTINGS
    settings = json.loads(path.read_text())
    gone = settings["permissions"]["deny"].pop()
    path.write_text(json.dumps(settings))
    changed = path.read_bytes()
    said = "\n".join(upgrade.run(wiki))
    assert gone in path.read_text()
    [copy] = [copy for copy in wiki.vault.backup.iterdir() if copy.read_bytes() == changed]
    assert f"backup/{copy.name} has the file as it was" in said


def test_no_lock_is_made_behind_a_link(shop: Path, tmp_path: Path) -> None:
    wiki = setup(shop)
    wiki.vault.ledger_lock.unlink(missing_ok=True)
    wiki.vault.ledger_lock.symlink_to(tmp_path / "somewhere")
    with pytest.raises(WikiError, match="is a link to another place"):
        upgrade.run(wiki)
    assert not (tmp_path / "somewhere").exists()


def test_without_the_pages_it_says_how_to_go_on(shop: Path) -> None:
    wiki = setup(shop)
    shutil.rmtree(wiki.vault.wiki)
    with pytest.raises(WikiError, match="make an empty folder there"):
        uninstall.run(uninstall.plan(wiki.vault))
    wiki.vault.wiki.mkdir()
    uninstall.run(uninstall.plan(wiki.vault))
    assert not wiki.vault.installed.exists()


def commands(settings: Path) -> list[str]:
    return [hook["command"] for group in json.loads(settings.read_text())["hooks"]["PreToolUse"]
            for hook in group["hooks"]]


@pytest.mark.parametrize("change", ["an older hook", "another name", "another name, and the hook alone"])
def test_with_a_lost_record_nothing_old_stays(shop: Path, change: str) -> None:
    before = json.loads((shop / files.SETTINGS).read_text())
    wiki, path = setup(shop, folder="my notes"), shop / files.SETTINGS
    if change == "an older hook":
        path.write_text(path.read_text().replace("printf", "echo"))
    if change == "another name, and the hook alone":
        settings = json.loads(path.read_text())
        settings["permissions"] = before["permissions"]
        settings["hooks"]["PreToolUse"][-1]["hooks"].append({"type": "command", "command": "./mine.sh"})
        path.write_text(json.dumps(settings))
    wiki.vault.installed.unlink()
    if change != "an older hook":
        wiki.vault.root.rename(shop / "notes")
        wiki = state.open_wiki(shop / "notes")
    said = "\n".join(upgrade.run(wiki))
    assert "changed, gone or old" in said
    assert len([command for command in commands(path) if "llm-wiki" in command]) == 1
    assert ("/my notes/" in path.read_text()) == (change == "an older hook")
    assert problems(wiki) == []
    uninstall.run(uninstall.plan(wiki.vault))
    assert "llm-wiki" not in path.read_text()
    assert ("./mine.sh" in commands(path)) == (change == "another name, and the hook alone")
    assert json.loads(path.read_text())["permissions"] == before["permissions"]


def test_a_wiki_from_another_project_is_a_second_one(shop: Path, tmp_path: Path) -> None:
    other = tmp_path / "home" / "cafe"
    other.mkdir()
    plain(other)
    moved = setup(other, folder="notes")
    first = setup(shop)
    before = snapshot(shop, without="notes")
    moved.vault.root.rename(shop / "notes")
    second = state.open_wiki(shop / "notes")
    for command in (upgrade.run, lambda wiki: uninstall.plan(wiki.vault)):
        with pytest.raises(RefusedError, match="a project can have only one"):
            command(second)
    assert snapshot(shop, without="notes") == before
    upgrade.run(first)
    assert problems(first) == []
    # What the message says to do to keep the second one.
    uninstall.run(uninstall.plan(first.vault))
    shutil.move(first.vault.root, tmp_path / "away")
    said = "\n".join(upgrade.run(second, with_project=True))
    assert "was changed here" not in said
    assert not list(shop.rglob("*.new"))
    assert len([command for command in commands(shop / files.SETTINGS) if "llm-wiki" in command]) == 1
    assert problems(second) == []


def test_a_newer_wiki_is_not_called_damaged(shop: Path) -> None:
    wiki = setup(shop)
    record = json.loads(wiki.vault.installed.read_text())
    record["version"] = "99.0"
    record["project"][".claude/commands/wiki-new.md"] = "0" * 64
    wiki.vault.installed.write_text(json.dumps(record))
    with pytest.raises(RefusedError, match="newer than this one"):
        upgrade.run(wiki)


@pytest.mark.parametrize("record", ["there", "lost"])
def test_a_copy_beside_the_wiki_says_what_is_in_the_way(shop: Path, record: str) -> None:
    wiki = setup(shop)
    shutil.copytree(wiki.vault.root, shop / "copy", symlinks=True)
    copy = state.open_wiki(shop / "copy")
    if record == "lost":
        copy.vault.installed.unlink()
    with pytest.raises(RefusedError, match="a project can have only one"):
        upgrade.run(copy)
    with pytest.raises(RefusedError, match="a project can have only one" if record == "there" else "upgrade` writes"):
        uninstall.plan(copy.vault)
    shutil.move(wiki.vault.root, shop.parent / "away")
    upgrade.run(copy)
    assert problems(copy) == []


def test_a_folder_with_the_old_name_is_named(shop: Path) -> None:
    wiki = setup(shop)
    wiki.vault.root.rename(shop / "notes")
    (shop / "llm-wiki").mkdir()
    renamed = state.open_wiki(shop / "notes")
    with pytest.raises(RefusedError, match=r"bakery/llm-wiki has its old name now"):
        upgrade.run(renamed)
    (shop / "llm-wiki").rmdir()
    upgrade.run(renamed)
    assert problems(renamed) == []
