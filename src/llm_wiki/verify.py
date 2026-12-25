"""Verifying drafts: judges in sessions of their own read them, and the tool writes down what they say."""

from __future__ import annotations

from collections.abc import Mapping

from llm_wiki import child, ops, pages, protocol, rules, schema, state, tx, verdict
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.ingest import FIGURES, SOURCE_TEXT
from llm_wiki.log import one_line
from llm_wiki.rules import VERIFIERS
from llm_wiki.state import Operation, Wiki
from llm_wiki.verdict import CRITICAL, FINDING_FIELDS, MINOR, Verdict


def run(wiki: Wiki, op_id: str) -> list[Verdict]:
    """Have the drafts judged. A verdict that blocks is one failed round; a judge that gives none is not."""
    vault = wiki.vault
    with tx.writing(vault):
        operation = state.load_operation(vault, op_id)
        files = state.staged_files(vault, op_id)
        digest = state.digest(files)
        if operation.passed.get(ops.VALIDATE) != digest:
            raise RefusedError("run `op validate` first: verifiers only read what has passed the checks")
        own, live = rules.of(operation), pages.files(vault)
        for slug in (name.removesuffix(".md") for name in files if name.endswith(".md")):
            if slug in live and slug not in operation.base:  # it came after the checks, with a `git pull` for example
                raise RefusedError(f"{slug}: {own.taken(operation, slug)}")
        marks = state.staged_marks(vault, op_id)
        # A verdict whose text is lost still counts, and is asked for again.
        agents = [agent for agent in own.judges(files) if verdict.load(vault, operation, agent, digest) is None]
        questions = [child.Question(_prompt(wiki, operation, files, agent), _schema(agent),
                                    wiki.config.models.verifier, agent) for agent in agents]
    # Without the write lock: this takes minutes, and others may add sources meanwhile.
    answers = child.judge_all(vault, questions, seconds=wiki.config.limits.verify_minutes * 60,
                              signs=vault.signs(op_id))
    found, problems, troubles = {}, [], []
    for agent, answer in zip(agents, answers, strict=True):
        try:
            found[agent] = _read(agent, answer, wiki.config.models.verifier)
        except ValueError as error:  # noqa: PERF203 - each answer counts for itself
            problems.append(f"{agent}: {one_line(str(error))}")
            troubles.append(answer.trouble or protocol.BROKEN)
    # The judges read the files themselves, so a change that was taken back counts as well.
    if agents and state.staged_marks(vault, op_id) != marks:
        raise RefusedError("somebody wrote in staging while the verifiers were reading, so nobody knows which text "
                           "they read; run `op validate` and `op verify` again")
    return _record(wiki, op_id, digest, found, problems, trouble=protocol.worst(troubles))


def _record(  # noqa: PLR0913 - it writes down all that came out of one run
    wiki: Wiki, op_id: str, digest: str, found: Mapping[str, Verdict], problems: list[str], *, trouble: str,
) -> list[Verdict]:
    vault = wiki.vault
    with tx.writing(vault) as writer:
        operation = state.load_operation(vault, op_id)  # it can be abandoned by now
        files = state.staged_files(vault, op_id)
        if state.digest(files) != digest:
            raise RefusedError("staging changed while the verifiers were reading, so what they say is about other "
                               "drafts; run `op validate` and `op verify` again")
        verdict.folder(vault, op_id).mkdir(exist_ok=True)
        for agent, new in found.items():
            key, order = f"{agent} {digest}", VERIFIERS[agent].verdicts
            before = operation.verdicts.get(key)
            # Two of these commands can run side by side. The stricter verdict counts.
            if before is None or order.index(new.verdict) >= order.index(before):
                counts = new
            elif verdict.load(vault, operation, agent, digest) is None:
                counts = Verdict(agent, before, [verdict.lost(agent, before, new.verdict), *new.findings], new.model)
            else:
                continue
            verdict.save(vault, op_id, digest, counts)
            operation.verdicts[key] = counts.verdict
        said = [verdict.load(vault, operation, agent, digest) for agent in rules.of(operation).judges(files)]
        everything = [each for each in said if each]
        blocking = [each for each in everything if each.blocks]
        if blocking and operation.passed.get(ops.VERIFY) == digest:
            del operation.passed[ops.VERIFY]
        operation.no_verdict, operation.trouble = "; ".join(problems), trouble
        state.save_operation(vault, operation)
        if problems:
            writer.apply({}, ops.noting(wiki, operation, ops.NO_VERDICT, {"reason": "; ".join(problems)}))
        if blocking:
            ops.fail_round(wiki, writer, operation, RefusedError("\n".join(map(str, everything)) + (
                f"\n{' and '.join(each.agent for each in blocking)} found something that must be repaired "
                f"before the pages can be written. {rules.of(operation).repair}") + (
                f"\nno verdict: {'; '.join(problems)}" if problems else "")), [each.agent for each in blocking])
        if problems:
            raise WikiError(f"no verdict: {'; '.join(problems)}\nThis says nothing about the drafts and is no failed "
                            "round. Run `op verify` again, or later if a usage limit was reached")
        operation.passed[ops.VERIFY] = digest
        state.save_operation(vault, operation)
        return everything


