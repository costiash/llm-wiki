"""The llm-wiki command: reads the arguments and calls the module that does the work."""

from __future__ import annotations

import argparse
import io
import json
import shlex
import signal
import sys
import traceback
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from pathlib import Path
from typing import Any

from llm_wiki import (
    __version__,
    audit,
    audit_page,
    filing,
    history,
    hook,
    ingest,
    keeper,
    ops,
    pages,
    protocol,
    queue,
    rules,
    signoff,
    sources,
    state,
    status,
    stopping,
    tx,
    verify,
    viewer,
)
from llm_wiki.ask import view as view_ask
from llm_wiki.ask import worker
from llm_wiki.ask.record import Ask
from llm_wiki.batch import driver, record, view
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.install import adopt, align, doctor, init, observe, uninstall, upgrade
from llm_wiki.lint import apply, detect, findings, guidance, passes
from llm_wiki.log import one_line
from llm_wiki.paths import Vault, find_vault, own_vault


def _init(options: argparse.Namespace) -> None:
    make = partial(init.plan, Path.cwd(), folder=options.dir, name=options.name, vault_only=options.vault_only)
    plan, proposal = make(), None
    if plan.profile:
        print("\n".join([f"{plan.project}:", *observe.summary(plan.profile), ""]))
        if not (options.yes or options.no_align) and init.somebody_is_there():
            proposal = align.talk(plan.profile, name=options.name)
            plan = make(proposal=proposal)
            print()
    print(plan)
    if options.dry_run:
        print("Only a plan: nothing was written.")
        return
    if not options.yes:
        init.confirm()
    init.write(plan)
    if proposal and proposal.sources:
        print("\nThese could be sources. To add one, use `llm-wiki add <file>`:")
        print("\n".join(f"  {path}" for path in proposal.sources))
    print(f"\nDone. Check it with: cd {shlex.quote(str(plan.vault))} && .llm-wiki/bin/llm-wiki doctor")


def _upgrade(options: argparse.Namespace) -> None:
    print("\n".join(upgrade.run(state.open_wiki(Path.cwd()), with_project=options.with_project)))


def _uninstall(options: argparse.Namespace) -> None:
    vault = find_vault(Path.cwd())
    if not options.dry_run:
        _undo_unfinished(vault)
    plan = uninstall.plan(vault)
    print(plan)
    if options.dry_run:
        print("Only a plan: nothing was changed.")
        return
    if not options.yes:
        init.confirm(question="Take llm-wiki out?")
    uninstall.run(plan)
    print(f"\nDone. To set it up here again, run {plan.way_back}.")


def _undo_unfinished(vault: Vault) -> None:
    """Undo a write that was cut off, before anybody looks at the files."""
    if tx.unfinished(vault):
        for result in tx.recover(vault):
            print(f"llm-wiki: {result}", file=sys.stderr)


def _adopt(options: argparse.Namespace) -> None:
    wiki = state.open_wiki(Path.cwd())
    if not options.dry_run:
        _undo_unfinished(wiki.vault)
    found = adopt.look(wiki, Path(options.folder))
    if not options.dry_run:
        adopt.take(wiki, found)
    print(found)
    print("Only a plan: nothing was written." if options.dry_run else
          "Done. `llm-wiki doctor` checks the result, and a lint pass finds what the checks here do not look at.")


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


def _history(options: argparse.Namespace) -> None:
    wiki = state.open_wiki(Path.cwd())
    if options.last < 1:
        raise WikiError("--last takes a number from 1 on")
    print("\n".join(history.of(wiki, options.name) if options.name else history.latest(wiki, options.last)))


def _locks(_: argparse.Namespace) -> None:
    held = keeper.everything_held(state.open_wiki(Path.cwd()).vault)
    print("\n".join(map(str, held)) or "nobody holds a lock: everything can begin")


def _view(options: argparse.Namespace) -> None:
    if not 0 <= options.port <= 65535:
        raise WikiError("--port must be between 0 and 65535")
    viewer.serve(state.open_wiki(Path.cwd()), host=options.host, port=options.port, open_browser=not options.no_open)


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


