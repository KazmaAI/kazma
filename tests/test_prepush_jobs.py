"""scripts/prepush.py: which CI job runs a changed test, and what is said of one that no job is known to run.

``tests/test_prepush.py`` says what the other files over that script hold.
"""
from __future__ import annotations

import contextlib
import io
import os
import platform
import re
import sys
from pathlib import Path

import pytest

from tests._prepush import REPO, _run_main, prepush


def test_a_handoff_accounts_for_changed_tests_even_when_the_scan_misses_one(tmp_path, monkeypatch):
    _pytest_in(monkeypatch, tmp_path)
    a, b, c = "tests/test_a.py", "tests/e2e/test_b.py", "tests/js/test_c.js"
    for name in (a, b, c):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("def test_x(): pass\n")
    plan = {"changed": [a, b, c], "near": [], "left": [], "gates": [], "browser near": [], "named": {}}
    selection = {"unit": [], "e2e": [], "jobs": {}}
    monkeypatch.setattr(prepush, "MANDATORY", set())
    monkeypatch.setattr(prepush, "workflow_tests", lambda: {"unified-turn-lifecycle": set()})
    report = prepush.coverage_plan(plan, selection, [])
    assert set(report["unaccounted"]) == {a, b, c, "tests/test_js_suites.py"}
    selection.update(unit=[a, "tests/test_js_suites.py"], e2e=[b])
    report = prepush.coverage_plan(plan, selection, [a])
    assert not report["unaccounted"]
    assert report["changed_tests"] == {a: "Tests", b: "Playwright smoke", c: "Tests"}
    assert "tests/test_js_suites.py" in report["ci_only"]
    assert a not in report["ci_only"]


def test_a_database_test_needs_its_specialist_even_when_the_unit_job_runs_it(monkeypatch, tmp_path):
    _pytest_in(monkeypatch, tmp_path)
    monkeypatch.setattr(prepush, "MANDATORY", set())
    monkeypatch.setattr(prepush, "workflow_tests", lambda: {"unified-turn-lifecycle": set()})
    db, suffix, alien, js = "tests/test_db.py", "tests/db_test.py", "tools/test_new.py", "tests/js/test_bad.mjs"
    for name in (db, suffix, alien, js):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("pytestmark = pytest.mark.postgres\n")
    plan = {"changed": [db, suffix, alien, js], "near": [], "left": [], "gates": [], "browser near": [], "named": {}}
    selection = {"unit": [db, suffix], "e2e": [], "jobs": {}}
    assert set(prepush.coverage_plan(plan, selection, [])["unaccounted"]) == {db, suffix, alien, js}
    selection["jobs"]["postgres"] = True
    assert set(prepush.coverage_plan(plan, selection, [])["unaccounted"]) == {suffix, alien, js}


SLOW = "import pytest\n@pytest.mark.slow\ndef test_long(): pass\n"


def test_a_slow_test_is_never_said_to_run_where_it_is_left_out(monkeypatch, tmp_path):
    """tests/test_memory_scale_bench.py was credited to Tests, whose runner passes -m "not slow"."""
    monkeypatch.setattr(prepush, "REPO", tmp_path)
    monkeypatch.setattr(prepush, "MANDATORY", set())
    monkeypatch.setattr(prepush, "workflow_tests", lambda: {
        "unified-turn-lifecycle": set(), "playwright-smoke": set(), "early": {"tests/test_early.py"}})
    whole, some, near, early, db, quick, page = (f"tests/{n}.py" for n in (
        "test_whole", "test_some", "test_near", "test_early", "test_db", "test_quick", "e2e/test_page"))
    (tmp_path / "tests/e2e").mkdir(parents=True)
    for name, text in {whole: SLOW, some: SLOW + "def test_short(): pass\n", near: SLOW, early: SLOW, page: SLOW, quick: "def test_x(): 'slow'\n",
                       db: SLOW + "@pytest.mark.postgres\n@pytest.mark.slow\ndef test_rows(): pass\n"}.items():
        (tmp_path / name).write_text(text)
    _pytest_in(monkeypatch, tmp_path)
    changed = [whole, some, early, db, quick, page]
    plan = {"changed": changed, "near": [near], "left": [], "gates": [], "browser near": [], "named": {}}
    units = [n for n in (*changed, near) if n != page]
    report = prepush.coverage_plan(plan, {"unit": units, "e2e": [page], "jobs": {"postgres": True}}, [])
    assert not report["unaccounted"]  # said, and no change is refused for it
    assert report["changed_tests"] == {
        whole: "runs in no CI job: slow", some: "Tests; runs in no CI job: slow: test_long", early: "early",
        db: "postgres; runs in no CI job: slow: test_long", quick: "Tests", page: "Playwright smoke"}
    assert report["in_no_job"] == {name: {"why": "slow", "whole": name in (whole, near), "tests": ["test_long"]}
                                   for name in (whole, some, near, db)}
    assert not {whole, near} & set(report["ci_only"]) and some in report["ci_only"]
    assert prepush.unrun_lines(report) == [
        "runs in no CI job: slow: tests/test_db.py: test_long", "runs in no CI job: slow: tests/test_near.py: every test",
        "runs in no CI job: slow: tests/test_some.py: test_long", "runs in no CI job: slow: tests/test_whole.py: every test"]


def _pytest_in(monkeypatch, folder: Path) -> None:
    """The runner's own pytest, over the tests planted in *folder*."""
    import fast_test

    monkeypatch.setattr(prepush, "REPO", folder)
    monkeypatch.setattr(fast_test, "REPO", folder)
    if not (folder / ".github").exists():
        _ci_yml(folder, "tests/test_early.py")


def _coverage_of(changed: list[str], jobs: dict[str, bool] | None = None) -> dict:
    plan = {"changed": changed, "near": [], "left": [], "gates": [], "browser near": [], "named": {}}
    return prepush.coverage_plan(plan, {"unit": changed, "e2e": [], "jobs": jobs or {}}, [])


