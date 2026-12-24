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
have ``test_observation_order.py``) for an assert, or an ``if`` that fails the
test, that holds elapsed wall-clock time under a bound, whether the clock is
read in the difference or a reading was saved before (``ended - started``,
``ended < started + 5``). The limit a waiting ``while`` reads the clock against
is no such bound: it ends a wait that hangs. A lower bound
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
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

import pytest

REPO = Path(__file__).resolve().parents[1]
KNOWN = REPO / "tests" / "fixtures" / "existing_wall_clock_bounds.txt"
_CLOCKS = {"time", "monotonic", "perf_counter", "time_ns", "monotonic_ns", "perf_counter_ns", "default_timer"}
#: The answers of ``datetime`` that are the clock's.
_DATES = {"now", "utcnow", "today"}
_HOLDS_A_CLOCK = re.compile(r"^\s*(?:import|from) .*\b(?:date)?time(?:it)?\b|loop\w*(?:\(\))?\.time\(\)", re.MULTILINE)
#: Calls whose answer is of the kind they were given: a time, or a reading.
_SAME_KIND = {"abs", "round", "min", "max", "float", "int", "sum", "sorted", "median", "run", "list", "tuple",
              "reversed", "enumerate", "zip", "pairwise"}
#: Methods, and parts of a ``timedelta``, that have the kind of what they are read from.
_KEEPS = {"values", "items", "total_seconds", "timestamp", "astimezone", "replace"}
_PARTS = {"seconds", "microseconds", "days"}
_TELLS = (ast.Assign, ast.NamedExpr, ast.AnnAssign, ast.For, ast.AsyncFor, ast.comprehension, ast.Return,
          ast.Assert, ast.If, ast.While)
#: The clocks a busy runner does not move.
_PROCESSOR = re.compile(r"\b(?:thread|process)_time(?:_ns)?\(")
_REASON = re.compile(r"#\s*wall-clock:\s*\S.{14,}")


def _within(scope: ast.AST) -> Iterator[ast.AST]:
    """Every node of a function, or of a module less its functions and classes."""
    if not isinstance(scope, ast.Module):
        yield from ast.walk(scope)
        return
    for statement in scope.body:
        if not isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield from ast.walk(statement)


def _fails(body: list[ast.stmt]) -> bool:
    """Whether these statements end the test as failed."""
    return any(isinstance(node, ast.Raise)
               or isinstance(node, ast.Assert) and isinstance(node.test, ast.Constant) and not node.test.value
               or isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
               and getattr(node.value.func, "attr", getattr(node.value.func, "id", "")) == "fail" for node in body)


def _verdicts(nodes: list[ast.AST]) -> Iterator[tuple[ast.stmt, ast.expr, bool, bool]]:
    """``(statement, condition, what it has to be, whether it waits in a loop)``."""
    waiting = {id(n) for loop in nodes if isinstance(loop, ast.While)
               for part in loop.body for n in ast.walk(part)}
    for node in nodes:
        if isinstance(node, ast.Assert):
            yield node, node.test, True, id(node) in waiting
        elif isinstance(node, ast.If):
            if _fails(node.body):
                yield node, node.test, False, id(node) in waiting
            if _fails(node.orelse):
                yield node, node.test, True, id(node) in waiting


def _smaller(test: ast.AST, holds: bool) -> Iterator[tuple[ast.Compare, ast.expr, ast.expr]]:
    """``(comparison, small, big)`` of all *test* says when it is *holds*."""
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        yield from _smaller(test.operand, not holds)
        return
    if isinstance(test, ast.Compare):
        sides = [test.left, *test.comparators]
        for op, left, right in zip(test.ops, sides, sides[1:], strict=False):
            if isinstance(op, (ast.Lt, ast.LtE)):
                yield (test, left, right) if holds else (test, right, left)
            elif isinstance(op, (ast.Gt, ast.GtE)):
                yield (test, right, left) if holds else (test, left, right)
    for part in ast.iter_child_nodes(test):
        yield from _smaller(part, holds)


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
        if isinstance(node.func, ast.Attribute) and node.func.attr in _KEEPS:
            return [node.func.value]
        return node.args if getattr(node.func, "id", getattr(node.func, "attr", "")) in _SAME_KIND else []
    return [node.value] if isinstance(node, ast.Attribute) and node.attr in _PARTS else []