def _begin_file(options: argparse.Namespace) -> None:
    wiki = _wiki()
    begun = filing.begin(wiki, options.queue)
    operation = begun.operation
    staging = wiki.vault.staging(operation.id).relative_to(wiki.vault.root)
    print(f"operation: {operation.id}\nquestion: {operation.question}\ndraft: {staging / begun.page}.md\n"
          "It is complete and stays as it is. Go on with `op validate`")
    if begun.changed:
        print(f"changed since it was verified: {', '.join(begun.changed)}")


def _question() -> str:
    """Read the question from standard input, where no shell can change it."""
    question = one_line(sys.stdin.read() if sys.stdin else "")  # there is none if somebody closed it
    if not question:
        raise WikiError("the question comes on standard input: llm-wiki … <<'QUESTION'")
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


def _lint_begin(_: argparse.Namespace) -> None:
    wiki = _wiki()
    operation, this = passes.begin(wiki)
    staging = wiki.vault.staging(operation.id).relative_to(wiki.vault.root)
    print(f"operation: {operation.id}\nstaging: {staging}/\ntoday: {operation.started[:10]}")
    print(_reading(this, staging) if this.parts else "to read: nothing; no page changed since the last pass")


def _reading(this: findings.Pass, staging: Path) -> str:
    """Name the parts of the wiki that somebody has to read, and where each reader writes what they found."""
    return "\n".join([f"to read, {this.why}:", *(
        f"  {staging.parent / passes.part_file(number)} ({len(part)} page{'s' * (len(part) != 1)}); the reader writes "
        f"{staging / detect.sweep_file(number)}" for number, part in enumerate(this.parts, 1)
        if number not in this.read)])


def _lint_detect(options: argparse.Namespace) -> None:
    wiki = _wiki()
    this = passes.look(wiki, options.op)
    print(findings.show(this.findings))
    if len(this.read) < len(this.parts):
        print(f"\nStill {_reading(this, wiki.vault.staging(options.op).relative_to(wiki.vault.root))}")


def _lint_apply(options: argparse.Namespace) -> None:
    wiki, op, partial = _wiki(), options.op, options.accept_partial
    if (options.to or options.delete) and not options.approved:
        raise WikiError("--to and --delete say how to do what a person approved, so they go with --approved")
    if bool(options.fine) != bool(options.reason):
        raise WikiError("--fine and --reason go together")
    if options.approved:
        said = apply.approved(wiki, op, options.approved, apply.Choice(options.to, options.delete or (), partial))
    elif options.rejected or options.rejected_for_good:
        said = apply.rejected(wiki, op, options.rejected or options.rejected_for_good, for_good=not options.rejected)
    elif options.refresh:
        said = apply.refresh(wiki, op, options.refresh)
    elif options.repaired:
        said = [apply.repaired(wiki, op, options.repaired, accept_partial=partial)]
    elif options.fine:
        said = apply.fine(wiki, op, options.fine, options.reason)
    else:
        said = apply.automatic(wiki, op)
    print("\n".join(said) or "nothing to repair without asking")


def _lint_guidance(options: argparse.Namespace) -> None:
    count = guidance.add(_wiki(), options.op, options.file)
    print(f"added {count} line{'s' * (count != 1)} to guidance/{options.file.removeprefix('guidance/')}")


def _lint_finish(options: argparse.Namespace) -> None:
    print("\n".join(passes.finish(_wiki(), options.op)))


def _choice(options: argparse.Namespace) -> record.Choice:
    return record.Choice(options.near_focus, options.over_balance, options.retry_failed)


def _batch_run(options: argparse.Namespace) -> int | None:
    wiki, choice = _wiki(), _choice(options)
    if options.detach:
        driver.clean_up(wiki, print)
        record.plan(wiki, choice)  # what it refuses is said here, and not in a file
        print(f"batch: {view.detach(wiki, view.arguments(choice))}\n`batch status` shows how it goes")
        return None
    done = driver.run(wiki, choice, lambda text: print(text, flush=True), options.name)
    return None if done.state == protocol.FINISHED else RefusedError.exit_code


def _batch_status(options: argparse.Namespace) -> int:
    wiki = _wiki()
    runs = view.wait(wiki.vault, options.wait)
    print(view.show(wiki))
    return view.STILL_RUNNING if runs else 0


