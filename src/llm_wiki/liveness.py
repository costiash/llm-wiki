"""Telling a slow session from a dead one: the phi accrual failure detector (Hayashibara and others, 2004).

A fixed time limit is either too short for a slow day or too long for a dead process. So this learns how far apart the
signs of life of one session usually are, and turns a silence into a number, phi: the higher, the less likely it is
that a living session is quiet for so long. Phi 1 is wrong once in 10 times, phi 8 once in 100 million.

Measured with Claude Code 2.1.358 and --include-partial-messages: a session that writes gives a sign every 0.1 seconds,
and the longest silence was 5 seconds; while it waits for a tool, one every 30 seconds.
"""

from __future__ import annotations

import math
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

from llm_wiki import protocol

SUSPICIOUS = 1.0  # shown, and nothing else
GONE = 8.0  # it is stopped
_HIGHEST = 99.0
_KEPT = 200


@dataclass(frozen=True)
class Patience:
    """What a silence may be like, besides what was learned."""

    # Seconds that are always fine: a crowded line, a retry, a page that is thought about for long.
    pause: float
    # The spread that is assumed at least. Signs that come like clockwork would make any delay look deadly.
    spread: float


# Claude Code itself gives up on an answer that stalls, after three to five minutes, and asks again. So it gets the
# time for that. With these numbers a session that was never slow before is suspicious after about 240 seconds and gone
# after about 370; one that waits for a tool after about 380 and 640. A slow session gets more.
PATIENCE = {
    protocol.STARTING: Patience(200, 30),
    protocol.WORKING: Patience(200, 30),
    protocol.TOOL: Patience(300, 60),
}


class Clock:
    """Time in which somebody watched. A step counts little if the watcher itself was held up, or the computer slept:
    signs that nobody could see are no silence."""

    def __init__(self, longest_step: float = 5, monotonic: Callable[[], float] = time.monotonic) -> None:
        self._monotonic = monotonic
        self._longest = longest_step
        self._last = monotonic()
        self.now = 0.0

    def tick(self) -> float:
        there = self._monotonic()
        self.now += min(max(there - self._last, 0), self._longest)
        self._last = there
        return self.now


class Detector:
    """Watches the signs of life of one session. What is normal is learned for each state by itself."""

    def __init__(self, now: float) -> None:
        self._last = now
        self._announced = 0.0
        self._gaps: dict[str, deque[float]] = {state: deque(maxlen=_KEPT) for state in PATIENCE}

    def beat(self, state: str, now: float) -> None:
        """Take in a sign of life. `state` is the one the session was in while it was quiet.

        A pause that was announced says nothing about how the session is otherwise.
        """
        self._gaps[state].append(max(now - self._last - self._announced, 0.0))
        self._last, self._announced = now, 0.0

    def expect(self, seconds: float) -> None:
        """The session said itself that it will be quiet for so long. Counts until the next sign of life."""
        self._announced = max(seconds, 0.0)

    def silence(self, now: float) -> float:
        return now - self._last

    def phi(self, state: str, now: float) -> float:
        """Return how sure it is that no sign will come any more."""
        gaps, patience = self._gaps[state], PATIENCE[state]
        mean = sum(gaps) / len(gaps) if gaps else 0.0
        spread = math.sqrt(sum((gap - mean) ** 2 for gap in gaps) / len(gaps)) if gaps else 0.0
        far = (self.silence(now) - self._announced - patience.pause - mean) / max(spread, patience.spread)
        later = math.erfc(far / math.sqrt(2)) / 2  # how likely a sign still comes, if silences have a normal spread
        return min(-math.log10(later), _HIGHEST) if later > 0 else _HIGHEST
