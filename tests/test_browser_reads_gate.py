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

A script (``page.evaluate``) may read the page or only compute, and cannot be
told apart by its text. Where it stands can: run while the last thing done
was an action (a click, a key, a new address or size) it reads a page still
drawing that, and is such a read. After a wait it is not looked at; nor is
one that asks the server (``fetch``), whose answer it waits for itself. What
this does not see: an action a script does (``KazmaChat.sendMessage()``), a
wait for some other thing than the one read, and ``page.url``.

``wait_for_function`` waits for a plain answer only. A promise (``async``, a
``fetch``, ``new Promise``) is a yes to it whatever it resolves to, so such a
wait waits for nothing: refused too.

And a check must be able to fail. Refused with the rest

* a comparison that always holds (``count() >= 0``, ``or True``),
* a check behind an ``if`` on the page's own state, with none in its
  ``else``: when the page did not come that far, nothing was checked,
* a check in a loop (or an ``all(...)``) over what the page holds, when
  nothing in the function says it holds anything.

What to write instead is in ``tests/e2e/_waits.py``: ``expect(...)``,
``eventually(...)`` (the value it returns may be asserted: it was waited
for), ``stays_hidden`` / ``stays_absent`` / ``keeps`` for what must not come
or change, and ``at_rest`` before a layout is measured. A read
that decides a branch, or is the expected value of an ``expect``, is no
assertion and is not looked at.

A read that must be at once says why, on the assertion's own lines:
``# read at once: <the reason>``. Fixed waits have their own gate
(``tests/test_observation_order.py``).
"""

from __future__ import annotations

import ast
import re
import subprocess
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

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
    "what must never come; at_rest(page) before measuring a layout. A read that must be at once says "
    "'# read at once: <why>' on its line: "
)
IDLE_ADVICE = (
    "a check that can check nothing: it always holds, stands behind an 'if' on the page's own state, or loops over "
    "what the page may not hold. Bring the page to the state (hold the model, finish the turn, wait for the rows) "
    "and check it always, or say '# read at once: <why>' on the line: "
)

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)

#: The test's own script, run in the page. It may read the page or only
#: compute, so it counts as a read when the last thing done was an action.
SCRIPTS = frozenset({"evaluate", "evaluate_all"})
ACTIONS = frozenset({
    "click", "dblclick", "press", "press_sequentially", "fill", "type", "check", "uncheck", "set_checked",
    "select_option", "set_input_files", "tap", "hover", "drag_to", "focus", "blur", "goto", "reload", "go_back",
    "go_forward", "set_viewport_size", "dispatch_event",
})
#: What waits for a state of the page. ``wait_for_timeout`` waits for none.
WAITS = frozenset({
    "at_rest", "eventually", "keeps", "stays_hidden", "stays_absent", "wait_for", "wait_for_function", "wait_for_selector",
    "wait_for_url", "wait_for_load_state",
})


def _called(node: ast.Call) -> str:
    return getattr(node.func, "attr", getattr(node.func, "id", ""))


def _asks_the_server(call: ast.Call) -> bool:
    return any(isinstance(a, ast.Constant) and isinstance(a.value, str) and "fetch(" in a.value for a in call.args)


def _is_read(node: ast.AST) -> bool:
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in READS):
        return False
    # "text".count("x") and [..].count(x) take what to count; a locator's takes nothing.
    return node.func.attr != "count" or not (node.args or node.keywords)


def _holds_the_page(node: ast.AST) -> bool:
    """A script's answer, or the elements a locator finds (``x.all()``)."""
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and (
        node.func.attr in SCRIPTS and not _asks_the_server(node)
        or node.func.attr == "all" and not node.args and not node.keywords)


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


def _calls(node: ast.AST) -> Iterator[ast.Call]:
    """The calls of *node* in the order they are made, but for those of a
    lambda or a function defined there, and what ``eventually`` reads again."""
    if isinstance(node, (ast.Lambda, *_FUNCTIONS)):
        return
    if not (isinstance(node, ast.Call) and _called(node) in WAITS):
        for child in ast.iter_child_nodes(node):
            yield from _calls(child)
    if isinstance(node, ast.Call):
        yield node


class Helper(NamedTuple):
    """What a call of one of these modules' functions means to its caller."""

    returns_read: bool  #: a read that did not wait
    asks: bool          #: runs a script before it waits: a read, right after an action
    ends: str           #: what it did last: "act", "wait" or ""