def _batch_stop(_: argparse.Namespace) -> None:
    view.ask_to_stop(_wiki().vault)
    print("the batch stops now; its source without a page waits for the next one")


def _show(said: Mapping[str, object]) -> None:
    print(json.dumps(said, ensure_ascii=False, indent=2))


def _ask_start(options: argparse.Namespace) -> int:
    wiki, question = _wiki(), _question()
    if options.audit:
        audit.begin_question(wiki, audit.load(wiki.vault, options.audit), question)
    if refused := view_ask.refusal(wiki):
        reason, why = refused
        _show({"state": protocol.REFUSED, "question": question, "reason": reason,
               "meaning": protocol.REASONS[reason], "why": why})
        return RefusedError.exit_code
    _show({"ask": view_ask.start(wiki, question, options.audit), "state": protocol.BEGUN})
    return 0


def _ask_wait(options: argparse.Namespace) -> int:
    wiki = _wiki()
    return _told(wiki, view_ask.wait(wiki, options.ask, options.seconds))


def _ask_show(options: argparse.Namespace) -> int:
    wiki = _wiki()
    ask = view_ask.wait(wiki, options.ask, 0)
    if options.attempts:
        print(view_ask.attempts(ask))
        return 0
    return _told(wiki, ask)


def _told(wiki: state.Wiki, ask: Ask) -> int:
    _show(view_ask.told(wiki.vault, ask))
    if not ask.ended:
        return view_ask.STILL_RUNNING
    return 0 if ask.state == protocol.ANSWERED else RefusedError.exit_code


def _ask_work(options: argparse.Namespace) -> None:
    worker.work(_wiki(), options.ask)


def _audit_init(_: argparse.Namespace) -> int:
    wiki = _wiki()
    if refused := view_ask.refusal(wiki):
        reason, why = refused
        _show({"state": protocol.REFUSED, "reason": reason, "meaning": protocol.REASONS[reason], "why": why})
        return RefusedError.exit_code
    begun = audit.begin(wiki)
    _show({"audit": begun.id, "folder": str(begun.folder), "at_most": audit.MOST,
           "at_once": min(audit.MOST, wiki.config.limits.ask_parallel)})
    return 0


def _audit_evidence(options: argparse.Namespace) -> int:
    _, this, found = _audit_step(options)
    _show({"audit": this.id, "answered": [answer.ask for answer in found.answers],
           "left_out": [{"ask": each.ask, "question": each.question, "why": each.why} for each in found.left_out],
           "pages": sorted(found.grounds), "only_in_caveats": sorted(found.pages - found.grounds)})
    return 0 if found.answers else RefusedError.exit_code


def _audit_step(options: argparse.Namespace) -> tuple[state.Wiki, audit.Audit, audit.Evidence]:
    wiki = _wiki()
    this = audit.load(wiki.vault, options.audit)
    return wiki, this, audit.evidence(wiki, this)


def _audit_validate(options: argparse.Namespace) -> None:
    audit.checked_report(*_audit_step(options))
    print("the report passes")


def _audit_answer(options: argparse.Namespace) -> None:
    step = _audit_step(options)
    audit.checked_answer(*step, audit.checked_report(*step))
    print("the answer passes")


def _audit_render(options: argparse.Namespace) -> None:
    wiki = _wiki()
    this = audit.load(wiki.vault, options.audit)
    for name in (audit.PAGE, audit.WHOLE_REPORT, audit.WHOLE_ANSWER):
        (this.folder / name).unlink(missing_ok=True)  # what does not pass any more must not stay
    found = audit.evidence(wiki, this)
    step = wiki, this, found
    question = this.read(audit.QUESTION)
    checked = None
    if found.answers:
        report = audit.checked_report(*step)
        checked = report, audit.checked_answer(*step, report)
        text = audit.whole_answer(found, *checked)
        state.replace_file(this.folder / audit.WHOLE_REPORT, audit.whole_report(found, report).encode())
        state.replace_file(this.folder / audit.WHOLE_ANSWER, text.encode())
        print(f"report: {this.folder / audit.WHOLE_REPORT}")
    else:
        text = "There is no answer that counts.\n\n" + "".join(
            f"- {each.question}: {each.why}\n" for each in found.left_out)
    state.replace_file(this.folder / audit.PAGE, audit_page.render(wiki, this, question, found, checked).encode())
    print(f"page: {this.folder / audit.PAGE}\n\n{text}", end="")


