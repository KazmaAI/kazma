"""The Postgres job runs what the tests themselves claim, and nothing leaks in.

Two rules, one per incident class:

1. **The marker is the list.** A test verified against a real Postgres carries
   ``@pytest.mark.postgres``; ``scripts/postgres_suite.py`` runs exactly those,
   and the CI job runs the script. The job used to hold a list of file names
   in ci.yml, which let a file be all-or-nothing and kept the claim far from
   the test that makes it.

2. **No test loads a real ``.env``.** Two Postgres tests parsed the working
   directory's ``.env`` into ``os.environ`` -- one also the operator's LIVE
   install ``.env``, by hard-coded path, with ``override=True``. On the dev box
   that flipped the backend to SQLite for every later test in the process
   (found 2026-09-25, when the marker changed the job's file order and
   ``TaskStore()`` stopped seeing Postgres); on a box whose ``.env`` names a
   live database it would have pointed the suite at it. The root conftest's
   dotenv stub is a guard, not a licence.
"""

from __future__ import annotations

import ast
import importlib.util
import re
import subprocess
import sys
import textwrap
import threading
from pathlib import Path
from typing import Any

import pytest

from tests._bash import find_bash

REPO = Path(__file__).resolve().parents[1]
CI = REPO / ".github" / "workflows" / "ci.yml"


def _suite():
    name = "_kazma_postgres_suite"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / "postgres_suite.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


# ── 1. the marker is the list ─────────────────────────────────────────────


def _postgres_job(ci_text: str) -> str:
    """The Postgres job's text, up to the next job (whichever it is)."""
    rest = ci_text.split("\n  postgres:\n", 1)[1]
    return re.split(r"\n  [a-z0-9][a-z0-9_-]*:\n", rest, maxsplit=1)[0]


def test_the_ci_job_runs_the_marked_suite():
    job = _postgres_job(CI.read_text(encoding="utf-8"))
    assert "run: python scripts/postgres_suite.py" in job
    assert "tests/test_" not in job.split("run: python scripts/postgres_suite.py", 1)[1], (
        "a hand-kept file list is back in the Postgres job -- mark the tests instead"
    )
    assert 'KAZMA_TEST_ALLOW_REAL_DB: "1"' in job, "without it conftest pins SQLite"


SUITE = 'python scripts/postgres_suite.py --lane "${{ matrix.lane }}"'


#: What the armed run sets apart from the unarmed one: its database and the lock.
_ARMED_RUN_OWN = ("KAZMA_DATABASE_URL", "KAZMA_TEST_SECOND_LOCK")


def armed_run_problems(job: dict) -> list[str]:
    """Why the Postgres job does not also run the suite with Spaces' second
    lock armed (S4-01 step 5 review M2): a second run of the script with
    ``KAZMA_TEST_SECOND_LOCK=armed``, on a database of its own made by an
    earlier step, run even when the unarmed run failed, in the same
    environment but for its database and the lock (delta review N4: without
    KAZMA_DB_BACKEND the self-check skipped and the armed run went green).

    Each run has a runner of its own. A step's condition names its matrix
    entry exactly: one that names no entry skips the suite in a green job."""
    steps = job.get("steps") or []
    runs = [s for s in steps if str(s.get("run") or "").strip() == SUITE]
    plain = [s for s in runs if "KAZMA_TEST_SECOND_LOCK" not in (s.get("env") or {})]
    armed = [s for s in runs if str((s.get("env") or {}).get("KAZMA_TEST_SECOND_LOCK") or "").lower() == "armed"]
    problems = [] if plain else ["the suite does not run unarmed"]
    strategy = job.get("strategy") or {}
    if strategy.get("matrix") != {"lock": ["unarmed", "armed"], "lane": ["stores", "documents"]}:
        problems.append("each lock needs separate store and document servers")
    if strategy.get("fail-fast") is not False:
        problems.append("one run's failure ends the other")
    if job.get("continue-on-error") or any(s.get("continue-on-error") for s in steps):
        problems.append("a failure is let through")
    if any(s.get("if") != "matrix.lock == 'unarmed'" for s in plain):
        problems.append("the unarmed run is not its runner's")
    if not armed:
        return [*problems, "the suite does not run armed"]
    for step in armed:
        env = step.get("env") or {}
        url = str(env.get("KAZMA_DATABASE_URL") or "")
        if env.get("KAZMA_TEST_ALLOW_REAL_DB") != "1":
            problems.append("the armed run lacks KAZMA_TEST_ALLOW_REAL_DB: conftest pins SQLite")
        for other in plain:
            theirs = {k: v for k, v in (other.get("env") or {}).items() if k not in _ARMED_RUN_OWN}
            mine = {k: v for k, v in env.items() if k not in _ARMED_RUN_OWN}
            differ = sorted(k for k in set(mine) | set(theirs) if mine.get(k) != theirs.get(k))
            if differ:
                problems.append("the armed run's environment differs from the unarmed run's: " + ", ".join(differ))
        if url in {str((p.get("env") or {}).get("KAZMA_DATABASE_URL") or "") for p in plain}:
            problems.append("the armed run reuses the unarmed run's database")
        made = [s for s in steps[:steps.index(step)]
                if f"CREATE DATABASE {url.rsplit('/', 1)[-1]}" in str(s.get("run") or "")]
        if not made:
            problems.append("no earlier step makes the armed run's database")
        if any(s.get("if") != "matrix.lock == 'armed'" for s in (step, *made)):
            problems.append("the armed run is not its runner's")
    return problems


def _ci_postgres_job() -> dict:
    import yaml

    return yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]["postgres"]


def test_the_ci_job_runs_the_suite_armed_too():
    job = _ci_postgres_job()
    assert armed_run_problems(job) == []
    assert "postgres" in job["services"]
    assert "${{ matrix.lane }}" in job["name"]
    job["strategy"]["matrix"]["lane"].remove("documents")
    assert "each lock needs separate store and document servers" in armed_run_problems(job)


