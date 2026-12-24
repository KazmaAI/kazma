"""What pytest collects of some test files, and the marks each test then has.

    python -P scripts/collect_marks.py SYSTEM PYTEST_ARGS...

``scripts/prepush.py`` starts it with the environment a CI job gives its tests,
to say which of the changed tests that job runs. Marks are read from pytest's
own items, so it makes no difference who put one there or how: a decorator, an
alias, a class, ``pytestmark``, one case of a parametrize list, a hook. Only
collection: no test runs, and what a test decides as it runs is not known here.

A mark may hang on the system as well (``mark.skip if os.name == "nt" else
...``), and a CI job may run on another than this one. SYSTEM is the job's, as
``sys.platform`` has it. Where it differs, each test module is imported once as
it is, for all it brings in, and then once more seeing the job's ``sys.platform``,
``os.name`` and ``platform.system()``. The hooks of the repository's own plugins
that touch the collected tests see them too. What such a plugin asked as it was
imported it asked of this system, and a skip it then gives is ``unsure``.

pytest looks at ``skipif`` only as the test starts, and a condition of it, or of
a mark given with ``if``, may be about this machine: a program that is missing.
So the conditions of a skip are read as well (:class:`_Source`): one made of the
system, constants and Kazma's own settings is worked out for the job, wherever
in the repository its names come from. One that asks for the system beside
something else, or for a skip that hangs on something else, is ``unsure``.
A ``skipif`` about the machine or a setting alone is left to the run.

Its standard output is JSON and nothing else: what pytest, a test module or a
process of theirs prints goes to its error stream. ``tests`` maps each pytest id to its ``marks``, whether the marker
expression ``left_out`` the test, and ``unsure``; ``broken`` maps a file that could not
be collected to why, and ``skipped`` one that pytest skips whole as it is imported.
"""
from __future__ import annotations

import ast
import contextlib
import inspect
import json
import os
import platform
import re
import sys
import types
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

import pytest

#: ``sys.platform``: (``os.name``, ``platform.system()``).
SYSTEMS = {"linux": ("posix", "Linux"), "win32": ("nt", "Windows"), "darwin": ("posix", "Darwin")}
#: Modules of Python itself that one kind of system has: ``importorskip`` asks for them.
ONLY_THERE = {"nt": ("msvcrt", "winreg", "winsound"), "posix": ("fcntl", "grp", "pwd", "resource", "termios")}


class _Seen(types.ModuleType):
    """A module as it is but for the names given."""

    def __init__(self, real: types.ModuleType, **other: object) -> None:
        super().__init__(real.__name__)
        self.__dict__.update(_real=real, **other)

    def __getattr__(self, name: str) -> object:
        return getattr(self.__dict__["_real"], name)

    def __setattr__(self, name: str, value: object) -> None:
        setattr(self.__dict__["_real"], name, value)


@contextlib.contextmanager
def seen_as(system: str) -> Iterator[None]:
    """What is imported meanwhile finds *system* where it asks which one it is on."""
    name, called = SYSTEMS[system]
    real = {module: sys.modules[module] for module in ("sys", "os", "platform")}
    absent = {module for has, modules in ONLY_THERE.items() if has != name for module in modules}
    wanted = pytest.importorskip

    def importorskip(module: str, *args: object, **kw: object) -> object:
        if module in absent:
            pytest.skip(f"{called} has no {module}", allow_module_level=True)
        return wanted(module, *args, **kw)

    # A user of a POSIX system who is not its root: asked beside the system's name, and not there on Windows.
    users = {} if name == "nt" or hasattr(os, "geteuid") else dict.fromkeys(("getuid", "geteuid", "getgid", "getegid"), lambda: 1001)
    sys.modules.update(sys=_Seen(sys, platform=system), os=_Seen(os, name=name, **users),
                       platform=_Seen(platform, system=lambda: called))
    pytest.importorskip = importorskip
    try:
        yield
    finally:
        pytest.importorskip = wanted
        sys.modules.update(real)


def _is_test_file(file: Path) -> bool:
    return file.name != "conftest.py" and any(part == "tests" or part.endswith("_tests") for part in file.parts[:-1])


def _is_test_code(module: types.ModuleType) -> bool:
    return _is_test_file(Path(getattr(module, "__file__", None) or ""))