def _queue_list(_: argparse.Namespace) -> None:
    lines = [queue.in_a_line(*entry) for entry in queue.waiting(_wiki().vault)]
    print("\n".join(lines) or "no answer waits to be filed")


def _queue_show(options: argparse.Namespace) -> None:
    answer = queue.load(_wiki().vault, options.id).answer
    draft = answer.draft
    print(f"verified: {answer.receipt.answered}\nindex_summary: {draft.index_summary}\ntopic: {draft.topic}\n"
          f"tags: {', '.join(draft.tags)}\n\n{draft.body(answer.question)}", end="")
    if answer.remarks:
        print(f"\nThe verifier's remarks. They are small, nobody has checked them, and they are not filed (doubt "
              f"{answer.receipt.doubt}):\n" + "\n".join(f"- {remark.told}" for remark in answer.remarks))


def _queue_drop(options: argparse.Namespace) -> None:
    ended = filing.drop(_wiki(), options.id, options.reason)
    print(f"dropped: {options.id}" + (f"; operation {ended} has ended with it" if ended else ""))


def _guard(options: argparse.Namespace) -> int:
    return hook.after() if options.after else hook.run(project=options.project)


class _Parser(argparse.ArgumentParser):
    """Takes no shortened options: the guard looks for the whole words."""

    def __init__(self, **options: Any) -> None:
        super().__init__(**{"allow_abbrev": False, **options})


_Run = Callable[[argparse.Namespace], "int | None"]


class _Steps:
    """The commands below `op` and below `lint`."""

    def __init__(self, parser: argparse.ArgumentParser) -> None:
        self.parsers = parser.add_subparsers(dest="step", required=True, metavar="<step>")

    def step(self, name: str, run: _Run, text: str) -> argparse.ArgumentParser:
        added = self.parsers.add_parser(name, help=text, description=text)
        added.set_defaults(run=run)
        return added

    def on(self, name: str, run: _Run, text: str) -> argparse.ArgumentParser:
        """Add a step of an operation that is open."""
        added = self.step(name, run, text)
        added.add_argument("--op", required=True, metavar="<id>", help="the operation, as `begin` named it")
        return added


def _lint(parser: argparse.ArgumentParser) -> None:
    steps = _Steps(parser)
    steps.step("begin", _lint_begin, "start a lint pass")
    steps.on("detect", _lint_detect, "look for what is wrong, and list it")
    settle = steps.on("apply", _lint_apply, "repair what needs nobody's word; with an option, settle these items")
    how = settle.add_mutually_exclusive_group()
    for option, text in {"--approved": "a person said yes to these", "--rejected": "a person said no to these",
                         "--rejected-for-good": "a person said no, and does not want to hear of it again",
                         "--refresh": "a person wants these questions answered anew",
                         "--fine": "you looked at these, and nothing is wrong"}.items():
        how.add_argument(option, nargs="+", type=int, metavar="<item>", help=text)
    how.add_argument("--repaired", type=int, metavar="<item>", help="the drafts in staging repair this one")
    settle.add_argument("--reason", metavar="<text>", help="why nothing is wrong")
    settle.add_argument("--to", metavar="<page or tag>", help="what takes the place of what goes")
    settle.add_argument("--delete", nargs="+", metavar="<page>", help="which of several answers go")
    settle.add_argument("--accept-partial", action="store_true",
                        help="a person has seen the gaps the citation check found, and agrees")
    steps.on("guidance", _lint_guidance, "add the new lines of a draft to a file in guidance/").add_argument(
        "file", metavar="<file>")
    steps.on("finish", _lint_finish, "write down what the pass came to, and end it")


