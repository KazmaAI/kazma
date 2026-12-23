"""Which fields a file reads from the bound space scope, by its syntax tree.

``tests/test_task_person_gates.py`` refuses a read of a field ``Scope`` does
not have. It used to collect the names assigned from ``current_scope()``
anywhere in a file and then flag every attribute of those names, in every
function: a dict called ``bound`` in another function of
``graph_tool_worker.py`` failed it for ``bound.values()``. It also took any
function called ``current_scope`` for the one of Spaces, and Kazma has two
(``safety.commitment.scope`` has its own, with its own fields).

This follows what a name holds instead: by Python's own scoping rules, in the
order the statements run, joined where branches meet. A name holds a scope
when it may hold one on some path to the read.
"""

from __future__ import annotations

import ast
import dataclasses

__all__ = ["missing_scope_fields", "scope_reads"]

SCOPE_MODULE = "kazma_core.spaces.scope"
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)

#: What a name can hold that leads to a scope.
VALUE, READER, CLASS, MODULE = "a scope", "a function that gives one", "Scope itself", "a module on the way"
#: The functions of the module that return, or bind, the current scope.
_READERS = frozenset({"current_scope", "require_scope", "bind_scope"})

Held = dict[str, tuple[str, str]]  # name -> (kind, the module's dotted name for MODULE)


def _member(module: str, name: str) -> tuple[str, str] | None:
    """What ``from module import name`` binds, when it leads to a scope."""
    if module == SCOPE_MODULE:
        return (READER, "") if name in _READERS else (CLASS, "") if name == "Scope" else None
    dotted = f"{module}.{name}"
    return (MODULE, dotted) if SCOPE_MODULE == dotted or SCOPE_MODULE.startswith(f"{dotted}.") else None


def _join(*paths: Held | None) -> Held:
    """What a name may hold after paths meet; None is a path that never gets there."""
    out: Held = {}
    for held in paths:
        out |= held or {}
    return out


def _ends(body: list[ast.stmt]) -> bool:
    return bool(body) and isinstance(body[-1], (ast.Return, ast.Raise))