def test_a_changed_test_is_credited_to_a_job_only_when_pytest_says_the_job_takes_it(monkeypatch, tmp_path):
    """A slow mark given through an alias or a hook read as none: Tests was credited, and ran the neighbour alone."""
    _pytest_in(monkeypatch, tmp_path)
    monkeypatch.setattr(prepush, "MANDATORY", set())
    monkeypatch.setattr(prepush, "workflow_tests", lambda: {"unified-turn-lifecycle": set(), "playwright-smoke": set()})
    neighbour = "def test_short(): pass\n"
    texts = {
        "alias": "from pytest import mark as m\n@m.slow\ndef test_long(): assert False\n" + neighbour,
        "hook": "def test_long(): assert False\n" + neighbour,
        "direct": "import pytest\n@pytest.mark.slow\ndef test_long(): assert False\n" + neighbour,
        "cases": "import pytest\n@pytest.mark.parametrize('n', [1, pytest.param(2, marks=pytest.mark.slow)])\ndef test_long(n): pass\n",
        "all_cases": "import pytest\n@pytest.mark.slow\n@pytest.mark.parametrize('n', [1, 2])\ndef test_long(n): pass\n" + neighbour,
        "two": "import pytest\nfrom pytest import mark as m\n@m.slow\ndef test_long(): pass\n"
               "@pytest.mark.postgres\ndef test_rows(): pass\n@m.slow\n@pytest.mark.postgres\ndef test_both(): pass\n",
        "pg_case": "import pytest\n@pytest.mark.parametrize('n', [pytest.param(1, marks=[pytest.mark.postgres, pytest.mark.slow])])\n"
                   "def test_p(n): pass\n",
        "split": "import pytest\n@pytest.mark.parametrize('n', [pytest.param(1, marks=pytest.mark.slow), pytest.param(2, marks=pytest.mark.postgres)])\n"
                 "def test_p(n): pass\n",
        "only": "import pytest\n@pytest.mark.parametrize('n', [pytest.param(1, marks=pytest.mark.slow), pytest.param(2, marks=pytest.mark.slow)])\n"
                "def test_only(n): pass\n",
        "plain": neighbour,
    }
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/conftest.py").write_text(
        "import pytest\ndef pytest_collection_modifyitems(items):\n    for item in items:\n"
        "        if 'test_hook.py::test_long' in item.nodeid:\n            item.add_marker(pytest.mark.slow)\n")
    names = {key: f"tests/test_{key}.py" for key in texts}
    for key, text in texts.items():
        (tmp_path / names[key]).write_text(text)
    report = _coverage_of(list(names.values()), {"postgres": True})
    assert not report["unknown_tests"] and not report["unaccounted"]
    left = {"alias": "test_long", "hook": "test_long", "direct": "test_long", "cases": "test_long[2]", "all_cases": "test_long", "two": "test_long",
            "split": "test_p[1]", "only": "test_only"}
    assert report["in_no_job"] == {names[key]: {"why": "slow", "whole": key == "only", "tests": [test]} for key, test in left.items()}
    assert report["changed_tests"] == {names[key]: "Tests" + " + postgres" * (key in ("two", "split")) + (
        f"; runs in no CI job: slow: {left[key]}" if key in left else "") for key in texts} | {
        names["pg_case"]: "postgres", names["only"]: "runs in no CI job: slow"}
    # Beside a change, a file is read and not asked about, but for one whose text does not settle it.
    cases = [names[key] for key in ("cases", "pg_case", "split", "only")]
    assert [key for key in texts if prepush.text_cannot_say(names[key])] == ["cases", "pg_case", "split", "only"]
    near = prepush.coverage_plan({"changed": [], "near": cases, "left": [], "gates": [], "browser near": [], "named": {}},
                                 {"unit": cases, "e2e": [], "jobs": {"postgres": True}}, [])
    assert near["in_no_job"] == {name: said for name, said in report["in_no_job"].items() if name in cases} and not near["changed_tests"]
    assert not {names["only"], names["pg_case"]} & set(near["ci_only"])


def test_a_changed_file_pytest_cannot_collect_is_unknown_and_its_neighbours_are_not(monkeypatch, tmp_path):
    _pytest_in(monkeypatch, tmp_path)
    monkeypatch.setattr(prepush, "MANDATORY", set())
    monkeypatch.setattr(prepush, "workflow_tests", lambda: {"unified-turn-lifecycle": set(), "playwright-smoke": set()})
    broken, absent, empty, good = (f"tests/test_{n}.py" for n in ("broken", "absent", "empty", "good"))
    (tmp_path / "tests").mkdir()
    for name, text in {broken: "import no_such_module_here\ndef test_x(): pass\n", empty: "",
                       absent: "import pytest\npytest.skip('not on this system', allow_module_level=True)\n",
                       good: "def test_x(): pass\n"}.items():
        (tmp_path / name).write_text(text)
    report = _coverage_of([broken, absent, empty, good])
    assert report["changed_tests"] == {name: f"unknown: {why}" for name, why in report["unknown_tests"].items()} | {good: "Tests"}
    assert "no_such_module_here" in report["unknown_tests"][broken]
    assert report["unknown_tests"][absent] == "pytest skips all of it as it is imported: not on this system"
    assert report["unknown_tests"][empty] == "pytest finds no test in it"
    assert not report["in_no_job"] and not report["unaccounted"]  # said, and it stops no handoff: Tests is what fails for a broken file
    assert f"{empty}: pytest finds no test in it; nothing here shows that any CI job runs it" in prepush.unrun_lines(report)
    # A pytest that died or ran out of time knows of no file.
    monkeypatch.setattr(prepush, "COLLECT_TIMEOUT", 0.01)
    assert "took over" in _coverage_of([good])["unknown_tests"][good]


def test_a_long_list_of_changed_files_is_asked_in_parts(monkeypatch):
    asked = []

    def one(names, settings):
        asked.append((settings.system, len(names)))
        return {name: {} for name in names if name != "tests/test_1.py"}, dict.fromkeys({"tests/test_1.py"} & {*names}, "no such import")

    monkeypatch.setattr(prepush, "_ask_one", one)
    names = [f"tests/test_{n}.py" for n in range(30)]
    tests, unknown = prepush.ask_pytest(names, prepush.Settings((), "beos"))
    assert asked == [("beos", 10)] * 3 and unknown == {"tests/test_1.py": "no such import"} and set(tests) == {*names} - {"tests/test_1.py"}
    asked.clear()
    assert prepush.ask_pytest([]) == ({}, {}) and not asked  # no changed test, no pytest


def test_what_a_test_module_prints_is_no_part_of_the_answer(monkeypatch, tmp_path):
    """The child gives its answer on its standard output, and names no file for it."""
    name, last = "tests/test_loud.py", '{"tests": {}, "broken": {}, "skipped": {}}'
    report = _plan_of(monkeypatch, tmp_path, {name: (
        f"import atexit, os, subprocess, sys\nprint({last!r}, flush=True)\nos.write(1, b'{last}')\nsys.__stdout__.write({last!r})\n"
        f"subprocess.run([sys.executable, '-c', 'print(1)'])\natexit.register(print, {last!r})\ndef test_a(): pass\n")})
    assert report["changed_tests"] == {name: "Tests"}


