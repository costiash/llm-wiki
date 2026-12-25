"""How the values of one name in a program are told apart."""

from __future__ import annotations

import ast

import pytest

from llm_wiki import scopes


def reads(text: str) -> list[str]:
    """Return for each `use(x)`, from top to bottom, which values of x it can get. "all": they share one name."""
    tree = ast.parse(text)
    scopes.rename(tree)
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "use"]
    names = [node.args[0].id for node in sorted(calls, key=lambda node: node.lineno)
             if isinstance(node.args[0], ast.Name)]
    order = dict[str, str]()  # the values in the order in which the program gives them
    for node in sorted((node for node in ast.walk(tree) if isinstance(node, (ast.Name, ast.arg))),
                       key=lambda node: (node.lineno, node.col_offset)):
        name = node.arg if isinstance(node, ast.arg) else node.id if isinstance(node.ctx, ast.Store) else ""
        if name.startswith("x\5"):
            order.setdefault(name.partition("\5")[2], str(len(order) + 1))
    return ["|".join(sorted(order[one] for one in name.partition("\5")[2].split("|"))) if "\5" in name else "all"
            for name in names]


@pytest.mark.parametrize(("text", "wanted"), [
    ("x = 1\nuse(x)\nx = 2\nuse(x)", ["1", "2"]),
    ("x = 1\nif y:\n    x = 2\nuse(x)", ["1|2"]),
    ("if y:\n    x = 1\nelse:\n    x = 2\n    use(x)\nuse(x)", ["2", "1|2"]),
    ("x = 1\nfor i in y:\n    use(x)\n    x = 2\nuse(x)", ["1|2", "1|2"]),
    ("x = 1\nwhile y:\n    x = 2\n    use(x)", ["2"]),
    ("for x in y:\n    use(x)\nx = 2\nuse(x)", ["1", "2"]),
    ("x = 1\ntry:\n    x = 2\nexcept OSError:\n    use(x)\nuse(x)", ["1|2", "1|2"]),
    ("with y as x:\n    use(x)\nx = 2\nuse(x)", ["1", "2"]),
    ("x = 1\ny = [x for x in z]\nuse(x)", ["1"]),
    ("x = 1\ndef f(x):\n    use(x)\nuse(x)", ["2", "1"]),
    ("x = 1\ndef f():\n    use(x)\nx = 2\nuse(x)", ["1|2", "2"]),
    ("x = 1\ndef f():\n    x = 2\n    use(x)\nuse(x)", ["2", "1"]),
    ("x = 1\nx = x\nuse(x)", ["2"]),
    ("x = 1\ndef f():\n    global x\n    x = 2\nuse(x)", ["all"]),
    ("x = 1\nx += 1\nuse(x)", ["all"]),
    ("import x\nuse(x)\nx = 2\nuse(x)", ["all", "all"]),
    ("for x in y:\n    if z:\n        break\nelse:\n    x = 2\nuse(x)", ["1|2"]),
    ("for x in y:\n    pass\nelse:\n    x = 2\nuse(x)", ["2"]),
    ("with y:\n    x = 1\n    z()\n    x = 2\nuse(x)", ["1|2"]),
    ("with open(y):\n    x = 1\n    z()\n    x = 2\nuse(x)", ["2"]),
    ("try:\n    y\nexcept OSError:\n    pass\nelse:\n    x = 1\n    z()\n    x = 2\nfinally:\n    use(x)", ["1|2"]),
    ("x = 1\ny = (use(x) for z in range(2))\nx = 2\nlist(y)", ["1|2"]),
])
def test_which_values_a_name_can_have(text: str, wanted: list[str]) -> None:
    assert reads(text) == wanted


def test_a_parameter_keeps_its_first_name() -> None:
    tree = ast.parse("def f(x, *, y): pass")
    scopes.rename(tree)
    function = tree.body[0]
    assert isinstance(function, ast.FunctionDef)
    assert [scopes.first_name(arg) for arg in (*function.args.args, *function.args.kwonlyargs)] == ["x", "y"]
