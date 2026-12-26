"""An answer as its author gives it, the page that the tool makes of it, and the receipt that it was verified."""

from __future__ import annotations

import itertools
import json
import re
import unicodedata
from collections.abc import Collection, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime

from llm_wiki import clock, log, pages, schema, state
from llm_wiki.pages import Page
from llm_wiki.paths import DERIVED_PREFIX, SYSTEM_PAGES

_TEXTS = {
    "factual_grounding": "what the pages say about the question, each claim with a [[link]] to its page. Empty if no "
                         "page says anything about it",
    "synthesis": "what follows when these facts are put together, or None",
    "caveats": "gaps, contradictions, cited pages that are out of date, derived pages on nearly the same question; or "
               "None",
    "index_summary": "one line that says what the answer is about, without [[links]]",
    "topic": "two to five words that name the subject",
}
_LINK = re.compile(r"\[\[([^\[\]|]*)(?:\|[^\[\]]*)?\]\]")
_LONGEST_REMARK = 600
_UNSEEN = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\U000e0000-\U000e007f]")
SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        **{name: {"type": "string", "description": text} for name, text in _TEXTS.items()},
        "tags": {"type": "array", "items": {"type": "string"},
                 "description": "one to five tags, taken from the pages you cite where they fit"},
    },
    "required": [*_TEXTS, "tags"], "additionalProperties": False,
}


@dataclass(frozen=True)
class Draft:
    factual_grounding: str
    synthesis: str
    caveats: str
    index_summary: str
    topic: str
    tags: tuple[str, ...]

    @classmethod
    def read(cls, data: object) -> Draft:
        """Take in what a session or a file says. ValueError if it does not have the form it was asked for."""
        if not isinstance(data, dict) or set(data) != {*_TEXTS, "tags"} or not all(
                isinstance(data[name], str) for name in _TEXTS) or not isinstance(data["tags"], list) or not all(
                isinstance(tag, str) for tag in data["tags"]):
            raise ValueError("an answer that does not have the form it was asked for")
        texts = {name: clean(data[name]) for name in _TEXTS}
        if re.fullmatch(r"(?:none|n/a)\.?", texts["factual_grounding"], re.IGNORECASE):
            texts["factual_grounding"] = ""
        lines = {name: log.one_line(texts[name]) for name in ("index_summary", "topic")}
        return cls(**{**texts, **lines}, tags=tuple(map(log.one_line, data["tags"])))

    @property
    def words(self) -> int:
        return sum(len(text.split()) for text in (self.factual_grounding, self.synthesis, self.caveats))

    @property
    def says_something(self) -> bool:
        """Whether it holds an answer, and not only that the wiki has none."""
        return bool(self.factual_grounding)

    @property
    def sections(self) -> dict[str, str]:
        return {"Factual grounding": self.factual_grounding, "Synthesis": self.synthesis or "None",
                "Caveats": self.caveats or "None"}

    def body(self, question: str) -> str:
        return f"## {schema.QUESTION}\n{pages.on_one_line(question)}\n" + "".join(
            f"\n## {title}\n{text}\n" for title, text in self.sections.items())

    def cites(self, question: str) -> list[str]:
        """Return the pages the answer names. What stands in the question is quoted, and counts for nothing."""
        page = pages.parse(f"{DERIVED_PREFIX}draft", f"---\ntype: {schema.DERIVED}\n---\n{self.body(question)}")
        return sorted({*page.links} - SYSTEM_PAGES)

    def slug(self, day: str, taken: Collection[str] = ()) -> str:
        """Return a name for the page that no other page has."""
        plain = unicodedata.normalize("NFKD", self.topic).encode("ascii", "ignore").decode().lower()
        name = f"{DERIVED_PREFIX}{day}-" + ("-".join(re.findall(r"[a-z0-9]+", plain))[:60].strip("-") or "answer")
        others = (f"{name}-{number}" for number in itertools.count(2))
        return next(each for each in itertools.chain([name], others) if each not in taken)

    def page(self, question: str, when: datetime, slug: str) -> Page:
        """Return the page of this answer. What it cites is read off its text, not taken from the author."""
        cited = self.cites(question)
        derived = [link for link in cited if link.startswith(DERIVED_PREFIX)]
        front: dict[str, object] = {
            "type": schema.DERIVED, "created": clock.stamp(when), "updated": clock.stamp(when),
            "index_summary": pages.relink(log.one_line(self.index_summary), lambda _: None),
            "sources": [f"[[{link}]]" for link in cited if link not in derived],
            **({"derived_citations": [f"[[{link}]]" for link in derived]} if derived else {}),
            "tags": list(dict.fromkeys(tag for tag in map(_tag, self.tags) if schema.is_tag(tag))),
        }
        head = "".join(f"{name}: {json.dumps(value, ensure_ascii=False)}\n" for name, value in front.items())
        return pages.parse(slug, f"---\n{head}---\n{self.body(question)}")


