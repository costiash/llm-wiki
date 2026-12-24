"""The llm-wiki command: reads the arguments and calls the module that does the work."""

from __future__ import annotations

import argparse
import io
import shlex
import signal
import sys
import traceback
from collections.abc import Callable, Sequence
from pathlib import Path

from llm_wiki import __version__, sources, state, status, stopping, tx
from llm_wiki.errors import WikiError
from llm_wiki.install import doctor, init
from llm_wiki.paths import find_vault, own_vault


def _init(options: argparse.Namespace) -> None:
    plan = init.plan(Path.cwd(), folder=options.dir, name=options.name, vault_only=options.vault_only)
    print(plan)
    if options.dry_run:
        print("Only a plan: nothing was written.")
        return
    if not options.yes:
        init.confirm()
    init.write(plan)
    print(f"\nDone. Check it with: cd {shlex.quote(str(plan.vault))} && .llm-wiki/bin/llm-wiki doctor")


def _add(options: argparse.Namespace) -> int:
    wiki = state.open_wiki(Path.cwd())
    failed = 0
    for item in options.source:
        failed = max(failed, _add_one(wiki, item, different=options.different))
    return failed


def _add_one(wiki: state.Wiki, item: str, *, different: bool) -> int:
    """Add one source. A source that cannot be added does not stop the others."""
    try:
        added = sources.add(wiki, item, different=different)
    except (WikiError, OSError) as error:
        print(f"not added: {item}: {error}", file=sys.stderr)
        return error.exit_code if isinstance(error, WikiError) else WikiError.exit_code
    source = added.source
    count = f", {source.page_count} page{'s' if source.page_count != 1 else ''}" if source.page_count else ""
    print(f"added: {source.path}: {source.title!r}{count}, id {source.id}")
    if added.replaced:
        print(f"  this is a new version of {added.replaced}")
    for warning in added.warnings:
        print(f"  warning: {warning}")
    return 0


def _status(options: argparse.Namespace) -> None:
    def open_here() -> state.Wiki:
        return state.open_wiki(Path.cwd())

    # A session start must always get its text, and Claude only sees it on exit code 0.
    print(status.for_session(open_here) if options.session else status.text(open_here()))


def _doctor(options: argparse.Namespace) -> int:
    found = []
    for finding in doctor.run(own_vault() or find_vault(Path.cwd()), ask_claude=not options.no_claude):
        print(finding, flush=True)
        found.append(finding.level)
    problems = found.count(doctor.PROBLEM)
    print(f"\n{problems} problem{'s' if problems != 1 else ''} found" if problems else "\nThis wiki works.")
    return 1 if problems else 0


def _recover(_: argparse.Namespace) -> None:
    # Without reading the settings: a mistake in them must not stop this.
    undone = tx.recover(own_vault() or find_vault(Path.cwd()))
    print("\n".join(map(str, undone)) or "nothing to recover: no write was left unfinished")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="llm-wiki", description="A research wiki that Claude writes and maintains.")
    parser.add_argument("--version", action="version", version=f"llm-wiki {__version__}")
    commands = parser.add_subparsers(dest="command", required=True, metavar="<command>")

    def command(name: str, run: Callable[[argparse.Namespace], int | None], text: str) -> argparse.ArgumentParser:
        added = commands.add_parser(name, help=text, description=text)
        added.set_defaults(run=run)
        return added

    new = command("init", _init, "set up a wiki for the project in this folder")
    new.add_argument("--dir", default=init.DEFAULT_FOLDER, metavar="<name>", help="the wiki's folder in the project")
    new.add_argument("--name", metavar="<name>", help="what the wiki is called")
    new.add_argument("--vault-only", action="store_true", help="only the wiki, nothing for the project's sessions")
    new.add_argument("--yes", action="store_true", help="write the files without asking")
    new.add_argument("--dry-run", action="store_true", help="show the plan and stop")
    more = command("add", _add, "copy files or web pages into raw/ as sources")
    more.add_argument("source", nargs="+", metavar="<file or address>")
    more.add_argument("--different", action="store_true",
                      help="it looks like a source that is there already, but a person checked that it is another one")
    now = command("status", _status, "say what is in the wiki and what is open")
    now.add_argument("--session", action="store_true", help="for the start of a Claude session: never fails")
    check = command("doctor", _doctor, "check everything the wiki depends on")
    check.add_argument("--no-claude", action="store_true", help="do not start a Claude session (it uses your plan)")
    command("recover", _recover, "undo a write that a crash left unfinished")
    return parser


def main(arguments: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="backslashreplace")  # a title may hold letters this terminal cannot show
    options = _parser().parse_args(arguments)
    try:
        with stopping.stoppable():
            code: int | None = options.run(options)
    except KeyboardInterrupt:
        print("\nllm-wiki: stopped", file=sys.stderr)
        return 128 + signal.SIGINT
    except stopping.StoppedError as error:
        print("llm-wiki: stopped", file=sys.stderr)
        return 128 + int(error.args[0])
    except (WikiError, OSError) as error:
        print(f"llm-wiki: {error}", file=sys.stderr)
        return error.exit_code if isinstance(error, WikiError) else WikiError.exit_code
    except Exception:  # noqa: BLE001 - Python would exit 1, which means "refused" here
        traceback.print_exc()
        print("llm-wiki: this is a bug in llm-wiki, not something you did", file=sys.stderr)
        return WikiError.exit_code
    return code or 0
