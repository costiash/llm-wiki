"""Reading YAML strictly: no key twice, no aliases, no broken characters, and every failure is a ValueError."""

from __future__ import annotations

import re
from typing import Any, ClassVar

from llm_wiki._vendor import yaml


class _Loader(yaml.SafeLoader):  # type: ignore[misc]
    def compose_node(self, parent: Any, index: Any) -> Any:
        # Nothing here needs them, and a few lines of nested ones grow to gigabytes.
        if self.check_event(yaml.AliasEvent):
            raise ValueError("aliases (*name) are not supported")
        return super().compose_node(parent, index)

    def construct_scalar(self, node: Any) -> Any:
        value = super().construct_scalar(node)
        # "\ud83d\ude00" is one emoji written as two halves. Join them; a lone half is an error.
        return value.encode("utf-16", "surrogatepass").decode("utf-16") if isinstance(value, str) else value

    def construct_mapping(self, node: Any, deep: bool = False) -> Any:  # noqa: FBT001, FBT002 - PyYAML's signature
        seen = set()
        for key, _ in getattr(node, "value", ()):
            name = (key.tag, str(key.value))
            if name in seen:
                raise ValueError(f"the key {key.value!r} is there twice")
            seen.add(name)
        return super().construct_mapping(node, deep=deep)


class _PlainLoader(_Loader):
    """Reads 1984 and 2024-01-01 as the text that is there."""

    yaml_implicit_resolvers: ClassVar[dict[str, Any]] = {}


class _TextLoader(_Loader):
    """Reads YAML 1.2 as Claude Code does. There `yes` and 12:30 are text, and of two equal keys the last counts.

    A number, `true` or `null` comes out as None.
    """

    yaml_implicit_resolvers: ClassVar[dict[Any, Any]] = {None: [("tag:yaml.org,2002:null", re.compile(
        r"(?:~|null|Null|NULL|true|True|TRUE|false|False|FALSE|[-+]?(?:\d+|\d+\.\d*|\.\d+)(?:[eE][-+]?\d+)?|0o[0-7]+"
        r"|0x[0-9a-fA-F]+|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))?\Z"))]}

    def construct_mapping(self, node: Any, deep: bool = False) -> Any:  # noqa: FBT001, FBT002 - PyYAML's signature
        node.value = list({(key.tag, str(key.value)): (key, value) for key, value in node.value}.values())
        return super().construct_mapping(node, deep=deep)


_TextLoader.add_constructor(None, _TextLoader.construct_scalar)  # `!checks it` is the text `it`


def load(text: str, *, plain: bool = False) -> object:
    """Return the data. With `plain`, every single value is a string."""
    return _load(text, _PlainLoader if plain else _Loader)


def load_text(text: str) -> object:
    """Return the data as Claude Code reads it, with None for every value that is neither text nor a collection."""
    return _load(text, _TextLoader)


def lines_of(text: str, name: str) -> tuple[int, int]:
    """Return the first line of a field in a mapping that `load` can read, and the line behind its value."""
    for key, value in yaml.compose(text, Loader=_Loader).value:
        if key.value == name:
            end = value.end_mark
            return key.start_mark.line, max(key.start_mark.line, end.line - (end.column == 0)) + 1
    raise ValueError(f"there is no field {name}")


def _load(text: str, loader: type[_Loader]) -> object:
    try:
        data: object = yaml.load(text, Loader=loader)  # all of them are SafeLoaders
    except yaml.MarkedYAMLError as error:
        line = f"line {error.problem_mark.line + 1}: " if error.problem_mark else ""
        raise ValueError(f"{line}{error.problem or error.context}") from error
    except RecursionError as error:
        raise ValueError("nested too deeply") from error
    except (yaml.YAMLError, AttributeError, LookupError, TypeError, OverflowError) as error:
        raise ValueError(str(error)) from error
    return data
