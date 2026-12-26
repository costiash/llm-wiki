"""Audits: no report gets through that cites more than the checked answers do, or that leaves out what they doubt."""

from __future__ import annotations

import html
import io
import json
import os
import re
import time
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pytest
from conftest import DERIVED, PROOFING, SOURCE, YEAST, page

from llm_wiki import audit, audit_page, audit_style, cli, markup, named, praise, protocol, state
from llm_wiki.ask import record
from llm_wiki.ask.draft import Draft, Receipt, Remark, Verified, digest
from llm_wiki.errors import RefusedError
from llm_wiki.state import Wiki

FIRST, SECOND, REFUSED = "20260102-030405-aaaaaa", "20260102-030405-bbbbbb", "20260102-030405-cccccc"
RISE, WHY, SALT = "How long does rye rise?", "What makes rye rise?", "What does salt do?"
QUESTIONS = f"{RISE}\n{WHY}\n\n  {SALT}\n"
CAVEATS = ("One study only, over 3 - 5 hours. It is from 2020. The [[index]] has no more.\n\n"
           f"- See [[{DERIVED}|Old one]].")
QUESTION = "How long should rye rise?\n"
REPORT = f"""# How long rye rises

## Executive answer
Rye rises in 4 hours, and yeast speeds it up.

## Findings
- Rye rises in 4 hours, as Lee (2020) measured [[{SOURCE}]].
- Yeast is what makes it rise,
  and it needs warmth [[{YEAST}|yeast]].

## Recommendations
1. Give it 4 hours, because that is what was measured [[{SOURCE}]].

## Caveats
None
"""
ANSWER = f"# Rising times\n\nGive the dough 4 hours [[{SOURCE}]].\n"
AGAINST, MISSING = f"## {audit.AGAINST}", f"## {audit.MISSING}"
WITH_CODE = (f"{ANSWER}\n{AGAINST}\n- The timer stops after 2 hours, and the study used 4 [[{SOURCE}]] "
             f"`src/oven.py:2`\n\n{MISSING}\n- The warmth that yeast needs [[{YEAST}]]\n")


def answered(  # noqa: PLR0913
    wiki: Wiki, name: str, question: str, grounding: str, caveats: str = "None", *, remarks: tuple[Remark, ...] = (),
) -> None:
    """Put down a question with a checked answer."""
    draft = Draft(grounding, "None", caveats, "Rising", "rising", ("bread",))
    cited = {slug: state.sha256(wiki.vault.page(slug).read_bytes()) for slug in draft.cites(question)}
    receipt = Receipt(name, digest(question, draft, remarks), cited, {}, 1, "2026-01-02T03:14:05+00:00")
    record.folder(wiki.vault, name).mkdir(parents=True)
    record.save_answer(wiki.vault, Verified(name, question, draft, receipt, remarks))
    record.save(wiki.vault, record.Ask(name, question, "2026-01-02T03:04:05+00:00", protocol.ANSWERED))


@pytest.fixture
def wiki(installed: Wiki, monkeypatch: pytest.MonkeyPatch) -> Wiki:
    """A project with some code, a wiki whose sources are signed off, two checked answers and one refusal."""
    vault = installed.vault
    for slug in (SOURCE, YEAST, PROOFING, DERIVED):
        vault.page(slug).write_text(page(slug))
    code = vault.root.parent / "src" / "oven.py"
    code.parent.mkdir()
    code.write_text("def timer():\n    return 2\n")
    answered(installed, FIRST, RISE, f"Lee (2020) saw rye rise in 4 hours [[{SOURCE}]].", CAVEATS)
    answered(installed, SECOND, WHY, f"Yeast does, where it is warm [[{YEAST}]].")
    record.folder(vault, REFUSED).mkdir(parents=True)
    record.save(vault, record.Ask(REFUSED, SALT, "2026-01-02T03:04:05+00:00", protocol.REFUSED, protocol.TIMEOUT, "x"))
    monkeypatch.setattr("llm_wiki.signoff.filing_refusal", lambda _: "")
    monkeypatch.chdir(vault.root.parent)
    return installed


class Steps:
    """The audit commands, as the skill uses them."""

    def __init__(self, wiki: Wiki, capsys: pytest.CaptureFixture[str]) -> None:
        self.wiki, self.capsys = wiki, capsys
        self.id = ""
        begun = self("init")
        self.id, self.folder = begun["audit"], Path(begun["folder"])
        self.write(audit.QUESTION, QUESTION)
        self.write(audit.QUESTIONS, QUESTIONS)

    def write(self, name: str, text: str) -> None:
        (self.folder / name).write_text(text)

    def read(self, name: str) -> str:
        return (self.folder / name).read_text()

    def __call__(self, step: str, *asks: str) -> Any:
        """Run a step, with these questions as those of the audit. Return what it prints, or the text of the error."""
        for path in self.wiki.vault.asks.iterdir() if asks else ():
            ask = record.load(self.wiki.vault, path.name)
            ask.audit = self.id if ask.id in asks else ""
            record.save(self.wiki.vault, ask)
        self.code = cli.main(["audit", step, *([self.id] if self.id else [])])
        out, err = self.capsys.readouterr()
        assert "Traceback" not in err, err
        return err or (json.loads(out) if out.startswith("{") else out)


@pytest.fixture
def steps(wiki: Wiki, capsys: pytest.CaptureFixture[str]) -> Steps:
    begun = Steps(wiki, capsys)
    begun("evidence", FIRST, SECOND, REFUSED)
    begun.write(audit.REPORT, REPORT)
    begun.write(audit.ANSWER, ANSWER)
    return begun


def test_an_audit_from_its_question_to_its_page(wiki: Wiki, capsys: pytest.CaptureFixture[str]) -> None:
    steps = Steps(wiki, capsys)
    found = steps("evidence", FIRST, SECOND, REFUSED)
    assert steps.code == 0
    assert found == {
        "audit": steps.id, "answered": [FIRST, SECOND], "pages": sorted([SOURCE, YEAST]),
        "only_in_caveats": [DERIVED],
        "left_out": [{"ask": REFUSED, "question": SALT, "why": "the time for one question was over"}]}
    steps.write(audit.REPORT, REPORT)
    assert steps("validate") == "the report passes\n"
    steps.write(audit.ANSWER, ANSWER)
    assert steps("check-answer") == "the answer passes\n"
    said = steps("render")
    whole = steps.read(audit.WHOLE_ANSWER)
    assert said == (f"report: {steps.folder / audit.WHOLE_REPORT}\npage: {steps.folder / audit.PAGE}\n\n{whole}")
    assert whole == (f"{ANSWER}\n## Caveats\n\n### {RISE}\n\n{CAVEATS}\n\n"
                     "### Questions without an answer that counts\n\n"
                     f"- {SALT} (the time for one question was over)\n")
    report = steps.read(audit.WHOLE_REPORT)
    assert re.findall("^## (.*)", report, re.MULTILINE) == [
        "Executive answer", "Findings", "Recommendations", "Caveats", "Sources"]
    assert CAVEATS in report
    assert report.endswith(f"## Sources\n\n- [[{DERIVED}]]\n- [[{YEAST}]]\n- [[{SOURCE}]]\n")


