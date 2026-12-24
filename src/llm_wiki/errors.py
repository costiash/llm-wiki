"""The two ways a command can fail. The exit codes are part of the command-line contract."""

from __future__ import annotations

from collections.abc import Iterable


class WikiError(Exception):
    """The environment or the command is wrong: bad config, no vault, a damaged file."""

    exit_code = 2


class RefusedError(WikiError):
    """The command is fine, but a check says no. Nothing was changed."""

    exit_code = 1

    def __init__(self, message: str, problems: Iterable[object] = ()) -> None:
        self.problems = [str(problem) for problem in problems]
        super().__init__("\n".join([message, *(f"  - {problem}" for problem in self.problems)]))
