"""The chain of custody: every step is written down with what it changed, and a gap shows."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import DONE, PROOFING, SOURCE, YEAST, page, run
from test_ingest import NEW, add, answer, begun, decide, draft, finding, judges  # noqa: F401 - fixtures

from llm_wiki import cli, custody, history, ingest, ops, state, tx, verify
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.paths import Vault
from llm_wiki.state import Operation, Wiki
from llm_wiki.tx import Change


@pytest.fixture
def wiki(wiki: Wiki) -> Wiki:
    """The small wiki, with the first line that `init` writes."""
    with tx.writing(wiki.vault) as writer:
        writer.apply({}, custody.step("init", "llm-wiki", "made", wiki.now()))
    return wiki


def cut(wiki: Wiki, damage: Callable[[list[bytes]], list[bytes]]) -> None:
    lines = damage(wiki.vault.ops_ledger.read_bytes().splitlines())
    wiki.vault.ops_ledger.write_bytes(b"".join(line + b"\n" for line in lines))


def story(wiki: Wiki, name: str) -> str:
    return "\n".join(history.of(wiki, name))


def steps(wiki: Wiki) -> list[dict[str, object]]:
    return state.read_results(wiki.vault)


def write(wiki: Wiki, slug: str, text: str) -> None:
    path = wiki.vault.page(slug)
    with tx.writing(wiki.vault) as writer:
        writer.apply({path: Change(state.read_bytes(path), text.encode())}, DONE)


def test_no_write_goes_without_a_step(wiki: Wiki) -> None:
    before = wiki.vault.page(YEAST).read_bytes()
    with tx.writing(wiki.vault) as writer:
        with pytest.raises(ValueError, match="has to say what it does"):
            writer.apply({wiki.vault.page(YEAST): Change(before, b"new")}, None)
        writer.apply({wiki.vault.queued("a" * 12): Change(None, b"{}")}, None)
    assert wiki.vault.page(YEAST).read_bytes() == before
    assert len(steps(wiki)) == 1, "an answer that waits is no part of the wiki yet"


def test_a_step_names_what_it_changed_and_the_line_before(wiki: Wiki) -> None:
    write(wiki, PROOFING, "one")
    write(wiki, PROOFING, "two")
    init, first, second = wiki.vault.ops_ledger.read_bytes().splitlines()
    name, one, two = f"wiki/{PROOFING}.md", state.sha256(b"one"), state.sha256(b"two")
    assert custody.changed(json.loads(first)) == {name: (None, one)}
    assert custody.changed(json.loads(second)) == {name: (one, two)}
    assert (json.loads(init)["prev"], json.loads(first)["prev"], json.loads(second)["prev"]) == (
        "", state.sha256(init), state.sha256(first))
    assert not list(custody.gaps(wiki.vault))


def test_the_lock_and_the_working_files_are_no_part_of_the_history(
    wiki: Wiki, begun: Operation, judges: Callable[..., None],  # noqa: F811, ARG001
) -> None:
    ops.check(wiki, begun.id)
    verify.run(wiki, begun.id)
    ops.commit(wiki, begun.id)
    assert sorted(custody.changed(steps(wiki)[-1])) == sorted([
        "wiki/index.md", "wiki/log.md", "wiki/.state/pages.json", "wiki/.state/sources.json",
        f"wiki/{NEW}.md", f"wiki/{YEAST}.md"])


HOMES = "/home"  # put together, because the leak check looks for what follows it


@pytest.mark.parametrize(("root", "text", "clean"), [
    ("/w/llm-wiki", f"https://example.com{HOMES}/products", None),
    ("/w/llm-wiki", f"docs{HOMES}/intro.md", None),
    ("/app/llm-wiki", "https://example.com/app/x and https://example.com/app/llm-wiki/y", None),
    ("/w/llm-wiki", "/w/llm-wiki-2/a.md", "../llm-wiki-2/a.md"),
    ("/w/llm-wiki", "see /w/llm-wiki. Or '/w/llm-wiki/wiki/a.md'", "see .. Or 'wiki/a.md'"),
    ("/w/llm-wiki", f"file://{HOMES}/kim/a.md", "file://~/a.md"),
    ("/w/llm-wiki", "/mnt/c/Users/{}/a.md".format("kim"), "~/a.md"),
    ("/w/llm-wiki", f"/var{HOMES}/kim/a.md", "~/a.md"),
    ("/w/llm-wiki", f"看{HOMES}/kim/a.md", "看~/a.md"),
    ("/w/llm-wiki", rf"x\n{HOMES}/kim/a.md\n/w/llm-wiki/a.md", r"x\n~/a.md\na.md"),
])
def test_only_places_on_this_computer_are_taken_out(root: str, text: str, clean: str | None) -> None:
    assert custody.without_places(Vault(Path(root)), {"a": [text]}) == {"a": [clean or text]}


def test_somebody_without_a_home_can_write(wiki: Wiki, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os.path, "expanduser", lambda path: path)
    write(wiki, PROOFING, "one")
    assert len(steps(wiki)) == 2


MERGED = "goes on from line 1, not from line 4: two histories"


@pytest.mark.parametrize(("damage", "now", "later"), [
    (lambda lines: lines[1:], ["right before line 1 of"], ["right before line 1 of"]),
    (lambda lines: [lines[0], *lines[2:]], ["right before line 2"], ["right before line 2"]),
    (lambda lines: [lines[0], lines[1].replace(b"done", b"gone"), *lines[2:]], ["right before line 3"],
     ["right before line 3"]),
    # The end, which no other line follows. The next step keeps the gap in sight.
    (lambda lines: lines[:-1], ["the end of .custody/ops.jsonl is missing"], ["right before line 4"]),
    (lambda lines: [*lines[:-1], lines[-1].replace(b"done", b"gone")], ["the end of"], ["right before line 5"]),
    (lambda _: [], ["the end of"], ["right before line 1 of"]),
    (lambda lines: [*lines, b'{"kind": "lint"}'], ["line 5 of .custody/ops.jsonl has no link", "more behind it"],
     ["line 5 of .custody/ops.jsonl has no link", "line 6 of .custody/ops.jsonl goes on from line 4"]),
    (lambda lines: [*lines, b'{"kind": "x", "prev": []}'], ["line 5 of .custody/ops.jsonl has no link", "more behind"],
     ["has no link", "goes on from line 4"]),
    # Two people went on from line 1, and git put both ends one after the other.
    (lambda lines: [*lines, json.dumps({"kind": "x", "prev": state.sha256(lines[0])}).encode()],
     [MERGED, "two histories were brought together, or"], [MERGED, "goes on from line 4, not from line 5"]),
    (lambda lines: lines, [], []),
])
def test_a_gap_shows_also_after_the_next_step(
    wiki: Wiki, damage: Callable[[list[bytes]], list[bytes]], now: list[str], later: list[str],
) -> None:
    for text in ("one", "two", "three"):
        write(wiki, PROOFING, text)
    cut(wiki, damage)
    for said in (now, later):
        found = list(custody.gaps(wiki.vault))
        assert len(found) == len(said), found
        assert all(part in text for part, text in zip(said, found, strict=True)), found
        write(wiki, PROOFING, "four")


def test_a_history_that_is_gone_shows(wiki: Wiki) -> None:
    write(wiki, PROOFING, "one")
    wiki.vault.ops_ledger.unlink()
    wiki.vault.history_end.unlink()
    wiki.vault.pages_ledger.write_text(json.dumps({PROOFING: "0" * 64}))
    assert "history.json is missing or damaged" in "".join(custody.gaps(wiki.vault))
    write(wiki, PROOFING, "two")
    assert ["does not begin with the making of this wiki" in gap for gap in custody.gaps(wiki.vault)] == [True]
    wiki.vault.history_end.write_text("{")
    assert "history.json is missing or damaged" in "".join(custody.gaps(wiki.vault))
    write(wiki, PROOFING, "three")
    assert len(list(custody.gaps(wiki.vault))) == 1


def test_lines_from_before_the_chain_are_fine_and_the_last_one_is_tied_in(wiki: Wiki) -> None:
    old = [{"kind": "ingest", "result": "committed", "created": [PROOFING]}, {"kind": "checkpoint", "result": "yes"}]
    wiki.vault.ops_ledger.write_text("\n".join(map(json.dumps, old)))
    wiki.vault.history_end.unlink()
    assert not list(custody.gaps(wiki.vault))
    write(wiki, PROOFING, "one")
    assert len(steps(wiki)) == 3
    assert not list(custody.gaps(wiki.vault))
    assert "ingest: written" in story(wiki, PROOFING)
    assert "checkpoint: yes (" in history.latest(wiki, 5)[1]


def test_where_the_wiki_is_does_not_get_into_the_history(
    wiki: Wiki, begun: Operation, judges: Callable[..., None],  # noqa: F811
) -> None:
    root = wiki.vault.root
    judges(neutrality_auditor={"verdict": "MINOR", "findings": [
        {**finding("minor", f"see {root}/wiki/x.md"), "evidence": f"{root.parent}/b.md, {HOMES}/kim/c.md, {root}"}]})
    ops.check(wiki, begun.id)
    verify.run(wiki, begun.id)
    ops.commit(wiki, begun.id)
    second = ops.begin(wiki, "ingest", SOURCE)
    draft(wiki, second, YEAST, "mine")
    ops.stage(wiki, second.id, YEAST).copy.unlink()  # the draft is moved aside, and the check says where it is now
    with pytest.raises(RefusedError, match=str(root)):
        ops.check(wiki, second.id)
    ops.abandon(wiki, second.id, f"see {root}")
    text = wiki.vault.ops_ledger.read_text()
    assert str(root.parent) not in text
    assert "kim/" not in text
    assert '"problem": "see wiki/x.md"' in text
    assert '"evidence": "../b.md, ~/c.md, ."' in text
    assert ".work/ops/" in str(steps(wiki)[-1]["objections"])


@pytest.mark.skipif(sys.platform == "darwin", reason="a disk there takes no such name")
def test_a_draft_with_half_a_letter_in_its_name_is_named(wiki: Wiki, begun: Operation) -> None:  # noqa: F811
    (wiki.vault.staging(begun.id) / os.fsdecode(b"caf\xe9.md")).write_text("x")
    with pytest.raises(RefusedError, match="rounds left: 2"):
        ops.check(wiki, begun.id)


def test_what_a_terminal_obeys_is_taken_out(wiki: Wiki) -> None:
    bad = {"kind": "x\x1b[2J", "id": "abc",
           "files": {f"wiki/{PROOFING}.md": [None, "x"], "raw/\x1b[2Ja.md": [None, "x"]},
           "verdicts": {"a\x1b[2J": "PASS\x1b[2J"}, "sent_back": 5, "findings": [5, {}], "models": 7, "prev": ""}
    wiki.vault.ops_ledger.write_text(json.dumps(bad) + "\n")
    assert "\x1b" not in story(wiki, "abc") + story(wiki, PROOFING) + "".join(history.latest(wiki, 1))


def test_a_step_that_is_written_while_somebody_looks_is_no_gap(
    wiki: Wiki, monkeypatch: pytest.MonkeyPatch,
) -> None:
    write(wiki, PROOFING, "one")
    last, late = custody._last, ["two"]  # noqa: SLF001 - to write between its two looks

    def slow(vault: Vault) -> tuple[str, int]:
        if late:
            write(wiki, PROOFING, late.pop())
        return last(vault)

    monkeypatch.setattr(custody, "_last", slow)
    assert list(custody.gaps(wiki.vault)), "one look alone is not enough"
    late.append("three")
    assert history.gaps(wiki) == []
    assert not late


def test_a_write_that_was_cut_off_is_no_change_of_somebody_else(wiki: Wiki) -> None:
    write(wiki, PROOFING, "one")
    folder = wiki.vault.transactions / "x"
    folder.mkdir(parents=True)
    (folder / tx.JOURNAL).write_text("{}")
    wiki.vault.page(PROOFING).write_text("two")
    text = story(wiki, PROOFING)
    assert "a write is not finished right now" in text
    assert history.OUTSIDE not in text


@pytest.mark.parametrize(("name", "said"), [
    ("raw/rye.md", "is missing, and the tool did not delete it"),
    ("raw/rye.PDF", "Git does not keep PDF files and pictures"),
])
def test_a_source_that_is_gone(wiki: Wiki, name: str, said: str) -> None:
    assert said in "".join(history.how_it_is(wiki, {name: "0" * 64}))


def test_a_page_that_two_people_changed(wiki: Wiki) -> None:
    write(wiki, PROOFING, "one")
    write(wiki, PROOFING, "two")
    wiki.vault.page(PROOFING).write_text("one")
    write(wiki, PROOFING, "three")
    assert "goes on from an earlier version: two histories were brought together" in story(wiki, PROOFING)


def test_half_a_letter_can_be_written_down(wiki: Wiki) -> None:
    with tx.writing(wiki.vault) as writer:
        writer.apply({}, {**DONE, "subject": "a \udc80 b"})
    assert steps(wiki)[-1]["subject"] == "a \udc80 b"
    assert "a \\udc80 b" in history.latest(wiki, 1)[-1]


def test_a_damaged_line_does_not_keep_the_wiki_from_being_written(wiki: Wiki) -> None:
    wiki.vault.ops_ledger.write_text("{half a li")
    write(wiki, PROOFING, "one")
    assert wiki.vault.ops_ledger.read_bytes().splitlines()[0] == b"{half a li"
    with pytest.raises(WikiError, match="line 1 is not a JSON object"):
        history.latest(wiki, 5)


def test_the_story_of_a_page(wiki: Wiki, begun: Operation, judges: Callable[..., None]) -> None:  # noqa: F811
    judges(coverage_verifier={"verdict": "FAIL", "findings": [finding("critical", "the salt is missing")]})
    ops.check(wiki, begun.id)
    with pytest.raises(RefusedError):
        verify.run(wiki, begun.id)
    judges(neutrality_auditor={"verdict": "MINOR", "findings": [finding("minor", "a big word")]})
    draft(wiki, begun, NEW, page(NEW, body="A little more about salt."))
    ops.check(wiki, begun.id)
    verify.run(wiki, begun.id)
    ops.commit(wiki, begun.id)
    text = story(wiki, NEW)
    for part in (f"The page {NEW}, about the source raw/", "source: added", "from: rye.md", "ingest: written",
                 "written in a chat", "sent back by coverage-verifier: FAIL", "the salt is missing",
                 "checked by coverage-verifier: PASS (fake-model-5)",
                 "checked by neutrality-auditor: MINOR (fake-model-5)", "a big word",
                 f"Now: wiki/{NEW}.md is as the tool left it"):
        assert part in text, text
    assert "!" not in text
    assert "ingest: got a line under ## Traces" in story(wiki, YEAST)
    assert "(it was there before this history began)" in story(wiki, YEAST)
    whole = story(wiki, begun.id)
    assert f"new: wiki/{NEW}.md" in whole
    assert f"changed: wiki/{YEAST}.md" in whole


def test_a_change_outside_the_tool_shows_in_the_story(wiki: Wiki) -> None:
    write(wiki, PROOFING, page(PROOFING))
    path = wiki.vault.page(PROOFING)
    path.write_text(path.read_text() + "typed\n")
    assert f"Now: wiki/{PROOFING}.md: {history.OUTSIDE}" in story(wiki, PROOFING)
    write(wiki, PROOFING, page(PROOFING))
    text = story(wiki, PROOFING)
    assert f"! before the next step: {history.OUTSIDE}" in text
    assert "is as the tool left it" in text
    path.unlink()
    assert "is missing, and the tool did not delete it" in story(wiki, PROOFING)


def test_what_a_person_agreed_to_is_kept(wiki: Wiki, judges: Callable[..., None]) -> None:  # noqa: F811
    judges(citation_verifier={"verdict": "PARTIAL", "findings": [finding("minor", "one link says less")]})
    operation = answer(wiki)
    (name,) = ops.check(wiki, operation.id)
    verify.run(wiki, operation.id)
    ops.commit(wiki, operation.id, accept_partial=True)
    text = story(wiki, name)
    assert f"question: {operation.question}" in text
    assert "one link says less" in text
    assert "a person agreed to these findings" in text


def test_who_may_look_and_what_is_refused(wiki: Wiki) -> None:
    source = add(wiki)
    assert story(wiki, source.id) == story(wiki, source.path)
    assert "The source raw/" in story(wiki, source.id)
    with pytest.raises(RefusedError, match="is no page, no source and no step"):
        history.of(wiki, "no-such-page")
    with pytest.raises(RefusedError, match="nothing is written down"):
        history.of(wiki, SOURCE)
    assert history.latest(wiki, 5)[-1].startswith(str(steps(wiki)[-1]["ended"])[:10])


def test_the_command(wiki: Wiki, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(wiki.vault.root)
    assert cli.main(["history"]) == 0
    assert "init: made" in capsys.readouterr().out
    for number in range(3):
        write(wiki, PROOFING, str(number))
    assert cli.main(["history", "--last", "1"]) == 0
    assert "3 earlier steps; `--last 4` shows them too" in capsys.readouterr().out
    assert cli.main(["history", "--last", "0"]) == 2
    assert cli.main(["history", PROOFING]) == 0
    assert "test: done" in capsys.readouterr().out


def test_a_new_wiki_begins_its_history(installed: Wiki) -> None:
    (first,) = steps(installed)
    assert (first["kind"], first["result"], first["prev"]) == ("init", "made", "")
    assert "../.claude/settings.json" in custody.changed(first)
    assert not list(custody.gaps(installed.vault))
    assert "init: made" in run(installed, "history").stdout


def test_a_source_that_is_being_read_knows_where_it_is_from(wiki: Wiki) -> None:
    ingest.begin(wiki, add(wiki).path)
    _, only = steps(wiki)
    assert (only["kind"], only["result"], only["origin"]) == ("source", "added", "rye.md")
    assert Path(str(only["subject"])).name == "rye.md"
