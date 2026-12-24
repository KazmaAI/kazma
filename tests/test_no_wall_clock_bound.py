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

This reads every test (the browser tests have ``test_observation_order.py``)
for an assert that holds elapsed wall-clock time under a bound. A lower bound
(``took >= 0.3``) is no race: a slow runner only makes it truer. One whose
bound is the product's own rule, with room for a busy runner, says so on its
line or the one above: ``# wall-clock: <why>``. The ones that stood when this was written are
in ``fixtures/existing_wall_clock_bounds.txt``, which only shrinks: a new one
fails, and so does a line whose assert is gone.
"""

from __future__ import annotations

import ast
import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).parent
KNOWN = ROOT / "fixtures" / "existing_wall_clock_bounds.txt"
_CLOCKS = {"time", "monotonic", "perf_counter", "time_ns", "monotonic_ns", "perf_counter_ns", "default_timer"}
#: Something called and subtracted from, or subtracted: any clock, whatever its name.
_READS_A_CLOCK = re.compile(r"\(\)[ )]*-|-[ (]*[\w.]+\(\)")
_HOLDS_A_CLOCK = re.compile(r"^\s*(?:import|from) .*\btime(?:it)?\b|loop\w*(?:\(\))?\.time\(\)", re.MULTILINE)
_REASON = re.compile(r"#\s*wall-clock:\s*\S.{14,}")


class _Reader:
    """The elapsed times one module reads: a clock's answer less an earlier
    one, itself or through a name, a list or a helper of the module."""

    def __init__(self, tree: ast.Module) -> None:
        self.modules: set[str] = set()
        self.clocks: set[str] = set()
        #: A helper that returns elapsed time -> where in its answer (None: all of it).
        self.helpers: dict[str, set[int | None]] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                self.modules |= {a.asname or a.name for a in node.names if a.name in ("time", "timeit")}
            elif isinstance(node, ast.ImportFrom) and node.module in ("time", "timeit"):
                self.clocks |= {a.asname or a.name for a in node.names if a.name in _CLOCKS}
        functions = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        while True:  # a helper may return another's
            before = {name: set(at) for name, at in self.helpers.items()}
            for function in functions:
                names = self.names(function)
                for node in ast.walk(function):
                    if isinstance(node, ast.Return) and node.value is not None:
                        parts = node.value.elts if isinstance(node.value, ast.Tuple) else [node.value]
                        whole = not isinstance(node.value, ast.Tuple)
                        for at, part in enumerate(parts):
                            if self.elapsed(part, names):
                                self.helpers.setdefault(function.name, set()).add(None if whole else at)
            if before == self.helpers:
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

    def elapsed(self, node: ast.AST, names: set[str]) -> bool:
        """Whether *node* is a length of time that was measured."""
        if isinstance(node, ast.Await):
            return self.elapsed(node.value, names)
        if isinstance(node, ast.Name):
            return node.id in names
        if isinstance(node, ast.Subscript):
            return self.elapsed(node.value, names)
        if isinstance(node, ast.BinOp):
            if isinstance(node.op, ast.Sub) and any(self._clock(n) for side in (node.left, node.right)
                                                    for n in ast.walk(side)):
                # A length taken off an elapsed time leaves one: ``clock() - start - 0.01``.
                return not self._fixed(node.right) or self.elapsed(node.left, names)
            return self.elapsed(node.left, names) or self.elapsed(node.right, names)
        if isinstance(node, ast.Call):
            name = getattr(node.func, "id", getattr(node.func, "attr", ""))
            if None in self.helpers.get(name, ()):
                return True
            if name in ("abs", "round", "min", "max", "float", "int", "sum", "sorted", "median", "run"):
                return any(self.elapsed(arg, names) for arg in node.args)
        return False

    def names(self, function: ast.AST) -> set[str]:
        """The names of *function* that hold elapsed time."""
        found: set[str] = set()
        while True:
            before = len(found)
            for node in ast.walk(function):
                if isinstance(node, ast.Assign):
                    for target in node.targets:
                        self._bind(target, node.value, found)
                elif isinstance(node, ast.NamedExpr):
                    self._bind(node.target, node.value, found)
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                        and node.func.attr == "append" and node.args and self.elapsed(node.args[0], found) \
                        and isinstance(node.func.value, ast.Name):
                    found.add(node.func.value.id)
            if len(found) == before:
                return found

    def _bind(self, target: ast.AST, value: ast.AST, found: set[str]) -> None:
        if isinstance(target, ast.Subscript):
            target = target.value  # took["turn"] = ...
        if isinstance(target, ast.Name) and self.elapsed(value, found):
            found.add(target.id)
        if not isinstance(target, ast.Tuple):
            return
        value = value.value if isinstance(value, ast.Await) else value
        calls = [n for n in ast.walk(value) if isinstance(n, ast.Call)]
        places = {at for call in calls for at in self.helpers.get(getattr(call.func, "id", ""), ())}
        for at, part in enumerate(target.elts):
            given = value.elts[at] if isinstance(value, ast.Tuple) and at < len(value.elts) else None
            if isinstance(part, ast.Name) and (at in places or given is not None and self.elapsed(given, found)):
                found.add(part.id)


def wall_clock_bounds(source: str) -> list[tuple[int, str]]:
    """``(line, comparison)`` of every assert in *source* that holds elapsed
    wall-clock time under a bound and does not say why on its line."""
    if not (_HOLDS_A_CLOCK.search(source) and _READS_A_CLOCK.search(source)):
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


def _inventory() -> tuple[Counter[str], dict[str, int]]:
    counted: Counter[str] = Counter()
    where: dict[str, int] = {}
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if rel.startswith("e2e/"):
            continue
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
