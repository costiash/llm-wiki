"""Reading YAML strictly: no key twice, no aliases, no broken characters, and every failure is a ValueError."""

from __future__ import annotations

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


def load(text: str, *, plain: bool = False) -> object:
    """Return the data. With `plain`, every single value is a string."""
    try:
        data: object = yaml.load(text, Loader=_PlainLoader if plain else _Loader)  # both are SafeLoaders
    except yaml.MarkedYAMLError as error:
        line = f"line {error.problem_mark.line + 1}: " if error.problem_mark else ""
        raise ValueError(f"{line}{error.problem or error.context}") from error
    except RecursionError as error:
        raise ValueError("nested too deeply") from error
    except (yaml.YAMLError, AttributeError, LookupError, TypeError, OverflowError) as error:
        raise ValueError(str(error)) from error
    return data
