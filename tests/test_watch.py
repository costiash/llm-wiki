"""The look after each command: what somebody else changed is said once, and what the tool did is no news."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import DONE, page, run

from llm_wiki import clock, keeper, state, tx, watch
from llm_wiki import hook as hooks
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.install import doctor, files, init, uninstall, upgrade
from llm_wiki.paths import Vault
from llm_wiki.protocol import MARK
from llm_wiki.state import Wiki
from llm_wiki.tx import Change

RYE = "concept-2026-05-01-rye"
LIVE = f"wiki/{RYE}.md"


@pytest.fixture
def wiki(installed: Wiki, tmp_path: Path) -> Wiki:
    """A fresh wiki with one page and one source, after the first command of a session."""
    write(installed, RYE, page(RYE))
    (tmp_path / "bread.md").write_text("# Bread\n\nRye is slow.\n")
    assert run(installed, "add", str(tmp_path / "bread.md")).returncode == 0
    command(installed, "true")
    return installed


def write(wiki: Wiki, slug: str, text: str | None) -> None:
    path = wiki.vault.page(slug)
    with tx.writing(wiki.vault) as writer:
        writer.apply({path: Change(state.read_bytes(path), None if text is None else text.encode())}, DONE)


def hook(wiki: Wiki, event: str, call: dict[str, Any], *, project: bool = False) -> dict[str, Any]:
    """Run the hook out of the settings, the way Claude Code does."""
    root = wiki.vault.root.parent if project else wiki.vault.root
    [group] = json.loads((root / files.SETTINGS).read_text())["hooks"][event]
    done = subprocess.run(["/bin/sh", "-c", group["hooks"][0]["command"]], capture_output=True, text=True, check=True,
                          input=json.dumps({"hook_event_name": event, "cwd": str(root), **call}), cwd=root,
                          env={**os.environ, "CLAUDE_PROJECT_DIR": str(root)})
    answer: dict[str, Any] = json.loads(done.stdout)
    return answer


def command(wiki: Wiki, text: str, *, project: bool = False) -> str:
    """Run a command between the two hooks, as if the guard had not understood it, and return what is said after it."""
    call = {"tool_name": "Bash", "tool_input": {"command": "true"}}
    hook(wiki, "PreToolUse", call, project=project)
    failed = subprocess.run(["/bin/sh", "-c", text], cwd=wiki.vault.root, check=False, capture_output=True).returncode
    event = "PostToolUseFailure" if failed else "PostToolUse"
    answer = hook(wiki, event, call, project=project)
    if not answer:
        return ""
    assert answer["hookSpecificOutput"]["hookEventName"] == event
    assert answer["systemMessage"] == answer["hookSpecificOutput"]["additionalContext"], "a person reads the same"
    return str(answer["systemMessage"])


@pytest.mark.parametrize("outside", [False, True])
@pytest.mark.parametrize(("text", "said"), [
    (f"echo x >> {LIVE}", f"{LIVE} was changed"),
    (f"rm {LIVE}", f"{LIVE} is gone"),
    (f"echo x >> {LIVE}; false", f"{LIVE} was changed"),
    ("echo x > wiki/notes.md", "wiki/notes.md is new"),
    ("echo x > wiki/index.md", "wiki/index.md was changed"),
    ("echo x >> raw/bread.md", "raw/bread.md was changed"),
    ("rm raw/bread.md", "raw/bread.md is gone"),
    ("echo '{\"x\": \"1\"}' > wiki/.state/pages.json", "wiki/.state/pages.json was changed"),
    ("echo no > wiki/.state/pages.json", "wiki/.state/pages.json was changed"),
    ("echo no > wiki/.state/sources.json", "wiki/.state/sources.json was changed"),
    ("perl -ni -e 'print unless $. == 1' .custody/ops.jsonl", ".custody/ops.jsonl"),
    ("echo no >> .custody/ops.jsonl", "of .custody/ops.jsonl cannot be read"),
    ("rm wiki/.state/history.json", "wiki/.state/history.json is not from the tool"),
    ("rm .custody/ops.jsonl", ".custody/ops.jsonl is gone or empty"),
    ("perl -ni -e 'print unless eof' .custody/ops.jsonl", "the end of .custody/ops.jsonl"),
    ("echo x >> .claude/rules/neutrality.md", ".claude/rules/neutrality.md was changed"),
    ("echo {} > .claude/settings.json.new; mv .claude/settings.json.new .claude/settings.json.x; echo x >> CLAUDE.md",
     "CLAUDE.md was changed"),
])
def test_what_a_command_changed_is_said_once(wiki: Wiki, text: str, said: str, *, outside: bool) -> None:
    answer = command(wiki, text, project=outside)
    assert said in answer
    assert "something else than the tool" in answer
    assert command(wiki, "true", project=outside) == ""


@pytest.mark.parametrize("text", [
    "true", "false", f"cat {LIVE} raw/bread.md", f"touch {LIVE} raw/bread.md", f"chmod 600 {LIVE}",
    f"cp {LIVE} x && cat x > {LIVE} && rm x",  # it says the same as before
    "echo x > raw/new.md", "mkdir -p raw/assets && echo x > raw/assets/a.png", "echo x > .work/x.md",
    "echo '- short sentences' >> guidance/ingest.md", "echo {} > .claude/settings.local.json",
    "echo x > wiki/.page.md.swp",
])
def test_the_rest_is_no_news(wiki: Wiki, text: str) -> None:
    assert command(wiki, text) == ""


def test_what_the_tool_does_is_no_news(wiki: Wiki, tmp_path: Path) -> None:
    (tmp_path / "oats.md").write_text("# Oats\n\nOats hold water.\n")
    tool = ".llm-wiki/bin/llm-wiki"
    assert command(wiki, f"{tool} add {tmp_path}/oats.md") == ""
    assert (wiki.vault.raw / "oats.md").exists()
    write(wiki, RYE, page(RYE, body="It is slow.\n"))
    write(wiki, "concept-2026-05-01-oats", page("concept-2026-05-01-oats"))
    assert command(wiki, "true") == ""
    write(wiki, RYE, None)
    assert command(wiki, "true") == ""
    wiki.vault.page(RYE).write_text(page(RYE))
    assert f"{LIVE} is new" in command(wiki, "true"), "the tool deleted it, and somebody brought it back"


def test_an_upgrade_is_no_news(wiki: Wiki, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    templates = tmp_path / "newer"
    shutil.copytree(files.TEMPLATES, templates)
    monkeypatch.setattr(files, "TEMPLATES", templates)
    with (templates / "vault/CLAUDE.md").open("a") as file:
        file.write("\nNew.\n")
    upgrade.run(wiki)
    assert "New." in (wiki.vault.root / "CLAUDE.md").read_text()
    assert command(wiki, "true") == ""


def cut_off(wiki: Wiki) -> Path:
    folder = wiki.vault.transactions / "x"
    folder.mkdir(parents=True)
    (folder / tx.JOURNAL).write_text("{}")
    return folder


def test_a_write_that_is_under_way_is_waited_for(wiki: Wiki) -> None:
    with keeper.writing(wiki.vault):
        folder = cut_off(wiki)
        assert command(wiki, f"echo x >> {LIVE}") == ""
        shutil.rmtree(folder)
    assert f"{LIVE} was changed" in command(wiki, "true")


def test_a_write_that_was_cut_off_is_said_once(wiki: Wiki) -> None:
    folder = cut_off(wiki)
    said = command(wiki, f"echo x >> {LIVE}")
    assert "a write of the tool was cut off" in said
    assert "something else than the tool" not in said
    assert command(wiki, "true") == ""
    shutil.rmtree(folder)
    assert f"{LIVE} was changed" in command(wiki, "true")
    cut_off(wiki)
    assert "a write of the tool was cut off" in command(wiki, "true"), "it is another one"


def look(wiki: Wiki) -> list[str]:
    news = watch.after(wiki.vault, "None None")
    news.keep()
    return [*news.found, *news.notes]


@pytest.mark.parametrize("writes", [1, 2, 99])
def test_writes_while_it_looks_are_no_news(wiki: Wiki, monkeypatch: pytest.MonkeyPatch, writes: int) -> None:
    """It can read the history before a step is in it, and the page after it."""
    real = watch._known  # noqa: SLF001 - to write in the middle of a look
    looks = []

    def known(*given: Any) -> dict[str, set[str | None]]:
        before = real(*given)
        looks.append(1)
        if len(looks) <= writes:
            write(wiki, RYE, page(RYE, body=f"{len(looks)}.\n"))
        return before

    write(wiki, RYE, page(RYE, body="Begin.\n"))
    monkeypatch.setattr(watch, "_known", known)
    assert look(wiki) == []
    monkeypatch.undo()
    assert look(wiki) == []
    wiki.vault.page(RYE).write_text("x")
    assert look(wiki) == [f"{LIVE} was changed"]


def test_what_took_too_long_is_looked_at_next_time(wiki: Wiki, monkeypatch: pytest.MonkeyPatch) -> None:
    wiki.vault.page(RYE).write_text("x")
    (wiki.vault.wiki / "y.md").write_text("y")
    (wiki.vault.raw / "bread.md").write_text("z")
    wiki.vault.log.unlink()
    monkeypatch.setattr(watch, "_SECONDS", -1.0)
    looks = [look(wiki) for _ in range(3)]
    assert looks == [["wiki/log.md is gone", f"{LIVE} was changed", "wiki/y.md is new"],
                     ["raw/bread.md was changed"], []]


@pytest.mark.parametrize("name", ["raw/bread.md", LIVE])
def test_without_notes_too_nothing_is_dropped(wiki: Wiki, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    (wiki.vault.root / name).write_text("z")
    shutil.rmtree(wiki.vault.seen)
    monkeypatch.setattr(watch, "_SECONDS", -1.0)
    found = [what for _ in range(30) for what in look(wiki) if "no notes" not in what]
    assert found == [f"{name} was changed"]


def test_a_slow_disk_with_the_sources_stops_nothing(wiki: Wiki, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(watch, "_RAW_SECONDS", -1.0)
    watch.begin(wiki.vault, "another")
    for session in ("None None", "another"):
        for said in ([watch._NO_RAW], []):  # noqa: SLF001 - said once, also if it was so from the start
            news = watch.after(wiki.vault, session)
            news.keep()
            assert (news.found, news.notes) == ([], said)
    monkeypatch.undo()
    (wiki.vault.raw / "bread.md").unlink()
    wiki.vault.page(RYE).write_text("x")
    assert look(wiki) == [f"{LIVE} was changed"]
    assert watch.after(wiki.vault, "another").found == [f"{LIVE} was changed"]


def test_it_is_said_before_it_is_kept(
    wiki: Wiki, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """A command that is stopped in between is told the same again, and not nothing."""
    wiki.vault.page(RYE).write_text("x")
    call = json.dumps({"hook_event_name": "PostToolUse"}).encode()
    monkeypatch.chdir(wiki.vault.root)

    def stopped(*_: object) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(watch, "_keep", stopped)
        patch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(call)))
        with pytest.raises(KeyboardInterrupt):
            hooks.after()
        assert f"{LIVE} was changed" in capsys.readouterr().out
    assert look(wiki) == [f"{LIVE} was changed"]


# What a session has seen


def test_every_session_hears_it(wiki: Wiki) -> None:
    for session in ("one", "two"):
        watch.begin(wiki.vault, session)
    wiki.vault.page(RYE).write_text("x")
    watch.begin(wiki.vault, "three")
    assert [watch.after(wiki.vault, session).found for session in ("one", "two", "three")] == [
        [f"{LIVE} was changed"]] * 2 + [[]], "the third began after it, and the start of a session says it"


def test_a_session_of_the_tool_does_not_look(wiki: Wiki, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nobody would hear it, and an author in a batch would stop its work because a person edits a page."""
    shutil.rmtree(wiki.vault.seen)
    monkeypatch.setenv(MARK, "abc")
    assert command(wiki, f"echo x >> {LIVE}") == ""
    assert not wiki.vault.seen.exists()


