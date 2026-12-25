"""scripts/ci_reach.py: the tests that skip themselves in the unit shards run in a job that has what they need."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import ci_reach  # noqa: E402
import prepush  # noqa: E402

_IN = "import pytest\n"
#: A test that needs psycopg, by the way it says so.
_NEEDS = {
    "in its body": "def test_a():\n    pytest.importorskip('psycopg')\n",
    "a part of it": "async def test_a():\n    sql = pytest.importorskip(\"psycopg.sql\")\n",
    "its pool": "def test_a():\n    pytest.importorskip('psycopg_pool')\n",
    "a condition": "@pytest.mark.skipif(psycopg is None, reason='x')\ndef test_a(): pass\n",
    "a mark's own name": "needs = pytest.mark.skipif(psycopg is None, reason='x')\n@needs\ndef test_a(): pass\n",
    "its class": "@pytest.mark.skipif(psycopg is None, reason='x')\nclass TestA:\n    def test_a(self): pass\n",
    "the module": "pytestmark = [pytest.mark.skipif(psycopg is None, reason='x')]\ndef test_a(): pass\n",
    "a fixture": "@pytest.fixture\ndef pool():\n    pytest.importorskip('psycopg')\ndef test_a(pool): pass\n",
    "a fixture's helper": "def _driver():\n    return pytest.importorskip('psycopg')\n@pytest.fixture\ndef pool():\n    _driver()\n"
                          "def test_a(pool): pass\n",
    "a helper it calls": "def _driver():\n    return pytest.importorskip('psycopg')\ndef test_a():\n    _driver()\n",
}
_NEEDS_NOT = {
    "only says the word": "def test_a():\n    # pytest.importorskip('psycopg')\n    assert 'psycopg'\n",
    "another package": "def test_a():\n    pytest.importorskip('numpy')\n    assert 'psycopg'\n",
    "has a job of its own": "@pytest.mark.postgres\ndef test_a():\n    pytest.importorskip('psycopg')\n",
    "the file has one": "pytestmark = pytest.mark.pgvector\ndef test_a():\n    pytest.importorskip('psycopg')\n",
    "needs Windows too": "@pytest.mark.skipif(os.name != 'nt', reason='x and y')\ndef test_a():\n    pytest.importorskip('psycopg')\n",
    "needs a server too": "DSN = os.environ.get('KAZMA_DATABASE_URL')\ndef test_a():\n    pytest.importorskip('psycopg')\n"
                          "    if not DSN:\n        pytest.skip('x')\n",
    "another test's helper": "def _driver():\n    return pytest.importorskip('psycopg')\ndef test_a(): pass\n",
}


@pytest.mark.parametrize("way", _NEEDS)
def test_a_test_that_needs_it_is_found_however_it_says_so(way):
    found = ci_reach.of_group("psycopg", _IN + _NEEDS[way], "tests/test_x.py")
    assert found == ["tests/test_x.py::TestA::test_a" if way == "its class" else "tests/test_x.py::test_a"]


@pytest.mark.parametrize("way", _NEEDS_NOT)
def test_control_a_test_that_does_not_is_left_where_it_is(way):
    assert ci_reach.of_group("psycopg", _IN + _NEEDS_NOT[way], "tests/test_x.py") == []


_ON_WINDOWS = {
    "a condition": "@pytest.mark.skipif(sys.platform != 'win32', reason='x and y')\ndef test_a(): pass\n",
    "or something": "@pytest.mark.skipif(os.name != 'nt' or not TOOL, reason='x')\ndef test_a(): pass\n",
    "in its body": "def test_a():\n    if platform.system() != 'Windows':\n        pytest.skip('x and y')\n",
    "one case of it": "def test_a(how):\n    if how == 'case' and os.name != 'nt':\n        pytest.skip('x')\n",
    "its own name": "WINDOWS = os.name == 'nt'\n@pytest.mark.skipif(not WINDOWS, reason='x')\ndef test_a(): pass\n",
    "imported in place": "@pytest.mark.skipif(__import__('os').name != 'nt', reason='x')\ndef test_a(): pass\n",
    "its library": "def test_a():\n    if not hasattr(ctypes, 'WinDLL'):\n        pytest.skip('x')\n",
}
_ON_LINUX_TOO = {
    "skips on Windows": "@pytest.mark.skipif(os.name == 'nt', reason='x')\ndef test_a(): pass\n",
    "its own name": "POSIX = os.name != 'nt'\n@pytest.mark.skipif(not POSIX, reason='x')\ndef test_a(): pass\n",
    "wants a shell": "@pytest.mark.skipif(sys.platform != 'win32' and not os.access('/bin/sh', os.X_OK), reason='x')\ndef test_a(): pass\n",
    "not as root": "@pytest.mark.skipif(os.name != 'nt' and os.geteuid() == 0, reason='x')\ndef test_a(): pass\n",
    "asked for": "@pytest.mark.skipif(os.environ.get('KAZMA_TEST_X') != '1' or os.name != 'nt', reason='x')\ndef test_a(): pass\n",
}


@pytest.mark.parametrize("way", _ON_WINDOWS)
def test_a_test_that_needs_windows_is_found_however_it_says_so(way):
    assert ci_reach.of_group("windows", _IN + _ON_WINDOWS[way], "tests/test_x.py") == ["tests/test_x.py::test_a"]


@pytest.mark.parametrize("way", _ON_LINUX_TOO)
def test_control_a_test_that_linux_runs_is_not(way):
    assert ci_reach.of_group("windows", _IN + _ON_LINUX_TOO[way], "tests/test_x.py") == []


def test_a_daily_test_is_found_by_the_variable_its_job_sets_and_no_other():
    """``neo4j`` reads its server's address through a name of the module's, as the real tests do."""
    head = _IN + "URL = os.environ.get('KAZMA_TEST_NEO4J_URL', '').strip()\n@pytest.fixture\ndef real():\n    if not URL:\n        pytest.skip('x')\n"
    more = "    if os.environ.get('KAZMA_TEST_OTHER') != '1':\n        pytest.skip('x')\n"
    test = "def test_a(real): pass\n"
    assert ci_reach.of_group("neo4j", head + test, "tests/test_x.py") == ["tests/test_x.py::test_a"]
    assert ci_reach.of_group("neo4j", head + more + test, "tests/test_x.py") == []


def _seen(**calls: str) -> SimpleNamespace:
    return SimpleNamespace(calls={f"tests/test_x.py::{name.replace('__', '[')}": did for name, did in calls.items()})


def test_one_that_skips_in_its_own_job_is_named():
    """The runner's exit is 0 when tests skip, which is how they came to run nowhere."""
    tests = ["tests/test_x.py::test_a", "tests/test_x.py::test_b", "tests/test_x.py::test_c"]
    seen = [_seen(test_a="passed", test_b="skipped"), None, _seen(test_c="failed")]
    assert ci_reach.not_run(tests, seen) == ["tests/test_x.py::test_b"]
    # One case of a parametrized test may need more than another.
    assert ci_reach.not_run(tests[:1], [SimpleNamespace(calls={"tests/test_x.py::test_a[1]": "skipped", "tests/test_x.py::test_a[2]": "passed"})]) == []


