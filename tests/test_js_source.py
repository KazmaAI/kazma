"""The shared locator finds a JavaScript function by its name, exactly.

``tests/_js_source.py`` is what the tests that read a page script's text cut
it with. This holds it to node's own parser over every function of the
product's scripts, and refuses a new cut by a function's signature: one new
parameter of ``submitApproval`` failed nine tests in four files, none of them
about its parameters, with "list index out of range".
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
from pathlib import Path

import pytest

from tests._js_source import js_function_body, js_has_function, js_parameters
from tests.test_js_suites import needs_node

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "kazma-ui" / "kazma_ui" / "static" / "js"

SOURCE = r"""
  /** function before(it) {} */
  function first(a, { b = '}' , c } = {}, d = [1, 2]) {
    // a brace in a comment }
    var s = '}' + "}" + `}${ a ? `{${b}` : '}' }}`;
    if (/[}/]\}/.test(s) && a / 2 / 1) { return function inner() { return 1; }; }
  }

  // second() is told about first
  async function second() { return {}; }
  var third = (x) => x.map(function (y) { return y; });
  var after = 1;
  const page = {
    async load(id, again = false) {
      for (const x of id) { await this.save(x); }
    },
    onDone: function(data) {
      return data;
    },
    save(x) { return first(x); },
  };
  save(function () { return 1; });
  function twice() { return 1; }
  function twice() { return 2; }
"""


def test_each_form_of_a_function_ends_at_its_own_brace() -> None:
    first = js_function_body(SOURCE, "first")
    assert first.startswith("function first(a,") and first.endswith("return 1; }; }\n  }")
    assert js_function_body(SOURCE, "second") == "async function second() { return {}; }"
    assert js_function_body(SOURCE, "third") == "var third = (x) => x.map(function (y) { return y; })"
    assert js_function_body(SOURCE, "load").endswith("await this.save(x); }\n    }")
    assert js_function_body(SOURCE, "onDone") == "onDone: function(data) {\n      return data;\n    }"
    assert js_function_body(SOURCE, "save") == "save(x) { return first(x); }"


def test_a_changed_parameter_list_moves_nothing() -> None:
    changed = SOURCE.replace("function second()", "function second(more, { and: more2 })")
    assert js_function_body(changed, "second").endswith("{ return {}; }")
    assert js_has_function(changed, "second")
    assert js_parameters(SOURCE, "first") == ["a", "d"]
    assert js_parameters(SOURCE, "second") == [] and js_parameters(changed, "second") == ["more"]


def test_a_function_that_is_gone_or_ambiguous_fails_in_words() -> None:
    assert not js_has_function(SOURCE, "before"), "a name in a comment is not a function"
    with pytest.raises(AssertionError, match="no function 'gone' in this JavaScript: it was renamed or removed"):
        js_function_body(SOURCE, "gone")
    with pytest.raises(AssertionError, match=r"'twice' is defined 2 times, on lines \[23, 24\]"):
        js_function_body(SOURCE, "twice")
    with pytest.raises(AssertionError, match="the function's name alone, not its signature"):
        js_function_body(SOURCE, "function second()")


def test_every_function_of_the_product_is_cut_where_node_ends_it(tmp_path: Path) -> None:
    """Each cut is one whole function to node's parser: a cut too short or too
    long is a syntax error."""
    needs_node()
    named = re.compile(r"^[ \t]*(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s*\*?\s*([\w$]+)[ \t]*\(", re.M)
    cuts = []
    for path in sorted(SCRIPTS.rglob("*.js")):
        if "vendor" in path.parts or path.name.endswith(".min.js"):
            continue
        source = path.read_text(encoding="utf-8")
        names = named.findall(source)
        cuts += [[path.relative_to(REPO).as_posix(), name, js_function_body(source, name)]
                 for name in names if names.count(name) == 1]
    assert len(cuts) > 1000, len(cuts)
    listed = tmp_path / "cuts.json"
    listed.write_text(json.dumps(cuts), encoding="utf-8")
    script = """
      const vm = require('vm'), bad = [];
      for (const [path, name, cut] of JSON.parse(require('fs').readFileSync(process.argv[1], 'utf8'))) {
        const alone = cut.replace(/^export\\s+(default\\s+)?/, '');
        try { new vm.Script('(async function* () { (' + alone + ') })'); }
        catch (error) { bad.push(path + ' ' + name + ': ' + error.message); }
      }
      console.log(JSON.stringify(bad));
    """
    run = subprocess.run(["node", "-e", script, str(listed)], capture_output=True, text=True, encoding="utf-8",
                         timeout=90, check=True)
    assert json.loads(run.stdout) == []


# ── no test cuts by a signature ─────────────────────────────────────────────

_CUTTERS = frozenset({"split", "rsplit", "partition", "rpartition", "index", "rindex", "find", "rfind"})
#: ``function name(a, b)`` and ``async name(a) {``: a name with its parameters.
_SIGNATURE = re.compile(
    r"\s*(?:(?:async\s+)?function\s+[\w$]+\s*\([^)]*\)\s*\{?\s*|async\s+[\w$]+\s*\([^)]*\)\s*\{?\s*"
    r"|[\w$]+\s*:\s*(?:async\s+)?function\s*\([^)]*\)\s*\{?\s*|(?!if|for|while|switch|catch)[\w$]+\s*\([^)]*\)\s*\{\s*)", re.S)
#: Not JavaScript: a Pascal function of the Windows installer's script.
_NOT_JAVASCRIPT = {"tests/test_memory_model_setup.py"}


def signature_cuts(source: str) -> list[tuple[int, str]]:
    """``(line, signature)`` of every cut of a text at a JavaScript function's
    signature, and of every ``"function name(a)" in text``."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _CUTTERS:
            texts = node.args[:1]
        elif isinstance(node, ast.Compare) and isinstance(node.ops[0], (ast.In, ast.NotIn)):
            texts = [node.left]
            if not (isinstance(node.left, ast.Constant) and "function" in str(node.left.value)):
                continue
        else:
            continue
        found += [(node.lineno, text.value) for text in texts
                  if isinstance(text, ast.Constant) and isinstance(text.value, str)
                  and _SIGNATURE.fullmatch(text.value) and "\n" not in text.value.strip()]
    return sorted(found)


