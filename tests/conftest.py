"""A small wiki in a temporary folder, new for every test."""

from __future__ import annotations

from pathlib import Path

import pytest

from llm_wiki import state
from llm_wiki.state import Wiki

CONFIG = "wiki_format: 1\nname: Bread\ntimezone: Asia/Tokyo\n"
SOURCE = "source-lee2020-sourdough"
YEAST = "entity-2026-01-02-yeast"
PROOFING = "concept-2026-01-02-proofing"
DERIVED = "derived-2026-01-03-why-bread-rises"
SECTIONS = {
    "source": ("Summary", "Content", "Traces"),
    "derived": ("Question", "Factual grounding", "Synthesis", "Caveats"),
}


def page(slug: str, *, body: str = "", extra: str = "", drop: str = "", **fields: str) -> str:
    """Return a correct page. Fields replace the usual ones, `drop` removes one, `body` goes into section two."""
    kind = slug.split("-", maxsplit=1)[0]
    front = {
        "type": kind,
        "created": "2026-01-02T10:00:00+09:00",
        "updated": "2026-01-02T10:00:00+09:00",
        "index_summary": f"About {slug}",
        "sources": "[]" if kind == "source" else f'["[[{SOURCE}]]"]',
        "tags": "[bread]",
        **fields,
    }
    front.pop(drop, None)
    names = SECTIONS.get(kind, ("Summary", "Across sources", "Traces"))
    text = "".join(f"\n## {name}\n{body if number == 1 else ''}\n" for number, name in enumerate(names))
    return "---\n" + "".join(f"{key}: {value}\n" for key, value in front.items()) + f"{extra}---\n# Title\n{text}"


@pytest.fixture
def wiki(tmp_path: Path) -> Wiki:
    root = tmp_path / "wiki-vault"
    (root / "wiki" / "derived").mkdir(parents=True)
    (root / "llm-wiki.yaml").write_text(CONFIG, encoding="utf-8")
    opened = state.open_wiki(root)
    for slug in (SOURCE, YEAST, DERIVED):
        opened.vault.page(slug).write_text(page(slug), encoding="utf-8")
    return opened
