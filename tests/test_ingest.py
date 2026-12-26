"""Ingests, answers, their verifiers, and what a person signs off. The verifiers are a fake `claude` here."""

from __future__ import annotations

import contextlib
import io
import json
import os
import signal
import subprocess
import time
import unicodedata
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal

import pytest
from conftest import DERIVED, PROOFING, SOURCE, YEAST, catchable, page, run
from pdf_file import BODY, build

from llm_wiki import child, cli, ingest, log, ops, pages, rules, signoff, sources, state, status, verify
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.state import Operation, Wiki

WALK = os.walk
NEW = "source-kim2026-rye"
RYE = "# Rye\n\nBy Kim, 2026. Rye needs a long rest.\n"
GOOD = {"coverage-verifier": {"verdict": "PASS", "findings": []},
        "neutrality-auditor": {"verdict": "CLEAN", "findings": []},
        "citation-verifier": {"verdict": "PASS", "findings": []}}


def finding(severity: str, problem: str = "a number is wrong") -> dict[str, str]:
    return {"severity": severity, "page": NEW, "problem": problem, "evidence": "70 % / 80 %"}


@pytest.fixture
def judges(claude: Callable[..., None], monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Return a way to say what each verifier answers. None is a session that failed."""
    def say(**answers: object) -> None:
        claude("verdicts")
        known = {name.replace("_", "-"): answer for name, answer in answers.items()}
        monkeypatch.setenv("FAKE_VERDICTS", json.dumps({**GOOD, **known}))

    say()
    return say


def add(wiki: Wiki, name: str = "rye.md", text: str | bytes = RYE, *, different: bool = False) -> sources.Source:
    folder = wiki.vault.root.parent / "downloads"
    folder.mkdir(exist_ok=True)
    (folder / name).write_bytes(text.encode() if isinstance(text, str) else text)
    return sources.add(wiki, str(folder / name), different=different).source


def newer(wiki: Wiki, old: sources.Source, text: str) -> sources.Source:
    """Add another version of a source, as `add` does for a web page that has changed."""
    new = add(wiki, text=text, different=True)
    rows = [sources.Source(**{**vars(row), "replaces": old.id}) if row.id == new.id else row
            for row in sources.load(wiki.vault)]
    wiki.vault.sources_ledger.write_bytes(sources.dump(rows))
    return rows[-1]


def draft(wiki: Wiki, operation: Operation, slug: str, text: str | None = None) -> Path:
    path = wiki.vault.staging(operation.id) / f"{slug}.md"
    path.write_text(page(slug) if text is None else text)
    return path


def decide(wiki: Wiki, operation: Operation, **choices: object) -> None:
    (wiki.vault.staging(operation.id) / "dispositions.json").write_text(json.dumps(choices))


@pytest.fixture
def begun(wiki: Wiki) -> Operation:
    """An ingest with a page for the source, which has something to do with one of the two live pages."""
    operation = ingest.begin(wiki, add(wiki).path).operation
    draft(wiki, operation, NEW)
    decide(wiki, operation, trace={YEAST: "rye\n and yeast"}, skip={SOURCE: "about wheat"})
    return operation


def problems(wiki: Wiki, operation: Operation) -> str:
    """Return what `op validate` says, and take the round back."""
    with pytest.raises(RefusedError) as caught:
        ops.check(wiki, operation.id)
    now = state.load_operation(wiki.vault, operation.id)
    now.failed_rounds = 0
    state.save_operation(wiki.vault, now)
    return str(caught.value)


# begin


def test_what_begin_lays_out(wiki: Wiki) -> None:
    source = add(wiki, text=RYE.replace("2026", "2026 \u2603"))
    begun = ingest.begin(wiki, source.path)
    folder = wiki.vault.staging(begun.operation.id).parent
    assert (folder / "source.txt").read_text() == RYE.replace("2026", "2026 \u2603").strip()
    assert json.loads((folder / "staging" / "dispositions.json").read_text()) == {"update": {}, "trace": {}, "skip": {}}
    assert (begun.operation.source, begun.operation.supersedes, begun.operation.subject) == (source.id, None, "Rye")


def test_ways_to_name_a_source(wiki: Wiki, monkeypatch: pytest.MonkeyPatch) -> None:
    source = add(wiki)
    monkeypatch.chdir(wiki.vault.raw)
    for name in (source.id, "raw/rye.md", "./raw/rye.md", "rye.md", str(wiki.vault.raw / "rye.md"), "../raw/rye.md"):
        operation = ingest.begin(wiki, name).operation
        assert operation.source == source.id
        ops.abandon(wiki, operation.id, "x")
    with pytest.raises(RefusedError, match="is not in the wiki as a source"):
        ingest.begin(wiki, "raw/wheat.md")


def test_what_cannot_be_ingested(wiki: Wiki) -> None:
    source = add(wiki)
    raw = wiki.vault.root / source.path
    raw.write_text("other")
    with pytest.raises(RefusedError, match="has changed since it was added"):
        ingest.begin(wiki, source.path)
    raw.unlink()
    with pytest.raises(RefusedError, match=r"^raw: missing\. raw/rye\.md .* it came from, rye\.md"):
        ingest.begin(wiki, source.path)
    raw.write_text(RYE)
    wiki.vault.sources_ledger.write_bytes(sources.dump([sources.Source(**{**vars(source), "page": SOURCE})]))
    with pytest.raises(RefusedError, match=rf"has a page already: \[\[{SOURCE}\]\]"):
        ingest.begin(wiki, source.path)
    wiki.vault.page(SOURCE).unlink()  # its page is gone, so there can be a new one
    first = ingest.begin(wiki, source.path)
    with pytest.raises(RefusedError, match=f"busy: ingest 'Rye', operation {first.operation.id}"):
        ingest.begin(wiki, source.path)


# the checks


def test_an_ingest_from_begin_to_commit(wiki: Wiki, begun: Operation, judges: Callable[..., None]) -> None:
    judges(neutrality_auditor={"verdict": "MINOR", "findings": [finding("minor", "a big word")]})
    draft(wiki, begun, PROOFING, page(PROOFING, sources=f'["[[{NEW}]]"]').replace("2026-01-02T", "2020-01-02T"))
    today = begun.started[:10]
    (wiki.vault.staging(begun.id) / f"{PROOFING}.md").rename(
        wiki.vault.staging(begun.id) / f"concept-{today}-proofing.md")
    before = wiki.vault.page(YEAST).read_text()
    assert ops.check(wiki, begun.id) == [f"concept-{today}-proofing", YEAST, NEW]
    coverage, neutrality = verify.run(wiki, begun.id)
    assert (coverage.verdict, neutrality.verdict) == ("PASS", "MINOR")
    assert "- minor: source-kim2026-rye: a big word\n  evidence: 70 % / 80 %" in str(neutrality)
    done = ops.commit(wiki, begun.id)
    assert done == ops.Commit([f"concept-{today}-proofing", NEW], [], [YEAST])

    traced = wiki.vault.page(YEAST).read_text()
    assert traced == before.replace("updated: 2026-01-02T10:00:00+09:00", f"updated: {begun.started}").rstrip() + (
        f"\n\n- [[{NEW}]] — rye and yeast\n")
    made = wiki.vault.page(f"concept-{today}-proofing").read_text()
    assert f"created: {begun.started}\nupdated: {begun.started}\n" in made
    (entry,) = log.parse(wiki.vault.log.read_text(), "UTC")
    assert (entry.operation, entry.subject) == ("ingest", NEW)
    assert entry.lines == (f"Created: [[concept-{today}-proofing]], [[{NEW}]]", f"Traced: [[{YEAST}]]",
                           "Coverage: PASS", "Neutrality: MINOR")
    assert [source.page for source in sources.load(wiki.vault)] == [NEW]
    result = json.loads(wiki.vault.ops_ledger.read_text().splitlines()[-1])
    assert result["traced"] == [YEAST]
    assert result["verdicts"] == {"coverage-verifier": "PASS", "neutrality-auditor": "MINOR"}
    assert "0 without a page" in status.text(wiki)


@pytest.mark.parametrize(("content", "problem"), [
    (None, "dispositions.json is missing"), ("{", "is not JSON"), ("[]", "must have the form"),
    ('{"updated": {}}', "must have the form"), ('{"skip": ["x"]}', "must have the form"),
    (json.dumps({"skip": {SOURCE: "x", YEAST: " "}}), f"gives no reason for {YEAST}"),
    (json.dumps({"skip": {SOURCE: "x", YEAST: 5}}), f"gives no reason for {YEAST}"),
    (json.dumps({"skip": {SOURCE: "x"}, "trace": {YEAST: "see [[x]]"}}), f"the reason for {YEAST} holds a \\[\\[link"),
    (json.dumps({"skip": {SOURCE: "x", YEAST: "x"}, "trace": {YEAST: "x"}}), f"names {YEAST} more than once"),
    (json.dumps({"skip": {SOURCE: "x"}}), f"says nothing about: {YEAST}"),
    (json.dumps({"skip": {SOURCE: "x", YEAST: "x", "person-2026-01-02-kim": "x"}}), "does not have its type"),
    (json.dumps({"skip": {SOURCE: "x", YEAST: "x", DERIVED: "x"}}), f"names {DERIVED}: derived pages do not belong"),
    (json.dumps({"skip": {SOURCE: "x", YEAST: "x", "entity-x": "x"}}), "names entity-x: there is no such live page"),
    (json.dumps({"skip": {SOURCE: "x", YEAST: "x", NEW: "x"}}), f"names {NEW}: there is no such live page"),
    (json.dumps({"skip": {SOURCE: "x"}, "update": {YEAST: "x"}}), f"{YEAST} is under 'update', but it is not staged"),
])
def test_every_page_is_decided_about(wiki: Wiki, begun: Operation, content: str | None, problem: str) -> None:
    path = wiki.vault.staging(begun.id) / "dispositions.json"
    path.unlink()
    wiki.vault.page("person-2026-01-02-kim").write_text(page("person-2026-01-02-kim"))
    if content is not None:
        path.write_text(content)
    with pytest.raises(RefusedError, match=problem):
        ops.check(wiki, begun.id)


def test_an_updated_page(wiki: Wiki, begun: Operation) -> None:
    decide(wiki, begun, update={YEAST: "a new number"}, skip={SOURCE: "x"})
    copy = ops.stage(wiki, begun.id, YEAST).copy
    assert f"{YEAST} is under 'update', but its staged copy says the same" in problems(wiki, begun)
    copy.write_text(page(YEAST, body="New.", sources=f'["[[{NEW}]]"]'))
    found = problems(wiki, begun)
    assert f"{YEAST}: 'sources' no longer names [[{SOURCE}]]" in found
    copy.write_text(page(YEAST, body="New."))
    assert f"{YEAST}: 'sources' must name [[{NEW}]]" in problems(wiki, begun)
    copy.write_text(page(YEAST, body="New.", sources=f'["[[{SOURCE}]]", "[[{NEW}]]"]', created="2020-01-01"))
    ops.check(wiki, begun.id)
    assert "created: 2026-01-02T10:00:00+09:00\n" in copy.read_text(), "when a page was made never changes"
    decide(wiki, begun, skip={SOURCE: "x", YEAST: "x"})
    found = problems(wiki, begun)
    assert f"{YEAST} is under 'skip', and a copy of it is still staged; take that out with `op drop`" in found
    assert "'sources' must name" not in found
    decide(wiki, begun, skip={SOURCE: "x"}, trace={YEAST: "x"})
    assert "put it under 'update' in dispositions.json; if not, take the draft out with `op drop`" in (
        problems(wiki, begun))
    ops.drop(wiki, begun.id, YEAST)
    assert ops.check(wiki, begun.id) == [YEAST, NEW], "and now the tool makes it"


def test_a_trace_is_never_lost(wiki: Wiki, begun: Operation) -> None:
    live = wiki.vault.page(YEAST)
    live.write_text(f"{live.read_text().rstrip()}\n\n- [[{SOURCE}]] — an old line\n")
    decide(wiki, begun, update={YEAST: "a new number"}, skip={SOURCE: "x"})
    ops.stage(wiki, begun.id, YEAST).copy.write_text(
        page(YEAST, body="New.", sources=f'["[[{SOURCE}]]", "[[{NEW}]]"]'))
    assert ("lines under ## Traces are gone. Put them back word for word, as they are on the live page:\n"
            "- [[source-lee2020-sourdough]] — an old line\n") in problems(wiki, begun)


def test_the_tool_makes_the_traces_and_takes_them_back(wiki: Wiki, begun: Operation) -> None:
    copy = wiki.vault.staging(begun.id) / f"{YEAST}.md"
    ops.check(wiki, begun.id)
    first = copy.read_text()
    ops.check(wiki, begun.id)
    assert copy.read_text() == first, "a second round adds nothing"
    decide(wiki, begun, trace={YEAST: "other words"}, skip={SOURCE: "x"})
    ops.check(wiki, begun.id)
    assert copy.read_text().count(NEW) == 1
    assert "other words" in copy.read_text()
    copy.write_text(f"{copy.read_text()}more\n")
    assert f"{YEAST}: the tool writes this page itself, and there is a draft" in problems(wiki, begun)
    copy.unlink()
    decide(wiki, begun, skip={YEAST: "x", SOURCE: "x"})
    ops.check(wiki, begun.id)
    assert not copy.exists()
    assert YEAST not in state.load_operation(wiki.vault, begun.id).base


def test_a_trace_that_becomes_an_update(wiki: Wiki, begun: Operation) -> None:
    ops.check(wiki, begun.id)
    decide(wiki, begun, update={YEAST: "a new number"}, skip={SOURCE: "x"})
    assert f"{YEAST} is under 'update', but it is not staged" in problems(wiki, begun)
    copy = ops.stage(wiki, begun.id, YEAST).copy
    assert NEW not in copy.read_text()
    copy.write_text(page(YEAST, body="New.", sources=f'["[[{SOURCE}]]", "[[{NEW}]]"]'))
    assert ops.check(wiki, begun.id) == [YEAST, NEW]
    assert state.load_operation(wiki.vault, begun.id).made == {}


def test_a_page_that_changes_while_it_is_traced(wiki: Wiki, begun: Operation, judges: Callable[..., None]) -> None:
    judges()
    ops.check(wiki, begun.id)
    verify.run(wiki, begun.id)
    live = wiki.vault.page(YEAST)
    live.write_text(page(YEAST, body="By hand."))
    with pytest.raises(RefusedError, match="the live page has changed"):
        ops.commit(wiki, begun.id)
    ops.check(wiki, begun.id)
    verify.run(wiki, begun.id)
    ops.commit(wiki, begun.id)
    assert "By hand." in live.read_text()
    assert NEW in live.read_text()


def commit(wiki: Wiki, operation: Operation) -> ops.Commit:
    ops.check(wiki, operation.id)
    verify.run(wiki, operation.id)
    return ops.commit(wiki, operation.id)


def test_a_broken_list_of_decisions_is_the_only_problem(wiki: Wiki, begun: Operation) -> None:
    decide(wiki, begun, skip={SOURCE: "", YEAST: "x"})
    found = problems(wiki, begun)
    assert f"gives no reason for {SOURCE}" in found
    assert "says nothing about" not in found
    (wiki.vault.staging(begun.id) / f"{NEW}.md").rename(wiki.vault.staging(begun.id) / "source-rye.md")
    decide(wiki, begun, trace={YEAST: "x"}, skip={SOURCE: "x"})
    assert problems(wiki, begun).count("source-rye") == 1, "no page is traced to a name that cannot be"


def test_an_updated_page_names_the_source_whatever_its_traces_say(wiki: Wiki, begun: Operation) -> None:
    ops.check(wiki, begun.id)
    copy = wiki.vault.staging(begun.id) / f"{YEAST}.md"  # made by the tool, with a line for the new page
    copy.write_text(copy.read_text().replace("## Across sources\n", f"## Across sources\n\nMore. [[{NEW}]]\n"))
    decide(wiki, begun, update={YEAST: "x"}, skip={SOURCE: "x"})
    assert f"{YEAST}: 'sources' must name [[{NEW}]]" in problems(wiki, begun)


def test_marks_a_person_set_are_kept(wiki: Wiki, begun: Operation) -> None:
    marks = {"suppress_merge": "true", "stale": "true"}
    wiki.vault.page(YEAST).write_text(page(YEAST, **marks))
    decide(wiki, begun, update={YEAST: "x"}, skip={SOURCE: "x"})
    fields = {"body": "New.", "sources": f'["[[{SOURCE}]]", "[[{NEW}]]"]'}
    ops.stage(wiki, begun.id, YEAST).copy.write_text(page(YEAST, **fields))
    found = problems(wiki, begun)
    assert f"{YEAST}: 'stale: true' is gone" in found
    assert f"{YEAST}: 'suppress_merge: true' is gone" in found
    draft(wiki, begun, YEAST, page(YEAST, **fields, **marks))
    ops.check(wiki, begun.id)


def test_a_mark_that_a_person_took_away_stays_away(wiki: Wiki, begun: Operation) -> None:
    marks = {"suppress_merge": "false", "stale": "false"}
    wiki.vault.page(YEAST).write_text(page(YEAST, **marks))
    decide(wiki, begun, update={YEAST: "x"}, skip={SOURCE: "x"})
    fields = {"body": "New.", "sources": f'["[[{SOURCE}]]", "[[{NEW}]]"]'}
    copy = ops.stage(wiki, begun.id, YEAST).copy
    for same in (marks, {}):
        copy.write_text(page(YEAST, **fields, **same))
        ops.check(wiki, begun.id)
    copy.write_text(page(YEAST, **fields, suppress_merge="true", stale="true"))
    found = problems(wiki, begun)
    for name in marks:
        assert f"{YEAST}: leave out '{name}: true'" in found


def test_no_draft_sets_a_mark(wiki: Wiki, begun: Operation) -> None:
    draft(wiki, begun, NEW, page(NEW, stale="true", suppress_stub_deletion="true"))
    found = problems(wiki, begun)
    assert f"{NEW}: leave out 'stale: true'. The tool sets it" in found
    assert f"{NEW}: leave out 'suppress_stub_deletion: true'. A person decides" in found


def test_an_answer_sets_no_mark(wiki: Wiki) -> None:
    operation = answer(wiki, stale="true")
    assert "leave out 'stale: true'" in problems(wiki, operation)


def test_fields_a_person_added_are_kept(wiki: Wiki, begun: Operation, judges: Callable[..., None]) -> None:
    judges()
    own = "aliases:\n  - levain  # an old word\n  - wild yeast\nreviewed_by: Anna\n"
    wiki.vault.page(YEAST).write_text(page(YEAST, extra=own))
    decide(wiki, begun, update={YEAST: "x"}, skip={SOURCE: "x"})
    fields = {"body": "New.", "sources": f'["[[{SOURCE}]]", "[[{NEW}]]"]'}
    copy = ops.stage(wiki, begun.id, YEAST).copy
    copy.write_text(page(YEAST, **fields, reviewed_by="Ben"))
    found = problems(wiki, begun)
    for name in ("aliases", "reviewed_by"):
        assert f"{YEAST}: the field '{name}' is gone or has changed" in found
    copy.write_text(page(YEAST, **fields, extra=f"{own}colour: red\n"))
    assert "do not have: colour" in problems(wiki, begun)
    copy.write_text(page(YEAST, **fields, extra=own))
    assert commit(wiki, begun).updated == [YEAST]
    assert own in wiki.vault.page(YEAST).read_text()


def test_the_decisions_cannot_be_dropped(wiki: Wiki, begun: Operation) -> None:
    with pytest.raises(RefusedError, match=r"dispositions\.json is no draft"):
        ops.drop(wiki, begun.id, "dispositions.json")
    assert (wiki.vault.staging(begun.id) / "dispositions.json").is_file()


def test_a_page_that_cannot_be_read_is_not_asked_for(wiki: Wiki, begun: Operation) -> None:
    wiki.vault.page(YEAST).write_text("---\na: b: c\n---\n")
    decide(wiki, begun, update={YEAST: "x"}, skip={SOURCE: "x"})
    found = problems(wiki, begun)
    assert f"{YEAST}: the live page cannot be read" in found
    assert "op stage" not in found


def test_a_draft_that_was_set_aside_and_is_not_needed(wiki: Wiki, begun: Operation) -> None:
    decide(wiki, begun, update={YEAST: "x"}, skip={SOURCE: "x"})
    draft(wiki, begun, YEAST)
    assert f"{YEAST}: this page exists already; run `op stage`" in problems(wiki, begun)
    copy = ops.stage(wiki, begun.id, YEAST).copy
    assert "put the page under 'skip' and use `op drop` if it needs no change" in problems(wiki, begun)
    ops.drop(wiki, begun.id, YEAST)
    assert not copy.exists()
    decide(wiki, begun, skip={SOURCE: "x", YEAST: "it needs no change"})
    assert ops.check(wiki, begun.id) == [NEW]


def test_pages_that_cannot_be_read_are_left_as_they_are(wiki: Wiki, begun: Operation) -> None:
    live = wiki.vault.page(YEAST)
    text = live.read_text()
    for data, why in ((text.replace("## Across", "Br\u00fbl\u00e9e\n## Across").encode("cp1252"), "not UTF-8 text"),
                      (live.read_bytes().replace(b"\n", b"\r\n"), "lines end as on Windows")):
        live.write_bytes(data)
        found = problems(wiki, begun)
        assert f"{YEAST}: the live page cannot be read: " in found
        assert why in found
        assert "A person has to repair it; until then put it under 'skip'" in found
        with pytest.raises(RefusedError, match="the live page cannot be read: "):
            ops.stage(wiki, begun.id, YEAST)
    live.write_text(text)
    decide(wiki, begun, update={YEAST: "x"}, skip={SOURCE: "x"})
    ops.stage(wiki, begun.id, YEAST)
    live.write_bytes(data)
    assert f"{YEAST}: the live page cannot be read: " in problems(wiki, begun)
    ops.drop(wiki, begun.id, YEAST)
    decide(wiki, begun, skip={YEAST: "it cannot be read", SOURCE: "x"})
    ops.check(wiki, begun.id)
    assert live.read_bytes() == data


def test_a_trace_does_not_vouch_for_a_change_by_hand(
    wiki: Wiki, begun: Operation, judges: Callable[..., None],
) -> None:
    judges()
    live = wiki.vault.page(YEAST)
    wiki.vault.pages_ledger.write_text(json.dumps({YEAST: state.sha256(live.read_bytes())}))
    live.write_text(live.read_text().replace("## Across sources\n", "## Across sources\n\nNINE hours.\n"))
    assert YEAST in status.text(wiki)
    assert commit(wiki, begun).traced == [YEAST]
    assert "NINE hours" in live.read_text()
    ledger = state.load_pages_ledger(wiki.vault)
    assert (ledger[YEAST] != state.sha256(live.read_bytes()), NEW in ledger) == (True, True)
    assert f"Pages changed outside the tool: {YEAST}" in status.text(wiki)


def test_a_fault_that_was_there_before_does_not_stop_a_trace(
    wiki: Wiki, begun: Operation, judges: Callable[..., None],
) -> None:
    judges()
    live = wiki.vault.page(YEAST)
    live.write_text(page(YEAST, body="See [[source-gone2020-x]].", drop="tags").rstrip()
                    + f"\n\n- [[source-gone2020-x]] — a page that was deleted\n- [[{NEW}]] — an older line\n")
    assert commit(wiki, begun).traced == [YEAST]
    text = live.read_text()
    assert "See [[source-gone2020-x]]." in text
    assert "a page that was deleted" in text
    assert "an older line" in text, "the tool takes no line away"
    assert f"- [[{NEW}]] — rye and yeast\n" in text


def test_a_page_made_by_hand_after_the_begin(wiki: Wiki, begun: Operation) -> None:
    wiki.vault.page(YEAST).write_text(page(YEAST, created="2199-01-01T10:00:00+09:00"))
    ops.check(wiki, begun.id)
    assert "updated: 2199-01-01T10:00:00+09:00\n" in (wiki.vault.staging(begun.id) / f"{YEAST}.md").read_text()


@pytest.mark.parametrize("change", ["reason", "skip", "name"])
def test_checks_that_were_cut_off_can_simply_run_again(
    wiki: Wiki, begun: Operation, monkeypatch: pytest.MonkeyPatch, change: str,
) -> None:
    """Whatever the moment is, the same command works again, and it is no failed round."""
    ops.check(wiki, begun.id)
    staging = wiki.vault.staging(begun.id)
    if change == "name":
        (staging / f"{NEW}.md").rename(staging / "source-kim2026-bread.md")
    else:
        decide(wiki, begun, **{"trace" if change == "reason" else "skip": {YEAST: "other words"}},
               **({"skip": {SOURCE: "x"}} if change == "reason" else {"trace": {SOURCE: "x"}}))
    start = {path: path.read_bytes() for path in staging.parent.rglob("*") if path.is_file()}
    real: dict[str, Any] = {"replace": Path.replace, "unlink": Path.unlink}
    wanted = None
    for steps in range(30):
        for path in [path for path in staging.parent.rglob("*") if path.is_file()]:
            real["unlink"](path)
        for path, data in start.items():
            path.write_bytes(data)
        left = [steps]

        def cut(name: str, left: list[int] = left) -> Callable[..., Any]:
            def step(*arguments: Any, **options: Any) -> Any:
                if left[0] == 0:
                    raise KeyboardInterrupt
                left[0] -= 1
                return real[name](*arguments, **options)
            return step

        with monkeypatch.context() as patch:
            patch.setattr(Path, "replace", cut("replace"))
            patch.setattr(Path, "unlink", cut("unlink"))
            try:
                ops.check(wiki, begun.id)
                done = True
            except KeyboardInterrupt:
                done = False
        ops.check(wiki, begun.id)
        found = {path.name: path.read_bytes() for path in staging.iterdir()}
        wanted = wanted or found
        assert found == wanted, steps
        assert state.load_operation(wiki.vault, begun.id).failed_rounds == 0
        if done:
            break
    else:
        pytest.fail("it never came to the end")


def test_a_moved_source_page_takes_its_traces_along(wiki: Wiki, begun: Operation) -> None:
    ops.check(wiki, begun.id)
    staging = wiki.vault.staging(begun.id)
    (staging / f"{NEW}.md").rename(staging / "source-kim2026-bread.md")
    ops.check(wiki, begun.id)
    assert "[[source-kim2026-bread]]" in (staging / f"{YEAST}.md").read_text()
    assert NEW not in (staging / f"{YEAST}.md").read_text()


def test_what_an_ingest_may_not_hold(wiki: Wiki, begun: Operation) -> None:
    draft(wiki, begun, "source-kim2026-oats")
    draft(wiki, begun, "derived-2026-01-02-oats")
    draft(wiki, begun, PROOFING, page(PROOFING, sources=f'["[[{NEW}]]"]'))
    found = problems(wiki, begun)
    assert "exactly one new page for the source, and it holds 2: source-kim2026-oats, source-kim2026-rye" in found
    assert "an ingest writes no derived pages: derived-2026-01-02-oats" in found
    assert f"{PROOFING}: a page made today is named with today's date" in found
    (wiki.vault.staging(begun.id) / f"{NEW}.md").unlink()
    (wiki.vault.staging(begun.id) / "source-kim2026-oats.md").unlink()
    assert "it holds 0" in problems(wiki, begun)


def test_a_newer_version_of_a_source(wiki: Wiki, begun: Operation, judges: Callable[..., None]) -> None:
    judges()
    ops.check(wiki, begun.id)
    verify.run(wiki, begun.id)
    ops.commit(wiki, begun.id)
    source = newer(wiki, sources.load(wiki.vault)[0], RYE.replace("long", "short"))
    operation = ingest.begin(wiki, source.path).operation
    assert operation.supersedes == NEW
    later = "source-kim2027-rye"
    draft(wiki, operation, later)
    decide(wiki, operation, skip={SOURCE: "x", YEAST: "x", NEW: "x"})
    assert f"names {NEW}: the tool takes care of the older version itself" in problems(wiki, operation)
    decide(wiki, operation, skip={SOURCE: "x", YEAST: "x"})
    ops.check(wiki, operation.id)
    verify.run(wiki, operation.id)
    told = call(wiki, "neutrality-auditor")["stdin"]
    assert f"The page of the older version, which the tool marked as stale: {NEW}" in told
    assert "only got a line under ## Traces: none\n" in told
    assert ops.commit(wiki, operation.id) == ops.Commit([later], [NEW], [])
    old = pages.parse(NEW, wiki.vault.page(NEW).read_text())
    assert old.front["stale"] is True
    assert f"- [[{later}]] — a newer version of this source" in old.text
    assert pages.parse(later, wiki.vault.page(later).read_text()).front["supersedes"] == f"[[{NEW}]]"


def test_what_the_older_version_can_stand_in_the_way_of(
    wiki: Wiki, begun: Operation, judges: Callable[..., None],
) -> None:
    judges()
    commit(wiki, begun)
    first = sources.load(wiki.vault)[0]
    source = newer(wiki, first, RYE.replace("long", "short"))
    old = wiki.vault.page(NEW)
    good = old.read_text()
    old.write_bytes(good.encode() + b"\xff")
    with pytest.raises(RefusedError, match="the page of the older version, cannot be read: not UTF-8"):
        ingest.begin(wiki, source.path)
    old.write_text(good)
    operation = ingest.begin(wiki, source.path).operation
    draft(wiki, operation, NEW)  # the same author, year and topic
    decide(wiki, operation, skip={SOURCE: "x", YEAST: "x"})
    assert "this is the page of the older version, and it stays; give the page of the new one another name" in (
        problems(wiki, operation))
    with pytest.raises(RefusedError, match="The tool marks it itself"):
        ops.stage(wiki, operation.id, NEW)
    (wiki.vault.staging(operation.id) / f"{NEW}.md").unlink()
    later = "source-kim2027-rye"
    draft(wiki, operation, later)
    old.write_bytes(good.encode() + b"\xff")
    with pytest.raises(RefusedError, match="no failed round"):
        ops.check(wiki, operation.id)
    assert state.load_operation(wiki.vault, operation.id).failed_rounds == 0
    old.write_text(good)
    ops.check(wiki, operation.id)
    old.unlink()  # and now somebody deletes it
    ops.check(wiki, operation.id)
    text = (wiki.vault.staging(operation.id) / f"{later}.md").read_text()
    assert "supersedes" not in text


def test_an_author_does_not_say_what_supersedes_what(wiki: Wiki, begun: Operation) -> None:
    draft(wiki, begun, NEW, page(NEW, supersedes=f'"[[{SOURCE}]]"'))
    assert f"{NEW}: leave out 'supersedes'" in problems(wiki, begun)


def test_an_old_version_that_comes_after_the_newer_one(wiki: Wiki, judges: Callable[..., None]) -> None:
    judges()
    first = add(wiki)
    second = newer(wiki, first, f"{RYE}2\n")
    rows = [sources.Source(**{**vars(row), "page": SOURCE if row.id == second.id else None})
            for row in sources.load(wiki.vault)]
    wiki.vault.sources_ledger.write_bytes(sources.dump(rows))
    operation = ingest.begin(wiki, first.path).operation
    assert (operation.newer, operation.supersedes) == (SOURCE, None)
    draft(wiki, operation, NEW, f"{page(NEW).rstrip()}\n\n- [[{YEAST}]] — also in [[{SOURCE}]], the newer one\n")
    decide(wiki, operation, skip={SOURCE: "x", YEAST: "x"})
    ops.check(wiki, operation.id)
    assert commit(wiki, operation).created == [NEW]
    made = pages.parse(NEW, wiki.vault.page(NEW).read_text())
    assert made.front["stale"] is True
    assert made.text.count(f"- [[{SOURCE}]] — a newer version of this source\n") == 1, "it was checked twice"
    assert [row.page for row in sources.load(wiki.vault)] == [NEW, SOURCE], "the other rows stay"


def test_an_ingest_that_goes_on_after_midnight(
    wiki: Wiki, begun: Operation, monkeypatch: pytest.MonkeyPatch,
) -> None:
    slug = f"concept-{begun.started[:10]}-proofing"
    draft(wiki, begun, slug, page(slug, sources=f'["[[{NEW}]]"]'))
    tomorrow = wiki.now() + timedelta(days=1)
    monkeypatch.setattr(Wiki, "now", lambda _: tomorrow)
    assert slug in ops.check(wiki, begun.id)


def test_a_version_that_never_got_a_page_is_skipped(wiki: Wiki) -> None:
    first = add(wiki)
    second = newer(wiki, first, f"{RYE}2\n")
    third = newer(wiki, second, f"{RYE}3\n")
    rows = [sources.Source(**{**vars(row), "page": SOURCE if row.id == first.id else None})
            for row in sources.load(wiki.vault)]
    wiki.vault.sources_ledger.write_bytes(sources.dump(rows))
    assert ingest.begin(wiki, third.path).operation.supersedes == SOURCE


def test_a_figure(wiki: Wiki) -> None:
    source = add(wiki, "rye.pdf", build([(72, 720, 20, "How Long Rye Rests"), *BODY], BODY))
    operation = ingest.begin(wiki, source.path).operation
    first, second = ingest.figure(wiki, operation.id, 1), ingest.figure(wiki, operation.id, 2)
    assert first != second
    assert first.read_bytes().startswith(b"\x89PNG")
    assert ingest.figure(wiki, operation.id, 1) == first
    for number in (0, 3):
        with pytest.raises(RefusedError, match=f"has 2 pages, so there is no page {number}"):
            ingest.figure(wiki, operation.id, number)
    ops.abandon(wiki, operation.id, "x")
    text = ingest.begin(wiki, add(wiki).path).operation
    with pytest.raises(RefusedError, match="only an ingest of a PDF"):
        ingest.figure(wiki, text.id, 1)


# the verifiers


def call(wiki: Wiki, agent: str) -> dict[str, Any]:
    found: dict[str, Any] = json.loads((wiki.vault.root / f"fake-claude-call-{agent}.json").read_text())
    return found


def test_what_the_verifiers_are_told(wiki: Wiki, begun: Operation, judges: Callable[..., None]) -> None:
    judges()
    (wiki.vault.staging(begun.id).parent / "figures").mkdir()
    (wiki.vault.staging(begun.id).parent / "figures" / "page_1.png").touch()
    with pytest.raises(RefusedError, match="run `op validate` first"):
        verify.run(wiki, begun.id)
    ops.check(wiki, begun.id)
    verify.run(wiki, begun.id)
    coverage, neutrality = call(wiki, "coverage-verifier"), call(wiki, "neutrality-auditor")
    here = f".work/ops/{begun.id}"
    for part in (f"`{here}/staging/`", f"New pages: {NEW}\n", "Changed pages: none\n", f"`{here}/source.txt`",
                 f"only got a line under ## Traces: {YEAST}\n", f"`{here}/staging/dispositions.json`",
                 f"`{here}/figures/page_1.png`"):
        assert part in coverage["stdin"]
    assert f"`{here}/source.txt`" in neutrality["stdin"]
    assert f"only got a line under ## Traces: {YEAST}\n" in neutrality["stdin"]
    arguments = coverage["arguments"]
    assert arguments[arguments.index("--model") + 1] == wiki.config.models.verifier
    assert arguments[arguments.index("--effort") + 1] == "medium"
    assert f"`{here}/figures/page_1.png`" in neutrality["stdin"]
    assert "The new lines under ## Traces are part of what a reader sees" in neutrality["stdin"]
    assert all("Such an old line is never a finding." in told["stdin"] for told in (coverage, neutrality))
    agents = Path(__file__).parents[1] / "template" / "vault" / ".claude" / "agents"
    assert all("so an old line there is never a finding" in (agents / f"{name}.md").read_text().lower()
               for name in rules.Ingest.verifiers), "the files of the verifiers say the same"
    schema = json.loads(neutrality["arguments"][neutrality["arguments"].index("--json-schema") + 1])
    assert schema["properties"]["verdict"]["enum"] == ["CLEAN", "MINOR", "DRIFT"]
    schema = json.loads(coverage["arguments"][coverage["arguments"].index("--json-schema") + 1])
    assert schema["properties"]["verdict"]["enum"] == ["PASS", "PARTIAL", "FAIL"]


@pytest.mark.parametrize(("stated", "severity", "counts"), [
    ("PASS", None, "PASS"), ("PASS", "minor", "PARTIAL"), ("PASS", "critical", "FAIL"),
    ("PARTIAL", None, "PARTIAL"), ("PARTIAL", "critical", "FAIL"), ("FAIL", "minor", "FAIL"),
])
def test_the_stricter_of_verdict_and_findings_counts(  # noqa: PLR0913, PLR0917 - fixtures and cases
    wiki: Wiki, begun: Operation, judges: Callable[..., None], stated: str, severity: str | None, counts: str,
) -> None:
    judges(coverage_verifier={"verdict": stated, "findings": [finding(severity)] if severity else []})
    ops.check(wiki, begun.id)
    if counts == "FAIL":
        with pytest.raises(RefusedError, match=r"(?s)coverage-verifier: FAIL\n- .*a number is wrong.*rounds left: 2"):
            verify.run(wiki, begun.id)
        with pytest.raises(RefusedError, match="run `op verify` first: it has not passed"):
            ops.commit(wiki, begun.id)
    else:
        assert verify.run(wiki, begun.id)[0].verdict == counts
        ops.commit(wiki, begun.id)


@pytest.mark.parametrize("answer", [
    None, {}, {"verdict": "FINE", "findings": []}, {"verdict": "FAIL", "findings": []}, {"verdict": "PASS"},
    {"verdict": "CLEAN", "findings": []}, {"verdict": "PASS", "findings": [{"severity": "minor"}]},
    {"verdict": "PASS", "findings": [{**finding("minor"), "page": 5}]},
    {"verdict": "PASS", "findings": [finding("bad")]},
    {"verdict": ["PASS"], "findings": []},
])
def test_no_verdict_is_no_round_and_no_pass(
    wiki: Wiki, begun: Operation, judges: Callable[..., None], answer: object,
) -> None:
    judges(coverage_verifier=answer)
    ops.check(wiki, begun.id)
    with pytest.raises(WikiError, match="no verdict: coverage-verifier: ") as caught:
        verify.run(wiki, begun.id)
    assert caught.value.exit_code == 2
    operation = state.load_operation(wiki.vault, begun.id)
    assert (operation.failed_rounds, ops.VERIFY in operation.passed) == (0, False)
    assert json.loads(wiki.vault.ops_ledger.read_text().splitlines()[-1])["result"] == "no verdict"
    with pytest.raises(RefusedError, match="run `op verify` first"):
        ops.commit(wiki, begun.id)
    # The one that did answer is not asked again.
    judges(neutrality_auditor=None)
    assert [found.verdict for found in verify.run(wiki, begun.id)] == ["PASS", "CLEAN"]
    ops.commit(wiki, begun.id)


def test_a_verdict_that_blocks_counts_also_when_the_other_verifier_failed(
    wiki: Wiki, begun: Operation, judges: Callable[..., None],
) -> None:
    judges(coverage_verifier=None, neutrality_auditor={"verdict": "DRIFT", "findings": [finding("critical")]})
    ops.check(wiki, begun.id)
    with pytest.raises(RefusedError, match=r"(?s)neutrality-auditor: DRIFT.*no verdict: coverage-verifier: .*left: 2"):
        verify.run(wiki, begun.id)
    assert json.loads(wiki.vault.ops_ledger.read_text().splitlines()[-1])["result"] == "no verdict"


def test_a_verdict_counts_for_these_bytes_only(wiki: Wiki, begun: Operation, judges: Callable[..., None]) -> None:
    judges()
    ops.check(wiki, begun.id)
    verify.run(wiki, begun.id)
    draft(wiki, begun, NEW, page(NEW, body="Something else."))
    with pytest.raises(RefusedError, match="run `op validate` first: staging changed"):
        ops.commit(wiki, begun.id)
    ops.check(wiki, begun.id)
    with pytest.raises(RefusedError, match="run `op verify` first: staging changed"):
        ops.commit(wiki, begun.id)
    judges(coverage_verifier={"verdict": "FAIL", "findings": [finding("critical")]})
    with pytest.raises(RefusedError, match="coverage-verifier: FAIL"):
        verify.run(wiki, begun.id)


def test_one_critical_finding_among_small_ones(wiki: Wiki, begun: Operation, judges: Callable[..., None]) -> None:
    judges(coverage_verifier={"verdict": "PARTIAL", "findings": [finding("minor"), finding("critical")]})
    ops.check(wiki, begun.id)
    with pytest.raises(RefusedError, match="coverage-verifier: FAIL"):
        verify.run(wiki, begun.id)


def test_the_verifiers_hear_about_changed_pages(wiki: Wiki, begun: Operation, judges: Callable[..., None]) -> None:
    judges()
    decide(wiki, begun, update={YEAST: "a new number"}, skip={SOURCE: "x"})
    ops.stage(wiki, begun.id, YEAST).copy.write_text(
        page(YEAST, body="New.", sources=f'["[[{SOURCE}]]", "[[{NEW}]]"]'))
    assert commit(wiki, begun) == ops.Commit([NEW], [YEAST], [])
    assert f"Changed pages: {YEAST}\n" in call(wiki, "coverage-verifier")["stdin"]
    result = json.loads(wiki.vault.ops_ledger.read_text().splitlines()[-1])
    assert (result["updated"], result["source"]) == ([YEAST], begun.source)


FAILS = {"verdict": "FAIL", "findings": [finding("critical")]}


def test_the_verdict_on_exactly_these_drafts_counts(
    wiki: Wiki, begun: Operation, judges: Callable[..., None],
) -> None:
    judges(neutrality_auditor={"verdict": "MINOR", "findings": [finding("minor")]})
    ops.check(wiki, begun.id)
    verify.run(wiki, begun.id)
    first = (wiki.vault.staging(begun.id) / f"{NEW}.md").read_text()
    draft(wiki, begun, NEW, page(NEW, body="A repair that is none."))
    judges(coverage_verifier=FAILS)
    ops.check(wiki, begun.id)
    with pytest.raises(RefusedError, match="coverage-verifier: FAIL"):
        verify.run(wiki, begun.id)
    draft(wiki, begun, NEW, first)
    ops.check(wiki, begun.id)
    ops.commit(wiki, begun.id)
    assert "Coverage: PASS\nNeutrality: MINOR\n" in wiki.vault.log.read_text()
    result = json.loads(wiki.vault.ops_ledger.read_text().splitlines()[-1])
    assert result["verdicts"] == {"coverage-verifier": "PASS", "neutrality-auditor": "MINOR"}


@pytest.mark.parametrize("strict_first", [True, False])
def test_of_two_verifications_at_once_the_stricter_counts(
    wiki: Wiki, begun: Operation, judges: Callable[..., None], monkeypatch: pytest.MonkeyPatch, *, strict_first: bool,
) -> None:
    ops.check(wiki, begun.id)
    real = child.judge_all

    def meanwhile(*arguments: Any, **options: Any) -> Any:
        monkeypatch.setattr(child, "judge_all", real)
        judges(**({"coverage_verifier": FAILS} if strict_first else {}))
        with contextlib.suppress(RefusedError):
            verify.run(wiki, begun.id)  # begins later and ends first
        judges(**({} if strict_first else {"coverage_verifier": FAILS}))
        return real(*arguments, **options)

    monkeypatch.setattr(child, "judge_all", meanwhile)
    with pytest.raises(RefusedError, match="coverage-verifier: FAIL"):
        verify.run(wiki, begun.id)
    with pytest.raises(RefusedError, match="run `op verify` first"):
        ops.commit(wiki, begun.id)


def test_a_change_that_is_taken_back_while_it_is_read(
    wiki: Wiki, begun: Operation, judges: Callable[..., None], monkeypatch: pytest.MonkeyPatch,
) -> None:
    judges()
    ops.check(wiki, begun.id)
    path = wiki.vault.staging(begun.id) / f"{NEW}.md"
    real = child.judge_all

    def meanwhile(*arguments: Any, **options: Any) -> Any:
        before = path.read_text()
        path.write_text(page(NEW, body="Something better."))
        found = real(*arguments, **options)
        path.write_text(before)
        return found

    monkeypatch.setattr(child, "judge_all", meanwhile)
    with pytest.raises(RefusedError, match="somebody wrote in staging"):
        verify.run(wiki, begun.id)


def test_how_long_a_verifier_may_take(
    wiki: Wiki, begun: Operation, monkeypatch: pytest.MonkeyPatch,
) -> None:
    given = []

    def ask(_: object, questions: list[object], *, seconds: float, **_more: object) -> list[child.Answer]:
        given.append(seconds)
        return [child.Answer(None, "x") for _ in questions]

    monkeypatch.setattr(child, "judge_all", ask)
    ops.check(wiki, begun.id)
    with pytest.raises(WikiError, match="no verdict"):
        verify.run(wiki, begun.id)
    assert given == [wiki.config.limits.verify_minutes * 60]


def test_a_draft_that_changes_while_it_is_read(
    wiki: Wiki, begun: Operation, judges: Callable[..., None], monkeypatch: pytest.MonkeyPatch,
) -> None:
    judges()
    ops.check(wiki, begun.id)
    real = child.judge_all

    def meanwhile(*arguments: Any, **options: Any) -> Any:
        draft(wiki, begun, NEW, page(NEW, body="Quick, before it is read."))
        add(wiki, "oats.md", "# Oats\n")  # nothing is locked while the verifiers read
        return real(*arguments, **options)

    monkeypatch.setattr(child, "judge_all", meanwhile)
    with pytest.raises(RefusedError, match="somebody wrote in staging while the verifiers were reading"):
        verify.run(wiki, begun.id)
    assert state.load_operation(wiki.vault, begun.id).verdicts == {}


def test_three_bad_verdicts_end_the_operation(wiki: Wiki, begun: Operation, judges: Callable[..., None]) -> None:
    judges(coverage_verifier={"verdict": "FAIL", "findings": [finding("critical")]})
    ops.check(wiki, begun.id)
    for message in ("rounds left: 2", "rounds left: 1", "The operation is abandoned"):
        with pytest.raises(RefusedError, match=message):
            verify.run(wiki, begun.id)
    assert state.holder(wiki.vault) is None


def test_ending_a_verification_ends_both_verifiers(installed: Wiki, claude: Callable[..., None]) -> None:
    operation = ingest.begin(installed, add(installed).path).operation
    draft(installed, operation, NEW)
    ops.check(installed, operation.id)
    claude("hang politely")
    with catchable(signal.SIGTERM):
        process = subprocess.Popen([installed.vault.launcher, "op", "verify", "--op", operation.id],
                                   cwd=installed.vault.root, stderr=subprocess.PIPE, text=True, start_new_session=True)
    files = [installed.vault.root / f"fake-claude-pids-{agent}" for agent in rules.Ingest.verifiers]
    deadline = time.monotonic() + 30
    while not all(path.exists() for path in files) and time.monotonic() < deadline:
        time.sleep(0.05)
    process.send_signal(signal.SIGTERM)
    _, errors = process.communicate(timeout=60)
    assert (process.returncode, errors.strip()) == (143, "llm-wiki: stopped")
    for path in files:
        for pid in path.read_text().split():
            with pytest.raises(ProcessLookupError):
                os.kill(int(pid), 0)


# answers


ANSWER = "derived-{}-rye"


def answer(wiki: Wiki, text: str = "Rye rests. [[source-lee2020-sourdough]]", **fields: str) -> Operation:
    operation = ops.begin(wiki, "query", "Rye?", question="Does rye rest?")
    slug = ANSWER.format(operation.started[:10])
    draft(wiki, operation, slug, asked("Does rye\n rest?", page(slug, body=text, **fields)))
    return operation


def asked(question: str, text: str) -> str:
    """Put the question into the page of an answer."""
    return text.replace("## Question\n", f"## Question\n\n{question}\n")


def test_an_answer_is_filed(wiki: Wiki, judges: Callable[..., None]) -> None:
    judges()
    operation = answer(wiki)
    slug = ANSWER.format(operation.started[:10])
    assert ops.check(wiki, operation.id) == [slug]
    (verdict,) = verify.run(wiki, operation.id)
    assert verdict.verdict == "PASS"
    prompt = call(wiki, "citation-verifier")["stdin"]
    assert "Does rye rest?" in prompt
    assert f"`.work/ops/{operation.id}/staging/{slug}.md`" in prompt
    assert ops.commit(wiki, operation.id) == ops.Commit([slug], [], [])
    (entry,) = log.parse(wiki.vault.log.read_text(), "UTC")
    assert entry.lines == ("Question: Does rye rest?", f"Filed: [[{slug}]]", "Citation: PASS")


def test_what_an_answer_must_hold(wiki: Wiki) -> None:
    operation = answer(wiki, f"Rye rests. [[{DERIVED}]]", derived_citations=f'["[[{DERIVED}]]"]')
    found = problems(wiki, operation)
    assert f"## Factual grounding cites [[{DERIVED}]]; facts come from the source layer" in found
    assert f"'sources' names pages the text does not cite: [[{SOURCE}]]" in found
    ops.abandon(wiki, operation.id, "x")
    operation = answer(wiki, f"Rye rests. [[{YEAST}]] [[{SOURCE}]]")
    assert f"'sources' does not name what the text cites: [[{YEAST}]]" in problems(wiki, operation)
    ops.abandon(wiki, operation.id, "x")
    operation = answer(wiki, "Rye rests.")
    assert "## Factual grounding cites no page" in problems(wiki, operation)
    draft(wiki, operation, "derived-2026-01-02-oats")
    found = problems(wiki, operation)
    assert "one new derived page and nothing else" in found
    assert "derived-2026-01-02-oats: a page made today is named with today's date" in found


def test_an_answer_never_changes_a_page(wiki: Wiki, judges: Callable[..., None]) -> None:
    judges()
    operation = answer(wiki)
    slug = ANSWER.format(operation.started[:10])
    ops.check(wiki, operation.id)
    verify.run(wiki, operation.id)
    ops.commit(wiki, operation.id)
    before = wiki.vault.page(slug).read_bytes()
    second = answer(wiki, "Something else. [[source-lee2020-sourdough]]")  # the same day, the same topic
    assert f"{slug}: this page exists already, and an answer never changes a page" in problems(wiki, second)
    with pytest.raises(RefusedError, match="an answer never changes a page"):
        ops.stage(wiki, second.id, slug)
    # Also when a record says it was staged.
    record = state.load_operation(wiki.vault, second.id)
    record.base[slug] = state.sha256(before)
    state.save_operation(wiki.vault, record)
    assert "one new derived page and nothing else" in problems(wiki, second)
    assert wiki.vault.page(slug).read_bytes() == before


def test_small_gaps_need_a_person(wiki: Wiki, judges: Callable[..., None]) -> None:
    judges(citation_verifier={"verdict": "PARTIAL", "findings": [finding("minor")]})
    operation = answer(wiki)
    ops.check(wiki, operation.id)
    verify.run(wiki, operation.id)
    with pytest.raises(RefusedError, match="--accept-partial"):
        ops.commit(wiki, operation.id)
    # A repair that made it worse is taken back: the first verdict counts again.
    path = wiki.vault.staging(operation.id) / f"{ANSWER.format(operation.started[:10])}.md"
    first = path.read_text()
    path.write_text(first.replace("Rye rests.", "Rye never rests."))
    judges(citation_verifier=FAILS)
    ops.check(wiki, operation.id)
    with pytest.raises(RefusedError, match="citation-verifier: FAIL"):
        verify.run(wiki, operation.id)
    path.write_text(first)
    ops.check(wiki, operation.id)
    with pytest.raises(RefusedError, match="--accept-partial"):
        ops.commit(wiki, operation.id)
    ops.commit(wiki, operation.id, accept_partial=True)
    assert "Citation: PARTIAL" in wiki.vault.log.read_text()


def test_a_baseline_that_is_asked_for_while_an_answer_is_open(wiki: Wiki, judges: Callable[..., None]) -> None:
    judges()
    operation = answer(wiki)
    ops.check(wiki, operation.id)
    verify.run(wiki, operation.id)
    now = Wiki(wiki.vault, replace(wiki.config, baseline="declared"))
    with pytest.raises(RefusedError, match="no answers can be filed yet"):
        ops.commit(now, operation.id)


def test_a_bad_citation_is_blocked(wiki: Wiki, judges: Callable[..., None]) -> None:
    judges(citation_verifier={"verdict": "FAIL", "findings": [finding("critical")]})
    operation = answer(wiki)
    ops.check(wiki, operation.id)
    with pytest.raises(RefusedError, match="citation-verifier: FAIL"):
        verify.run(wiki, operation.id)
    with pytest.raises(RefusedError, match="run `op verify` first"):
        ops.commit(wiki, operation.id, accept_partial=True)


# what a person signs off


def test_no_answers_before_the_baseline(installed: Wiki, judges: Callable[..., None]) -> None:
    judges()
    vault = installed.vault
    vault.config.write_text(vault.config.read_text().replace("baseline: none ", "baseline: declared "))
    wiki = state.open_wiki(vault.root)

    def ask(*arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([vault.launcher, "op", *arguments], cwd=vault.root, input="Does rye\nrest?\n",
                              capture_output=True, text=True, check=False)

    refused = ask("begin", "query")
    assert (refused.returncode, "no answers can be filed yet" in refused.stderr) == (1, True)
    assert ask("decline").stdout == "logged: not permitted (pre-baseline)\n"
    assert "Question: Does rye rest?\nFiled: not permitted (pre-baseline)\n" in vault.log.read_text()
    assert "Baseline: not declared yet" in status.text(wiki)

    everything = dict.fromkeys(signoff.AFFIRMATIONS, True)
    with pytest.raises(RefusedError, match=r"missing: the sources were chosen by those rules \(--rules-followed\)"):
        signoff.declare_baseline(wiki, {**everything, "rules_followed": False})
    with pytest.raises(RefusedError, match=r"selection\.md says nothing yet"):
        signoff.declare_baseline(wiki, everything)
    selection = vault.guidance / "selection.md"
    selection.write_text(f"\ufeff{selection.read_text()}", encoding="utf-8")
    with pytest.raises(RefusedError, match=r"selection\.md says nothing yet"):
        signoff.declare_baseline(wiki, everything)
    selection.write_text("# Rules\n\nStudies of rye.\n")  # in a form of their own
    with pytest.raises(RefusedError, match="no source has a page yet"):
        signoff.declare_baseline(wiki, everything)
    path = add(wiki).path
    with pytest.raises(RefusedError, match="no source has a page yet"):
        signoff.declare_baseline(wiki, everything)
    operation = ingest.begin(wiki, path).operation
    draft(wiki, operation, NEW)
    ops.check(wiki, operation.id)
    verify.run(wiki, operation.id)
    ops.commit(wiki, operation.id)

    good = vault.log.read_bytes()
    vault.log.write_bytes(good + b"\xff\n")
    with pytest.raises(WikiError, match=r"log\.md is damaged"):
        signoff.declare_baseline(wiki, everything)
    assert (vault.log.read_bytes(), vault.baseline.exists()) == (good + b"\xff\n", False)
    vault.log.write_bytes(good)

    flags = ["--rules-written-first", "--rules-followed", "--reads-neutral"]
    assert run(wiki, "baseline", "declare", *flags[:2]).returncode == 1
    done = run(wiki, "baseline", "declare", *flags)
    assert (done.returncode, done.stdout) == (0, "declared, with 1 source\n")
    assert json.loads(vault.baseline.read_text())["sources"][0]["page"] == NEW
    assert f"] baseline | declared\n\nSources: [[{NEW}]]\nAffirmed: " in vault.log.read_text()
    assert "was declared already" in run(wiki, "baseline", "declare", *flags).stderr
    assert "Baseline" not in status.text(wiki)
    assert ask("begin", "query").returncode == 0
    assert ask("decline").stdout == "logged: declined\n"
    declined = json.loads(vault.ops_ledger.read_text().splitlines()[-1])
    assert (declined["kind"], declined["result"], declined["reason"]) == ("query", "declined", "declined")


def test_a_log_that_is_not_text(wiki: Wiki) -> None:
    wiki.vault.log.write_bytes(b"\xff")
    wiki.vault.charter.write_text("## Focus question\nIs rye better?\n")
    with pytest.raises(WikiError, match=r"log\.md is damaged: not UTF-8 text"):
        ops.decline(wiki, "Rye?", "declined")
    with pytest.raises(WikiError, match=r"log\.md is damaged: not UTF-8 text"):
        signoff.checkpoint(wiki, neutral=True)


@pytest.mark.parametrize(("text", "wanted"), [
    ("## Focus Question\n\nIs it?\n", "Is it?"), ("## Focus question:\nIs it?\n", "Is it?"),
    ("## Focus question: Is it?\n", "Is it?"), ("##\tFocus question ##\nIs it?\n", "Is it?"),
    ("## Focus question\n\nNone.\n", None), ("## Focus question\nNone yet.\n", None),
    ("## Focus question\nTBD\n", None), ("## Focus question\n(none)\n", None), ("## Focus question\n- none\n", None),
    ("## Focus question\n\u2014\n", None), ("\ufeff## Focus question\nIs it?\n", "Is it?"),
    ("## Focus question\nNone of the breads?\n", "None of the breads?"), ("## Focus question\n-\n## Other\nx\n", None),
    ("## Focus question\n<!-- Is it? -->\n", None), ("Is it?\n", None),
])
def test_ways_to_write_a_focus_question(wiki: Wiki, text: str, wanted: str | None) -> None:
    wiki.vault.charter.write_text(text)
    assert signoff.focus_question(wiki.vault) == wanted


def test_checkpoints(installed: Wiki) -> None:
    vault = installed.vault
    assert signoff.focus_question(vault) is None, "the hint in the comment is no question"
    with pytest.raises(RefusedError, match="names no focus question"):
        signoff.checkpoint(installed, neutral=True)
    line = json.dumps({"kind": "ingest", "result": "committed"}) + "\n"
    others = [{"kind": "ingest", "result": "abandoned"}, {"kind": "query", "result": "committed"}]
    vault.ops_ledger.write_text(line * 9 + "".join(json.dumps(other) + "\n" for other in others))
    vault.charter.write_text(vault.charter.read_text().replace(
        "## Focus question\n", "## Focus question\n\nIs rye better than wheat?\n"))
    assert signoff.focus_question(vault) == "Is rye better than wheat?"
    assert "Checkpoint" not in status.text(installed)
    with vault.ops_ledger.open("a") as ledger:
        ledger.write(line)
    assert "Checkpoint due: 10 sources were ingested" in status.text(installed)
    assert run(installed, "checkpoint", "--affirmed", "no").returncode == 0
    assert "] checkpoint | reads as neutral: no" in vault.log.read_text()
    assert json.loads(vault.ops_ledger.read_text().splitlines()[-1])["result"] == "no"
    assert "Checkpoint" not in status.text(installed)
    assert run(installed, "checkpoint", "--affirmed", "yes").returncode == 0
    assert json.loads(vault.ops_ledger.read_text().splitlines()[-1])["result"] == "yes"


# the commands


def test_the_commands_from_begin_to_commit(
    installed: Wiki, judges: Callable[..., None], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    judges(citation_verifier={"verdict": "PARTIAL", "findings": [finding("minor")]})
    monkeypatch.chdir(installed.vault.root)

    def tell(*arguments: str, stdin: str = "") -> str:
        monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
        assert cli.main(["op", *arguments]) == 0
        return capsys.readouterr().out

    add(installed)
    told = dict(line.split(": ", 1) for line in tell("begin", "ingest", "raw/rye.md").splitlines())
    number, staging = told["operation"], installed.vault.root / told["staging"]
    assert (installed.vault.root / told["text"].split(" (")[0]).read_text().startswith("# Rye")
    assert (installed.vault.root / told["decide about every page in"]).is_file()
    assert told["today"] == number[:4] + "-" + number[4:6] + "-" + number[6:8]
    (staging / f"{NEW}.md").write_text(page(NEW))
    assert tell("validate", "--op", number) == f"the drafts pass the checks: {NEW}\n"
    assert tell("verify", "--op", number) == "coverage-verifier: PASS\nneutrality-auditor: CLEAN\n"
    assert tell("commit", "--op", number) == f"created: {NEW}\n"

    told = dict(line.split(": ", 1) for line in tell("begin", "query", stdin="Rye $1 `x`?\n").splitlines())
    slug = told["name the page"].replace("<topic>", "rye")
    text = asked("Rye $1 `x`?", page(slug, body=f"Rests. [[{NEW}]]", sources=f'["[[{NEW}]]"]'))
    (installed.vault.root / told["staging"] / f"{slug}.md").write_text(text)
    tell("validate", "--op", told["operation"])
    assert "citation-verifier: PARTIAL\n- minor: " in tell("verify", "--op", told["operation"])
    assert cli.main(["op", "commit", "--op", told["operation"]]) == 1, "only with the option"
    capsys.readouterr()
    tell("commit", "--op", told["operation"], "--accept-partial")
    assert "Question: Rye $1 `x`?" in installed.vault.log.read_text()

    add(installed, "oats.md", "# Oats\n")
    number = tell("begin", "ingest", "raw/oats.md").split()[1]
    assert cli.main(["op", "stage", "--op", number, "source-x-y", NEW]) == 1
    shown = capsys.readouterr()
    assert "staged: " in shown.out, "one that is not there does not stop the others"
    assert "there is no page 'source-x-y'" in shown.err
    assert tell("drop", "--op", number, NEW) == f"dropped: {NEW}\n"
    (installed.vault.staging(number) / "oats.txt").write_text("x")
    assert cli.main(["op", "drop", "--op", number, NEW, "oats.txt"]) == 1
    shown = capsys.readouterr()
    assert "dropped: oats.txt; the draft is in " in shown.out
    assert "/dropped-1.txt until this operation is committed or the next one begins\n" in shown.out
    assert f"there is no draft of '{NEW}'" in shown.err
    assert "abandoned; the drafts stay in" in tell("abandon", "--op", number, "--reason", "no")
    monkeypatch.setattr("sys.stdin", io.StringIO(" \n"))
    assert cli.main(["op", "decline"]) == 2


def test_what_begin_says_about_names_and_versions(
    wiki: Wiki, begun: Operation, judges: Callable[..., None], monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    judges()
    commit(wiki, begun)
    monkeypatch.chdir(wiki.vault.root)
    source = newer(wiki, sources.load(wiki.vault)[0], RYE.replace("long", "short"))
    assert cli.main(["op", "begin", "ingest", source.path]) == 0
    told = capsys.readouterr().out
    assert "name the page: source-rye2-<topic>, if 'rye2' is right\n" in told
    assert f"older version: [[{NEW}]]; the tool marks that page and links the two." in told
    ops.abandon(wiki, told.split()[1], "x")
    source = add(wiki, "oats.pdf", build([(72, 720, 20, "How Long Oats Rest"), *BODY], BODY))
    assert cli.main(["op", "begin", "ingest", source.path]) == 0
    told = capsys.readouterr().out
    assert "name the page: source-<author><year>-<topic>, such as source-lee2020-sourdough\n" in told
    assert "older version" not in told
    ops.abandon(wiki, told.split()[1], "x")
    rows = [replace(row, page=None if row.page else SOURCE) if row.id != source.id else row
            for row in sources.load(wiki.vault)]
    wiki.vault.sources_ledger.write_bytes(sources.dump(rows))
    assert cli.main(["op", "begin", "ingest", rows[0].path]) == 0
    assert f"newer version: [[{SOURCE}]] is in the wiki already." in capsys.readouterr().out


# what people wrote on a live page


NOTES = [
    "- [[source-gone2020-x]] — a page that was deleted\n  - Anna: this one was withdrawn, do not use",
    "- [[source-lee2020-sourdough] — a bracket is missing", "- [[source-lee2020-sourdough.md]] — with its ending",
    "- [[wiki/source-lee2020-sourdough]] — with its folder", "- [[Source-Lee2020-Sourdough]] — in capital letters",
    "- [[log]] — see May", "- [[index]] — see the list", "- [[Annas notes]] — see my notes",
    f"- [[{SOURCE}]] — says the opposite:\n  no salt at all\n\n  says Anna",
]


@pytest.mark.parametrize("note", NOTES)
def test_no_line_a_person_wrote_is_taken_away(
    wiki: Wiki, begun: Operation, judges: Callable[..., None], note: str,
) -> None:
    judges()
    (wiki.vault.wiki / "Annas notes.md").write_text("mine")
    live = wiki.vault.page(YEAST)
    live.write_text(f"{live.read_text().rstrip()}\n\n{note}\n- [[{SOURCE}]] — wheat\n")
    before = live.read_text()
    assert commit(wiki, begun).traced == [YEAST]
    assert live.read_text() == before.replace(
        "updated: 2026-01-02T10:00:00+09:00", f"updated: {begun.started}") + f"- [[{NEW}]] — rye and yeast\n"


@pytest.mark.parametrize("note", NOTES)
def test_lines_under_the_traces_of_an_updated_page(wiki: Wiki, begun: Operation, note: str) -> None:
    (wiki.vault.wiki / "Annas notes.md").write_text("mine")
    live = wiki.vault.page(YEAST)
    live.write_text(f"{live.read_text().rstrip()}\n\n{note}\n")
    decide(wiki, begun, update={YEAST: "a new number"}, skip={SOURCE: "x"})
    copy = ops.stage(wiki, begun.id, YEAST).copy
    fields = {"body": "New.", "sources": f'["[[{SOURCE}]]", "[[{NEW}]]"]'}
    copy.write_text(page(YEAST, **fields))
    if "gone2020" in note:
        ops.check(wiki, begun.id)  # what it leads to is gone, so the author may leave it out
    else:
        assert f"{YEAST}: lines under ## Traces are gone. " in problems(wiki, begun)
    copy.write_text(f"{page(YEAST, **fields).rstrip()}\n\n{note}\n- [[{NEW}]] — new\n")
    ops.check(wiki, begun.id)
    copy.write_text(f"{page(YEAST, **fields).rstrip()}\n\n{note}\n- [[source-new2020-x]] — a mistake\n")
    assert "links to [[source-new2020-x]], which does not exist" in problems(wiki, begun)


@pytest.mark.parametrize("note", [
    "- [[loaf.png]] — Anna: our own loaf", "- [[kim2026.pdf#page=4]] — Anna: the opposite", "- [[CHARTER]] — Anna",
    "- [[lent2020.pdf]] — Anna: on another computer", f"- [[{SOURCE}]] — below < 5 degrees",
    f"- [[{SOURCE}]] — at -5 degrees", f"- [[{SOURCE}]] — ~~5 % salt~~", f"- [[{SOURCE}]] — 5*3*2 and a_b_c",
    "## traces:\n- [[source-lee2020-sourdough]] — a second list", "## Traces\n- [[source-lee2020-sourdough]] — again",
])
def test_lines_that_are_easily_lost(wiki: Wiki, begun: Operation, note: str) -> None:
    lent = add(wiki, "lent2020.md", "# Lent\n")
    rows = [replace(row, path="raw/lent2020.pdf") if row.id == lent.id else row for row in sources.load(wiki.vault)]
    wiki.vault.sources_ledger.write_bytes(sources.dump(rows))  # git does not hold PDFs
    (wiki.vault.raw / "assets").mkdir(parents=True)
    for name in ("raw/assets/loaf.png", "raw/kim2026.pdf", "CHARTER.md"):
        (wiki.vault.root / name).write_text("x")
    live = wiki.vault.page(YEAST)
    live.write_text(f"{live.read_text().rstrip()}\n\n{note}\n")
    decide(wiki, begun, update={YEAST: "a new number"}, skip={SOURCE: "x"})
    copy = ops.stage(wiki, begun.id, YEAST).copy
    text = page(YEAST, body="New.", sources=f'["[[{SOURCE}]]", "[[{NEW}]]"]').rstrip()
    line = note.splitlines()[-1]
    other = line.replace("<", ">").replace("-5", "5").replace("~~", "").replace("5*3", "53")
    for changed in {"", other} - {line}:
        copy.write_text(f"{text}\n\n{changed}\n")
        assert f"{YEAST}: lines under ## Traces are gone. " in problems(wiki, begun)
    copy.write_text(f"{text}\n\n{line}\n")
    ops.check(wiki, begun.id)


def test_other_ways_to_write_the_same_line(wiki: Wiki, begun: Operation) -> None:
    live = wiki.vault.page(YEAST)
    live.write_text(f"{live.read_text().rstrip()}\n\n*  [[wiki/{SOURCE}.md]] —  **much**  _less_ salt\n")
    decide(wiki, begun, update={YEAST: "a new number"}, skip={SOURCE: "x"})
    text = page(YEAST, body="New.", sources=f'["[[{SOURCE}]]", "[[{NEW}]]"]').rstrip()
    ops.stage(wiki, begun.id, YEAST).copy.write_text(f"{text}\n\n- [[{SOURCE}]] — much less salt\n")
    ops.check(wiki, begun.id)


def test_putting_a_link_right_is_no_loss(wiki: Wiki, begun: Operation) -> None:
    live = wiki.vault.page(YEAST)
    live.write_text(f"{live.read_text().rstrip()}\n\n- [[wiki/{SOURCE}.md] — wheat\n")
    decide(wiki, begun, update={YEAST: "a new number"}, skip={SOURCE: "x"})
    text = page(YEAST, body="New.", sources=f'["[[{SOURCE}]]", "[[{NEW}]]"]').rstrip()
    ops.stage(wiki, begun.id, YEAST).copy.write_text(f"{text}\n\n- [[{SOURCE}]] — wheat\n")
    ops.check(wiki, begun.id)


@pytest.mark.parametrize("damage", ["## Traces\n", "```\n## Traces\n"])
def test_a_page_without_a_place_for_a_line(
    wiki: Wiki, begun: Operation, judges: Callable[..., None], damage: str,
) -> None:
    live = wiki.vault.page(YEAST)
    good = live.read_text()
    live.write_text(good.replace("## Traces\n", "" if damage[0] == "#" else damage))
    found = problems(wiki, begun)
    assert f"{YEAST}: the tool cannot add a line to the live page: it has no section ## Traces" in found
    live.write_text(good)
    judges()
    commit(wiki, begun)
    old = wiki.vault.page(NEW)
    old.write_text(old.read_text().replace("## Traces\n", "" if damage[0] == "#" else damage))
    source = newer(wiki, sources.load(wiki.vault)[0], RYE.replace("long", "short"))
    operation = ingest.begin(wiki, source.path).operation
    draft(wiki, operation, "source-kim2027-rye")
    decide(wiki, operation, skip={SOURCE: "x", YEAST: "x"})
    with pytest.raises(RefusedError, match=r"has no section ## Traces .*This is no failed round"):
        ops.check(wiki, operation.id)
    assert state.load_operation(wiki.vault, operation.id).failed_rounds == 0


def test_every_fault_of_a_live_page_is_no_reason_to_stop(wiki: Wiki, begun: Operation) -> None:
    live = wiki.vault.page(YEAST)
    text = live.read_text()
    for damaged in (text.replace("updated: ", "stale: false\nchanged: ").replace("tags: [bread]\n", ""),
                    text.replace("created: 2026-01-02T10:00:00+09:00", "created: yesterday"),
                    text.replace("updated: 2026-01-02T10:00:00+09:00\n", "updated: soon\n")):
        assert damaged != text
        live.write_text(damaged)
        assert ops.check(wiki, begun.id) == [YEAST, NEW]


def test_a_live_page_that_does_not_say_when_it_was_made(wiki: Wiki, begun: Operation) -> None:
    live = wiki.vault.page(YEAST)
    live.write_text(live.read_text().replace("created: 2026-01-02T10:00:00+09:00", "created: yesterday"))
    decide(wiki, begun, update={YEAST: "x"}, skip={SOURCE: "x"})
    copy = ops.stage(wiki, begun.id, YEAST).copy
    copy.write_text(page(YEAST, body="New.", sources=f'["[[{SOURCE}]]", "[[{NEW}]]"]', created="2026-01-01"))
    ops.check(wiki, begun.id)
    assert "created: 2026-01-01\n" in copy.read_text()


@pytest.mark.parametrize("zone", ["America/New_York", "Asia/Tokyo"])
def test_a_page_made_by_hand_without_an_offset(wiki: Wiki, zone: str) -> None:
    here = Wiki(wiki.vault, replace(wiki.config, timezone=zone))
    operation = ingest.begin(here, add(here).path).operation
    draft(here, operation, NEW)
    decide(here, operation, trace={YEAST: "x"}, skip={SOURCE: "x"})
    later = f"{here.now() + timedelta(minutes=2):%Y-%m-%dT%H:%M:%S}"
    here.vault.page(YEAST).write_text(page(YEAST, created=later, updated=later))
    ops.check(here, operation.id)
    assert f"updated: {later}\n" in (here.vault.staging(operation.id) / f"{YEAST}.md").read_text()


def test_the_link_to_an_older_version_is_kept(wiki: Wiki, begun: Operation) -> None:
    second = "source-lee2021-sourdough"
    link = f'"[[{SOURCE}]]"'
    wiki.vault.page(second).write_text(page(second, supersedes=link))
    decide(wiki, begun, update={second: "a correction"}, skip={SOURCE: "x", YEAST: "x"})
    copy = ops.stage(wiki, begun.id, second).copy
    copy.write_text(page(second, body="New."))
    assert f"{second}: 'supersedes' must name [[{SOURCE}]], as it does on the live page" in problems(wiki, begun)
    copy.write_text(page(second, body="New.", supersedes=link))
    ops.check(wiki, begun.id)
    ops.drop(wiki, begun.id, second)
    decide(wiki, begun, update={SOURCE: "x"}, skip={second: "x", YEAST: "x"})
    ops.stage(wiki, begun.id, SOURCE).copy.write_text(page(SOURCE, body="New.", supersedes=f'"[[{second}]]"'))
    assert f"{SOURCE}: leave out 'supersedes', as on the live page" in problems(wiki, begun)


def test_the_link_to_an_older_version_that_was_deleted(wiki: Wiki, begun: Operation) -> None:
    link = '"[[source-gone2019-x]]"'
    wiki.vault.page(SOURCE).write_text(page(SOURCE, supersedes=link))
    decide(wiki, begun, update={SOURCE: "a correction"}, skip={YEAST: "x"})
    copy = ops.stage(wiki, begun.id, SOURCE).copy
    copy.write_text(page(SOURCE, body="New.", supersedes=link))
    assert f"{SOURCE}: leave out 'supersedes': [[source-gone2019-x]], which it names on the live page, is gone" in (
        problems(wiki, begun))
    copy.write_text(page(SOURCE, body="New."))
    ops.check(wiki, begun.id)


def test_an_older_version_whose_page_comes_back(wiki: Wiki, begun: Operation) -> None:
    newest = "source-kim2027-rye"
    text = page(newest, extra=f'supersedes: "[[{NEW}]]"\n')
    wiki.vault.page(newest).write_text(text)  # somebody deleted the page it names, and this ingest makes it again
    decide(wiki, begun, update={newest: "x"}, skip={SOURCE: "x", YEAST: "x"})
    copy = ops.stage(wiki, begun.id, newest).copy
    copy.write_text(page(newest, body="New."))
    assert f"{newest}: 'supersedes' must name [[{NEW}]], as it does on the live page" in problems(wiki, begun)
    copy.write_text(page(newest, body="New.", extra=f'supersedes: "[[{NEW}]]"\n'))
    ops.check(wiki, begun.id)


def test_a_newer_version_that_is_deleted_meanwhile(wiki: Wiki) -> None:
    first = add(wiki)
    second = newer(wiki, first, f"{RYE}2\n")
    later = "source-kim2027-rye"
    wiki.vault.page(later).write_text(page(later))
    wiki.vault.sources_ledger.write_bytes(sources.dump([
        replace(row, page=later if row.id == second.id else None) for row in sources.load(wiki.vault)]))
    operation = ingest.begin(wiki, first.path).operation
    path = draft(wiki, operation, NEW)
    decide(wiki, operation, skip={SOURCE: "x", YEAST: "x", later: "x"})
    ops.check(wiki, operation.id)
    assert "stale: true" in path.read_text()
    wiki.vault.page(later).unlink()
    decide(wiki, operation, skip={SOURCE: "x", YEAST: "x"})
    ops.check(wiki, operation.id)
    assert "stale" not in path.read_text()
    assert later not in path.read_text()


def updated(wiki: Wiki, begun: Operation, notes: str, *, body: str = "New.", extra: str = "") -> Path:
    """Put notes under the traces of a live page, stage it, and write a draft without them. Returns the draft."""
    live = wiki.vault.page(YEAST)
    live.write_text(f"{page(YEAST, extra=extra).rstrip()}\n\n{notes}\n")
    decide(wiki, begun, update={YEAST: "a new number"}, skip={SOURCE: "x"})
    copy = ops.stage(wiki, begun.id, YEAST).copy
    copy.write_text(page(YEAST, body=body, sources=f'["[[{SOURCE}]]", "[[{NEW}]]"]'))
    return copy


def test_every_lost_line_is_named_at_once_and_whole(wiki: Wiki, begun: Operation) -> None:
    long = f"- [[{SOURCE}]] — Anna's \"first\" report \\[1] {'on how long a rye dough rests ' * 6}in one oven"
    notes = f"{long}\n- [[{SOURCE}]] — line B:\n  with more below it\n- without a link"
    copy = updated(wiki, begun, notes)
    before = copy.read_text()
    found = problems(wiki, begun)
    told = found.partition("as they are on the live page:\n")[2].partition("\nrounds left")[0]
    assert told == notes
    copy.write_text(f"{before.rstrip()}\n\n{told}\n")
    ops.check(wiki, begun.id)  # put back as the message shows them


@pytest.mark.parametrize("note", [
    "- [[Br\u00fbl\u00e9e 2026.pdf]] — Anna: page 4", "- [[oven.png]] — Anna: our own oven",
    f"- [[source-gone2020-x]] — Anna: read [[{SOURCE}]] instead", "- [[]] — Anna: the thesis from May, find it",
    "- [[source-gone2020-x]] — Anna: see ![[oven.png]]", "- [[Annas scan]] — Anna: page 2",
])
def test_no_line_of_a_person_is_lost_without_a_word(wiki: Wiki, begun: Operation, tmp_path: Path, note: str) -> None:
    raw, pictures = wiki.vault.raw, tmp_path / "pictures"
    pictures.mkdir()
    for path in (raw / "Bru\u0302le\u0301e 2026.pdf", raw / "Annas scan.pdf", pictures / "oven.png"):
        path.write_text("x")
    (raw / "pictures").symlink_to(pictures)
    (pictures / "back").symlink_to(raw)  # and round again
    (pictures / "up").symlink_to(tmp_path)
    updated(wiki, begun, note)
    assert note in problems(wiki, begun)


def test_the_sweep_is_told_about_lines_under_the_traces(installed: Wiki) -> None:
    skill = installed.vault.root / ".claude" / "skills" / "wiki-ingest" / "SKILL.md"
    task = " ".join(line for line in skill.read_text().splitlines() if line.startswith("> "))
    assert "The lines under `## Traces` do not count as the page's text, and nobody changes them" in task


def test_a_line_that_leads_to_the_new_page_is_not_lost(wiki: Wiki, begun: Operation) -> None:
    note = f"- [[{NEW}]] — Anna: the 70 % there is a misprint"  # somebody deleted that page, and it comes back
    copy = updated(wiki, begun, note)
    found = problems(wiki, begun)
    assert f"{YEAST}: lines under ## Traces are gone. " in found
    assert note in found
    copy.write_text(f"{copy.read_text().rstrip()}\n\n{note}\n")
    ops.check(wiki, begun.id)


@pytest.mark.parametrize(("then", "now"), [
    ("- Anna\u00a0: page 4", "- Anna : page 4"), ("* Anna: page 4", "- Anna: page 4"),
    ("- **Anna**: page 4", "- Anna: page 4"), ("* [[kim2025.pdf]] — page 4", "- [[kim2025.pdf]] — page 4"),
    ("- [[kim2025.pdf]] — **page** 4", "* [[raw/kim2025.pdf]] — page 4"),
])
def test_a_line_with_a_fault_can_be_kept_in_other_letters(wiki: Wiki, begun: Operation, then: str, now: str) -> None:
    (wiki.vault.raw / "kim2025.pdf").write_text("x")
    copy = updated(wiki, begun, then)
    before = copy.read_text().rstrip()
    copy.write_text(f"{before}\n\n{now}\n")
    ops.check(wiki, begun.id)
    copy.write_text(f"{before}\n\n{now} and 5\n")
    assert "a line under ## Traces is not" in (found := problems(wiki, begun)) or "which does not exist" in found


@pytest.mark.parametrize(("now", "problem"), [
    (f"* [[{SOURCE}]] — wheat", "a line under ## Traces is not '- [[slug]] — text'"),
    (f"- [[old/{SOURCE}]] — wheat", f"links to [[old/{SOURCE}]], which does not exist"),
])
def test_a_line_without_a_fault_gets_none(wiki: Wiki, begun: Operation, now: str, problem: str) -> None:
    copy = updated(wiki, begun, f"- [[{SOURCE}]] — wheat")
    copy.write_text(f"{copy.read_text().rstrip()}\n\n{now}\n")
    assert problem in problems(wiki, begun)


RECIPE = f"- [[{SOURCE}]] — Anna's recipe:\n```\nflour 100\n```"
ADDED = f"- [[{NEW}]] — new"


@pytest.mark.parametrize("then", [f"- [[{SOURCE}]] — Anna: see ![[oven.png]]", "- [[log]] — see May",
                                  "- [[index]] — see ![[kim2025.pdf]]"])
def test_a_line_that_shows_a_picture_or_names_the_log_has_no_fault(wiki: Wiki, begun: Operation, then: str) -> None:
    copy = updated(wiki, begun, then)
    before = copy.read_text().rstrip()
    copy.write_text(f"{before}\n\n{then.replace('- ', '* ', 1)}\n")
    assert "a line under ## Traces is not '- [[slug]] — text'" in problems(wiki, begun)
    copy.write_text(f"{before}\n\n{then}\n")
    ops.check(wiki, begun.id)


@pytest.mark.parametrize(("then", "now"), [
    (f"- [[{SOURCE}]] — Anna\u00a0: from May, [[]]", f"- [[{SOURCE}]] — Anna : from May, [[]]"),
    (f"- [[{SOURCE}]] — Anna: from May, [[]]", f"- [[{SOURCE}]] — Anna: from May, [[]]"),
    (f"- [[{DERIVED}]] — **see** the answer", f"- [[{DERIVED}]] — see the answer"),
])
def test_a_line_whose_link_is_a_fault_can_be_kept(wiki: Wiki, begun: Operation, then: str, now: str) -> None:
    copy = updated(wiki, begun, then)
    copy.write_text(f"{copy.read_text().rstrip()}\n\n{now}\n")
    ops.check(wiki, begun.id)


@pytest.mark.parametrize("notes", [f"{RECIPE}\n{ADDED}", f"{ADDED}\n{RECIPE}"])
def test_a_code_block_of_a_person_is_kept(wiki: Wiki, begun: Operation, notes: str) -> None:
    copy = updated(wiki, begun, RECIPE)
    copy.write_text(f"{copy.read_text().rstrip()}\n\n{notes}\n")
    ops.check(wiki, begun.id)


def test_what_a_code_block_under_the_traces_does_to_the_page(wiki: Wiki, begun: Operation) -> None:
    wheat = f"- [[{SOURCE}]] — wheat"
    copy = updated(wiki, begun, f"{RECIPE}\n{wheat}")
    before = copy.read_text().rstrip()
    opened, inside = "a code block (```) is never closed", "stands in a code block (```), where it is no link"
    copy.write_text(f"{before}\n\n{RECIPE}\n{wheat}\n```\n{ADDED}\n")  # one ``` too many
    found = problems(wiki, begun)
    assert (opened in found, inside in found) == (True, False)
    copy.write_text(f"{before}\n\n{RECIPE.removesuffix('```').rstrip()}\n{wheat}\n{ADDED}\n")  # one too few
    found = problems(wiki, begun)
    assert opened in found
    assert "and as often as there:\n```" in found
    for line in (ADDED, wheat):  # a new line, and one that a person wrote below the block
        notes = f"{RECIPE}\n{wheat}".replace(f"\n{wheat}", "") if line == wheat else f"{RECIPE}\n{wheat}"
        copy.write_text(f"{before}\n\n{notes.replace('flour 100', f'flour 100{chr(10)}{line}')}\n")
        found = problems(wiki, begun)
        assert f"{inside}; put it above or below the block: {line}" in found


def test_a_code_block_that_was_open_before(wiki: Wiki, begun: Operation) -> None:
    notes = f"- [[{SOURCE}]] — Anna:\n```\n- [[{SOURCE}]] — flour"
    copy = updated(wiki, begun, notes)
    before = copy.read_text().rstrip()
    copy.write_text(f"{before}\n\n{notes}\n{ADDED}\n")
    assert f"put it above or below the block: {ADDED}" in problems(wiki, begun)
    copy.write_text(f"{before}\n\n{ADDED}\n{notes}\n")
    ops.check(wiki, begun.id)


def test_words_without_a_link_may_stand_in_a_code_block(wiki: Wiki, begun: Operation) -> None:
    copy = updated(wiki, begun, f"- Anna: bake it hot\n{RECIPE}")
    recipe = RECIPE.replace("flour 100", "flour 100\n- Anna: bake it hot")
    copy.write_text(f"{copy.read_text().rstrip()}\n\n{recipe}\n")
    ops.check(wiki, begun.id)


def test_the_same_words_on_two_lines_are_two_lines(wiki: Wiki, begun: Operation) -> None:
    notes = "### Wheat\n- Anna: check page 4\n### Rye\n- Anna: check page 4"
    copy = updated(wiki, begun, notes)
    before = copy.read_text().rstrip()
    copy.write_text(f"{before}\n\n{notes.removesuffix('- Anna: check page 4')}{ADDED}\n")
    found = problems(wiki, begun)
    assert "as they are on the live page, and as often as there:\n- Anna: check page 4\n" in found
    copy.write_text(f"{before}\n\n{notes}\n{ADDED}\n")
    ops.check(wiki, begun.id)


@pytest.mark.parametrize("empty", ["- ", "*", "+ ", "- [ ] "])
def test_an_empty_bullet_is_no_line(wiki: Wiki, begun: Operation, empty: str) -> None:
    copy = updated(wiki, begun, f"- [[{SOURCE}]] — wheat\n{empty}")
    before = copy.read_text().rstrip()
    for notes in (ADDED, f"{empty}\n{ADDED}"):  # left out, and kept
        copy.write_text(f"{before}\n\n- [[{SOURCE}]] — wheat\n{notes}\n")
        ops.check(wiki, begun.id)


@pytest.mark.parametrize("below", ["  - Anna: page 4", "\t- [[Annas notes]]", "  and this", "  -\n  - Anna: page 4"])
def test_a_line_below_a_kept_line_is_not_lost(wiki: Wiki, begun: Operation, below: str) -> None:
    (wiki.vault.wiki / "Annas notes.md").write_text("mine")
    copy = updated(wiki, begun, f"- [[{SOURCE}]] — wheat\n{below}")
    text = copy.read_text().rstrip()
    copy.write_text(f"{text}\n\n- [[{SOURCE}]] — wheat\n{ADDED}\n")
    assert f"- [[{SOURCE}]] — wheat\n{below}" in problems(wiki, begun)
    copy.write_text(f"{text}\n\n- [[{SOURCE}]] — wheat\n{below}\n{ADDED}\n")
    ops.check(wiki, begun.id)


@pytest.mark.parametrize("empty", ["\t- ", "  - Anna: page 4\n  -", "\t- [ ] "])
def test_an_empty_bullet_below_a_line_is_no_line(wiki: Wiki, begun: Operation, empty: str) -> None:
    copy = updated(wiki, begun, f"- [[{SOURCE}]] — wheat\n{empty}")
    kept = "".join(f"{line}\n" for line in empty.split("\n")[:-1])
    copy.write_text(f"{copy.read_text().rstrip()}\n\n- [[{SOURCE}]] — wheat\n{kept}{ADDED}\n")
    ops.check(wiki, begun.id)


def test_the_path_of_a_page_that_is_not_live(wiki: Wiki, begun: Operation, tmp_path: Path) -> None:
    staging = wiki.vault.staging(begun.id)
    (tmp_path / "through").symlink_to(wiki.vault.root)
    for path in (f"wiki/{NEW}.md", str(staging / NEW), str(tmp_path / "through" / "wiki" / f"{NEW}.md")):
        (staging / f"{NEW}.md").write_text(page(NEW))
        assert ops.drop(wiki, begun.id, path), path
        assert not (staging / f"{NEW}.md").exists()
    (staging / f"{NEW}.md").write_text(page(NEW))
    for path in (f"raw/{NEW}.md", str(tmp_path / f"{NEW}.md"), f"sub/{NEW}"):
        with pytest.raises(RefusedError, match="there is no draft"):
            ops.drop(wiki, begun.id, path)
        assert (staging / f"{NEW}.md").exists(), path
    (staging / f"{DERIVED}.md").write_text("x")
    assert ops.drop(wiki, begun.id, f"wiki/derived/{DERIVED}.md")
    (staging / "notes.txt").write_text("x")
    assert ops.drop(wiki, begun.id, str(staging / "notes.txt"))
    for path in ("dispositions.json", str(staging / "dispositions.json")):
        with pytest.raises(RefusedError, match="the operation needs it"):
            ops.drop(wiki, begun.id, path)
    ops.stage(wiki, begun.id, str(tmp_path / "through" / "wiki" / f"{YEAST}.md"))
    wiki.vault.page(YEAST).unlink()
    with pytest.raises(RefusedError, match="the live page was deleted since it was staged"):
        ops.stage(wiki, begun.id, f"wiki/{YEAST}.md")
    assert ops.drop(wiki, begun.id, f"wiki/{YEAST}.md")


@pytest.mark.parametrize("note", ["- [x]", "2019.", "- 5", "-5"])
def test_a_short_line_is_a_line(wiki: Wiki, begun: Operation, note: str) -> None:
    updated(wiki, begun, note)
    assert f"as they are on the live page:\n{note}\n" in problems(wiki, begun)


def test_folders_that_lead_back_to_themselves_are_read_once(
    wiki: Wiki, begun: Operation, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("one", "two", "three"):
        (wiki.vault.raw / name).symlink_to(wiki.vault.raw)
    walked: list[str] = []

    def walk(*arguments: Any, **options: Any) -> Any:
        for step in WALK(*arguments, **options):
            walked.append(step[0])
            assert len(walked) < 200, "it goes round and round"
            yield step

    monkeypatch.setattr(os, "walk", walk)
    updated(wiki, begun, f"- [[{SOURCE}]] — wheat")
    assert "lines under ## Traces are gone" in problems(wiki, begun)
    assert walked


def test_a_link_to_the_folder_around_the_wiki_makes_nothing_part_of_it(wiki: Wiki, begun: Operation) -> None:
    around = wiki.vault.root.parent
    (around / "oven-notes.txt").write_text("x")
    (wiki.vault.raw / "around").symlink_to(around)
    updated(wiki, begun, "- [[oven-notes.txt]] — a file of the project")
    ops.check(wiki, begun.id)


def test_a_line_whose_links_all_lead_nowhere_may_go(wiki: Wiki, begun: Operation) -> None:
    trash = wiki.vault.root / ".trash"
    trash.mkdir()
    (trash / "source-gone2020-x.md").write_text("x")  # where Obsidian puts what is deleted
    updated(wiki, begun, "- [[source-gone2020-x]] — replaced by [[source-gone2021-x]]")
    ops.check(wiki, begun.id)


@pytest.mark.parametrize(("then", "now"), [("NFD", "NFC"), ("NFC", "NFD")])
def test_letters_that_are_written_in_two_ways(
    wiki: Wiki, begun: Operation, then: Literal["NFD", "NFC"], now: Literal["NFD", "NFC"],
) -> None:
    extra = "aliases: [l\u00e8ve]\ncr\u00e9dit: Anna\nsuppress_merge: non, d\u00e9cid\u00e9\n"
    # There is no such file, and only a line that the live page has already may name one.
    notes = f"- [[{SOURCE}]] — Anna: \u00e0 froid\n- [[cr\u00e9m\u00e9.pdf]] — Anna: \u00e0 chaud"
    copy = updated(wiki, begun, unicodedata.normalize(then, notes), extra=unicodedata.normalize(then, extra))
    text = page(YEAST, body="New.", sources=f'["[[{SOURCE}]]", "[[{NEW}]]"]', extra=extra)
    copy.write_text(unicodedata.normalize(now, f"{text.rstrip()}\n\n{notes}\n"))
    ops.check(wiki, begun.id)
    copy.write_text(unicodedata.normalize("NFC", copy.read_text()).replace("l\u00e8ve", "leve"))
    assert "the field 'aliases' is gone or has changed" in problems(wiki, begun)


@pytest.mark.parametrize("question", ["Que devient une pa\u0302te brise\u0301e ?", "\u0645\u0651\u064e\u0631\u0629?",
                                      "\u05e9\u05c2\u05b4\u05d9?"])
def test_a_question_that_was_typed_anew(wiki: Wiki, question: str) -> None:
    typed = unicodedata.normalize("NFC", question)
    assert typed != question
    operation = ops.begin(wiki, "query", "Rye?", question=question)
    slug = ANSWER.format(operation.started[:10])
    draft(wiki, operation, slug, asked(typed, page(slug, body=f"Rye rests. [[{SOURCE}]]")))
    ops.check(wiki, operation.id)


@pytest.mark.parametrize("value", ["not", "*not*", "__not__", "***not***", "___not___", "**_not_**", "_**not**_"])
def test_bold_and_italics_do_not_count(wiki: Wiki, begun: Operation, value: str) -> None:
    copy = updated(wiki, begun, f"- [[{SOURCE}]] — Anna: do {value} merge 5***3")
    copy.write_text(f"{copy.read_text().rstrip()}\n\n- [[{SOURCE}]] — Anna: do not merge 5***3\n")
    ops.check(wiki, begun.id)


@pytest.mark.parametrize("mark", ['suppress_merge: "no, Anna decided it in May"', 'stale: "true"', "suppress_merge: 5"])
def test_a_mark_with_words_of_a_person(wiki: Wiki, begun: Operation, mark: str) -> None:
    copy, name = updated(wiki, begun, "", extra=f"{mark}\n"), mark.partition(":")[0]
    gone = f"{YEAST}: the field '{name}' is gone or has changed; somebody added it to the live page"
    assert gone in problems(wiki, begun)
    fields = {"body": "New.", "sources": f'["[[{SOURCE}]]", "[[{NEW}]]"]'}
    copy.write_text(page(YEAST, **fields, extra=f"{name}: true\n"))
    assert gone in problems(wiki, begun)
    copy.write_text(page(YEAST, **fields, extra=f"{mark}\n"))
    ops.check(wiki, begun.id)


def test_a_mark_that_says_false_may_go(wiki: Wiki, begun: Operation) -> None:
    updated(wiki, begun, "", extra="stale: false\nsuppress_merge: false\n")
    ops.check(wiki, begun.id)


def test_no_draft_says_that_what_it_cites_is_out_of_date(wiki: Wiki) -> None:
    operation = answer(wiki, stale_by_citation=f'{{path: ["[[{DERIVED}]]"]}}')
    assert "leave out 'stale_by_citation'. The tool sets it" in problems(wiki, operation)


def test_a_newer_version_makes_no_other_page_out_of_date(wiki: Wiki) -> None:
    first = add(wiki)
    second = newer(wiki, first, f"{RYE}2\n")
    wiki.vault.sources_ledger.write_bytes(sources.dump([
        replace(row, page=SOURCE if row.id == second.id else None) for row in sources.load(wiki.vault)]))
    operation = ingest.begin(wiki, first.path).operation
    draft(wiki, operation, NEW)
    slug = f"concept-{operation.started[:10]}-resting"
    draft(wiki, operation, slug, page(slug, sources=f'["[[{NEW}]]"]', stale="true"))
    decide(wiki, operation, skip={SOURCE: "x", YEAST: "x"})
    assert problems(wiki, operation).count("leave out 'stale: true'") == 1
    draft(wiki, operation, slug, page(slug, sources=f'["[[{NEW}]]"]'))
    ops.check(wiki, operation.id)


LOST = f"{YEAST}: the live page is a link to another file, and the tool changes no file through a link. A person has to"


def test_a_live_page_that_is_a_link(wiki: Wiki, begun: Operation, tmp_path: Path, judges: Callable[..., None]) -> None:
    judges()
    live, own = wiki.vault.page(YEAST), tmp_path / "own.md"
    updated(wiki, begun, "")
    live.rename(own)
    live.symlink_to(own)
    before = own.read_text()
    found = problems(wiki, begun)
    assert found.count(LOST) == 1
    assert "until then take the draft out with `op drop`, and put the page under 'skip'\n" in f"{found}\n"
    ops.drop(wiki, begun.id, YEAST)
    assert "until then put it under 'skip'" in problems(wiki, begun)
    with pytest.raises(RefusedError, match="is a link to another file"):
        ops.stage(wiki, begun.id, YEAST)
    assert "it is not staged" not in problems(wiki, begun)
    decide(wiki, begun, trace={YEAST: "x"}, skip={SOURCE: "x"})
    assert problems(wiki, begun).count(LOST) == 1
    decide(wiki, begun, skip={YEAST: "x", SOURCE: "x"})
    assert commit(wiki, begun).created == [NEW]
    assert own.read_text() == before


def test_a_link_that_leads_nowhere_has_the_name_of_a_new_page(wiki: Wiki, begun: Operation) -> None:
    wiki.vault.page(NEW).symlink_to("nowhere.md")
    found = problems(wiki, begun)
    assert f"{NEW}: in wiki/ there is a link with this name, and it leads nowhere" in found
    assert "it holds 0" not in found


@pytest.mark.parametrize("change", ["damaged", "link"])
def test_no_draft_is_dropped_that_the_tool_took_out_itself(
    wiki: Wiki, begun: Operation, tmp_path: Path, change: str,
) -> None:
    ops.check(wiki, begun.id)
    copy, live = wiki.vault.staging(begun.id) / f"{YEAST}.md", wiki.vault.page(YEAST)
    assert copy.exists()
    if change == "link":
        live.rename(tmp_path / "own.md")
        live.symlink_to(tmp_path / "own.md")
    else:
        live.write_text(live.read_text().replace("type: ", "type: : "))
    found = problems(wiki, begun)
    assert not copy.exists()
    assert "A person has to repair it; until then put it under 'skip'" in found
    assert "op drop" not in found
    decide(wiki, begun, skip={YEAST: "x", SOURCE: "x"})
    ops.check(wiki, begun.id)


def test_an_answer_that_is_a_link_is_no_matter_of_an_ingest(wiki: Wiki, begun: Operation, tmp_path: Path) -> None:
    live = wiki.vault.page(DERIVED)
    live.rename(tmp_path / "own.md")
    live.symlink_to(tmp_path / "own.md")
    draft(wiki, begun, DERIVED)
    found = problems(wiki, begun)
    assert f"{DERIVED}: this is an answer, and an ingest changes none; take the draft out with `op drop`" in found
    assert "skip" not in found


def test_a_copy_that_is_out_of_date_is_not_the_new_page(wiki: Wiki, begun: Operation) -> None:
    ops.drop(wiki, begun.id, NEW)
    decide(wiki, begun, update={SOURCE: "x"}, skip={YEAST: "x"})
    ops.stage(wiki, begun.id, SOURCE).copy.write_text(page(SOURCE, body="New."))
    wiki.vault.page(SOURCE).write_text(page(SOURCE, body="By hand."))
    found = problems(wiki, begun)
    assert "the live page has changed since it was staged" in found
    assert "exactly one new page for the source, and it holds 0" in found


def test_two_drafts_with_wrong_names_are_one_too_many(wiki: Wiki) -> None:
    operation = ops.begin(wiki, "query", "Rye?", question="Rye?")
    draft(wiki, operation, "derived-a", "x")
    assert "staging must hold" not in problems(wiki, operation)
    draft(wiki, operation, "derived-b", "x")
    found = problems(wiki, operation)
    assert "derived-b.md: not a page name" in found
    assert "staging must hold one new derived page and nothing else" in found


def test_a_page_that_became_a_link_to_nowhere_counts_as_deleted(wiki: Wiki, begun: Operation) -> None:
    updated(wiki, begun, "")
    wiki.vault.page(YEAST).unlink()
    wiki.vault.page(YEAST).symlink_to("nowhere.md")
    found = problems(wiki, begun)
    assert f"{YEAST}: the live page was deleted since it was staged." in found
    assert "another name" not in found


def test_a_new_page_with_the_name_of_a_page_that_is_a_link(wiki: Wiki, begun: Operation, tmp_path: Path) -> None:
    own = tmp_path / "own.md"
    own.write_text(page(NEW))
    wiki.vault.page(NEW).symlink_to(own)
    found = problems(wiki, begun)
    assert f"{NEW}: the live page is a link to another file" in found
    assert "If the draft is a new page, give it another name instead" in found
    assert "it holds 0" not in found
    ops.drop(wiki, begun.id, NEW)
    assert "exactly one new page for the source, and it holds 0" in problems(wiki, begun)
    draft(wiki, begun, "source-kim2026-other")
    decide(wiki, begun, skip={YEAST: "x", SOURCE: "x", NEW: "x"})
    ops.check(wiki, begun.id)


def test_an_answer_with_the_name_of_a_page_that_is_a_link(wiki: Wiki, tmp_path: Path) -> None:
    operation = answer(wiki)
    slug = ANSWER.format(operation.started[:10])
    (tmp_path / "own.md").write_text(page(slug))
    wiki.vault.page(slug).symlink_to(tmp_path / "own.md")
    found = problems(wiki, operation)
    assert "an answer never changes a page; give the new one another name" in found
    assert "skip" not in found
    assert "staging must hold" not in found
    draft(wiki, operation, slug.replace("rye", "bread"), page(slug))
    assert "staging must hold" not in problems(wiki, operation), "the second one is right"


def test_an_older_version_whose_page_is_a_link(
    wiki: Wiki, begun: Operation, tmp_path: Path, judges: Callable[..., None],
) -> None:
    judges()
    commit(wiki, begun)
    source = newer(wiki, sources.load(wiki.vault)[0], RYE.replace("long", "short"))
    operation = ingest.begin(wiki, source.path).operation
    draft(wiki, operation, "source-kim2027-rye")
    decide(wiki, operation, skip={SOURCE: "x", YEAST: "x"})
    old = wiki.vault.page(NEW)
    old.rename(tmp_path / "own.md")
    old.symlink_to(tmp_path / "own.md")
    with pytest.raises(RefusedError, match=r"cannot get its mark: it is a link to another file.*This is no failed"):
        ops.check(wiki, operation.id)
    ops.abandon(wiki, operation.id, "x")
    with pytest.raises(RefusedError, match="the page of the older version, is a link to another file"):
        ingest.begin(wiki, source.path)


def verdict_files(wiki: Wiki, operation: Operation) -> dict[str, Path]:
    folder = wiki.vault.staging(operation.id).parent / "verdicts"
    return {path.name.rsplit("-", 1)[0]: path for path in folder.iterdir()}


def test_a_verdict_file_that_is_milder_than_the_record(
    wiki: Wiki, begun: Operation, judges: Callable[..., None],
) -> None:
    judges()
    ops.check(wiki, begun.id)
    verify.run(wiki, begun.id)
    record = state.load_operation(wiki.vault, begun.id)
    (key,) = (key for key in record.verdicts if key.startswith("coverage-verifier"))
    record.verdicts[key] = "FAIL"
    state.save_operation(wiki.vault, record)
    judges(coverage_verifier={"verdict": "PARTIAL", "findings": [finding("minor", "a new finding")]})
    with pytest.raises(RefusedError, match=r"(?s)coverage-verifier: FAIL\n- critical: the first verdict on these "
                                           r"drafts was FAIL, .* said PARTIAL.*\n- minor: .*a new finding"):
        verify.run(wiki, begun.id)
    written = json.loads(verdict_files(wiki, begun)["coverage-verifier"].read_text())
    assert (written["verdict"], [found["severity"] for found in written["findings"]]) == ("FAIL", ["critical", "minor"])


def test_the_same_verdict_a_second_time_is_no_milder_one(
    wiki: Wiki, begun: Operation, judges: Callable[..., None],
) -> None:
    judges()
    ops.check(wiki, begun.id)
    verify.run(wiki, begun.id)
    for path in verdict_files(wiki, begun).values():
        path.unlink()
    assert [(found.verdict, found.findings) for found in verify.run(wiki, begun.id)] == [("PASS", []), ("CLEAN", [])]


@pytest.mark.parametrize("command", ["begin query", "decline"])
def test_a_question_from_a_closed_input(installed: Wiki, command: str) -> None:
    done = subprocess.run(["sh", "-c", f'"$0" op {command} <&-', installed.vault.launcher], check=False,
                          cwd=installed.vault.root, capture_output=True, text=True)
    assert done.returncode == 2
    assert done.stderr.startswith("llm-wiki: the question comes on standard input"), done.stderr


# smaller things


def test_an_ingest_and_the_pages_of_answers(wiki: Wiki, begun: Operation) -> None:
    with pytest.raises(RefusedError, match=f"{DERIVED}: an ingest changes no derived pages"):
        ops.stage(wiki, begun.id, DERIVED)
    draft(wiki, begun, DERIVED)
    assert f"{DERIVED}: this is an answer, and an ingest changes none; take the draft out with `op drop`" in (
        problems(wiki, begun))


def test_a_source_that_leaves_the_ledger(wiki: Wiki, begun: Operation, judges: Callable[..., None]) -> None:
    judges()
    ops.check(wiki, begun.id)
    verify.run(wiki, begun.id)
    wiki.vault.sources_ledger.write_bytes(sources.dump([]))
    with pytest.raises(RefusedError, match=f"the source {begun.source} is no longer in"):
        ops.commit(wiki, begun.id)
    assert not wiki.vault.page(NEW).exists()


@pytest.mark.parametrize("link", ["index", "log"])
def test_the_index_and_the_log_are_no_facts(wiki: Wiki, link: str) -> None:
    operation = answer(wiki, f"Rye rests. [[{link}]]", sources="[]")
    assert "## Factual grounding cites no page" in problems(wiki, operation)


def test_a_page_answers_the_question_that_was_asked(wiki: Wiki) -> None:
    operation = answer(wiki)
    slug = ANSWER.format(operation.started[:10])
    for question in ("Does rye swim?", "Does rye rest? Yes."):
        draft(wiki, operation, slug, asked(question, page(slug, body=f"Rye rests. [[{SOURCE}]]")))
        assert (f"{slug}: ## Question must hold the question word for word, and nothing else. Write exactly this line "
                "there: Does rye rest?") in problems(wiki, operation)


def test_a_page_of_the_same_name_that_comes_after_the_checks(wiki: Wiki, judges: Callable[..., None]) -> None:
    judges()
    operation = answer(wiki)
    slug = ANSWER.format(operation.started[:10])
    ops.check(wiki, operation.id)
    wiki.vault.page(slug).write_text(page(slug))
    with pytest.raises(RefusedError, match=f"{slug}: this page exists already, and an answer never changes a page"):
        verify.run(wiki, operation.id)
    assert state.load_operation(wiki.vault, operation.id).failed_rounds == 0


@pytest.mark.parametrize("question", [
    "What does [[levain]] do?", "What does ![[loaf]] show?", "What is a [[ for?", f"Is [[wiki/{SOURCE}.md]] right?",
    "## Rye\n\nWhat matters?", "```\nrye(x)\n``", "Compare the sources.\n\n## What matters to me\n\nHow long?",
])
def test_every_question_can_be_filed(
    installed: Wiki, judges: Callable[..., None], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    question: str,
) -> None:
    """`op begin query` says how the question stands on the page, and that line passes the checks."""
    judges()
    installed.vault.page(SOURCE).write_text(page(SOURCE))
    monkeypatch.chdir(installed.vault.root)
    monkeypatch.setattr("sys.stdin", io.StringIO(question))
    assert cli.main(["op", "begin", "query"]) == 0
    told = dict(line.split(": ", 1) for line in capsys.readouterr().out.splitlines())
    slug = told["name the page"].replace("<topic>", "rye")
    line = told["under ## Question, exactly this line"]
    (installed.vault.root / told["staging"] / f"{slug}.md").write_text(
        asked(line, page(slug, body=f"Rests. [[{SOURCE}]]")))
    assert ops.check(installed, told["operation"]) == [slug]


def test_a_fail_whose_text_is_lost_still_counts(
    wiki: Wiki, begun: Operation, judges: Callable[..., None],
) -> None:
    judges(coverage_verifier={"verdict": "FAIL", "findings": [finding("critical")]})
    ops.check(wiki, begun.id)
    with pytest.raises(RefusedError, match="coverage-verifier: FAIL"):
        verify.run(wiki, begun.id)
    (path,) = (wiki.vault.staging(begun.id).parent / "verdicts").glob("coverage-verifier-*")
    path.unlink()
    judges()
    with pytest.raises(RefusedError, match=r"its text is lost.*said PASS, but the stricter verdict counts"):
        verify.run(wiki, begun.id)
    with pytest.raises(RefusedError, match="run `op verify` first"):
        ops.commit(wiki, begun.id)
    path = draft(wiki, begun, NEW, page(NEW, body="Repaired."))
    ops.check(wiki, begun.id)
    assert [verdict.verdict for verdict in verify.run(wiki, begun.id)] == ["PASS", "CLEAN"]


@pytest.mark.parametrize("data", [None, "{", "{}", '{"agent": "coverage-verifier", "verdict": "PASS"}'])
def test_a_verdict_whose_text_is_lost_is_asked_for_again(
    wiki: Wiki, begun: Operation, judges: Callable[..., None], data: str | None,
) -> None:
    judges()
    ops.check(wiki, begun.id)
    verify.run(wiki, begun.id)
    (path,) = (wiki.vault.staging(begun.id).parent / "verdicts").glob("coverage-verifier-*")
    path.unlink()
    if data is not None:
        path.write_text(data)
    judges(coverage_verifier={"verdict": "PARTIAL", "findings": [finding("minor")]}, neutrality_auditor=None)
    assert [verdict.verdict for verdict in verify.run(wiki, begun.id)] == ["PARTIAL", "CLEAN"]
    ops.commit(wiki, begun.id)
