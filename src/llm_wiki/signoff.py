"""What only a person can say about a wiki: that its sources were chosen fairly, and that its pages read as neutral."""

from __future__ import annotations

import os
import re
from pathlib import Path

from llm_wiki import clock, log, pages, sources, state, tx
from llm_wiki.errors import RefusedError, WikiError
from llm_wiki.paths import Vault
from llm_wiki.state import Wiki
from llm_wiki.tx import Change

INGESTS_BETWEEN = 10
AFFIRMATIONS = {
    "rules_written_first": "the rules for choosing sources were written down before the sources were chosen",
    "rules_followed": "the sources were chosen by those rules",
    "reads_neutral": "the pages about the sources read as a neutral summary",
}
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_HEADING = re.compile(r" {0,3}##[ \t]+(.*?)[ \t#]*")
_NOTHING = {"", "none", "none yet", "not yet", "nothing", "nothing yet", "no", "n a", "tbd", "todo", "to do",
            "to be decided"}


def _sections(text: str) -> dict[str, str]:
    """Return heading in small letters -> what a person wrote below it. Comments are the tool's hints, no answer."""
    found: dict[str, str] = {}
    title = ""
    for line in _COMMENT.sub("", text).split("\n"):
        if match := _HEADING.fullmatch(line):
            title, _, behind = match[1].partition(":")
            title = title.strip().casefold()
            found[title] = behind.strip()
        elif not re.match(r" {0,3}#{1,6}[ \t]", line):
            found[title] = f"{found.get(title, '')}\n{line}"
    return {name: body.strip() for name, body in found.items()}


def _written(path: Path) -> dict[str, str]:
    """Return the sections of a file in which a person wrote something. `None yet` and `TBD` are not something."""
    text = (state.read_bytes(path) or b"").decode("utf-8-sig", "replace")  # some editors put a mark in front
    return {title: body for title, body in _sections(text).items()
            if " ".join(re.sub(r"[\W_]+", " ", body).split()).casefold() not in _NOTHING}


def focus_question(vault: Vault) -> str | None:
    return _written(vault.charter).get("focus question")


def filing_refusal(wiki: Wiki) -> str | None:
    """Return why no answer may be filed yet, or None."""
    if wiki.config.baseline == "none" or baseline_declared(wiki.vault):
        return None
    return "not permitted (pre-baseline)"


def baseline_declared(vault: Vault) -> str | None:
    """Return when the sources were signed off, or None. A damaged record is an error: nobody can say what it held."""
    if not os.path.lexists(vault.baseline):
        return None
    declared = state.load_object(vault.baseline).get("declared")
    try:
        clock.parse(declared, "UTC")
    except ValueError as error:
        raise WikiError(f"{vault.baseline} is damaged: it does not say when the sources were signed off") from error
    return str(declared)


def declare_baseline(wiki: Wiki, affirmed: dict[str, bool]) -> int:
    """Record that a person signs off the sources. Returns how many."""
    vault = wiki.vault
    if missing := [f"{text} (--{name.replace('_', '-')})" for name, text in AFFIRMATIONS.items()
                   if not affirmed.get(name)]:
        raise RefusedError(f"a person has to affirm all three; missing: {'; '.join(missing)}")
    if not set(_written(vault.guidance / "selection.md")) - {"changelog"}:
        raise RefusedError("guidance/selection.md says nothing yet besides its headings and hints, so there are no "
                           "rules to sign off")
    with tx.writing(vault) as writer:
        if before := baseline_declared(vault):
            raise RefusedError(f"the baseline was declared already, on {before[:10]}")
        live = pages.files(vault)
        rows = [row for row in sources.load(vault) if row.page in live]
        if not rows:
            raise RefusedError("no source has a page yet, so there is nothing to sign off")
        now = wiki.now()
        record = {"declared": clock.stamp(now), "affirmed": list(AFFIRMATIONS.values()),
                  "sources": [{"id": row.id, "title": row.title, "page": row.page} for row in rows]}
        entry = log.Entry("baseline", "declared", [f"Sources: {log.links([str(row.page) for row in rows])}",
                                                   *(f"Affirmed: {text}" for text in AFFIRMATIONS.values())])
        old, text = state.read_log(vault)
        writer.apply({vault.baseline: Change(None, state.dump_json(record)),
                      vault.log: Change(old, log.append(text, entry, now).encode())})
        return len(rows)


def checkpoint(wiki: Wiki, *, neutral: bool) -> None:
    """Record whether the source pages still hide the focus question from a reader who does not know it."""
    vault = wiki.vault
    if focus_question(vault) is None:
        raise RefusedError("CHARTER.md names no focus question, so there is nothing a page could give away")
    with tx.writing(vault) as writer:
        now, answer = wiki.now(), "yes" if neutral else "no"
        line = {"id": f"{now:%Y%m%d-%H%M%S}", "kind": "checkpoint", "ended": clock.stamp(now), "result": answer}
        (old, text), ledger = state.read_log(vault), state.read_bytes(vault.ops_ledger)
        entry = log.Entry("checkpoint", f"reads as neutral: {answer}")
        writer.apply({vault.log: Change(old, log.append(text, entry, now).encode()),
                      vault.ops_ledger: Change(ledger, state.with_result(ledger, line))})


def ingests_since_checkpoint(vault: Vault) -> tuple[int, bool]:
    """Return how many sources were ingested since the last one, and whether a batch was among them."""
    count, batch = 0, False
    for record in state.read_results(vault):
        if record.get("kind") == "checkpoint":
            count, batch = 0, False
        elif record.get("kind") == "ingest" and record.get("result") == "committed":
            count += 1
        elif record.get("kind") == "batch" and record.get("ingested"):
            batch = True
    return count, batch


def checkpoint_due(wiki: Wiki) -> bool:
    count, batch = ingests_since_checkpoint(wiki.vault)
    return focus_question(wiki.vault) is not None and (batch or count >= INGESTS_BETWEEN)
