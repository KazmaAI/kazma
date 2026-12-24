"""No test decides by the wall clock whether something was fast enough.

``assert took < 0.2`` measures the runner as much as the code: a page took
2.8 s of its 2.0, a regex 0.201 of its 0.2, and widening the bound (three
times in one file) only moved the failure (CI, November and December 2026).
What such an assert means has a measure of its own:

* "it did not wait" is a state: the thing it might have waited for is still
  held when the answer arrives (``tests/test_access_pass.py``);
* "it is linear" is counted work (``tests/_growth.py``), with the thread's
  processor time as a coarse ceiling;
* "it is bounded" is the bound the product passed on, or a clock the test
  moves; to wait for it for real, wait under a hang's limit and then read
  what happened.

This reads every test folder ``pyproject.toml`` gives pytest (the browser tests
have ``test_observation_order.py``) for an assert that holds elapsed wall-clock
time under a bound, whether the clock is read in the difference or a reading
was saved before (``ended - started``). A lower bound
(``took >= 0.3``) is no race: a slow runner only makes it truer. One whose
bound is the product's own rule, with room for a busy runner, says so on its
line or the one above: ``# wall-clock: <why>``. The ones that stood when this was written are
in ``fixtures/existing_wall_clock_bounds.txt``, which only shrinks: a new one
fails, and so does a line whose assert is gone.
"""

from __future__ import annotations

import ast
import re
import sys
import tomllib
from collections import Counter
from pathlib import Path
from typing import NamedTuple

import pytest

REPO = Path(__file__).resolve().parents[1]
KNOWN = REPO / "tests" / "fixtures" / "existing_wall_clock_bounds.txt"
_CLOCKS = {"time", "monotonic", "perf_counter", "time_ns", "monotonic_ns", "perf_counter_ns", "default_timer"}
_HOLDS_A_CLOCK = re.compile(r"^\s*(?:import|from) .*\btime(?:it)?\b|loop\w*(?:\(\))?\.time\(\)", re.MULTILINE)
#: Calls whose answer is of the kind they were given: a time, or a reading.
_SAME_KIND = {"abs", "round", "min", "max", "float", "int", "sum", "sorted", "median", "run", "list", "tuple",
              "reversed", "enumerate", "zip", "pairwise"}
#: The clocks a busy runner does not move.
_PROCESSOR = re.compile(r"\b(?:thread|process)_time(?:_ns)?\(")
_REASON = re.compile(r"#\s*wall-clock:\s*\S.{14,}")


def _holding(node: ast.AST) -> list[ast.AST]:
    """The parts of *node* whose kind it has: a list of times holds a time."""
    if isinstance(node, (ast.Await, ast.Subscript, ast.Starred, ast.NamedExpr, ast.DictComp)):
        return [node.value]
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return node.elts
    if isinstance(node, (ast.Dict, ast.BoolOp)):
        return node.values
    if isinstance(node, ast.IfExp):
        return [node.body, node.orelse]
    if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
        return [node.elt]
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Attribute) and node.func.attr in ("values", "items"):
            return [node.func.value]
        return node.args if getattr(node.func, "id", getattr(node.func, "attr", "")) in _SAME_KIND else []
    return []


class _Names(NamedTuple):
    """What a function's names hold: elapsed times, and a clock's readings."""

    elapsed: set[str]
    readings: set[str]