def _schema(agent: str) -> dict[str, object]:
    finding = {
        "type": "object",
        "properties": {
            "severity": {"type": "string", "enum": [CRITICAL, MINOR]},
            "page": {"type": "string", "description": "the file name without .md, or empty"},
            "problem": {"type": "string", "description": "what is wrong, and what would put it right"},
            "evidence": {"type": "string", "description": "the words you read, and in which file"},
        },
        "required": list(FINDING_FIELDS), "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {"verdict": {"type": "string", "enum": list(VERIFIERS[agent].verdicts)},
                       "findings": {"type": "array", "items": finding}},
        "required": ["verdict", "findings"], "additionalProperties": False,
    }


def _read(agent: str, answer: child.Answer, model: str) -> Verdict:
    if answer.data is None:
        raise ValueError(answer.problem or "no answer")
    return verdict.read(agent, answer.data, answer.model or model)


def _prompt(wiki: Wiki, operation: Operation, files: Mapping[str, bytes], agent: str) -> str:
    """Name every file to read. A search from the top of the wiki does not see .work/, and does not say so."""
    staging = wiki.vault.staging(operation.id)
    here = staging.relative_to(wiki.vault.root).as_posix()
    live = pages.files(wiki.vault)
    drafts = [name.removesuffix(".md") for name in sorted(files)
              if name.endswith(".md") and not rules.of(operation).is_extra(name)]
    made = {name.removesuffix(".md") for name in operation.made}
    new = [slug for slug in drafts if slug not in live]
    changed = [slug for slug in drafts if slug in live and slug not in made]
    lines = [f"The drafts are in `{here}/`. Read them there, by path; the live pages are in `wiki/`.", ""]
    if agent == "citation-verifier":
        (slug,) = (slug for slug in drafts if slug.startswith(f"{schema.DERIVED}-"))
        page = pages.decode(slug, files[f"{slug}.md"])
        asked = operation.question or "\n".join(
            section.text.strip() for section in page.sections if section.title == schema.QUESTION)
        lines += [f"The draft to check: `{here}/{slug}.md`", ""]
        lines += ["It is the repair of an answer that is live already, and stays an answer from its day.", ""
                  ] if slug in live else []
        lines += ["The question it answers, word for word:", "", asked]
        return "\n".join(lines)
    about = staging.parent.relative_to(wiki.vault.root).as_posix()
    lines += [f"New pages: {_names(new)}", f"Changed pages: {_names(changed)}",
              f"Pages that only got a line under ## Traces: {_names(sorted(made - {operation.supersedes}))}"]
    if changed or made:
        lines.append("A line under ## Traces that the live page has already stays word for word, also when it is no "
                     "longer right: a new line below it says so. Such an old line is never a finding.")
    if operation.kind == rules.LINT:
        lines.append("The drafts repair pages that are live already, or bring together what they say. There is no text "
                     "of a source here: compare with the live pages, and with the pages of the sources they link to. "
                     "Report as well if a claim is there that none of these pages has.")
        return "\n".join(lines)
    if operation.supersedes in made:
        lines.append(f"The page of the older version, which the tool marked as stale: {operation.supersedes}")
    drawn = [f"`{about}/{FIGURES}/{path.name}`" for path in sorted((staging.parent / FIGURES).glob("*"))]
    lines.append(f"Pages of the source drawn as pictures: {', '.join(drawn) or 'none'}")
    if agent == "coverage-verifier":
        lines += [
            f"What the author decided about every other page, with the reason: `{here}/{rules.DISPOSITIONS}`",
            f"The text of the source: `{about}/{SOURCE_TEXT}`. It can be long; read all of it, in parts if you must.",
        ]
    else:
        lines += ["The new lines under ## Traces are part of what a reader sees, so check them as well.",
                  f"The text of the source, to compare a wording with: `{about}/{SOURCE_TEXT}`"]
    return "\n".join(lines)


def _names(slugs: list[str]) -> str:
    return ", ".join(slugs) or "none"