def test_control_each_armed_run_rule_finds_what_it_is_for():
    job = _ci_postgres_job()
    steps = job["steps"]
    armed = next(s for s in steps if (s.get("env") or {}).get("KAZMA_TEST_SECOND_LOCK"))
    made = next(s for s in steps if "CREATE DATABASE" in str(s.get("run") or ""))
    plain_url = next(s for s in steps if str(s.get("run") or "").strip() == SUITE)["env"]["KAZMA_DATABASE_URL"]

    def _changed(step: dict, **change: Any) -> dict:
        return {**job, "steps": [{**s, **change} if s is step else s for s in steps]}

    assert armed_run_problems({**job, "steps": [s for s in steps if s is not armed]}) == [
        "the suite does not run armed"]
    assert armed_run_problems({**job, "steps": [s for s in steps if s is not made]}) == [
        "no earlier step makes the armed run's database"]
    assert armed_run_problems(_changed(armed, env={**armed["env"], "KAZMA_DATABASE_URL": plain_url})) == [
        "the armed run reuses the unarmed run's database", "no earlier step makes the armed run's database"]
    assert armed_run_problems(_changed(armed, env={**armed["env"], "KAZMA_TEST_ALLOW_REAL_DB": "0"})) == [
        "the armed run lacks KAZMA_TEST_ALLOW_REAL_DB: conftest pins SQLite",
        "the armed run's environment differs from the unarmed run's: KAZMA_TEST_ALLOW_REAL_DB"]
    # The delta review's probe (N4): the backend dropped from the armed step only.
    no_backend = {k: v for k, v in armed["env"].items() if k != "KAZMA_DB_BACKEND"}
    assert armed_run_problems(_changed(armed, env=no_backend)) == [
        "the armed run's environment differs from the unarmed run's: KAZMA_DB_BACKEND"]
    plain = next(s for s in steps if str(s.get("run") or "").strip() == SUITE)
    # A condition that names no entry of the matrix, or the other run's.
    for wrong in ("matrix.lock == 'locked'", "matrix.lock == 'unarmed'", None):
        assert armed_run_problems(_changed(armed, **{"if": wrong})) == ["the armed run is not its runner's"]
        assert armed_run_problems(_changed(made, **{"if": wrong})) == ["the armed run is not its runner's"]
    for wrong in ("matrix.lock == 'plain'", "matrix.lock == 'armed'", None):
        assert armed_run_problems(_changed(plain, **{"if": wrong})) == ["the unarmed run is not its runner's"]
    matrix = job["strategy"]["matrix"]
    assert armed_run_problems({**job, "strategy": {"fail-fast": False, "matrix": {"lock": ["unarmed"]}}}) == [
        "each lock needs separate store and document servers"]
    assert armed_run_problems({**job, "strategy": {"matrix": matrix}}) == ["one run's failure ends the other"]
    assert armed_run_problems({**job, "continue-on-error": True}) == ["a failure is let through"]
    assert armed_run_problems(_changed(plain, **{"continue-on-error": True})) == ["a failure is let through"]


# ── the required check over the two runs ─────────────────────────────────

_GATE_READS = {
    "WANTED": "${{ fromJSON(needs.plan.outputs.selection || '{}').jobs.postgres }}",
    "PLAN": "${{ needs.plan.result }}",
    "RESULT": "${{ needs.postgres.result }}",
}


def _ci_jobs() -> dict:
    import yaml

    return yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]


def gate_problems(jobs: dict) -> list[str]:
    """Why ``Tests (Postgres backend)`` could pass without both runs."""
    holders = [key for key, job in jobs.items() if job.get("name") == "Tests (Postgres backend)"]
    if holders != ["postgres-passed"]:
        return [f"the required name is reported by {holders}"]
    job = jobs["postgres-passed"]
    steps = job.get("steps") or []
    problems = []
    if job.get("needs") != ["plan", "postgres"]:
        problems.append("it does not wait for the plan and both runs")
    if job.get("if") != "always()":
        problems.append("it is skipped when a run fails: a skipped check can count as passed")
    if job.get("continue-on-error") or len(steps) != 1 or any(s.get("if") or s.get("continue-on-error") for s in steps):
        problems.append("its gate can be passed over")
    env = (steps[0].get("env") if steps else None) or {}
    if {name: env.get(name) for name in _GATE_READS} != _GATE_READS:
        problems.append("it does not read the plan and the runs")
    return problems


def test_the_required_postgres_check_reads_the_plan_and_both_runs():
    assert gate_problems(_ci_jobs()) == []


@pytest.mark.parametrize("change", [
    {"needs": ["plan"]}, {"needs": ["postgres"]}, {"if": "success()"}, {"if": None}, {"continue-on-error": True},
    {"name": "Postgres"}, {"steps": []},
    {"env": {"RESULT": "success"}}, {"env": {"WANTED": "false"}}, {"env": {"PLAN": "success"}},
])
def test_control_a_check_that_would_pass_anyway_is_found(change):
    jobs = _ci_jobs()
    job = jobs["postgres-passed"]
    if "env" in change:
        job["steps"][0]["env"].update(change["env"])
    else:
        job.update(change)
    assert gate_problems(jobs) != []


#: The plan's result, whether it wants Postgres, the two runs' result, and
#: whether the check passes.
_GATE_CASES = [
    ("success", "true", "success", True),
    ("success", "false", "skipped", True),  # the one skip allowed: the plan's own
    ("success", "true", "failure", False),
    ("success", "true", "cancelled", False),
    ("success", "true", "skipped", False),
    ("success", "true", "", False),
    ("success", "", "skipped", False),  # a plan that says nothing is not a "no"
    ("success", "false", "failure", False),
    ("success", "false", "cancelled", False),
    ("failure", "false", "skipped", False),
    ("cancelled", "false", "skipped", False),
    ("skipped", "", "skipped", False),
    ("failure", "true", "success", False),
]


def _gate_outcomes(script: str) -> list[bool]:
    bash = find_bash()
    if bash is None:
        pytest.skip("no bash on this machine (CI has one)")
    return [subprocess.run([bash, "-e", "-c", script], capture_output=True, timeout=60,
                           env={"PLAN": plan, "WANTED": wanted, "RESULT": result, "RESULTS": f"{plan} {result}",
                                "PATH": "/usr/bin:/bin"}).returncode == 0
            for plan, wanted, result, _ in _GATE_CASES]


