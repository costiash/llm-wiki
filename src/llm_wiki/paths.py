"""Where everything in a vault is. No other module spells out a file name."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from llm_wiki.errors import WikiError

CONFIG_NAME = "llm-wiki.yaml"
DERIVED_PREFIX = "derived-"
# Files in wiki/ that are not pages. A page may still link to them.
SYSTEM_PAGES = frozenset({"index", "log"})


@dataclass(frozen=True)
class Vault:
    root: Path

    @property
    def config(self) -> Path:
        return self.root / CONFIG_NAME

    @property
    def wiki(self) -> Path:
        return self.root / "wiki"

    @property
    def derived(self) -> Path:
        return self.wiki / "derived"

    @property
    def index(self) -> Path:
        return self.wiki / "index.md"

    @property
    def log(self) -> Path:
        return self.wiki / "log.md"

    @property
    def state(self) -> Path:
        return self.wiki / ".state"

    @property
    def sources_ledger(self) -> Path:
        return self.state / "sources.json"

    @property
    def pages_ledger(self) -> Path:
        return self.state / "pages.json"

    @property
    def ops_ledger(self) -> Path:
        return self.state / "ops.jsonl"

    @property
    def op_lock(self) -> Path:
        return self.state / "op-lock.json"

    @property
    def ledger_lock(self) -> Path:
        return self.state / "ledger.lock"

    @property
    def transactions(self) -> Path:
        return self.state / "tx"

    @property
    def ops(self) -> Path:
        return self.root / ".work" / "ops"

    @property
    def conflicts(self) -> Path:
        return self.root / ".work" / "conflicts"

    def page(self, slug: str) -> Path:
        return (self.derived if slug.startswith(DERIVED_PREFIX) else self.wiki) / f"{slug}.md"

    def staging(self, op_id: str) -> Path:
        return self.ops / op_id / "staging"


def find_vault(start: Path) -> Vault:
    """Return the vault that holds this folder."""
    start = start.resolve()
    for folder in (start, *start.parents):
        if (folder / CONFIG_NAME).is_file():
            return Vault(folder)
    raise WikiError(f"no wiki here: no {CONFIG_NAME} in {start} or any folder above it")
