"""A browser test waits for the state it asserts; it never reads it at once.

The merge queue of 2026-12-22 failed on ``assert question.is_visible()``: the
Guide's data had arrived, and the box it shows was drawn a moment later. CI
on 1be2000e1 had failed the same way on ``assert not note.is_visible()``
(2026-12-06), and that fix covered only what is no longer shown. Playwright's
``is_visible()``, ``count()``, ``inner_text()`` and the rest answer at once,
so an ``assert`` on any of them races the page's drawing.

The class: in ``tests/e2e``, an ``assert`` whose value comes from such a read

* in the assertion itself,
* through a name the read was stored in (``said = card.inner_text()``), or
* through a function of these modules that returns one.

What to write instead is in ``tests/e2e/_waits.py``: ``expect(...)``,
``eventually(...)`` (the value it returns may be asserted: it was waited
for), and ``stays_hidden`` / ``stays_absent`` for what must not come. A read
that decides a branch, or is the expected value of an ``expect``, is no
assertion and is not looked at. ``page.evaluate(...)`` is outside the rule:
it runs the test's own script, and cannot be told from a pure computation.

A read that must be at once says why, on the assertion's own lines:
``# read at once: <the reason>``. Fixed waits have their own gate
(``tests/test_observation_order.py``).
"""

from __future__ import annotations

import ast
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HELPER = "tests/e2e/_waits.py"
MARK = re.compile(r"#\s*read at once:\s*(.*)")

#: Playwright's reads that answer with what is there now.
READS = frozenset({
    "is_visible", "is_hidden", "is_enabled", "is_disabled", "is_checked", "is_editable", "inner_text",
    "text_content", "inner_html", "get_attribute", "input_value", "count", "all_inner_texts",
    "all_text_contents", "bounding_box", "aria_snapshot",
})

ADVICE = (
    "an assert on a read that does not wait: it races the page's drawing. From tests.e2e._waits use "
    "expect(x).to_be_visible() / .to_have_text(...) / .to_have_count(n) / .to_have_attribute(...), "
    "eventually(x, read, check) for what expect has no word for, or stays_hidden(x) / stays_absent(x) for "
    "what must never come. A read that must be at once says '# read at once: <why>' on its line: "
)

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _called(node: ast.Call) -> str:
    return getattr(node.func, "attr", getattr(node.func, "id", ""))


def _is_read(node: ast.AST) -> bool:
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in READS):
        return False
    # "text".count("x") and [..].count(x) take what to count; a locator's takes nothing.
    return node.func.attr != "count" or not (node.args or node.keywords)


def _unwaited(node: ast.AST) -> Iterator[ast.AST]:
    """*node* and what is in it, but for what ``eventually`` reads again."""
    yield node
    if isinstance(node, ast.Call) and _called(node) == "eventually":
        return
    for child in ast.iter_child_nodes(node):
        yield from _unwaited(child)


def _own(function: ast.AST) -> Iterator[ast.AST]:
    """The nodes of *function*, without those of the functions inside it."""
    for child in ast.iter_child_nodes(function):
        yield child
        if not isinstance(child, _FUNCTIONS):
            yield from _own(child)


def _bindings(function: ast.AST) -> Iterator[tuple[str, int, ast.AST, bool]]:
    """(name, line, value, whole) for each value a name of *function* is
    given; not whole when it joins what the name holds (``out["n"] = ...``)."""
    for node in _own(function):
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign, ast.NamedExpr)) and node.value is not None:
            targets, value = [node.target], node.value
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            targets, value = [node.target], node.iter
        elif isinstance(node, ast.Call) and _called(node) in ("append", "extend", "update") and node.args:
            targets, value = [node.func], ast.Tuple(elts=node.args, ctx=ast.Load())
        else:
            continue
        for target in targets:
            parts = target.elts if isinstance(target, (ast.Tuple, ast.List)) else [target]
            for part in parts:
                whole = isinstance(part, ast.Name) and not isinstance(node, ast.AugAssign)
                while isinstance(part, (ast.Subscript, ast.Attribute, ast.Starred)):
                    part = part.value
                if isinstance(part, ast.Name):
                    yield part.id, node.lineno, value, whole


