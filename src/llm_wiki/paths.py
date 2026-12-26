"""Where everything in a vault is. No other module spells out a file name."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from llm_wiki.errors import WikiError

CONFIG_NAME = "llm-wiki.yaml"
TOOL_FOLDER = ".llm-wiki"
PROGRAM = "llm-wiki.pyz"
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
    def charter(self) -> Path:
        return self.root / "CHARTER.md"

    @property
    def guidance(self) -> Path:
        return self.root / "guidance"

    @property
    def settings(self) -> Path:
        return self.root / ".claude" / "settings.json"

    @property
    def tool(self) -> Path:
        return self.root / TOOL_FOLDER

    @property
    def program(self) -> Path:
        return self.tool / PROGRAM

    @property
    def launcher(self) -> Path:
        return self.tool / "bin" / "llm-wiki"

    @property
    def installed(self) -> Path:
        return self.tool / "installed.json"

    @property
    def profile(self) -> Path:
        return self.tool / "project-profile.json"

    @property
    def backup(self) -> Path:
        return self.tool / "backup"

    @property
    def raw(self) -> Path:
        return self.root / "raw"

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
        """The history. It holds what was found in drafts, so it is not in wiki/, which a project's session may read."""
        return self.root / ".custody" / "ops.jsonl"

    @property
    def history_end(self) -> Path:
        return self.state / "history.json"

    @property
    def op_lock(self) -> Path:
        return self.state / "op-lock.json"

    @property
    def ledger_lock(self) -> Path:
        return self.state / "ledger.lock"

    @property
    def baseline(self) -> Path:
        return self.state / "baseline.json"

    @property
    def guidance_ledger(self) -> Path:
        return self.state / "guidance.json"

    @property
    def seen(self) -> Path:
        """What each session saw after its last command. That is about this computer only, so git ignores it."""
        return self.state / "seen"

    def seen_by(self, session: str) -> Path:
        return self.seen / f"{hashlib.sha256(session.encode('utf-8', 'replace')).hexdigest()[:16]}.json"

    @property
    def queue(self) -> Path:
        return self.state / "queue"

    def queued(self, ask: str) -> Path:
        return self.queue / f"{ask}.json"

    @property
    def queue_drops(self) -> Path:
        return self.state / "queue-drops.log"

    @property
    def asks(self) -> Path:
        return self.root / ".work" / "asks"

    @property
    def audits(self) -> Path:
        return self.root / ".work" / "audits"

    @property
    def batch(self) -> Path:
        return self.root / ".work" / "batch"

    def signs(self, op_id: str) -> Path:
        """Return the file that says how the verifiers of an operation are, while a command waits for them."""
        return self.staging(op_id).parent / "signs.json"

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
    """Return the vault that holds this folder, or else the one vault directly inside it."""
    start = start.resolve()
    for folder in (start, *start.parents):
        if (folder / CONFIG_NAME).is_file():
            return Vault(folder)
    below = sorted(start.glob(f"*/{CONFIG_NAME}"))
    if len(below) == 1:
        return Vault(below[0].parent)
    if below:
        raise WikiError(f"there are several wikis in {start}; go into one of them first: "
                        f"{', '.join(path.parent.name for path in below)}")
    raise WikiError(f"no wiki here: no {CONFIG_NAME} in {start}, in a folder above it, or in one directly inside it")


def own_vault() -> Vault | None:
    """Return the vault this copy of the tool is installed in, or None if it runs from the clone."""
    program = Path(__file__).resolve().parents[1]
    if program.name == PROGRAM and program.parent.name == TOOL_FOLDER:
        return Vault(program.parents[1])
    return None