class _Names(NamedTuple):
    """What a function's names hold: elapsed times, and a clock's readings."""

    elapsed: set[str]
    readings: set[str]
    #: A reading and a length: the moment a bound ends (``start + 5``).
    limits: set[str]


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
        self.dates: set[str] = set()
        self._told: dict[ast.AST, list[ast.AST]] = {}
        #: What the module's own names hold, for every function of it.
        self.shared = _Names(set(), set(), set())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                self.modules |= {a.asname or a.name for a in node.names if a.name in ("time", "timeit")}
                self.dates |= {f"{a.asname or a.name}.{kind}" for a in node.names if a.name == "datetime"
                               for kind in ("datetime", "date")}
            elif isinstance(node, ast.ImportFrom) and node.module in ("time", "timeit"):
                self.clocks |= {a.asname or a.name for a in node.names if a.name in _CLOCKS}
            elif isinstance(node, ast.ImportFrom) and node.module == "datetime":
                self.dates |= {a.asname or a.name for a in node.names if a.name in ("datetime", "date")}
        functions = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        while True:  # a helper may return another's
            self.shared = self.names(tree)
            before = [{name: set(at) for name, at in found.items()} for found in (self.helpers, self.stamps)]
            for function in functions:
                names = self.names(function)
                for node in self.told(function):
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
            if func.attr in _DATES and ast.unparse(func.value) in self.dates:
                return True
            return func.attr in _CLOCKS and isinstance(func.value, ast.Name) and func.value.id in self.modules
        return isinstance(func, ast.Name) and func.id in self.clocks

    @staticmethod
    def _fixed(node: ast.AST, names: _Names) -> bool:
        """A length, not a moment: ``time.time() - 40 * DAY`` is a moment."""
        if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "timedelta":
            return True
        named = [n for n in ast.walk(node) if isinstance(n, (ast.Name, ast.Attribute, ast.Call, ast.Subscript))]
        modules = {id(n.value) for n in named if isinstance(n, ast.Attribute)}
        return all(isinstance(n, (ast.Name, ast.Attribute)) and ast.unparse(n) not in names.readings
                   and (n.id if isinstance(n, ast.Name) else n.attr).isupper() for n in named if id(n) not in modules)

    def limit(self, node: ast.AST, names: _Names) -> bool:
        """Whether *node* is a reading and a length: ``start + 5``."""
        if isinstance(node, (ast.Name, ast.Attribute)) and ast.unparse(node) in names.limits:
            return True
        return isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add) and any(
            self.reading(side, names) or self.limit(side, names) for side in (node.left, node.right))

    def bounded(self, small: ast.AST, big: ast.AST, names: _Names, waiting: bool) -> bool:
        """Whether ``small < big`` holds elapsed time under a bound. In a loop that
        waits, the clock read against its limit is the wait's own end, not a bound."""
        if self.elapsed(small, names):
            return True
        if self.reading(small, names) and self.limit(big, names):
            return not (waiting and any(self._clock(n) for n in ast.walk(small)))
        # ``end - 5 < start``
        return (isinstance(small, ast.BinOp) and isinstance(small.op, ast.Sub) and self.reading(small.left, names)
                and (self.reading(big, names) or self.limit(big, names)))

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
            return ast.unparse(node) in names.elapsed or any(self.elapsed(part, names) for part in _holding(node))
        if isinstance(node, ast.BinOp):
            if isinstance(node.op, ast.Sub):
                if any(self._clock(n) for side in (node.left, node.right) for n in ast.walk(side)):
                    # A length taken off an elapsed time leaves one: ``clock() - start - 0.01``.
                    return not self._fixed(node.right, names) or self.elapsed(node.left, names)
                # One of the two may come from elsewhere: a parameter, or what a fake wrote on itself.
                sides = [self.reading(side, names) for side in (node.left, node.right)]
                if any(sides) and (all(sides) or not (self._fixed(node.left, names) or self._fixed(node.right, names)
                                                      or _PROCESSOR.search(ast.unparse(node)))):
                    return True
            return self.elapsed(node.left, names) or self.elapsed(node.right, names)
        if isinstance(node, ast.Call):
            name = getattr(node.func, "id", getattr(node.func, "attr", ""))
            if None in self.helpers.get(name, ()):
                return True
        return any(self.elapsed(part, names) for part in _holding(node))

    def told(self, scope: ast.AST) -> list[ast.AST]:
        """What *scope* binds, returns and decides, walked once."""
        if scope not in self._told:
            self._told[scope] = [node for node in _within(scope) if isinstance(node, _TELLS) or isinstance(
                node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "append" and node.args]
        return self._told[scope]

    def names(self, function: ast.AST) -> _Names:
        """The names of *function*, and of its module, that hold a time."""
        found = _Names(*map(set, self.shared))
        while True:
            before = [len(kind) for kind in found]
            for node in self.told(function):
                if isinstance(node, ast.Assign):
                    for target in node.targets:
                        self._bind(target, node.value, found)
                elif isinstance(node, (ast.NamedExpr, ast.AnnAssign)) and node.value is not None:
                    self._bind(node.target, node.value, found)
                elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
                    self._bind(node.target, node.iter, found)
                elif isinstance(node, ast.Call):
                    self._bind(node.func.value, node.args[0], found)
            if before == [len(kind) for kind in found]:
                return found

    def _bind(self, target: ast.AST, value: ast.AST, found: _Names) -> None:
        for holds, helpers, kind in ((self.elapsed, self.helpers, found.elapsed),
                                     (self.reading, self.stamps, found.readings),
                                     (self.limit, {}, found.limits)):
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
    """``(line, comparison)`` of every assert in *source*, and every ``if`` that
    fails the test, that holds elapsed wall-clock time under a bound and does
    not say why on its line."""
    if not _HOLDS_A_CLOCK.search(source):
        return []
    tree = ast.parse(source)
    reader = _Reader(tree)
    if not (reader.modules or reader.clocks or reader.dates or "loop" in source):
        return []
    lines = source.splitlines()
    found: dict[tuple[int, int], tuple[int, str]] = {}
    functions = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    for function in functions:
        verdicts = list(_verdicts(reader.told(function)))
        names = reader.names(function) if verdicts else reader.shared
        for node, test, holds, waiting in verdicts:
            for compare, small, big in _smaller(test, holds):
                if waiting and isinstance(node, ast.If) and any(reader._clock(n) for n in ast.walk(test)):
                    continue  # the wait's own end
                if reader.bounded(small, big, names, waiting) and not _REASON.search(
                        "\n".join(lines[max(0, node.lineno - 2):compare.end_lineno])):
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


@pytest.mark.parametrize(("planted", "says"), [
    # The bound moved to the other side of the comparison.
    ("assert end < start + 5", "end < start + 5"),
    ("assert start + LIMIT >= end", "start + LIMIT >= end"),
    ("assert end - 5 < start", "end - 5 < start"),
    ("deadline = time.monotonic() + 5\n    assert time.monotonic() < deadline", "time.monotonic() < deadline"),
    ("deadline = start + 5\n    assert time.monotonic() < deadline", "time.monotonic() < deadline"),
    # Dates.
    ("a = datetime.now(UTC)\n    b = datetime.now(UTC)\n    assert (b - a).total_seconds() < 5",
     "(b - a).total_seconds() < 5"),
    ("a = dt.datetime.utcnow()\n    assert (dt.datetime.utcnow() - a).seconds < 5",
     "(dt.datetime.utcnow() - a).seconds < 5"),
    ("a = datetime.now()\n    assert datetime.now() - a < timedelta(seconds=5)",
     "datetime.now() - a < timedelta(seconds=5)"),
    ("a = datetime.now()\n    assert datetime.now() < a + timedelta(seconds=5)",
     "datetime.now() < a + timedelta(seconds=5)"),
    # A failure with no assert, and a bound said the other way round.
    ("took = end - start\n    if took > 5:\n        pytest.fail('slow')", "took > 5"),
    ("if end - start >= 5:\n        raise AssertionError('slow')", "end - start >= 5"),
    ("if end - start < 5:\n        pass\n    else:\n        assert False", "end - start < 5"),
    ("if not end - start < 5:\n        pytest.fail('slow')", "end - start < 5"),
    ("assert not end - start > 5", "end - start > 5"),
    ("took = end - start\n    assert not (took >= 5)", "took >= 5"),
    # The module's own clock reading, in capitals or not.
    ("assert time.time() - T0 < 5", "time.time() - T0 < 5"),
    ("assert end - T0 < 5", "end - T0 < 5"),
    ("assert end < T0 + 5", "end < T0 + 5"),
])
def test_control_a_bound_said_another_way_is_found(planted, says):
    found = wall_clock_bounds("import time\nimport datetime as dt\nimport pytest\n"
                              "from datetime import UTC, datetime, timedelta\nT0 = time.time()\nLIMIT = 5\n"
                              "def test_planted():\n    start = time.monotonic()\n    end = time.monotonic()\n    "
                              + planted + "\n")
    assert [text for _line, text in found] == [says]


def test_a_waits_own_end_and_a_lower_bound_are_no_race():
    assert wall_clock_bounds('''
import time
import pytest
from datetime import datetime, timedelta

T0 = time.time()
DAY = 86400

def said():
    took = time.time() - T0
    print(took)

def test_a_name_another_function_uses(took):
    assert took < 5

async def until(done, row):
    start = time.monotonic()
    deadline = start + 30
    while not done():
        assert time.monotonic() < deadline, "never"
        if time.monotonic() > deadline or time.monotonic() - start > 30:
            pytest.fail("never")
    end = time.monotonic()
    assert end >= start + 0.3 and start + 0.3 <= end
    assert start < end - 0.3
    assert not end - start < 0.3
    assert T0 <= time.time()
    if end - start < 0.3:
        pytest.fail("it did not wait")
    if end - start > 5:
        print("slow, and said")
    assert row["until"] <= time.time() + 40 * DAY
    assert row["made"] > datetime.now() - timedelta(hours=1)
    # wall-clock: the product gives up after 0.5 s, ten times over
    if end - start > 5:
        pytest.fail("slow")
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
