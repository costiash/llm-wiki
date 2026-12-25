"""Finds the works and addresses that a text names without a link: `Kim et al. (2022)`, `doi:10.1000/182`.

A link can be checked against the pages. These can only be compared with what a checked text names, so that no study
gets into a report that nobody has read. It knows the usual ways to name one; `Kim showed this` gets through.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cached_property

from llm_wiki import pages

_NAME = r"[^\W\d_](?:[^\W\d_]|['\u2019-](?=[^\W\d_])){1,40}"
_YEAR = r"(?:19|20)\d\d(?:[a-z]\b|(?![\w%]))"
_AL = r"(?:,?\ et\.?\ al\b\.?|\ and\ (?:colleagues|co-?workers)\b)(?:['\u2019]s)?"
_FIRST_NAMES = r"(?:,?(?:\ ?[^\W\d_]\.){1,4}|\ [A-Z]{1,3}(?!\w))?"
_KIND = r"(?:study|trial|paper|review|work|report|experiment|survey|article)s?"
_WORKS = [re.compile(text, re.VERBOSE) for text in (
    # Kim (2022), Kim et al., 2022, Kim, J. & Lee, S. (2020, 2022), Kim's 2022
    rf"""\b(?P<names>{_NAME}{_FIRST_NAMES}(?:(?:,\ and\ |,?\ &\ |,\ |\ and\ ){_NAME}{_FIRST_NAMES}){{0,5}}?)
         (?P<sure>{_AL})?,?\ (?P<open>[(\[]\ ?)?(?P<years>{_YEAR}(?:(?:,|;|\ &|\ and)\ {_YEAR}){{0,5}})""",
    rf"""\b(?P<years>{_YEAR})(?P<sure>)\ (?:[\w-]{{1,30}}\ ){{0,2}}
         {_KIND}(?:\ (?:by|of|from)|,)\ (?P<names>{_NAME})""",
    rf"\b(?P<years>{_YEAR})(?P<sure>)\ (?P<names>{_NAME})\ {_KIND}\b",
    rf"\b[Ii]n\ (?P<years>{_YEAR}),?\ (?P<names>{_NAME})(?P<sure>{_AL})")]
_PHRASE = re.compile(r"\b(?:19|20)\d\d\ [^\W\d_]+")
_WITHOUT_YEAR = re.compile(rf"\b({_NAME}){_AL}")
# Words with a capital letter before a year that is no work, as in `In May 2020` or `Since 2021`.
_NO_NAME = frozenset(re.findall(r"\w+", """
    a about after all an and around as at before between both by circa during early each every for from in into its
    january february march april may june july august september october november december late later mid no of on only
    jan feb mar apr jun jul aug sep sept oct nov dec or our over per since some spring summer autumn fall winter than
    that the their these this those through till to under until up via was were when where which while with year years
    """))
_UNIT = re.compile(r"\ ?(?:[munkMGT]?(?:g|l|L|m|s|b|B|W|Hz|V|J|cal|Pa)|mol|rpm|px|ppm|%|°)(?!\w)")
# What may stand behind a dot without being the end of an address.
_NO_DOMAIN = frozenset(re.findall(r"\w+", """
    py js ts jsx tsx md txt csv json yaml yml toml sh html css rs go rb c h cc cpp java kt xml ini cfg lock sql ipynb
    pdf png svg"""))
_ADDRESS = re.compile(r"""
    (?:https?://|www\.)[^\s<>()\[\]"]+ | \b(?:doi:?\ ?)?10\.\d{4,9}/[^\s<>\[\]"]+ | \bdoi:\ ?[^\s<>()\[\]"]+
    | \barxiv:?\ ?\d{4}\.\d{4,5} | \bpmid:?\ ?\d{4,9}
    | (?<![\w./-])[\w-]{1,60}(?:\.[\w-]{1,60}){0,5}\.(?:org|com|edu|gov)\b(?:/[^\s<>()\[\]"]*)?
    | (?<![\w./-])[\w-]{1,60}(?:\.[\w-]{1,60}){0,5}\.(?P<end>[a-z]{2,3})/(?![a-z_]+\.[a-z_]+\b)[^\s<>()\[\]"]+
    """, re.IGNORECASE | re.VERBOSE)
_BEFORE_IT = re.compile(r"(?:https?://)?(?:www\.)?(?:(?:dx\.)?doi\.org/|arxiv\.org/abs/)?(?:(?:doi|arxiv|pmid):?\ ?)?")


@dataclass(frozen=True)
class Named:
    """What a checked text names, and the works that its pages are about, each as a name and a year."""

    text: str
    pages: frozenset[tuple[str, str]] = frozenset()

    @cached_property
    def _flat(self) -> str:
        return flat(self.text)

    @cached_property
    def _works(self) -> set[tuple[str, str]]:
        found = {(key, work.year) for work in _works(self._flat) for name in work.names for key in _keys(name)}
        return found | {(key, year) for name, year in self.pages
                        for part in (name, *name.split("-")) if len(part) > 1 for key in _keys(part)}

    def _is_known(self, name: str, year: str) -> bool:
        return any((key, year) in self._works or (len(key) > 3 and any(  # the World Bank is worldbank
            other.endswith(key) and when == year for other, when in self._works)) for key in _keys(name))

    @cached_property
    def _phrases(self) -> set[str]:
        """Return what stands there with a number that is no year: `2000 patients`."""
        years = {work.place for work in _works(self._flat)}
        return {match[0] for match in _PHRASE.finditer(self._flat) if match.start() not in years}

    @cached_property
    def _names(self) -> set[str]:
        return {name for name, _ in self._works} | {
            key for name in _WITHOUT_YEAR.findall(self._flat) for key in _keys(name)}

    def others(self, text: str) -> Iterator[str]:
        """Yield the works and addresses in another text that are not among these."""
        plain = flat(text)
        for work in _works(plain):
            if work.phrase not in self._phrases and not any(self._is_known(name, work.year) for name in work.names):
                yield f"no answer names this work: {work.names[0]} ({work.year})"
        yield from (f"no answer names this work: {name} et al." for name in _WITHOUT_YEAR.findall(plain)
                    if name[0].isupper() and not self._names & {*_keys(name)})
        for match in _ADDRESS.finditer(plain):
            address = match[0].rstrip(".,;:!?'\u2019)")
            if (match["end"] or "").lower() not in _NO_DOMAIN and (
                    _BEFORE_IT.sub("", address.casefold(), count=1) not in self._flat.casefold()):
                yield f"no answer names this address: `{address[:80]}`"


def flat(text: str) -> str:
    """Return a text on one line, as it reads: without the signs of Markdown, with what the links show."""
    text = pages.WHOLE_LINK.sub(lambda link: " " + " ".join(re.split(r"[#|]", link[0][2:-2])[1:]) + " ", text)
    return " ".join(re.sub(r"[*_`~\\]", "", pages.same_letters(text)).split())


@dataclass(frozen=True)
class _Work:
    names: list[str]
    year: str
    place: int  # where its years stand
    phrase: str  # the year with the word behind it, if it can be something else than a year


def _works(plain: str) -> Iterator[_Work]:
    """Yield what looks like a work: an author, or some, with a year."""
    for pattern in _WORKS:
        for match in pattern.finditer(plain):
            names = re.findall(_NAME, match["names"])
            sure = match["sure"] is not None or match.groupdict().get("open")
            if not sure and not names[-1].casefold().endswith(("'s", "\u2019s")) and (
                    names[-1].casefold() in _NO_NAME or _UNIT.match(plain, match.end())):
                continue
            names = [name for name in names if name[0].isupper()]
            if re.search(r"^[^,]*(?: and |&)[^,]*$", match["names"]):
                names = names[:1]  # of two authors, the first one counts
            place = match.start("years")
            phrase = None if sure else _PHRASE.match(plain, place)
            for year in re.findall(_YEAR, match["years"]) if names else ():
                yield _Work(names, year[:4], place, phrase[0] if phrase else "")


def _keys(name: str) -> Iterator[str]:
    """Yield how a name can be written in the name of a page: O'Brien is obrien, and Müller is muller or mueller."""
    name = re.sub(r"['\u2019]s$", "", name.casefold())
    for text in (name, name.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")):
        yield "".join(sign for sign in unicodedata.normalize("NFKD", text) if sign.isalnum())
