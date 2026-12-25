"""Gives every value of a name in a Python program a name of its own, for `code.py`.

`p = 'a'; use(p); p = 'b'` becomes `p1 = 'a'; use(p1); p2 = 'b'`. Where a name can have one of several values, it gets a
name that stands for all of them. Whoever reads the program then need not care about order, functions and loops.
Names whose life is harder to follow (see `_shared`) keep one name for all their values.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Iterator, Sequence

_SIGN = "\5"  # stands in no name that a program can have
_Now = dict[str, frozenset[str]]  # the values a name can have at a place, by their new names
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_LISTS = (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)
_READS = {"open", "ZipFile", "TarFile", "GzipFile", "TemporaryDirectory", "NamedTemporaryFile", "scandir"}


def rename(tree: ast.Module) -> dict[str, list[str]]:
    """Change the names in a program. Return the names that stand for several others, with those."""
    namer = _Namer(tree)
    namer.block(tree.body, {}, _Scope(None))
    namer.functions()
    return namer.several


def first_name(arg: ast.arg) -> str:
    """Return the name of a parameter as the program has it."""
    return arg.arg.partition(_SIGN)[0]


class _Scope:
    """A function, or the program itself, with all values its names ever get."""

    def __init__(self, around: _Scope | None) -> None:
        self.around = around
        self.values: dict[str, set[str]] = {}

    def of(self, name: str) -> frozenset[str] | None:
        found = self.values.get(name)
        return frozenset(found) if found else self.around.of(name) if self.around else None


class _Namer:
    def __init__(self, tree: ast.Module) -> None:
        self.shared = _shared(tree)
        self.several: dict[str, list[str]] = {}
        self.count = 0
        # The bodies of functions come last: they see all values the names around them ever get.
        self.later: list[tuple[ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda | ast.GeneratorExp, _Scope]] = []

    def functions(self) -> None:
        while self.later:
            function, around = self.later.pop(0)
            scope, now = _Scope(around), _Now()
            if isinstance(function, ast.GeneratorExp):
                self.reads(function, now, around)
                continue
            given = function.args
            for arg in (*given.posonlyargs, *given.args, *given.kwonlyargs, given.vararg, given.kwarg):
                if arg is not None and arg.arg not in self.shared:
                    old = arg.arg
                    arg.arg = self._new(old, scope)
                    now[old] = frozenset({arg.arg})
            if isinstance(function, ast.Lambda):
                self.reads(function.body, now, scope)
            else:
                self.block(function.body, now, scope)

    def _new(self, name: str, scope: _Scope) -> str:
        self.count += 1
        new = f"{name}{_SIGN}{self.count}"
        scope.values.setdefault(name, set()).add(new)
        return new

    def block(self, body: Sequence[ast.stmt], now: _Now, scope: _Scope) -> None:
        for statement in body:
            self._statement(statement, now, scope)

    def _statement(  # noqa: C901, PLR0912 - one step per kind of statement
        self, node: ast.stmt, now: _Now, scope: _Scope,
    ) -> None:
        if isinstance(node, _FUNCTIONS):
            for default in (*node.decorator_list, *node.args.defaults, *node.args.kw_defaults):
                self.reads(default, now, scope)
            self.later.append((node, scope))
        elif isinstance(node, ast.ClassDef):
            for part in (*node.decorator_list, *node.bases, *node.keywords):
                self.reads(part, now, scope)
            self.block(node.body, dict(now), scope)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            if isinstance(node.value, ast.GeneratorExp):  # it does its work when somebody asks for it
                self.reads(node.value.generators[0].iter, now, scope)
                self.later.append((node.value, _Inside(scope, now)))
            else:
                self.reads(node.value, now, scope)
            for target in node.targets if isinstance(node, ast.Assign) else [node.target] if node.value else []:
                self._store(target, now, scope)
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
            self._loop(node, now, scope)
        elif isinstance(node, ast.If):
            self.reads(node.test, now, scope)
            other = dict(now)
            self.block(node.body, now, scope)
            self.block(node.orelse, other, scope)
            _join(now, other)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            sure = True
            for item in node.items:
                self.reads(item.context_expr, now, scope)
                called = getattr(item.context_expr, "func", None)
                sure = sure and getattr(called, "id", getattr(called, "attr", "")) in _READS
                if item.optional_vars is not None:
                    self._store(item.optional_vars, now, scope)
            middle = self._perhaps(node.body, now, scope)
            if not sure:  # such as suppress(): the lines in it can end anywhere
                _join(now, middle)
        elif isinstance(node, ast.Try) or type(node).__name__ == "TryStar":
            self._try(node, now, scope)  # type: ignore[arg-type]
        else:
            self.reads(node, now, scope)

    def _perhaps(self, body: Sequence[ast.stmt], now: _Now, scope: _Scope) -> _Now:
        """Follow lines, and return what holds if they end somewhere in the middle."""
        before = dict(now)
        self.block(body, now, scope)
        for part in _stores(body):
            if _SIGN in part.id:
                old = part.id.partition(_SIGN)[0]
                before[old] = before.get(old, frozenset()) | {part.id}
        return before

    def _try(self, node: ast.Try, now: _Now, scope: _Scope) -> None:
        broken = self._perhaps(node.body, now, scope)
        ways = []
        for handler in node.handlers:
            way = dict(broken)
            self.reads(handler.type, way, scope)
            ways.append((way, self._perhaps(handler.body, way, scope)))
        ways.append((_Now(), self._perhaps(node.orelse, now, scope)))
        for way, middle in ways:
            _join(now, way)
            if node.finalbody:
                _join(now, middle)
        if node.finalbody:
            _join(now, broken)
        self.block(node.finalbody, now, scope)

    def _loop(self, node: ast.For | ast.AsyncFor | ast.While, now: _Now, scope: _Scope) -> None:
        """Follow a loop. A line in it can see what any other line of it has set in the round before."""
        if not isinstance(node, ast.While):
            self.reads(node.iter, now, scope)
        for part in _stores([*([] if isinstance(node, ast.While) else [node.target]), *node.body]):
            if part.id not in self.shared:
                old = part.id.partition(_SIGN)[0]
                if old == part.id:
                    part.id = self._new(old, scope)
                now[old] = now.get(old, frozenset()) | {part.id}
        after = dict(now)
        if isinstance(node, ast.While):
            self.reads(node.test, now, scope)
        else:
            self._store(node.target, now, scope)
        self.block(node.body, now, scope)
        now.clear()
        now.update(after)
        self.block(node.orelse, now, scope)
        if any(isinstance(part, ast.Break) for part in _own_parts(node.body)):  # then it skips the `else`
            _join(now, after)

    def _store(self, target: ast.expr, now: _Now, scope: _Scope) -> None:
        for part in _own_parts([target]):
            if not isinstance(part, ast.Name) or part.id in self.shared:
                continue
            if isinstance(part.ctx, ast.Store):
                if _SIGN not in part.id:
                    part.id = self._new(part.id, scope)
                now[part.id.partition(_SIGN)[0]] = frozenset({part.id})
            else:
                self._load(part, now, scope)

    def reads(self, node: ast.AST | None, now: _Now, scope: _Scope) -> None:  # noqa: C901 - one step per kind
        """Rename what an expression, or a simple statement, uses."""
        if node is None:
            return
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load):
                self._load(node, now, scope)
        elif isinstance(node, _LISTS):
            inner = dict(now)
            for number, loop in enumerate(node.generators):
                self.reads(loop.iter, now if number == 0 else inner, scope)
                self._store(loop.target, inner, scope)
                for test in loop.ifs:
                    self.reads(test, inner, scope)
            for result in (node.key, node.value) if isinstance(node, ast.DictComp) else (node.elt,):
                self.reads(result, inner, scope)
        elif isinstance(node, ast.Lambda):
            for default in (*node.args.defaults, *node.args.kw_defaults):
                self.reads(default, now, scope)
            self.later.append((node, _Inside(scope, now)))
        else:
            for part in ast.iter_child_nodes(node):
                self.reads(part, now, scope)

    def _load(self, node: ast.Name, now: _Now, scope: _Scope) -> None:
        if node.id in self.shared or _SIGN in node.id:
            return
        values = now.get(node.id) or scope.of(node.id)
        if values:
            names = sorted(values)
            numbers = "|".join(name.partition(_SIGN)[2] for name in names)
            new = names[0] if len(names) == 1 else f"{node.id}{_SIGN}{numbers}"
            if len(names) > 1:
                self.several[new] = names
            node.id = new


class _Inside(_Scope):
    """The place of a lambda, which also sees the names of the comprehension it stands in."""

    def __init__(self, around: _Scope, now: _Now) -> None:
        super().__init__(around)
        self.now = now

    def of(self, name: str) -> frozenset[str] | None:
        found = super().of(name) or frozenset()
        return (found | self.now.get(name, frozenset())) or None


def _join(now: _Now, other: _Now) -> None:
    for name, values in other.items():
        now[name] = now.get(name, frozenset()) | values


def _stores(nodes: Iterable[ast.AST]) -> list[ast.Name]:
    return [part for part in _own_parts(nodes) if isinstance(part, ast.Name) and isinstance(part.ctx, ast.Store)]


def _own_parts(nodes: Iterable[ast.AST]) -> Iterator[ast.AST]:
    """Yield the parts of some lines, but not those of functions, classes and comprehensions in them."""
    todo = list(nodes)
    while todo:
        node = todo.pop()
        yield node
        if not isinstance(node, (*_FUNCTIONS, *_LISTS, ast.ClassDef, ast.Lambda)):
            todo += ast.iter_child_nodes(node)


def _shared(tree: ast.Module) -> set[str]:
    """Return the names that keep one name for all their values."""
    found = set[str]()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            found |= {(name.asname or name.name).partition(".")[0] for name in node.names}
        elif isinstance(node, (*_FUNCTIONS, ast.ClassDef)):
            found.add(node.name)
            if isinstance(node, ast.ClassDef):
                found |= {part.id for part in _own_parts(node.body)
                          if isinstance(part, ast.Name) and not isinstance(part.ctx, ast.Load)}
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            found |= set(node.names)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            found.add(node.name)
        elif isinstance(node, (ast.AugAssign, ast.NamedExpr)) and isinstance(node.target, ast.Name):
            found.add(node.target.id)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Del):
            found.add(node.id)
    return found
