"""Find one JavaScript function by its name, without swallowing its neighbours.

Several suites assert on the *text* of `chat.js` — "does `_paintHitlFromDoc`
still avoid `_awaitingApproval`?" — because the invariant is about which flags a
paint path is allowed to consult, and there is no headless DOM here to assert it
behaviourally.

Those tests cut the source by hand, and both ends of the cut broke:

* the start was the function's whole signature, ``"function submitApproval(action,
  scope, effectAnswer)"``. One new parameter of it failed nine tests in four files
  with "list index out of range", none of them about its parameters;
* the end was the next function's name, so the slice widened silently the moment
  anything was inserted between the two. On 2026-09-12 a test failed on an
  `_awaitingApproval` that belonged to a *different* function.

A test that fails when a neighbour changes is worse than no test: it costs an
investigation, and once it is written off as "that one's just flaky" it stops
being read at all.

:func:`js_function_body` takes the NAME alone and ends at the function's own
closing brace. A test that is about a function's parameters asks
:func:`js_parameters`. ``tests/test_js_source.py`` holds the locator to node's
parser over the product's scripts, and refuses a new cut by signature.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

__all__ = ["js_function_body", "js_has_function", "js_parameters"]

_NAME = re.compile(r"[A-Za-z_$][\w$]*")

# ── where a function ends: just enough of JavaScript's tokens to pair brackets ──

_TOKEN = re.compile(
    r"""(?P<skip>\s+|//[^\n]*|/\*.*?\*/)|'(?:\\.|[^'\\\n])*'|"(?:\\.|[^"\\\n])*"|[\w$]+|=>|.""", re.S)
_REGEX = re.compile(r"/(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\[\n])+/[a-z]*")
_TEMPLATE_TEXT = re.compile(r"(?:\\.|\$(?!\{)|[^`\\$])*(?:`|\$\{)", re.S)
#: After one of these a slash opens a pattern; after a value it divides.
_BEFORE_A_REGEX = frozenset("(,=:[!&|?{};+-*%<>~^") | {
    "=>", "return", "typeof", "case", "in", "of", "delete", "void", "throw", "new", "else", "do"}
_CLOSES = {"(": ")", "[": "]", "{": "}", "${": "}"}


def _tokens(js: str, at: int) -> Iterator[tuple[str, int]]:
    """Each token from *at*, with where it ends. A template's text is one
    token, up to its backtick or to a ``${``, which opens a bracket."""
    before, templates, depth = "", [], 0
    while at < len(js):
        if templates and templates[-1] == depth and js[at] == "}":
            yield "}", at + 1
            at, depth = at + 1, depth - 1
            templates.pop()
            found, inside = _TEMPLATE_TEXT.match(js, at), True
        elif js[at] == "`":
            found, inside = _TEMPLATE_TEXT.match(js, at + 1), True
        else:
            found, inside = None, False
            if js[at] == "/" and js[at + 1:at + 2] not in ("/", "*") and before in ("", *_BEFORE_A_REGEX):
                found = _REGEX.match(js, at)
            found = found or _TOKEN.match(js, at)
        assert found, f"unfinished template text at line {js.count(chr(10), 0, at) + 1}"
        at = found.end()
        if inside:
            before = "`"
            if found[0].endswith("${"):
                depth += 1
                templates.append(depth)
                before = "${"
        elif found.lastgroup == "skip":
            continue
        else:
            before = found[0]
            depth += (before in "([{") - (before in ")]}")
        yield before, at


def _after_function(js: str, at: int) -> int:
    """Where the function whose parameters open at *at* ends."""
    open_: list[str] = []
    body = False  # past the parameters and the arrow, where the body starts
    end = at
    for token, after in _tokens(js, at):
        if token in _CLOSES:
            if not open_ and token == "{":
                body = True
            open_.append(token)
        elif token in (")", "]", "}"):
            if not open_:
                return end  # what an arrow's plain expression stands in
            opened = open_.pop()
            assert _CLOSES[opened] == token, f"brackets do not pair at line {js.count(chr(10), 0, after) + 1}"
            if not open_ and body:
                return after
        elif not open_ and token in (";", ","):
            return end
        end = after
    raise AssertionError(f"the function on line {js.count(chr(10), 0, at) + 1} has no closing brace")


def _starts(js: str, name: str) -> list[re.Match[str]]:
    """Where *name* is defined: ``function name(``, or failing that a method
    ``name(...) {`` or a function given to it, each at the start of a line."""
    assert _NAME.fullmatch(name), (
        f"give the function's name alone, not its signature: {name!r}. A test about its parameters asks js_parameters")
    n = re.escape(name)
    declared = list(re.finditer(
        rf"^(?P<indent>[ \t]*)(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s*\*?\s*{n}[ \t]*\(", js, re.M))
    if declared:
        return declared
    given = re.finditer(
        rf"^(?P<indent>[ \t]*)(?:(?:const|let|var)\s+|(?:[\w$]+\.)+)?{n}\s*[:=]\s*(?:async\s*)?(?:function\b[^(\n]*)?\(",
        js, re.M)
    methods = re.finditer(rf"^(?P<indent>[ \t]*)(?:async\s+)?{n}[ \t]*\(", js, re.M)
    return sorted([m for m in given if _then(js, m.end() - 1) in ("{", "=>")]
                  + [m for m in methods if _then(js, m.end() - 1) == "{"], key=lambda m: m.start())


def _then(js: str, at: int) -> str:
    """What follows the bracket pair that opens at *at*: a body, an arrow, or
    something else, and then this was a call and not a function."""
    depth = 0
    for token, _after in _tokens(js, at):
        if not depth and token not in _CLOSES:
            return token
        if not depth and token == "{":
            return token
        depth += (token in _CLOSES) - (token in (")", "]", "}"))
    return ""


def _find(source: str | Path, name: str) -> tuple[str, re.Match[str]]:
    js = Path(source).read_text(encoding="utf-8") if isinstance(source, Path) else source
    starts = _starts(js, name)
    assert starts, (
        f"no function {name!r} in this JavaScript: it was renamed or removed. Give the test its new name, or, if what "
        "it did is gone, decide what now holds the rule the test guards")
    lines = [js.count("\n", 0, m.start()) + 1 for m in starts]
    assert len(starts) == 1, f"{name!r} is defined {len(starts)} times, on lines {lines}: cut the source to one of them first"
    return js, starts[0]


def js_function_body(source: str | Path, name: str) -> str:
    """The function *name*, from its definition to its closing brace.

    Args:
        source: the JavaScript text, or a path to read it from.
        name: the function's name alone, e.g. ``"_paintHitlFromDoc"``.

    Raises:
        AssertionError: if there is no such function, or more than one. A
            renamed function fails here in words, rather than silently
            returning an empty string that every ``not in`` then passes.
    """
    js, start = _find(source, name)
    return js[start.start() + len(start["indent"]):_after_function(js, start.end() - 1)]


def js_has_function(source: str | Path, name: str) -> bool:
    """Whether *source* defines a function called *name*, whatever it takes."""
    js = Path(source).read_text(encoding="utf-8") if isinstance(source, Path) else source
    return bool(_starts(js, name))


def js_parameters(source: str | Path, name: str) -> list[str]:
    """The names of the parameters of *name*, for a test that is about them."""
    js, start = _find(source, name)
    names, wanted, depth = [], True, 0
    for token, _after in _tokens(js, start.end() - 1):
        if token in _CLOSES:
            depth += 1
        elif token in (")", "]", "}"):
            depth -= 1
            if not depth:
                break
        elif depth == 1 and token == ",":
            wanted = True
        elif depth == 1 and wanted and _NAME.fullmatch(token):
            names.append(token)
            wanted = False
    return names
