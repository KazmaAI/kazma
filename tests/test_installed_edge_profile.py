"""A test that starts this machine's own Edge or Chrome gives it a prepared profile.

A new, empty profile of Edge or Chrome asks Windows whether the account's
password is empty. Windows counts that as one wrong sign-in try, and ten of
them in ten minutes lock the account (2026-12-25: one Edge test moved the
count from 0 to 1 at the moment Edge opened). A profile whose ``Local State``
already holds the answer never asks: the count stayed. Playwright's own
Chromium adds none, so it may start as it is.

``tests/e2e/_installed_edge.py`` prepares the profile. Here every other start
of an installed browser is refused, in ``tests`` and ``scripts``: a Playwright
launch with a ``channel`` or an ``executable_path`` (also one hidden in
``**options``), and a browser started as a program.
"""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.e2e import _installed_edge

ROOT = Path(__file__).resolve().parents[1]
HELPER = "tests/e2e/_installed_edge.py"
LAUNCHES = frozenset({"launch", "launch_persistent_context", "launch_server"})
PROGRAM_STARTS = frozenset({"Popen", "run", "call", "check_call", "check_output", "startfile", "tool_popen"})
BROWSER_PROGRAM = re.compile(r"(?i)(?:^|[\\/])(?:msedge|chrome|google-chrome(?:-\w+)?|microsoft-edge(?:-\w+)?)(?:\.exe)?$")
ADVICE = "starts the installed browser with an empty profile: use installed_edge from tests/e2e/_installed_edge.py"


def _starts_installed_browser(call: ast.Call) -> bool:
    name = getattr(call.func, "attr", getattr(call.func, "id", ""))
    if name in LAUNCHES and isinstance(call.func, ast.Attribute):
        for keyword in call.keywords:
            own = keyword.arg == "channel" and isinstance(keyword.value, ast.Constant) and keyword.value.value == "chromium"
            if keyword.arg in (None, "channel", "executable_path") and not own:
                return True
    if name in PROGRAM_STARTS:
        return any(isinstance(node, ast.Constant) and isinstance(node.value, str) and BROWSER_PROGRAM.search(node.value)
                   for value in [*call.args, *(k.value for k in call.keywords)] for node in ast.walk(value))
    return False


def _findings(text: str) -> Iterator[int]:
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Call) and _starts_installed_browser(node):
            yield node.lineno


def test_only_the_helper_starts_an_installed_browser() -> None:
    files = sorted([*(ROOT / "tests").rglob("*.py"), *(ROOT / "scripts").rglob("*.py")])
    assert len(files) > 500, "the scan did not find the tests"
    found = [f"{name}:{line} {ADVICE}" for path in files
             if (name := path.relative_to(ROOT).as_posix()) != HELPER
             for line in _findings(path.read_text(encoding="utf-8"))]
    assert not found, "\n".join(found)
    assert list(_findings((ROOT / HELPER).read_text(encoding="utf-8"))), "the helper no longer starts Edge"


@pytest.mark.parametrize("code", [
    "p.chromium.launch(headless=True, channel='msedge')",
    "p.chromium.launch(channel=channel)",
    "p.chromium.launch_persistent_context('', channel='chrome')",
    "p.chromium.launch(executable_path=found)",
    "p.chromium.launch(**options)",
    "subprocess.Popen([r'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe', '--headless'])",
    "subprocess.run(['microsoft-edge-stable', url])",
])
def test_negative_control_each_way_to_start_one_is_caught(code: str) -> None:
    assert list(_findings(code)) == [1]


@pytest.mark.parametrize("code", [
    "p.chromium.launch(headless=True)",
    "p.chromium.launch_persistent_context(user_data_dir='', headless=True)",
    "p.chromium.launch(channel='chromium')",
    "subprocess.run(['git', 'log', '--', 'docs/chrome.md'])",
])
def test_what_adds_no_wrong_try_is_let_through(code: str) -> None:
    assert not list(_findings(code))


class _Playwright:
    """Stands in for Playwright: keeps what the profile held when Edge would start."""

    def __init__(self, error: Exception | None = None) -> None:
        self.chromium = self
        self.browser = object()
        self.error = error
        self.closed = False

    def launch_persistent_context(self, user_data_dir: str, **options: object) -> _Playwright:
        self.folder, self.options = Path(user_data_dir), options
        self.state = json.loads((self.folder / "Local State").read_text(encoding="utf-8"))
        if self.error:
            raise self.error
        return self

    def close(self) -> None:
        self.closed = True


def test_the_profile_holds_the_answer_before_edge_starts() -> None:
    p, before = _Playwright(), datetime.now(UTC)
    with _installed_edge.installed_edge(p) as browser:
        assert browser is p.browser
        assert p.options["channel"] == "msedge" and p.options["headless"] is True
    answer = p.state["password_manager"]
    assert answer["os_password_blank"] is False
    # Microseconds since 1601, as text. One older than the password's last change makes the browser ask again.
    checked = datetime(1601, 1, 1, tzinfo=UTC) + timedelta(microseconds=int(answer["os_password_last_changed"]))
    assert before <= checked <= datetime.now(UTC)
    assert p.closed and not p.folder.exists()


def test_without_edge_the_case_is_skipped_and_says_so() -> None:
    p = _Playwright(RuntimeError("BrowserType.launch_persistent_context: Chromium distribution 'msedge' is not found at C:\\x"))
    with pytest.raises(pytest.skip.Exception, match="not installed"), _installed_edge.installed_edge(p):
        pass


def test_an_edge_that_is_there_and_does_not_start_fails() -> None:
    p = _Playwright(RuntimeError("Target page, context or browser has been closed"))
    with pytest.raises(RuntimeError, match="has been closed"), _installed_edge.installed_edge(p):
        pass