class _Reader:
    """The elapsed times one module reads: a clock's answer less an earlier
    one, itself or through a name, a list or a helper of the module."""

    def __init__(self, tree: ast.Module) -> None:
        self.modules: set[str] = set()
        self.clocks: set[str] = set()
        #: A helper that returns elapsed time -> where in its answer (None: all of it).
        self.helpers: dict[str, set[int | None]] = {}
        #: The same for a helper that returns what a clock said.
        self.stamps: dict[str, set[int | None]] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                self.modules |= {a.asname or a.name for a in node.names if a.name in ("time", "timeit")}
            elif isinstance(node, ast.ImportFrom) and node.module in ("time", "timeit"):
                self.clocks |= {a.asname or a.name for a in node.names if a.name in _CLOCKS}
        functions = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        while True:  # a helper may return another's
            before = [{name: set(at) for name, at in found.items()} for found in (self.helpers, self.stamps)]
            for function in functions:
                names = self.names(function)
                for node in ast.walk(function):
                    if isinstance(node, ast.Return) and node.value is not None:
                        parts = node.value.elts if isinstance(node.value, ast.Tuple) else [node.value]
                        whole = not isinstance(node.value, ast.Tuple)
                        for at, part in enumerate(parts):
                            for holds, found in ((self.elapsed, self.helpers), (self.reading, self.stamps)):
                                if holds(part, names):
                                    found.setdefault(function.name, set()).add(None if whole else at)
            if before == [self.helpers, self.stamps]:
                return

    def _clock(self, node: ast.AST) -> bool:
        if not isinstance(node, ast.Call):
            return False
        func = node.func
        if isinstance(func, ast.Attribute):
            if func.attr == "time" and "loop" in ast.unparse(func.value):  # the running loop's, a real clock
                return True
            return func.attr in _CLOCKS and isinstance(func.value, ast.Name) and func.value.id in self.modules
        return isinstance(func, ast.Name) and func.id in self.clocks

    @staticmethod
    def _fixed(node: ast.AST) -> bool:
        """A length, not a moment: ``time.time() - 40 * DAY`` is a moment."""
        named = [n for n in ast.walk(node) if isinstance(n, (ast.Name, ast.Attribute, ast.Call, ast.Subscript))]
        modules = {id(n.value) for n in named if isinstance(n, ast.Attribute)}
        return all(isinstance(n, ast.Name) and n.id.isupper() or isinstance(n, ast.Attribute) and n.attr.isupper()
                   for n in named if id(n) not in modules)

    def reading(self, node: ast.AST, names: _Names) -> bool:
        """Whether *node* is what a clock said, now or when it was saved."""
        if isinstance(node, (ast.Name, ast.Attribute)):
            return ast.unparse(node) in names.readings
        if isinstance(node, ast.Call):
            name = getattr(node.func, "id", getattr(node.func, "attr", ""))
            if self._clock(node) or None in self.stamps.get(name, ()):
                return True
        return any(self.reading(part, names) for part in _holding(node))

    def elapsed(self, node: ast.AST, names: _Names) -> bool:
        """Whether *node* is a length of time that was measured."""
        if isinstance(node, (ast.Name, ast.Attribute)):
            return ast.unparse(node) in names.elapsed
        if isinstance(node, ast.BinOp):
            if isinstance(node.op, ast.Sub):
                if any(self._clock(n) for side in (node.left, node.right) for n in ast.walk(side)):
                    # A length taken off an elapsed time leaves one: ``clock() - start - 0.01``.
                    return not self._fixed(node.right) or self.elapsed(node.left, names)
                # One of the two may come from elsewhere: a parameter, or what a fake wrote on itself.
                sides = [self.reading(side, names) for side in (node.left, node.right)]
                if any(sides) and (all(sides) or not (self._fixed(node.left) or self._fixed(node.right)
                                                      or _PROCESSOR.search(ast.unparse(node)))):
                    return True
            return self.elapsed(node.left, names) or self.elapsed(node.right, names)
        if isinstance(node, ast.Call):
            name = getattr(node.func, "id", getattr(node.func, "attr", ""))
            if None in self.helpers.get(name, ()):
                return True
        return any(self.elapsed(part, names) for part in _holding(node))

    def names(self, function: ast.AST) -> _Names:
        """The names of *function* that hold elapsed time or a clock's reading."""
        found = _Names(set(), set())
        while True:
            before = len(found.elapsed), len(found.readings)
            for node in ast.walk(function):
                if isinstance(node, ast.Assign):
                    for target in node.targets:
                        self._bind(target, node.value, found)
                elif isinstance(node, (ast.NamedExpr, ast.AnnAssign)) and node.value is not None:
                    self._bind(node.target, node.value, found)
                elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
                    self._bind(node.target, node.iter, found)
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                        and node.func.attr == "append" and node.args:
                    self._bind(node.func.value, node.args[0], found)
            if before == (len(found.elapsed), len(found.readings)):
                return found

    def _bind(self, target: ast.AST, value: ast.AST, found: _Names) -> None:
        for holds, helpers, kind in ((self.elapsed, self.helpers, found.elapsed),
                                     (self.reading, self.stamps, found.readings)):
            into = target.value if isinstance(target, ast.Subscript) else target  # took["turn"] = ...
            if isinstance(into, (ast.Name, ast.Attribute)) and holds(value, found):
                kind.add(ast.unparse(into))
            if not isinstance(into, ast.Tuple):
                continue
            given = value.value if isinstance(value, ast.Await) else value
            zipped = isinstance(given, ast.Call) and getattr(given.func, "id", "") == "zip"
            each = given.elts if isinstance(given, ast.Tuple) else given.args if zipped else None
            calls = [n for n in ast.walk(given) if isinstance(n, ast.Call)]
            places = {at for call in calls for at in helpers.get(getattr(call.func, "id", ""), ())}
            for at, part in enumerate(into.elts):
                own = given if each is None else each[at] if at < len(each) else None
                if isinstance(part, (ast.Name, ast.Attribute)) and (
                        at in places or own is not None and holds(own, found)):
                    kind.add(ast.unparse(part))