class _Reads(ast.NodeVisitor):
    def __init__(self, package: str, held: Held) -> None:
        self.package = package
        self.held = held
        self.found: set[tuple[int, str]] = set()
        #: Function bodies run later: read once the names around them are known.
        self.later: list[tuple[ast.AST, Held]] = []

    # ── what an expression gives ──────────────────────────────────────────

    def gives(self, node: ast.AST | None) -> tuple[str, str] | None:
        if isinstance(node, ast.Name):
            return self.held.get(node.id)
        if isinstance(node, ast.Attribute):
            of = self.gives(node.value)
            return _member(of[1], node.attr) if of and of[0] == MODULE else None
        if isinstance(node, ast.Call):
            called = self.gives(node.func)
            return (VALUE, "") if called and called[0] in (READER, CLASS) else None
        if isinstance(node, ast.NamedExpr):
            return self.gives(node.value)
        if isinstance(node, ast.IfExp):
            return self.gives(node.body) or self.gives(node.orelse)
        if isinstance(node, ast.BoolOp):
            return next((g for v in node.values if (g := self.gives(v))), None)
        return None

    def is_scope(self, node: ast.AST) -> bool:
        given = self.gives(node)
        return given is not None and given[0] == VALUE

    # ── reads ─────────────────────────────────────────────────────────────

    def _read(self, line: int, name: str) -> None:
        if not name.startswith("__"):
            self.found.add((line, name))

    def visit_Attribute(self, node: ast.Attribute) -> None:
        self.visit(node.value)
        if self.is_scope(node.value):
            self._read(node.lineno, node.attr)

    def visit_Call(self, node: ast.Call) -> None:
        self.generic_visit(node)
        if (isinstance(node.func, ast.Name) and node.func.id == "getattr" and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant) and self.is_scope(node.args[0])):
            self._read(node.lineno, str(node.args[1].value))

    # ── what binds a name ─────────────────────────────────────────────────

    def bind(self, target: ast.AST, given: tuple[str, str] | None, value: ast.AST | None = None) -> None:
        if isinstance(target, ast.Name):
            if given:
                self.held[target.id] = given
            else:
                self.held.pop(target.id, None)
        elif isinstance(target, ast.Starred):
            self.bind(target.value, None)
        elif isinstance(target, (ast.Tuple, ast.List)):
            pairs = value.elts if isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(target.elts) else None
            each = [self.gives(v) for v in pairs] if pairs else [None] * len(target.elts)
            for one, got in zip(target.elts, each, strict=True):
                self.bind(one, got)
        else:
            self.visit(target)

    def visit_Assign(self, node: ast.Assign) -> None:
        self.visit(node.value)
        given = self.gives(node.value)
        for target in node.targets:
            self.bind(target, given, node.value)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None:
            self.visit(node.value)
            self.bind(node.target, self.gives(node.value))

    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
        self.visit(node.value)
        self.bind(node.target, self.gives(node.value))

    def visit_Delete(self, node: ast.Delete) -> None:
        for target in node.targets:
            self.bind(target, None)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            dotted = alias.name if alias.asname else alias.name.split(".")[0]
            head, _, tail = dotted.rpartition(".")
            top = (MODULE, dotted) if SCOPE_MODULE.startswith(f"{dotted}.") else None
            self.bind(ast.Name(alias.asname or dotted), _member(head, tail) if head else top)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        module = node.module or ""
        if node.level:
            parents = self.package.split(".")[: len(self.package.split(".")) - node.level + 1]
            module = ".".join([*parents, *([module] if module else [])])
        for alias in node.names:
            self.bind(ast.Name(alias.asname or alias.name), _member(module, alias.name))

    # ── what runs, in which order ─────────────────────────────────────────

    def run(self, body: list[ast.stmt], held: Held) -> Held | None:
        """What names hold after *body*, or None when it returns or raises."""
        self.held = dict(held)
        for stmt in body:
            self.visit(stmt)
        return None if _ends(body) else self.held

    def visit_If(self, node: ast.If) -> None:
        self.visit(node.test)
        before = self.held
        self.held = _join(self.run(node.body, before), self.run(node.orelse, before))

    def _loop(self, node: ast.For | ast.AsyncFor | ast.While, target: ast.AST | None) -> None:
        before = self.held
        for _ in range(2):  # the second pass sees what the first one bound
            self.held = dict(before)
            if target is not None:
                self.bind(target, None)
            else:
                self.visit(node.test)
            before = _join(before, self.run(node.body, self.held))
        self.held = _join(before, self.run(node.orelse, before))

    def visit_For(self, node: ast.For | ast.AsyncFor) -> None:
        self.visit(node.iter)
        self._loop(node, node.target)

    visit_AsyncFor = visit_For

    def visit_While(self, node: ast.While) -> None:
        self._loop(node, None)

    def visit_Try(self, node: ast.Try) -> None:
        before = self.held
        done = self.run(node.body, before)
        broken = _join(before, self.held)  # it may stop at any statement
        ends = [self.run(node.orelse, done) if done is not None else None]
        for handler in node.handlers:
            held = {k: v for k, v in broken.items() if k != handler.name}
            ends.append(self.run(handler.body, held))
        after = _join(*ends)
        # The finally block also runs on the way out of a path that ended.
        self.held = self.run(node.finalbody, _join(after, broken) if node.finalbody else after) or {}

    visit_TryStar = visit_Try

    def visit_With(self, node: ast.With | ast.AsyncWith) -> None:
        for item in node.items:
            self.visit(item.context_expr)
            if item.optional_vars is not None:
                self.bind(item.optional_vars, self.gives(item.context_expr))
        for stmt in node.body:
            self.visit(stmt)

    visit_AsyncWith = visit_With

    def visit_Match(self, node: ast.Match) -> None:
        self.visit(node.subject)
        before = self.held
        ends: list[Held | None] = [before]
        for case in node.cases:
            self.held = dict(before)
            for part in ast.walk(case.pattern):
                for name in (getattr(part, "name", None), getattr(part, "rest", None)):
                    if name:
                        self.held.pop(name, None)
            if case.guard is not None:
                self.visit(case.guard)
            ends.append(self.run(case.body, self.held))
        self.held = _join(*ends)

    def _comprehension(self, node: ast.AST) -> None:
        before = dict(self.held)
        for one in node.generators:
            self.visit(one.iter)
            self.bind(one.target, None)
            for test in one.ifs:
                self.visit(test)
        for part in ("key", "value", "elt"):
            if getattr(node, part, None) is not None:
                self.visit(getattr(node, part))
        self.held = before

    visit_ListComp = visit_SetComp = visit_DictComp = visit_GeneratorExp = _comprehension

    # ── functions and classes ─────────────────────────────────────────────

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self.later.append((node, dict(self.held)))

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        for part in (*node.decorator_list, *node.args.defaults, *(d for d in node.args.kw_defaults if d)):
            self.visit(part)
        self.bind(ast.Name(node.name), None)
        self.later.append((node, dict(self.held)))

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for part in (*node.decorator_list, *node.bases, *(k.value for k in node.keywords)):
            self.visit(part)
        around, outer_later = dict(self.held), self.later
        self.later = []
        for stmt in node.body:
            self.visit(stmt)
        # A method does not see the names of its class's body.
        outer_later += [(fn, around) for fn, _held in self.later]
        self.held, self.later = around, outer_later
        self.bind(ast.Name(node.name), None)

    def annotated(self, annotation: ast.AST | None) -> bool:
        """Whether a parameter is declared to hold a scope: ``Scope``, ``Scope | None``."""
        if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
            try:
                annotation = ast.parse(annotation.value, mode="eval").body
            except SyntaxError:
                return False
        if isinstance(annotation, ast.BinOp):
            return self.annotated(annotation.left) or self.annotated(annotation.right)
        given = self.gives(annotation)
        return given is not None and given[0] == CLASS


