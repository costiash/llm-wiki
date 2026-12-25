"""Being asked to end: a signal becomes an exception, so that everything open is cleaned up on the way out."""

from __future__ import annotations

import signal
import threading
from collections.abc import Iterator
from contextlib import contextmanager

_held = 0  # how many of these blocks are open, one inside the other
_waiting: BaseException | None = None


class StoppedError(BaseException):
    """Somebody asked this command to end. Holds the number of the signal."""


@contextmanager
def stoppable(*, for_good: bool = False) -> Iterator[None]:
    """Raise an exception for the signals that ask a program to end. Only the first one counts.

    `for_good`: also after this block, because the program is on its way out then, and a second signal would end it
    with another exit code.
    """
    wanted = {number: signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    # nohup ignores one of them, and that stays.
    before = {number: handler for number, handler in wanted.items()
              if handler in {signal.SIG_DFL, signal.default_int_handler}}

    stopped = False

    def stop(number: int, _: object) -> None:
        nonlocal stopped
        stopped = True
        global _waiting  # noqa: PLW0603 - there is one program, and signals go to all of it
        for each in before:
            signal.signal(each, signal.SIG_IGN)
        error = KeyboardInterrupt() if number == signal.SIGINT else StoppedError(number)
        if not _held:
            raise error
        _waiting = error

    for number in before:
        signal.signal(number, stop)
    try:
        yield
    finally:
        for number, handler in before.items() if not (stopped and for_good) else ():
            signal.signal(number, handler)


@contextmanager
def held() -> Iterator[None]:
    """Keep a signal back until the end of this block, for a step that must not be cut in two."""
    global _held, _waiting  # noqa: PLW0603
    if threading.current_thread() is not threading.main_thread():
        yield  # signals never reach other threads
        return
    _held += 1
    error = None
    try:
        yield
    finally:
        _held -= 1
        if not _held:
            error, _waiting = _waiting, None
    if error:
        raise error