class _Module:
    def __init__(self, tree: ast.AST, imported: dict[str, Helper] | None = None, *, any_script: bool = False) -> None:
        self.any_script = any_script  # every script is a read, whatever came before it
        self.scopes = [tree, *(n for n in ast.walk(tree) if isinstance(n, _FUNCTIONS))]
        self.names: dict[int, list[tuple[str, int, bool, bool]]] = {id(s): [] for s in self.scopes}
        self.helpers: dict[str, Helper] = dict(imported or {})
        self.hurried: set[int] = set()
        self.calls = {id(s): [call for part in getattr(s, "body", []) for call in _calls(part)] for s in self.scopes}
        self.given = {id(s): sorted(_bindings(s), key=lambda b: b[1]) for s in self.scopes}
        self.returned = {id(s): [n for n in _own(s) if isinstance(n, ast.Return) and n.value is not None]
                         for s in self.scopes if isinstance(s, _FUNCTIONS)}
        while self._learn():
            pass

    def _last_done(self, scope: ast.AST, before: str) -> tuple[str, set[int]]:
        """What *scope* did last, begun after *before*, and the scripts it ran
        while the last thing done was an action."""
        done, hurried = before, set()
        for call in self.calls[id(scope)]:
            name = _called(call)
            helper = self.helpers.get(name) if isinstance(call.func, ast.Name) else None
            if done == "act" and (name in SCRIPTS and not _asks_the_server(call) or (helper and helper.asks)):
                hurried.add(id(call))
            if helper:
                done = helper.ends or done
            elif name in WAITS or name.startswith(("to_", "not_to_")):
                done = "wait"
            elif name in ACTIONS or getattr(getattr(call.func, "value", None), "attr", "") in ("mouse", "keyboard"):
                done = "act"
        return done, hurried

    def raced(self, node: ast.AST, scope: ast.AST, line: int) -> bool:
        held: dict[str, bool] = {}
        for name, at, read, whole in self.names[id(scope)]:
            if at < line:
                held[name] = read or (not whole and held.get(name, False))
        for part in _unwaited(node):
            if _is_read(part) or id(part) in self.hurried or (self.any_script and _holds_the_page(part)):
                return True
            if isinstance(part, ast.Call) and isinstance(part.func, ast.Name) and (
                    helper := self.helpers.get(part.func.id)) and helper.returns_read:
                return True
            if isinstance(part, ast.Name) and held.get(part.id):
                return True
        return False

    def _learn(self) -> bool:
        """One pass over the names and helpers; True while it finds more."""
        before = dict(self.helpers), set(self.hurried), self._reads_held()
        for scope in self.scopes:
            ends, hurried = self._last_done(scope, "")
            self.hurried |= hurried
            self.names[id(scope)] = [(name, line, self.raced(value, scope, line), whole)
                                     for name, line, value, whole in self.given[id(scope)]]
            if isinstance(scope, _FUNCTIONS):
                returned = self.returned[id(scope)]
                self.helpers[scope.name] = Helper(
                    any(self.raced(n.value, scope, n.lineno) for n in returned),
                    bool(returned and self._last_done(scope, "act")[1] - hurried), ends)
        return before != (self.helpers, self.hurried, self._reads_held())

    def _reads_held(self) -> int:
        return sum(read for rows in self.names.values() for _name, _line, read, _whole in rows)


def _imported_helpers(tree: ast.AST, helpers: dict[str, dict[str, Helper]]) -> dict[str, Helper]:
    """What *tree* imports from these modules, by the name it has here."""
    return {name.asname or name.name: known[name.name] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
            for known in [helpers.get((n.module or "").rpartition(".")[2], {})] for name in n.names if name.name in known}


def helpers_of(sources: dict[str, str]) -> dict[str, dict[str, Helper]]:
    """module -> what each function it defines or imports means to a caller."""
    trees = {name: ast.parse(source) for name, source in sources.items()}
    helpers: dict[str, dict[str, Helper]] = {}
    while True:
        grown = {name: _Module(tree, _imported_helpers(tree, helpers)).helpers for name, tree in trees.items()}
        if grown == helpers:
            return helpers
        helpers = grown


def _checks(nodes: list[ast.AST]) -> bool:
    """Whether any of *nodes* can fail the test by what it finds."""
    return any(isinstance(n, (ast.Assert, ast.Raise)) or (isinstance(n, ast.Call) and (
        _called(n) in ("eventually", "keeps", "stays_hidden", "stays_absent") or _called(n).startswith(("to_", "not_to_"))))
        for top in nodes for n in ast.walk(top))


