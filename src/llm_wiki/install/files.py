"""Every file an installation consists of, made from template/ and the settings."""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from llm_wiki import __version__, config, index, log, schema, sources
from llm_wiki.config import Config
from llm_wiki.errors import WikiError
from llm_wiki.install import bundle
from llm_wiki.paths import CONFIG_NAME, PROGRAM, TOOL_FOLDER
from llm_wiki.state import dump_json, sha256

TEMPLATES = Path(__file__).resolve().parents[3] / "template"
LAUNCHER = f"{TOOL_FOLDER}/bin/llm-wiki"
INSTALLED = f"{TOOL_FOLDER}/installed.json"
RULE = ".claude/rules/llm-wiki.md"
SETTINGS = ".claude/settings.json"
_YOURS = re.compile(r"CHARTER\.md|guidance/.+|\.obsidian/.+|raw/.*|wiki/.*|" + re.escape(CONFIG_NAME))
_SLOT = re.compile(r"\{\{([a-z_]+)\}\}")
# Extra page types take the free colours in the order they stand in the settings, so adding one changes no other.
_COLOURS = {"derived": 0xE74C3C, "source": 0x4A90E2, "methodology": 0x16A085, "concept": 0x9B59B6, "entity": 0xE67E22}
_FREE_COLOURS = (0xF1C40F, 0x2ECC71, 0xE84393, 0x00CEC9, 0x95A5A6, 0xA0522D, 0x6C5CE7, 0xB8E994)


@dataclass(frozen=True)
class Installation:
    vault: dict[str, bytes]  # paths inside the vault
    project: dict[str, bytes]  # paths inside the project; empty for a vault that stands alone

    @staticmethod
    def is_program(path: str) -> bool:
        return path == LAUNCHER


def settings_text(name: str) -> str:
    """Return a new llm-wiki.yaml."""
    return _fill((_folder("vault") / CONFIG_NAME).read_text(encoding="utf-8"),
                 {"name": json.dumps(name, ensure_ascii=False)})


def render(settings: str, folder: str, today: str, *, with_project: bool) -> Installation:
    """Return all files. `folder` is the name of the vault's folder in the project."""
    options = config.parse(settings)
    command = shlex.quote(f"{folder}/{LAUNCHER}")
    slots = {"name": options.name, "folder": folder, "command": command, "today": today, "kinds": _kinds(options),
             "author": options.models.author, "verifier": options.models.verifier,
             "types": ", ".join(f"`{kind.name}`" for kind in options.types)}
    vault = {CONFIG_NAME: settings.encode()}
    for path, text in _templates("vault").items():
        if path != CONFIG_NAME:
            vault[path] = _fill(text, slots).encode()
    graph = dump_json(_graph(options))
    vault |= {
        ".obsidian/graph.default.json": graph,
        ".obsidian/graph.json": graph,
        "wiki/index.md": index.render({}, schema.build(options)).encode(),
        "wiki/log.md": log.TITLE.encode(),
        "raw/.gitkeep": b"",
        "wiki/derived/.gitkeep": b"",
        # From the start, so that a missing one means damage.
        "wiki/.state/sources.json": sources.dump([]),
        "wiki/.state/pages.json": dump_json({}),
        f"{TOOL_FOLDER}/{PROGRAM}": bundle.build(),
    }
    ours = _templates("project") if with_project else {}
    project = {path: _fill(text, slots).encode() for path, text in ours.items()}
    vault[INSTALLED] = dump_json({
        "version": __version__,
        "settings": written_settings(options),
        "managed": {path: sha256(data) for path, data in vault.items() if not _YOURS.fullmatch(path)},
        "project": {path: sha256(data) for path, data in project.items()},
        # What must stay in the settings files, so that doctor sees when a rule is gone.
        "deny": {side: json.loads(contents[SETTINGS])["permissions"]["deny"]
                 for side, contents in (("vault", vault), ("project", project)) if contents},
        "guard": {side: json.loads(contents[SETTINGS])["hooks"]["PreToolUse"]
                  for side, contents in (("vault", vault), ("project", project)) if contents},
        "guidance": {path: {"sha256": sha256(data), "bytes": len(data), "lines": data.count(b"\n")}
                     for path, data in vault.items() if path.startswith("guidance/")},
    })
    return Installation(vault, project)


def written_settings(options: Config) -> dict[str, object]:
    """Return the settings that are written into managed files, in the form installed.json holds them."""
    return {
        "name": options.name,
        "types": [{"name": kind.name, "heading": kind.heading} for kind in options.types],
        "models": vars(options.models),
    }


def _folder(side: str) -> Path:
    folder = TEMPLATES / side
    if not folder.is_dir():
        raise WikiError("this copy of llm-wiki has no templates, because it is the one inside a wiki. Use the "
                        "`llm-wiki` command of the installation itself")
    return folder


def _templates(side: str) -> dict[str, str]:
    folder = _folder(side)
    # Files for git have another name here: a real .gitignore would work in this repository too.
    return {path.relative_to(folder).as_posix().replace("dot-git", ".git"): path.read_text(encoding="utf-8")
            for path in sorted(folder.rglob("*")) if path.is_file()}


def _fill(text: str, slots: Mapping[str, str]) -> str:
    return _SLOT.sub(lambda match: slots[match[1]], text)


def _kinds(options: Config) -> str:
    """Return the table of page types for CLAUDE.md. It comes from the schema the checks use."""
    rows = ["| Type | File name | Sections, in this order | Optional fields |", "|---|---|---|---|"]
    for kind in schema.build(options).kinds:
        where = "wiki/derived/" if kind.type == schema.DERIVED else "wiki/"
        optional = ", ".join(f"`{name}`" for name in sorted(kind.optional | kind.marks))
        rows.append(f"| `{kind.type}` | `{where}{kind.slug_form}.md` | {', '.join(kind.sections)} | {optional} |")
    return "\n".join(rows)


def _graph(options: Config) -> dict[str, object]:
    free = iter(_FREE_COLOURS * (1 + len(options.types) // len(_FREE_COLOURS)))
    groups = []
    for kind in schema.build(options).kinds:
        folder = r"wiki\/derived\/" if kind.type == schema.DERIVED else r"wiki\/"
        # The date keeps `concept` from catching the pages of a type `concept-map`.
        behind = "" if kind.type == schema.SOURCE else r"\d{4}-"
        colour = _COLOURS.get(kind.type) or next(free)
        groups.append({"query": f"path:/^{folder}{kind.type}-{behind}/", "color": {"a": 1, "rgb": colour}})
    return {
        # Only pages: no index, no log, and nothing outside wiki/.
        "search": r"path:/^wiki\// -path:/^wiki\/(index|log)\.md$/",
        "showTags": False, "showAttachments": False, "hideUnresolved": False, "showOrphans": True,
        "colorGroups": groups,
        "showArrow": False, "textFadeMultiplier": -1.0, "nodeSizeMultiplier": 0.95, "lineSizeMultiplier": 0.5,
        "centerStrength": 0.18, "repelStrength": 18, "linkStrength": 0.95, "linkDistance": 250,
    }