def test_the_postgres_gate_passes_only_for_both_runs_or_the_plans_own_skip():
    script = _ci_jobs()["postgres-passed"]["steps"][0]["run"]
    expected = [passes for *_, passes in _GATE_CASES]
    assert _gate_outcomes(script) == expected
    # Controls: a gate that takes any skip, and one that forgets the plan.
    any_skip = 'case "$RESULT" in success|skipped) ;; *) exit 1 ;; esac'
    no_plan = script.replace('[ "$PLAN" = "success" ] || exit 1', "")
    assert no_plan != script
    assert _gate_outcomes(any_skip) != expected
    assert _gate_outcomes(no_plan) != expected


def test_the_armed_self_check_cannot_skip():
    """Delta review N4: every test of tests/test_pg_armed_is_armed.py is one
    the Postgres job exists for, so a skip fails the job (MUST_RUN); the
    tests are read from the file, so a new one cannot be left out."""
    source = (REPO / "tests" / "test_pg_armed_is_armed.py").read_text(encoding="utf-8")
    tests = [n.name for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")]
    named = set(_suite().MUST_RUN["postgres"])
    assert len(tests) >= 5
    assert [t for t in tests if f"tests/test_pg_armed_is_armed.py::{t}" not in named] == []


def test_the_marker_is_registered():
    import tomllib

    markers = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))[
        "tool"]["pytest"]["ini_options"]["markers"]
    assert any(m.startswith("postgres:") for m in markers)


def test_the_marked_suite_is_not_empty_and_keeps_its_anchors():
    files = {p.name for p in _suite().marked_files()}
    assert len(files) >= 20
    for anchor in ("test_pg_backup.py", "test_pg_nul_safe.py", "test_session_spool.py",
                   "test_atomic_update_does_not_deadlock.py", "test_diagnostics_are_read_only.py"):
        assert anchor in files, f"{anchor} lost its postgres marker"


def _job(ci_text: str, name: str) -> str:
    rest = ci_text.split(f"\n  {name}:\n", 1)[1]
    return re.split(r"\n  [a-z0-9][a-z0-9_-]*:\n", rest, maxsplit=1)[0]


def test_a_second_job_runs_the_pgvector_tests():
    """The owner's decision 5: a second service and job, beside the plain
    postgres:18 live runs."""
    ci = CI.read_text(encoding="utf-8")
    plain, vector = _job(ci, "postgres"), _job(ci, "pgvector")
    assert re.search(r"image: mirror\.gcr\.io/library/postgres:18\s", plain) and "pgvector" not in plain.split("steps:")[0]
    assert re.search(r"image: mirror\.gcr\.io/pgvector/pgvector:[\w.-]+@sha256:[0-9a-f]{64}\n", vector), "pin it by digest"
    # -rP: the benchmark's measurement (both search modes) is printed in the log.
    assert "run: python scripts/postgres_suite.py --marker pgvector -rP" in vector
    assert 'KAZMA_TEST_ALLOW_REAL_DB: "1"' in vector
    # numpy: without it the recorded-vector benchmarks skipped (R11).
    for job in (plain, vector):
        assert "groups: ci-light" in job


def test_the_pgvector_marker_is_registered_and_used():
    import tomllib

    markers = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))[
        "tool"]["pytest"]["ini_options"]["markers"]
    assert any(m.startswith("pgvector:") for m in markers)
    assert {p.name for p in _suite().marked_files(marker="pgvector")} >= {
        "test_memory_benchmark_pg.py", "test_vector_store_probe.py"}