def test_the_cheap_reading_of_a_file_agrees_with_pytest_over_this_repository():
    """An unchanged file's slow tests are read from its text. Asked for every file whose text shows the mark."""
    import ci_shards

    texts = prepush.read_texts(ci_shards.unit_files())
    names = [name for name, text in texts.items() if ".slow" in text]
    said, unknown = prepush.ask_pytest(names)
    said = {name: {test for test, marks in tests.items() if "slow" in marks["marks"]} for name, tests in said.items()}
    assert not unknown and any(said.values()), "no slow test: nothing was compared"
    for name in names:
        tests, slow = prepush.gate_scan.marked(texts[name], "slow")
        read = tests if "*" in slow else {test.removesuffix("[...]") for test in slow}
        assert read == {test.partition("[")[0] for test in said[name]}, name


SKIPPED = "import pytest\n@pytest.mark.skip(reason='x')\ndef test_a(): pass\n"


def _ci_yml(folder: Path, named: str) -> None:
    """A workflow with the settings each job gives its tests, as ci.yml has them."""
    server = "KAZMA_DB_BACKEND: postgres, KAZMA_DATABASE_URL: 'postgresql://kazma:kazma@localhost:5432/kazma_test', KAZMA_TEST_ALLOW_REAL_DB: '1'"
    (folder / ".github/workflows").mkdir(parents=True, exist_ok=True)
    (folder / ".github/workflows/ci.yml").write_text(f"""jobs:
  tests:
    runs-on: ubuntu-latest
    steps:
      - run: python scripts/fast_test.py --chunks 4
        env: {{KAZMA_DB_BACKEND: sqlite}}
  early:
    runs-on: ubuntu-latest
    steps:
      - run: python -m pytest {named}
  postgres:
    runs-on: ubuntu-latest
    steps:
      - run: python scripts/postgres_suite.py
        env: {{{server}}}
      - run: python scripts/postgres_suite.py
        env: {{{server}, KAZMA_TEST_SECOND_LOCK: armed}}
""")


def _plan_of(monkeypatch, tmp_path, files: dict[str, str], *, jobs=("postgres",), named=()) -> dict:
    """The coverage plan of a change to *files*; *named* are those a job of ci.yml names."""
    _pytest_in(monkeypatch, tmp_path)
    monkeypatch.setattr(prepush, "MANDATORY", set())
    monkeypatch.setattr(prepush, "workflow_tests", lambda: {
        "unified-turn-lifecycle": set(), "playwright-smoke": set(), "early": set(named)})
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    plan = {"changed": list(files), "near": [], "left": [], "gates": [], "browser near": [], "named": {}}
    units = [*files, "tests/test_js_suites.py"]
    _ci_yml(tmp_path, " ".join(named) or "tests/test_none_of_these.py")
    return prepush.coverage_plan(plan, {"unit": units, "e2e": [], "jobs": dict.fromkeys(jobs, True)}, [])


def test_a_changed_test_that_ran_nothing_is_never_called_checked(monkeypatch, tmp_path):
    linux, db, early, slow, dead, empty, ran = (f"tests/test_{n}.py" for n in (
        "linux", "db", "early", "slow", "dead", "empty", "ran"))
    js = "tests/js/test_page.js"
    skipif = "import pytest, sys\npytestmark = pytest.mark.skipif(sys.platform == 'win32', reason='x')\ndef test_a(): pass\n"
    report = _plan_of(monkeypatch, tmp_path, {
        linux: skipif, db: "import pytest\n@pytest.mark.postgres\ndef test_a(): pass\n", early: skipif, slow: SLOW,
        dead: SKIPPED, empty: "X = 1\n", ran: "def test_a(): pass\n", js: ""}, named=[early])
    assert report["changed_tests"][dead] == "runs in no CI job: always skipped" and dead not in report["ci_only"]
    assert report["changed_tests"][linux] == report["changed_tests"][ran] == "Tests"
    part = prepush.Part("tests")
    skipped = "1 skipped, 0 deselected"
    part.ran_nothing = {**dict.fromkeys((linux, db, early, dead), skipped), slow: "0 skipped, 1 deselected",
                        empty: "0 skipped, 0 deselected", "tests/test_js_suites.py": skipped, "tests/test_unchanged.py": skipped}
    failed, said = prepush.unchecked(part, report, as_tests=False)
    assert failed == {dead: f"{dead} ran nothing (1 skipped, 0 deselected), and no CI job runs it"}
    here, open_ = "ran nothing (1 skipped, 0 deselected) here; ", ", and nothing here shows that it does not skip there as well"
    assert sorted(said) == sorted([
        # Another job runs the database test and the early one.
        f"not checked: {db} {here}CI starts it in Tests + postgres{open_}", f"not checked: {early} {here}CI starts it in Tests + early{open_}",
        # A test that needs Linux: the Tests job runs it, and only that can show that it passes.
        *(f"not checked: {name} {here}only the pull request's Tests job can show that it runs there and passes" for name in (js, linux)),
        # What the plan says of these two already, in its own line and no other.
        f"runs in no CI job: slow: {slow}: every test", f"{empty}: pytest finds no test in it; nothing here shows that any CI job runs it"])
    assert {line for line in said if empty in line or slow in line} <= set(prepush.unrun_lines(report))
    # The container is the Tests job: what ran nothing there runs nothing in it either.
    failed, said = prepush.unchecked(part, report, as_tests=True)
    assert set(failed) == {dead, js, linux} and len(said) == 4 and any(empty in line for line in said)
    # Control: each ran.
    part.ran_nothing = {"tests/test_unchanged.py": skipped}
    assert prepush.unchecked(part, report, as_tests=True) == ({}, [])
    # Nobody knows: said as that, and never as nothing to say.
    part.ran_nothing = None
    failed, (said,) = prepush.unchecked(part, report, as_tests=False)
    assert not failed and said.startswith("not checked: ") and "not known" in said and linux in said


def test_a_skip_that_hangs_on_a_condition_is_not_read_as_one_everywhere(monkeypatch, tmp_path):
    report = _plan_of(monkeypatch, tmp_path, {"tests/test_a.py":
        "import pytest, sys\npytestmark = pytest.mark.skip(reason='x') if sys.platform == 'win32' else []\ndef test_a(): pass\n",
        "tests/test_b.py": SKIPPED + "def test_b(): pass\n"})
    assert report["changed_tests"] == {
        "tests/test_a.py": "Tests", "tests/test_b.py": "Tests; runs in no CI job: always skipped: test_a"}


