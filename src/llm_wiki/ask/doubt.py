"""How many small remarks on an answer are still normal: the idea of the phi accrual detector, for text.

A verifier that reads closely nearly always finds something small. "No remark at all" is therefore no sign of a good
answer, and a fixed number is unfair to a long one. liveness.py asks how unlikely a silence is for a session that lives;
this asks how unlikely so many remarks are for a usual answer of this length. The result is on the same scale: by
chance, a usual answer would reach doubt 1 once in 10 times at most. For first drafts it was once in 18.

It says that an answer was written carelessly, and nothing else. Whether something in it misleads is what the weight of
each remark says, and one critical remark sends an answer back whatever the doubt is. docs/doubt.md has what was
measured, and how.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from typing import NamedTuple

TOO_MANY = 1.0  # the author gets it back, as long as there is a try left
# Minor remarks for each word of a first draft, as it was measured.
USUAL = 4 / 1000
# Remarks are also about the summary line and about what is missing, and nearly nothing shorter was measured.
_SHORTEST = 250
# What this wiki has seen itself counts as well: as much as what was measured, once it has seen so many words.
_WORTH = 10_000
# But never more than this, or a wiki whose answers get worse and worse would find that normal.
_AT_MOST = 2.0
_HIGHEST = 99.0


class Weighed(NamedTuple):
    """The first draft of a question that a verifier judged."""

    remarks: int  # the minor ones
    words: int


def usual(seen: Iterable[Weighed]) -> float:
    """Return how many minor remarks a word of a usual answer gets in this wiki."""
    seen = list(seen)
    rate = (USUAL * _WORTH + sum(each.remarks for each in seen)) / (_WORTH + sum(each.words for each in seen))
    return min(max(rate, USUAL / _AT_MOST), USUAL * _AT_MOST)


def doubt(this: Weighed, seen: Iterable[Weighed] = ()) -> float:
    """Return -log10 of the chance that a usual answer of this length gets so many minor remarks, or more.

    It has two places and is never rounded up, so that what is shown and what decides are the same number.
    """
    if this.remarks <= 0:
        return 0.0
    expected = usual(seen) * max(this.words, _SHORTEST)
    # The chance of exactly n is e^-expected * expected^n / n! (Poisson). From some n on, the rest adds nothing.
    most = this.remarks + int(expected) + 100
    chance = math.fsum(math.exp(n * math.log(expected) - expected - math.lgamma(n + 1))
                       for n in range(this.remarks, most))
    return math.floor(100 * min(max(0.0, -math.log10(chance)), _HIGHEST)) / 100 if chance > 0 else _HIGHEST