def _markers_of(path: Path, name: str) -> set[str]:
    """The pytest marks on test *name* in *path*: its decorators and the
    module's ``pytestmark``."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    marks: set[str] = set()

    def collect(node: ast.AST) -> None:
        for sub in ast.walk(node):
            if (isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Attribute)
                    and sub.value.attr == "mark"):
                marks.add(sub.attr)

    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "pytestmark" for t in node.targets):
            collect(node.value)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            for deco in node.decorator_list:
                collect(deco)
            return marks
    raise AssertionError(f"{path.name} defines no {name}")


def test_every_named_test_exists_and_carries_its_jobs_marker():
    for marker, named in _suite().MUST_RUN.items():
        assert named, marker
        for node in named:
            rel, name = node.split("::")
            path = REPO / rel
            assert path.is_file(), node
            assert marker in _markers_of(path, name), f"{node} is named by the {marker} job but not marked"


def _junit(*cases: str) -> str:
    return f'<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite>{"".join(cases)}</testsuite></testsuites>'


def test_a_named_test_that_skips_fails_the_job():
    named = ("tests/test_memory_benchmark_pg.py::test_the_benchmark_on_postgres_primary",)
    problems = _suite().named_problems
    ran = '<testcase classname="tests.test_memory_benchmark_pg" name="test_the_benchmark_on_postgres_primary"/>'
    skipped = ('<testcase classname="tests.test_memory_benchmark_pg" name="test_the_benchmark_on_postgres_primary">'
               '<skipped message="pgvector is not available on this database"/></testcase>')
    failed = ('<testcase classname="tests.test_memory_benchmark_pg" name="test_the_benchmark_on_postgres_primary">'
              '<failure message="x"/></testcase>')
    assert problems(_junit(ran), named) == []
    assert "skipped (pgvector is not available" in problems(_junit(skipped), named)[0]
    assert problems(_junit(failed), named)[0].endswith("failed")
    assert "did not run" in problems(_junit(), named)[0]
    # A parametrized test passes only when every case does.
    param = ('<testcase classname="tests.test_memory_benchmark_pg" name="test_the_benchmark_on_postgres_primary[a]"/>'
             '<testcase classname="tests.test_memory_benchmark_pg" name="test_the_benchmark_on_postgres_primary[b]">'
             '<skipped message="b"/></testcase>')
    assert "skipped" in problems(_junit(param), named)[0]


def test_pytest_alone_calls_a_skip_green(tmp_path):
    """Negative control: the job's old pass condition, pytest's exit code, is
    0 when the only test it exists for skips; the named check is not."""
    import subprocess

    # Anchor JUnit names to this tiny suite even under a parent checkout.
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (tmp_path / "test_planted.py").write_text(
        "import pytest\n\ndef test_needs_pgvector():\n    pytest.skip('no pgvector here')\n", encoding="utf-8")
    report = tmp_path / "junit.xml"
    code = subprocess.call([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                            f"--junitxml={report}", "test_planted.py"], cwd=str(tmp_path),
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    assert code == 0
    problems = _suite().named_problems(report.read_text(encoding="utf-8"),
                                       ("test_planted.py::test_needs_pgvector",))
    assert problems and "skipped (no pgvector here)" in problems[0]


def test_the_marker_detector_sees_both_spellings():
    detect = _suite().carries_marker
    assert detect("import pytest\npytestmark = pytest.mark.postgres\n")
    assert detect("import pytest\n@pytest.mark.postgres\ndef test_x():\n    pass\n")
    assert detect("import pytest\npytestmark = [pytest.mark.slow, pytest.mark.postgres]\n")
    assert not detect("import pytest\n# pytest.mark.postgres in a comment\n")
    assert not detect("import pytest\npytestmark = pytest.mark.slow\n")


# ── 2. no test loads a real .env ──────────────────────────────────────────

_ROOTISH = {"REPO", "ROOT", "REPO_ROOT", "PROJECT_ROOT", "_REPO", "_ROOT", "_REPO_ROOT", "BASE_DIR"}
#: The loader's own tests plant .env files in tmp dirs and call it on purpose.
_LOADER_TESTS = {"tests/conftest.py", "tests/test_env_loading.py"}


def _real_env_reads(sources: dict[str, str]) -> list[str]:
    hits: list[str] = []
    for rel, text in sources.items():
        if rel in _LOADER_TESTS:
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div)
                and isinstance(node.right, ast.Constant) and node.right.value == ".env"
            ):
                left = ast.unparse(node.left)
                if ("Path.cwd()" in left or "getcwd()" in left or "__file__" in left
                        or (isinstance(node.left, ast.Name) and node.left.id in _ROOTISH)
                        or any(isinstance(c, ast.Constant) and isinstance(c.value, str)
                               and (c.value[1:3] == ":/" or c.value[1:3] == ":\\" or c.value.startswith("/home/"))
                               for c in ast.walk(node.left))):
                    hits.append(f"{rel}:{node.lineno} {ast.unparse(node)}")
            if isinstance(node, ast.Call):
                fn = node.func
                name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
                if name in ("load_dotenv", "dotenv_values"):
                    hits.append(f"{rel}:{node.lineno} {name}(...)")
    return sorted(hits)


def _test_sources() -> dict[str, str]:
    out: dict[str, str] = {}
    for root in [REPO / "tests", *sorted(REPO.glob("kazma-*/*tests"))]:
        for p in root.rglob("*.py"):
            if "__pycache__" in p.parts:
                continue
            out[p.relative_to(REPO).as_posix()] = p.read_text(encoding="utf-8", errors="replace")
    return out


def test_no_test_loads_a_real_env_file():
    hits = _real_env_reads(_test_sources())
    assert not hits, (
        "A test reads a real .env (the checkout's, or an install's). Tests get their\n"
        "database from the ENVIRONMENT -- the CI job, or a deliberate run against a\n"
        "throwaway container -- never from a file that may name a live one:\n  "
        + "\n  ".join(hits)
    )


def test_the_env_gate_sees_each_shape():
    planted = {
        "t.py": textwrap.dedent(
            '''
            import os
            from pathlib import Path
            from dotenv import load_dotenv
            def a():
                return (Path.cwd() / ".env").read_text()
            def b():
                load_dotenv(dotenv_path="x", override=True)
            def c():
                return Path("C:/Users/someone/kazma") / ".env"
            def fine(tmp_path):
                (tmp_path / ".env").write_text("K=V")
            '''
        )
    }
    assert _real_env_reads(planted) == [
        "t.py:10 Path('C:/Users/someone/kazma') / '.env'",
        "t.py:6 Path.cwd() / '.env'",
        "t.py:8 load_dotenv(...)",
    ]


# ── 3. a test reaches psycopg only through importorskip ───────────────────


_IMPORT_ERRORS = frozenset({"ImportError", "ModuleNotFoundError"})


def _catches_import_error(handler: ast.ExceptHandler) -> bool:
    kinds = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return any(isinstance(k, ast.Name) and k.id in _IMPORT_ERRORS for k in kinds)


def _guarded_nodes(tree: ast.AST) -> set[int]:
    """The nodes inside a ``try`` whose handler catches ImportError."""
    inside: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Try) and any(_catches_import_error(h) for h in node.handlers):
            for statement in node.body:
                inside.update(id(n) for n in ast.walk(statement))
    return inside


def _skips_by_mark(tree: ast.Module) -> bool:
    """A top-level ``pytestmark`` holding a ``skipif``: the module is collected and skipped."""
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "pytestmark"
                                                for t in node.targets):
            return any(isinstance(n, ast.Attribute) and n.attr == "skipif" for n in ast.walk(node.value))
    return False


def _bare_psycopg_imports(sources: dict[str, str]) -> list[str]:
    """``import psycopg`` in a test: the main Tests job installs ``.[test]``,
    which does not include psycopg, so the test errors there instead of
    skipping (CI 2026-09-25, two restore-rehearsal tests).

    An import inside ``try: ... except ImportError`` is not bare when the
    module also skips itself by a ``pytestmark`` ``skipif``: that is how a
    module is collected everywhere and skipped where psycopg is missing
    (tests/test_postgres_tests_always_collected.py, 2026-11-27). Without the
    mark its tests would fail on the missing module instead of skipping."""
    hits: list[str] = []
    for rel, text in sources.items():
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        guarded = _guarded_nodes(tree) if _skips_by_mark(tree) else set()
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            if any(n == "psycopg" or n.startswith("psycopg.") for n in names) and id(node) not in guarded:
                hits.append(f"{rel}:{node.lineno}")
    return sorted(hits)


def test_tests_import_psycopg_only_through_importorskip():
    hits = _bare_psycopg_imports(_test_sources())
    assert not hits, (
        "A test imports psycopg directly. The main Tests job does not install it,\n"
        "so the test ERRORS there; use `psycopg = pytest.importorskip(\"psycopg\")` in a\n"
        "test or fixture, or at module level `try: import psycopg` / `except ImportError:\n"
        "psycopg = None` with `pytestmark = [pytest.mark.postgres, pytest.mark.skipif(psycopg\n"
        "is None, ...)]` (never a module-level importorskip: see\n"
        "test_postgres_tests_always_collected.py):\n  "
        + "\n  ".join(hits)
    )


def test_the_psycopg_gate_sees_both_import_forms():
    planted = {
        "t.py": textwrap.dedent(
            '''
            import pytest
            def a():
                import psycopg
            def b():
                from psycopg import sql
            def fine():
                psycopg = pytest.importorskip("psycopg")
            '''
        )
    }
    assert _bare_psycopg_imports(planted) == ["t.py:4", "t.py:6"]


def test_a_guarded_import_passes_only_with_a_skip_mark():
    guarded = textwrap.dedent(
        '''
        import pytest
        try:
            import psycopg
        except ImportError:
            psycopg = None
        '''
    )
    marked = guarded + 'pytestmark = [pytest.mark.postgres, pytest.mark.skipif(psycopg is None, reason="x")]\n'
    assert _bare_psycopg_imports({"t.py": marked}) == []
    # Controls: no skip mark, so its tests fail on None; a handler that is not ImportError.
    assert _bare_psycopg_imports({"t.py": guarded}) == ["t.py:4"]
    other = marked.replace("except ImportError:", "except ValueError:")
    assert _bare_psycopg_imports({"t.py": other}) == ["t.py:4"]


def test_a_job_runs_the_second_lock_on_pgvector():
    """Spaces S4-01 step 6, the sixth review: the second lock's arming and
    rules tests on a Postgres that has pgvector, without and with the lock
    armed, on the pgvector job's own pinned image; its pgvector case may
    not skip there."""
    ci = CI.read_text(encoding="utf-8")
    job, vector = _job(ci, "second-lock-pgvector"), _job(ci, "pgvector")
    image = re.search(r"image: (mirror\.gcr\.io/pgvector/pgvector:[\w.-]+@sha256:[0-9a-f]{64})\n", job)
    assert image and image.group(1) in vector, "the pgvector job's image, pinned by digest"
    assert job.count("run: python scripts/postgres_suite.py --set second_lock") == 2
    assert "KAZMA_TEST_SECOND_LOCK: armed" in job and 'KAZMA_TEST_ALLOW_REAL_DB: "1"' in job
    suite = _suite()
    for node in suite.SET_MUST_RUN["second_lock"]:
        rel, name = node.split("::")
        assert rel in suite.SETS["second_lock"] and "pgvector" in _markers_of(REPO / rel, name), node


# ── the split: a long file shared by several processes ────────────────────


def test_a_split_file_is_marked_and_holds_no_named_test():
    suite = _suite()
    marked = {f.relative_to(REPO).as_posix() for f in suite.marked_files()}
    named = {node.split("::")[0] for node in suite.MUST_RUN["postgres"]}
    assert suite.SPLIT and set(suite.SPLIT) <= marked
    # The run after the split asks for this marker by name.
    others = {f.relative_to(REPO).as_posix() for m in suite.MARKERS if m != suite.MARKER
              for f in suite.marked_files(marker=m)}
    assert not set(suite.SPLIT) & others
    # The named tests are read from the main process's report only.
    assert not set(suite.SPLIT) & named
    assert all(of > 1 for of in suite.SPLIT.values())


def test_processes_beside_each_other_share_no_pytest_cache(monkeypatch):
    """The main process and the parts run on one checkout at once; a run the
    caller narrowed is one process and keeps its cache (``--lf``)."""
    suite = _suite()
    names = ["tests/test_main.py", next(iter(suite.SPLIT))]
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    monkeypatch.setattr(suite, "marked_files", lambda marker: [suite.ROOT / n for n in names])
    monkeypatch.setattr(suite, "run_split", lambda *_: (0, []))
    monkeypatch.setattr(suite, "prepare_armed_workers", lambda: True)
    ran: list[str] = []
    monkeypatch.setattr(suite.subprocess, "call", lambda cmd, cwd: ran.append(" ".join(cmd)) or 0)
    suite.main([])
    suite.main(["--lf"])
    assert ["-p no:cacheprovider" in cmd for cmd in ran] == [True, False], ran


def test_control_a_split_that_loses_or_repeats_a_test_is_found():
    suite = _suite()
    whole = ["a", "b", "c"]
    good = [{"all": whole, "mine": ["a", "c"], "executed": ["a", "c"]},
            {"all": whole, "mine": ["b"], "executed": ["b"]}]
    assert suite.split_problems("f", good, whole) == []
    lost = [{"all": whole, "mine": ["a"], "executed": ["a"]}, good[1]]
    twice = [good[0], {"all": whole, "mine": ["b", "c"], "executed": ["b", "c"]}]
    differ = [good[0], {"all": ["a", "b"], "mine": ["b"]}]
    empty = [{"all": [], "mine": []}] * 2
    for records in (lost, twice, differ, empty, [good[0], None]):
        assert suite.split_problems("f", records, whole), records


def test_weighted_assignment_is_deterministic_complete_and_balances_slow_cases():
    suite = _suite()
    names = ["heavy", "light", "other", "tiny"]
    parts = suite.partition(names, 2, {"heavy": 90, "other": 85, "light": 5, "tiny": 1})
    assert parts == [["heavy", "tiny"], ["other", "light"]]
    assert parts == suite.partition(names[::-1], 2, {"heavy": 90, "other": 85, "light": 5, "tiny": 1})


def test_the_two_lanes_run_every_part_once_and_no_part_is_empty():
    suite = _suite()
    lanes = [suite.lane_parts(suite.SPLIT, lane) for lane in ("documents", "stores")]
    whole = {name: suite.LANE_SPLIT[name][0] for name in suite.SPLIT}
    assert all(lanes) and sorted(lanes[0] + lanes[1]) == sorted(suite.lane_parts(whole, ""))
    for name, tests in suite.load_inventory().items():
        for of in (suite.SPLIT[name], whole[name]):
            parts = suite.deal(tests, of)
            assert all(parts) and sorted(test for part in parts for test in part) == sorted(tests)
            assert suite.deal(tests[::-1], of) == parts
        # A weight for a cell that is gone balances nothing.
        assert set(suite.CELL_SECONDS) <= {test.rpartition("[")[2].removesuffix("]") for test in tests}


def _arms_itself(source: str) -> set[str]:
    """The tests of *source* that arm the second lock whatever the run does,
    and so make the server's space role."""
    return {node.name for node in ast.parse(source).body if isinstance(node, ast.FunctionDef)
            and any(isinstance(call, ast.Call) and getattr(call.func, "attr", "") == "setenv"
                    and getattr(call.args[0], "value", "") == "KAZMA_TEST_SECOND_LOCK" for call in ast.walk(node))}