def wall_clock_bounds(source: str) -> list[tuple[int, str]]:
    """``(line, comparison)`` of every assert in *source* that holds elapsed
    wall-clock time under a bound and does not say why on its line."""
    if not _HOLDS_A_CLOCK.search(source):
        return []
    tree = ast.parse(source)
    reader = _Reader(tree)
    if not (reader.modules or reader.clocks or "loop" in source):
        return []
    lines = source.splitlines()
    found: dict[tuple[int, int], tuple[int, str]] = {}
    functions = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    for function in functions:
        asserts = [node for node in ast.walk(function) if isinstance(node, ast.Assert)]
        names = reader.names(function) if asserts else set()
        for node in asserts:
            for compare in (n for n in ast.walk(node.test) if isinstance(n, ast.Compare)):
                sides = [compare.left, *compare.comparators]
                held = any(isinstance(op, (ast.Lt, ast.LtE)) and reader.elapsed(left, names)
                           or isinstance(op, (ast.Gt, ast.GtE)) and reader.elapsed(right, names)
                           for op, left, right in zip(compare.ops, sides, sides[1:], strict=False))
                if held and not _REASON.search("\n".join(lines[max(0, node.lineno - 2):compare.end_lineno])):
                    found[(compare.lineno, compare.col_offset)] = (compare.lineno, ast.unparse(compare))
    return [found[at] for at in sorted(found)]


def _files() -> list[Path]:
    """Every Python file of the folders pytest collects from (``testpaths``)."""
    settings = tomllib.loads((REPO / "pyproject.toml").read_text("utf8"))
    found: set[Path] = set()
    for entry in settings["tool"]["pytest"]["ini_options"]["testpaths"]:
        files = set((REPO / entry).rglob("*.py"))
        assert files, f"pyproject.toml's testpaths names {entry}, which holds no Python file"
        found |= files
    return sorted(path for path in found if not path.is_relative_to(REPO / "tests" / "e2e"))


def _inventory() -> tuple[Counter[str], dict[str, int]]:
    """Each bound by its file (in ``tests`` without the folder) and its text."""
    counted: Counter[str] = Counter()
    where: dict[str, int] = {}
    for path in _files():
        rel = path.relative_to(REPO).as_posix().removeprefix("tests/")
        for line, text in wall_clock_bounds(path.read_text("utf8")):
            counted[f"{rel} {text}"] += 1
            where[f"{rel} {text}"] = line
    return counted, where


def test_no_new_assert_holds_elapsed_time_under_a_bound():
    known = Counter(KNOWN.read_text("utf8").splitlines())
    actual, where = _inventory()
    new = [f"{entry} (line {where[entry]})" for entry in (actual - known).elements()]
    assert not new, (
        "an assert compares elapsed wall-clock time with a bound: a busy runner decides it. Show a state, count the "
        f"work, or move a clock (this file's docstring says how), or say why on its line (# wall-clock: ...): {new}")
    gone = sorted((known - actual).elements())
    assert not gone, f"these asserts are gone: take their lines out of {KNOWN.name}, which only shrinks: {gone}"


def test_control_each_shape_of_a_wall_clock_bound_is_found():
    found = wall_clock_bounds('''
import asyncio, time
import time as _t
from time import perf_counter as pc

def _timed(call):
    start = time.perf_counter()
    got = call()
    return time.perf_counter() - start, got

def _seconds():
    began = _t.monotonic()
    return _t.monotonic() - began

def test_planted(born):
    start = time.monotonic()
    assert time.monotonic() - start < 2.0
    assert 2.0 > pc() - start and born
    took = time.monotonic() - start
    assert took <= 0.5, "slow"
    elapsed_ms = (time.perf_counter() - start) * 1000
    assert elapsed_ms < 50
    waited, got = _timed(len)
    assert waited < 1 and got
    assert _seconds() < 1
    many = []
    many.append(time.monotonic() - start)
    assert max(many) < 0.3
    assert 0.9 < time.monotonic() - start < 1.6
    assert abs(born - time.time()) < 5
    assert asyncio.get_running_loop().time() - start < 6
    worst = 0.0
    async def heartbeat():
        nonlocal worst
        worst = max(worst, time.perf_counter() - start - 0.01)
    assert worst < 1.0
''')
    assert [line for line, _text in found] == [17, 18, 20, 22, 24, 25, 28, 29, 30, 31, 36]


