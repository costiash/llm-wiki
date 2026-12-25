"""What a lint pass can find, and the list of what it found."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Collection, Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from llm_wiki import state
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.paths import Vault
from llm_wiki.tx import Change, Changes

# Who decides about a finding: nobody has to, a person, the agent that lints, or nobody can here.
AUTOMATIC, PERSON, AGENT, REPORT = "automatic", "needs a yes", "for the agent", "to know"
GROUPS = {
    AUTOMATIC: "Repaired without asking, by `lint apply`",
    PERSON: "A person decides about each of these",
    AGENT: "You judge and repair these",
    REPORT: "To know; nothing here repairs them",
}
OPEN, DONE, REJECTED, LEFT = "open", "done", "rejected", "left to a person"
ASKED = "refresh asked"
FILE = "lint.json"


@dataclass(frozen=True)
class Kind:
    group: str
    title: str
    # What a yes does.
    yes: str = ""
    # The repair is written by the agent, in staging.
    drafts: bool = False
    # The mark that stops lint from reporting it again.
    mark: str | None = None
    # There is no page to mark yet, so the history of the wiki keeps the name.
    remembered: bool = False
    # Whether the repair can change what a page asserts, so that answers built on it may be out of date.
    material: bool = False
    # The agent that reads the pages can report it.
    swept: bool = False
    # Only looked for if the wiki has a focus question.
    focus: bool = False


KINDS = {
    "index": Kind(AUTOMATIC, "index out of date"),
    "tags": Kind(AUTOMATIC, "tags that are no tags"),
    "broken-link": Kind(PERSON, "link to a page that is not there",
                        "the link becomes plain text; with --to <page> it leads there instead"),
    "front-link": Kind(PERSON, "links in the frontmatter that do not fit",
                       "what leads nowhere goes, and what the text cites is added; --to <page> replaces the one that "
                       "leads nowhere"),
    "form": Kind(PERSON, "missing field or section, or another fault in the form",
                 "your draft of the page goes live", drafts=True, material=True),
    "outside": Kind(PERSON, "page changed outside the tool", "the page counts as it is now. If its form is wrong, "
                    "it needs a draft from you, and counts as in that", material=True),
    "stale": Kind(PERSON, "answer that may be out of date", "it gets the mark `stale: true`"),
    "stale-by-citation": Kind(PERSON, "answer that cites one that is out of date", "it gets the mark "
                              "`stale_by_citation`", mark="suppress_stale_by_citation"),
    "orphan": Kind(PERSON, "page that rests on no source", "the page is deleted", mark="suppress_stub_deletion"),
    "stub": Kind(PERSON, "page that adds nothing to its one source", "the page is deleted, and links to it lead to "
                 "the page of the source", mark="suppress_stub_deletion"),
    "near-duplicate": Kind(PERSON, "answers that rest on nearly the same sources", "--delete <page> … says which go; "
                           "links to them lead to the one that stays, or to --to <page>", mark="suppress_merge"),
    "duplicate": Kind(PERSON, "two pages about the same thing", "your draft, which has the content of both, goes live "
                      "in the place of the older page; the other is deleted, and links to it lead to the draft",
                      drafts=True, mark="suppress_merge", material=True, swept=True),
    "tag-synonyms": Kind(PERSON, "two tags for the same thing", "the second becomes the first everywhere; --to <tag> "
                         "names another one to keep", swept=True),
    "own-page": Kind(PERSON, "something that should have a page of its own", "your drafts, the new page and the pages "
                     "that now link to it, go live", drafts=True, remembered=True, swept=True),
    "focus-framing": Kind(AGENT, "page that lets the focus question show", drafts=True, swept=True, focus=True),
    "focus-set": Kind(AGENT, "the pages as a set let the focus question show", drafts=True, swept=True, focus=True),
    "skewed-evidence": Kind(AGENT, "evidence that favours one side", drafts=True, material=True, swept=True),
    "flattened-contradiction": Kind(AGENT, "a disagreement between sources that was smoothed over", drafts=True,
                                    material=True, swept=True),
    "wiki-words": Kind(AGENT, "words about the wiki itself in a page about sources", drafts=True, swept=True),
    "detector": Kind(REPORT, "a check that did not work"),
    "raw": Kind(REPORT, "sources and the files in raw/ do not fit together"),
    "misplaced": Kind(REPORT, "files in wiki/ that are no page"),
    "focus-source": Kind(REPORT, "a source that itself argues about the focus question", swept=True, focus=True),
    "unknown-in-log": Kind(REPORT, "the log names a page that is not there"),
}


@dataclass
class Finding:
    kind: str
    pages: list[str]
    text: str
    details: list[str] = field(default_factory=list)
    # What it is about besides the pages: the target of a link, two tags, the name of a thing.
    names: list[str] = field(default_factory=list)
    number: int = 0
    state: str = OPEN
    # Repairs of it that did not pass, and the digest of the last one: the same drafts again are no new try.
    failed: int = 0
    failed_on: str = ""
    # The hash of each page as it was at the look. A yes counts for these pages, and for no later ones.
    seen: dict[str, str] = field(default_factory=dict)
    # Only the agent that reads the pages saw it.
    swept: bool = False

    @property
    def key(self) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
        # One repair for all of it, wherever it was seen: the code and the agent can both find such words on a page.
        names = () if KINDS[self.kind].group == AGENT else tuple(self.names)
        return self.kind, tuple(self.pages), names

    @property
    def plain(self) -> str:
        """The text for the log. There, a link means that a page is or was there."""
        return self.text.replace("[[", "").replace("]]", "")

    @property
    def about(self) -> Kind:
        return KINDS[self.kind]

    def __str__(self) -> str:
        state_ = "" if self.state == OPEN else f" ({self.state})"
        return "\n    ".join([f"[{self.number}] {self.text}{state_}", *self.details])


@dataclass
class Pass:
    """What the tool knows about the open lint pass, besides its operation."""

    # The pages the sweep reads, in parts that one agent can read.
    parts: list[list[str]] = field(default_factory=list)
    all_pages: bool = False
    why: str = ""
    findings: list[Finding] = field(default_factory=list)
    # The parts whose reader has written down what it found.
    read: list[int] = field(default_factory=list)
    looked: bool = False
    # The highest number that was given out. None is used again, because somebody can still say yes to it.
    last: int = 0

    def find(self, number: int) -> Finding:
        for finding in self.findings:
            if finding.number == number:
                return finding
        raise RefusedError(f"there is no item {number}; `lint detect` lists them")

    def merge(self, found: Iterable[Finding], deleted: Collection[str] = ()) -> None:
        """Take a new look at the wiki into the list. An item keeps its number, and what was decided about it."""
        before = {(kind, tuple(slug for slug in slugs if slug not in deleted), names): finding
                  for finding in self.findings for kind, slugs, names in [finding.key]}
        before |= {finding.key: finding for finding in self.findings}
        now: dict[object, Finding] = {}

        def said(finding: Finding) -> set[str]:
            """What it says, without the pages that are gone."""
            return {re.sub(names, "", line) for line in (finding.text, *finding.details)}

        names = "|".join(rf"{re.escape(slug)}(?:, )?|, {re.escape(slug)}" for slug in sorted(deleted)) or r"(?!)"
        for finding in found:
            if finding.key in now:
                same = now[finding.key]
                more = [*([finding.text] if finding.text != same.text else []), *finding.details]
                same.details += [line for line in more if line not in same.details]
                same.swept &= finding.swept
            else:
                now[finding.key] = finding
        for finding in now.values():
            known = before.get(finding.key)
            # What was repaired and is there again needs another repair. Notes of the sweep that say nothing new are
            # from before it.
            if known and (known.state != DONE or (finding.swept and said(finding) <= said(known))):
                finding.number, finding.state = known.number, known.state
                finding.failed, finding.failed_on = known.failed, known.failed_on
            else:
                finding.number = self.next()
        numbers = {finding.number for finding in now.values()}
        settled = [finding for finding in self.findings if finding.state != OPEN and finding.number not in numbers]
        self.findings = sorted([*now.values(), *settled], key=lambda finding: finding.number)

    def next(self) -> int:
        self.last += 1
        return self.last

    def open(self) -> list[Finding]:
        return [finding for finding in self.findings if finding.state == OPEN]


def _file(vault: Vault, op_id: str) -> Path:
    return vault.staging(op_id).parent / FILE


def load(vault: Vault, op_id: str) -> Pass:
    path = _file(vault, op_id)
    data = state.load_object(path)
    try:
        this = Pass(**{**data, "findings": [Finding(**entry) for entry in data["findings"]]})
    except (KeyError, TypeError) as error:
        raise WikiError(f"{path} is missing or damaged; abandon operation {op_id}") from error
    if any(finding.kind not in KINDS for finding in this.findings):
        raise WikiError(f"{path} is damaged; abandon operation {op_id}")
    return this


def dump(this: Pass) -> bytes:
    return state.dump_json(asdict(this))


def save(vault: Vault, op_id: str, this: Pass) -> None:
    state.replace_file(_file(vault, op_id), dump(this))


def saving(vault: Vault, op_id: str, this: Pass) -> Changes:
    """Return the change that saves the list together with a repair, so that a crash cannot part the two."""
    path = _file(vault, op_id)
    return {path: Change(state.read_bytes(path), dump(this))}


def show(findings: Iterable[Finding]) -> str:
    """Return the findings for the agent, by who decides about them and by kind."""
    by_kind: dict[str, list[Finding]] = {}
    for finding in findings:
        by_kind.setdefault(finding.kind, []).append(finding)
    lines: list[str] = []
    for group, heading in GROUPS.items():
        kinds = {name: kind for name, kind in KINDS.items() if kind.group == group and name in by_kind}
        lines += ["", f"## {heading}"] if kinds else []
        for name, kind in kinds.items():
            lines += ["", f"{name}: {kind.title}." + (f" A yes: {kind.yes}." if kind.yes else "")]
            lines += [str(finding) for finding in by_kind[name]]
    return "\n".join(lines).strip() or "Nothing found."


def counts(findings: Iterable[Finding]) -> str:
    """Return how many there are of each kind."""
    return ", ".join(f"{count} {kind}" for kind, count in Counter(finding.kind for finding in findings).items())
