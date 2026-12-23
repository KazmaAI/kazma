"""Every JavaScript test file runs with the suite, once.

CI once ran its JavaScript tests by name, so a file nobody listed never ran:
five were found on 2026-09-22 (test_markdown_render.js had failed on a
ReferenceError the whole time) and 24 on 2026-09-30, the gates AGENTS.md
names for the SSE parser (§31), the login redirect check (AUD-019) and the
settings saves among them. The list here is the two folders themselves, so a
new file runs the day it is added. The js-check job separately parses all
tracked JavaScript.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
#: The slowest file takes a few seconds. Far below the time one test may take
#: (scripts/fast_test.py): past that limit the whole pytest process ends, and
#: the failure names no file.
TIME_LIMIT_S = 90


def js_test_files() -> list[Path]:
    """Every JavaScript test file: ``tests/js/test_*.js`` and ``tests/test_*.js``."""
    return sorted({*REPO.glob("tests/js/test_*.js"), *REPO.glob("tests/test_*.js")})


def needs_node() -> None:
    """Skip on a computer without node; in CI a missing node is a failure, or
    every JavaScript test would silently stop running."""
    if shutil.which("node") is None:
        if os.environ.get("CI"):
            pytest.fail("node is not on PATH in CI: no JavaScript test ran. Install node in this job.")
        pytest.skip("node is not installed")


def run_js(path: Path, *, limit: float = TIME_LIMIT_S) -> str:
    """What is wrong with *path* under bare node, or ``""``."""
    name = path.relative_to(REPO).as_posix() if path.is_relative_to(REPO) else path.name
    # Node writes UTF-8. Decoded with the Windows code page, a test that
    # prints Arabic (test_block_direction.js) lost its whole output to a
    # UnicodeDecodeError in the reader thread -- a failure there would have
    # been reported with nothing to read.
    try:
        result = subprocess.run(
            ["node", str(path)], cwd=REPO, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=limit, check=False,
        )
    except subprocess.TimeoutExpired:
        return f"{name} did not end in {limit:g} s: a timer, a server or a promise keeps node alive. Run: node {name}"
    if result.returncode == 0:
        return ""
    return (f"{name} failed (exit {result.returncode}). Run it alone: node {name}\n"
            f"--- stdout (tail)\n{result.stdout[-3000:]}\n--- stderr (tail)\n{result.stderr[-3000:]}")


@pytest.mark.parametrize("path", js_test_files(), ids=lambda p: p.relative_to(REPO).as_posix())
def test_javascript_test_file_passes(path: Path) -> None:
    needs_node()
    if wrong := run_js(path):
        pytest.fail(wrong, pytrace=False)


def test_the_list_holds_the_files_that_never_ran() -> None:
    """The files once found unrun are in the list (the glob sees both folders)."""
    names = {p.name for p in js_test_files()}
    for name in ("test_boot.js", "test_kazma_save.js", "test_markdown_render.js", "test_sse_parser.js",
                 "test_safe_next.js", "test_push_arming.js", "test_mcp_add_server.js"):
        assert name in names, name


#: A Python test that runs one of the files with input of its own, which the
#: plain run here does not have. Every other one would only report the file's
#: fault a second time.
GIVES_ITS_OWN_INPUT = {
    "tests/test_dashboard_resources.py": "hands the page the payload the telemetry stream builds",
    "tests/test_unified_turn_block_phase0.py": "reads each check's result (--json)",
    "tests/test_unified_turn_fixtures.py": "compares the JavaScript projections with Python's (--emit)",
}
_NAMES_A_FILE = re.compile(r"""["']js["']\)? */ *["'](test_\w+\.js)["']|["'][^"'`\n]*tests/js/(test_\w+\.js)["']""")
_LISTS_THEM = re.compile(r"""glob\(["'](?:tests/)?(?:js/)?(?:\*\*/)?test_\*\.js["']\)""")


def runs_js_again(text: str) -> bool:
    """Whether a Python test's source finds the JavaScript test files, or
    names the path of one that exists, in a string."""
    return bool(_LISTS_THEM.search(text)) or any(
        (REPO / "tests" / "js" / (one or other)).is_file() for one, other in _NAMES_A_FILE.findall(text))


def _python_tests_naming_js() -> dict[str, str]:
    """The Python files under tests/ with ``test_`` and ``.js`` on one line."""
    listed = subprocess.run(
        ["git", "grep", "-lE", "--untracked", r"test_[A-Za-z0-9_*]*\.js", "--", "tests/*.py"],
        cwd=REPO, capture_output=True, text=True, check=True).stdout.split()
    return {name: (REPO / name).read_text(encoding="utf-8") for name in listed}


def test_each_file_has_one_runner() -> None:
    """A second runner of the whole folder, and fourteen Python tests that ran
    one file each, reported a JavaScript fault up to three times."""
    again = sorted(name for name, text in _python_tests_naming_js().items()
                   if name != "tests/test_js_suites.py" and runs_js_again(text))
    extra = [name for name in again if name not in GIVES_ITS_OWN_INPUT and not name.startswith("tests/e2e/")]
    assert not extra, (
        f"{extra} run JavaScript test files that tests/test_js_suites.py already runs. Remove the run; if it gives "
        "the file input of its own, say what in GIVES_ITS_OWN_INPUT.")
    stale = sorted(set(GIVES_ITS_OWN_INPUT) - set(again))
    assert not stale, f"{stale} run no JavaScript test file any more: remove them from GIVES_ITS_OWN_INPUT"


def test_a_second_runner_is_found() -> None:
    """Negative control."""
    assert runs_js_again('subprocess.run(["node", str(ROOT / "tests" / "js" / "test_boot.js")])')
    assert runs_js_again('subprocess.run(["node", "tests/js/test_boot.js"])')
    assert runs_js_again('files = JS_TESTS.glob("test_*.js")')
    assert not runs_js_again('"""``tests/js/test_boot.js`` holds the behaviour."""')
    assert not runs_js_again('changed = ["tests/js/test_no_such_file.js"]')


def test_a_failing_file_fails(tmp_path: Path) -> None:
    """Negative control: a file that exits non-zero, throws or never ends is a
    failure that says which, not a pass."""
    needs_node()
    bad = tmp_path / "test_bad.js"
    bad.write_text("console.log('said كاظمه'); process.exit(3);\n", encoding="utf-8")
    thrown = tmp_path / "test_throws.js"
    thrown.write_text("throw new Error('boom');\n", encoding="utf-8")
    hung = tmp_path / "test_hangs.js"
    hung.write_text("setInterval(() => {}, 1000);\n", encoding="utf-8")
    assert "test_bad.js failed (exit 3)" in run_js(bad) and "said كاظمه" in run_js(bad)
    assert "boom" in run_js(thrown)
    assert "test_hangs.js did not end in 3 s" in run_js(hung, limit=3)


def test_a_missing_node_fails_in_ci_and_skips_elsewhere(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setenv("CI", "true")
    with pytest.raises(pytest.fail.Exception, match="no JavaScript test ran"):
        needs_node()
    monkeypatch.delenv("CI")
    with pytest.raises(pytest.skip.Exception):
        needs_node()