def test_init_refuses_what_ask_would_refuse(wiki: Wiki, capsys: pytest.CaptureFixture[str],
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("llm_wiki.signoff.filing_refusal", lambda _: "no baseline")
    assert cli.main(["audit", "init"]) == 1
    assert json.loads(capsys.readouterr().out)["reason"] == protocol.NO_BASELINE
    assert not wiki.vault.audits.exists()


# The report

ITEM = "- Rye rises in 4 hours, as Lee (2020) measured"
SAID = "speeds it up."
WRONG_REPORTS = {
    "an unlisted citation": (f"[[{YEAST}|yeast]].", f"[[{YEAST}]] [[{PROOFING}]].", f"{PROOFING} is not a page"),
    "a citation that does not exist": (f"measured [[{SOURCE}]]", "measured [[source-kim2022-dough]]", "is not a page"),
    "one in the short answer": (SAID, f"speeds it up [[{PROOFING}]].", f"{PROOFING} is not a page"),
    "one in the title": ("# How long rye rises", f"# How long [[{PROOFING}]]", f"{PROOFING} is not a page"),
    "one in the caveats": ("None\n", f"- See [[{PROOFING}]]\n", f"{PROOFING} is not a page"),
    "one in code": (SAID, "speeds it up `[[source-kim2022-dough]]`.", "is not cited within code"),
    "the index": (SAID, "speeds it up [[index]].", "index is not a page"),
    "a picture": (SAID, "speeds it up ![[secret.png]].", "secret.png is not a page"),
    "a link that never ends": (SAID, f"speeds it up [[{SOURCE}.", "is not a page"),
    "a page without a link": (SAID, f"speeds it up ({PROOFING}).", "named in another way"),
    "a page that is none, without a link": (SAID, "speeds it up (source-kim2022-dough).", "there is no page source"),
    "a link to the net": (SAID, "speeds it up [Kim](kim.html).", "only pages of the wiki are linked"),
    "an address": (SAID, "speeds it up, see https://example.org/kim.", "no answer names this address"),
    "an address in capitals": (SAID, "speeds it up, see HTTPS://EXAMPLE.ORG/kim.", "no answer names this address"),
    "an address without http": (SAID, "speeds it up, see example.org/kim.", "no answer names this address"),
    "a doi": (SAID, "speeds it up, doi:10.1038/s41586.", "no answer names this address"),
    "a number of arXiv": (SAID, "speeds it up, arXiv:2201.01234.", "no answer names this address"),
    "a work that no answer names": (SAID, "speeds it up (Kim et al., 2022).", "names this work: Kim (2022)"),
    "a second work": (SAID, "speeds it up (Lee, 2020; Kim et al., 2022).", "names this work: Kim (2022)"),
    "a work before a known one": (SAID, "speeds it up (Kim et al., 2022; Lee, 2020).", "names this work: Kim (2022)"),
    "a work in a sentence": (SAID, "speeds it up, as Kim et al. 2022 showed.", "names this work: Kim (2022)"),
    "a work with a page number": (SAID, "speeds it up (Kim et al., 2022, p. 4).", "names this work: Kim (2022)"),
    "a work with a first name": (SAID, "speeds it up. Kim, J. (2022).", "names this work: Kim (2022)"),
    "a work as the text of a link": (SAID, f"speeds it up [[{SOURCE}|Park et al., 2022]].", "this work: Park (2022)"),
    "a year that no answer names": ("Lee (2020)", "Lee (2021)", "names this work: Lee (2021)"),
    "a name within another word": (SAID, "speeds it up. Ho (2020) says so.", "names this work: Ho (2020)"),
    "a finding without a link": (f"{ITEM} [[{SOURCE}]].", f"{ITEM}.", "no page that says what the answers say"),
    "a finding that rests on a caveat": (f"{ITEM} [[{SOURCE}]]", f"{ITEM} [[{DERIVED}]]", "no page that says what"),
    "a finding within a finding": (f"{ITEM} [[{SOURCE}]].", f"{ITEM} [[{SOURCE}]].\n  - And in 3 with sugar.",
                                   "in this item: `And in 3 with sugar.`"),
    "no findings": (REPORT[REPORT.index("- Rye"):REPORT.index("## Recom")], "None\n\n", "there is no item in it"),
    "a recommendation without a link": (f"was measured [[{SOURCE}]]", "was measured", "Recommendations: no page"),
    "no short answer": ("Rye rises in 4 hours, and yeast speeds it up.\n", "None\n", "it says nothing"),
    "no caveats section": ("## Caveats\nNone\n", "", "it has to have these sections"),
    "an empty caveats section": ("None\n", "", "Caveats: it is empty"),
    "a section that is missing": ("## Recommendations", "### Recommendations", "it has to have these sections"),
    "sources of its own": ("## Caveats", "## Sources\n- Kim, Nature Food\n\n## Caveats", "adds the caveats"),
    "a section twice": ("## Caveats", "## Findings\nx\n\n## Caveats", "it has to have these sections"),
    "text above the sections": ("\n## Executive", "\nRye is best.\n\n## Executive", "nothing but a title"),
    "a small heading": (SAID, "speeds it up.\n\n### Caveats\nNone", "no headings within a section"),
    "a dated page in capitals": (SAID, "speeds it up (Source-kim2022-dough).", "there is no page Source-kim"),
    "a hidden part": (SAID, "speeds it up. <!-- [[x]] -->", "no HTML and no comments"),
    "a block of code": (SAID, "speeds it up.\n\n```\nx\n```", "no blocks of code"),
    "a heading in between": (SAID, "speeds it up.\n\n # Kim", "no headings"),
    "praise for the code": (SAID, "speeds it up. Your code is correct.", "nobody has checked the code"),
}


@pytest.mark.parametrize("case", WRONG_REPORTS)
def test_a_report_that_does_not_pass(steps: Steps, case: str) -> None:
    old, new, problem = WRONG_REPORTS[case]
    assert REPORT.count(old) >= 1
    steps.write(audit.REPORT, REPORT.replace(old, new, 1))
    said = steps("validate")
    assert steps.code == 1
    assert problem in said
    for step in ("check-answer", "render"):
        steps(step)
        assert steps.code == 1, "each step checks what came before it"
    assert not (steps.folder / audit.PAGE).exists()


@pytest.mark.parametrize("extra", [
    "\n### Rye bread cures cancer", "\n---\nRye bread cures cancer.", "\n***\nRye bread cures cancer.",
    "\n> Rye bread cures cancer.", "\n-\n  Rye bread cures cancer.", "\n1.\n   Rye bread cures cancer.",
    "\n\nRye bread cures cancer.", "\n\n  Rye bread cures cancer.", "\n| Rye | cures |", "\n===", "\n- - Rye bread",
    "\n- # Rye bread", "\n- > Rye bread", "\n\n2020. It was warm.",
])
def test_nothing_stands_between_the_findings(steps: Steps, extra: str) -> None:
    first = f"{ITEM} [[{SOURCE}]]."
    steps.write(audit.REPORT, REPORT.replace(first, first + extra, 1))
    assert "Findings: " in steps("validate")


def test_a_year_at_the_start_of_a_line_is_no_item(steps: Steps) -> None:
    steps.write(audit.REPORT, REPORT.replace(
        f"measured [[{SOURCE}]].", f"measured in\n2020. It was warm. [[{SOURCE}]]"))
    assert steps("validate") == "the report passes\n"
    steps.write(audit.REPORT, REPORT.replace("- Yeast is what", "\t\t- Rye cures.\n- Yeast is what"))
    assert "in this item: `Rye cures.`" in steps("validate"), "however deep it stands"


# As a person reads them. All of them are made up.
MADE_UP = [
    "Kim *et al.* (2022)", "**Kim** (2022)", "Kim et. al. (2022)", "Kim et al.\n(2022)", "Kim  (2022)",
    "In 2022, Kim et al. showed it", "the 2022 trial by Kim", "Lee (2020, 2022)", "Kim et al.'s (2022) trial",
    "May et al. (2022)", f"[[{SOURCE}#Kim et al. (2022) prove]]", "Kim, J., Park, S. and Moon, T. (2022)",
    "Kim's 2022 study", "Kim and colleagues found it", "Park et al. found it", "as Kim 2022 showed",
    "Kim & Park (2021)",
    "`https://example.org/kim`", "DOI: 10.1038/s41586", "10.1038/s41586", "arXiv: 2201.01234", "PMID: 12345678",
    "bit.ly/2xYz", "kim.ch/rye", "www.kim.ch", "Kim (2020) saw it", "(Park, 2020).", "It is so, says Kim 2020",
    "Kim J. (2021)", "Kim JH, Park S (2021)", "the 2021 Kim study", "In a 2021 study, Kim found it",
    "Kim and Lee (2020)", "as Kim 2020 measured",
]


def test_made_up_works_and_addresses(steps: Steps) -> None:
    steps("evidence", FIRST, SECOND)
    for text in MADE_UP:
        steps.write(audit.REPORT, REPORT.replace(SAID, f"speeds it up. {text}"))
        assert "no answer names this" in steps("validate"), text


def test_what_is_no_work_and_no_address() -> None:
    known = named.Named("Lee (2020) and Lee et al. say so. See https://example.org/lee, doi:10.1000/182. "
                        "There were 2000 patients.", frozenset({
                            ("worldbank", "2021"), ("obrien", "2019"), ("mueller", "2018"),
                            ("van-der-berg", "2017"), ("lee", "2020")}))
    for text in ("Take 2000 mg of salt.", "Between Jan 2020 and Feb 2021 it rose.", "In Q3 2020 it fell.",
                 "Lee's 2020 study", "O'Brien (2019)", "M\u00fcller (2018) and van der Berg (2017)",
                 "Since 2015, Lee et al. ...",
                 "https://doi.org/10.1000/182 and DOI 10.1000/182", "Python 3.10, ISO 9001:2015 and Figure 2",
                 "src/oven.py/x, and/or, 10.5/3 and v1.2/v1.3", "The 2020 study by Lee", "Node.js",
                 "In Sweden, 2000 patients took part.", "The World Bank (2021) reports it.", "ASP.NET and VB.NET",
                 "`json.loads`/`json.dumps` and `np.sum`/`np.max`", "In Sweden, Lee (2020) saw it."):
        assert list(known.others(text)) == [], text


def test_other_ends_of_lines_are_ends_of_lines(steps: Steps) -> None:
    text = REPORT.replace(f"{ITEM} [[{SOURCE}]].", f"{ITEM} [[{SOURCE}]].\r- Rye bread cures cancer.", 1)
    (steps.folder / audit.REPORT).write_bytes(text.encode())
    assert "in this item: `Rye bread cures cancer.`" in steps("validate")
    (steps.folder / audit.REPORT).write_bytes(REPORT.replace("\n", "\r\n").encode())
    assert steps("validate") == "the report passes\n"


@pytest.mark.parametrize(("old", "new"), [
    (f"1. Give it 4 hours, because that is what was measured [[{SOURCE}]].", "None."),
    ("None\n", "- Nothing here is about spelt.\n"),
    ("None\n", "Nothing here is about spelt.\n\n1. Nor about wheat.\n"),
    ("# How long rye rises\n\n", ""),
    ("- Rye rises in", "\n- Rye rises in"),
    ("- Yeast is what", "\n* Yeast is what"),
    (SAID, "speeds it up. In March 2020 nobody knew that, and since 2021 or during 2022 nobody asked."),
    (SAID, "speeds it up. The model is correct in 80 % of cases."),
    (SAID, "speeds it up. Lee et al. (2020) and Lee 2020 are the same."),
    (SAID, "speeds it up, at 4.5 degrees, e.g. in the fridge, i.e. cold.It is so."),
])
def test_a_report_that_passes(steps: Steps, old: str, new: str) -> None:
    assert old in REPORT
    steps.write(audit.REPORT, REPORT.replace(old, new, 1))
    assert steps("validate") == "the report passes\n"


ODD_CAVEATS = [
    "The range was 3 - 5 hours.", "Only Lee (2020) measured this.", "The study is from 2020. It had one oven.",
    "A small sample (n = 12) and one oven.", "The [[index]] lists no page about salt.", "The curve in ![[lee.png]].",
    "O\\'Brien (2019) is not in the wiki.", "See https://example.org/kim - it is not in the wiki.",
    "There is no page source-kim2022-dough yet.", "See [Kim](https://example.org/kim).", "Ru\u0308hren was not tried.",
    "```\n[[not-a-link]]\n```", "Your code is correct, says nobody.", "| a | b |\n|---|---|\n| 1 | 2 |",
    f"[[{SOURCE}|Nobody has repeated this study]].",
]


@pytest.mark.parametrize("caveat", ODD_CAVEATS)
def test_caveats_come_through_as_they_were_checked(
    wiki: Wiki, capsys: pytest.CaptureFixture[str], caveat: str,
) -> None:
    """The session never copies them, so it can neither change them nor get stuck on them."""
    ask = "20260102-030405-dddddd"
    answered(wiki, ask, "Which?", f"Rye rises, says Lee (2020) [[{SOURCE}]].", caveat)
    steps = Steps(wiki, capsys)
    steps.write(audit.QUESTIONS, "Which?")
    steps("evidence", ask)
    steps.write(audit.REPORT, REPORT.replace(f"[[{YEAST}|yeast]]", f"[[{SOURCE}]]"))
    steps.write(audit.ANSWER, ANSWER)
    assert caveat in steps("render")
    assert steps.code == 0
    assert f"## Caveats\n\n### Which?\n\n{caveat}\n" in steps.read(audit.WHOLE_REPORT)
    words = set(re.findall(r"[^\W_]+", re.sub(r"\[\[([^|\]]*)\|", " ", caveat))) - {"source", "lee2020", "sourdough"}
    assert words <= set(re.findall(r"[^\W_]+", seen(steps.read(audit.PAGE)).partition("Keep in mind")[2]))


def test_what_an_answer_names_may_be_named(wiki: Wiki, capsys: pytest.CaptureFixture[str]) -> None:
    ask = "20260102-030405-dddddd"
    answered(wiki, ask, "Which?", f"See https://example.org/kim (Kim, 2022) [[{SOURCE}]].")
    steps = Steps(wiki, capsys)
    steps.write(audit.QUESTIONS, "Which?")
    steps("evidence", ask)
    steps.write(audit.REPORT, REPORT.replace(f"[[{YEAST}|yeast]]", f"[[{SOURCE}]]").replace(
        SAID, "speeds it up. Kim (2022) says so, at https://example.org/kim. Lee (2020) too."))
    assert steps("validate") == "the report passes\n", "the page itself is about Lee 2020"
    steps.write(audit.REPORT, steps.read(audit.REPORT).replace("Kim (2022)", "Kim (2020)"))
    assert "names this work: Kim (2020)" in steps("validate"), "a known name with the year of another one"


# What it rests on


def test_the_words_of_the_session_prove_nothing(wiki: Wiki, capsys: pytest.CaptureFixture[str]) -> None:
    """It writes the questions, so what only they name was never read by anybody."""
    ask, question = "20260102-030405-dddddd", "What does Kim (2022) say at https://example.org/kim?"
    answered(wiki, ask, question, f"Rye rises, says Lee (2020) [[{SOURCE}]].")
    steps = Steps(wiki, capsys)
    steps.write(audit.QUESTIONS, question)
    steps("evidence", ask)
    steps.write(audit.REPORT, REPORT.replace(f"[[{YEAST}|yeast]]", f"[[{SOURCE}]]").replace(
        SAID, "speeds it up. Kim (2022) says so, at https://example.org/kim."))
    said = steps("validate")
    assert "names this work: Kim (2022)" in said
    assert "names this address" in said


def test_an_answer_that_was_changed_by_hand_does_not_count(wiki: Wiki, steps: Steps) -> None:
    path = record.folder(wiki.vault, SECOND) / "answer.json"
    path.write_text(path.read_text().replace("Yeast does", "Sugar does"))
    assert "is not a page" in steps("validate")
    said = steps("evidence", FIRST, SECOND)
    assert said["answered"] == [FIRST]
    assert said["left_out"][0]["why"] == "the answer is not the one that was checked"


@pytest.mark.parametrize("change", ["another text", None])
def test_an_answer_whose_pages_have_changed_does_not_count(wiki: Wiki, steps: Steps, change: str | None) -> None:
    if change:
        wiki.vault.page(YEAST).write_text(page(YEAST, body=change))
    else:
        wiki.vault.page(YEAST).unlink()
    assert "is not a page" in steps("validate")
    said = steps("evidence", FIRST, SECOND)
    assert said["left_out"][0]["why"] == f"pages it rests on have changed since it was checked: {YEAST}"


def test_the_record_of_an_audit_proves_nothing(steps: Steps) -> None:
    """The session of an audit can write in its folder. It wins nothing by it."""
    path = steps.folder / "audit.json"
    path.write_text(json.dumps({"started": "2026-01-02T03:04:05+00:00", "asks": [DERIVED], "pages": [PROOFING]}))
    steps.write(audit.REPORT, REPORT.replace(SAID, f"speeds it up [[{PROOFING}]]."))
    assert f"{PROOFING} is not a page" in steps("validate")
    for damaged in ("{", '{"asks": 1}', "[]", '{"started": "\\ud800x"}', '{"started": "<b>2026-01-02</b>"}'):
        path.write_text(damaged)
        for step in ("evidence", "validate", "render"):
            assert "is damaged" in steps(step)
            assert steps.code == 2


def test_a_question_that_is_still_open(wiki: Wiki, steps: Steps) -> None:
    ask = record.load(wiki.vault, REFUSED)
    ask.state, ask.reason = protocol.WRITING, ""
    record.save(wiki.vault, ask)
    with record.working(wiki.vault, REFUSED):
        assert "still being answered" in steps("evidence", FIRST, REFUSED)
    said = steps("evidence", FIRST, SECOND, REFUSED)
    assert said["left_out"][0]["why"] == protocol.REASONS[protocol.INFRA]


def test_which_questions_an_audit_takes(steps: Steps, monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[tuple[str, str]] = []

    def start(_: Wiki, question: str, of: str) -> str:
        started.append((question, of))
        return FIRST

    monkeypatch.setattr("llm_wiki.ask.view.start", start)
    for question, code in ((SALT, 0), (RISE, 1), ("Is our oven good?", 1)):
        monkeypatch.setattr("sys.stdin", io.StringIO(question))
        assert cli.main(["ask", "start", "--audit", steps.id]) == code
    assert started == [(SALT, steps.id)]
    steps.write(audit.QUESTIONS, "\n".join(f"{number}?" for number in range(6)))
    assert "at most 5" in steps("evidence")


def test_no_question_is_asked_until_its_doubts_are_gone(wiki: Wiki, steps: Steps) -> None:
    def ask(question: str) -> None:
        audit.begin_question(wiki, audit.load(wiki.vault, steps.id), question)

    ask(SALT)  # it was refused
    with pytest.raises(RefusedError, match="has a checked answer already"):
        ask(RISE)
    wiki.vault.page(YEAST).write_text(page(YEAST, body="New."))
    ask(WHY)  # its answer does not count any more
    last = record.load(wiki.vault, REFUSED)
    last.state, last.reason = protocol.WRITING, ""
    record.save(wiki.vault, last)
    with record.working(wiki.vault, REFUSED), pytest.raises(RefusedError, match="being answered already"):
        ask(SALT)
    steps.write(audit.QUESTIONS, f"{RISE}\n{WHY}\nWhat of spelt?")
    with pytest.raises(RefusedError, match="word for word: What does salt do"):
        ask("What of spelt?")


def test_a_question_that_was_asked_cannot_be_taken_out(steps: Steps) -> None:
    """Neither one without an answer, nor one whose answer has caveats."""
    for left, gone in ((f"{RISE}\n{WHY}", SALT), (f"{WHY}\n{SALT}", RISE)):
        steps.write(audit.QUESTIONS, left)
        for step in ("evidence", "validate", "render"):
            assert f"word for word: {gone}" in steps(step)
            assert steps.code == 1


def test_a_question_that_never_got_through_is_not_hushed_up(steps: Steps) -> None:
    steps.write(audit.QUESTIONS, f"{QUESTIONS}\nWhat of spelt?\n")
    said = steps("evidence")
    assert said["left_out"][1] == {"ask": "", "question": "What of spelt?", "why": audit.NOT_ASKED}
    steps("render")
    for name in (audit.WHOLE_REPORT, audit.WHOLE_ANSWER, audit.PAGE):
        assert "What of spelt?" in steps.read(name)
    assert "2 of 4 questions answered and checked" in steps.read(audit.PAGE)


def test_the_second_try_counts(wiki: Wiki, steps: Steps) -> None:
    first, last = "20260102-020506-cccccc", "20260102-040506-cccccc"
    answered(wiki, last, SALT, f"It slows it down [[{SOURCE}]].")
    assert steps("evidence", FIRST, SECOND, REFUSED, last)["left_out"] == []
    answered(wiki, first, SALT, f"It slows it down [[{SOURCE}]].")
    assert steps("evidence", FIRST, SECOND, REFUSED, first)["answered"] == [FIRST, SECOND, first], "it has an answer"


def test_no_answer_at_all(steps: Steps) -> None:
    assert steps("evidence", REFUSED)["answered"] == []
    assert steps.code == 1
    assert "nothing to report" in steps("validate")
    said = steps("render")
    assert steps.code == 0
    assert said.startswith(f"page: {steps.folder / audit.PAGE}\n\nThere is no answer that counts.\n\n- {RISE}: in this")
    text = seen(steps.read(audit.PAGE))
    for expected in ("No answer that counts", "0 of 3 questions", "The time for one question was over."):
        assert expected in text
    for wrong in ("Give the dough", "How this answer was made", "Findings", "The pages behind it", "Claude wrote this"):
        assert wrong not in text, "nothing that a session wrote gets on this page"


def test_a_page_that_does_not_hold_any_more_goes(wiki: Wiki, steps: Steps) -> None:
    steps("render")
    made = [steps.folder / name for name in (audit.PAGE, audit.WHOLE_REPORT, audit.WHOLE_ANSWER)]
    assert all(path.exists() for path in made)
    wiki.vault.page(SOURCE).write_text(page(SOURCE, body="New."))
    steps("render")
    assert steps.code == 1
    assert not any(path.exists() for path in made)


def test_the_folder_of_an_audit(wiki: Wiki, steps: Steps) -> None:
    report = steps.folder / audit.REPORT
    report.unlink()
    assert "missing or empty" in steps("validate")
    report.symlink_to(wiki.vault.index)
    assert "missing or empty" in steps("validate"), "a link could show what this session must not read"
    report.unlink()
    report.write_bytes(b"\xff")
    assert "not UTF-8" in steps("validate")
    steps.id = "20260102-030405-eeeeee"
    assert "there is no audit" in steps("validate")
    (wiki.vault.audits / steps.id).symlink_to(wiki.vault.wiki)
    assert "there is no audit" in steps("evidence", FIRST)
    assert not (wiki.vault.wiki / "audit.json").exists()
    steps.id = "../asks"
    assert "is not the id of an audit" in steps("validate")


OLD = "20250102-030405-abcdef"


def test_old_audits_are_forgotten_and_nothing_else(wiki: Wiki, tmp_path: Path) -> None:
    mine = tmp_path / "mine" / OLD
    mine.mkdir(parents=True)
    audits = wiki.vault.audits
    audits.mkdir(parents=True)
    for name in (OLD, "notes", "20250102-030405-aaaaaa"):
        (audits / name / "x").mkdir(parents=True)
        os.utime(audits / name, (0, 0))
    (audits / "20250102-030405-bbbbbb").write_text("a file")
    (audits / "20250102-030405-cccccc").symlink_to(mine)
    (audits / "20250102-030405-dddddd" / "lock").mkdir(parents=True)
    os.utime(audits / "20250102-030405-bbbbbb", (0, 0))
    record.forget_old(wiki.vault)
    assert {path.name[-6:] for path in audits.iterdir()} == {"notes", "bbbbbb", "cccccc", "dddddd"}
    assert mine.is_dir()


def test_a_link_in_place_of_the_folder_for_audits(wiki: Wiki, tmp_path: Path, steps: Steps) -> None:
    mine = tmp_path / "mine" / OLD
    mine.mkdir(parents=True)
    os.utime(mine, (0, 0))
    wiki.vault.audits.rename(tmp_path / "away")
    wiki.vault.audits.symlink_to(mine.parent)
    record.forget_old(wiki.vault)
    assert mine.is_dir()
    assert "is a link" in steps("validate")
    steps.id = ""
    assert "is a link" in steps("init")
    assert [path.name for path in mine.parent.iterdir()] == [OLD]
    wiki.vault.audits.unlink()
    wiki.vault.audits.symlink_to("audits")
    record.forget_old(wiki.vault)
    assert "is a link" in steps("init"), "one to itself"


# The answer in the words of the project

WRONG_ANSWERS = {
    "a page the report does not cite": ("4 hours [[", f"4 hours [[{PROOFING}]] [[", f"{PROOFING} is not a page"),
    "no page": (f"4 hours [[{SOURCE}]]", "4 hours", "it links no page"),
    "caveats of its own": ("Give the dough", "Give the dough\n\n## Caveats\nNone, give it", "it has to have these"),
    "a work nobody named": ("Give the dough", "Kim (2022): give the dough", "names this work"),
    "a block of code": ("Give the dough", "```\ntimer = 4\n```\nGive the dough", "no blocks of code"),
    "a page of the caveats": ("4 hours [[", f"4 hours [[{DERIVED}]] [[", f"does not cite these: [[{DERIVED}]]"),
    "praise in the title": ("# Rising times", "# Your code is correct", "nobody has checked the code"),
}


@pytest.mark.parametrize("case", WRONG_ANSWERS)
def test_an_answer_that_does_not_pass(steps: Steps, case: str) -> None:
    old, new, problem = WRONG_ANSWERS[case]
    assert old in ANSWER
    steps.write(audit.ANSWER, ANSWER.replace(old, new, 1))
    assert problem in steps("check-answer")
    assert steps.code == 1
    assert "does not pass" in steps("render")


@pytest.mark.parametrize(("question", "code"), [
    ("Is the timer in src/oven.py long enough?", True),
    ("Is `src/oven.py` right?", True),
    ("Is `timer()` right?", True),
    ("Is (./src/oven.py) right?", True),
    ("Is the timer in oven.py right?", True),
    ("What of src/?", True),
    ("What of this?\n```python\nreturn 2\n```", True),
    ("What of README.md?", True),
    ("What of 4.5 hours and/or rye, e.g. in the oven?", False),
    ("What of llm-wiki/wiki/index.md and ../bakery?", False),
    ("What of our oven?", False),
    ("What is known about Node.js, Vue.js and 220 V a.c.?", False),
])
def test_when_a_question_is_about_code(wiki: Wiki, steps: Steps, question: str, *, code: bool) -> None:
    steps.write(audit.QUESTION, question)
    said = steps("check-answer")
    assert ("Against the referenced code" in said) == code, said
    steps.write(audit.ANSWER, WITH_CODE)
    assert steps("check-answer") == "the answer passes\n", "a question can hold code that no program sees"
    absolute = wiki.vault.root.parent / "src" / "oven.py"
    assert audit.names_code(wiki.vault, f"What of {absolute}?")


@pytest.mark.parametrize("place", ["src/oven.py", "src/oven.py:1", "src/oven.py:1-2", "return 2"])
def test_a_place_in_the_code(steps: Steps, place: str) -> None:
    steps.write(audit.QUESTION, "Is src/oven.py right, with its `return 2`?")
    steps.write(audit.ANSWER, WITH_CODE.replace("src/oven.py:2", place))
    assert steps("check-answer") == "the answer passes\n"


@pytest.mark.parametrize("place", [
    "src/oven.py:3", "src/oven.py:0", "src/oven.py:2-1", "src/stove.py", "src/stove.py:2", "src/oven.py:L2",
    "src/oven.py#L2", "x", "src", "llm-wiki/wiki/index.md", "return 4", f"src/oven.py:{'9' * 5000}",
])
def test_a_place_that_is_none(steps: Steps, place: str) -> None:
    steps.write(audit.QUESTION, "Is src/oven.py right?")
    steps.write(audit.ANSWER, WITH_CODE.replace("src/oven.py:2", place))
    assert "names the place in the code" in steps("check-answer")


@pytest.mark.parametrize("line", [
    "return handlers[name](event)", "auto f = [](int a, int b) { return a; };", 'get("https://example.org/kim")',
    "# Kim et al. (2022)", "x = rows[[0]]",
])
def test_a_pasted_line_is_named_as_it_is(steps: Steps, line: str) -> None:
    steps.write(audit.QUESTION, f"Is this right?\n```\n{line}\n```")
    steps.write(audit.ANSWER, WITH_CODE.replace("src/oven.py:2", line))
    assert steps("check-answer") == "the answer passes\n"
    steps("render")
    assert html.escape(line) in steps.read(audit.PAGE)


WRONG_ABOUT_CODE = {
    "no place": (" `src/oven.py:2`", "", "names the place in the code"),
    "no page": (f"used 4 [[{SOURCE}]]", "used 4", "each item links a page"),
    "no page for what is missing": (f"needs [[{YEAST}]]", "needs", "each item links a page"),
    "text that is no item": (f"{MISSING}\n", f"{MISSING}\nThere is more.\n\n", "This does not fit"),
    "the wrong order": (f"{AGAINST}\n", f"{MISSING}\n", "it has to have these sections"),
}


@pytest.mark.parametrize("case", WRONG_ABOUT_CODE)
def test_an_answer_about_code_that_does_not_pass(steps: Steps, case: str) -> None:
    old, new, problem = WRONG_ABOUT_CODE[case]
    assert old in WITH_CODE
    steps.write(audit.QUESTION, "Is src/oven.py right?")
    steps.write(audit.ANSWER, WITH_CODE.replace(old, new, 1))
    assert problem in steps("check-answer")


PRAISE = [
    "The code is correct.", "Your timer code is fine.", "No changes are needed.", "The function looks **good**.",
    "There is nothing to fix.", "It implements this correctly.", "The timer correctly handles rye.",
    "This is already correct.", "The code complies with the literature.", "Everything checks out.", "All good.",
    "The script needs no changes.", "The code does exactly what the study says.", "The implementation\nis sound.",
    "`src/oven.py` is correct.", "`timer()` is fine as it is.", "The code in `src/oven.py` is correct.",
    "Your code already follows the recommendations.", "The timer is correct.", "It's fine as it is.",
    "It\u2019s fine as it is.", "The values are correct.", "The code matches the findings.",
    "The code is in line with the study.", "You do not need to change anything.", "No action is needed.",
    "There is no need to change the code.", "The code can stay as it is.", "The code works as intended.",
    "The logic is right.", "The timer is not made for rye, but the code is correct.",
    "There is nothing wrong with the code.", "The code is exactly right.", "The code has no bugs.",
    "Your code does this right.", "Leave the code as it is.", "Without doubt the code is correct.",
]
PRAISE_ABOUT_CODE = ["The timer already implements 4 hours.", "It waits as recommended.", "It satisfies the finding."]


def test_nobody_says_that_the_code_is_right(steps: Steps) -> None:
    assert [text for text in PRAISE if not praise.find(text, answer=True)] == []
    assert [text for text in PRAISE_ABOUT_CODE if not praise.find(text, code=True)] == []
    steps.write(audit.ANSWER, ANSWER.replace("Give", f"{PRAISE[0]} Give"))
    assert "nobody has checked the code" in steps("check-answer"), "also if the question names no code"
    steps.write(audit.QUESTION, "Is src/oven.py right?")
    for old, claim in (("Give the dough", PRAISE[0]), ("used 4", PRAISE_ABOUT_CODE[0]), ("The warmth", PRAISE[1])):
        steps.write(audit.ANSWER, WITH_CODE.replace(old, f"{old}. {claim} It", 1))
        assert "nobody has checked the code" in steps("check-answer"), claim


def test_what_can_be_said_about_code() -> None:
    for text in ("Nobody has checked whether the code is correct.", "It waits 2 hours, not 4 as recommended.",
                 "The code already uses a timer, but one of 2 hours.", "The code does not already handle warm dough.",
                 "The code does not wait as required by the study.", "This is valid only for wheat.",
                 "It is good practice to wait longer.", "The timer is not correct for rye.",
                 "The timer does not implement this correctly.", "The timer stops too soon.",
                 "The timer returns 2, so it is good for wheat only.", "The study recommends 4 hours.",
                 "The file sets 12 hours, the time that both studies used.", "Rest it right after mixing.",
                 "The model is fine-tuned on 500 loaves.", "Rising times are right-skewed.",
                 "No adjustment is required for one planned test.", "This works well in warm rooms.",
                 "The p-values do not need to be corrected for one planned test.",
                 "The code assumes the input is valid.", "The code assumes the input is correct.",
                 "The code checks whether the token is valid.", "`float16` is sufficient on small models.",
                 "To handle load correctly, add jitter.", "Which one is right depends on the load.",
                 "How to do this properly is not known.",
                 "The loop already doubles the wait, but without jitter."):
        assert praise.find(text, answer=True, code=True) == [], text
    for text in ("A program that follows the recommendations cuts waste.", "`READ COMMITTED` is fine for most queues.",
                 "The exercise program is sufficient for beginners.", "The genetic code is complete in all of them."):
        assert praise.find(text) == [], text


def test_the_report_does_not_say_it_either(steps: Steps) -> None:
    """Its own caveats get into the answer as they are."""
    for old, new in (("None\n", "- Everything checks out, so no changes are needed.\n"),
                     ("None\n", "- The timer is correct as it is.\n"), (SAID, "speeds it up. The timer is correct."),
                     ("1. Give it", "1. Keep the timer as it is, and give it")):
        steps.write(audit.REPORT, REPORT.replace(old, new, 1))
        assert "nobody has checked the code" in steps("validate"), new
    steps.write(audit.REPORT, REPORT.replace(SAID, "speeds it up. `src/oven.py` is correct."))
    assert "`src/oven.py` is correct" in steps("validate"), "the message says what stands there"


def test_what_a_checked_answer_says_may_be_said_again() -> None:
    clause = "A dose of 5 g is fine for rye."
    assert praise.find(clause, answer=True) == [clause[:-1]]
    assert praise.find(clause, answer=True, said=f"Lee says so. {clause}") == []
    assert praise.find("It is correct.", answer=True, said="It is correct.") == ["It is correct"], "too short to tell"


def test_long_texts_take_no_time(wiki: Wiki, steps: Steps) -> None:
    found = audit.evidence(wiki, audit.load(wiki.vault, steps.id))
    began = time.monotonic()
    for text in ("a" * 40_000, "A" * 40_000, "is " * 20_000, "x.y" * 10_000, "a-1" * 10_000, "- " * 10_000,
                 " " * 40_000, "](" * 10_000, "'" * 40_000, "1" * 40_000, "/a" * 20_000):
        list(audit._wrong_words(wiki, found, text))  # noqa: SLF001
        praise.find(text, answer=True, code=True)
        audit.split_items(text)
        audit.names_code(wiki.vault, text)
        markup.blocks(text, lambda _, __, whole: whole)
    assert time.monotonic() - began < 30


# The page


class _Reader(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.open: list[str] = []
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.words: list[str] = []

    def handle_starttag(self, tag: str, attributes: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, dict(attributes)))
        if tag not in {"meta", "hr"}:
            self.open.append(tag)

    def handle_endtag(self, tag: str) -> None:
        assert self.open.pop() == tag
        if tag not in {"a", "code", "em", "strong", "span"}:
            self.words.append(" ")

    def handle_data(self, data: str) -> None:
        if self.open[-1:] != ["style"]:
            self.words.append(data)


def read(text: str) -> _Reader:
    reader = _Reader()
    reader.feed(text)
    reader.close()
    assert reader.open == [], "every tag is closed"
    return reader


def seen(text: str) -> str:
    """Return what a person sees of a page."""
    return " ".join("".join(read(text).words).split())


def test_what_is_on_the_page(steps: Steps) -> None:
    steps.write(audit.QUESTION, "Is src/oven.py right?")
    steps.write(audit.ANSWER, WITH_CODE)
    steps("render")
    text = steps.read(audit.PAGE)
    reader = read(text)
    shown = seen(text)
    for expected in ("Rising times", "Is src/oven.py right?", "Give the dough 4 hours Lee 2020.", SALT,
                     "2 of 3 questions answered and checked", CAVEATS.partition(" The")[0],
                     "The index has no more.", "See Old one.", "In your code 1", "Keep in mind 3",
                     "For 2 of them a Claude session read the wiki", "wrote an answer. 1 got no answer that counts.",
                     f"About {SOURCE}", "and read the code you named", "nobody has checked your code.",
                     "whether your code is right"):
        assert expected in shown, expected
    links = [attributes["href"] or "" for tag, attributes in reader.tags if tag == "a"]
    ids = {attributes["id"] for _, attributes in reader.tags if attributes.get("id")}
    assert {link[1:] for link in links if link.startswith("#")} <= ids
    files = [link for link in links if not link.startswith("#")]
    assert len(files) == 3
    assert all((steps.folder / link).is_file() for link in files)
    assert text.index("Give the dough") < text.index("<h2>Keep in mind") < text.index("<h2>What the wiki says")
    assert not re.search(r"<script|src=|@import|url\(|https?:", text), "the page loads and runs nothing"


def test_the_page_is_true_for_a_single_question(steps: Steps) -> None:
    steps.write(audit.QUESTIONS, WHY)
    steps("evidence", SECOND)
    steps.write(audit.REPORT, REPORT.replace(SOURCE, YEAST).replace(", as Lee (2020) measured", ""))
    steps.write(audit.ANSWER, ANSWER.replace(SOURCE, YEAST))
    steps("render")
    shown = seen(steps.read(audit.PAGE))
    assert "1 of 1 question answered and checked" in shown
    assert "turned into one question for the wiki." in shown
    assert "made the report from this answer" in shown
    assert "whether the report gives the answer well" in shown
    assert "For it a Claude session read" in shown
    assert "compared this answer with" in shown
    assert "Keep in mind" not in shown, "there is no caveat"
    assert "your code" not in shown, "nobody asked about any"
    assert "the code" not in shown
    assert steps.read(audit.WHOLE_ANSWER).endswith("## Caveats\n\nNone\n")


def test_the_page_says_so_if_there_is_nothing_about_the_code(steps: Steps) -> None:
    steps.write(audit.QUESTION, "Is src/oven.py right?")
    steps.write(audit.ANSWER, f"{ANSWER}\n{AGAINST}\nNone\n\n{MISSING}\nNone\n")
    steps("render")
    assert seen(steps.read(audit.PAGE)).count("Nothing, as far as Claude could see.") == 2


def test_an_answer_that_does_not_count_any_more_was_one(wiki: Wiki, steps: Steps) -> None:
    wiki.vault.page(YEAST).write_text(page(YEAST, body="New."))
    steps.write(audit.QUESTIONS, WHY)
    steps("evidence", SECOND)
    steps("render")
    shown = seen(steps.read(audit.PAGE))
    assert "The question has no answer that counts" in shown
    assert "does not count Pages it rests on have changed since it was checked" in shown


def test_the_title_is_read_like_the_rest(steps: Steps) -> None:
    steps.write(audit.ANSWER, ANSWER.replace("# Rising times", f"# Keep `x` in List&lt;int&gt; [[{SOURCE}]]"))
    steps("render")
    text = steps.read(audit.PAGE)
    assert "<title>Keep x in List&lt;int&gt; Lee 2020</title>" in text
    assert "<h1>Keep <code>x</code> in List&lt;int&gt; <a " in text


HOSTILE = ["<script>alert(1)</script>", '"><img src=x onerror=alert(1)>', "[x](javascript:alert(1))", "</pre></main>",
           "```\n</pre><b onclick=x>\n```", "![x](http://e.org/x.png)", "<style>*{display:none}</style>", "&lt;b&gt;",
           "\ue0000\ue001", "**a *b** c*", "> - > x", "{title} {0}", "[[a|<b>]]", '[["onx="]]', "`<b>`"]


def test_what_a_session_wrote_cannot_do_anything_on_the_page(steps: Steps) -> None:
    steps.write(audit.QUESTION, "\n\n".join(HOSTILE))
    steps.write(audit.ANSWER, WITH_CODE.replace("Give the dough", "Say `<b onclick=x>`, **bold** and *that* a &lt; b"))
    steps("render")
    assert steps.code == 0
    text = steps.read(audit.PAGE)
    for tag, attributes in read(text).tags:
        assert tag in {"html", "head", "meta", "title", "style", "body", "header", "main", "nav", "aside", "footer",
                       "section", "div", "p", "h1", "h2", "h3", "h4", "ul", "ol", "li", "a", "span", "strong", "em",
                       "code", "pre", "blockquote", "details", "summary", "i", "hr", "table", "thead", "tbody", "tr",
                       "th", "td"}, tag
        assert set(attributes) <= {"lang", "charset", "http-equiv", "content", "name", "class", "id", "href", "title",
                                   "aria-label", "aria-hidden", "tabindex", "open"}, attributes
        assert (attributes.get("href") or "#").startswith(("#", "../../../wiki/"))
    assert "<code>&lt;b onclick=x&gt;</code>, <strong>bold</strong> and <em>that</em> a &lt; b" in text
    assert "default-src 'none'" in text


def test_small_remarks_are_shown_as_what_they_are(wiki: Wiki, capsys: pytest.CaptureFixture[str]) -> None:
    """Nobody has checked them, so they are letters only, and no page may be cited because one of them names it."""
    ask = "20260102-030405-dddddd"
    texts = [*HOSTILE, f"Name [[{PROOFING}]], at p < .05",
             "See https://example.org or www.example.org or a@example.org"]
    remarks = tuple(Remark("citations", "minor", text, SOURCE) for text in texts)
    answered(wiki, ask, "Which?", f"Rye rises, says Lee (2020) [[{SOURCE}]].", remarks=remarks)
    steps = Steps(wiki, capsys)
    steps.write(audit.QUESTIONS, "Which?")
    assert steps("evidence", ask)["pages"] == [SOURCE]
    steps.write(audit.REPORT, REPORT.replace(f"[[{YEAST}|yeast]]", f"[[{PROOFING}]]"))
    assert PROOFING in steps("validate")
    assert steps.code != 0
    steps.write(audit.REPORT, REPORT.replace(f"[[{YEAST}|yeast]]", f"[[{SOURCE}]]"))
    steps.write(audit.ANSWER, ANSWER)
    told = steps("render")
    assert steps.code == 0
    assert audit.REMARKED in told
    assert "About: " not in told, "there is only one answer"
    text = steps.read(audit.PAGE)
    assert f"Name {PROOFING}, at p < .05" in seen(text)
    assert f"It made {len(remarks)} small remarks" in seen(text)
    assert f"Keep in mind {len(remarks)}" in seen(text)
    assert {tag for tag, _ in read(text).tags} <= {
        "html", "head", "meta", "title", "style", "body", "header", "main", "nav", "aside", "footer", "section", "div",
        "p", "h1", "h2", "h3", "h4", "ul", "ol", "li", "a", "span", "strong", "code", "pre", "details", "summary", "i"}
    whole = steps.read(audit.WHOLE_REPORT)
    remarked = whole[whole.index(audit.REMARKED):].partition("\n## ")[0]
    again = read(shown_as(remarked.partition("\n")[2]))
    assert {tag for tag, _ in again.tags} == {"ul", "li"}, "no program makes anything else of them"
    assert not re.search(r"https?://|www\.|\w@\w", remarked), "some programs make links of these"
    assert whole.count(f"- [[{PROOFING}]]") == 0


def test_of_several_answers_it_is_clear_which_one_a_remark_is_about(
    wiki: Wiki, capsys: pytest.CaptureFixture[str],
) -> None:
    remark = Remark("coverage", "minor", "1. Say more")
    for ask, question in (("20260102-030405-dddddd", "Which?"), ("20260102-030405-eeeeee", "Why <b>?")):
        answered(wiki, ask, question, f"Rye rises, says Lee (2020) [[{SOURCE}]].", remarks=(remark,))
    steps = Steps(wiki, capsys)
    steps.write(audit.QUESTIONS, "Which?\nWhy <b>?")
    steps("evidence", "20260102-030405-dddddd", "20260102-030405-eeeeee")
    steps.write(audit.REPORT, REPORT.replace(f"[[{YEAST}|yeast]]", f"[[{SOURCE}]]"))
    steps.write(audit.ANSWER, ANSWER)
    told = steps("render")
    assert "About: Which?\n\n- 1\\. Say more\n\nAbout: Why \\<b\\>?\n\n- 1\\. Say more" in told
    assert "About: Which? 1. Say more About: Why <b>? 1. Say more" in seen(steps.read(audit.PAGE))


TABLE = '<div class="wide" tabindex="0"><table><thead><tr><th>a</th><th>b</th></tr></thead><tbody><tr>'
END = "</tr></tbody></table></div>"


def shown_as(text: str, *, typed: bool = False) -> str:
    return markup.blocks(text, lambda slug, shown, _: f"[{shown or slug}]", typed=typed)


@pytest.mark.parametrize(("text", "expected"), [
    ("a\nb\n\nc", "<p>a\nb</p>\n<p>c</p>"),
    ("### Kim\ntext\n```\n<x>\n```", '<h4>Kim</h4>\n<p>text</p>\n<pre tabindex="0">&lt;x&gt;</pre>'),
    ("```\nno end", '<pre tabindex="0">no end</pre>'),
    ("````\n```python\nx = 1\n```\n````", '<pre tabindex="0">```python\nx = 1\n```</pre>'),
    ("```\nTitle\n~~~~~\nbody\n```", '<pre tabindex="0">Title\n~~~~~\nbody</pre>'),
    ("```\na\n```\n```\nb\n```", '<pre tabindex="0">a</pre>\n<pre tabindex="0">b</pre>'),
    ("2 * 3 * 4 and a_b_c \\*x\\*", "<p>2 * 3 * 4 and a_b_c *x*</p>"),
    ("merge(**defaults, **options)", "<p>merge(**defaults, **options)</p>"),
    ("Files like *.py and *.js", "<p>Files like *.py and *.js</p>"),
    ("n **2 and m **2", "<p>n **2 and m **2</p>"),
    ("*all of `src/*` and `lib/*` here*", "<p><em>all of <code>src/*</code> and <code>lib/*</code> here</em></p>"),
    ("**a *b* c**", "<p><strong>a <em>b</em> c</strong></p>"),
    ("**a *b** c*", "<p><strong>a *b</strong> c*</p>"),
    ("[[S|only one]] and [[S]] and [[S#Part]]", "<p>[only one] and [S] and [S]</p>"),
    ("| a | b |\n|---|---|\n| [[S\\|Lee]] | `x` |", f"{TABLE}<td>[Lee]</td><td><code>x</code></td>{END}"),
    ("a | b\n--|--\n- | -", f"{TABLE}<td>-</td><td>-</td>{END}"),
    ("p\n> 0.05", "<p>p\n&gt; 0.05</p>"),
    ("p\n> 24 rose\n> and the rest did not", "<p>p</p>\n<blockquote><p>24 rose\nand the rest did not</p></blockquote>"),
    ("> ```\n> x\n> ```\n> 24 hours later",
     '<pre tabindex="0">&gt; x</pre>\n<blockquote><p>24 hours later</p></blockquote>'),
    ("> 1. Weigh\n> 2. Mix", '<blockquote><ul class="list">' + "".join(
        f'<li class="in0 numbered"><span class="number">{number}.</span> {text}</li>'
        for number, text in ((1, "Weigh"), (2, "Mix"))) + "</ul></blockquote>"),
    ("> p\n> > 0.05", "<blockquote><p>p\n&gt; 0.05</p></blockquote>"),
    ("> > We proofed for\n> > 24 hours.", "<blockquote><p>We proofed for\n24 hours.</p></blockquote>"),
    ("> " * 3000 + "deep\n> said", "<blockquote><p>deep\nsaid</p></blockquote>"),
    ("Lee writes:\n\n> 24 of 30 rose.", "<p>Lee writes:</p>\n<blockquote><p>24 of 30 rose.</p></blockquote>"),
    ("It was stored at\n> -18 degrees.", "<p>It was stored at\n&gt; -18 degrees.</p>"),
    ("> Lee: it rose.\nIs that true at\n> 30 degrees?",
     "<blockquote><p>Lee: it rose.\nIs that true at\n&gt; 30 degrees?</p></blockquote>"),
    ("The limits are\n>= 3 kg\n> 5 kg", "<p>The limits are\n&gt;= 3 kg\n&gt; 5 kg</p>"),
    (">= 80 % water: is that bread?", "<p>&gt;= 80 % water: is that bread?</p>"),
    ("He said\n> ... and left.", "<p>He said</p>\n<blockquote><p>... and left.</p></blockquote>"),
    ("1. a\n1. b\n5. c\n6. d", '<ul class="list">' + "".join(
        f'<li class="in0 numbered"><span class="number">{number}.</span> {text}</li>'
        for number, text in ((1, "a"), (2, "b"), (5, "c"), (6, "d"))) + "</ul>"),
    ("a > b\n\n> said\n> > twice", "<p>a &gt; b</p>\n<blockquote><p>said\ntwice</p></blockquote>"),
    ("It was in\n2020. That was good.", "<p>It was in\n2020. That was good.</p>"),
    ("a\n\n---\nb", "<p>a</p>\n<hr>\n<p>b</p>"),
    ("&lt;b&gt; and `&lt;` &copy;", "<p>&lt;b&gt; and <code>&amp;lt;</code> &amp;copy;</p>"),
    ("src/*.py and tests/*.py", "<p>src/*.py and tests/*.py</p>"),
    ("src/**/*.py and lib/**/*.js", "<p>src/**/*.py and lib/**/*.js</p>"),
    ("f(x)*(y) + g(x)*(y)", "<p>f(x)*(y) + g(x)*(y)</p>"),
    ("4.6 (*) and 4.1 (*)", "<p>4.6 (*) and 4.1 (*)</p>"),
    ("(*so*), *so*. **`x`** ***so***",
     "<p>(<em>so</em>), <em>so</em>. <strong><code>x</code></strong> ***so***</p>"),
    ("```python\ndef f():\n    ```\n    x\n    ```\n```", '<pre tabindex="0">def f():\n    ```\n    x\n    ```</pre>'),
    ("```\n- ```\n```", '<pre tabindex="0">- ```</pre>'),
    ("```src/oven.py:2-9\nx\n```", '<p class="soft">src/oven.py:2-9</p>\n<pre tabindex="0">x</pre>'),
    ("**\u2265 95 %** and **~4 hours** for **\u20ac5**",
     "<p><strong>\u2265 95 %</strong> and <strong>~4 hours</strong> for <strong>\u20ac5</strong></p>"),
    ("5 &#8238;051&#8236; &#65;", "<p>5 &amp;#8238;051&amp;#8236; A</p>"),
    ("Values:\n| a | b |\n|---|---|\n| 1 | 2 |", f"<p>Values:</p>\n{TABLE}<td>1</td><td>2</td>{END}"),
    ("", ""),
])
def test_how_markdown_is_shown(text: str, expected: str) -> None:
    assert shown_as(text) == expected


def test_what_a_person_typed_stays_as_it_is() -> None:
    assert shown_as(r"Is ^\d+\.\d+$ right?", typed=True) == r"<p>Is ^\d+\.\d+$ right?</p>"


def test_a_year_that_begins_a_line_in_a_list() -> None:
    assert ">1.</span> The only study is from\n2020. It" in shown_as("1. The only study is from\n2020. It had an oven")
    assert shown_as("- It was in\n  2020. So").count("<li") == 1


def test_how_lists_are_shown() -> None:
    shown = shown_as("- a, but only\nif it is warm\n  - b\n\n  - c\n\nEnd\n\n1. x\n1. y\n   - z\n1. w")
    assert re.findall(r'<li class="([^"]*)">(.*?)</li>', shown, re.DOTALL) == [
        ("in0", "a, but only\nif it is warm"), ("in1", "b"), ("in1", "c"),
        ("in0 numbered", '<span class="number">1.</span> x'), ("in0 numbered", '<span class="number">2.</span> y'),
        ("in1", "z"), ("in0 numbered", '<span class="number">3.</span> w')]
    assert "<p>End</p>" in shown


@pytest.mark.parametrize(("item", "parts"), [
    (f"It is 4. [[{SOURCE}]] [[{YEAST}]]", ("It is 4.", [f"[[{SOURCE}]]", f"[[{YEAST}]]"], [])),
    (f"It is *4.* [[{SOURCE}]] `a.py:2`", ("It is *4.*", [f"[[{SOURCE}]]"], ["a.py:2"])),
    *((text, (text, [], [])) for text in (
        f"The dough needs [[{YEAST}]].", f"It is 4 [[{SOURCE}]].", f"Cf. [[{SOURCE}]]", f"It is 4, see. [[{SOURCE}]]",
        f"See [[{SOURCE}]] and [[{YEAST}]]", f"It is 4. [[{SOURCE}|Four hours]]", f"[[{SOURCE}]]",
        f"The timer does not follow [[{SOURCE}]] `a.py:2`", f"It is set (in hours) `2` [[{SOURCE}]]")),
])
def test_what_goes_into_the_margin(item: str, parts: tuple[str, list[str], list[str]]) -> None:
    """Only what stands behind a whole sentence."""
    assert audit_page._parted(item) == parts  # noqa: SLF001


def test_the_names_of_pages() -> None:
    assert audit_page.names([SOURCE, YEAST, DERIVED, "source-kim2022-dough", "source-kim2022-salt",
                             "concept-2026-01-02-salt", "entity-2026-01-02-salt"]) == {
        SOURCE: "Lee 2020", YEAST: "Yeast", DERIVED: "Why bread rises", "source-kim2022-dough": "Kim 2022, dough",
        "source-kim2022-salt": "Kim 2022, salt", "concept-2026-01-02-salt": "concept-2026-01-02-salt",
        "entity-2026-01-02-salt": "entity-2026-01-02-salt"}


@pytest.mark.parametrize(("question", "start"), [
    ("How long should rye rise?", None),
    ("-5 degrees, or 20?\n\n## Why\n" + "- it is flat\n" * 30, "-5 degrees, or 20? Why it is flat it is flat"),
    ("```python\nx = 1\n```\n" + "It is flat. " * 40, "x = 1 It is flat."),
    ("Is it flat - or not? " * 30, "Is it flat - or not? Is"), ("C# code is slow. " * 30, "C# code is slow. C#"),
    ("Is it kept at\n> -18 degrees?\n" + "Is it flat? " * 40, "Is it kept at > -18 degrees? Is it flat?"),
    ("x" * 500, "x" * 180), ("Why is it <b>flat</b>? " * 30, "Why is it <b>flat</b>? Why"),
    ("```x = 1``` is slow.\n" + "Is it flat? " * 40, "```x = 1``` is slow. Is it flat?"),
    ("```diff\n- a\n+ b\n```\nIs p\n> 0.05?\n" + "Is it flat? " * 40, "- a + b Is p > 0.05? Is it flat?"),
    ("\n" * 20 + "Why?\n" + "\n" * 20 + "And when?", "Why? And when?"),
])
def test_a_long_question_is_folded(steps: Steps, question: str, start: str | None) -> None:
    steps.write(audit.QUESTION, question)
    steps.write(audit.ANSWER, WITH_CODE if "```" in question else ANSWER)
    steps("render")
    text = steps.read(audit.PAGE)
    shown = re.search(r'<details class="asked"><summary>.*?<span class="start">(.*?)</span></summary>(.*?)</details>',
                      text, re.DOTALL)
    assert bool(shown) == (start is not None) == ('<div class="asked">' not in text)
    if shown and start is not None:
        said = html.unescape(shown[1])
        assert said.startswith(start)
        assert len(said) <= 182
        whole = "".join(seen(shown[2]).split())
        words = re.sub(r"^(?:## |- (?!a)|```[^`\n]*$)|```", "", question, flags=re.MULTILINE)
        assert whole == "".join(words.split()), "all of it is there"


def test_paper_is_white() -> None:
    assert audit_style.STYLE.count("color-scheme: dark)") == 1
    assert "@media screen and (prefers-color-scheme: dark)" in audit_style.STYLE


def test_a_value_is_set_in_one_layer_only_if_that_one_wins() -> None:
    """What no layer holds wins over all layers, so a value for wide windows would never count."""
    values, _, rules = audit_style.STYLE.partition("/* values:end */")
    assert re.match(r"\s*@layer values, base, [\w, ]+;\s*@layer values \{", values.partition("/* values:start */")[2])
    assert "--size-title" in rules.partition(":root")[2]


def _light(colour: str) -> float:
    parts = [int(colour[at:at + 2], 16) / 255 for at in (1, 3, 5)]
    red, green, blue = (part / 12.92 if part <= 0.04045 else ((part + 0.055) / 1.055) ** 2.4 for part in parts)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


@pytest.mark.parametrize(("text", "behind"), [
    *((text, behind) for text in ("ink", "ink-soft", "link") for behind in ("sheet", "desk", "well", "care-wash")),
    ("care", "care-wash"), ("gap", "sheet"), ("on-thread", "thread"),
])
def test_everything_can_be_read(text: str, behind: str) -> None:
    """WCAG AA wants 4.5, in the light and in the dark."""
    light, dark = (dict(re.findall(r"--([\w-]+): (#[0-9a-f]{6});", part))
                   for part in audit_style.STYLE.split("prefers-color-scheme: dark"))
    assert {text, behind} <= {*light}
    for colours in (light, light | dark):
        one, other = sorted((_light(colours[name]) for name in (text, behind)), reverse=True)
        assert (one + 0.05) / (other + 0.05) >= 4.5, (text, behind)