def test_control_every_folder_pytest_collects_from_is_read(tmp_path, monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "REPO", tmp_path)
    slow = "import time\ndef test_x(start):\n    assert time.monotonic() - start < 2\n"
    for name in ("tests/test_a.py", "pkg/pkg_tests/deep/test_a.py", "new/tests/test_b.py", "tests/e2e/test_c.py",
                 "pkg/shipped.py"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(slow, "utf8")
    folders = '[tool.pytest.ini_options]\ntestpaths = ["pkg/pkg_tests", %s "tests"]\n'
    (tmp_path / "pyproject.toml").write_text(folders % "", "utf8")
    bound = "time.monotonic() - start < 2"
    assert set(_inventory()[0]) == {f"test_a.py {bound}", f"pkg/pkg_tests/deep/test_a.py {bound}"}
    # A folder added to pyproject.toml is read with nothing changed here.
    (tmp_path / "pyproject.toml").write_text(folders % '"new/tests",', "utf8")
    assert f"new/tests/test_b.py {bound}" in _inventory()[0]
    # One that is not there is said, never read as clean.
    (tmp_path / "pyproject.toml").write_text(folders % '"gone/tests",', "utf8")
    with pytest.raises(AssertionError, match="gone/tests"):
        _inventory()


def test_control_two_saved_readings_are_an_elapsed_time():
    found = wall_clock_bounds('''
import time

def _now():
    return time.monotonic()

def _run(call):
    start = time.monotonic()
    call()
    return start, time.monotonic()

def test_planted(probe):
    start = time.monotonic()
    end: float = time.monotonic()
    assert end - start < 5
    assert 5 > (end - start) * 1000
    took = end - start
    assert took < 5
    began, ended = _run(len)
    assert ended - began < 5
    at = {}
    at["asked"] = _now()
    at["answered"] = _now()
    assert at["answered"] - at["asked"] < 5
    marks = [0.0]
    marks.append(time.monotonic())
    assert max(marks) - min(marks) < 5
    probe.asked, probe.answered = time.monotonic(), time.monotonic()
    assert probe.answered - start < 5
    async def answer():
        nonlocal end
        end = time.monotonic()
''')
    assert [line for line, _text in found] == [15, 16, 18, 20, 24, 27, 29]
    # Only one reading saved here (the other is a fixture's, or what a fake wrote
    # on itself), and readings kept in, unpacked from and walked in a list.
    found = wall_clock_bounds('''
import time

class Probe:
    def call(self):
        self.at = time.monotonic()

def test_planted(probe, before, ok):
    start = time.monotonic()
    assert probe.at - start < 5
    assert start - before < 5
    at = {"a": time.monotonic(), "b": time.monotonic()}
    assert at["b"] - at["a"] < 5
    marks = [time.monotonic()]
    first, last = marks
    assert last - first < 5
    assert all(b - a < 5 for a, b in zip(marks, marks[1:]))
    gaps = [b - a for a, b in zip(marks, marks[1:])]
    assert max(gaps) < 5
    for when in marks:
        assert when - before < 5
    end = time.monotonic() if ok else 0.0
    assert end - before < 5
    lasted = {k: v - before for k, v in at.items()}
    assert lasted["a"] < 5
''')
    assert [line for line, _text in found] == [10, 11, 13, 16, 17, 19, 21, 23, 25]
    # No race: a lower bound, an order of moments, a moment less a number of the test's own.
    assert wall_clock_bounds('''
import time

def test_fine(row):
    start = time.monotonic()
    end = time.monotonic()
    assert end - start >= 0.3
    assert start <= end
    assert row["count"] - 1 < 5
    assert end - 5 < row["until"]
    for count, when in zip(row["counts"], [start, end]):
        assert count - row["first"] < 5
    assert end - start < 9  # wall-clock: the product gives up after 0.5 s
''') == []


def test_what_is_no_race_is_not_found():
    assert wall_clock_bounds('''
import time

def test_fine(path, row):
    start = time.monotonic()
    took = time.monotonic() - start
    assert took >= 0.3
    assert time.monotonic() - start > 1
    assert path.stat().st_mtime > time.time() - 60
    assert row["at"] > time.time() - 40 * DAY
    # wall-clock: said on the line above the assert too
    assert took < 9.0
    assert took < 8.0  # wall-clock: the stop's own budget is 2 s, four times over
    cpu = time.thread_time() - start
    assert cpu < 1.0
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        pass
''') == []


def test_a_reason_has_to_say_something():
    planted = "import time\ndef test_x(start):\n    assert time.monotonic() - start < 2  # wall-clock: %s\n"
    assert len(wall_clock_bounds(planted % "ok")) == 1
    assert wall_clock_bounds(planted % "the product gives up after 0.5 s") == []