def _defined(body: list[ast.stmt]) -> Iterator[ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef]:
    """The functions and classes of a body, those under an ``if`` or a ``try`` as well."""
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield node
        elif isinstance(node, (ast.If, ast.Try, ast.With)):
            yield from _defined([*node.body, *getattr(node, "orelse", []), *(n for h in getattr(node, "handlers", ()) for n in h.body)])


_ASKS = {("sys", "platform"), ("os", "name"), ("platform", "system")}


def _asks_system(node: ast.AST, *, within_functions: bool = True) -> bool:
    """Whether some of *node* asks for the system, by the usual names."""
    waiting = [node]
    while waiting:
        node = waiting.pop()
        if isinstance(node, ast.ImportFrom) and any((node.module, a.name) in _ASKS for a in node.names):
            return True
        if isinstance(node, ast.Attribute) and node.attr in ("platform", "name", "system"):
            of = node.value.id if isinstance(node.value, ast.Name) else _imported_by_call(node.value)
            if (of, node.attr) in _ASKS:
                return True
        if within_functions or not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            waiting += ast.iter_child_nodes(node)
        else:
            waiting += [node.args, *getattr(node, "decorator_list", [])]
    return False


def _imported_by_call(node: ast.AST) -> str:
    """``__import__("os")``: "os"."""
    named = isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "__import__" and node.args
    return str(node.args[0].value) if named and isinstance(node.args[0], ast.Constant) else ""


class _Open(Exception):
    """What an expression comes to is not known from the repository, the system and Kazma's settings."""


class _Skip(NamedTuple):
    """One way a test may come to skip: a mark, or a condition of one, and the
    conditions under which it is given (None: one nobody can work out)."""
    source: _Source
    kind: str  # skip, pytest's skipif, or unittest's skipIf and skipUnless, which are worked out at import
    when: list[ast.expr]
    guards: list[tuple[_Source, ast.expr, bool] | None]
    of_a_case: bool


