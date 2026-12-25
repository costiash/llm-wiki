"""Finds sentences that call the project's code right. Nobody has checked the code, so no audit can say that.

It knows the plain English ways to say so. Other words for it get through; the page of an audit says therefore that
nobody checked the code.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

from llm_wiki import pages

_NOUN = r"(?:code|script|implementation|program)"
_NOUN = (rf"(?:(?:the|your|our|this|that|its|his|her|their)\ |^\W*){_NOUN}|(?:your|our|this|the\ project's)\ \w+"
         rf"(?:\ {_NOUN})?")
_WHERE = r"(?:\ (?:in|at|of|for|from|on|behind)\ (?:\S+\ ){0,2}?\S+|\ (?:itself|here|there))?"
_VERB = r"(?:is|are|looks?|seems?|appears?|stays?|remains?)"
_MUCH = (r"(?:(?:already|all|entirely|perfectly|completely|fully|absolutely|exactly|to\ be|just|quite|indeed|also"
         r"|very)\ )*")
_LIMITED = r"(?![-\w])(?!\ (?:only|if|when|at|after|before|now|away|in\ \d))"
_CHANGE = r"(?:chang|fix|adjust|improv|correct|touch|repair|do\b)\w*"
_DOING = r"(?:(?:implement|handl|cover|follow|satisf|appl)\w*|do|does|comply|complies)"
_WRONG = r"(?:issues?|problems?|bugs?|errors?|gaps?|flaws?|mistakes?)"
_END = r"(?=\s*$|\ (?:to|in|here|there|at\ this|for\ now)\b)"


def _pattern(text: str) -> re.Pattern[str]:
    return re.compile(text, re.IGNORECASE | re.VERBOSE)


# Wherever it stands, also in a report about what the sources say.
_ANYWHERE = _pattern(rf"""\b(?:
    (?:{_NOUN}){_WHERE}\ {_VERB}\ {_MUCH}
      (?:correct|right|fine|good|sound|ok|okay|valid|complete|sufficient|compliant|in\ order)\b{_LIMITED}
  | (?:{_NOUN}){_WHERE}\ (?:{_MUCH})(?:is\ in\ line|is\ consistent|match(?:es)?|meets?|satisf\w+|follows?|fulfils?
      |agrees?|compl(?:y|ies)|conforms?)\ (?:with\ |to\ )?(?:the\ |all\ |these\ |its\ |what\ )*
      (?:findings?|recommendations?|stud(?:y|ies)|literature|wiki|report|evidence|sources?|best\ practices?)\b
  | (?:{_NOUN}){_WHERE}\ (?:has|have|contains?)\ no\ {_WRONG}\b
  | (?:nothing|not\ anything)\ (?:is\ )?wrong\ (?:with|in|about)\ (?:{_NOUN})
  | (?:{_NOUN}){_WHERE}\ (?:needs?|requires?)\ no\ (?:changes?|fix(?:es)?|adjustments?|improvements?)\b
  | no\ (?:changes?|fix(?:es)?|adjustments?)\ to\ (?:{_NOUN})\ (?:is|are)\ (?:needed|required|necessary)\b
)""")
# In the answer about the project, whatever it is said of.
_ANSWER = _pattern(rf"""\b(?:no|without\ any)\ (?:code\ |further\ |other\ )?
      (?:changes?|fix(?:es)?|adjustments?|actions?|improvements?)\ (?:(?:is|are)\ )?(?:needed|required|necessary){_END}
  | \b(?:needs?|requires?)\ no\ (?:changes?|fix(?:es)?|adjustments?|improvements?){_END}
  | \bnothing\ (?:here\ |else\ )?(?:(?:needs|has)\ )?to\ (?:be\ )?{_CHANGE}{_END}
  | \bnothing\ (?:is\ )?wrong\ (?:with|in|here|there|about)\b
  | \bno\ need\ to\ {_CHANGE}
  | \b(?:does|do)(?:\ not|n't)\ (?:need|have)\ to\ (?:{_CHANGE}|be\ {_CHANGE}{_END})
  | \bcan\ (?:stay|remain|be\ left|be\ kept)\ (?:as\ it\ is|as\ is|as\ they\ are|unchanged)\b
  | \b(?:leave|keep)\ (?:\S+\ ){{1,4}}?(?:as\ it\ is|as\ is|as\ they\ are|unchanged)\b
  | \beverything\ checks\ out\b
  | (?:\b{_VERB}|'s)\ {_MUCH}
      (?:correct|right|fine|sound|ok|okay|in\ order|as\ (?:it|they)\ should\ be|as\ (?:intended|expected))\b{_LIMITED}
  | \bworks?\ (?:as\ (?:intended|expected|it\ should)|correctly|properly|perfectly|fine)\b
  | (?<!\bto\ )\b(?:does|do)\ (?:this|that|it|so|the\ job)\ (?:all\ )?(?:right|correctly|properly|perfectly|well)\b
  | \b(?:correctly|properly|perfectly)\ {_DOING}
  | (?<!\bto\ )\b{_DOING}\ (?:(?!not\b)\w+\ ){{0,3}}?(?:correctly|properly|perfectly)\b
  | \b(?:looks?|all)\ good\b
  | \bno\ {_WRONG}\ (?:here|(?:was\ |were\ )?found|(?:in|with)\ (?:the|your|this))\b
  | \bdoes\ exactly\ what\b
""")
# Where it is about the code only.
_CODE = _pattern(r"""\balready\ (?:do|does|did|(?:implement|handl|cover|follow|satisf|compl[yi]|appl[yi]|meet)\w*)\b
  | \bas\ (?:required|recommended)\b | \b(?:satisfies|meets|fulfils)\ (?:the|all|this|that)\b""")
_DOUBT = re.compile(r"\b(?:not|never|nobody|no one|nothing|cannot|how|which|whether|if|unless|neither|nor"
                    r"|assumes?|expects?|(?:checks?|tests?)\ (?:that|if))\b|n't\b",
                    re.IGNORECASE)
_SPAN = re.compile(r"(?<!`)(`+)(?!`).+?(?<!`)\1(?!`)", re.DOTALL)
_OF_CODE = re.compile(r"\(\)$|\.[A-Za-z]{1,5}(?::\d+(?:-\d+)?)?$")  # a function or a file, and not `temperature=0`
_BLOCKS = re.compile(r"\n\s*(?:\n|(?=(?:[-*+]|\d{1,9}[.)])\s))")
_CLAUSES = re.compile(r"[.;:!?](?=\s|$)|,|\b(?:but|and|although|though|while|so)\b", re.IGNORECASE)


def find(text: str, *, answer: bool = False, code: bool = False, said: str = "") -> list[str]:
    """Return the clauses that call the code right. One that doubts or denies it first is fine, and so is a longer one
    that a checked text says word for word: that text knows nothing of the code."""
    patterns = [_ANYWHERE, *([_ANSWER] if answer else []), *([_CODE] if code else [])]
    known = {shown for shown, _ in _clauses(said)}
    return list(dict.fromkeys(shown for shown, clause in _clauses(text)
                              if not (shown in known and shown.count(" ") >= 4)
                              and any((match := pattern.search(clause)) and not _DOUBT.search(clause[:match.start()])
                                      for pattern in patterns)))


def _clauses(text: str) -> Iterator[tuple[str, str]]:
    """Yield each clause as it stands, and as it reads with a word in place of its code."""
    spans: list[str] = []

    def hold(match: re.Match[str]) -> str:
        spans.append(match[0])
        return f"\ue010{len(spans) - 1}\ue011"

    def read(match: re.Match[str]) -> str:
        return "the code" if _OF_CODE.search(spans[int(match[1])].strip("` ")) else "it"

    text = pages.WHOLE_LINK.sub(lambda link: link[0][2:-2].partition("|")[2], re.sub("[\ue010\ue011]", "", text))
    text = re.sub(r"[*_~\\]+", "", _SPAN.sub(hold, text)).replace("\u2019", "'")
    for block in _BLOCKS.split(text):
        for clause in _CLAUSES.split(" ".join(block.split())):
            if clause.strip():
                yield (re.sub("\ue010(\\d+)\ue011", lambda match: spans[int(match[1])], clause).strip(),
                       re.sub("\ue010(\\d+)\ue011", read, clause).strip())