class _Module:
    def __init__(self, tree: ast.AST, imported: frozenset[str] = frozenset()) -> None:
        self.scopes = [tree, *(n for n in ast.walk(tree) if isinstance(n, _FUNCTIONS))]
        self.names: dict[int, list[tuple[str, int, bool, bool]]] = {id(s): [] for s in self.scopes}
        self.helpers: set[str] = set(imported)
        while self._learn():
            pass

    def raced(self, node: ast.AST, scope: ast.AST, line: int) -> bool:
        held: dict[str, bool] = {}
        for name, at, read, whole in self.names[id(scope)]:
            if at < line:
                held[name] = read or (not whole and held.get(name, False))
        for part in _unwaited(node):
            if _is_read(part):
                return True
            if isinstance(part, ast.Call) and isinstance(part.func, ast.Name) and part.func.id in self.helpers:
                return True
            if isinstance(part, ast.Name) and held.get(part.id):
                return True
        return False

    def _learn(self) -> bool:
        """One pass over the names and helpers; True while it finds more."""
        before = len(self.helpers), self._reads_held()
        for scope in self.scopes:
            self.names[id(scope)] = [(name, line, self.raced(value, scope, line), whole)
                                     for name, line, value, whole in sorted(_bindings(scope), key=lambda b: b[1])]
            if isinstance(scope, _FUNCTIONS) and any(
                    isinstance(n, ast.Return) and n.value is not None and self.raced(n.value, scope, n.lineno)
                    for n in _own(scope)):
                self.helpers.add(scope.name)
        return before != (len(self.helpers), self._reads_held())

    def _reads_held(self) -> int:
        return sum(read for rows in self.names.values() for _name, _line, read, _whole in rows)


def _imported_helpers(tree: ast.AST, helpers: dict[str, set[str]]) -> frozenset[str]:
    """The names *tree* imports that return a read in the module they are from."""
    return frozenset(name.asname or name.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
                     for name in n.names if name.name in helpers.get((n.module or "").rpartition(".")[2], ()))


def helpers_of(sources: dict[str, str]) -> dict[str, set[str]]:
    """module -> its functions that return a read, its own or an imported one."""
    trees = {name: ast.parse(source) for name, source in sources.items()}
    helpers: dict[str, set[str]] = {}
    while True:
        grown = {name: _Module(tree, _imported_helpers(tree, helpers)).helpers for name, tree in trees.items()}
        if grown == helpers:
            return helpers
        helpers = grown


def raced_asserts(source: str, helpers: dict[str, set[str]] | None = None) -> list[int]:
    """The lines of *source* that assert on a read that did not wait, without
    a reason on the assertion's own lines. A reason nothing needs is one too."""
    tree = ast.parse(source)
    lines, found, used = source.splitlines(), [], set()
    module = _Module(tree, _imported_helpers(tree, helpers or {}))
    for scope in module.scopes:
        for node in _own(scope):
            if not isinstance(node, ast.Assert) or not module.raced(node.test, scope, node.lineno):
                continue
            span = range(node.lineno, (node.end_lineno or node.lineno) + 1)
            reasons = [n for n in span if (m := MARK.search(lines[n - 1])) and len(m[1].split()) >= 3]
            used.update(reasons)
            if not reasons:
                found.append(node.lineno)
    stale = [n for n, line in enumerate(lines, 1) if MARK.search(line) and n not in used and n not in found]
    return sorted(found + stale)


def expects_from_elsewhere(source: str) -> list[int]:
    """Where ``expect`` comes from Playwright itself, with its 5 seconds."""
    return [n.lineno for n in ast.walk(ast.parse(source)) if isinstance(n, ast.ImportFrom)
            and (n.module or "").startswith("playwright") and any(a.name == "expect" for a in n.names)]


def _e2e_files() -> list[Path]:
    listed = subprocess.run(["git", "ls-files", "tests/e2e/*.py"], cwd=ROOT, capture_output=True, text=True,
                            check=True).stdout.split()
    return [ROOT / p for p in listed if p != HELPER and (ROOT / p).is_file()]


def _sources() -> dict[str, str]:
    sources = {p.stem: p.read_text(encoding="utf-8") for p in _e2e_files()}
    assert len(sources) > 50, "the browser tests were not found"
    return sources


def test_no_browser_test_asserts_on_a_read_that_does_not_wait():
    sources = _sources()
    helpers = helpers_of(sources)
    bad = [f"tests/e2e/{name}.py:{n}" for name, source in sources.items() for n in raced_asserts(source, helpers)]
    assert not bad, ADVICE + ", ".join(bad)


def test_every_expect_waits_as_long_as_the_helper_says():
    bad = [f"tests/e2e/{name}.py:{n}" for name, source in _sources().items() for n in expects_from_elsewhere(source)]
    assert not bad, f"import expect from {HELPER}: Playwright's own gives up after 5 seconds: " + ", ".join(bad)


def _lines(body: str) -> list[int]:
    return raced_asserts("def t(page, x, y):\n    " + body.replace("\n", "\n    ") + "\n")


def test_negative_control_the_lines_that_failed_on_ci_are_found():
    # The merge queue, 2026-12-22; and 1be2000e1, 2026-12-06.
    assert _lines('assert x.is_visible() and x.get_attribute("maxlength") == "1000"') == [2]
    assert _lines('assert not x.locator(".model-detail-price-note").is_visible()') == [2]
    for read in ("x.is_hidden(), 'gone'", "x.is_visible() is False", "x.count() == 0", "not x.count()",
                 "x.inner_text().strip() == 'a'", "'a' in (x.text_content() or '')", "x.input_value() == ''",
                 "x.is_checked()", "x.is_disabled()", "x.is_enabled()", "page.inner_text('#a') == 'b'",
                 "x.bounding_box()['height'] >= 44", "all(b.is_visible() for b in y)", "x.all_inner_texts() == ['a']"):
        assert _lines(f"assert {read}") == [2], read