class _Source:
    """A file's module-level names, to work out a skip's conditions for a
    system it does not run on. Never runs any of it."""

    def __init__(self, file: Path, system: str, files: dict[Path, _Source]) -> None:
        self.file, self.system, self.files = file, system, files
        self.tree = ast.parse(file.read_text(encoding="utf-8", errors="replace"))
        self.values: dict[str, list[tuple[ast.expr, list]]] = {}
        self.imports: dict[str, tuple[str, str]] = {}
        self.functions: dict[str, ast.AST] = {}
        #: A test module sees the job's system as it is imported again. Any other keeps what it found here.
        self.imported_here = not _is_test_file(file)
        self._names(self.tree.body, [])
        files[file] = self
        self.others: dict[str, _Source | None] = {}

    def _names(self, body: list[ast.stmt], guards: list) -> None:
        for node in body:
            if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)) and node.value is not None:
                for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                    if isinstance(target, ast.Name):
                        self.values.setdefault(target.id, []).append((node.value, guards))
            elif isinstance(node, ast.Import):
                self.imports.update({a.asname or a.name.partition(".")[0]: (a.name if a.asname else a.name.partition(".")[0], "") for a in node.names})
            elif isinstance(node, ast.ImportFrom):
                self.imports.update({a.asname or a.name: ("." * node.level + (node.module or ""), a.name) for a in node.names})
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.functions[node.name] = node
            elif isinstance(node, ast.If):
                self._names(node.body, [*guards, (self, node.test, True)])
                self._names(node.orelse, [*guards, (self, node.test, False)])
            elif isinstance(node, (ast.Try, ast.With)):
                for part in (node.body, *(handler.body for handler in getattr(node, "handlers", ())), getattr(node, "orelse", []), getattr(node, "finalbody", [])):
                    self._names(part, [*guards, None] if isinstance(node, ast.Try) else guards)

    def other(self, module: str) -> _Source | None:
        """The repository's file that *module* names from here."""
        if module not in self.others:
            self.others[module] = self._other(module)
        return self.others[module]

    def _other(self, module: str) -> _Source | None:
        level = len(module) - len(module.lstrip("."))
        path = module.lstrip(".").replace(".", "/")
        roots = [self.file.parents[level - 1]] if level else [self.file.parent, *(Path(p) for p in sys.path if p), Path.cwd()]
        for root in roots:
            for file in (root / f"{path}.py", root / path / "__init__.py"):
                file = file.resolve()
                if path and file.is_file() and file.is_relative_to(Path.cwd()) and not {".venv", "site-packages"} & set(file.parts):
                    return self.files.get(file) or _Source(file, self.system, self.files)
        return None

    def named(self, name: str) -> tuple[_Source, str] | None:
        """Where a name that is imported from the repository is defined."""
        module, attribute = self.imports.get(name, ("", ""))
        other = self.other(module) if module and attribute else None
        return (other, attribute) if other else None

    # ── what an expression comes to ──

    def value(self, node: ast.expr, asked: set[str]) -> object:
        """What *node* is for the job; *asked* is told of the ``system``, of a
        ``setting``, and of a module that keeps what it found ``here``."""
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            return tuple(self.value(each, asked) for each in node.elts)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return not self.value(node.operand, asked)
        if isinstance(node, ast.IfExp):
            return self.value(node.body if self.value(node.test, asked) else node.orelse, asked)
        if isinstance(node, ast.BoolOp):
            return self._either(node, asked)
        if isinstance(node, ast.Compare) and len(node.ops) == 1:
            left, right = self.value(node.left, asked), self.value(node.comparators[0], asked)
            for kind, answer in ((ast.Eq, lambda: left == right), (ast.NotEq, lambda: left != right), (ast.In, lambda: left in right),
                                 (ast.NotIn, lambda: left not in right), (ast.Is, lambda: left is right), (ast.IsNot, lambda: left is not right)):
                if isinstance(node.ops[0], kind):
                    return answer()
        if isinstance(node, ast.Name):
            return self._name(node.id, asked)
        if isinstance(node, ast.Attribute):
            return self._attribute(self._module(node.value), node.attr, asked)
        if isinstance(node, ast.Call) and not node.keywords:
            return self._call(node, asked)
        raise _Open

    def _either(self, node: ast.BoolOp, asked: set[str]) -> object:
        last, open_, ends = None, False, isinstance(node.op, ast.Or)
        for each in node.values:
            try:
                last = self.value(each, asked)
            except _Open:
                open_ = True
                continue
            if bool(last) is ends:
                return last  # whatever the others are, for one that asks if it is true
        if open_:
            raise _Open
        return last

    def _module(self, node: ast.expr) -> str:
        if isinstance(node, ast.Name):
            module, attribute = self.imports.get(node.id, ("", ""))
            return module if not attribute else f"{module}.{attribute}"
        return _imported_by_call(node)

    def _attribute(self, module: str, name: str, asked: set[str]) -> object:
        if (module, name) in (("sys", "platform"), ("os", "name")):
            asked.add("system")
            return self.system if module == "sys" else SYSTEMS[self.system][0]
        other = self.other(module) if module else None
        if other is None:
            raise _Open
        return other._from(name, asked)

    def _from(self, name: str, asked: set[str]) -> object:
        if self.imported_here:
            asked.add("here")
        return self._name(name, asked)

    def _name(self, name: str, asked: set[str]) -> object:
        given, (module, attribute) = self.values.get(name, []), self.imports.get(name, ("", ""))
        if module and attribute and not given:
            if (module, attribute) in (("sys", "platform"), ("os", "name")):
                return self._attribute(module, attribute, asked)
            other = self.other(module)
            if other:
                return other._from(attribute, asked)
        found = [value for value, guards in given if all(self._holds(guard, asked) for guard in guards)]
        if not found or module or name in self.functions:
            if name in self.functions and _asks_system(self.functions[name]):
                asked.add("system")
            raise _Open
        return self.value(found[-1], asked)

    def _holds(self, guard: tuple[_Source, ast.expr, bool] | None, asked: set[str]) -> bool:
        if guard is None:
            raise _Open
        source, test, truth = guard
        return bool(source.value(test, asked)) is truth

    def _call(self, node: ast.Call, asked: set[str]) -> object:
        function = node.func
        if isinstance(function, ast.Name):
            if function.id == "bool" and len(node.args) == 1:
                return bool(self.value(node.args[0], asked))
            if self.imports.get(function.id) == ("platform", "system"):
                asked.add("system")
                return SYSTEMS[self.system][1]
            if self.imports.get(function.id) == ("os", "getenv"):
                return self._setting([self.value(each, asked) for each in node.args], asked)
            self._name(function.id, asked)  # tells whether it asks for the system
        if isinstance(function, ast.Attribute):
            of = function.value
            if function.attr == "system" and self._module(of) == "platform":
                asked.add("system")
                return SYSTEMS[self.system][1]
            if function.attr == "getenv" and self._module(of) == "os" or (
                    function.attr == "get" and isinstance(of, ast.Attribute) and of.attr == "environ" and self._module(of.value) == "os"):
                return self._setting([self.value(each, asked) for each in node.args], asked)
            if function.attr in ("startswith", "endswith", "lower", "strip"):
                text = self.value(of, asked)
                if isinstance(text, str):
                    return getattr(text, function.attr)(*(self.value(each, asked) for each in node.args))
        raise _Open

    @staticmethod
    def _setting(given: list, asked: set[str]) -> object:
        if not given or not str(given[0]).startswith("KAZMA_"):
            raise _Open
        asked.add("setting")
        return os.environ.get(*given)

    # ── the skips a test is given ──

    def skips(self, node: ast.AST, guards: list, of_a_case: bool = False, been: tuple = ()) -> Iterator[_Skip]:
        """The skips in an expression that gives marks: a decorator, or ``pytestmark``."""
        if isinstance(node, ast.Name):
            where = self.named(node.id) if node.id not in self.values else None
            if (self.file, node.id) in been or len(been) > 20:
                return
            been = (*been, (self.file, node.id))
            if where:
                yield from where[0].skips(ast.Name(where[1]), guards, of_a_case, been)
            for value, given in self.values.get(node.id, ()):
                yield from self.skips(value, [*guards, *given], of_a_case, been)
            if node.id in self.functions and re.search(r"\bskip", ast.unparse(self.functions[node.id])):
                yield _Skip(self, "skip", [], [*guards, None], of_a_case)  # a decorator that decides for itself
            return
        if isinstance(node, ast.IfExp):
            yield from self.skips(node.body, [*guards, (self, node.test, True)], of_a_case, been)
            yield from self.skips(node.orelse, [*guards, (self, node.test, False)], of_a_case, been)
            return
        if isinstance(node, ast.BoolOp):
            for at, each in enumerate(node.values):
                before = [(self, other, isinstance(node.op, ast.And)) for other in node.values[:at]]
                yield from self.skips(each, [*guards, *before], of_a_case, been)
            return
        called = node.func if isinstance(node, ast.Call) else node
        kind = called.attr if isinstance(called, ast.Attribute) else self.imports.get(called.id, ("", ""))[1] if isinstance(called, ast.Name) else ""
        if kind == "skip":
            yield _Skip(self, "skip", [], guards, of_a_case)
            return
        if kind in ("skipif", "skipIf", "skipUnless") and isinstance(node, ast.Call):
            when = [*node.args[:None if kind == "skipif" else 1], *(k.value for k in node.keywords if k.arg == "condition")]
            yield _Skip(self, kind, when, guards, of_a_case)
            return
        if isinstance(node, ast.Lambda):
            return
        of_a_case = of_a_case or kind == "param"
        for child in ast.iter_child_nodes(node):
            yield from self.skips(child, guards, of_a_case, been)

    def __repr__(self) -> str:
        return f"_Source({self.file})"