def test_old_looks_go(wiki: Wiki) -> None:
    [old] = wiki.vault.seen.iterdir()
    os.utime(old, (time.time() - 3 * 24 * 60 * 60,) * 2)
    watch.begin(wiki.vault, "another")
    [new] = wiki.vault.seen.iterdir()
    assert new != old


def test_an_agent_takes_no_news_from_its_session(wiki: Wiki) -> None:
    call = {"tool_name": "Bash", "tool_input": {"command": "true"}, "cwd": str(wiki.vault.root), "session_id": "s"}
    calls = [call, {**call, "agent_id": "a"}]

    def run(event: str, given: dict[str, Any], *options: str) -> str:
        done = subprocess.run([wiki.vault.launcher, "guard", *options], input=json.dumps(
            {**given, "hook_event_name": event}), capture_output=True, text=True, check=True, cwd=wiki.vault.root)
        return done.stdout

    for given in calls:
        run("PreToolUse", given)
    wiki.vault.page(RYE).write_text("x")
    for given in calls:
        assert f"{LIVE} was changed" in run("PostToolUse", given, "--after")
        assert run("PostToolUse", given, "--after").strip() == "{}"


def test_a_session_that_only_reads_is_not_old(wiki: Wiki) -> None:
    [seen] = wiki.vault.seen.iterdir()
    os.utime(seen, (1, 1))
    command(wiki, "true")
    watch.begin(wiki.vault, "another")
    assert seen.exists()