def _always_holds(test: ast.AST) -> bool:
    for n in ast.walk(test):
        if isinstance(n, ast.Compare) and len(n.ops) == 1 and isinstance(n.comparators[0], (ast.Constant, ast.UnaryOp)):
            floor = ast.unparse(n.comparators[0])
            counted = isinstance(n.left, ast.Call) and _called(n.left) in ("count", "len")
            if counted and (type(n.ops[0]), floor) in ((ast.GtE, "0"), (ast.Gt, "-1")):
                return True
        if isinstance(n, ast.BoolOp) and isinstance(n.op, ast.Or) and any(
                isinstance(v, ast.Constant) and v.value for v in n.values):
            return True
    return isinstance(test, ast.Tuple) or (isinstance(test, ast.Constant) and bool(test.value))


def _said_to_hold_some(things: ast.AST, scope: ast.AST, loop: ast.AST) -> bool:
    """Something of *scope* outside *loop* checks what *things* are taken
    from: an assert that names them, or an expect or wait on their locator."""
    names = {n.id for n in ast.walk(things) if isinstance(n, ast.Name)} - {"page", "pg", "range", "reversed", "enumerate"}
    located = {ast.unparse(n.func.value) for n in ast.walk(things) if isinstance(n, ast.Call)
               and isinstance(n.func, ast.Attribute) and (_holds_the_page(n) or _is_read(n))}
    inside = {id(n) for n in ast.walk(loop)}
    for n in _own(scope):
        if id(n) in inside:
            continue
        if isinstance(n, ast.Assert) and not (isinstance(n.test, ast.Call) and _called(n.test) == "all") and any(
                isinstance(x, ast.Name) and x.id in names for x in ast.walk(n.test)):
            return True
        if isinstance(n, ast.Call) and (_called(n) in ("to_have_count", "to_be_attached", "to_be_visible", "to_have_text",
                                                       "wait_for", "eventually")) and any(
                place in ast.unparse(n) for place in located):
            return True
    return False


def _idle(node: ast.AST, scope: ast.AST, module: _Module) -> bool:
    """Whether *node* is a check, or guards one, that may check nothing."""
    if isinstance(node, ast.If):
        return (_checks(node.body) and not _checks(node.orelse)
                and module.raced(node.test, scope, node.lineno))
    if isinstance(node, (ast.For, ast.AsyncFor)):
        return (_checks(node.body) and module.raced(node.iter, scope, node.lineno)
                and not _said_to_hold_some(node.iter, scope, node))
    if isinstance(node, ast.Assert):
        if _always_holds(node.test):
            return True
        for n in ast.walk(node.test):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "all" and n.args and isinstance(
                    n.args[0], ast.GeneratorExp):
                over = n.args[0].generators[0].iter
                named = {ast.unparse(v) for b in ast.walk(node.test) if isinstance(b, ast.BoolOp) for v in b.values}
                if (module.raced(over, scope, node.lineno) and ast.unparse(over) not in named
                        and f"len({ast.unparse(over)})" not in ast.unparse(node.test)
                        and not _said_to_hold_some(over, scope, node)):
                    return True
    return False


def _findings(source: str, helpers: dict[str, dict[str, Helper]] | None) -> tuple[list[int], list[int], list[int]]:
    """(raced asserts, idle checks, reasons nothing needs), by line."""
    tree = ast.parse(source)
    known = _imported_helpers(tree, helpers or {})
    lines, found, used = source.splitlines(), ([], []), set()
    module, page_state = _Module(tree, known), _Module(tree, known, any_script=True)
    for scope in module.scopes:
        for node in _own(scope):
            wrong = (isinstance(node, ast.Assert) and module.raced(node.test, scope, node.lineno),
                     _idle(node, scope, page_state))
            if not any(wrong):
                continue
            last = node.body[0].lineno - 1 if isinstance(node, (ast.If, ast.For, ast.AsyncFor)) else node.end_lineno
            reasons = [n for n in range(node.lineno, max(last or 0, node.lineno) + 1)
                       if (m := MARK.search(lines[n - 1])) and len(m[1].split()) >= 3]
            used.update(reasons)
            for lines_found, is_wrong in zip(found, wrong, strict=True):
                if is_wrong and not reasons:
                    lines_found.append(node.lineno)
    stale = [n for n, line in enumerate(lines, 1)
             if MARK.search(line) and n not in used and n not in found[0] and n not in found[1]]
    return sorted(found[0]), sorted(found[1]), stale