def test_the_plan_and_what_ran_nothing_give_one_answer_about_a_mark_the_text_does_not_show(monkeypatch, tmp_path):
    """pytest's own collection says which tests are slow; what runs none of the rest is judged by the same."""
    alias, mixed, some = "tests/test_alias.py", "tests/test_mixed.py", "tests/test_part.py"
    slow = "from pytest import mark as m\n@m.slow\ndef test_long(): pass\n"
    skipped = "@m.skip(reason='x')\nclass TestOff:\n    def test_a(self): pass\n"
    report = _plan_of(monkeypatch, tmp_path, {alias: slow, mixed: slow + skipped.replace("m.skip", "pytest.mark.skip").join(("import pytest\n", "")),
                                              some: slow + "def test_b(): pass\n"})
    assert report["changed_tests"] == {alias: "runs in no CI job: slow", mixed: "runs in no CI job: slow or always skipped",
                                       some: "Tests; runs in no CI job: slow: test_long"}
    assert {name: by["jobs"] for name, by in report["run_by"].items()} == {alias: [], mixed: [], some: ["tests"]}
    part = prepush.Part("tests")
    part.ran_nothing = {alias: "0 skipped, 1 deselected", mixed: "1 skipped, 1 deselected"}
    failed, said = prepush.unchecked(part, report, as_tests=False)
    assert list(failed) == [mixed] and said == [f"runs in no CI job: slow: {alias}: every test"]


_ALWAYS = "@pytest.mark.skip(reason='always')\n"
_FAILS = "def test_a(): assert False\n"
_PG = "@pytest.mark.postgres\n"
#: A test that every job skips, by the way the mark came to it.
_DEAD = {
    "direct": _ALWAYS + _FAILS,
    "for a database": _ALWAYS + _PG + _FAILS,
    "a name of its own": "skip_db = pytest.mark.skip(reason='always')\n@skip_db\n" + _PG + _FAILS,
    "an alias of mark": "from pytest import mark as m\n@m.skip(reason='always')\n" + _PG + _FAILS,
    "its only case": "@pytest.mark.parametrize('n', [pytest.param(1, marks=pytest.mark.skip)])\n" + _PG + "def test_a(n): assert False\n",
    "its class": _ALWAYS + "class TestA:\n    " + _PG + "    def test_a(self): assert False\n",
    "its module": "pytestmark = [pytest.mark.postgres, pytest.mark.skip]\n" + _FAILS,
    "a hook": _PG + "def test_hooked(): assert False\n",
    "a class in it": "class TestOut:\n    " + _ALWAYS + "    class TestA:\n        " + _PG + "        def test_a(self): assert False\n",
    "either way": "pytestmark = pytest.mark.skip if os.name == 'nt' else [pytest.mark.skip, pytest.mark.postgres]\n" + _PG + _FAILS,
    "and, or": "pytestmark = (os.name and pytest.mark.skip) or []\n" + _PG + _FAILS,
    "unittest": "import unittest\nclass TestA(unittest.TestCase):\n    @unittest.skip('always')\n    def test_a(self): assert False\n",
}
#: Tests that skip here and that a job may run.
_ALIVE = {
    "needs a server": "@pytest.mark.skipif(not os.environ.get('KAZMA_DATABASE_URL'), reason='x')\n" + _PG + _FAILS,
    "a class that asks for the job's setting":
        "@(pytest.mark.skip if not os.getenv('KAZMA_TEST_ALLOW_REAL_DB') else lambda c: c)\nclass TestA:\n    " + _PG + "    def test_a(self): pass\n",
    "unless armed": "@(pytest.mark.skip if os.getenv('KAZMA_TEST_SECOND_LOCK') != 'armed' else lambda c: c)\n" + _PG + _FAILS,
    "a module that asks": "pytestmark = [] if os.getenv('KAZMA_TEST_ALLOW_REAL_DB') else [pytest.mark.skip]\n" + _PG + _FAILS,
    "a module that asks, with or": "pytestmark = (os.getenv('KAZMA_TEST_ALLOW_REAL_DB') and []) or (not os.getenv('KAZMA_TEST_ALLOW_REAL_DB') and pytest.mark.skip) or []\n" + _PG + _FAILS,
    "in its body": _PG + "def test_a(): pytest.skip('no server')\n",
    "a database test": _PG + _FAILS,
}


def _judged_file(monkeypatch, tmp_path, texts: dict[str, str], **how) -> tuple[dict, dict[str, str], prepush.Part]:
    """The plan of a change to a file for each of *texts*, and what a part says of it that ran nothing of any."""
    names = {key: f"tests/test_{n}.py" for n, key in enumerate(texts)}
    (tmp_path / "tests").mkdir(exist_ok=True)
    (tmp_path / "tests/conftest.py").write_text(
        "import pytest\ndef pytest_collection_modifyitems(items):\n    for item in items:\n"
        "        if item.name == 'test_hooked':\n            item.add_marker(pytest.mark.skip)\n")
    report = _plan_of(monkeypatch, tmp_path, {names[key]: "import os, pytest, sys\n" + text for key, text in texts.items()}, **how)
    part = prepush.Part("tests")
    part.ok, part.ran_nothing = True, dict.fromkeys(names.values(), "1 skipped, 0 deselected")
    prepush.refuse_unchecked(part, report, as_tests=False)
    return report, names, part


def test_no_job_is_credited_with_a_test_it_skips_by_a_mark_whoever_put_it_there(monkeypatch, tmp_path):
    """pytest says which tests carry it, collected as each job collects them: a reading of the text missed
    one way after another, and called a class that only asks for the job's own setting skipped for ever."""
    report, names, part = _judged_file(monkeypatch, tmp_path, {**_DEAD, **_ALIVE})
    assert {key: report["changed_tests"][names[key]] for key in _DEAD} == dict.fromkeys(_DEAD, "runs in no CI job: always skipped")
    assert {key: report["changed_tests"][names[key]] for key in _ALIVE} == {
        key: "postgres" if key.startswith(("a class", "a module", "unless")) else "Tests + postgres" for key in _ALIVE}
    assert not part.ok and part.failures.splitlines() == [
        f"{names[key]} ran nothing (1 skipped, 0 deselected), and no CI job runs it" for key in _DEAD]
    # Of a skip decided as the test runs nothing is claimed, and the line says so.
    assert [line.partition(" ran nothing")[0] for line in part.unchecked] == [f"not checked: {names[key]}" for key in _ALIVE]
    assert all("nothing here shows that it does not skip there as well" in line for line in part.unchecked)


