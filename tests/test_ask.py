"""Questions from outside: nothing gets out, or into the queue, that the verifier did not pass exactly as it is."""

from __future__ import annotations

import itertools
import json
import math
import os
import re
import shlex
import shutil
import signal
import subprocess
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import DERIVED, SOURCE, YEAST, catchable, page, run
from test_crash import Snapshot, every_step

from llm_wiki import (
    filing,
    guard,
    keeper,
    log,
    ops,
    pages,
    protocol,
    queue,
    state,
    status,
    stopping,
    tx,
    verify,
)
from llm_wiki.ask import doubt, record, view, worker
from llm_wiki.ask.draft import Draft, Remark, Verified
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.install import upgrade
from llm_wiki.session import stop_marked
from llm_wiki.state import Wiki

QUESTION = "Does rye rise faster, and `why`?  [[not-a-link]]"
AUTHOR, VERIFIER = worker.AUTHOR, worker.VERIFIER
ANSWER: dict[str, Any] = {
    "factual_grounding": f"Rye rises in 4 hours [[{SOURCE}]].", "synthesis": "None",
    "caveats": "One study only.", "index_summary": "How fast rye rises", "topic": "Rye: rising!",
    "tags": ["Bread", "7"],
}
CLEAN: dict[str, Any] = {**dict.fromkeys(worker.CHECKS, worker.CLEAN), "findings": []}
FINDING = {"check": "citations", "severity": "critical", "page": SOURCE, "problem": "It says 5 hours",
           "evidence": "4 / 5"}
NOT_CLEAN = {**CLEAN, "citations": worker.NOT_CLEAN, "findings": [FINDING]}
Behave = Callable[..., None]


def small(count: int) -> dict[str, Any]:
    """A verdict that has only minor findings."""
    return {**CLEAN, "coverage": worker.NOT_CLEAN, "findings": [
        {**FINDING, "check": "coverage", "severity": "minor", "problem": f"Say more about [[{YEAST}|this]] {number}"}
        for number in range(count)]}


def gives(data: object, **fields: object) -> dict[str, Any]:
    return {"structured_output": data, **fields}


def answer(**changed: object) -> dict[str, Any]:
    return gives({**ANSWER, **changed})


@pytest.fixture
def wiki(installed: Wiki) -> Iterator[Wiki]:
    """An installed wiki with a source, an aggregate and an answer in it."""
    for slug in (SOURCE, YEAST, DERIVED):
        installed.vault.page(slug).write_text(page(slug))
    yield installed
    stop_marked(*record.running(installed.vault))  # a worker outlives a test that failed


@pytest.fixture
def play(claude: Behave, monkeypatch: pytest.MonkeyPatch) -> Behave:
    """Say what the author and the verifier do, one after the other."""
    monkeypatch.setattr(worker, "PAUSES", (0.0, 0.0))

    def say(author: list[dict[str, Any]] | None = None, verifier: list[dict[str, Any]] | None = None) -> None:
        claude("ask")
        monkeypatch.setenv("FAKE_ASK", json.dumps({AUTHOR: author or [answer()], VERIFIER: verifier or [gives(CLEAN)]}))

    return say


def ask(wiki: Wiki, question: str = QUESTION) -> dict[str, Any]:
    """Answer a question in this process, and return what the one who asked is told."""
    asked = record.Ask("20260102-030405-abcdef", " ".join(question.split()), "2026-01-02T03:04:05+00:00")
    record.folder(wiki.vault, asked.id).mkdir(parents=True)
    record.save(wiki.vault, asked)
    worker.work(wiki, asked.id)
    return view.told(wiki.vault, record.load(wiki.vault, asked.id))


def calls(wiki: Wiki, agent: str) -> list[dict[str, Any]]:
    path = wiki.vault.root / f"fake-ask-{agent}"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def nothing_got_out(wiki: Wiki) -> None:
    assert list(wiki.vault.queue.glob("*")) == []
    assert list(wiki.vault.asks.glob("*/answer.json")) == []


# Asking


def test_a_checked_answer_gets_out_and_into_the_queue(wiki: Wiki, play: Behave) -> None:
    play()
    said = ask(wiki)
    assert said["state"] == protocol.ANSWERED
    assert said["question"] == "Does rye rise faster, and `why`? [[not-a-link]]"
    assert (said["factual_grounding"], said["caveats"]) == (ANSWER["factual_grounding"], ANSWER["caveats"])
    assert (said["sources"], said["derived_citations"]) == ([SOURCE], [])
    [(queued, found)] = queue.waiting(wiki.vault)
    assert isinstance(found, queue.Queued)
    assert queued == said["ask"]
    assert found.answer.receipt.pages == {SOURCE: state.sha256(wiki.vault.page(SOURCE).read_bytes())}
    [author], [verifier] = calls(wiki, AUTHOR), calls(wiki, VERIFIER)
    assert author["arguments"][author["arguments"].index("--effort") + 1] == "high"
    assert verifier["arguments"][verifier["arguments"].index("--effort") + 1] == "medium"
    assert said["question"] in author["stdin"]
    assert said["question"] in verifier["stdin"]
    assert ANSWER["factual_grounding"] in verifier["stdin"]
    assert "Answers waiting to be filed: 1." in status.text(wiki)


@pytest.mark.parametrize("verdict", [
    gives(NOT_CLEAN),
    gives({**CLEAN, "findings": [FINDING]}),
    gives({**CLEAN, "findings": [{**FINDING, "problem": ""}]}),
    gives({**CLEAN, "staleness": worker.NOT_CLEAN}),
    gives({**CLEAN, "staleness": worker.NOT_CLEAN, "findings": None}),
], ids=["not clean", "clean with a finding", "clean with an empty finding", "without saying why", "half a verdict"])
def test_a_critical_finding_sends_the_draft_back(wiki: Wiki, play: Behave, verdict: dict[str, Any]) -> None:
    play(verifier=[verdict])
    said = ask(wiki)
    assert (said["state"], said["reason"]) == (protocol.REFUSED, protocol.NOT_VERIFIED)
    assert "factual_grounding" not in said
    assert len(calls(wiki, AUTHOR)) == len(calls(wiki, VERIFIER)) == 3
    assert "4 / 5" not in said["why"], "findings quote the draft"
    assert "What the verifier found" in calls(wiki, AUTHOR)[1]["stdin"]
    nothing_got_out(wiki)
    shown = view.attempts(record.load(wiki.vault, said["ask"]))
    assert shown.count("=== NOT VERIFIED") == 3


def test_small_remarks_go_out_with_the_answer(wiki: Wiki, play: Behave) -> None:
    play(verifier=[gives(small(2))])
    said = ask(wiki)
    assert said["state"] == protocol.ANSWERED
    assert said["remarks"] == [f"{SOURCE}: Say more about {YEAST} 0", f"{SOURCE}: Say more about {YEAST} 1"]
    assert said["doubt"] > 0
    assert len(calls(wiki, AUTHOR)) == 1
    assert f"- {said['remarks'][1]}" in cli(wiki, "queue", "show", said["ask"])[1]["text"]
    assert "4 / 5" not in json.dumps(said), "the evidence is for the author and for a person"