def test_a_first_look_takes_no_place(wiki: Wiki, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two commands can begin a session together, and the first of them can be done before the second looks."""
    real = watch._new  # noqa: SLF001 - to be in the middle of it

    def new(vault: Vault) -> object:
        monkeypatch.undo()
        watch.begin(vault, "s")
        wiki.vault.page(RYE).write_text("x")
        return real(vault)

    monkeypatch.setattr(watch, "_new", new)
    watch.begin(wiki.vault, "s")
    assert watch.after(wiki.vault, "s").found == [f"{LIVE} was changed"]
    assert not [path for path in wiki.vault.seen.iterdir() if path.suffix == ".tmp"]


@pytest.mark.parametrize("name", ["wiki/.state/seen", "wiki/.state", "wiki"])
def test_a_link_leads_nowhere(wiki: Wiki, name: str, tmp_path: Path) -> None:
    """A clone can bring one along, and old looks are deleted."""
    shutil.rmtree(wiki.vault.seen)
    place, other = wiki.vault.root / name, tmp_path / "other"
    if name.endswith("seen"):
        other.mkdir()
    else:
        place.rename(other)
    place.symlink_to(other)
    mine = other / {"wiki/.state/seen": "", "wiki/.state": "seen", "wiki": ".state/seen"}[name]
    mine.mkdir(exist_ok=True)
    for file in (mine / "letter.txt", mine / f"{'a' * 16}.json"):
        file.write_text("mine")
        os.utime(file, (1, 1))
    watch.begin(wiki.vault, "s")
    news = watch.after(wiki.vault, "s")
    news.keep()
    assert str(news) == "", "it would be said after every command; doctor says it"
    assert sorted(path.name for path in mine.iterdir()) == [f"{'a' * 16}.json", "letter.txt"]
    with pytest.raises(WikiError, match="is a link to another place"):
        watch.try_out(wiki.vault)


def test_only_looks_are_deleted(wiki: Wiki) -> None:
    for name in ("letter.txt", f"{'a' * 16}.json", f".{'a' * 16}.json.12.tmp"):
        (wiki.vault.seen / name).write_text("x")
        os.utime(wiki.vault.seen / name, (1, 1))
    watch.begin(wiki.vault, "another")
    assert len([*wiki.vault.seen.iterdir()]) == 3
    assert (wiki.vault.seen / "letter.txt").exists()


def test_on_a_full_disk_nobody_hears_it_each_time(wiki: Wiki, monkeypatch: pytest.MonkeyPatch) -> None:
    def full(*_: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(state, "write_new", full)
    watch.begin(wiki.vault, "s")
    assert str(watch.after(wiki.vault, "s")) == ""


@pytest.mark.parametrize("make", [lambda seen: seen.write_text("x"), lambda seen: seen.mkdir(0o500)])
def test_doctor_says_that_nothing_can_be_kept(wiki: Wiki, make: Callable[[Path], object]) -> None:
    shutil.rmtree(wiki.vault.seen)
    make(wiki.vault.seen)
    if os.access(wiki.vault.seen, os.W_OK) and wiki.vault.seen.is_dir():
        pytest.skip("root may write everywhere")
    assert command(wiki, f"echo x >> {LIVE}") == ""
    assert "nothing can be written in" in "".join(levels(wiki, doctor.PROBLEM))


@pytest.mark.parametrize("kind", ["looks", "a file of a person", "a link"])
def test_uninstall_deletes_the_looks_only(wiki: Wiki, tmp_path: Path, kind: str) -> None:
    seen, mine = wiki.vault.seen, wiki.vault.seen / "letter.txt"
    assert list(seen.iterdir())
    if kind == "a link":
        seen.rename(tmp_path / "other")
        seen.symlink_to(tmp_path / "other")
    if kind != "looks":
        mine.write_text("mine")
    uninstall.run(uninstall.plan(wiki.vault))
    assert seen.exists() == mine.exists() == (kind != "looks")
    assert len(list((tmp_path / "other").iterdir()) if kind == "a link" else []) == (2 if kind == "a link" else 0)


DAMAGE = ["rm -r wiki/.state/seen", "for x in wiki/.state/seen/*; do echo '{' > $x; done",
          "for x in wiki/.state/seen/*; do echo '{}' > $x; done",
          "for x in wiki/.state/seen/*; do perl -pi -e 's/true/3/g' $x; done"]


@pytest.mark.parametrize("damage", DAMAGE)
def test_a_command_that_deletes_the_last_look_hides_nothing(wiki: Wiki, damage: str) -> None:
    said = command(wiki, f"{damage}; rm raw/bread.md; echo x >> {LIVE}")
    assert "there are no notes about the last look" in said
    assert "raw/bread.md is gone" in said
    assert f"{LIVE} was changed" in said
    assert command(wiki, "true") == ""
    assert "raw/bread.md is gone" in command(wiki, damage), "nobody knows any more what was said"


@pytest.mark.parametrize(("text", "what"), [("mv wiki elsewhere", f"{LIVE} is gone"),
                                            ("rm -r wiki .custody", ".custody/ops.jsonl is gone or empty")])
def test_a_wiki_that_is_gone_is_said(wiki: Wiki, text: str, what: str) -> None:
    said = command(wiki, text)
    assert "something else than the tool" in said
    assert what in said


@pytest.mark.parametrize("ago", [0, 3600])
def test_the_command_that_brings_the_hooks_is_silent(installed: Wiki, ago: int) -> None:
    """Claude Code takes new hooks up while a session runs, so there was no look before this command."""
    ended = clock.stamp(installed.now() - timedelta(seconds=ago))
    lines = state.read_results(installed.vault)
    installed.vault.ops_ledger.write_text(json.dumps({**lines[-1], "ended": ended}) + "\n")
    assert bool(look(installed)) == bool(ago)


# Git moves files and history together


def git(wiki: Wiki, *arguments: str) -> None:
    subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x", *arguments], cwd=wiki.vault.root.parent,
                   check=True, capture_output=True)


@pytest.fixture
def tracked(installed: Wiki) -> Wiki:
    """A wiki in git, with a tag for each step: new, page, changed."""
    shutil.rmtree(installed.vault.root.parent / ".git")
    git(installed, "init", "-q", "-b", "main")
    texts = {"new": None, "page": page(RYE), "changed": page(RYE, body="Slow.\n")}
    for tag, text in texts.items():
        if text:
            write(installed, RYE, text)
        git(installed, "add", "-A")
        git(installed, "commit", "-qm", tag)
        git(installed, "tag", tag)
    command(installed, "true")
    return installed


def test_git_moves_the_wiki(tracked: Wiki) -> None:
    for tag, moved in (("new", True), ("page", False), ("changed", False), ("page", True), ("new", True),
                       ("changed", False)):
        git(tracked, "checkout", "-q", tag)
        said = command(tracked, "true")
        assert "something else" not in said, tag
        assert ("at another step than before" in said) == moved, tag


def test_git_moves_only_a_part(tracked: Wiki) -> None:
    git(tracked, "checkout", "-q", "page", "--", "llm-wiki/wiki")
    assert f"{LIVE} was changed" in command(tracked, "true")
    git(tracked, "checkout", "-q", "-f", "changed")
    command(tracked, "true")
    git(tracked, "checkout", "-q", "page", "--", "llm-wiki/.custody", "llm-wiki/wiki/.state")
    said = command(tracked, "true")
    assert "at another step than before" in said
    assert f"{LIVE} was changed" in said, "nobody touched it, but it does not fit the history any more"


def test_git_clean_is_said(tracked: Wiki) -> None:
    pdf = tracked.vault.raw / "a.pdf"
    with tx.writing(tracked.vault) as writer:
        writer.apply({pdf: Change(None, b"%PDF")}, DONE)
    assert command(tracked, "true") == ""
    git(tracked, "add", "-A")
    git(tracked, "commit", "-qm", "x")
    git(tracked, "clean", "-fdxq")
    assert not pdf.exists()
    said = command(tracked, "true")  # the hook before this one takes a new look: that session began anew
    assert said == ""
    git(tracked, "status")
    pdf.write_bytes(b"%PDF")
    command(tracked, "true")
    said = command(tracked, "cd .. && git clean -fdxq")
    assert "raw/a.pdf not here" in said, "the notes are gone too, so nobody knows whether it was there"
    assert "git clean" in said


def test_what_a_person_changed_long_ago_is_no_news_after_a_switch(tracked: Wiki) -> None:
    git(tracked, "checkout", "-q", "main")
    (tracked.vault.root / ".gitignore").open("a").write("/mine\n")
    git(tracked, "commit", "-qam", "mine")
    assert ".gitignore was changed" in command(tracked, "true")
    ledger = tracked.vault.ops_ledger.read_bytes()
    write(tracked, RYE, page(RYE, body="More.\n"))
    git(tracked, "stash", "-q")
    assert tracked.vault.ops_ledger.read_bytes() == ledger
    command(tracked, "true")
    git(tracked, "stash", "pop", "-q")
    command(tracked, "true")
    git(tracked, "stash", "-q")
    said = command(tracked, "true")
    assert "at another step than before" in said
    assert "something else" not in said


def both(tracked: Wiki) -> Path:
    """Make two branches that both added a page and a line to the log, and return the log."""
    vault = tracked.vault
    for branch, word in (("one", "oats"), ("two", "malt")):
        git(tracked, "checkout", "-q", "-b", branch, "changed")
        slug = f"concept-2026-05-01-{word}"
        write(tracked, slug, page(slug))
        with tx.writing(vault) as writer:
            old = state.read_bytes(vault.log)
            writer.apply({vault.log: Change(old, (old or b"") + word.encode() + b"\n")}, DONE)
        git(tracked, "add", "-A")
        git(tracked, "commit", "-qm", word)
    return vault.log


MERGE = "git -c user.name=x -c user.email=x merge -q one || :"
# Both sides stay, and of the two ends of the history one.
SOLVE = (r"perl -ni -e 'print unless /^(<<<<<<< |=======$|>>>>>>> )/' .custody/ops.jsonl wiki/log.md; "
         "git checkout -q --ours wiki/.state; git add -A; git -c user.name=x -c user.email=x commit -qm both")


@pytest.mark.parametrize("way", ["seen", "at once", "pulled", "begun in it"])
def test_git_brings_two_histories_together(tracked: Wiki, way: str) -> None:
    """Both sides changed the same files, so git asks the person, and the person keeps both."""
    both(tracked)
    command(tracked, "true")
    if way == "seen":
        said = command(tracked, MERGE)
        assert "git is in the middle of" in said
        assert "something else" not in said
        assert command(tracked, "git status") == "", "once is enough"
        said = command(tracked, SOLVE)
    elif way == "at once":
        said = command(tracked, f"{MERGE}; {SOLVE}")
    elif way == "pulled":
        run_there(tracked, f"{MERGE}; {SOLVE}")
        git(tracked, "checkout", "-q", "changed")
        shutil.rmtree(tracked.vault.seen)
        command(tracked, "true")
        said = command(tracked, "git checkout -q two")
    else:
        shutil.rmtree(tracked.vault.seen)
        run_there(tracked, MERGE)
        assert "git is in the middle of" in command(tracked, "true")
        assert command(tracked, "true") == ""
        said = command(tracked, SOLVE)
    assert "git brought two histories of the wiki together" in said
    assert "wiki/log.md" in said
    assert "something else" not in said
    assert "another step than before" not in said
    assert command(tracked, "true") == ""

    log = tracked.vault.log
    with tx.writing(tracked.vault) as writer:
        writer.apply({log: Change(log.read_bytes(), log.read_bytes() + b"after\n")}, DONE)
    assert command(tracked, "true") == ""
    git(tracked, "add", "-A")
    git(tracked, "commit", "-qm", "after")
    command(tracked, "git checkout -q one")
    said = command(tracked, "git checkout -q two")
    assert "two histories" not in said, "that is long ago"
    assert "wiki/log.md was changed" in command(tracked, "echo x >> wiki/log.md"), "the tool wrote it since"


def test_a_merge_is_solved_step_by_step(tracked: Wiki) -> None:
    """A session may not edit these files, so a person does it beside it, and the session runs a command in between."""
    both(tracked)
    command(tracked, "true")
    assert "git is in the middle of" in command(tracked, MERGE)
    clean = "perl -ni -e 'print unless /^(<<<<<<< |=======$|>>>>>>> )/'"
    for text in (f"{clean} .custody/ops.jsonl", "git checkout -q --ours wiki/.state", "git status",
                 f"{clean} wiki/log.md", "git add -A"):
        assert command(tracked, text) == "", text
    said = command(tracked, "git -c user.name=x -c user.email=x commit -qm both")
    assert "git brought two histories of the wiki together" in said
    assert "something else" not in said
    assert "wiki/log.md was changed" in command(tracked, "echo x >> wiki/log.md")


@pytest.mark.parametrize("begins", ["before", "in the middle"])
def test_a_rebase_stops_twice(tracked: Wiki, begins: str) -> None:
    log = both(tracked)
    with tx.writing(tracked.vault) as writer:
        writer.apply({log: Change(log.read_bytes(), log.read_bytes() + b"more\n")}, DONE)
    git(tracked, "commit", "-qam", "more")
    command(tracked, "true")
    solve = (r"perl -ni -e 'print unless /^(<<<<<<< |=======$|>>>>>>> )/' .custody/ops.jsonl wiki/log.md; "
             "git checkout -q --theirs wiki/.state")
    go_on = "git add -A; GIT_EDITOR=true git -c user.name=x -c user.email=x rebase --continue || :"
    said = command(tracked, "git -c user.name=x -c user.email=x rebase -q one || :")
    assert "git is in the middle of" in said
    command(tracked, solve)
    if begins == "in the middle":
        shutil.rmtree(tracked.vault.seen)
    assert command(tracked, "git status") == ""
    for _ in range(2):
        said = command(tracked, go_on)
        assert "something else" not in said
        if said:
            break
        assert command(tracked, solve) == ""
        assert command(tracked, "git status") == ""
    assert not (tracked.vault.root.parent / ".git" / "rebase-merge").exists()
    assert "wiki/log.md was changed" in command(tracked, "echo x >> wiki/log.md")


@pytest.mark.parametrize("begins", ["before", "in the middle"])
def test_a_merge_of_other_files_is_no_reason_to_wait(tracked: Wiki, begins: str) -> None:
    (tracked.vault.root.parent / ".git" / "MERGE_HEAD").write_text("x\n")
    if begins == "in the middle":
        shutil.rmtree(tracked.vault.seen)
    assert command(tracked, "true") == ""
    write(tracked, RYE, page(RYE, body="More.\n"))
    assert command(tracked, "true") == ""
    assert f"{LIVE} was changed" in command(tracked, f"echo x >> {LIVE}")


def test_a_stash_that_meets_other_steps(tracked: Wiki) -> None:
    """Git has no sign of its own for this conflict."""
    log = both(tracked)
    git(tracked, "checkout", "-q", "changed")
    write(tracked, "concept-2026-05-01-spelt", page("concept-2026-05-01-spelt"))
    with tx.writing(tracked.vault) as writer:
        writer.apply({log: Change(log.read_bytes(), log.read_bytes() + b"spelt\n")}, DONE)
    git(tracked, "stash", "-q", "-u")
    git(tracked, "checkout", "-q", "one")
    command(tracked, "true")
    assert "git is in the middle of" in command(
        tracked, "git -c user.name=x -c user.email=x stash pop -q || :")
    clean = "perl -ni -e 'print unless /^(<<<<<<< |=======$|>>>>>>> |[|]{7} )/'"
    for text in (f"{clean} .custody/ops.jsonl; git checkout -q --ours wiki/.state", "git status"):
        assert command(tracked, text) == "", text
    said = command(tracked, f"{clean} wiki/log.md")
    assert "git brought two histories of the wiki together" in said
    assert "something else" not in said
    assert "wiki/log.md was changed" in command(tracked, "echo x >> wiki/log.md")


def test_a_session_that_begins_right_before_the_commit(tracked: Wiki) -> None:
    both(tracked)
    solve, commit = SOLVE.rsplit("; ", 1)
    run_there(tracked, f"{MERGE}; {solve}")
    shutil.rmtree(tracked.vault.seen)
    assert "something else" not in command(tracked, commit)
    assert "wiki/log.md was changed" in command(tracked, "echo x >> wiki/log.md")


def test_a_history_that_comes_back_is_no_news(tracked: Wiki) -> None:
    assert ".custody/ops.jsonl is gone" in command(tracked, "rm .custody/ops.jsonl")
    assert command(tracked, "git checkout -- .custody/ops.jsonl") == ""


def test_a_session_that_begins_after_a_merge_knows_it(tracked: Wiki) -> None:
    both(tracked)
    run_there(tracked, f"{MERGE}; {SOLVE}")
    shutil.rmtree(tracked.vault.seen)
    command(tracked, "true")
    assert command(tracked, "git checkout -q changed && git checkout -q -b new && git merge -q two") == ""


def run_there(wiki: Wiki, text: str) -> None:
    subprocess.run(["bash", "-c", text], cwd=wiki.vault.root, capture_output=True, check=True)


def test_after_a_merge_the_other_files_are_watched(tracked: Wiki) -> None:
    both(tracked)
    run_there(tracked, f"{MERGE}; {SOLVE}")
    command(tracked, "true")
    said = command(tracked, f"echo x >> {LIVE}; rm raw/bread.md")
    assert f"{LIVE} was changed" in said


def test_after_a_merge_that_took_one_side_a_file_is_watched(tracked: Wiki) -> None:
    """No later step names what it found there as something new, so the doubt has to end by itself."""
    vault = tracked.vault
    for branch, word in (("one", "oats"), ("two", "malt")):
        git(tracked, "checkout", "-q", "-b", branch, "changed")
        write(tracked, RYE, page(RYE, body=f"With {word}.\n"))
        git(tracked, "commit", "-qam", word)
    command(tracked, "true")
    said = command(tracked, f"{MERGE}; git checkout --ours wiki; {SOLVE}")
    assert said == "", "every file is as one of the two chains says"
    for body in ("x", "y"):
        assert f"{LIVE} was changed" in command(tracked, f"echo {body} >> {LIVE}")
    git(tracked, "checkout", "-q", "--", "llm-wiki")
    command(tracked, "true")
    write(tracked, RYE, page(RYE, body="After it.\n"))
    assert command(tracked, "true") == ""
    assert f"{LIVE} is gone" in command(tracked, f"rm {vault.page(RYE)}")


def test_what_a_person_made_of_a_merge_is_right_until_it_changes(tracked: Wiki) -> None:
    both(tracked)
    command(tracked, "true")
    assert "wiki/log.md" in command(tracked, f"{MERGE}; {SOLVE}")
    assert command(tracked, "touch wiki/log.md") == ""
    assert "two histories" not in command(tracked, "git checkout -q one; git checkout -q two")
    assert "wiki/log.md was changed" in command(tracked, "echo x >> wiki/log.md")


def test_a_merge_that_there_is_no_time_for_is_judged_later(tracked: Wiki, monkeypatch: pytest.MonkeyPatch) -> None:
    both(tracked)
    watch.begin(tracked.vault, "None None")
    run_there(tracked, f"{MERGE}; {SOLVE}")
    monkeypatch.setattr(watch, "_SECONDS", -1.0)
    said = [what for _ in range(20) for what in look(tracked)]
    assert said
    assert all("git brought two histories" in what for what in said)


def test_a_session_that_begins_after_a_cut_off_write_hears_it(wiki: Wiki) -> None:
    cut_off(wiki)
    shutil.rmtree(wiki.vault.seen)
    assert "a write of the tool was cut off" in command(wiki, "true")
    assert command(wiki, "true") == ""


@pytest.mark.parametrize("start", ["page", "changed"])
@pytest.mark.parametrize("kind", ["", "gitdir: "])
def test_a_page_of_a_person_on_one_branch_is_said_once(tracked: Wiki, start: str, kind: str) -> None:
    project = tracked.vault.root.parent
    if kind:  # as in a second folder of the same repository
        (project / ".git").rename(project / "real")
        (project / ".git").write_text(f"{kind}real\n")
        with (project / "real" / "info" / "exclude").open("a") as file:
            file.write("/real\n")
    git(tracked, "checkout", "-q", "-b", "mine", start)
    (tracked.vault.wiki / "mine.md").write_text("mine\n")
    tracked.vault.page(RYE).unlink()
    git(tracked, "add", "-A")
    git(tracked, "commit", "-qm", "mine")
    git(tracked, "checkout", "-q", "main")
    command(tracked, "true")
    said = command(tracked, "git checkout -q mine")
    assert "wiki/mine.md is new" in said
    assert f"{LIVE} is gone" in said
    for branch in ("main", "mine", "main", "mine"):
        assert "something else" not in command(tracked, f"git checkout -q {branch}")


@pytest.mark.parametrize("start", ["page", "main"])
def test_a_change_on_one_branch_is_said_once(tracked: Wiki, start: str) -> None:
    git(tracked, "checkout", "-q", "-b", "mine", start)
    with (tracked.vault.root / ".gitignore").open("a") as file:
        file.write("/mine\n")
    git(tracked, "commit", "-qam", "mine")
    git(tracked, "checkout", "-q", "main")
    command(tracked, "true")
    assert ".gitignore was changed" in command(tracked, "git checkout -q mine")
    for branch in ("main", "mine", "main", "mine"):
        assert "something else" not in command(tracked, f"git checkout -q {branch}")
    assert ".gitignore was changed" in command(tracked, "echo x >> .gitignore")


def test_missing_large_sources_hide_nothing(tracked: Wiki) -> None:
    many = [tracked.vault.raw / f"{number}.pdf" for number in range(12)]
    with tx.writing(tracked.vault) as writer:
        writer.apply({path: Change(None, b"%PDF") for path in many}, DONE)
    for path in many:
        path.unlink()
    shutil.rmtree(tracked.vault.seen)
    tracked.vault.page(RYE).write_text("x")
    said = str(watch.after(tracked.vault, "None None"))
    assert f"writes: {LIVE} was changed. This" in said
    assert "and 2 more not here" in said


def test_a_clone_never_had_the_large_sources(tracked: Wiki) -> None:
    pdf = tracked.vault.raw / "a.pdf"
    with tx.writing(tracked.vault) as writer:
        writer.apply({pdf: Change(None, b"%PDF")}, DONE)
    pdf.unlink()
    shutil.rmtree(tracked.vault.seen)
    assert "raw/a.pdf not here. Git does not keep such files" in str(watch.after(tracked.vault, "None None"))


# After damage, the tool goes on


@pytest.mark.parametrize("damage", ["rm .custody/ops.jsonl", "perl -ni -e 'print unless eof' .custody/ops.jsonl",
                                    "perl -pi -e 's/^/x/ if $. == 2' .custody/ops.jsonl",
                                    "echo no >> .custody/ops.jsonl", "echo '{}' > wiki/.state/history.json",
                                    "echo '{\"prev\": \"x\"}' >> .custody/ops.jsonl",
                                    "echo '{\"prev\": []}' >> .custody/ops.jsonl",
                                    "echo '{\"prev\": 1, \"files\": {\"x\": [[], {}]}}' >> .custody/ops.jsonl"])
def test_the_step_after_a_damage_is_no_news(wiki: Wiki, damage: str, tmp_path: Path) -> None:
    assert ".custody/ops.jsonl" in command(wiki, damage)
    for number in range(2):
        (tmp_path / f"oats{number}.md").write_text(f"# Oats {number}\n\nOats hold water.\n")
        assert command(wiki, f".llm-wiki/bin/llm-wiki add {tmp_path}/oats{number}.md") == ""
    said = command(wiki, "perl -pi -e 's/^/y/ if $. == 1' .custody/ops.jsonl")
    assert ".custody/ops.jsonl" in said, "more damage is news again"


@pytest.mark.parametrize("name", ["wiki/index.md", "wiki/log.md", "wiki/.state/pages.json", "wiki/.state/sources.json"])
def test_in_an_older_wiki_a_file_that_is_gone_is_said(installed: Wiki, name: str) -> None:
    """Its chain does not know them, because `init` did not write a hash of every file at that time."""
    vault = installed.vault
    lines = state.read_results(vault)
    vault.ops_ledger.write_text(json.dumps({**lines[-1], "files": {}, "ended": "2026-01-01T00:00:00+00:00"}) + "\n")
    vault.history_end.unlink(missing_ok=True)
    (vault.root / name).touch()
    look(installed)
    assert look(installed) == []
    os.chmod(vault.root / name, 0o600)  # noqa: PTH101 - as short as the next line
    assert look(installed) == []
    os.unlink(vault.root / name)  # noqa: PTH108
    assert look(installed) == [f"{name} is gone"]


def test_a_file_that_a_newer_version_leaves_to_a_person_is_theirs(wiki: Wiki) -> None:
    record = state.load_object(wiki.vault.installed)
    name = next(name for name in record["managed"] if name.startswith(".claude/") and name.endswith(".md"))
    del record["managed"][name]
    data = state.dump_json(record)
    with tx.writing(wiki.vault) as writer:
        writer.apply({wiki.vault.installed: Change(wiki.vault.installed.read_bytes(), data)}, DONE)
    assert command(wiki, f"echo x >> {name}") == ""


# Files of people


def test_files_of_people_are_theirs(wiki: Wiki) -> None:
    mine = ["raw/mine.md", ".claude/skills/mine/SKILL.md"]
    for change in ("mkdir -p $(dirname {0}); echo a > {0}", "echo b > {0}", "mv {0} {0}.md", "rm {0}.md"):
        for name in mine:
            assert command(wiki, change.format(name)) == "", (change, name)
    assert "wiki/mine.md is new" in command(wiki, "echo a > wiki/mine.md")
    assert command(wiki, "echo b > wiki/mine.md") == "", "it was said that this is none of ours"


@pytest.mark.parametrize("name", ["raw/bread.md", "CLAUDE.md", LIVE])
def test_a_file_that_comes_back_is_compared(wiki: Wiki, name: str) -> None:
    assert f"{name} is gone" in command(wiki, f"rm {name}")
    assert f"{name} was changed" in command(wiki, f"echo other > {name}")


def test_a_copy_of_a_wiki_is_no_news(wiki: Wiki) -> None:
    root = wiki.vault.root
    shutil.copytree(root, root.parent / "copy", copy_function=shutil.copy)
    shutil.rmtree(root)
    (root.parent / "copy").rename(root)
    assert command(wiki, "true") == ""


def test_a_name_that_is_no_text_stops_nothing(wiki: Wiki) -> None:
    try:
        Path(os.fsdecode(bytes(wiki.vault.raw) + b"/caf\xe9.md")).write_text("x")
    except OSError:
        pytest.skip("this disk takes no such name")
    assert command(wiki, "true") == ""
    assert f"{LIVE} was changed" in command(wiki, f"echo x >> {LIVE}")
    assert command(wiki, "true") == ""
    assert "the look after each command does not work" not in "".join(levels(wiki, doctor.PROBLEM))


def test_a_file_that_cannot_be_read_is_said(wiki: Wiki, monkeypatch: pytest.MonkeyPatch) -> None:
    real = state.read_bytes

    def read(path: Path) -> bytes | None:
        if path.name == "bread.md":
            raise PermissionError(13, "no")
        return real(path)

    monkeypatch.setattr(state, "read_bytes", read)
    (wiki.vault.raw / "bread.md").touch()
    wiki.vault.page(RYE).write_text("x")
    assert look(wiki) == [f"{LIVE} was changed", "raw/bread.md cannot be read any more"]


def test_it_is_fast_in_a_large_wiki(wiki: Wiki) -> None:
    """It runs after every command. The files here are as many as in a wiki with about 500 sources."""
    for number in range(1000):
        (wiki.vault.wiki / f"n{number}.md").write_text("x" * 8000)
        (wiki.vault.raw / f"n{number}.md").write_text("x")
    watch.begin(wiki.vault, "s")
    began = time.process_time()
    for _ in range(5):
        assert not watch.after(wiki.vault, "s").found
    assert (time.process_time() - began) / 5 < 0.25


def test_many_changes_fit_into_a_line(wiki: Wiki) -> None:
    said = command(wiki, "for i in $(seq 40); do echo x > wiki/n$i.md; done")
    assert "and 30 more" in said
    assert len(said) < 1500


@pytest.mark.parametrize(("given", "event"), [("", "PostToolUse"), ('{"hook_event_name": "PostToolUseFailure"}',
                                                                     "PostToolUseFailure")])
def test_a_look_that_cannot_be_made_is_said(wiki: Wiki, given: str, event: str) -> None:
    if given:
        wiki.vault.ops_ledger.unlink()
        wiki.vault.ops_ledger.mkdir()
    done = subprocess.run([wiki.vault.launcher, "guard", "--after"], input=given, capture_output=True, text=True,
                          check=True, cwd=wiki.vault.root)
    answer = json.loads(done.stdout)
    assert "nobody could look" in answer["systemMessage"]
    assert answer["hookSpecificOutput"]["hookEventName"] == event, "or Claude Code does not take it"


def test_a_broken_tool_does_not_stop_a_session(wiki: Wiki) -> None:
    [group] = json.loads(wiki.vault.settings.read_text())["hooks"]["PostToolUse"]
    wiki.vault.launcher.unlink()
    done = subprocess.run(["/bin/sh", "-c", group["hooks"][0]["command"]], input="{}", capture_output=True, text=True,
                          check=False, env={**os.environ, "CLAUDE_PROJECT_DIR": str(wiki.vault.root)})
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")


def test_git_does_not_see_the_look(wiki: Wiki) -> None:
    project = wiki.vault.root.parent
    shutil.rmtree(project / ".git")
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    assert list(wiki.vault.seen.iterdir())
    shown = subprocess.run(["git", "status", "--porcelain", "-uall"], cwd=project, check=True, capture_output=True)
    assert b"/seen/" not in shown.stdout
    assert b"history.json" in shown.stdout


# How it gets into the settings, and out again


def levels(wiki: Wiki, level: str) -> list[str]:
    return [finding.text for finding in doctor.run(wiki.vault, ask_claude=False) if finding.level == level]


def test_doctor_tries_it_and_changes_nothing(wiki: Wiki) -> None:
    wiki.vault.page(RYE).write_text("x")
    [seen] = wiki.vault.seen.iterdir()
    before = seen.read_bytes()
    assert {"after each command it looks whether the wiki is as the tool left it",
            "and the same in a session of the project"} <= {*levels(wiki, doctor.OK)}
    assert [path.read_bytes() for path in wiki.vault.seen.iterdir()] == [before]
    assert f"{LIVE} was changed" in command(wiki, "true"), "doctor must not take the news away"


@pytest.mark.parametrize("event", watch.EVENTS)
@pytest.mark.parametrize("outside", [False, True])
def test_doctor_misses_it(wiki: Wiki, event: str, *, outside: bool) -> None:
    path = (wiki.vault.root.parent if outside else wiki.vault.root) / files.SETTINGS
    settings = json.loads(path.read_text())
    del settings["hooks"][event]
    path.write_text(json.dumps(settings))
    assert [text for text in levels(wiki, doctor.PROBLEM) if "guard --after" in text and event in text]
    said = "\n".join(levels(wiki, doctor.PROBLEM))
    upgrade.run(wiki)
    assert ("settings.json.new" in said) == (not outside), "in the wiki a changed file stays, and the new one is beside"
    if not outside:
        (path.parent / "settings.json.new").replace(path)
    assert not [text for text in levels(wiki, doctor.PROBLEM) if "guard --after" in text]


def older(settings: dict[str, Any]) -> dict[str, Any]:
    return {**settings, "hooks": {name: groups for name, groups in settings["hooks"].items()
                                  if name not in watch.EVENTS}}


def as_an_older_version(installed: Wiki) -> None:
    """Make it as a version left it that had only the guard."""
    vault, project = installed.vault, installed.vault.root.parent
    record = state.load_object(vault.installed)
    del record["after"]
    for path in (vault.settings, project / files.SETTINGS):
        path.write_text(json.dumps(older(json.loads(path.read_text())), indent=2) + "\n")
    record["managed"][files.SETTINGS] = state.sha256(vault.settings.read_bytes())
    merged = record["merged"]
    merged["lists"] = older(merged["lists"])
    merged["made"] = [name for name in merged["made"] if not name.endswith(watch.EVENTS)]
    merged["after"], merged["edits"] = "x", []
    vault.installed.write_text(json.dumps(record))


def test_an_upgrade_brings_it_to_an_older_wiki(installed: Wiki) -> None:
    vault, project = installed.vault, installed.vault.root.parent
    as_an_older_version(installed)
    assert any("nothing looks after a command" in text for text in levels(installed, doctor.PROBLEM))
    upgrade.run(installed)
    assert levels(installed, doctor.PROBLEM) == []
    for path in (vault.settings, project / files.SETTINGS):
        assert {*watch.EVENTS} <= {*json.loads(path.read_text())["hooks"]}
    assert "0 files written" in upgrade.run(installed)[0]
    uninstall.run(uninstall.plan(vault))
    assert not (project / files.SETTINGS).exists()
    assert not vault.seen.exists()


@pytest.mark.parametrize("lose", [lambda _: None, lambda wiki: wiki.vault.installed.unlink()])
def test_what_a_person_added_to_it_stays(wiki: Wiki, lose: Callable[[Wiki], None]) -> None:
    path = wiki.vault.root.parent / files.SETTINGS
    settings = json.loads(path.read_text())
    settings["hooks"]["PostToolUse"][0]["matcher"] += "|Write"
    settings["hooks"]["PostToolUse"].insert(0, {"hooks": [{"type": "command", "command": "./mine.sh"}]})
    settings["permissions"]["deny"].pop()  # so that an upgrade has something to put back
    path.write_text(json.dumps(settings))
    lose(wiki)
    upgrade.run(wiki)
    assert not [text for text in levels(wiki, doctor.PROBLEM) if "settings.json" in text]
    groups = json.loads(path.read_text())["hooks"]["PostToolUse"]
    assert [group.get("matcher") for group in groups] == [None, "Bash|Monitor", "Write"]
    uninstall.run(uninstall.plan(wiki.vault))
    left = {event: groups for event, groups in json.loads(path.read_text())["hooks"].items() if groups}
    assert left == {"PostToolUse": [{"hooks": [{"type": "command", "command": "./mine.sh"}]}]}


def test_init_says_what_it_adds(project: Path) -> None:
    (project / ".claude").mkdir(exist_ok=True)
    (project / files.SETTINGS).write_text('{"model": "opus"}')
    said = str(init.plan(project, name="Bread"))
    for event in watch.EVENTS:
        assert f"hooks.{event}: `llm-wiki guard --after`, after Bash, Monitor" in said


@pytest.mark.parametrize("text", ['{"model": "opus", "hooks": {"PostToolUse": []}}', '{"hooks": {"PostToolUse": []}}',
                                  '{"hooks": {"PostToolUseFailure": [], "Stop": []}}\n'])
@pytest.mark.parametrize("late", [False, True])
def test_an_empty_list_of_a_person_comes_back(project: Path, text: str, *, late: bool) -> None:
    (project / ".claude").mkdir(exist_ok=True)
    path = project / files.SETTINGS
    path.write_text(text)
    planned = init.plan(project, name="Bread", vault_only=late)
    assert "whose folder is gone" not in str(planned)
    init.write(planned)
    opened = state.open_wiki(project)
    if late:
        upgrade.run(opened, with_project=True)
    uninstall.run(uninstall.plan(opened.vault))
    assert path.read_text() == text


def test_a_record_that_is_older_than_the_settings_leaves_nothing(installed: Wiki) -> None:
    path = installed.vault.root.parent / files.SETTINGS
    as_an_older_version(installed)
    record = installed.vault.installed.read_bytes()
    upgrade.run(installed)
    installed.vault.installed.write_bytes(record)  # as git brings it back
    uninstall.run(uninstall.plan(installed.vault))
    assert not path.exists()


@pytest.mark.parametrize(("part", "key", "item"), [
    ("hooks", "PostToolUse", "Edit(/llm-wiki/raw/**)"), ("hooks", "PreToolUse", "Edit(/llm-wiki/raw/**)"),
    ("permissions", "deny", {"hooks": []}),
])
def test_an_odd_record_is_refused(installed: Wiki, part: str, key: str, item: object) -> None:
    record = state.load_object(installed.vault.installed)
    record["merged"]["lists"][part][key] = [item]
    installed.vault.installed.write_text(json.dumps(record))
    for do in (upgrade.run, lambda wiki: uninstall.plan(wiki.vault)):
        with pytest.raises(RefusedError, match="not from llm-wiki"):
            do(installed)


def test_an_older_wiki_is_known_by_its_hook(installed: Wiki) -> None:
    project = installed.vault.root.parent
    as_an_older_version(installed)
    installed.vault.installed.unlink()
    (project / files.RULE).unlink()
    upgrade.run(installed)
    assert not [text for text in levels(installed, doctor.PROBLEM) if text.startswith(f"{project / files.SETTINGS} ")]
    uninstall.run(uninstall.plan(installed.vault))
    assert "llm-wiki" not in (state.read_bytes(project / files.SETTINGS) or b"").decode()


def test_a_rule_of_a_person_does_not_set_the_project_up(project: Path) -> None:
    """The person said `--vault-only`. After the record is lost, only our hook shows that this has changed."""
    (project / ".claude").mkdir(exist_ok=True)
    path = project / files.SETTINGS
    path.write_text('{"permissions": {"deny": ["Edit(/llm-wiki/.llm-wiki/**)"]}}')
    before = path.read_text()
    init.write(init.plan(project, name="Bread", vault_only=True))
    opened = state.open_wiki(project)
    opened.vault.installed.unlink()
    upgrade.run(opened)
    assert path.read_text() == before