def test_of_a_file_with_both_the_tests_no_job_runs_are_named(monkeypatch, tmp_path):
    report, names, part = _judged_file(monkeypatch, tmp_path, {
        "mixed": _PG + "def test_rows(): pass\n" + _ALWAYS + _FAILS + _ALWAYS + _PG + "def test_b(): pass\n"})
    assert report["in_no_job"][names["mixed"]] == {"why": "always skipped", "whole": False, "tests": ["test_a", "test_b"]}
    assert part.ok and part.unchecked[0] == f"runs in no CI job: always skipped: {names['mixed']}: test_a, test_b"
    assert "CI starts the rest of it in Tests + postgres" in part.unchecked[1]


def test_a_mark_that_hangs_on_the_system_is_read_as_the_jobs_system_reads_it(monkeypatch, tmp_path):
    """The Tests job runs on Linux. What skips here because this is another is no test that always skips."""
    here, other = ("nt", "posix") if os.name == "nt" else ("posix", "nt")
    monkeypatch.setitem(prepush._RUNNERS, "ubuntu", "linux" if os.name == "nt" else "win32")
    ask = "@(pytest.mark.skip if {} else lambda c: c)\n" + _FAILS
    report, names, part = _judged_file(monkeypatch, tmp_path, {
        "os.name": ask.format(f"os.name == {here!r}"), "sys.platform": ask.format(f"sys.platform == {sys.platform!r}"),
        "platform": "import platform\n" + ask.format(f"platform.system() == {platform.system()!r}"),
        "both": ask.format(f"os.name in ({here!r}, {other!r})"),
        "not there": ask.format(f"os.name == {other!r}"),
        "unreadable": "from pathlib import Path\nif os.name == " + repr(other) + ":\n    import no_such_module\n" + _ALWAYS + _FAILS})
    assert [report["changed_tests"][names[key]] for key in ("os.name", "sys.platform", "platform")] == ["Tests"] * 3
    # One that only the job's system skips is run nowhere, though it runs here.
    assert part.failures.splitlines() == [f"{names[key]} ran nothing (1 skipped, 0 deselected), and no CI job runs it" for key in ("both", "not there")]
    # What cannot be collected as the job's system is unknown: said, and refused by nobody.
    ((name, why),) = report["unknown_tests"].items()
    assert name == names["unreadable"] and "no_such_module" in why
    assert f"{name}: {why}; nothing here shows that any CI job runs it" in part.unchecked


def test_a_hook_that_skips_on_one_system_is_asked_as_the_jobs_system(monkeypatch, tmp_path):
    """A conftest that skips on Windows alone made a test "always skipped" in the Linux job too."""
    monkeypatch.setitem(prepush._RUNNERS, "ubuntu", "linux" if os.name == "nt" else "win32")
    hook = "import os, sys, pytest\n{early}def pytest_collection_modifyitems(items):\n    for item in items:\n        if {when}:\n            item.add_marker(pytest.mark.skip)\n"
    for number, (early, when, said) in enumerate((
            ("", f"os.name == {os.name!r}", "Tests"), ("", f"sys.platform == {sys.platform!r}", "Tests"),
            ("", f"os.name != {os.name!r}", "runs in no CI job: always skipped"), ("", "True", "runs in no CI job: always skipped"),
            # What it asked as it was imported it asked of this system: nobody can say what it is there.
            (f"HERE = os.name == {os.name!r}\n", "HERE", "unknown: "))):
        folder = tmp_path / str(number)
        (folder / "tests").mkdir(parents=True)
        (folder / "tests/conftest.py").write_text(hook.format(early=early, when=when))
        report = _plan_of(monkeypatch, folder, {"tests/test_a.py": _FAILS})
        assert report["changed_tests"]["tests/test_a.py"].startswith(said), (early, when, report["changed_tests"])


#: Beside the tests: a helper they import, which sees the job's system as they do, and a conftest and a module of the
#: product, which keep what they found on this one.
_ASKED_ELSEWHERE = {
    "tests/_helpers.py": "import os, sys, shutil\nON_LINUX = sys.platform == 'linux'\nNO_TOOL = shutil.which('no-such-tool') is None\n"
                         "def on_linux():\n    return os.name == 'posix'\n",
    "tests/conftest.py": "import os, sys\nsys.path.insert(0, os.getcwd())\nON_LINUX = sys.platform.startswith('linux')\nGUESSED = ON_LINUX and len(sys.argv) > 0\n",
    "product.py": "import os\nHERE = os.name == 'nt'\n",
}
#: Skips that hang on the system, by what the Linux job does with the test, asked from a Windows PC.
_ON_LINUX = {
    "skips": {
        "a condition": "@pytest.mark.skipif(sys.platform == 'linux', reason='x')\n",
        "os.name": "@pytest.mark.skipif(os.name != 'nt', reason='x')\n",
        "as text": "@pytest.mark.skipif(\"sys.platform == 'linux'\", reason='x')\n",
        "by name": "@pytest.mark.skipif(condition=os.name in ('posix', 'java'), reason='x')\n",
        "its own name": "WIN = sys.platform == 'win32'\nwindows = pytest.mark.skipif(not WIN, reason='x')\n@windows\n",
        "the module": "pytestmark = pytest.mark.skip('x') if sys.platform.startswith('linux') else []\n",
        "platform.system": "import platform\npytestmark = [pytest.mark.skip('x')] if platform.system() == 'Linux' else []\n",
        "under an if": "if os.name == 'posix':\n    pytestmark = pytest.mark.skip('x')\n",
        "a helper's": "from _helpers import ON_LINUX\n@pytest.mark.skipif(ON_LINUX, reason='x')\n",
        "a conftest's": "from conftest import ON_LINUX\npytestmark = pytest.mark.skip('x') if ON_LINUX else []\n",
        "a conftest's, skipif": "from conftest import ON_LINUX\n@pytest.mark.skipif(ON_LINUX, reason='x')\n",
        "the product's": "import product\n@pytest.mark.skipif(not product.HERE, reason='x')\n",
        "or a tool": "import shutil\n@pytest.mark.skipif(os.name != 'nt' or not shutil.which('cmd'), reason='x')\n",
        "always": "@pytest.mark.skipif(True, reason='x')\n",
        "unittest": "import unittest\n@unittest.skipUnless(sys.platform == 'win32', 'x')\n",
    },
    "runs": {
        "a condition": "@pytest.mark.skipif(sys.platform == 'win32', reason='x')\n",
        "os.name": "@pytest.mark.skipif(os.name == 'nt', reason='x')\n",
        "as text": "@pytest.mark.skipif(\"sys.platform == 'win32'\", reason='x')\n",
        "the module": "pytestmark = pytest.mark.skip('x') if not sys.platform.startswith('linux') else []\n",
        "a helper's": "from _helpers import ON_LINUX\npytestmark = [] if ON_LINUX else [pytest.mark.skip]\n",
        "a conftest's": "from conftest import ON_LINUX\npytestmark = [] if ON_LINUX else [pytest.mark.skip]\n",
        "the product's": "import product\npytestmark = pytest.mark.skip('x') if product.HERE else []\n",
        "a tool alone": "import shutil\n@pytest.mark.skipif(shutil.which('no-such-tool') is None, reason='x')\n",
        "a setting alone": "@pytest.mark.skipif(not os.environ.get('KAZMA_NO_SUCH'), reason='x')\n",
        "a tool of this one": "import shutil\n@pytest.mark.skipif(os.name == 'nt' and not shutil.which('no-such-tool'), reason='x')\n",
    },
    "nobody can say": {
        "and a tool": "import shutil\n@pytest.mark.skipif(os.name != 'nt' and not shutil.which('no-such-tool'), reason='x')\n",
        "a tool's mark": "import shutil\npytestmark = [] if shutil.which('no-such-tool') else [pytest.mark.skip]\n",
        "a helper's tool": "from _helpers import NO_TOOL\npytestmark = [pytest.mark.skip] if NO_TOOL else []\n",
        "a helper's function": "from _helpers import on_linux\n@pytest.mark.skipif(on_linux(), reason='x')\n",
        "a conftest's guess": "from conftest import GUESSED\n@pytest.mark.skipif(GUESSED, reason='x')\n",
        "one case": "@pytest.mark.parametrize('n', [pytest.param(1, marks=pytest.mark.skipif(os.name != 'nt', reason='x'))])\n",
        "whole, as it is imported": "if sys.platform != 'win32':\n    pytest.skip('x', allow_module_level=True)\n",
        "a module of Windows": "pytest.importorskip('winreg')\n",
        "a module of Linux": "pytest.importorskip('fcntl')\n",
    },
}