def _batch(parser: argparse.ArgumentParser) -> None:
    steps = _Steps(parser)
    begin = steps.step("run", _batch_run, "ingest every source without a page, each in a Claude session of its own")
    begin.add_argument("--detach", action="store_true", help="go on without this terminal")
    begin.add_argument("--name", default="", help=argparse.SUPPRESS)  # by which --detach knows its batch again
    begin.add_argument("--near-focus", nargs="*", metavar="<id>",
                       help="which of the sources are about the focus question; a person says so")
    begin.add_argument("--over-balance", action="store_true",
                       help="a person agrees that more than half of the sources are about the focus question")
    begin.add_argument("--retry-failed", action="store_true",
                       help=f"a person wants another try for sources that failed {record.MAX_FAILURES} times")
    show = steps.step("status", _batch_status, f"show the batch, and which sources wait; exits "
                                               f"{view.STILL_RUNNING} while it runs")
    show.add_argument("--wait", type=float, default=0, metavar="<seconds>",
                      help="wait for the end first, but not longer than this")
    steps.step("stop", _batch_stop, "end the batch that runs")


def _ask(parser: argparse.ArgumentParser) -> None:
    steps = _Steps(parser)
    steps.step("start", _ask_start, "ask a question, which comes on standard input; prints its id").add_argument(
        "--audit", default="", metavar="<id>", help="the audit that it is a part of")
    wait = steps.step("wait", _ask_wait, f"wait for the answer; exits {view_ask.STILL_RUNNING} if it is not there yet")
    show = steps.step("show", _ask_show, "show how far a question is, or its answer")
    work = steps.step("work", _ask_work, "answer a question that is written down; `ask start` starts this itself")
    for step in (wait, show, work):
        step.add_argument("ask", metavar="<id>")
    wait.add_argument("--seconds", type=float, default=view_ask.WAIT_SECONDS, metavar="<seconds>",
                      help="not longer than this")
    show.add_argument("--attempts", action="store_true", help="show the drafts that were sent back")


def _audit(parser: argparse.ArgumentParser) -> None:
    steps = _Steps(parser)
    steps.step("init", _audit_init, "begin an audit; prints its id and its folder")
    evidence = steps.step("evidence", _audit_evidence, "look at the answers it got; prints what may be cited")
    for step in (evidence, steps.step("validate", _audit_validate, "check the report"),
                 steps.step("check-answer", _audit_answer, "check the report, and the answer made from it"),
                 steps.step("render", _audit_render, "check both once more, and make a page of them")):
        step.add_argument("audit", metavar="<id>")


def _queue(parser: argparse.ArgumentParser) -> None:
    steps = _Steps(parser)
    steps.step("list", _queue_list, "list the verified answers that wait to be filed")
    steps.step("show", _queue_show, "show one of them").add_argument("id", metavar="<id>")
    drop = steps.step("drop", _queue_drop, "take one out, without filing it")
    drop.add_argument("id", metavar="<id>")
    drop.add_argument("--reason", required=True, metavar="<text>")


def _operations(op: argparse.ArgumentParser) -> None:
    all_steps = _Steps(op)
    steps, step, on = all_steps.parsers, all_steps.step, all_steps.on
    begin = steps.add_parser("begin", help="start an operation", description="start an operation")
    kinds = begin.add_subparsers(dest="kind", required=True, metavar="<kind>")
    new = kinds.add_parser("ingest", help="turn a source into pages", description="turn a source into pages")
    new.add_argument("source", metavar="<file in raw/, or its id>")
    new.set_defaults(run=_begin_ingest)
    text = "file an answer; the question comes on standard input"
    kinds.add_parser("query", help=text, description=text).set_defaults(run=_begin_query)
    text = "file an answer that waits in the queue, as it is"
    queued = kinds.add_parser("file", help=text, description=text)
    queued.add_argument("--queue", required=True, metavar="<id>")
    queued.set_defaults(run=_begin_file)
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
    _commands(parser)
    return parser