def test_a_test_that_makes_the_servers_role_stays_off_the_store_tests_server():
    suite = _suite()
    seen = set()
    for name, (of, stores) in suite.LANE_SPLIT.items():
        seen |= (makes := _arms_itself((REPO / name).read_text(encoding="utf-8")))
        parts = suite.deal(suite.load_inventory()[name], of)
        beside = {test.partition("::")[2].partition("[")[0] for i in stores for test in parts[i]}
        assert not beside & makes, "choose another part in LANE_SPLIT"
    assert "test_a_connection_the_pool_adds_is_no_step_of_an_operation" in seen, "the reading went blind"


def test_a_part_of_another_deal_is_found():
    """Each lane sees its own parts only: they must be the ones dealt to it."""
    suite = _suite()
    whole = ["a", "b", "c"]
    part = {"all": whole, "mine": ["b"], "executed": ["b"]}
    assert suite.split_problems("f", [part], whole, [["b"]]) == []
    for dealt in ([["a"]], [["b", "c"]], [[]]):
        assert "dealt to it" in suite.split_problems("f", [part], whole, dealt)[0], dealt
    # With no other lane, one part is not the whole.
    assert "exactly once" in suite.split_problems("f", [part], whole)[0]


def test_missing_execution_is_not_covered_by_collection():
    suite = _suite()
    good = {"all": ["a", "b"], "mine": ["a", "b"], "executed": ["a", "b"]}
    assert not suite.split_problems("f", [good], ["a", "b"])
    for executed in ([], ["a"], ["a", "a"], ["a", "b", "b"]):
        assert suite.split_problems("f", [{**good, "executed": executed}], ["a", "b"])