def _worked_out(skip: _Skip) -> tuple[bool | None, set[str]]:
    """Whether the job gives this skip, None where that is not known, and what it asks for."""
    asked: set[str] = set()
    known: list[bool | None] = []

    def ask(source: _Source, node: ast.expr | None, truth: bool) -> None:
        if node is None:
            known.append(None)
            return
        try:
            value = source.value(node, asked)
            if isinstance(value, str) and node in skip.when:  # pytest reads it as Python
                node = ast.parse(value, mode="eval").body
                source = _Text(source)
                value = source.value(node, asked)
            known.append(bool(value) is truth)
        except (_Open, SyntaxError, TypeError, ValueError, RecursionError, KeyError):
            known.append(None)
            if _asks_system(node):
                asked.add("system")

    for guard in skip.guards:
        ask(*(guard or (skip.source, None, True)))
    if skip.kind != "skip":
        given = len(known)
        for each in skip.when:
            ask(skip.source, each, skip.kind != "skipUnless")
        conditions = known[given:]
        known[given:] = [True if True in conditions else None if None in conditions or not conditions else False]
    return False if False in known else None if None in known else True, asked


class _Text:
    """A condition given as text: it finds ``os``, ``sys`` and ``platform`` beside the module's own names."""

    def __init__(self, source: _Source) -> None:
        self.source = source

    def value(self, node: ast.expr, asked: set[str]) -> object:
        known = self.source.imports
        self.source.imports = {"os": ("os", ""), "sys": ("sys", ""), "platform": ("platform", ""), **known}
        try:
            return self.source.value(node, asked)
        finally:
            self.source.imports = known