@pytest.mark.parametrize(("code", "silent", "expected"), [(0, [], 0), (0, ["tests/test_x.py::test_a"], 1), (3, [], 3)])
def test_the_run_passes_only_when_every_test_of_it_ran(monkeypatch, capsys, code, silent, expected):
    monkeypatch.setattr(ci_reach, "tests_of", lambda group: ["tests/test_x.py::test_a"])
    monkeypatch.setattr(ci_reach.subprocess, "call", lambda *_, **__: code)
    monkeypatch.setattr(ci_reach, "not_run", lambda *_: silent)
    assert ci_reach.main(["psycopg"]) == expected
    assert ("did not run" in capsys.readouterr().out) == bool(silent)


def test_a_group_that_finds_no_test_fails(monkeypatch):
    monkeypatch.setattr(ci_reach, "tests_of", lambda group: [])
    assert ci_reach.main(["psycopg"]) == 1


def test_each_group_has_tests_and_its_job_runs_it():
    """The files a job already runs whole by name are not run twice in it."""
    jobs = yaml.safe_load((REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
    for name, group in ci_reach.GROUPS.items():
        lines = [line.split() for step in jobs[group.job]["steps"] for line in str(step.get("run") or "").splitlines()]
        assert ["python", "scripts/ci_reach.py", name] in [words[:3] for words in lines], name
        files = {test.partition("::")[0] for test in ci_reach.tests_of(name)}
        assert files and not files & prepush.named_whole(group.job), name


def test_a_changed_test_of_a_group_takes_its_job_into_the_plan(monkeypatch, tmp_path):
    monkeypatch.setattr(prepush, "REPO", tmp_path)
    (tmp_path / "tests").mkdir()
    inputs = {job: set() for job in prepush.SPECIALISTS}
    for way, source in (("runs", _NEEDS["in its body"]), ("does not", _NEEDS_NOT["another package"])):
        (tmp_path / "tests/test_x.py").write_text(_IN + source, encoding="utf-8")
        assert prepush.specialists(["tests/test_x.py"], ["tests/test_x.py"], inputs)["recovery-drills"] is (way == "runs")