@pytest.mark.skipif(os.name != "nt", reason="asked from Windows for a Linux job; the other way is the test above")
def test_a_skip_that_hangs_on_the_jobs_system_is_worked_out_for_it_or_left_open(monkeypatch, tmp_path):
    """A test the Linux job skips by its system was credited to that job from here: the condition of a skipif is
    looked at as the test starts, and a name of the conftest's had this system's value."""
    for name, text in _ASKED_ELSEWHERE.items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(text)
    texts = {(what, how): text + ("def test_a(n): assert False\n" if "'n'" in text else _FAILS) for what, several in _ON_LINUX.items() for how, text in several.items()}
    names = {key: f"tests/test_{n}.py" for n, key in enumerate(texts)}
    report = _plan_of(monkeypatch, tmp_path, {names[key]: "import os, pytest, sys\n" + text for key, text in texts.items()})
    said = {key: report["changed_tests"][names[key]] for key in texts}
    wanted = {"skips": "runs in no CI job: always skipped", "runs": "Tests"}
    wrong = {key: answer for key, answer in said.items()
             if answer != wanted.get(key[0], answer) or key[0] not in wanted and not answer.startswith("unknown: ")}
    assert not wrong, wrong
    # Where it ran nothing here either, what no job runs is refused, and what nobody can say is only said.
    part = prepush.Part("tests")
    part.ok, part.ran_nothing = True, dict.fromkeys(names.values(), "1 skipped, 0 deselected")
    prepush.refuse_unchecked(part, report, as_tests=False)
    assert {line.partition(" ran nothing")[0] for line in part.failures.splitlines()} == {names[key] for key in texts if key[0] == "skips"}


def test_a_job_whose_settings_cannot_be_told_leaves_the_answer_open(monkeypatch, tmp_path):
    real = prepush.job_settings
    monkeypatch.setattr(prepush, "job_settings", lambda job, name: [None] if job == "postgres" else real(job, name))
    report, names, part = _judged_file(monkeypatch, tmp_path, {
        "marked": _DEAD["for a database"], "database": _ALIVE["a database test"],
        "mixed": _PG + "@pytest.mark.slow\n" + _FAILS + "@pytest.mark.slow\ndef test_b(): pass\ndef test_c(): pass\n"})
    assert part.ok and "whether postgres does is not known" in report["unknown_tests"][names["marked"]]
    # Tests selects it, and only that is known: no credit to the other, and no refusal in the container for it.
    assert report["changed_tests"][names["database"]] == "Tests"
    failed, said = prepush.unchecked(part, report, as_tests=True)
    assert not failed and any(names["database"] in line and "whether postgres runs it is not known" in line for line in said)
    # Of a file with both, a test is said to be slow or unknown, and never both.
    mixed = names["mixed"]
    assert report["unknown_tests"][mixed].startswith("test_a, test_b: ") and mixed not in report["in_no_job"]


def test_a_test_whose_marks_hang_on_the_jobs_settings_is_taken_by_the_marks_it_has_there(monkeypatch, tmp_path):
    """Marked for the database only where there is none: the unit job skipped it, the database job left it out,
    and the marks it had here credited that job with it."""
    swaps = "pytestmark = [] if os.getenv('KAZMA_TEST_ALLOW_REAL_DB') else [pytest.mark.postgres, pytest.mark.skip]\n" + _FAILS
    turns = "pytestmark = [pytest.mark.postgres] if os.getenv('KAZMA_TEST_ALLOW_REAL_DB') else [pytest.mark.skip]\n" + _FAILS
    slow = "pytestmark = [pytest.mark.slow] if os.getenv('KAZMA_DB_BACKEND') == 'sqlite' else []\n# pytest.mark.postgres\n" + _FAILS
    report, names, part = _judged_file(monkeypatch, tmp_path, {"swaps": swaps, "turns": turns, "slow": slow})
    assert report["changed_tests"] == {names["swaps"]: "runs in no CI job: always skipped", names["turns"]: "postgres",
                                       names["slow"]: "runs in no CI job: slow"}
    assert part.failures == f"{names['swaps']} ran nothing (1 skipped, 0 deselected), and no CI job runs it"