def test_negative_control_a_read_that_took_a_detour_is_found():
    assert _lines("said = x.inner_text()\nassert 'a' in said") == [3]
    assert _lines("said = x.inner_text().strip()\nshort = said[:3]\nassert short == 'a'") == [4]
    assert _lines("said: str = x.inner_text()\nassert said") == [3]
    assert _lines("a, b = x.count(), y.count()\nassert a == b") == [3]
    assert _lines("out = {}\nout['n'] = x.count()\nassert out == {'n': 1}") == [4]
    assert _lines("out = {}\nout['n'] = x.count()\nout['m'] = 1\nassert out['n'] == 1") == [5]
    assert _lines("out = []\nfor b in y:\n    out.append(b.inner_text())\nassert out == ['a']") == [5]
    assert _lines("for word in x.all_inner_texts():\n    assert word") == [3]
    helper = "def words(x):\n    said = x.inner_text()\n    return said.split()\n\n\n"
    assert raced_asserts(helper + "def t(x):\n    assert words(x) == ['a']\n") == [7]
    # The same helper, imported, and through a second module that passes it on.
    sources = {"test_a": helper, "test_b": "from tests.e2e.test_a import words\ndef n(x):\n    return len(words(x))\n",
               "test_c": "from tests.e2e.test_b import n as count\ndef t(x):\n    assert count(x) == 1\n"}
    assert raced_asserts(sources["test_c"], helpers_of(sources)) == [3]


def test_what_waits_or_asserts_nothing_passes():
    for fine in ("expect(x).to_be_visible()", "x.wait_for(state='hidden', timeout=10000)", "stays_hidden(x)",
                 "eventually(x, lambda at: at.inner_text(), lambda said: 'a' in said)",
                 "said = eventually(x, lambda at: at.inner_text())\nassert 'b' not in said",
                 "if x.is_visible():\n    x.click()", "before = x.count()\nexpect(x).to_have_count(before)",
                 "before = x.count()\nbefore = 3\nassert before == 3", "assert 'aab'.count('a') == 2",
                 "assert page.evaluate('() => window.ready')"):
        assert _lines(fine) == [], fine


def test_a_reason_excuses_one_line_and_must_be_one():
    assert _lines("assert x.is_hidden()  # read at once: the frame before the fade is the subject") == []
    assert _lines("assert x.is_hidden(), (\n    'gone')  # read at once: the first frame is the subject") == []
    assert _lines("assert x.is_hidden()  # read at once:") == [2], "a mark without a reason"
    assert _lines("assert x.is_hidden()  # never shown") == [2], "the former gate's mark"
    assert _lines("expect(x).to_be_hidden()  # read at once: nothing here reads at once") == [2], "a stale mark"


class _Page:
    """As much of a page as ``eventually`` uses: each pause draws one step."""

    def __init__(self, *steps):
        self.steps = list(steps)

    def wait_for_timeout(self, _ms):
        if len(self.steps) > 1:
            self.steps.pop(0)


class _Watched:
    """A locator that comes, or never does."""

    def __init__(self, comes: bool) -> None:
        self.comes, self.first = comes, self

    def filter(self, *, visible: bool):
        assert visible
        return self

    def wait_for(self, *, state: str, timeout: float) -> None:
        from playwright.sync_api import TimeoutError as PlaywrightTimeout

        assert state in ("visible", "attached") and 0 < timeout <= 1000
        if not self.comes:
            raise PlaywrightTimeout("nothing came")


def test_the_helpers_wait_for_what_comes_and_refuse_what_must_not():
    pytest.importorskip("playwright")
    from tests.e2e._waits import eventually, stays_absent, stays_hidden

    drawn = eventually(_Page("", "", "drawn"), lambda page: page.steps[0], lambda said: said == "drawn")
    assert drawn == "drawn", "the value that passed is the one returned"
    with pytest.raises(AssertionError, match="the title.*last read: 'old'"):
        eventually(_Page("old"), lambda page: page.steps[0], lambda said: said == "new", "the title", timeout=20)
    for never in (stays_hidden, stays_absent):
        never(_Watched(comes=False))
        with pytest.raises(AssertionError, match="no card"):
            never(_Watched(comes=True), "no card")


def test_negative_control_an_expect_with_playwrights_own_five_seconds_is_found():
    assert expects_from_elsewhere("from playwright.sync_api import expect, sync_playwright\n") == [1]
    assert expects_from_elsewhere("def t():\n    from playwright.sync_api import expect\n") == [2]
    assert expects_from_elsewhere("from tests.e2e._waits import expect\n") == []