def test_the_committed_inventory_is_what_the_split_files_hold():
    """Found here, on the pull request that drops or adds a test, and not
    only when the database lane has run."""
    suite = _suite()
    inventory = suite.load_inventory()
    assert set(inventory) == set(suite.SPLIT)
    problems = [p for name in suite.SPLIT for p in suite.inventory_problems(name, suite.collected(name), inventory[name])]
    assert not problems, "\n".join(problems)


def test_control_a_test_that_every_part_lost_is_found():
    """The parts agree with each other, each test ran once, and one is gone."""
    suite = _suite()
    whole = ["f::a", "f::b"]
    parts = [{"all": whole, "mine": [n], "executed": [n]} for n in whole]
    assert suite.split_problems("f", parts, whole) == []
    [lost] = suite.split_problems("f", parts, [*whole, "f::c[x]"])
    assert "1 test(s) of its inventory were not collected" in lost and "f::c[x]" in lost
    [new] = suite.split_problems("f", parts, whole[:1])
    assert "not in its inventory: f::b" in new
    for line in (lost, new):
        assert "python scripts/postgres_suite.py --update-inventory" in line
    for none in (None, []):
        assert "no inventory" in suite.split_problems("f", parts, none)[0]


def test_ci_lanes_are_disjoint_and_exhaustive_and_cannot_be_filtered(monkeypatch, tmp_path):
    suite = _suite()
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    monkeypatch.delenv("KAZMA_TEST_SECOND_LOCK", raising=False)
    names = ["tests/test_main.py", "tests/test_long.py", "tests/test_roles.py"]
    monkeypatch.setattr(suite, "marked_files", lambda marker: [suite.ROOT / n for n in names])
    monkeypatch.setattr(suite, "SPLIT", {names[1]: 3})
    monkeypatch.setattr(suite, "LANE_SPLIT", {names[1]: (3, ())})  # no part of it beside the store tests
    monkeypatch.setattr(suite, "AFTER_SPLIT", (names[2],))
    monkeypatch.setitem(suite.MUST_RUN, "postgres", ())
    ran = []

    def run(cmd, cwd):
        ran.extend(n for n in cmd if n in names)
        for arg in cmd:
            if arg.startswith("--junitxml="):
                Path(arg.split("=", 1)[1]).write_text("<testsuites/>")
        return 0

    monkeypatch.setattr(suite.subprocess, "call", run)
    monkeypatch.setattr(suite, "run_split", lambda files, *_: (ran.extend(files) or 0, []))
    assert suite.main(["--lane", "stores"]) == 0
    assert ran == [names[0], names[2]]
    assert suite.main(["--lane", "documents"]) == 0
    assert sorted(ran) == sorted(names)
    with pytest.raises(SystemExit):
        suite.main(["--lane", "documents", "-k", "nothing"])
    monkeypatch.setattr(suite, "run_split", lambda *_: (0, ["a missing case"]))
    assert suite.main(["--lane", "documents"]) != 0
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k restart")
    for lane in ("documents", "stores"):
        with pytest.raises(SystemExit):
            suite.main(["--lane", lane])


def test_armed_role_precedes_workers_and_a_refusal_starts_none(monkeypatch):
    from types import SimpleNamespace

    from kazma_core.db import row_security

    suite = _suite()
    env = {"KAZMA_TEST_SECOND_LOCK": "armed", "KAZMA_DATABASE_URL": "test-only"}
    monkeypatch.setattr(suite, "os", SimpleNamespace(environ=env))
    files = [suite.ROOT / n for n in (*suite.SPLIT, "tests/test_store.py")]
    monkeypatch.setattr(suite, "marked_files", lambda marker: files)
    events = []
    result = SimpleNamespace(complete=False)

    def apply(url, **kwargs):
        assert url == "test-only"
        assert kwargs == {"tables": [], "vector_table": "", "mark": False}
        events.append("role")
        return result

    monkeypatch.setattr(row_security, "apply", apply)
    monkeypatch.setattr(suite, "run_split", lambda *_: (events.append("workers") or 0, []))
    args = ["--lane", "documents"]
    assert suite.main(args) != 0 and events == []
    env["KAZMA_TEST_ALLOW_REAL_DB"] = "1"
    assert suite.main(args) != 0 and events == ["role"]
    result.complete = True
    assert suite.main(args) == 0 and events == ["role", "role", "workers"]


