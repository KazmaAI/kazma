"""What pytest collects of some test files, and the marks each test then has.

    python -P scripts/collect_marks.py OUT SYSTEM PYTEST_ARGS...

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

OUT gets JSON: ``tests`` maps each pytest id to its ``marks``, whether the marker
expression ``left_out`` the test, and ``unsure``; ``broken`` maps a file that could not
be collected to why.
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

import pytest

#: ``sys.platform``: (``os.name``, ``platform.system()``).
SYSTEMS = {"linux": ("posix", "Linux"), "win32": ("nt", "Windows"), "darwin": ("posix", "Darwin")}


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
    sys.modules.update(sys=_Seen(sys, platform=system), os=_Seen(os, name=name),
                       platform=_Seen(platform, system=lambda: called))
    try:
        yield
    finally:
        sys.modules.update(real)


def _is_test_code(module: types.ModuleType) -> bool:
    file = getattr(module, "__file__", None) or ""
    parts = Path(file).parts[:-1]
    return Path(file).name != "conftest.py" and any(part == "tests" or part.endswith("_tests") for part in parts)


def _asks_early(source: str) -> bool:
    """Whether a module asks for its system as it is imported, outside every function."""
    waiting: list[ast.AST] = [ast.parse(source)]
    while waiting:
        node = waiting.pop()
        if isinstance(node, ast.ImportFrom) and node.module in ("sys", "os", "platform") and {a.name for a in node.names} & {"platform", "name", "system"}:
            return True
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and (node.value.id, node.attr) in (
                ("sys", "platform"), ("os", "name"), ("platform", "system")):
            return True
        waiting += [child for child in ast.iter_child_nodes(node)
                    if not (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)) and child in ([node.body] if isinstance(node, ast.Lambda) else node.body))]
    return False


class Marks:
    """The pytest plugin."""

    def __init__(self, system: str) -> None:
        self.system = system
        self.skipped_itself: set[str] = set()  # tests that carried a skip before any hook gave one
        self.asked_early = False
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

    @contextlib.contextmanager
    def _hooks_see_it(self, config: pytest.Config, hook: str) -> Iterator[None]:
        """The repository's own functions for *hook* find the job's system meanwhile."""
        put_back: list[tuple[dict, str, object]] = []
        if self.system != sys.platform:
            name, called = SYSTEMS[self.system]
            other = {"sys": _Seen(sys, platform=self.system), "os": _Seen(os, name=name), "platform": _Seen(platform, system=lambda: called)}
            real = {id(module): other[module.__name__] for module in (sys, os, platform)}
            for plugin in config.pluginmanager.get_plugins():
                function = inspect.unwrap(getattr(plugin, hook, None) or len)
                file = Path(getattr(getattr(function, "__code__", None), "co_filename", "") or "").resolve()
                if plugin is self or not file.is_file() or not file.is_relative_to(config.rootpath) or {".venv", "site-packages"} & set(file.parts):
                    continue
                self.asked_early |= _asks_early(file.read_text(encoding="utf-8", errors="replace"))
                known = function.__globals__
                put_back += [(known, key, value) for key, value in known.items() if id(value) in real]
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

    def _note(self, items: list[pytest.Item], *, left_out: bool) -> None:
        for item in items:
            marks = {mark.name for mark in item.iter_markers()}
            unsure = "skip" in marks and item.nodeid not in self.skipped_itself and self.asked_early
            for part in item.listchain():  # unittest's own, on a class or a method, is no mark
                if isinstance(getattr(getattr(part, "obj", None), "__unittest_skip__", None), bool) and part.obj.__unittest_skip__:
                    marks.add("skip")
            self.tests[item.nodeid] = {"marks": sorted(marks), "left_out": left_out, "unsure": unsure}

    def pytest_deselected(self, items: list[pytest.Item]) -> None:
        self._note(items, left_out=True)

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        self._note(session.items, left_out=False)


def main(argv: list[str]) -> int:
    out, system, *args = argv
    marks = Marks(system)
    code = pytest.main(["--collect-only", "-q", "-p", "no:cacheprovider", *args], plugins=[marks])
    if code == pytest.ExitCode.INTERNAL_ERROR:
        return int(code)  # what it had found by then is no answer
    Path(out).write_text(json.dumps({"tests": marks.tests, "broken": marks.broken}), encoding="utf-8")
    return int(code)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