def raced_asserts(source: str, helpers: dict[str, dict[str, Helper]] | None = None) -> list[int]:
    """The lines of *source* that assert on a read that did not wait, without
    a reason on the assertion's own lines. A reason nothing needs is one too."""
    raced, _idle_checks, stale = _findings(source, helpers)
    return sorted(raced + stale)


def idle_checks(source: str, helpers: dict[str, dict[str, Helper]] | None = None) -> list[int]:
    """The lines of *source* whose check always holds or may never run."""
    return _findings(source, helpers)[1]


def expects_from_elsewhere(source: str) -> list[int]:
    """Where ``expect`` comes from Playwright itself, with its 5 seconds."""
    return [n.lineno for n in ast.walk(ast.parse(source)) if isinstance(n, ast.ImportFrom)
            and (n.module or "").startswith("playwright") and any(a.name == "expect" for a in n.names)]


_PROMISE = re.compile(r"\basync\b|\.then\(|\bnew Promise\b|\bfetch\(")


def waits_on_a_promise(source: str) -> list[int]:
    """Where ``wait_for_function`` is given a promise: it never asks again.
    A script kept in a name of the module is read there."""
    tree = ast.parse(source)
    named = {target.id: n.value for n in getattr(tree, "body", []) if isinstance(n, ast.Assign)
             for target in n.targets if isinstance(target, ast.Name)}

    def scripts(node: ast.AST) -> Iterator[str]:
        for part in ast.walk(node):
            if isinstance(part, ast.Constant) and isinstance(part.value, str):
                yield part.value
            elif isinstance(part, ast.Name) and part.id in named:
                yield from (c.value for c in ast.walk(named[part.id])
                            if isinstance(c, ast.Constant) and isinstance(c.value, str))

    return [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Call) and _called(n) == "wait_for_function"
            and n.args and any(_PROMISE.search(script) for script in scripts(n.args[0]))]


def _e2e_files() -> list[Path]:
    listed = subprocess.run(["git", "ls-files", "tests/e2e/*.py"], cwd=ROOT, capture_output=True, text=True,
                            check=True).stdout.split()
    return [ROOT / p for p in listed if p != HELPER and (ROOT / p).is_file()]


def _sources() -> dict[str, str]:
    sources = {p.stem: p.read_text(encoding="utf-8") for p in _e2e_files()}
    assert len(sources) > 50, "the browser tests were not found"
    return sources


@lru_cache(maxsize=1)
def _all_findings() -> dict[str, tuple[list[int], list[int], list[int]]]:
    sources = _sources()
    helpers = helpers_of(sources)
    return {f"tests/e2e/{name}.py": _findings(source, helpers) for name, source in sources.items()}


def test_no_browser_test_asserts_on_a_read_that_does_not_wait():
    bad = [f"{name}:{n}" for name, (raced, _never, stale) in _all_findings().items() for n in raced + stale]
    assert not bad, ADVICE + ", ".join(bad)


def test_every_check_of_a_browser_test_can_fail():
    idle = [f"{name}:{n}" for name, (_raced, never, _stale) in _all_findings().items() for n in never]
    assert not idle, IDLE_ADVICE + ", ".join(idle)


def test_no_wait_is_given_a_promise():
    bad = [f"tests/e2e/{name}.py:{n}" for name, source in _sources().items() for n in waits_on_a_promise(source)]
    assert not bad, ("wait_for_function takes a promise for a yes, whatever it resolves to: use "
                     "eventually(page, lambda page: page.evaluate(...)): " + ", ".join(bad))


def test_negative_control_a_wait_on_a_promise_is_found():
    for script in ("async () => !!await caches.match('/a')", "fetch('/a').then(r => r.ok)",
                   "() => new Promise((done) => done(false))"):
        assert waits_on_a_promise(f'page.wait_for_function("{script}", timeout=5000)') == [1], script
    assert waits_on_a_promise('_JS = "async () => 1"\npage.wait_for_function(_JS, arg=1)') == [2]
    assert waits_on_a_promise('page.wait_for_function("() => window.ready")') == []
    assert waits_on_a_promise('eventually(page, lambda p: p.evaluate("fetch(1).then(r => r.ok)"))') == []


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


