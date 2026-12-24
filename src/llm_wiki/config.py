"""llm-wiki.yaml: the settings a person may change."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from llm_wiki import clock, yamlio
from llm_wiki.errors import WikiError

WIKI_FORMAT = 1
BASELINES = ("none", "declared")
TYPE_NAME = re.compile(r"[a-z][a-z0-9]*(-[a-z0-9]+)*")
# Time one ingest needs besides its three rounds of verifying.
AUTHORING_MINUTES = 15
# Claude Code stops a command after 30 minutes in a wiki session, and verifying is one command.
MAX_VERIFY_MINUTES = 25


@dataclass(frozen=True)
class PageType:
    name: str
    heading: str


@dataclass(frozen=True)
class Models:
    author: str = "opus"
    verifier: str = "sonnet"


@dataclass(frozen=True)
class Limits:
    ask_minutes: int = 25
    ingest_minutes: int = 60
    verify_minutes: int = 10
    ask_parallel: int = 3


@dataclass(frozen=True)
class Config:
    name: str
    timezone: str = clock.LOCAL
    types: tuple[PageType, ...] = (
        PageType("entity", "Entities"),
        PageType("methodology", "Methodologies"),
        PageType("concept", "Concepts"),
    )
    baseline: str = "none"
    models: Models = field(default_factory=Models)
    limits: Limits = field(default_factory=Limits)
    tag_aliases_ok: tuple[tuple[str, str], ...] = ()


def _mapping(value: object, what: str, allowed: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{what} must be a list of 'key: value' settings")  # noqa: TRY004 - load() catches one type
    unknown = sorted(str(key) for key in value if key not in allowed)
    if unknown:
        raise ValueError(f"{what} has unknown settings: {', '.join(unknown)}")
    return value


def _text(value: object, what: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\n" in value.strip():
        raise ValueError(f"{what} must be one line of text")
    return value.strip()


def _types(value: object) -> tuple[PageType, ...]:
    if not isinstance(value, list):
        raise ValueError("types must be a list")  # noqa: TRY004 - load() catches one type
    types = []
    for item in value:
        entry = _mapping(item, "an entry in types", {"name", "heading"})
        name = _text(entry.get("name"), "the name of a type")
        if not TYPE_NAME.fullmatch(name) or name.split("-")[0] in {"source", "derived"}:
            raise ValueError(f"{name!r} cannot be a type: use lowercase words with hyphens, not starting with "
                             "'source' or 'derived'")
        types.append(PageType(name, _text(entry.get("heading"), f"the heading of {name}")))
    for what, seen in (
        ("name", [kind.name for kind in types]),
        ("heading", ["sources", "derived", *(kind.heading.lower() for kind in types)]),
    ):
        double = sorted({entry for entry in seen if seen.count(entry) > 1})
        if double:
            raise ValueError(f"types uses the same {what} twice: {', '.join(double)}")
    return tuple(types)


def _limits(value: object) -> Limits:
    limits = Limits(**_mapping(value, "limits", set(Limits.__dataclass_fields__)))
    for name, number in vars(limits).items():
        if type(number) is not int or number < 1:
            raise ValueError(f"limits.{name} must be a whole number above 0")
    if limits.verify_minutes > MAX_VERIFY_MINUTES:
        raise ValueError(f"limits.verify_minutes can be at most {MAX_VERIFY_MINUTES}")
    needed = 3 * limits.verify_minutes + AUTHORING_MINUTES
    if limits.ingest_minutes < needed:
        raise ValueError(f"limits.ingest_minutes must be at least {needed}: three rounds of verify_minutes "
                         f"plus {AUTHORING_MINUTES} minutes to write")
    return limits


def _aliases(value: object) -> tuple[tuple[str, str], ...]:
    if not isinstance(value, list):
        raise ValueError("tag_aliases_ok must be a list of tag pairs")  # noqa: TRY004 - load() catches one type
    pairs = []
    for pair in value:
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError("each entry in tag_aliases_ok must be a pair such as [tag-one, tag-two]")
        pairs.append((_text(pair[0], "a tag"), _text(pair[1], "a tag")))
    return tuple(pairs)


def parse(text: str) -> Config:
    """Read the settings; ValueError says what is wrong with them."""
    data = _mapping(yamlio.load(text), "the file", {"wiki_format", *Config.__dataclass_fields__})
    if type(data.get("wiki_format")) is not int or data["wiki_format"] != WIKI_FORMAT:
        raise ValueError(f"wiki_format must be {WIKI_FORMAT}; this version of llm-wiki reads no other")
    settings: dict[str, Any] = {"name": _text(data.get("name"), "name")}
    if "timezone" in data:
        settings["timezone"] = _text(data["timezone"], "timezone")
        clock.zone(settings["timezone"])
    if "types" in data:
        settings["types"] = _types(data["types"])
    if "baseline" in data:
        if data["baseline"] not in BASELINES:
            raise ValueError(f"baseline must be one of: {', '.join(BASELINES)}")
        settings["baseline"] = data["baseline"]
    if "models" in data:
        models = _mapping(data["models"], "models", set(Models.__dataclass_fields__))
        settings["models"] = Models(**{key: _text(value, f"models.{key}") for key, value in models.items()})
    if "limits" in data:
        settings["limits"] = _limits(data["limits"])
    if "tag_aliases_ok" in data:
        settings["tag_aliases_ok"] = _aliases(data["tag_aliases_ok"])
    return Config(**settings)


def load(path: Path) -> Config:
    try:
        if path.is_fifo():
            raise ValueError("it is not a normal file")  # noqa: TRY301 - reading it would wait for ever
        return parse(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise WikiError(f"cannot use {path}: {error}") from error