class Marks:
    """The pytest plugin."""

    def __init__(self, system: str) -> None:
        self.system = system
        self.skipped_itself: set[str] = set()  # tests that carried a skip before any hook gave one
        self.asked_early = False
        self.functions: dict[str, tuple[int, list[types.FunctionType]]] = {}
        self.files: dict[Path, _Source] = {}
        self.given: dict[tuple[Path, Path, str], list[_Skip] | None] = {}
        self.skipped: dict[str, str] = {}
        self.tests: dict[str, dict] = {}
        self.broken: dict[str, str] = {}

    @pytest.hookimpl(wrapper=True)
    def pytest_make_collect_report(self, collector: pytest.Collector) -> Iterator[None]:
        if self.system == sys.platform or not isinstance(collector, pytest.Module):
            return (yield)
        own = list(collector.own_markers)
        with contextlib.suppress(BaseException):  # what is wrong with it is told by the collection below
            collector.obj  # noqa: B018 - importing it is what it does
        collector.__dict__.pop("_obj", None)
        collector.own_markers[:] = own  # its pytestmark, as this system has it
        for name in [name for name, module in sys.modules.items() if _is_test_code(module)]:
            del sys.modules[name]
        with seen_as(self.system):
            return (yield)

    def _own_functions(self, config: pytest.Config, hook: str) -> list[types.FunctionType]:
        """The repository's own functions for *hook*, looked for again when a plugin came."""
        plugins = config.pluginmanager.get_plugins()
        known = self.functions.get(hook)
        if known is None or known[0] != len(plugins):
            found = []
            for plugin in plugins:
                function = getattr(plugin, hook, None)
                file = Path(getattr(getattr(inspect.unwrap(function), "__code__", None), "co_filename", "") if function and plugin is not self else "").resolve()
                if file.is_file() and file.is_relative_to(config.rootpath) and not {".venv", "site-packages"} & set(file.parts):
                    self.asked_early |= _asks_system(ast.parse(file.read_text(encoding="utf-8", errors="replace")), within_functions=False)
                    found.append(inspect.unwrap(function))
            known = self.functions[hook] = (len(plugins), found)
        return known[1]

    @contextlib.contextmanager
    def _hooks_see_it(self, config: pytest.Config, hook: str) -> Iterator[None]:
        """The repository's own functions for *hook* find the job's system meanwhile."""
        put_back: list[tuple[dict, str, object]] = []
        if self.system != sys.platform and (functions := self._own_functions(config, hook)):
            name, called = SYSTEMS[self.system]
            other = {"sys": _Seen(sys, platform=self.system), "os": _Seen(os, name=name), "platform": _Seen(platform, system=lambda: called)}
            real = {id(module): other[module.__name__] for module in (sys, os, platform)}
            put_back = [(function.__globals__, key, value) for function in functions
                        for key, value in function.__globals__.items() if id(value) in real]
            for known, key, value in put_back:
                known[key] = real[id(value)]
        try:
            yield
        finally:
            for known, key, value in put_back:
                known[key] = value

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_itemcollected(self, item: pytest.Item) -> Iterator[None]:
        if item.get_closest_marker("skip"):
            self.skipped_itself.add(item.nodeid)
        with self._hooks_see_it(item.config, "pytest_itemcollected"):
            return (yield)

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_collection_modifyitems(self, config: pytest.Config) -> Iterator[None]:
        with self._hooks_see_it(config, "pytest_collection_modifyitems"):
            return (yield)

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        if report.failed:
            said = re.search(r"^E +(\S.*)$", report.longreprtext, re.M)
            self.broken[report.nodeid.partition("::")[0]] = said[1].strip()[:160] if said else ""
        elif report.skipped and "::" not in report.nodeid:
            reason = report.longrepr[2] if isinstance(report.longrepr, tuple) else ""
            self.skipped[report.nodeid] = str(reason).removeprefix("Skipped: ").strip()[:160]

    def _given(self, item: pytest.Item) -> list[_Skip] | None:
        """The skips in the text of what marks *item*; None where that text is not found. The same for every case of a test."""
        function, module = inspect.unwrap(getattr(item, "function", None) or len), item.getparent(pytest.Module)
        if module is None or not hasattr(function, "__code__"):
            return None
        key = (module.path, Path(function.__code__.co_filename), function.__qualname__)
        if key not in self.given:
            self.given[key] = self._read_given(*key)
        return self.given[key]

    def _read_given(self, module: Path, file: Path, name: str) -> list[_Skip] | None:
        try:
            here, there = (self.files.get(each) or _Source(each, self.system, self.files) for each in (module.resolve(), file.resolve()))
        except (OSError, SyntaxError, ValueError, RecursionError):
            return None
        given, body = list(here.skips(ast.Name("pytestmark"), [])), there.tree.body
        for part in name.split("."):
            node = next((n for n in _defined(body) if n.name == part), None)
            if node is None:
                return None
            body = node.body
            marks = [n.value for n in body if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in n.targets)
                     ] if isinstance(node, ast.ClassDef) else []
            for each in (*node.decorator_list, *marks):
                given += there.skips(each, [])
        return given

    def _judge(self, item: pytest.Item, *, carried: bool) -> tuple[bool, bool]:
        """Whether the job skips *item* by a mark, and whether that is not known."""
        if carried and self.by_hook(item):
            return True, self.asked_early
        given = self._given(item)
        if given is None:
            return carried, carried
        answers = [(skip, *_worked_out(skip)) for skip in given]
        for skip, gives, asked in answers:
            if gives and not skip.of_a_case and (carried or "here" in asked if skip.kind == "skip" else "system" in asked or not asked):
                return True, False
        marks = [(gives, asked) for skip, gives, asked in answers if skip.kind != "skipif"]
        if carried:
            if marks and all(gives is False for gives, _ in marks) and any("here" in asked for _, asked in marks):
                return False, False  # it carries what a conftest found on this system
            return True, any(gives is None for gives, _ in marks)
        elsewhere = self.system != sys.platform
        return False, elsewhere and any("system" in asked and (gives is None or gives and skip.of_a_case) for skip, gives, asked in answers)

    def by_hook(self, item: pytest.Item) -> bool:
        return item.get_closest_marker("skip") is not None and item.nodeid not in self.skipped_itself

    def _note(self, items: list[pytest.Item], *, left_out: bool) -> None:
        for item in items:
            marks = {mark.name for mark in item.iter_markers()}
            for part in item.listchain():  # unittest's own, on a class or a method, is no mark
                if isinstance(getattr(getattr(part, "obj", None), "__unittest_skip__", None), bool) and part.obj.__unittest_skip__:
                    marks.add("skip")
            skips, unsure = self._judge(item, carried="skip" in marks)
            marks = marks | {"skip"} if skips else marks - {"skip"}
            self.tests[item.nodeid] = {"marks": sorted(marks), "left_out": left_out, "unsure": unsure}

    def pytest_deselected(self, items: list[pytest.Item]) -> None:
        self._note(items, left_out=True)

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        self._note(session.items, left_out=False)


def main(argv: list[str]) -> int:
    system, *args = argv
    # A stream of its own for the answer, from before anything is imported: fd 1 is the error stream from here on.
    answer = os.dup(1)
    os.dup2(2, 1)
    marks = Marks(system)
    code = pytest.main(["--collect-only", "-q", "-p", "no:cacheprovider", *args], plugins=[marks])
    if code == pytest.ExitCode.INTERNAL_ERROR:
        return int(code)  # what it had found by then is no answer
    with os.fdopen(answer, "w", encoding="ascii") as out:
        json.dump({"tests": marks.tests, "broken": marks.broken, "skipped": marks.skipped}, out)
    return int(code)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