def _commands(parser: argparse.ArgumentParser) -> None:
    commands = parser.add_subparsers(dest="command", required=True, metavar="<command>")

    def command(name: str, run: Callable[[argparse.Namespace], int | None], text: str) -> argparse.ArgumentParser:
        added = commands.add_parser(name, help=text, description=text)
        added.set_defaults(run=run)
        return added

    _init_options(command("init", _init, "set up a wiki for the project in this folder"))
    newer = command("upgrade", _upgrade, "bring the files of the tool in this wiki to the version of this command")
    newer.add_argument("--with-project", action="store_true",
                       help="also set up the project's side, for a wiki that was made without it")
    gone = command("uninstall", _uninstall, "take out what the tool wrote; sources, pages and your changes stay")
    gone.add_argument("--yes", action="store_true", help="do it without asking")
    gone.add_argument("--dry-run", action="store_true", help="show the plan and stop")
    old = command("adopt", _adopt, "copy the pages of an older wiki into this one, which has to be empty")
    old.add_argument("folder", metavar="<folder>", help="the folder of the older wiki; it is only read")
    old.add_argument("--dry-run", action="store_true", help="say what would be taken over and what not, and stop")
    more = command("add", _add, "copy files or web pages into raw/ as sources")
    more.add_argument("source", nargs="+", metavar="<file or address>")
    more.add_argument("--different", action="store_true",
                      help="it looks like a source that is there already, but a person checked that it is another one")
    now = command("status", _status, "say what is in the wiki and what is open")
    now.add_argument("--session", action="store_true", help="for the start of a Claude session: never fails")
    command("locks", _locks, "say who works on the wiki right now, since when, and how that ends")
    _view_options(command("view", _view, "open a read-only local web viewer using .obsidian/ graph settings"))
    then = command("history", _history, "say how a page came to be, and what was done in the wiki")
    then.add_argument("name", nargs="?", metavar="<page, source or id>", help="without it: the last steps")
    then.add_argument("--last", type=int, default=20, metavar="<n>", help="how many steps to show (20)")
    check = command("doctor", _doctor, "check everything the wiki depends on")
    check.add_argument("--no-claude", action="store_true", help="do not start a Claude session (it uses your plan)")
    command("recover", _recover, "undo a write that a crash left unfinished")
    text = "the steps of an ingest, and of filing an answer"
    _operations(commands.add_parser("op", help=text, description=text))
    text = "the steps of a lint pass, which finds and repairs what went wrong over time"
    _lint(commands.add_parser("lint", help=text, description=text))
    text = "ingest many sources, one after the other"
    _batch(commands.add_parser("batch", help=text, description=text))
    text = "ask the wiki a question, and get an answer that was checked"
    _ask(commands.add_parser("ask", help=text, description=text))
    text = "the checked answers that wait to be filed"
    _queue(commands.add_parser("queue", help=text, description=text))
    text = "bring several checked answers together in one report"
    _audit(commands.add_parser("audit", help=text, description=text))
    text = "sign off the sources, so that answers can be filed"
    baseline = commands.add_parser("baseline", help=text, description=text)
    declare = baseline.add_subparsers(dest="step", required=True, metavar="declare").add_parser("declare", help=text)
    declare.set_defaults(run=_declare)
    for name, affirmed in signoff.AFFIRMATIONS.items():
        declare.add_argument(f"--{name.replace('_', '-')}", action="store_true", help=affirmed)
    command("checkpoint", _checkpoint, "say whether the pages still read as neutral").add_argument(
        "--affirmed", choices=["yes", "no"], required=True,
        help="a reader who does not know the focus question cannot guess it from the pages about the sources")
    _guard_options(command("guard", _guard, "answer the hooks of Claude Code; nothing for people"))


def _init_options(new: argparse.ArgumentParser) -> None:
    new.add_argument("--dir", default=init.DEFAULT_FOLDER, metavar="<name>", help="the wiki's folder in the project")
    new.add_argument("--name", metavar="<name>", help="what the wiki is called")
    new.add_argument("--vault-only", action="store_true", help="only the wiki, nothing for the project's sessions")
    new.add_argument("--yes", action="store_true", help="write the files without asking, and send nothing to Claude")
    new.add_argument("--no-align", action="store_true", help="do not offer to let Claude propose what the wiki is for")
    new.add_argument("--dry-run", action="store_true", help="show the plan and stop")


def _view_options(view: argparse.ArgumentParser) -> None:
    view.add_argument("--host", default="127.0.0.1", metavar="<host>", help="interface to bind (127.0.0.1)")
    view.add_argument("--port", type=int, default=0, metavar="<port>", help="port to listen on (0 picks a free port)")
    view.add_argument("--no-open", action="store_true", help="do not open the browser automatically")


def _guard_options(guard: argparse.ArgumentParser) -> None:
    guard.add_argument("--project", action="store_true", help="for a session of the project around the wiki")
    guard.add_argument("--after", action="store_true", help="look what the command that just ran has changed")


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