def clean(text: str) -> str:
    """Take out what cannot be written, what a terminal obeys, or what nobody sees. Lines stay lines."""
    return "\n".join(_UNSEEN.sub("", line).rstrip()
                     for line in text.encode("utf-8", "backslashreplace").decode().replace("\r\n", "\n").split("\n")
                     ).strip()


def _tag(text: str) -> str:
    return "-".join(schema.words(text))


@dataclass(frozen=True)
class Remark:
    """One thing that the verifier found in a draft."""

    check: str  # one of worker.CHECKS
    severity: str  # verdict.CRITICAL or verdict.MINOR
    problem: str
    page: str = ""
    evidence: str = ""

    @classmethod
    def read(cls, data: object) -> Remark:
        if not isinstance(data, dict) or set(data) != set(cls.__dataclass_fields__) or not all(
                isinstance(text, str) for text in data.values()):
            raise ValueError("a remark that does not have the right form")
        return cls(**data)

    def __str__(self) -> str:
        place = f"{self.page}: " if self.page else ""
        evidence = f" (evidence: {self.evidence})" if self.evidence else ""
        return f"{self.check}: {self.severity}: {place}{self.problem}{evidence}"

    @property
    def told(self) -> str:
        """What the one who asked gets of it: one line without links, because nobody has checked it."""
        text = log.one_line(_LINK.sub(r"\1", f"{self.page}: {self.problem}" if self.page else self.problem))
        return text if len(text) <= _LONGEST_REMARK else f"{text[:_LONGEST_REMARK].rstrip()} …"


def digest(question: str, draft: Draft, remarks: Sequence[Remark] = ()) -> str:
    """Return the hash of an answer. An answer cannot lose the remarks that belong to it."""
    remarked = {"remarks": [asdict(remark) for remark in remarks]} if remarks else {}
    return state.sha256(state.dump_json({"question": question, **asdict(draft), **remarked}))


@dataclass(frozen=True)
class Receipt:
    """Says which answer to which question was verified, against which pages."""

    ask: str
    answer: str  # hash of the question, the draft and the remarks
    pages: Mapping[str, str]  # every cited page -> its hash while the answer was made
    models: Mapping[str, str]
    attempts: int
    answered: str
    doubt: float = 0.0  # see doubt.py

    @classmethod
    def read(cls, data: object) -> Receipt:
        try:
            receipt = cls(**data) if isinstance(data, dict) else None
        except TypeError:
            receipt = None
        if receipt is None or not all(isinstance(text, str) for text in (receipt.ask, receipt.answer, receipt.answered)
                                      ) or not isinstance(receipt.pages, dict) or not receipt.pages or type(
                                          receipt.doubt) not in {int, float}:
            raise ValueError("a receipt that does not have the right form")
        return receipt

    def is_for(self, ask: str, question: str, draft: Draft, remarks: Sequence[Remark] = ()) -> bool:
        return self.ask == ask and self.answer == digest(question, draft, remarks)


@dataclass(frozen=True)
class Verified:
    """An answer with its receipt, as the queue and the folder of a question keep it."""

    ask: str
    question: str
    draft: Draft
    receipt: Receipt
    remarks: tuple[Remark, ...] = ()  # small things that the verifier found, and that did not send it back

    @classmethod
    def read(cls, ask: str, data: Mapping[str, object]) -> Verified:
        """ValueError if this is not an answer that was verified in this form."""
        question = data.get("question")
        draft, receipt = Draft.read(data.get("draft")), Receipt.read(data.get("receipt"))
        said = data.get("remarks", [])
        if not isinstance(said, list):
            raise ValueError("remarks that do not have the right form")  # noqa: TRY004 - the file is wrong, not the code
        remarks = tuple(map(Remark.read, said))
        if not isinstance(question, str) or not receipt.is_for(ask, question, draft, remarks):
            raise ValueError("the answer is not the one that its receipt is for")
        if set(receipt.pages) != set(draft.cites(question)):
            raise ValueError("the receipt names other pages than the answer cites")
        return cls(ask, question, draft, receipt, remarks)

    def dump(self) -> bytes:
        return state.dump_json({"question": self.question, "draft": asdict(self.draft),
                                "receipt": asdict(self.receipt),
                                "remarks": [asdict(remark) for remark in self.remarks]})
