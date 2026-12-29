"""scripts/ci_reach.py: the tests that skip themselves in the unit shards run in a job that has what they need."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import ci_reach  # noqa: E402
import prepush  # noqa: E402
from fast_test_results import Results  # noqa: E402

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
    "another file's fixture": "from tests.test_document_backup_digests import pg_store as store\ndef test_a(store): pass\n",
    "a fixture on another file's": "from tests.test_document_backup_digests import pg_store\n@pytest.fixture\ndef mine(pg_store): pass\n"
                                   "def test_a(mine): pass\n",
}
_NEEDS_NOT = {
    "only says the word": "def test_a():\n    # pytest.importorskip('psycopg')\n    assert 'psycopg'\n",
    "another package": "def test_a():\n    pytest.importorskip('numpy')\n    assert 'psycopg'\n",
    "has a job of its own": "@pytest.mark.postgres\ndef test_a():\n    pytest.importorskip('psycopg')\n",
    "the file has one": "pytestmark = pytest.mark.pgvector\ndef test_a():\n    pytest.importorskip('psycopg')\n",
    "needs Windows too": "@pytest.mark.skipif(os.name != 'nt', reason='x and y')\ndef test_a():\n    pytest.importorskip('psycopg')\n",
    "needs a server too": "DSN = os.environ.get('KAZMA_DATABASE_URL')\ndef test_a():\n    pytest.importorskip('psycopg')\n"
                          "    if not DSN:\n        pytest.skip('x')\n",
    "another file's, not asked for": "from tests.test_document_backup_digests import pg_store\ndef test_a(): pass\n",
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


@pytest.mark.parametrize(("group", "name", "source"), [
    ("chromium", "tests/test_x.py::test_a", "def test_a():\n    pytest.importorskip('playwright')\n"),
    ("chromium", "tests/test_crawl_canary.py::test_a_real_chromium_x", "def test_a_real_chromium_x(why):\n    if why:\n        pytest.skip(why)\n"),
    ("temporal", "tests/test_swarm_chaos.py::test_each_fault_x", "def test_each_fault_x(out):  # temporal\n    if out.skipped:\n        pytest.skip('x')\n"),
    ("bandit", "tests/test_x.py::test_a", "def test_a():\n    pytest.importorskip('bandit.plugins')\n"),
    ("sandbox-image", "tests/test_x.py::test_a", "def test_a():\n    if not _docker_with_image():\n        pytest.skip('x')\n"),
    ("neural-ocr", "tests/test_x.py::test_a", "def test_a():\n    pytest.importorskip('cv2')\n"),
    ("neural-ocr", "tests/test_x.py::test_a",
     "def test_a():\n    if not (s := neural_models.verify_model_directory(f())).ready:\n        pytest.skip(s.reason)\n"),
])
def test_a_daily_test_is_found_by_its_condition_or_its_id(group, name, source):
    file, _, test = name.partition("::")
    assert ci_reach.of_group(group, _IN + source, file) == [name]
    other = "  # playwright chromium temporal bandit _docker_with_image neural_models cv2\n    if not status.ready:\n        pytest.skip('x')\n"
    assert ci_reach.of_group(group, _IN + f"def {test}():{other}", "tests/test_x.py") == [], "another engine's readiness"


def test_a_test_that_is_chosen_by_its_name_is_there(monkeypatch, capsys):
    """Renamed, it would leave its daily group, and the rest of the group would stay green."""
    named = [group for group, what in ci_reach.EVERY.items() if what.named]
    assert named == ["chromium", "temporal", "neural-ocr"]
    assert [ci_reach.lost(group, ci_reach.tests_of(group)) for group in named] == [[], [], []]
    monkeypatch.setattr(ci_reach, "tests_of", lambda _: ["tests/test_swarm_chaos.py::test_each_fault_x"])
    monkeypatch.setattr(ci_reach, "not_run", lambda *_: [])
    monkeypatch.setattr(ci_reach.subprocess, "call", lambda *_, **__: 0)
    assert ci_reach.main(["temporal"]) == 1
    assert "tests/test_swarm_chaos.py::test_the_chaos_harness_" in capsys.readouterr().out


def _seen(**calls: str) -> SimpleNamespace:
    return SimpleNamespace(calls={f"tests/test_x.py::{name.replace('__', '[')}": did for name, did in calls.items()})


def test_one_that_skips_in_its_own_job_is_named():
    """The runner's exit is 0 when tests skip, which is how they came to run nowhere."""
    tests = ["tests/test_x.py::test_a", "tests/test_x.py::test_b", "tests/test_x.py::test_c"]
    seen = [_seen(test_a="passed", test_b="skipped"), None, _seen(test_c="failed")]
    assert ci_reach.not_run(tests, seen) == ["tests/test_x.py::test_b"]
    # One case of a parametrized test may need more than another.
    assert ci_reach.not_run(tests[:1], [SimpleNamespace(calls={"tests/test_x.py::test_a[1]": "skipped", "tests/test_x.py::test_a[2]": "passed"})]) == []