def test_a_part_reads_the_role_from_the_server(monkeypatch):
    """What a part refuses on is the server's state, whoever ran before it."""
    from contextlib import nullcontext
    from types import SimpleNamespace

    from kazma_core.db import row_security

    suite = _suite()
    env = {"KAZMA_TEST_SECOND_LOCK": "armed", "KAZMA_DATABASE_URL": "test-only", "KAZMA_TEST_ALLOW_REAL_DB": "1"}
    monkeypatch.setattr(suite, "os", SimpleNamespace(environ=env))
    asked, findings = [], []
    conn = SimpleNamespace(cursor=lambda: nullcontext("cursor"))
    monkeypatch.setattr(row_security, "_owner_connect", lambda url: asked.append(url) or nullcontext(conn))
    monkeypatch.setattr(row_security, "_role_findings", lambda cur: findings)
    assert suite.armed_role_problem() == "" and asked == ["test-only"]
    findings.append(row_security.Finding("kazma_space", "the role does not exist"))
    assert "not prepared" in suite.armed_role_problem() and "the role does not exist" in suite.armed_role_problem()
    env["KAZMA_TEST_SECOND_LOCK"] = ""
    assert suite.armed_role_problem() == ""  # an unarmed part needs no role
    assert len(asked) == 3


@pytest.mark.parametrize("lock", ["armed", ""])
def test_an_armed_part_with_no_prepared_server_runs_nothing(lock, tmp_path, monkeypatch):
    """A real part: armed, it ends before its test; unarmed, the same part runs it."""
    suite = _suite()
    for name in ("KAZMA_DATABASE_URL", "PYTEST_ADDOPTS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("KAZMA_TEST_SECOND_LOCK", lock)
    (tmp_path / "pytest.ini").write_text("[pytest]\nmarkers = postgres\n", encoding="utf-8")
    file = tmp_path / "test_long.py"
    file.write_text("import pathlib\nimport pytest\n@pytest.mark.postgres\ndef test_it():\n"
                    "    (pathlib.Path(__file__).parent / 'ran').touch()\n", encoding="utf-8")
    code, record = suite._run_part(str(file), 0, 1, "postgres", tmp_path)
    log = (tmp_path / "test_long-1.log").read_text(encoding="utf-8")
    assert (tmp_path / "ran").exists() is (lock == "")
    if lock:
        assert code == 4 and record is None and "this part did not start" in log, log
        assert "a part collected nothing" in suite.split_problems("f", [record], ["x"])[0]
    else:
        assert code == 0 and record["executed"] == ["test_long.py::test_it"], log


@pytest.mark.parametrize("skip", [False, True])
def test_the_parts_run_every_marked_test_once_and_a_failure_fails(tmp_path, monkeypatch, skip):
    suite = _suite()
    monkeypatch.delenv("KAZMA_DATABASE_URL", raising=False)
    # Bound collection to this fixture. Other checkouts create and remove
    # their own test directories under the same Windows temp root.
    (tmp_path / "pytest.ini").write_text("[pytest]\nmarkers = postgres\n", encoding="utf-8")
    file = tmp_path / "test_long.py"
    file.write_text(
        "import pathlib\nimport pytest\nimport uuid\n"
        "@pytest.mark.postgres\n@pytest.mark.parametrize('n', range(7))\n"
        "def test_n(n):\n"
        # A file of its own for each run: on Windows, appends to one file by
        # three processes at once lose lines.
        "    (pathlib.Path(__file__).parent / f'ran-{n}-{uuid.uuid4().hex}').touch()\n"
        + ("    if n == 5: pytest.skip('missing case')\n" if skip else "    assert n != 5\n") +
        "def test_unmarked():\n    raise AssertionError('not chosen by the marker')\n", encoding="utf-8")
    ids = [f"test_long.py::test_n[{n}]" for n in range(7)]
    monkeypatch.setattr(suite, "load_inventory", lambda: {str(file): ids})
    code, problems = suite.run_split({str(file): 3}, "postgres", tmp_path)
    # Made by one part while another lists the folder, it ended that one.
    assert not (tmp_path / ".pytest_cache").exists()
    if skip:
        assert code == 0 and len(problems) == 1 and "skipped" in problems[0]
    else:
        assert code == 1 and problems == []
    assert sorted(path.name.split("-")[1] for path in tmp_path.glob("ran-*")) == [str(n) for n in range(7)]


def test_both_lanes_together_run_every_test_of_a_split_file_once(tmp_path, monkeypatch):
    """Real processes: the documents lane's two parts, then the stores lane's."""
    suite = _suite()
    monkeypatch.delenv("KAZMA_DATABASE_URL", raising=False)
    (tmp_path / "pytest.ini").write_text("[pytest]\nmarkers = postgres\n", encoding="utf-8")
    file = tmp_path / "test_long.py"
    file.write_text("import pathlib\nimport pytest\nimport uuid\n"
                    "@pytest.mark.postgres\n@pytest.mark.parametrize('n', range(7))\n"
                    "def test_n(n):\n"
                    "    (pathlib.Path(__file__).parent / f'ran-{n}-{uuid.uuid4().hex}').touch()\n", encoding="utf-8")
    ids = [f"test_long.py::test_n[{n}]" for n in range(7)]
    monkeypatch.setattr(suite, "load_inventory", lambda: {str(file): ids})
    monkeypatch.setattr(suite, "LANE_SPLIT", {str(file): (3, (1,))})

    def ran() -> list[str]:
        return sorted(path.name.split("-")[1] for path in tmp_path.glob("ran-*"))

    assert suite.run_split({str(file): 2}, "postgres", tmp_path, "documents") == (0, [])
    assert ran() == ["0", "2", "3", "5", "6"]
    assert suite.run_split({str(file): 2}, "postgres", tmp_path, "stores") == (0, [])
    assert ran() == [str(n) for n in range(7)]


def test_the_stores_lane_prepares_the_role_and_its_role_files_wait_for_its_part(monkeypatch):
    suite = _suite()
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    names = ["tests/test_main.py", "tests/test_long.py", "tests/test_roles.py"]
    monkeypatch.setattr(suite, "marked_files", lambda marker: [suite.ROOT / n for n in names])
    monkeypatch.setattr(suite, "SPLIT", {names[1]: 3})
    monkeypatch.setattr(suite, "LANE_SPLIT", {names[1]: (4, (0,))})
    monkeypatch.setattr(suite, "AFTER_SPLIT", (names[2],))
    monkeypatch.setitem(suite.MUST_RUN, "postgres", ())
    main_ran, order = threading.Event(), []
    monkeypatch.setattr(suite, "prepare_armed_workers", lambda: order.append("role") or len(order) > 1)

    def split(files, marker, tmp, lane):
        assert main_ran.wait(30)  # the part outlasts the lane's own tests
        order.append((lane, *files))
        return 0, ["a missing case"]

    def call(cmd, cwd):
        order.append(next(n for n in names if n in cmd))
        if report := next((part.split("=", 1)[1] for part in cmd if part.startswith("--junitxml=")), ""):
            Path(report).write_text("<testsuites/>", encoding="utf-8")
            main_ran.set()
        return 0

    monkeypatch.setattr(suite, "run_split", split)
    monkeypatch.setattr(suite.subprocess, "call", call)
    assert suite.main(["--lane", "stores"]) == 1 and order == ["role"]  # the role could not be made
    assert suite.main(["--lane", "stores"]) == 1  # what the part missed fails the lane
    assert order == ["role", "role", names[0], ("stores", names[1]), names[2]]


def test_the_parts_run_the_postgres_programs_and_not_the_script_that_looks_for_them(tmp_path, monkeypatch):
    suite = _suite()
    monkeypatch.setattr(suite, "PROGRAMS", tmp_path / "versions")
    for version, tools in (("9", 2), ("18", 2), ("19", 1)):  # 19: a server without its pg_dump
        folder = tmp_path / "versions" / version / "bin"
        folder.mkdir(parents=True)
        for tool in ("pg_restore", "pg_dump")[:tools]:
            (folder / tool).touch()
    script = tmp_path / "pg_wrapper"
    monkeypatch.setattr(suite.shutil, "which", lambda tool, path: path and str(script))
    assert suite.programs_first("/usr/bin").split(suite.os.pathsep) == [str(tmp_path / "versions" / "18" / "bin"), "/usr/bin"]
    script = tmp_path / "pg_restore"  # the program itself, as elsewhere
    assert suite.programs_first("/usr/bin") == "/usr/bin"
    assert suite.programs_first("") == ""


# ── the server's roles: changed only when no split process runs ───────────

_CHANGES_A_SHARED_ROLE = re.compile(r"\b(?:DROP|ALTER) ROLE (?:IF EXISTS )?(?:kazma_app|kazma_space|\{ROLE\})(?![a-z_])")


def _changes_a_shared_role(source: str) -> bool:
    return bool(_CHANGES_A_SHARED_ROLE.search(source))


def test_every_file_that_changes_the_servers_roles_runs_after_the_split():
    suite = _suite()
    changing = {f.relative_to(REPO).as_posix() for f in suite.marked_files()
                if _changes_a_shared_role(f.read_text(encoding="utf-8"))}
    assert changing == set(suite.AFTER_SPLIT)
    named = {node.split("::")[0] for node in suite.MUST_RUN["postgres"]}
    # The named tests are read from the main process's report only.
    assert not set(suite.AFTER_SPLIT) & (named | set(suite.SPLIT))


def test_control_a_change_of_a_shared_role_is_seen():
    for line in ('"DROP ROLE IF EXISTS kazma_space"', '"ALTER ROLE kazma_app NOCREATEDB"',
                 'f"DROP ROLE IF EXISTS {ROLE}"', '"ALTER ROLE kazma_space RENAME TO kazma_space_away"'):
        assert _changes_a_shared_role(line), line
    for line in ('"DROP OWNED BY kazma_space"', '"DROP ROLE kazma_reassign_probe"', '"DROP ROLE kazma_app_other"'):
        assert not _changes_a_shared_role(line), line


@pytest.mark.parametrize("failing", ["", "main", "split", "after"])
def test_the_role_files_run_once_the_split_has_ended_and_every_failure_fails(failing, monkeypatch, tmp_path):
    suite = _suite()
    names = ["tests/test_main.py", "tests/test_long.py", "tests/test_roles.py"]
    monkeypatch.setattr(suite, "marked_files", lambda marker: [suite.ROOT / n for n in names])
    monkeypatch.setattr(suite, "SPLIT", {names[1]: 3})
    monkeypatch.setattr(suite, "AFTER_SPLIT", (names[2],))
    monkeypatch.setitem(suite.MUST_RUN, "postgres", ())
    main_ran, order = threading.Event(), []

    def split(files, marker, tmp, lane):
        assert main_ran.wait(30)  # the split outlasts the main process
        order.append(sorted(files))
        return int(failing == "split"), []

    def call(cmd, cwd):
        ran = [part for part in cmd if part in names]
        order.append(ran)
        report = next((part.split("=", 1)[1] for part in cmd if part.startswith("--junitxml=")), "")
        if report:
            Path(report).write_text("<testsuites/>", encoding="utf-8")
            main_ran.set()
        return int(failing == ("main" if ran == [names[0]] else "after"))

    monkeypatch.setattr(suite, "run_split", split)
    monkeypatch.setattr(suite.subprocess, "call", call)
    assert suite.main([]) == int(bool(failing))
    assert order == [[names[0]], [names[1]], [names[2]]]
    # A run the caller narrowed is one process, with every file.
    order.clear()
    suite.main(["-k", "x"])
    assert [names[0], names[1], names[2]] in [sorted(o, key=names.index) for o in order]