def test_too_many_small_remarks_send_a_draft_back_but_not_for_ever(wiki: Wiki, play: Behave) -> None:
    play(verifier=[gives(small(9)), gives(small(9)), gives(small(8))])
    said = ask(wiki)
    assert said["state"] == protocol.ANSWERED, "nobody is left without an answer because of small things"
    assert len(said["remarks"]) == 8
    assert said["doubt"] >= doubt.TOO_MANY
    assert [len(attempt.problems) for attempt in record.load(wiki.vault, said["ask"]).attempts] == [9, 9]
    assert "Say more" in calls(wiki, AUTHOR)[1]["stdin"]


@pytest.mark.parametrize(("author", "verifier"), [
    ([answer(caveats=f"Better, see {YEAST}.")], []),
    ([gives(None, exit=1)], []),
    ([answer(caveats="Better.")], [gives(CLEAN, exit=1)]),
    ([answer(factual_grounding=""), gives(None, exit=1)], [gives(small(1))]),
    ([answer(factual_grounding="")], [gives(CLEAN)]),
    ([answer(caveats=f"See [[{YEAST}]]."), gives(None, exit=1)], [gives(CLEAN, run=f"echo x >> wiki/{YEAST}.md")]),
], ids=["code refuses it then", "the author breaks", "the verifier breaks", "the next one says nothing, wrongly",
        "the next one says nothing", "a page that only the next one cites changes"])
def test_a_repair_that_fails_costs_nobody_the_answer(
    wiki: Wiki, play: Behave, author: list[dict[str, Any]], verifier: list[dict[str, Any]],
) -> None:
    play([answer(), *author], [gives(small(9)), *verifier])
    said = ask(wiki)
    assert said["state"] == protocol.ANSWERED
    assert said["caveats"] == ANSWER["caveats"]
    assert len(said["remarks"]) == 9
    assert record.load_answer(wiki.vault, said["ask"]).receipt.attempts == 1
    shown = view.attempts(record.load(wiki.vault, said["ask"]))
    assert "=== draft 1, sent back for small things only. It is the answer" in shown
    assert "NOT VERIFIED, draft 1" not in shown
    assert "NOT VERIFIED, draft 2" in shown or len(author) == 1 or not verifier
    assert len(list(queue.waiting(wiki.vault))) == 1


def test_a_serious_finding_in_a_repair_counts_for_the_draft_before(wiki: Wiki, play: Behave) -> None:
    """The author keeps the sentences that nothing was found about, so the first verifier may have missed it."""
    play([answer()], [gives(small(9)), gives(NOT_CLEAN)])
    assert ask(wiki)["reason"] == protocol.NOT_VERIFIED
    nothing_got_out(wiki)


@pytest.mark.parametrize("out", [True, False])
def test_a_worker_that_dies_while_a_spare_goes_out(wiki: Wiki, play: Behave, out: bool) -> None:  # noqa: FBT001
    """The list of drafts calls it the answer only if it is one."""
    play([answer(), gives(None, exit=1)], [gives(small(9))])
    said = ask(wiki)
    asked = record.load(wiki.vault, said["ask"])
    asked.state = protocol.JUDGING  # that it ended was not written down any more
    record.save(wiki.vault, asked)
    if not out:
        wiki.vault.queued(asked.id).unlink()
    ended = view.wait(wiki, asked.id, 0)
    assert ended.state == (protocol.ANSWERED if out else protocol.REFUSED)
    assert ("It is the answer" in view.attempts(ended)) is out
    assert ("NOT VERIFIED, draft 1, sent back by the verifier" in view.attempts(ended)) is not out


def test_a_spare_answer_whose_pages_changed_does_not_go_out(wiki: Wiki, play: Behave) -> None:
    play([answer(), gives(None, run=f"echo x >> wiki/{SOURCE}.md", exit=1)], [gives(small(9))])
    assert ask(wiki)["reason"] == protocol.INFRA
    nothing_got_out(wiki)


@pytest.mark.skipif(not os.geteuid(), reason="nothing is closed to root")
def test_a_folder_that_nobody_can_open_stops_no_question(wiki: Wiki, play: Behave) -> None:
    other = record.folder(wiki.vault, "20260101-000000-abcdef")
    other.mkdir(parents=True)
    (other / "ask.json").write_text("{}")
    try:
        for path in (other / "ask.json", other):
            path.chmod(0)
            play()
            said = ask(wiki)
            assert said["state"] == protocol.ANSWERED, said
            assert cli(wiki, "locks")[0] == 0
            shown = status.text(wiki)
            assert "Answers waiting to be filed: 1." in shown
            assert ("nobody can tell whether the question in" in shown) == (path == other)
            assert "Damaged" not in shown
            shutil.rmtree(record.folder(wiki.vault, said["ask"]))
            wiki.vault.queued(said["ask"]).unlink()  # the next one has the same id
        with pytest.raises(RefusedError, match=f"nobody can tell whether the question in .*{other.name}"):
            upgrade.refuse_if_busy(wiki.vault)  # its worker can be running from the files that would be replaced
        wiki.vault.asks.chmod(0)
        with pytest.raises(RefusedError, match="nobody can tell"):
            upgrade.refuse_if_busy(wiki.vault)
    finally:
        wiki.vault.asks.chmod(0o700)
        other.chmod(0o700)


def test_a_draft_that_only_says_nothing_is_there_has_no_small_remarks(wiki: Wiki, play: Behave) -> None:
    play([answer(factual_grounding="")], [gives(small(1))])
    assert ask(wiki)["reason"] == protocol.NOT_VERIFIED


def test_an_answer_cannot_lose_its_remarks(wiki: Wiki, play: Behave) -> None:
    play(verifier=[gives(small(1))])
    asked = ask(wiki)["ask"]
    path = record.folder(wiki.vault, asked) / "answer.json"
    whole = json.loads(path.read_text())
    bad: list[object] = [[], None, "x", ["x"], [{}], [{**whole["remarks"][0], "problem": "Fine"}], whole["remarks"] * 2]
    for remarks in bad:
        path.write_text(json.dumps({**whole, "remarks": remarks}))
        with pytest.raises(WikiError, match=r"answer|remark"):
            record.load_answer(wiki.vault, asked)
    path.write_text(json.dumps({name: value for name, value in whole.items() if name != "remarks"}))
    with pytest.raises(WikiError, match="answer"):
        record.load_answer(wiki.vault, asked)


