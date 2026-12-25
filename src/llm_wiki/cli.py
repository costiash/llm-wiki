"""The llm-wiki command: reads the arguments and calls the module that does the work."""

from __future__ import annotations

import argparse
import io
import json
import shlex
import signal
import sys
import traceback
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from llm_wiki import (
    __version__,
    guard,
    ingest,
    ops,
    pages,
    rules,
    signoff,
    sources,
    state,
    status,
    stopping,
    tx,
    verify,
)
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.install import doctor, init
from llm_wiki.log import one_line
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


def _wiki() -> state.Wiki:
    return state.open_wiki(Path.cwd())


def _begin_ingest(options: argparse.Namespace) -> None:
    wiki = _wiki()
    begun = ingest.begin(wiki, options.source)
    operation, source = begun.operation, begun.source
    staging = wiki.vault.staging(operation.id).relative_to(wiki.vault.root)
    count = source.page_count
    size = f"{begun.text_size} characters" + (f", {count} page{'s' if count != 1 else ''}" if count else "")
    print(f"operation: {operation.id}\nsource: {source.path}: {source.title!r}\norigin: {source.origin}"
          f"\ntext: {staging.parent / ingest.SOURCE_TEXT} ({size})\nstaging: {staging}/"
          f"\ndecide about every page in: {staging / rules.DISPOSITIONS}"
          + (f"\nname the page: source-{begun.key_hint}-<topic>, if {begun.key_hint!r} is right" if begun.key_hint else
             "\nname the page: source-<author><year>-<topic>, such as source-lee2020-sourdough")
          + f"\ntoday: {operation.started[:10]}")
    if operation.supersedes:
        print(f"older version: [[{operation.supersedes}]]; the tool marks that page and links the two. The new page "
              "needs a name of its own")
    if operation.newer:
        print(f"newer version: [[{operation.newer}]] is in the wiki already. The tool marks the new page as stale; "
              "tell the person, who may not have meant this one")
    for warning in begun.warnings:
        print(f"warning: {warning}")


def _begin_query(_: argparse.Namespace) -> None:
    wiki, question = _wiki(), _question()
    if why := signoff.filing_refusal(wiki):
        raise RefusedError(f"no answers can be filed yet: {why}. A person signs off the sources first, with "
                           "`llm-wiki baseline declare`")
    operation = ops.begin(wiki, "query", ops.short(question), question=question)
    staging = wiki.vault.staging(operation.id).relative_to(wiki.vault.root)
    print(f"operation: {operation.id}\nstaging: {staging}/\nname the page: derived-{operation.started[:10]}-<topic>"
          f"\nunder ## Question, exactly this line: {pages.on_one_line(question)}")


def _question() -> str:
    """Read the question from standard input, where no shell can change it."""
    question = one_line(sys.stdin.read() if sys.stdin else "")  # there is none if somebody closed it
    if not question:
        raise WikiError("the question comes on standard input: llm-wiki op … <<'QUESTION'")
    return question


def _stage(options: argparse.Namespace) -> None:
    refused = []
    for slug in dict.fromkeys(options.page):
        try:
            staged = ops.stage(_wiki(), options.op, slug)
        except RefusedError as error:
            refused.append(str(error))
            continue
        print(f"staged: {staged.copy}")
        for draft in staged.earlier:
            print(f"  an earlier draft is in {draft}; put its changes into the copy")
    if refused:
        raise RefusedError("not staged:", refused)


def _drop(options: argparse.Namespace) -> None:
    refused = []
    for name in dict.fromkeys(options.page):
        try:
            place = ops.drop(_wiki(), options.op, name)
        except RefusedError as error:
            refused.append(str(error))
            continue
        print(f"dropped: {name}" + (
            f"; the draft is in {place} until this operation is committed or the next one begins" if place else ""))
    if refused:
        raise RefusedError("not dropped:", refused)


def _figure(options: argparse.Namespace) -> None:
    for page in options.page:
        print(ingest.figure(_wiki(), options.op, page))


def _validate(options: argparse.Namespace) -> None:
    print(f"the drafts pass the checks: {', '.join(ops.check(_wiki(), options.op))}")


def _verify(options: argparse.Namespace) -> None:
    print("\n".join(map(str, verify.run(_wiki(), options.op))))


def _commit(options: argparse.Namespace) -> None:
    done = ops.commit(_wiki(), options.op, accept_partial=options.accept_partial)
    for what, slugs in (("created", done.created), ("updated", done.updated), ("traced", done.traced)):
        if slugs:
            print(f"{what}: {', '.join(slugs)}")


def _decline(_: argparse.Namespace) -> None:
    wiki, question = _wiki(), _question()
    why = signoff.filing_refusal(wiki) or "declined"
    ops.decline(wiki, question, why)
    print(f"logged: {why}")


