"""What a verifier said about the drafts of an operation, and where it is kept until the operation ends."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from llm_wiki import state
from llm_wiki.errors import WikiError
from llm_wiki.log import one_line
from llm_wiki.paths import Vault
from llm_wiki.rules import VERIFIERS
from llm_wiki.state import Operation

CRITICAL, MINOR = "critical", "minor"
FINDING_FIELDS = ("severity", "page", "problem", "evidence")


@dataclass(frozen=True)
class Verdict:
    agent: str
    verdict: str
    findings: list[dict[str, str]] = field(default_factory=list)
    model: str = ""

    @property
    def blocks(self) -> bool:
        return self.verdict == VERIFIERS[self.agent].bad

    def __str__(self) -> str:
        return "\n".join([f"{self.agent}: {self.verdict}", *map(in_words, self.findings)])


def in_words(finding: Mapping[str, str]) -> str:
    place = f"{finding['page']}: " if finding["page"] else ""
    evidence = f"\n  evidence: {finding['evidence']}" if finding["evidence"] else ""
    return f"- {finding['severity']}: {place}{finding['problem']}{evidence}"


def read(agent: str, data: Mapping[str, object], model: str = "") -> Verdict:
    """Check the form of an answer. If the verdict and the findings do not fit together, the stricter one counts."""
    verifier = VERIFIERS[agent]
    verdict, findings = data.get("verdict"), data.get("findings")
    if verdict not in verifier.verdicts or not isinstance(findings, list) or not all(
        isinstance(finding, dict) and set(finding) == set(FINDING_FIELDS)
        and all(isinstance(value, str) for value in finding.values())
        and finding["severity"] in {CRITICAL, MINOR} for finding in findings
    ):
        raise ValueError("an answer that does not have the form it was asked for")
    if verdict == verifier.bad and not findings:
        raise ValueError(f"{verdict} without saying why")
    if any(finding["severity"] == CRITICAL for finding in findings):
        verdict = verifier.bad
    elif findings and verdict == verifier.good:
        verdict = verifier.small
    return Verdict(agent, str(verdict), [{name: one_line(text) for name, text in finding.items()}
                                         for finding in findings], model)


def folder(vault: Vault, op_id: str) -> Path:
    return vault.staging(op_id).parent / "verdicts"


def save(vault: Vault, op_id: str, digest: str, said: Verdict) -> None:
    state.replace_file(folder(vault, op_id) / f"{said.agent}-{digest[:12]}.json", state.dump_json(vars(said)))


def load(vault: Vault, operation: Operation, agent: str, digest: str) -> Verdict | None:
    """Return a verdict that was written down, or None if it is not there in one piece.

    The record of the operation counts, as it does for the commit. If it holds a stricter verdict than the file, the
    text of that one is lost.
    """
    recorded = operation.verdicts.get(f"{agent} {digest}")
    try:
        data = state.load_object(folder(vault, operation.id) / f"{agent}-{digest[:12]}.json")
        found = read(agent, data, str(data.get("model") or "")) if recorded and data.get("agent") == agent else None
    except (WikiError, ValueError):
        return None
    order = VERIFIERS[agent].verdicts
    return found if found and recorded and order.index(found.verdict) >= order.index(recorded) else None


def lost(agent: str, before: str, now: str) -> dict[str, str]:
    """Return a finding for a verdict nobody can read any more, and that was not given a second time."""
    return {"severity": CRITICAL if before == VERIFIERS[agent].bad else MINOR, "page": "", "evidence": "",
            "problem": f"the first verdict on these drafts was {before}, and its text is lost. Asked again, the "
                       f"verifier said {now}, but the stricter verdict counts until the drafts change"}


def for_history(vault: Vault, operation: Operation, digest: str, said: Mapping[str, str | None]) -> dict[str, object]:
    """Return what the chain of custody keeps of the checks: who said what about the drafts that go live."""
    if not said:
        return {}
    texts = [text for agent in said if (text := load(vault, operation, agent, digest))]
    findings = [{"agent": text.agent, **finding} for text in texts for finding in text.findings]
    lost = sorted(set(said) - {text.agent for text in texts})
    models = {text.agent: text.model for text in texts if text.model}
    return {"verdicts": dict(said), **({"models": models} if models else {}),
            **({"findings": findings} if findings else {}), **({"lost": lost} if lost else {})}