def test_once_a_day_no_case_of_a_test_skips():
    """Eight cases of ``test_each_fault_ends_honestly`` ran everywhere and hid the three that need Temporal."""
    test = "tests/test_x.py::test_a"
    first = Results(calls={f"{test}[1]": "passed", f"{test}[2]": "skipped"}, skipped={f"{test}[2]": []})
    assert ci_reach.not_run([test], [first], True) == [f"{test}[2]"]
    assert ci_reach.not_run([test], [first, None, Results(calls={f"{test}[2]": "passed"})], True) == [], "another process ran it"
    assert ci_reach.not_run([test], [Results(skipped={test: []})], True) == [test], "named once"


@pytest.mark.parametrize("group", ["temporal", "psycopg"])
@pytest.mark.parametrize(("line", "named"), [
    ({"skipped": "tests/test_x.py::test_a[2]", "marks": []}, "test_a[2]"),
    ({"test": "tests/test_x.py::test_a[2]", "outcomes": ["xfailed"], "seconds": 0.0}, "test_a[2]"),  # xfail(run=False)
    ({"deselected": {"tests/test_x.py": 1}}, "a case of tests/test_x.py that its mark leaves out"),  # slow
])
def test_a_case_without_an_outcome_fails_the_daily_groups_alone(monkeypatch, capsys, group, line, named):
    """The other jobs have cases that skip there: one that needs Windows too, or a server."""
    test = "tests/test_x.py::test_a"

    def run(command, **_):
        lines = [{"process": 1}, {"call": f"{test}[1]", "outcome": "passed"}, line]
        folder = Path(command[command.index("--results-dir") + 1])
        folder.mkdir()
        (folder / "one.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="ascii", newline="\n")
        return 0

    monkeypatch.setattr(ci_reach, "tests_of", lambda _: [test])
    monkeypatch.setattr(ci_reach.subprocess, "call", run)
    daily = group in ci_reach.DAILY
    assert ci_reach.main([group]) == int(daily)
    assert (f"{named} did not run" in capsys.readouterr().out) == daily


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


#: A test the unit shards skip, by what is known of it: its source, the marks it ran with, and whether another job runs it.
_SKIPPED = {
    "a group runs it": (_NEEDS["a fixture"], [], True),
    "a job names its file": ("def test_a():\n    pytest.importorskip('nobody_has_it')\n", [], True),
    "Postgres's jobs run it": ("def test_a(store): pass\n", ["postgres"], True),
    "Postgres's jobs leave it out": ("def test_a(store):\n    if not os.environ.get('KAZMA_TEST_X'):\n        pytest.skip('x')\n", ["postgres"], False),
    "it says why none does": ("def test_a():\n    pytest.importorskip('agentdojo')\n", [], True),
    "its mark says why": ("def test_a(): pass\n", ["asyncio", "network"], True),
    "its id says why": ("def test_a(): pass\n", ["id"], True),
    "nothing runs it": ("def test_a():\n    pytest.importorskip('nobody_has_it')\n", ["asyncio"], False),
    "no word of a skip": ("def test_a(case): pass\n", ["parametrize"], False),
}


@pytest.fixture
def judged(monkeypatch, tmp_path):
    """What the gate names of a run that skipped ``test_a``, or all of the file."""
    monkeypatch.setattr(ci_reach, "REPO", tmp_path)
    (tmp_path / "tests").mkdir()

    def judge(source: str, marks: list[str], *, named: bool = False, whole: bool = False, ran: str = "") -> list[str]:
        (tmp_path / "tests/test_x.py").write_text(_IN + source, encoding="utf-8")
        monkeypatch.setattr(prepush, "_named_in_ci", lambda: {"job": {"tests/test_x.py"} if named else set(), "other": set()})
        run = SimpleNamespace(calls={ran: "passed"} if ran else {}, skipped={} if whole else {"tests/test_x.py::test_a[1]": marks},
                              left_out={"tests/test_x.py"} if whole else set())
        return ci_reach.run_nowhere([None, run])
    return judge


@pytest.mark.parametrize("known", _SKIPPED)
def test_a_skipped_test_that_no_job_runs_is_named(judged, known, monkeypatch):
    source, marks, runs = _SKIPPED[known]
    monkeypatch.setitem(ci_reach.BY_HAND, r"^tests/test_x\.py::test_a\[1\]" if marks == ["id"] else "$^", "x")
    found = judged(source, marks, named=known == "a job names its file")
    assert found == ([] if runs else ["tests/test_x.py::test_a[1]"])


def test_a_file_skipped_whole_is_judged_by_its_tests(judged):
    skips = "pytest.importorskip('{}')\ndef test_a(): pass\ndef test_b(): pass\n"
    assert judged(skips.format("nobody_has_it"), [], whole=True) == ["tests/test_x.py::test_a", "tests/test_x.py::test_b"]
    assert judged(skips.format("psycopg"), [], whole=True) == []


def test_one_that_ran_in_another_process_of_the_run_is_not_skipped(judged):
    nowhere = _SKIPPED["nothing runs it"][0]
    assert judged(nowhere, [], ran="tests/test_x.py::test_a[1]") == []
    assert judged(nowhere, [], ran="tests/test_x.py::test_a[2]") == ["tests/test_x.py::test_a[1]"]


def test_the_gate_reads_what_the_runner_left(monkeypatch, tmp_path, capsys):
    assert ci_reach.main(["nowhere", str(tmp_path)]) == 1, "no results are no pass"
    (tmp_path / "one.jsonl").write_text('{"process": 1}\n{"skipped": "tests/test_x.py::test_a", "marks": []}\n', encoding="ascii", newline="\n")
    monkeypatch.setattr(ci_reach, "run_nowhere", lambda results: [test for seen in results for test in seen.skipped])
    assert ci_reach.main(["nowhere", str(tmp_path)]) == 1 and "::error::tests/test_x.py::test_a skipped here" in capsys.readouterr().out
    monkeypatch.setattr(ci_reach, "run_nowhere", lambda results: [])
    assert ci_reach.main(["nowhere", str(tmp_path)]) == 0


def test_every_reason_of_by_hand_is_some_tests():
    """A reason whose last test is gone, or runs by now, goes too."""
    import fast_test

    texts = {fast_test.name_of(f): f.read_text(encoding="utf-8", errors="replace") for f in fast_test.discover_test_files()}
    said = {what for name, text in texts.items() if "skip" in text or "mark.network" in text or "mark.real_model" in text
            for case in ci_reach.cases_in(text, name)
            for what in (case.id, *(f"mark.{m}" for m in case.marks), *case.conditions)}
    assert [need for need in ci_reach.BY_HAND if not any(re.search(need, what) for what in said)] == []


def test_the_unit_shards_ask_the_gate():
    steps = yaml.safe_load((REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]["tests"]["steps"]
    runs = [str(step.get("run") or "") for step in steps]
    suite = next(n for n, run in enumerate(runs) if "scripts/fast_test.py" in run)
    gate = next(n for n, run in enumerate(runs) if "ci_reach.py nowhere" in run)
    folder = '"$RUNNER_TEMP/results"'
    assert suite < gate and f"--results-dir {folder}" in runs[suite] and runs[gate].endswith(f"nowhere {folder}")
    assert "if" not in steps[gate] and "continue-on-error" not in steps[gate]