def test_a_job_that_does_not_say_which_files_it_runs_may_run_any(monkeypatch, tmp_path):
    """Its files in a variable, it named nothing, and what it alone runs was refused."""
    for number, given in enumerate(('"$FILES" -q', "-q $(cat list.txt)", "tests/test_x*.py", "tests/", "-q", "tests/test_x.py -k some")):
        folder = tmp_path / str(number)
        (folder / "tests").mkdir(parents=True)
        real = _ci_yml
        with monkeypatch.context() as other:
            other.setattr(sys.modules[__name__], "_ci_yml", lambda where, named: (real(where, named), (
                where / ".github/workflows/ci.yml").open("a").write(
                    f"  drill:\n    runs-on: ubuntu-latest\n    steps:\n      - run: python -m pytest {given}\n")))
            report, names, part = _judged_file(other, folder, {"slow": SLOW.removeprefix("import pytest\n"), "dead": _DEAD["direct"], "quick": _FAILS})
            assert prepush.jobs_unseen() == ["drill"], given
        for key in ("slow", "dead"):
            assert report["changed_tests"][names[key]].startswith("unknown: ") and "drill" in report["unknown_tests"][names[key]], given
        assert part.ok and not report["in_no_job"], given  # nothing is refused for it
        assert report["changed_tests"][names["quick"]] == "Tests"  # and nothing credited to it
    # Every command of the real file says what it runs.
    monkeypatch.setattr(prepush, "REPO", REPO)
    assert prepush.jobs_unseen() == []


def test_the_settings_of_a_job_are_those_ci_yml_gives_the_step_that_runs_the_file():
    names = {job: sorted(files)[0] for job, files in prepush.workflow_tests().items() if files and job not in (
        "playwright-smoke", "unified-turn-lifecycle")}
    told = {job: prepush.job_settings(job, name) for job, name in {**names, "tests": "tests/test_x.py", "postgres": "tests/test_x.py",
                                                                    "pgvector": "tests/test_x.py"}.items()}
    assert [job for job, settings in told.items() if None in settings] == [], "a job whose settings nobody can tell"
    assert {job: {each.marker for each in settings} for job, settings in told.items() if job in ("tests", "postgres", "pgvector", "second-lock-pgvector", "recovery-drills")} == {
        "tests": {"not slow"}, "postgres": {"postgres"}, "pgvector": {"pgvector"}, "second-lock-pgvector": {""}, "recovery-drills": {""}}
    armed = [dict(each.env).get("KAZMA_TEST_SECOND_LOCK") for each in told["postgres"]]
    assert armed == [None, "armed"] == [dict(each.env).get("KAZMA_TEST_SECOND_LOCK") for each in told["second-lock-pgvector"]]
    assert {each.system for job, settings in told.items() for each in settings} == {"linux", "win32"}
    # Collected here, no address in them may be one that answers.
    addresses = [value for settings in told.values() for each in settings for _, value in each.env if "://" in value]
    assert addresses and all("127.0.0.1:1" in value for value in addresses)