def test_negative_control_a_script_run_right_after_an_action_is_found():
    read = "assert page.evaluate('() => window.ready')"
    for action in ("x.click()", "page.keyboard.press('Tab')", "page.mouse.move(1, 2)", "x.fill('a')", "page.reload()",
                   "page.set_viewport_size(y)", "x.click()\npage.wait_for_timeout(500)",
                   "with page.expect_response('**/a') as y:\n    x.click()"):
        assert _lines(f"{action}\n{read}") == [2 + action.count("\n") + 1], action
    assert _lines("x.click()\ngot = page.evaluate('() => 1')\nassert got") == [4]
    assert _lines("x.click()\nassert y.evaluate_all('(e) => e.length') == 2") == [3]
    # The action, the script or both in functions of their own.
    parts = ("def act(x):\n    x.click()\n\n\ndef state(page):\n    return page.evaluate('() => 1')\n\n\n"
             "def t(page, x):\n    act(x)\n    assert state(page) == 1\n")
    assert raced_asserts(parts) == [11]


def test_a_script_after_a_wait_or_one_that_asks_the_server_passes():
    read = "assert page.evaluate('() => window.ready')"
    for before in ("expect(x).to_be_visible()", "at_rest(page)", "page.wait_for_function('() => 1')", "x.wait_for()"):
        assert _lines(f"x.click()\n{before}\n{read}") == [], before
    assert _lines("x.click()\nassert page.evaluate('() => fetch(\"/a\").then(r => r.status)') == 200") == []
    assert _lines("x.click()\nassert eventually(page, lambda p: p.evaluate('() => 1'))") == []


def _idle_lines(body: str) -> list[int]:
    return idle_checks("def t(page, x, y):\n    " + body.replace("\n", "\n    ") + "\n")


def test_negative_control_a_check_that_can_check_nothing_is_found():
    # As they stood until 2026-12-23: the voice button of test_smoke.py, the
    # plan card's running step, and a turn's answer judged only if there.
    assert _idle_lines("live = x.locator('#a')\nassert live.count() >= 0") == [3]
    assert _idle_lines("if x.count():\n    expect(x.first).to_have_text('Running')") == [2]
    assert _idle_lines("got = page.evaluate('() => 1')\nif 'text' in got['shape']:\n    assert got['a'] < 2") == [3]
    for never in ("assert len(x.all()) > -1", "assert x.is_visible() or True", "assert (y, 'said')", "assert True"):
        assert _idle_lines(never) == [2], never
    for loop in ("for item in x.all():\n    expect(item).to_be_visible()", "for i in range(x.count()):\n    assert y[i]",
                 "for row in page.evaluate('() => []'):\n    assert row", "assert all(r for r in page.evaluate('() => []'))"):
        assert _idle_lines(loop) == [2], loop


def test_a_check_that_must_come_passes():
    for fine in ("if x.is_visible():\n    x.click()", "if y == 'en':\n    assert page.evaluate('() => 1')",
                 "if x.count():\n    assert y == 1\nelse:\n    assert y == 2",
                 "expect(x).to_have_count(3)\nfor item in x.all():\n    expect(item).to_be_visible()",
                 "rows = page.evaluate('() => [1]')\nassert len(rows) == 1\nfor row in rows:\n    assert row",
                 "for row in eventually(page, lambda p: p.evaluate('() => [1]')):\n    assert row",
                 "rows = page.evaluate('() => [1]')\nassert rows and all(r for r in rows)", "assert x.count() >= 1",
                 "if x.is_visible():  # read at once: the two layouts differ here\n    expect(y).to_be_visible()"):
        assert _idle_lines(fine) == [], fine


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
    from tests.e2e._waits import eventually, keeps, stays_absent, stays_hidden

    drawn = eventually(_Page("", "", "drawn"), lambda page: page.steps[0], lambda said: said == "drawn")
    assert drawn == "drawn", "the value that passed is the one returned"
    with pytest.raises(AssertionError, match="the title.*last read: 'old'"):
        eventually(_Page("old"), lambda page: page.steps[0], lambda said: said == "new", "the title", timeout=20)
    assert keeps(_Page("same"), lambda page: page.steps[0], lambda said: said == "same", for_ms=20) == "same"
    with pytest.raises(AssertionError, match="the choice; read: 'other'"):
        keeps(_Page("same", "other"), lambda page: page.steps[0], lambda said: said == "same", "the choice")
    for never in (stays_hidden, stays_absent):
        never(_Watched(comes=False))
        with pytest.raises(AssertionError, match="no card"):
            never(_Watched(comes=True), "no card")


def test_negative_control_an_expect_with_playwrights_own_five_seconds_is_found():
    assert expects_from_elsewhere("from playwright.sync_api import expect, sync_playwright\n") == [1]
    assert expects_from_elsewhere("def t():\n    from playwright.sync_api import expect\n") == [2]
    assert expects_from_elsewhere("from tests.e2e._waits import expect\n") == []
