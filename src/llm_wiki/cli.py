"""The llm-wiki command: reads the arguments and calls the module that does the work."""

from __future__ import annotations

import argparse
import sys
import traceback
from collections.abc import Sequence
from pathlib import Path

from llm_wiki import __version__, tx
from llm_wiki.errors import WikiError
from llm_wiki.paths import find_vault


def _recover(_: argparse.Namespace) -> None:
    undone = tx.recover(find_vault(Path.cwd()))
    print("\n".join(map(str, undone)) or "nothing to recover: no write was left unfinished")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="llm-wiki", description="A research wiki that Claude writes and maintains.")
    parser.add_argument("--version", action="version", version=f"llm-wiki {__version__}")
    commands = parser.add_subparsers(dest="command", required=True, metavar="<command>")
    recover = commands.add_parser("recover", help="undo a write that a crash left unfinished")
    recover.set_defaults(run=_recover)
    return parser


def main(arguments: Sequence[str] | None = None) -> int:
    options = _parser().parse_args(arguments)
    try:
        options.run(options)
    except (WikiError, OSError) as error:
        print(f"llm-wiki: {error}", file=sys.stderr)
        return error.exit_code if isinstance(error, WikiError) else WikiError.exit_code
    except Exception:  # noqa: BLE001 - Python would exit 1, which means "refused" here
        traceback.print_exc()
        print("llm-wiki: this is a bug in llm-wiki, not something you did", file=sys.stderr)
        return WikiError.exit_code
    return 0