def _own_names(fn: ast.AST) -> set[str]:
    """The names a function binds itself: they hide the ones around it."""
    names: set[str] = set()
    shared: set[str] = set()
    stack = list(fn.body) if isinstance(fn, _FUNCTIONS) else []
    while stack:
        node = stack.pop()
        if isinstance(node, (*_FUNCTIONS, ast.ClassDef)):
            names.add(node.name)
            continue
        if isinstance(node, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            continue
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            names.add(node.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update(a.asname or a.name.split(".")[0] for a in node.names)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            shared.update(node.names)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            names.add(node.name)
        stack.extend(ast.iter_child_nodes(node))
    return names - shared


def _package_of(path: str) -> str:
    """``kazma-core/kazma_core/spaces/people.py`` -> ``kazma_core.spaces``."""
    return ".".join(path.split("/")[1:-1])


def missing_scope_fields(source: str, path: str = "") -> list[tuple[int, str]]:
    """``(line, field)`` of every read, in *source*, of a field ``Scope`` lacks."""
    from kazma_core.spaces.scope import Scope

    fields = {f.name for f in dataclasses.fields(Scope)}
    return [(line, name) for line, name in scope_reads(source, path) if name not in fields]


def scope_reads(source: str, path: str = "") -> list[tuple[int, str]]:
    """``(line, field)`` of every read, in *source*, of a field of the scope."""
    tree = ast.parse(source)
    found: set[tuple[int, str]] = set()
    here = f"{_package_of(path)}.{path.rsplit('/', 1)[-1].removesuffix('.py')}"

    def read(node: ast.AST, held: Held) -> None:
        reads = _Reads(_package_of(path), held)
        if isinstance(node, ast.Module):
            for stmt in node.body:
                reads.visit(stmt)
        else:
            args = node.args
            params = [*args.posonlyargs, *args.args, *args.kwonlyargs, *(a for a in (args.vararg, args.kwarg) if a)]
            given = {p.arg: (VALUE, "") for p in params if reads.annotated(p.annotation)}
            hidden = {p.arg for p in params} | _own_names(node)
            reads.held = {k: v for k, v in held.items() if k not in hidden} | given
            for part in node.body if isinstance(node.body, list) else [node.body]:
                reads.visit(part)
        found.update(reads.found)
        for inner, at_definition in reads.later:
            # A function sees the names around it as they are when it runs.
            around = _join(at_definition, reads.held)
            if here == SCOPE_MODULE and isinstance(node, ast.Module):
                around |= {name: got for name in (*_READERS, "Scope") if (got := _member(here, name))}
            read(inner, around)

    read(tree, {})
    return sorted(found)