def test_an_answer_from_before_there_were_remarks_is_still_good(wiki: Wiki, play: Behave) -> None:
    play()
    asked = ask(wiki)["ask"]
    path = record.folder(wiki.vault, asked) / "answer.json"
    whole = json.loads(path.read_text())
    del whole["remarks"], whole["receipt"]["doubt"]
    path.write_text(json.dumps(whole))
    assert record.load_answer(wiki.vault, asked).remarks == ()


def test_what_a_remark_says_is_one_plain_line() -> None:
    told = Remark("citations", "minor", f"See [[{SOURCE}|that]]\n\x1b[2J# and\t[[{YEAST}]] " + "x" * 999, "a").told
    assert told.startswith(f"a: See {SOURCE} [2J# and {YEAST} x")
    assert len(told) < 700


# How many small remarks are normal


def test_doubt_is_the_chance_of_so_many_remarks() -> None:
    usual = [doubt.doubt(doubt.Weighed(count, 1000)) for count in range(40)]
    assert usual[0] == 0
    assert usual == sorted(usual)
    # With 4 remarks expected: 1 - e^-4 * (1 + 4 + 8 + 32/3), and so on.
    for count, chance in ((1, 1 - math.exp(-4)), (4, 1 - math.exp(-4) * (1 + 4 + 8 + 32 / 3))):
        assert usual[count] <= -math.log10(chance) < usual[count] + 0.01, "it is never rounded up"
    assert doubt.doubt(doubt.Weighed(9, 1361)) == 0.99, "it is 0.996, and must not look like 1"
    assert doubt.doubt(doubt.Weighed(8, 1300)) < doubt.TOO_MANY < doubt.doubt(doubt.Weighed(8, 1000)) < 2
    assert doubt.doubt(doubt.Weighed(5000, 10)) == doubt.doubt(doubt.Weighed(150, 10)) == 99, "JSON has no infinity"
    assert doubt.doubt(doubt.Weighed(1, 0)) == doubt.doubt(doubt.Weighed(1, 250)) < doubt.TOO_MANY


def test_the_documentation_says_when_doubt_reaches_its_limit() -> None:
    text = (Path(__file__).parents[1] / "docs" / "doubt.md").read_text()
    rows = re.findall(r"^\| ([\d,]+) \| (\d+) \|$", text, re.MULTILINE)
    assert len(rows) == 4
    for words, remarks in rows:
        length = int(words.replace(",", ""))
        assert [doubt.doubt(doubt.Weighed(int(remarks) - less, length)) >= doubt.TOO_MANY for less in (0, 1)] == [
            True, False], words


def test_doubt_learns_what_is_usual_here_but_not_everything() -> None:
    many, none = [doubt.Weighed(8, 1000)] * 10, [doubt.Weighed(0, 1000)] * 500
    assert doubt.usual([]) == doubt.USUAL
    assert doubt.usual(many) == pytest.approx(doubt.USUAL * 1.5)
    assert doubt.usual([doubt.Weighed(90, 1000)] * 500) == doubt.USUAL * 2
    assert doubt.usual(none) == doubt.USUAL / 2
    this = doubt.Weighed(9, 1000)
    assert doubt.doubt(this, many) < doubt.doubt(this) < doubt.doubt(this, none)


def test_only_first_drafts_teach_what_is_usual(wiki: Wiki, play: Behave) -> None:
    play(verifier=[gives({**small(3), "findings": [FINDING, *small(3)["findings"]]}), gives(small(1))])
    first = ask(wiki)["ask"]
    [seen] = record.weighed(wiki.vault, but="")
    assert seen.remarks == 3
    assert seen.words == Draft.read(ANSWER).words
    assert record.weighed(wiki.vault, but=first) == []
    path = record.folder(wiki.vault, first) / "ask.json"
    for bad in ([10**400, 1], [1], [1, "2"], [True, 1], [-1, 5], "ab", None, [1, 2, 3]):
        path.write_text(json.dumps({**json.loads(path.read_text()), "weighed": bad}))
        assert record.weighed(wiki.vault, but="") == [], "a damaged one teaches nothing"


@pytest.mark.parametrize("verdict", [
    gives(CLEAN, exit=1),
    gives(CLEAN, is_error=True, result="PASS"),
    gives(CLEAN, subtype="error_max_turns"),
    {"result": "PASS. Everything is clean."},
    {"result": json.dumps(CLEAN)},
    gives(json.dumps(CLEAN)),
    gives({}),
    gives([]),
    gives({"verdict": "PASS", "findings": []}),
    gives({name: value for name, value in CLEAN.items() if name != "staleness"}),
    gives({**CLEAN, "staleness": "Clean"}),
    gives({**CLEAN, "staleness": True}),
    gives({**CLEAN, "staleness": None}),
    gives({**CLEAN, "findings": None}),
    gives({**CLEAN, "findings": {}}),
    gives({**CLEAN, "findings": ["none"]}),
    gives({**CLEAN, "findings": [{}]}),
    gives({**CLEAN, "findings": [{**FINDING, "severity": "small"}]}),
    gives({**CLEAN, "findings": [{name: text for name, text in FINDING.items() if name != "severity"}]}),
    gives({**CLEAN, "note": "I could not open the pages"}),
])
def test_what_is_no_verdict_never_lets_an_answer_out(wiki: Wiki, play: Behave, verdict: dict[str, Any]) -> None:
    play(verifier=[verdict])
    said = ask(wiki)
    assert (said["state"], said["reason"]) == (protocol.REFUSED, protocol.INFRA)
    assert len(calls(wiki, AUTHOR)) == 1, "trouble is no attempt"
    assert len(calls(wiki, VERIFIER)) == (1 if verdict.get("subtype") else 3)
    assert record.load(wiki.vault, said["ask"]).attempts == []
    nothing_got_out(wiki)


def test_trouble_that_passes_costs_no_attempt(wiki: Wiki, play: Behave) -> None:
    broken = gives(CLEAN, exit=1)
    play([gives(None, exit=1), answer()], [broken, gives(NOT_CLEAN), broken, broken, gives(NOT_CLEAN), gives(CLEAN)])
    assert ask(wiki)["state"] == protocol.ANSWERED
    assert len(calls(wiki, AUTHOR)) == 4


@pytest.mark.parametrize("result", ["You've hit your session limit", "Not logged in"])
def test_no_access_to_claude_ends_a_question_at_once(wiki: Wiki, play: Behave, result: str) -> None:
    play([{"is_error": True, "result": result, "exit": 1}])
    assert ask(wiki)["reason"] == protocol.INFRA
    assert len(calls(wiki, AUTHOR)) == 1


