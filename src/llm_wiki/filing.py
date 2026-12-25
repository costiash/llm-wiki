"""Putting an answer from the queue into the wiki, or taking it out of the queue."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass

from llm_wiki import custody, ops, pages, protocol, queue, signoff, state, tx
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.log import one_line
from llm_wiki.state import Operation, Wiki


@dataclass(frozen=True)
class Begun:
    operation: Operation
    page: str
    # Pages it cites that are not as they were when it was verified.
    changed: list[str]


def begin(wiki: Wiki, queued: str) -> Begun:
    """Start to file an answer. The tool writes the draft itself, so nobody has to copy a text by hand."""
    if why := signoff.filing_refusal(wiki):
        raise RefusedError(f"no answers can be filed yet: {why}. A person signs off the sources first, with "
                           "`llm-wiki baseline declare`")
    answer = queue.load(wiki.vault, queued).answer
    live, now = pages.files(wiki.vault), wiki.now()
    slug = answer.draft.slug(f"{now:%Y-%m-%d}", live)
    page = answer.draft.page(answer.question, now, slug)
    changed = [cited for cited, was in sorted(answer.receipt.pages.items())
               if cited not in live or state.sha256(live[cited].read_bytes()) != was]
    operation = ops.begin(wiki, "file", ops.short(answer.question), question=answer.question, queued=queued,
                          drafts={f"{slug}.md": page.text.encode()})
    return Begun(operation, slug, changed)


def drop(wiki: Wiki, queued: str, reason: str) -> str | None:
    """Take an answer out of the queue for good. If it is just being filed, that ends. Return that operation's id."""
    vault, reason = wiki.vault, one_line(reason)
    if not reason:
        raise RefusedError("say why, with --reason; the log of dropped answers keeps it")
    with tx.writing(vault) as writer:
        changes, ended = queue.dropping(wiki, queued, reason), None
        step = custody.step("queue", queued, "dropped", wiki.now(), reason=reason)
        with contextlib.suppress(WikiError):  # a damaged lock is a matter for `op abandon`
            current = state.holder(vault)
            operation = state.load_operation(vault, current.id) if current and current.kind == "file" else None
            if current and operation and operation.queued == queued:
                end, step = ops.closing(wiki, current, protocol.ABANDONED, {
                    "reason": f"dropped: {reason}", **ops.about(wiki, operation)})
                changes |= end
                ended = current.id
        writer.apply(changes, step)
        return ended