def test_the_files_of_a_named_set_are_the_jobs_wherever_they_are_asked_for(monkeypatch):
    """postgres_suite.SETS was read by the choice of jobs alone: the plan left out the job that runs those files."""
    import postgres_suite

    text = (REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    inputs = prepush.workflow_tests()
    assert set(re.findall(r"postgres_suite\.py --set (\w+)", text)) == set(postgres_suite.SETS)
    assert inputs["second-lock-pgvector"] == set(postgres_suite.SETS["second_lock"])
    name = "tests/test_pg_second_lock_arming.py"
    assert "second-lock-pgvector" in prepush.jobs_naming(name, {"jobs": {}}, inputs)
    # Neither has a list of its own: a file added to the set is in both.
    monkeypatch.setitem(postgres_suite.SETS, "second_lock", ("tests/test_planted.py",))
    inputs = prepush.workflow_tests()
    assert inputs["second-lock-pgvector"] == {"tests/test_planted.py"}
    monkeypatch.setattr(prepush, "SPECIALISTS", {"second-lock-pgvector": ()})
    assert prepush.specialists([], [], inputs) == {"second-lock-pgvector": False}
    assert not prepush.specialists([], [name], inputs)["second-lock-pgvector"]


def test_a_job_names_a_file_only_where_it_runs_it(monkeypatch, tmp_path):
    """The Tests job says a path in a message, and was credited with every slow test of that file."""
    import yaml

    flow = yaml.safe_load((REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    named = prepush._named_in_ci()
    anchors = [job for job in flow["jobs"] if job.startswith("runtime-compatibility-")]  # their steps are another's, by an alias
    for job, about in flow["jobs"].items():
        runs = set()
        for step in about.get("steps") or []:
            for line in str(step.get("run") or "").replace("\\\n", " ").splitlines():
                if line.split()[:3] == ["python", "-m", "pytest"]:
                    runs.update(word.strip("\"'") for word in line.split() if word.strip("\"'").startswith("tests/"))
        assert job in anchors or {entry for entry in named[job]} == runs or job == "second-lock-pgvector", job
    text = (REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "tests/test_docx_rtl_visual.py would skip" in text and not named["tests"]
    # What is no command, each in a job of its own.
    file = "tests/test_x.py"
    (tmp_path / ".github/workflows").mkdir(parents=True)
    (tmp_path / ".github/workflows/ci.yml").write_text(f"""jobs:
  message:
    steps:
      - run: |
          echo "python -m pytest {file}"
          echo "::error::{file} would skip"
  comment:
    steps:
      # python -m pytest {file}
      - run: python -m build  # {file}
  filter:
    paths:
      - {file}
    if: contains(github.event.paths, '{file}')
  after:
    steps:
      - run: |
          python -m pytest tests/test_y.py -q
          cat {file}
  bare:
    steps:
      - run: pytest tests/test_y.py
      - run: python3 -X dev -m pytest tests/test_z.py
  runs:
    steps:
      - run: |
          FAST=1 python -m pytest -q tests/test_y.py \\
            {file}::test_a -v | tee log
""", encoding="utf-8")
    monkeypatch.setattr(prepush, "REPO", tmp_path)
    assert prepush._named_in_ci() == {"message": set(), "comment": set(), "filter": set(), "after": {"tests/test_y.py"},
                                      "bare": {"tests/test_y.py", "tests/test_z.py"},
                                      "runs": {"tests/test_y.py", f"{file}::test_a"}}


def test_a_slow_test_of_a_file_the_tests_job_only_mentions_runs_in_no_job(monkeypatch):
    name = "tests/test_docx_rtl_visual.py"
    tests = {"test_shown": {"marks": [], "left_out": False}, "test_slow_rtl": {"marks": ["slow"], "left_out": True}}
    jobs = [prepush.TESTS, *prepush.jobs_naming(name, {"jobs": {}}, prepush.workflow_tests())]
    credit = prepush.who_runs(name, prepush.workflow_nodes(), {job: [tests] for job in jobs})
    assert jobs == ["tests"] and credit.runs == {"test_shown": ["tests"], "test_slow_rtl": []}
    # And the container, which stands for that job, is not answered by the same job under another name.
    report = {"run_by": {name: {"file": name, "jobs": jobs}}, "in_no_job": {}, "unknown_tests": {}}
    part = prepush.Part("linux")
    part.ran_nothing = {name: "2 skipped, 0 deselected"}
    assert list(prepush.unchecked(part, report, as_tests=True)[0]) == [name]


def test_a_job_that_names_one_test_is_credited_with_that_test_alone(monkeypatch, tmp_path):
    """The recovery drills run one test of tests/test_pg_outage_ridden_out.py, and had the whole file to their credit."""
    drill, whole = "tests/test_drill.py", "tests/test_whole.py"
    slow = SLOW + "@pytest.mark.slow\n@pytest.mark.parametrize('n', [1, 2])\ndef test_other(n): pass\n"
    monkeypatch.setattr(sys.modules[__name__], "_ci_yml", lambda *_: None)  # its own is below
    (tmp_path / ".github/workflows").mkdir(parents=True)
    (tmp_path / ".github/workflows/ci.yml").write_text(
        "jobs:\n  tests:\n    runs-on: ubuntu-latest\n    steps:\n      - run: python scripts/fast_test.py\n"
        "  early:\n    runs-on: ubuntu-latest\n    steps:\n      - run: |\n"
        f'          python -m pytest "{drill}::test_long" -v\n          # {drill}\n          python -m pytest {whole}::test_long {whole}\n')
    report = _plan_of(monkeypatch, tmp_path, {drill: slow, whole: slow}, named=[drill, whole])
    assert report["in_no_job"] == {drill: {"why": "slow", "whole": False, "tests": ["test_other"]}}
    assert report["changed_tests"] == {drill: "early; runs in no CI job: slow: test_other", whole: "early"}
    # The workflow as it is: every test a job names, and the job that takes it.
    monkeypatch.setattr(prepush, "REPO", REPO)
    assert prepush.workflow_nodes() == {"recovery-drills": {
        "tests/test_pg_outage_ridden_out.py": {"test_a_real_postgres_outage_is_ridden_out"}}}


def test_a_file_nobody_knows_a_job_for_is_never_promised_to_tests(monkeypatch, tmp_path):
    """The plan said "not known to run in any CI job", and beside it that the Tests job can show it passes."""
    absent = "tests/test_absent.py"
    report = _plan_of(monkeypatch, tmp_path, {
        absent: "import pytest\npytest.importorskip('no_such_module_here')\ndef test_x(): pass\n"})
    assert absent in report["unknown_tests"] and report["run_by"][absent]["jobs"] == []
    part = prepush.Part("tests")
    part.ran_nothing = {absent: "1 skipped, 0 deselected"}
    for as_tests in (False, True):  # it stays unknown, and is refused by neither part
        failed, said = prepush.unchecked(part, report, as_tests=as_tests)
        assert not failed and said == [
            f"{absent}: pytest skips all of it as it is imported: could not import 'no_such_module_here': No module named 'no_such_module_here'; "
            "nothing here shows that any CI job runs it"]


def test_what_ran_nothing_is_read_from_the_runner_or_is_unknown(tmp_path):
    """fast_test.py's own words and file, not a copy of them written here."""
    import ci_shards
    import fast_test

    ran_nothing = {"tests/test_a.py": {"skipped": 3, "deselected": 1}}
    known = {"tests/test_a.py": "3 skipped, 1 deselected"}
    path = tmp_path / "took.json"
    totals = "[fast-test] TOTALS in 1s: 3 passed\n"
    assert prepush.what_ran_nothing(totals, path) is None
    ci_shards.write_durations(path, "unit", {}, ran_nothing=ran_nothing)
    assert prepush.what_ran_nothing("", path) == known
    ci_shards.write_durations(path, "unit", {}, ran_nothing={})
    assert prepush.what_ran_nothing("", path) == {}
    for text in ("{", "[]", '{"unit": {}}', '{"ran_nothing": ["tests/test_a.py"]}', '{"ran_nothing": {"a": 3}}'):
        path.write_text(text)
        assert prepush.what_ran_nothing(totals, path) is None, text

    def said(files: dict) -> str:
        with contextlib.redirect_stdout(io.StringIO()) as out:
            fast_test.report_ran_nothing(files, 9, named=True)
        return out.getvalue()

    assert prepush.what_ran_nothing(totals + said(ran_nothing)) == known
    assert prepush.what_ran_nothing(said({"tests/test_old.py": {"skipped": 1, "deselected": 0}}) + totals) == {}
    assert prepush.what_ran_nothing("the container went away\n") is None
    assert prepush.what_ran_nothing(totals + said(ran_nothing).rsplit("  ran nothing", 1)[0]) is None, "cut short"


@pytest.mark.parametrize("name", ["tests", "linux"])
def test_a_part_that_ran_nothing_of_a_changed_test_fails_and_names_it(monkeypatch, tmp_path, capsys, name):
    monkeypatch.setattr(prepush, "REPO", tmp_path)
    changed = {"tests/test_dead.py": SKIPPED, "tests/test_other.py": "def test_a(): pass\n"}
    report = _plan_of(monkeypatch, tmp_path, changed)
    monkeypatch.setattr(sys.modules["fast_test"], "REPO", REPO)  # the plan is made: the inventory is this checkout's
    monkeypatch.setattr(prepush, "coverage_plan", lambda *args: report)
    asked = []
    monkeypatch.setattr(prepush, "local_only_failures", lambda names, log: asked.append(names) or [n for n in names if n not in passes_here])
    passes_here: list[str] = []

    def ran(*nothing):
        def run(part, *_):
            part.ok, part.ran_nothing = True, dict.fromkeys(nothing, "2 skipped, 0 deselected")
        capsys.readouterr()
        code = _run_main(monkeypatch, tmp_path, changed=tuple(changed), **{name: run})
        return code, capsys.readouterr().out

    code, out = ran("tests/test_dead.py")
    assert code == 1 and "tests/test_dead.py ran nothing" in out and "2 skipped" in out and f"FAILED: {name}" in out
    assert ran() [0] == 0
    code, out = ran("tests/test_other.py")
    if name == "tests":  # this may not be the Tests job's system: said beside the result, and not refused
        assert code == 0 and not asked and "not checked: tests/test_other.py" in out.strip().splitlines()[-2]
        return
    assert code == 1 and "tests/test_other.py ran nothing" in out
    passes_here.append("tests/test_other.py")  # a test of this system: it ran and passed here
    code, out = ran("tests/test_other.py")
    assert code == 0 and "not checked: tests/test_other.py" in out and "passed here" in out