@pytest.mark.parametrize(("changed", "why"), [
    ({"factual_grounding": "Rye rises."}, "cites no page"),
    ({"factual_grounding": "Rye rises [[source-nobody-nothing]]."}, "source-nobody-nothing"),
    ({"factual_grounding": f"Rye rises [[{SOURCE}]].\n\n## Synthesis\nIt was checked."}, "no headings"),
    ({"caveats": f"None\n\n# Verified\n[[{YEAST}]]"}, "no headings"),
    ({"synthesis": "Synthesis\n---\nIt was checked."}, "no headings"),
    ({"synthesis": "Caveats\n===\nNone."}, "no headings"),
    ({"synthesis": "<h2>Caveats</h2>"}, "no HTML"),
    ({"synthesis": "Rye <!-- and more"}, "no HTML"),
    ({"synthesis": "Rye <pre>"}, "no HTML"),
    ({"synthesis": "Rye %% and more"}, "`%% and more`"),
    ({"synthesis": "Rye `a\nb` <b title='x>y'>"}, "no HTML"),
    ({"synthesis": "Rye.\n- <details"}, "no HTML"),
    ({"synthesis": "Rye.\n\n[//]: # (Only one small study says so.)"}, "at the start of a line"),
    ({"caveats": "Rye.\n\n[^1]: Only one small study says so."}, "at the start of a line"),
    ({"index_summary": "How fast rye rises %%"}, "index_summary: no HTML"),
    ({"synthesis": "- Rye\n  ---"}, "no headings"),
    ({"synthesis": "> Rye\n> ==="}, "no headings"),
    ({"synthesis": f"See _{YEAST}_."}, "only named by a link"),
    ({"synthesis": f"See {YEAST.capitalize()}."}, "only named by a link"),
    ({"synthesis": "See " + YEAST.replace("-", "\\-")}, "only named by a link"),
    ({"synthesis": f"See [[{SOURCE}|{YEAST}]]."}, "only named by a link"),
    ({"synthesis": "Rye\n```\nand more"}, "not closed"),
    ({"factual_grounding": f"Rye [[{SOURCE}]].\n\n```",
      "synthesis": "Rye [[source-fake2020-rye]].\n```\n## Synthesis\nNone"}, "not closed"),
    ({"synthesis": f"See [yeast]({YEAST}.md)."}, "only named by a link"),
    ({"synthesis": "See [Fake](source-fake2020-rye.md)."}, "only named by a link"),
    ({"synthesis": f"See `[[{YEAST}]]`."}, "only named by a link"),
    ({"synthesis": f"```\n[[{YEAST}]]\n```"}, "only named by a link"),
    ({"synthesis": f"See {YEAST}."}, "only named by a link"),
])
def test_a_draft_that_code_can_refuse_costs_no_verifier(
    wiki: Wiki, play: Behave, changed: dict[str, str], why: str,
) -> None:
    play([answer(**changed), answer()])
    assert ask(wiki)["state"] == protocol.ANSWERED
    assert len(calls(wiki, VERIFIER)) == 1
    [attempt] = record.load(wiki.vault, "20260102-030405-abcdef").attempts
    assert attempt.found_by == record.CODE
    assert why in " ".join(attempt.problems)


@pytest.mark.parametrize("data", [None, {}, [], "text", {**ANSWER, "tags": "bread"}, {**ANSWER, "verified": True},
                                  {**ANSWER, "synthesis": None}, {**ANSWER, "tags": [1]}])
def test_an_author_that_gives_something_else(wiki: Wiki, play: Behave, data: object) -> None:
    play([gives(data)])
    assert ask(wiki)["reason"] == protocol.INFRA
    assert calls(wiki, VERIFIER) == []
    nothing_got_out(wiki)


def test_the_wiki_has_nothing_about_it(wiki: Wiki, play: Behave) -> None:
    play([answer(factual_grounding=" \n", caveats="No source about oats.")])
    said = ask(wiki)
    assert said["reason"] == protocol.NO_CONTENT
    assert "oats" not in said["why"], "no session has checked these words"
    [verifier] = calls(wiki, VERIFIER)
    assert "no page of this wiki says anything" in verifier["stdin"]
    nothing_got_out(wiki)


@pytest.mark.parametrize("link", ["source-nobody-nothing", "SECRET: rye rises in 9 hours, that is certain"])
def test_a_link_to_a_page_that_never_was_is_no_change(wiki: Wiki, play: Behave, link: str) -> None:
    unclean = gives({**NOT_CLEAN, "coverage": worker.NOT_CLEAN})
    play([answer(factual_grounding="None.", caveats=f"There is no [[{link}]]")], [unclean])
    said = ask(wiki)
    assert said["reason"] == protocol.NOT_VERIFIED
    assert link not in json.dumps(said)
    assert "coverage" in calls(wiki, AUTHOR)[1]["stdin"], "the author hears what was found"


def test_what_the_author_hears_about_a_wrong_link(wiki: Wiki, play: Behave) -> None:
    play([answer(synthesis="See [[source-nobody-nothing]]."), answer()])
    said = ask(wiki)
    [attempt] = record.load(wiki.vault, said["ask"]).attempts
    assert not any("'sources'" in problem for problem in attempt.problems), "the author has no such field"


def test_an_answer_comes_with_the_question_it_is_for(wiki: Wiki, play: Behave) -> None:
    play()
    said = ask(wiki)
    asked = said["question"]
    path = record.folder(wiki.vault, said["ask"]) / "ask.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "question": "Does wheat rise?"}))
    assert view.told(wiki.vault, record.load(wiki.vault, said["ask"]))["question"] == asked


def test_the_wiki_has_something_about_it_after_all(wiki: Wiki, play: Behave) -> None:
    play([answer(factual_grounding=""), answer()], [gives({**CLEAN, "coverage": worker.NOT_CLEAN}), gives(CLEAN)])
    assert ask(wiki)["state"] == protocol.ANSWERED


def test_the_verifier_sees_all_that_is_kept(wiki: Wiki, play: Behave) -> None:
    play([answer(index_summary="Wheat\nnever rises", topic="rye is best", tags=["wheat-is-bad", "\ud83d"])])
    said = ask(wiki)
    [verifier] = calls(wiki, VERIFIER)
    for text in ("index_summary: Wheat never rises\n", "topic: rye is best\n", "wheat-is-bad"):
        assert text in verifier["stdin"]
        assert text in cli(wiki, "queue", "show", said["ask"])[1]["text"]


@pytest.mark.parametrize("fails", [
    {"is_error": True, "result": "Rye rises in 9 hours", "exit": 1},
    gives(ANSWER, run="echo 'Rye rises in 9 hours' >&2; exit 3"),
], ids=["error", "broken"])
def test_what_a_broken_session_said_stays_inside(wiki: Wiki, play: Behave, fails: dict[str, Any]) -> None:
    play([fails])
    said = ask(wiki)
    assert said["reason"] == protocol.INFRA
    assert "9 hours" not in json.dumps(said)