def _abandon(options: argparse.Namespace) -> None:
    wiki = _wiki()
    ops.abandon(wiki, options.op, options.reason)
    print(f"abandoned; the drafts stay in {wiki.vault.staging(options.op)} until the next operation begins")


def _declare(options: argparse.Namespace) -> None:
    count = signoff.declare_baseline(_wiki(), {name: getattr(options, name) for name in signoff.AFFIRMATIONS})
    print(f"declared, with {count} source{'s' if count != 1 else ''}")


def _checkpoint(options: argparse.Namespace) -> None:
    signoff.checkpoint(_wiki(), neutral=options.affirmed == "yes")
    print("recorded")


def _guard(_: argparse.Namespace) -> int:
    """Answer Claude Code's hook. Exit code 2 refuses the call, so no failure here can let one through."""
    try:
        vault = own_vault() or find_vault(Path.cwd())
        print(guard.answer(guard.decide(vault, json.loads(sys.stdin.buffer.read()))), end="", flush=True)
    except Exception as error:  # noqa: BLE001 - see above
        print(f"llm-wiki: the guard cannot check this call: {status.describe(error)}", file=sys.stderr)
        return 2
    return 0


class _Parser(argparse.ArgumentParser):
    """Takes no shortened options: the guard looks for the whole words."""

    def __init__(self, **options: Any) -> None:
        super().__init__(**{"allow_abbrev": False, **options})


def _operations(op: argparse.ArgumentParser) -> None:
    steps = op.add_subparsers(dest="step", required=True, metavar="<step>")

    def step(name: str, run: Callable[[argparse.Namespace], int | None], text: str) -> argparse.ArgumentParser:
        added = steps.add_parser(name, help=text, description=text)
        added.set_defaults(run=run)
        return added

    def on(name: str, run: Callable[[argparse.Namespace], int | None], text: str) -> argparse.ArgumentParser:
        added = step(name, run, text)
        added.add_argument("--op", required=True, metavar="<id>", help="the operation, as `op begin` named it")
        return added

    begin = steps.add_parser("begin", help="start an operation", description="start an operation")
    kinds = begin.add_subparsers(dest="kind", required=True, metavar="<kind>")
    new = kinds.add_parser("ingest", help="turn a source into pages", description="turn a source into pages")
    new.add_argument("source", metavar="<file in raw/, or its id>")
    new.set_defaults(run=_begin_ingest)
    text = "file an answer; the question comes on standard input"
    kinds.add_parser("query", help=text, description=text).set_defaults(run=_begin_query)
    on("stage", _stage, "copy live pages into staging, to change them there").add_argument(
        "page", nargs="+", metavar="<page>")
    on("drop", _drop, "take drafts out of staging that are not needed").add_argument(
        "page", nargs="+", metavar="<page>")
    on("figure", _figure, "draw pages of the PDF as pictures").add_argument(
        "page", nargs="+", type=int, metavar="<number>")
    on("validate", _validate, "complete the drafts and check their form")
    on("verify", _verify, "let the verifiers read the drafts")
    on("commit", _commit, "put the drafts live").add_argument(
        "--accept-partial", action="store_true", help="a person has seen the gaps the citation check found, and agrees")
    step("decline", _decline, "log a question whose answer is not filed; it comes on standard input")
    on("abandon", _abandon, "end an operation without writing a page").add_argument(
        "--reason", required=True, metavar="<text>")


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="llm-wiki", description="A research wiki that Claude writes and maintains.")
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
    text = "the steps of an ingest, and of filing an answer"
    _operations(commands.add_parser("op", help=text, description=text))
    text = "sign off the sources, so that answers can be filed"
    baseline = commands.add_parser("baseline", help=text, description=text)
    declare = baseline.add_subparsers(dest="step", required=True, metavar="declare").add_parser("declare", help=text)
    declare.set_defaults(run=_declare)
    for name, affirmed in signoff.AFFIRMATIONS.items():
        declare.add_argument(f"--{name.replace('_', '-')}", action="store_true", help=affirmed)
    command("checkpoint", _checkpoint, "say whether the pages still read as neutral").add_argument(
        "--affirmed", choices=["yes", "no"], required=True,
        help="a reader who does not know the focus question cannot guess it from the pages about the sources")
    command("guard", _guard, "answer the hook of Claude Code; nothing for people")
    return parser


def main(arguments: Sequence[str] | None = None, *, is_program: bool = False) -> int:
    """Run one command. `is_program`: this process ends afterwards."""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="backslashreplace")  # a title may hold letters this terminal cannot show
    options = _parser().parse_args(arguments)
    try:
        with stopping.stoppable(for_good=is_program):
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