def test_no_test_cuts_a_script_by_a_functions_signature() -> None:
    listed = subprocess.run(
        ["git", "grep", "-lE", "--untracked", r"\.js\b|\.html\b", "--", "tests/*.py"],
        cwd=REPO, capture_output=True, text=True, check=True).stdout.split()
    cuts = [f"{name}:{line} {signature!r}" for name in listed
            if not name.startswith("tests/e2e/") and name not in _NOT_JAVASCRIPT
            for line, signature in signature_cuts((REPO / name).read_text(encoding="utf-8"))
            if name != "tests/test_js_source.py"]
    assert not cuts, (
        "a new parameter would fail these tests, whatever they are about. Use js_function_body(source, name), "
        "js_has_function(source, name), or js_parameters(source, name) for a test about the parameters "
        "(tests/_js_source.py):\n  " + "\n  ".join(cuts))


@pytest.mark.parametrize(("planted", "found"), [
    ('body = js.split("function go(a, b)", 1)[1]', True),
    ('at = js.index("  function go() {")', True),
    ('at = js.find("async load(id)")', True),
    ('body = js.split("onDone: function(data) {", 1)[1]', True),
    ('at = js.index("_tabArea(tab) {")', True),
    ('assert "function go(a)" in js', True),
    ('at = js.index("function go(")', False),
    ('assert body.index("go(1)") < body.index("stop()")', False),
    ('at = js.find("if (ready) {")', False),
    ('body = js_function_body(js, "go")', False),
    ('assert "go(a)" in js', False),
])
def test_control_a_cut_by_signature_is_found(planted: str, found: bool) -> None:
    assert bool(signature_cuts(planted)) is found