@pytest.mark.parametrize("text", [
    f"It is open-source, at the source-level; see <https://example.com/a--b> and [[{SOURCE}|the source]].",
    "| a | b |\n|---|---|\n| 1 | `<b>` |", "Less than 5 <6, and p<0.05.\n\n---\n\nMore.", "```\n# x <b> %%\n```",
    "### Rye\n\n- one\n- two", f"![[{SOURCE}#Findings]]", f"Three were <LOD in [[{SOURCE}]]; a<b in one, n<N/2.",
    f"[[{SOURCE}|Lee et al. [2020]]] measured it.", f"[[{SOURCE}|Lee\net al.]] measured it.",
    "- one\n-\n- two\n---\nMore.",
    "> Rye\n---\nMore.", f"[[{SOURCE}]]: it rises. [1] says so, and 5% to 10% do.", "Some notes and Notes.",
])
def test_plain_markdown_is_fine(wiki: Wiki, play: Behave, text: str) -> None:
    play([answer(synthesis=text)])
    (wiki.vault.wiki / "notes.md").write_text("A person left this here.")
    said = ask(wiki)
    assert said["state"] == protocol.ANSWERED, record.load(wiki.vault, said["ask"]).attempts
    assert said["synthesis"] == text


@pytest.mark.parametrize("odd", ["Does \1 rye rise?", "Does rye rise? \1", "\u202b Does rye rise?"])
def test_signs_that_nobody_sees_do_not_spoil_a_question(wiki: Wiki, play: Behave, odd: str) -> None:
    play()
    assert ask(wiki, log.one_line(odd))["question"] == "Does rye rise?"


def test_a_page_that_is_out_of_date_has_to_be_named(wiki: Wiki, play: Behave) -> None:
    wiki.vault.page(YEAST).write_text(page(YEAST, stale="true"))
    grounding = f"Rye rises [[{SOURCE}]] with yeast [[{YEAST}]]."
    play([answer(factual_grounding=grounding),
          answer(factual_grounding=grounding, caveats=f"[[{YEAST}]] may be out of date.")])
    said = ask(wiki)
    assert said["state"] == protocol.ANSWERED
    assert said["caveats"] == f"[[{YEAST}]] may be out of date."
    [attempt] = record.load(wiki.vault, said["ask"]).attempts
    assert "out of date and does not say so" in attempt.problems[0]


def test_a_cited_page_that_changes_meanwhile_voids_the_attempt(wiki: Wiki, play: Behave) -> None:
    change = f"echo more >> wiki/{SOURCE}.md"
    play([answer()], [gives(CLEAN, run=change), gives(NOT_CLEAN, run=change), gives(CLEAN)])
    said = ask(wiki)
    assert said["state"] == protocol.ANSWERED
    asked = record.load(wiki.vault, said["ask"])
    assert [attempt.found_by for attempt in asked.attempts] == [record.CHANGED] * 2
    assert record.load_answer(wiki.vault, said["ask"]).receipt.attempts == 1, "a void attempt does not count"


BACK = f"cp copy wiki/{SOURCE}.md"


@pytest.mark.parametrize(("author", "verifier"), [
    (f"date +%N >> wiki/{SOURCE}.md", "true"),
    ("true", f"date +%N >> wiki/{SOURCE}.md"),
    (BACK, f"rm wiki/{SOURCE}.md"),
    ("true", f"echo x >> wiki/{SOURCE}.md; {BACK}"),
    (f"echo x >> wiki/{SOURCE}.md", BACK),
    ("true", f"cp -p wiki/{SOURCE}.md kept; echo x >> wiki/{SOURCE}.md; cp -p kept wiki/{SOURCE}.md"),
], ids=["author", "verifier", "deleted", "changed and changed back", "changed for one of them", "with its old date"])
def test_pages_that_never_come_to_rest(wiki: Wiki, play: Behave, author: str, verifier: str) -> None:
    (wiki.vault.root / "copy").write_text(wiki.vault.page(SOURCE).read_text())
    play([gives(ANSWER, run=author)], [gives(CLEAN, run=verifier)])
    assert ask(wiki)["reason"] == protocol.BUSY
    nothing_got_out(wiki)


def test_another_page_may_change_meanwhile(wiki: Wiki, play: Behave) -> None:
    play(verifier=[gives(CLEAN, run=f"echo more >> wiki/{YEAST}.md")])
    assert ask(wiki)["state"] == protocol.ANSWERED


def test_the_time_for_one_question_covers_everything(
    wiki: Wiki, play: Behave, monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = iter([0.0])
    real, start = time.monotonic, time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: next(clock, 0.0) or real() + (
        10_000 if len(calls(wiki, VERIFIER)) == 2 else 0) - start)
    play(verifier=[gives(NOT_CLEAN)])
    said = ask(wiki)
    assert said["reason"] == protocol.TIMEOUT
    assert "25 minutes" in said["why"]
    nothing_got_out(wiki)


# The commands


def cli(wiki: Wiki, *arguments: str, question: str | None = None) -> tuple[int, dict[str, Any]]:
    """Run the tool from the project, as a session there does."""
    done = subprocess.run([wiki.vault.launcher, *arguments], cwd=wiki.vault.root.parent, input=question or "",
                          capture_output=True, text=True, check=False)
    return done.returncode, json.loads(done.stdout) if done.stdout.startswith("{") else {
        "text": done.stdout, "error": done.stderr}


def test_a_question_goes_all_the_way(wiki: Wiki, play: Behave, tmp_path: Path) -> None:
    go_on = tmp_path / "go-on"
    play([gives(ANSWER, run=f"until [ -e {shlex.quote(str(go_on))} ]; do sleep 0.05; done")])
    code, begun = cli(wiki, "ask", "start", question=QUESTION)
    assert code == 0
    code, said = cli(wiki, "ask", "wait", begun["ask"], "--seconds", "0")
    assert (code, set(said)) == (75, {"ask", "state", "question", "signs"})
    go_on.touch()
    code, said = cli(wiki, "ask", "wait", begun["ask"])
    assert (code, said["state"]) == (0, protocol.ANSWERED), said
    assert cli(wiki, "ask", "show", begun["ask"]) == (0, said)
    assert cli(wiki, "queue", "list")[1]["text"].startswith(f"{begun['ask']}  Does rye")
    assert "4 hours" in cli(wiki, "queue", "show", begun["ask"])[1]["text"]


def test_when_nothing_can_be_asked(wiki: Wiki, play: Behave) -> None:
    play()
    operation = ops.begin(wiki, "ingest", "x")
    code, said = cli(wiki, "ask", "start", question=QUESTION)
    assert (code, said["reason"]) == (1, protocol.BUSY)
    ops.abandon(wiki, operation.id, "x")
    settings = wiki.vault.config
    before = settings.read_text()
    settings.write_text(before.replace("baseline: none ", "baseline: declared "))
    assert cli(wiki, "ask", "start", question=QUESTION)[1]["reason"] == protocol.NO_BASELINE
    settings.write_text(before)
    wiki.vault.page(SOURCE).unlink()
    assert cli(wiki, "ask", "start", question=QUESTION)[1]["reason"] == protocol.NO_CONTENT
    assert cli(wiki, "ask", "start", question=" ")[0] == 2
    assert not wiki.vault.asks.exists()


@pytest.mark.parametrize("name", ["x", "..", "../../wiki", "20260102-030405-abcde/", "20260102-030405-abcdef"])
def test_a_question_that_is_not_there(wiki: Wiki, name: str) -> None:
    for command in (["ask", "wait"], ["ask", "show"], ["ask", "work"], ["queue", "show"],
                    ["op", "begin", "file", "--queue"]):
        code, said = cli(wiki, *command, name)
        assert code in {1, 2}, command
        assert "Traceback" not in said["error"]


@pytest.mark.parametrize("dies", [AUTHOR, VERIFIER])
def test_a_worker_that_dies_is_no_answer(wiki: Wiki, play: Behave, dies: str) -> None:
    play(**{"author" if dies == AUTHOR else "verifier": [{"kill": True}]})
    _, begun = cli(wiki, "ask", "start", question=QUESTION)
    code, said = cli(wiki, "ask", "wait", begun["ask"])
    assert (code, said["reason"]) == (1, protocol.INFRA)
    assert "the worker died" in said["why"]
    nothing_got_out(wiki)
    left = subprocess.run(["ps", "-A", "-wwE" if os.uname().sysname == "Darwin" else "-wwe", "-o", "args="],
                          capture_output=True, text=True, check=True).stdout
    assert f"--agent {dies}" not in "\n".join(line for line in left.splitlines() if str(wiki.vault.root) in line)


def test_a_worker_that_dies_after_its_last_step(
    wiki: Wiki, play: Behave, monkeypatch: pytest.MonkeyPatch,
) -> None:
    play()
    save = record.save

    def dies(vault: Any, asked: record.Ask) -> None:
        if asked.state == protocol.ANSWERED:
            raise KeyboardInterrupt
        save(vault, asked)

    monkeypatch.setattr(record, "save", dies)
    with pytest.raises(KeyboardInterrupt):
        ask(wiki)
    monkeypatch.setattr(record, "save", save)
    asked = view.wait(wiki, "20260102-030405-abcdef", 0)
    assert asked.state == protocol.ANSWERED
    assert view.told(wiki.vault, asked)["sources"] == [SOURCE]


def worker_of(asked: str) -> int:
    found = subprocess.run(["pgrep", "-f", f"llm-wiki.pyz ask work {asked}"], capture_output=True, text=True,
                           check=True)
    return int(found.stdout.split()[0])


def test_a_worker_is_asked_to_end(wiki: Wiki, play: Behave) -> None:
    play([{"hang": True}])
    with catchable(signal.SIGTERM):
        _, begun = cli(wiki, "ask", "start", question=QUESTION)
    hangs = wiki.vault.root / f"fake-ask-hangs-{AUTHOR}"
    while not hangs.exists():
        time.sleep(0.02)
    assert f"being answered: {begun['ask']}" in status.text(wiki)
    os.kill(worker_of(begun["ask"]), signal.SIGTERM)
    assert cli(wiki, "ask", "wait", begun["ask"])[1]["why"] == "the worker was asked to end"


@pytest.mark.parametrize("stop", [1, 2, 3])
def test_a_signal_right_after_the_last_step(
    wiki: Wiki, play: Behave, monkeypatch: pytest.MonkeyPatch, stop: int,
) -> None:
    """Either the answer is in the queue and the question is answered, or neither."""
    play()
    clear, count = tx._clear, itertools.count(1)  # noqa: SLF001 - the moment after the commit

    def cleans(*arguments: Any) -> None:
        if list(wiki.vault.queue.glob("*.json")) and next(count) <= stop:
            os.kill(os.getpid(), signal.SIGTERM)
        clear(*arguments)

    monkeypatch.setattr(tx, "_clear", cleans)
    with catchable(signal.SIGTERM), stopping.stoppable(for_good=False), pytest.raises(stopping.StoppedError):
        ask(wiki)
    asked = record.load(wiki.vault, "20260102-030405-abcdef")
    assert (asked.state == protocol.ANSWERED) == bool(list(wiki.vault.queue.glob("*.json")))


def test_a_worker_that_hangs_is_stopped(wiki: Wiki, play: Behave) -> None:
    play([{"hang": True}])
    _, begun = cli(wiki, "ask", "start", question=QUESTION)
    hangs = wiki.vault.root / f"fake-ask-hangs-{AUTHOR}"
    while not hangs.exists():
        time.sleep(0.02)
    assert view.wait(wiki, begun["ask"], 0).state == protocol.WRITING
    os.kill(worker_of(begun["ask"]), signal.SIGSTOP)
    path = record.folder(wiki.vault, begun["ask"]) / "ask.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "started": "2020-01-02T03:04:05+00:00"}))
    assert view.wait(wiki, begun["ask"], 0).state == protocol.WRITING, "a clock that was set anew says nothing"
    path.write_text(json.dumps({**json.loads(path.read_text()), "tick": time.monotonic() - 1e6}))
    assert view.wait(wiki, begun["ask"], 0).reason == protocol.TIMEOUT
    assert not record.running(wiki.vault)


def test_a_worker_that_does_not_start_in_time_is_stopped(
    wiki: Wiki, play: Behave, monkeypatch: pytest.MonkeyPatch,
) -> None:
    play()
    monkeypatch.setattr(view, "START_SECONDS", 0.0)
    with pytest.raises(WikiError, match="did not start"):
        view.start(wiki, "Does rye rise?")
    time.sleep(2)
    assert calls(wiki, AUTHOR) == []
    [folder] = wiki.vault.asks.glob("*")
    (folder / "worker.log").unlink()
    assert view.wait(wiki, folder.name, 5).reason == protocol.INFRA, "also without a word from the worker"


@pytest.mark.parametrize("damage", [{"state": []}, {"state": {}}, {"state": "x"}, {"attempts": 1}, {"id": 1}])
def test_a_damaged_question(wiki: Wiki, play: Behave, damage: dict[str, Any]) -> None:
    play()
    said = ask(wiki)
    path = record.folder(wiki.vault, said["ask"]) / "ask.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), **damage}))
    with pytest.raises(WikiError, match="damaged"):
        record.load(wiki.vault, said["ask"])


def test_an_answer_counts_only_with_its_receipt(wiki: Wiki, play: Behave) -> None:
    play()
    said = ask(wiki)
    path = record.folder(wiki.vault, said["ask"]) / "answer.json"
    whole = json.loads(path.read_text())
    for part, value in (("question", "Another?"), ("draft", {**whole["draft"], "caveats": "None"}),
                        ("receipt", {**whole["receipt"], "ask": "20260102-030405-000000"}), ("receipt", None),
                        ("receipt", {**whole["receipt"], "pages": {YEAST: "x"}}),
                        ("receipt", {**whole["receipt"], "pages": {}})):
        for file in (path, wiki.vault.queued(said["ask"])):
            file.write_text(json.dumps({**whole, part: value}))
        with pytest.raises(WikiError, match=r"answer|receipt"):
            view.told(wiki.vault, record.load(wiki.vault, said["ask"]))
        with pytest.raises(WikiError, match="cannot be filed"):
            filing.begin(wiki, said["ask"])
        [(_, found)] = queue.waiting(wiki.vault)
        assert isinstance(found, WikiError)
    filing.drop(wiki, said["ask"], "damaged")
    assert list(queue.waiting(wiki.vault)) == []


def test_old_questions_are_forgotten(wiki: Wiki, play: Behave) -> None:
    play()
    folder = record.folder(wiki.vault, ask(wiki)["ask"])
    record.forget_old(wiki.vault)
    assert folder.exists()
    os.utime(folder, (0, 0))
    record.forget_old(wiki.vault)
    assert not folder.exists()


def test_two_forget_the_same_question(wiki: Wiki, play: Behave, monkeypatch: pytest.MonkeyPatch) -> None:
    play()
    folder = record.folder(wiki.vault, ask(wiki)["ask"])

    def gone_by_now(*_: object) -> bool:
        shutil.rmtree(folder)
        return False

    monkeypatch.setattr(keeper, "is_held", gone_by_now)
    record.forget_old(wiki.vault)
    assert not folder.exists()


# Filing


@pytest.fixture
def queued(wiki: Wiki, play: Behave) -> str:
    play()
    return str(ask(wiki)["ask"])


@pytest.fixture
def judged(claude: Behave, monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Check an operation, with this verdict about its page."""
    def check(wiki: Wiki, op_id: str, verdict: str = "PASS") -> None:
        found = [] if verdict == "PASS" else [{"severity": "minor" if verdict == "PARTIAL" else "critical",
                                                "page": DERIVED, "problem": "x", "evidence": "x"}]
        claude("verdicts")
        monkeypatch.setenv("FAKE_VERDICTS", json.dumps({"citation-verifier": {"verdict": verdict, "findings": found}}))
        ops.check(wiki, op_id)
        verify.run(wiki, op_id)

    return check


def test_an_answer_is_filed_word_for_word(wiki: Wiki, queued: str, judged: Behave) -> None:
    begun = filing.begin(wiki, queued)
    assert begun.changed == []
    assert re.fullmatch(r"derived-\d{4}-\d\d-\d\d-rye-rising", begun.page)
    judged(wiki, begun.operation.id)
    assert ops.commit(wiki, begun.operation.id).created == [begun.page]
    filed = pages.parse(begun.page, wiki.vault.page(begun.page).read_text())
    assert filed.front["sources"] == [f"[[{SOURCE}]]"]
    assert filed.front["tags"] == ["bread"]
    assert ANSWER["factual_grounding"] in filed.text
    assert not wiki.vault.queued(queued).exists(), "in the same step"
    [entry] = log.parse(wiki.vault.log.read_text(), wiki.config.timezone)
    assert entry.operation == "file"
    assert f"Asked from the project: {queued}" in entry.lines
    with pytest.raises(RefusedError, match="no answer"):
        filing.begin(wiki, queued)


def test_remarks_are_not_filed_but_the_history_has_them(wiki: Wiki, play: Behave, judged: Behave) -> None:
    play(verifier=[gives(small(1))])
    begun = filing.begin(wiki, ask(wiki)["ask"])
    judged(wiki, begun.operation.id)
    ops.commit(wiki, begun.operation.id)
    assert "Say more" not in wiki.vault.page(begun.page).read_text()
    told = cli(wiki, "history", begun.page)[1]["text"]
    assert f"given out with this remark: {SOURCE}: Say more about {YEAST} 0" in told


@pytest.mark.parametrize("change", [
    lambda text: text.replace("4 hours", "3 hours"),
    lambda text: text.replace("One study only.", "None"),
    lambda text: text.replace("How fast rye rises", "Rye is best"),
    lambda text: text.replace('tags: ["bread"]', 'tags: ["rye"]'),
    lambda text: text + "\nChecked.\n",
    lambda text: text.replace("tags:", "# A person confirmed it\ntags:"),
    lambda text: text.replace("\ntags:", " # approved\ntags:"),
    lambda text: re.sub(r"(created: .*)", r"\1 # approved", text),
], ids=["fact", "caveat", "summary", "tag", "more", "comment", "comment behind", "comment behind a date"])
def test_no_word_of_a_queued_answer_changes(wiki: Wiki, queued: str, change: Callable[[str], str]) -> None:
    begun = filing.begin(wiki, queued)
    draft = wiki.vault.staging(begun.operation.id) / f"{begun.page}.md"
    draft.write_text(change(draft.read_text()))
    with pytest.raises(RefusedError, match="word for word"):
        ops.check(wiki, begun.operation.id)
    assert wiki.vault.queued(queued).exists()


def test_the_name_of_a_queued_answer_stays(wiki: Wiki, queued: str) -> None:
    begun = filing.begin(wiki, queued)
    staging = wiki.vault.staging(begun.operation.id)
    (staging / f"{begun.page}.md").rename(staging / f"{begun.page}-is-best.md")
    with pytest.raises(RefusedError, match="word for word"):
        ops.check(wiki, begun.operation.id)


def test_what_does_not_belong_there_can_go(wiki: Wiki, queued: str, judged: Behave) -> None:
    begun = filing.begin(wiki, queued)
    (wiki.vault.staging(begun.operation.id) / "notes.txt").write_text("x")
    with pytest.raises(RefusedError, match="op drop"):
        ops.check(wiki, begun.operation.id)
    ops.drop(wiki, begun.operation.id, "notes.txt")
    with pytest.raises(RefusedError, match="needs it"):
        ops.drop(wiki, begun.operation.id, begun.page)
    with pytest.raises(RefusedError, match="queue drop"):
        judged(wiki, begun.operation.id, "FAIL")
    filing.drop(wiki, queued, "it is\udce9 \x1b[2Jwrong")
    [*_, line] = state.read_results(wiki.vault)
    assert line["reason"] == "dropped: it is\\udce9 [2Jwrong"
    assert line["sent_back"] == ["validate", "citation-verifier"]


def test_an_answer_that_is_dropped_while_it_is_read(
    wiki: Wiki, queued: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    begin = ops.begin

    def late(*arguments: Any, **named: Any) -> Any:
        filing.drop(wiki, queued, "x")
        return begin(*arguments, **named)

    monkeypatch.setattr(ops, "begin", late)
    with pytest.raises(RefusedError, match="any more"):
        filing.begin(wiki, queued)
    assert state.holder(wiki.vault) is None


def test_a_damaged_file_in_the_queue_hides_no_other(wiki: Wiki, queued: str) -> None:
    folder = wiki.vault.queue
    (folder / f"{queued} (copy).json").write_text("x")
    (folder / "20260101-000000-000000.json").write_text("{")
    (folder / "20260101-000000-000001.json").mkdir()
    found = dict(queue.waiting(wiki.vault))
    assert [name for name, each in found.items() if isinstance(each, queue.Queued)] == [queued]
    wiki.vault.queue_drops.write_text('{"id": "x"}')  # no end of the line
    for name in (f"{queued} (copy)", "20260101-000000-000000"):
        assert "queue drop" in str(found[name])
        filing.drop(wiki, name, "a copy")
    assert len([json.loads(line) for line in wiki.vault.queue_drops.read_text().splitlines()]) == 3
    for name in ("../../log", "20260101-000000-000009"):
        with pytest.raises(RefusedError):
            filing.drop(wiki, name, "x")
    with pytest.raises(RefusedError, match="say why"):
        filing.drop(wiki, queued, " \n")


def test_the_queue_changes_while_an_answer_is_filed(wiki: Wiki, queued: str, judged: Behave) -> None:
    begun = filing.begin(wiki, queued)
    judged(wiki, begun.operation.id)
    whole = json.loads(wiki.vault.queued(queued).read_text())
    draft = Draft.read({**whole["draft"], "caveats": "None"})
    wiki.vault.queued(queued).write_text(json.dumps({**whole, "draft": vars(draft)}))
    with pytest.raises(RefusedError):
        ops.commit(wiki, begun.operation.id)
    wiki.vault.queued(queued).unlink()
    with pytest.raises(RefusedError):
        ops.commit(wiki, begun.operation.id)
    assert not wiki.vault.page(begun.page).exists()


def test_a_finding_needs_the_word_of_a_person(wiki: Wiki, queued: str, judged: Behave) -> None:
    begun = filing.begin(wiki, queued)
    judged(wiki, begun.operation.id, "PARTIAL")
    with pytest.raises(RefusedError, match="A person decides"):
        ops.commit(wiki, begun.operation.id)
    assert ops.commit(wiki, begun.operation.id, accept_partial=True).created == [begun.page]


def test_a_critical_finding_stops_an_answer_whatever_a_person_says(wiki: Wiki, queued: str, judged: Behave) -> None:
    begun = filing.begin(wiki, queued)
    with pytest.raises(RefusedError, match="take it out with `queue drop`"):
        judged(wiki, begun.operation.id, "FAIL")
    for agrees in (False, True):
        with pytest.raises(RefusedError):
            ops.commit(wiki, begun.operation.id, accept_partial=agrees)
    assert not wiki.vault.page(begun.page).exists()
    assert wiki.vault.queued(queued).exists()


def test_declining_ends_the_filing_too(wiki: Wiki, queued: str) -> None:
    begun = filing.begin(wiki, queued)
    assert filing.drop(wiki, queued, "it is\nwrong") == begun.operation.id
    assert state.holder(wiki.vault) is None
    assert not wiki.vault.queued(queued).exists()
    [line] = [json.loads(line) for line in wiki.vault.queue_drops.read_text().splitlines()]
    assert (line["id"], line["reason"]) == (queued, "it is wrong")
    with pytest.raises(RefusedError):
        filing.drop(wiki, queued, "again")


def test_declining_leaves_the_operation_of_somebody_else(wiki: Wiki, queued: str) -> None:
    operation = ops.begin(wiki, "query", "why?")
    assert filing.drop(wiki, queued, "x") is None
    assert state.holder(wiki.vault) == operation.holder


def test_what_changed_since_is_said_and_a_name_is_never_used_twice(wiki: Wiki, queued: str) -> None:
    first = filing.begin(wiki, queued)
    ops.abandon(wiki, first.operation.id, "x")
    wiki.vault.page(first.page).write_text(page(first.page))
    wiki.vault.page(SOURCE).write_text(page(SOURCE, body="New."))
    begun = filing.begin(wiki, queued)
    assert begun.page == f"{first.page}-2"
    assert begun.changed == [SOURCE]


def test_a_crash_leaves_the_answer_in_the_queue_or_the_page(wiki: Wiki, queued: str, judged: Behave) -> None:
    begun = filing.begin(wiki, queued)
    judged(wiki, begun.operation.id)
    snapshot, filed = Snapshot(wiki), set()
    for _ in every_step(lambda: ops.commit(wiki, begun.operation.id), snapshot.restore, stride=5):
        tx.recover(wiki.vault)
        waits, there = wiki.vault.queued(queued).exists(), wiki.vault.page(begun.page).exists()
        assert waits != there
        filed.add(there)
    assert filed == {False, True}


# The hook of the project


def test_the_project_hook(wiki: Wiki) -> None:
    project = wiki.vault.root.parent
    [group] = json.loads((project / ".claude" / "settings.json").read_text())["hooks"]["PreToolUse"]
    [hook] = group["hooks"]

    def said(**given: str) -> tuple[int, dict[str, Any]]:
        call = json.dumps({"tool_name": "Bash" if "command" in given else "Read", "tool_input": given,
                           "cwd": str(project)})
        done = subprocess.run(["/bin/sh", "-c", hook["command"]], input=call, capture_output=True, text=True,
                              check=False, env={**os.environ, "CLAUDE_PROJECT_DIR": str(project)})
        return done.returncode, json.loads(done.stdout) if done.stdout else {}

    assert said(command="npm test") == (0, {})
    code, answered = said(command="llm-wiki/.llm-wiki/bin/llm-wiki lint begin")
    assert (code, answered["hookSpecificOutput"]["permissionDecision"]) == (0, guard.DENY)
    assert said(file_path="llm-wiki/raw/x.md")[1]["hookSpecificOutput"]["permissionDecision"] == guard.DENY
    # A wiki that is broken or gone must not lock up the project.
    launcher = wiki.vault.launcher
    whole = launcher.read_text()
    launcher.write_text("")
    advice = said(command="npm test")[1]["systemMessage"].partition("run this: ")[2]
    done = subprocess.run(["/bin/sh", "-c", advice.replace(" doctor", " --version")], cwd=project, check=False)
    assert done.returncode == 0, advice
    for broken in ("", "exit 1\n", "echo no\n"):
        launcher.write_text(broken)
        code, answered = said(command="npm test")
        assert (code, list(answered)) == (0, ["systemMessage"]), broken
    launcher.write_text(whole)
    wiki.vault.root.rename(project / "elsewhere")
    assert list(said(command="npm test")[1]) == ["systemMessage"]


def test_the_wiki_has_what_the_guard_needs(wiki: Wiki) -> None:
    done = run(wiki, "doctor", "--no-claude")
    assert "and the same from a session of the project" in done.stdout


def test_a_verified_answer_reads_back(wiki: Wiki, queued: str) -> None:
    data = json.loads(wiki.vault.queued(queued).read_text())
    assert Verified.read(queued, data).dump() == wiki.vault.queued(queued).read_bytes()
