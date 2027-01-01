#!/usr/bin/env python3
"""Run the tests a CI Postgres job claims -- and fail when one it names skips.

Usage (repo root, with KAZMA_DB_BACKEND=postgres, KAZMA_DATABASE_URL and
KAZMA_TEST_ALLOW_REAL_DB=1 set):
    python scripts/postgres_suite.py                     # the Postgres job
    python scripts/postgres_suite.py --marker pgvector   # the pgvector job
    python scripts/postgres_suite.py --list              # the files it would run
    python scripts/postgres_suite.py --update-inventory  # the split files' tests, after a change of them

Two jobs, one marker each:

* ``postgres`` -- verified against a real Postgres; the "Tests (Postgres
  backend)" job runs these on a plain ``postgres:18``, the server live runs.
* ``pgvector`` -- needs the pgvector extension; the "Tests (pgvector)" job
  runs these on a Postgres that ships it (benchmark audit R7, the owner's
  decision 5). A test may carry both: it then runs in both jobs (a probe that
  says "no pgvector here" on one and round-trips a vector on the other).

The job used to run a list of file names kept in ci.yml, far from the tests,
with each addition justified in a comment there. The marker puts the claim
where it belongs: a test that has been verified against a real Postgres says
so itself (``pytestmark = pytest.mark.postgres`` for a whole file, or the
decorator on one test), and this script finds it. Only files that carry the
marker are handed to pytest, so an unrelated module with an optional import
cannot fail the job at collection.

**A named test that skips fails the job** (:data:`MUST_RUN`, benchmark audit
R7 and R11). A test that skips is green, so a test that skipped on every run
-- the pgvector benchmark on a server without pgvector, the Postgres-primary
benchmark in a job without numpy -- proved nothing while the docs quoted it.
Each job names the tests it exists for; one of them skipping, failing or not
running at all fails the job, saying which and why.

The bar for adding the marker is unchanged: run the test against a real,
throwaway Postgres first (docker run --rm -p 127.0.0.1:55432:5432 postgres:18;
``pgvector/pgvector:pg18`` for the pgvector marker) and see it pass. A
SQLite-shaped assertion that cannot hold on Postgres is not a Postgres
failure, and a job that is red on day one gets ignored.

CI's plan step imports this file before anything is installed: at module
level, and in what ``scripts/prepush.py`` calls, only the standard library
(``tests/test_bare_interpreter_steps.py``). What needs pytest is the plugin
``scripts/postgres_suite_part.py``.
"""

from __future__ import annotations

import argparse
import ast
import concurrent.futures
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
MARKER = "postgres"
MARKERS = ("postgres", "pgvector")

#: The tests each job exists for: one that skips, fails or does not run fails
#: the job.
MUST_RUN: dict[str, tuple[str, ...]] = {
    "postgres": (
        # The Postgres-primary path held to local (AGENTS.md 15K quotes it).
        "tests/test_memory_pg_primary.py::test_the_benchmark_with_postgres_primary_is_within_the_stated_delta",
        # No pgvector on this server: nothing is created.
        "tests/test_vector_store_probe.py::test_a_real_postgres_is_used_only_if_it_can_hold_vectors",
        # The armed run checks it is armed: the planted reads of another
        # space's row and a statement with no space (S4-01 step 5 delta
        # review N4: without KAZMA_DB_BACKEND=postgres they skipped, and an
        # armed run that proved nothing about rows went green).
        "tests/test_pg_armed_is_armed.py::test_the_run_is_armed_exactly_when_it_says_so",
        "tests/test_pg_armed_is_armed.py::test_a_store_read_of_another_spaces_task",
        "tests/test_pg_armed_is_armed.py::test_a_raw_select_of_another_spaces_row",
        "tests/test_pg_armed_is_armed.py::test_a_statement_that_says_no_space",
        "tests/test_pg_armed_is_armed.py::test_the_tests_own_read_sees_the_row_either_way",
    ),
    "pgvector": (
        "tests/test_memory_benchmark_pg.py::test_the_benchmark_on_pgvector_exact_and_approximate",
        # pgvector here: a vector round-trips; a table of another size is refused.
        "tests/test_vector_store_probe.py::test_a_real_postgres_is_used_only_if_it_can_hold_vectors",
        "tests/test_vector_store_probe.py::test_a_real_table_of_another_size_is_refused_before_writing",
        # The second lock holds pgvector's table to Kazma's own shape (S4-01
        # step 6, the sixth review: never exercised before this job ran it).
        "tests/test_pg_second_lock_arming.py::test_pgvectors_table_holds_the_object_list",
        "tests/test_pg_second_lock_arming.py::test_a_vector_template_holding_more_than_pgvector_is_refused",
    ),
}

#: Whole files a job runs on a server of its kind, every test in them, and
#: the tests among them that may not skip (``--set``). ``second_lock``: the
#: second lock's arming and rules on a Postgres that has pgvector, so its
#: check reads an install with the extension and pgvector's table (the
#: plain job's server has neither).
SETS: dict[str, tuple[str, ...]] = {
    "second_lock": ("tests/test_pg_second_lock_arming.py", "tests/test_pg_row_security.py"),
}
SET_MUST_RUN: dict[str, tuple[str, ...]] = {
    "second_lock": ("tests/test_pg_second_lock_arming.py::test_pgvectors_table_holds_the_object_list",
                    "tests/test_pg_second_lock_arming.py::test_a_vector_template_holding_more_than_pgvector_is_refused"),
}


#: Files too long for one process, and how many share each, with a database
#: per process. The failure matrix took 36 of the unarmed run's 51 minutes and
#: 53 of the armed run's 72 (2026-12-21); a file belongs here only when its
#: tests hold no server-wide state.
SPLIT: dict[str, int] = {"tests/test_document_failure_matrix.py": 3}
#: How CI's two lanes share such a file: how many parts, and those the stores
#: lane runs beside its own tests. The documents lane runs the others on a
#: server of their own. CI's machines have four virtual cores: three parts at
#: once did 4.9 cells a second there and two did 3.9, so a fourth beside them
#: wins little, and the store tests are one process. The combined run keeps
#: the fewer parts above: its store tests already have all of them beside it.
LANE_SPLIT: dict[str, tuple[int, tuple[int, ...]]] = {"tests/test_document_failure_matrix.py": (4, (1,))}
#: Every test a split file must run, by node id, committed. The parts are
#: compared with it: they agree with each other about a test that none of
#: them collects any more (its marker gone, its parameters fewer).
INVENTORY = ROOT / "scripts" / "postgres_suite_inventory.json"
_UPDATE = "python scripts/postgres_suite.py --update-inventory"
#: One test of a split file: a matrix cell reached the suite's 300 s on
#: 2026-12-21 with nothing wrong, and here it shares the runner.
SPLIT_TIMEOUT = 900
#: Files that rename, change or drop the server's own roles (``kazma_app``,
#: ``kazma_space``). A role belongs to the whole server and the split files'
#: databases use it, so these run when those processes have ended. On
#: 2026-12-22 the remove file's drill could not drop the role beside them.
AFTER_SPLIT: tuple[str, ...] = (
    "tests/test_pg_app_role.py",
    "tests/test_pg_checkpoint_spaces.py",
    "tests/test_pg_row_security.py",
    "tests/test_pg_second_lock_arming.py",
    "tests/test_pg_second_lock_faults.py",
    "tests/test_pg_space_pool.py",
)
#: What tells a process which part it is (read by ``postgres_suite_part``).
PART_ENV = "KAZMA_PG_SUITE_PART"
#: For processes that run beside each other on one checkout. pytest makes its
#: cache folder under a passing name and renames it: another process listing
#: the folder at that moment ended with an internal error (2026-12-23).
NO_SHARED_CACHE = ("-p", "no:cacheprovider")

# Seconds of a cell, the median of both documents lanes of runs 53023220155,
# 53023980063, 53026600737, 53027973892, 53030799711 and 53032179437
# (2026-12-31), each lane scaled to the same sum: one machine takes twice
# another's time. The other tests take 6 s or less each. Every lane prints its
# parts' "call seconds" for the next time.
CELL_SECONDS = {
    "restore_replace-changes": 315, "restore_replace-streams": 284, "restore_replace-data": 281,
    "restore_empty-changes": 268, "restore-data": 261, "restore_empty-data": 258,
    "restore-changes": 251, "upgrade-data": 249, "restore-streams": 246, "backup-looks": 245,
    "restore_empty-streams": 241, "restore_replace-looks": 231, "restore_empty-looks": 211,
    "restore-looks": 181, "backup-changes": 146, "backup-streams": 111, "backup-data": 67,
    "upgrade-looks": 55, "upgrade-changes": 36, "settlement-data": 23, "gc-data": 22,
    "publication-data": 22, "retention-looks": 19, "gc-looks": 15,
}


def partition(names: list[str], count: int, weights: dict[str, int]) -> list[list[str]]:
    parts: list[list[str]] = [[] for _ in range(count)]
    totals = [0] * count
    for name in sorted(names, key=lambda n: (-weights.get(n, 12), n)):
        i = totals.index(min(totals))
        parts[i].append(name)
        totals[i] += weights.get(name, 12)
    return parts


def deal(names: list[str], of: int) -> list[list[str]]:
    """The tests of each of *of* parts: the same for the same names, in every
    process and in both lanes (``postgres_suite_part`` keeps the same)."""
    return partition(names, of, {n: CELL_SECONDS.get(n.rpartition("[")[2].removesuffix("]"), 12) for n in names})


def lane_parts(names: dict[str, int], lane: str) -> list[tuple[str, int, int]]:
    """``(file, part, of)`` of every part *lane* runs; with no lane, all."""
    if not lane:
        return [(name, i, of) for name, of in names.items() for i in range(of)]
    return [(name, i, of) for name, (of, stores) in ((n, LANE_SPLIT[n]) for n in names) for i in range(of)
            if (i in stores) == (lane == "stores")]


def load_inventory() -> dict[str, list[str]]:
    return json.loads(INVENTORY.read_text(encoding="utf-8"))


def collected(name: str, marker: str = MARKER) -> list[str]:
    """The tests of *name* that carry *marker*, as pytest collects them now
    (no database needed)."""
    # One more -q than wt_pytest's: one node id a line (pyproject's addopts say -v).
    done = subprocess.run([sys.executable, "-P", str(ROOT / "scripts" / "wt_pytest.py"), "--collect-only", "-q", "-m",
                           marker, name], cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=300)
    found = [line for line in done.stdout.splitlines() if line.startswith(f"{name}::")]
    if done.returncode or not found:
        raise RuntimeError(f"{name} could not be collected (exit {done.returncode}):\n{done.stdout}{done.stderr}")
    return sorted(found)


def update_inventory() -> int:
    INVENTORY.write_text(json.dumps({name: collected(name) for name in sorted(SPLIT)}, indent=1) + "\n",
                         encoding="utf-8", newline="\n")
    print(f"[postgres-suite] {INVENTORY.relative_to(ROOT).as_posix()} written: read its diff before committing it")
    return 0


def inventory_problems(name: str, tests: list[str], expected: list[str] | None) -> list[str]:
    """How the *tests* a split file collected differ from its committed inventory."""
    if not expected:
        return [f"{name}: no inventory of its tests is committed: run {_UPDATE}"]
    gone, new = sorted(set(expected) - set(tests)), sorted(set(tests) - set(expected))
    problems = [f"{name}: {len(gone)} test(s) of its inventory were not collected (unmarked? renamed? fewer "
                f"parameters?): {', '.join(gone)}"] if gone else []
    if new:
        problems.append(f"{name}: {len(new)} test(s) are not in its inventory: {', '.join(new)}")
    return [f"{line}. If that is meant, run {_UPDATE} and commit the file" for line in problems]


def split_problems(name: str, records: list[dict | None], expected: list[str] | None,
                   dealt: list[list[str]] | None = None) -> list[str]:
    """Why the parts of a split file are not the whole file, each test once:
    against each other, and against the tests *expected* of it. *dealt*: what
    each of these parts must hold, when the other lane runs the rest."""
    if any(record is None for record in records):
        return [f"{name}: a part collected nothing, so its tests cannot be said to have run"]
    whole = records[0]["all"]
    if not whole or any(record["all"] != whole for record in records):
        return [f"{name}: the parts did not collect the same tests"]
    problems = inventory_problems(name, whole, expected)
    if len(set(whole)) != len(whole) or any(
        not r["mine"] or sorted(r.get("executed", [])) != sorted(r["mine"]) for r in records
    ):
        return [*problems, f"{name}: missing, skipped or duplicate execution in a part"]
    if dealt is not None:
        if [sorted(record["mine"]) for record in records] != [sorted(tests) for tests in dealt]:
            return [*problems, f"{name}: a part did not hold the tests dealt to it"]
    elif sorted(test for record in records for test in record["mine"]) != sorted(whole):
        return [*problems, f"{name}: the parts do not hold every test exactly once"]
    return problems


@contextlib.contextmanager
def _own_database() -> Iterator[dict[str, str]]:
    """The environment naming a new database on the configured server, dropped after."""
    base = os.environ.get("KAZMA_DATABASE_URL", "")
    if not base:
        yield {}
        return
    from urllib.parse import urlsplit, urlunsplit

    import psycopg
    from psycopg import sql

    name = f"kazma_part_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(base, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        yield {"KAZMA_DATABASE_URL": urlunsplit(urlsplit(base)._replace(path=f"/{name}"))}
    finally:
        with psycopg.connect(base, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


#: Where Debian and Ubuntu keep each version's Postgres programs.
PROGRAMS = Path("/usr/lib/postgresql")


def programs_first(path: str) -> str:
    """*path* with the Postgres programs themselves ahead of ``pg_wrapper``.

    On Debian and Ubuntu, so on CI's machines, ``pg_dump`` and ``pg_restore``
    are that Perl script: it looks for the newest version's program and runs
    it (2 ms the program, 16 ms through the script). A matrix starts them
    thousands of times. The folder put first is the one the script picks."""
    found = shutil.which("pg_restore", path=path)
    if not found or Path(found).resolve().name != "pg_wrapper":
        return path
    folders = [f for f in PROGRAMS.glob("*/bin") if (f / "pg_dump").is_file() and (f / "pg_restore").is_file()]
    if not folders:
        return path
    newest = max(folders, key=lambda f: [int(n) for n in f.parent.name.split(".") if n.isdigit()])
    return os.pathsep.join([str(newest), path])


def _run_part(name: str, index: int, of: int, marker: str, tmp: Path) -> tuple[int, dict | None]:
    """One process of a split file, its output printed whole when it ends."""
    stem = f"{Path(name).stem}-{index + 1}"
    record, log = tmp / f"{stem}.json", tmp / f"{stem}.log"
    with _own_database() as database, log.open("wb") as out:
        env = {**os.environ, **database, "PATH": programs_first(os.environ.get("PATH", "")),
               PART_ENV: json.dumps({"index": index, "of": of, "record": str(record)}),
               "PYTHONPATH": os.pathsep.join(filter(None, [str(ROOT / "scripts"), os.environ.get("PYTHONPATH")]))}
        code = subprocess.call(
            [sys.executable, "-P", "-m", "pytest", "-q", f"--timeout={SPLIT_TIMEOUT}", "-m", marker, "-rs",
             "--durations=5", *NO_SHARED_CACHE, "-p", "postgres_suite_part", name],
            cwd=str(ROOT), env=env, stdout=out, stderr=subprocess.STDOUT)
    print(f"[postgres-suite] {name}, part {index + 1} of {of}: exit {code}\n"
          + log.read_text(encoding="utf-8", errors="replace"), flush=True)
    return code, json.loads(record.read_text(encoding="utf-8")) if record.is_file() else None


def run_split(names: dict[str, int], marker: str, tmp: Path, lane: str = "") -> tuple[int, list[str]]:
    """Every part of every split file that *lane* runs, at once: the first
    nonzero exit, and what is missing."""
    jobs = lane_parts(names, lane)
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(jobs) or 1) as pool:
        done = list(pool.map(lambda job: _run_part(*job, marker, tmp), jobs))
    for (name, index, _), (_, record) in zip(jobs, done, strict=True):
        if record:
            print(f"[postgres-suite] {name} part {index + 1} call seconds: {json.dumps(record.get('seconds', {}))}")
    inventory = load_inventory()
    problems = []
    for name in dict.fromkeys(name for name, _, _ in jobs):
        ran = [(i, of, record) for (n, i, of), (_, record) in zip(jobs, done, strict=True) if n == name]
        dealt = [deal(inventory.get(name, []), of)[i] for i, of, _ in ran]
        problems += split_problems(name, [record for *_, record in ran], inventory.get(name), dealt if lane else None)
    return next((code for code, _ in done if code), 0), problems


def _testpaths() -> list[Path]:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    paths = data.get("tool", {}).get("pytest", {}).get("ini_options", {}).get("testpaths", ["tests"])
    return [ROOT / p for p in paths]


def carries_marker(source: str, marker: str = MARKER) -> bool:
    """True when the module applies ``pytest.mark.<marker>`` anywhere."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and node.attr == marker
            and isinstance(node.value, ast.Attribute)
            and node.value.attr == "mark"
        ):
            return True
    return False


def marked_files(roots: list[Path] | None = None, marker: str = MARKER) -> list[Path]:
    out: set[Path] = set()
    for base in roots or _testpaths():
        if not base.is_dir():
            continue
        for path in base.rglob("test_*.py"):
            if "e2e" in path.parts or "__pycache__" in path.parts:
                continue
            if carries_marker(path.read_text(encoding="utf-8", errors="replace"), marker):
                out.add(path)
    return sorted(out)


def _node_id(case: Any) -> str:
    """``tests/test_x.py::test_name`` of a JUnit ``testcase`` (parameters
    dropped: a named test is named without them)."""
    parts = (case.get("classname") or "").split(".")
    name = (case.get("name") or "").split("[")[0]
    # pytest writes "tests.test_x" (or "tests.test_x.TestClass").
    for cut in range(len(parts), 0, -1):
        candidate = "/".join(parts[:cut]) + ".py"
        if (ROOT / candidate).is_file():
            return f"{candidate}::{name}"
    return f"{'/'.join(parts)}.py::{name}"


_RANK = {"passed": 0, "skipped": 1, "failed": 2}


def named_problems(junit_xml: str, named: tuple[str, ...]) -> list[str]:
    """Why the job failed its named tests (empty when every one ran and
    passed): skipped, failed, or not run at all."""
    from kazma_core.security.safe_xml import parse_untrusted_xml

    outcome: dict[str, str] = {}
    reason: dict[str, str] = {}
    for case in parse_untrusted_xml(junit_xml).iter("testcase"):
        node = _node_id(case)
        skipped = case.find("skipped")
        if skipped is not None:
            state = "skipped"
            reason[node] = (skipped.get("message") or "").strip()
        elif case.find("failure") is not None or case.find("error") is not None:
            state = "failed"
        else:
            state = "passed"
        # A parametrized test passes only when every one of its cases does.
        if _RANK[state] >= _RANK[outcome.get(node, "passed")]:
            outcome[node] = state
    problems = []
    for node in named:
        state = outcome.get(node)
        if state is None:
            problems.append(f"{node} did not run: this job exists to run it (renamed? unmarked?)")
        elif state == "skipped":
            problems.append(f"{node} skipped ({reason.get(node) or 'no reason'}): a named test must run here")
        elif state == "failed":
            problems.append(f"{node} failed")
    return problems


def armed() -> bool:
    return os.environ.get("KAZMA_TEST_SECOND_LOCK", "").strip().lower() == "armed"


def _armed_server() -> str:
    """The throwaway server an armed run is for, or "" when none is named."""
    return os.environ.get("KAZMA_DATABASE_URL", "") if os.environ.get("KAZMA_TEST_ALLOW_REAL_DB") == "1" else ""


def prepare_armed_workers() -> bool:
    """Create the cluster-wide role once before concurrent database setup.
    A worker checks it was done (:func:`armed_role_problem`)."""
    if not armed():
        return True
    if not (url := _armed_server()):
        return False
    from kazma_core.db import row_security

    return row_security.apply(url, tables=[], vector_table="", mark=False).complete


def armed_role_problem() -> str:
    """Why this process may not start its part of an armed run, or "".

    Each part arms its own database, and arming makes the space role when it
    is missing: a role is the whole server's, so parts that find none make
    it beside each other. Read from the server, not from who ran first."""
    if not armed():
        return ""
    if not (url := _armed_server()):
        return "the armed run names no throwaway server (KAZMA_DATABASE_URL and KAZMA_TEST_ALLOW_REAL_DB=1)"
    from kazma_core.db import row_security

    with row_security._owner_connect(url) as conn, conn.cursor() as cur:
        wrong = [f"{f.subject}: {f.problem}" for f in row_security._role_findings(cur) if f.blocking]
    return ("the server's space role was not prepared before the parts started (prepare_armed_workers): "
            + "; ".join(wrong)) if wrong else ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--lane", choices=("stores", "documents"), help="CI server assignment, default runs both")
    parser.add_argument("--list", action="store_true", help="print the marked files and exit")
    parser.add_argument("--update-inventory", action="store_true",
                        help="write the split files' tests to postgres_suite_inventory.json and exit")
    parser.add_argument("--marker", choices=MARKERS, default=MARKER,
                        help="which job: postgres (a plain Postgres) or pgvector")
    parser.add_argument("--set", choices=sorted(SETS), default="",
                        help="run these whole files instead of a marker's (SETS)")
    args, passthrough = parser.parse_known_args(argv)
    if args.lane and (args.marker != MARKER or args.set or args.list or args.update_inventory or passthrough
                      or os.environ.get("PYTEST_ADDOPTS", "").strip()):
        parser.error("an isolated lane must run its complete Postgres selection")
    if args.update_inventory:
        return update_inventory()
    if args.set:
        return _run_set(args.set, passthrough)
    files = marked_files(marker=args.marker)
    if args.list:
        for f in files:
            print(f.relative_to(ROOT).as_posix())
        return 0
    if not files:
        print(f"no test carries @pytest.mark.{args.marker} -- refusing to report an empty pass")
        return 1
    with tempfile.TemporaryDirectory(prefix="kazma-pg-suite-") as tmp:
        report = Path(tmp) / "junit.xml"
        # A run narrowed by the caller (``-k``, a node id) is left whole.
        names = {f.relative_to(ROOT).as_posix() for f in files}
        split = {n: of for n, of in SPLIT.items() if n in names} if not passthrough else {}
        if args.lane and (not split or set(split) != set(SPLIT) or not names.difference(split)):
            raise ValueError("both lanes require a complete, nonempty inventory")
        jobs = lane_parts(split, args.lane or "")
        if jobs and not prepare_armed_workers():
            print("[postgres-suite] could not prepare the armed role on the throwaway server")
            return 1
        if args.lane == "documents":
            code, problems = run_split(split, MARKER, Path(tmp), args.lane)
            for line in problems:
                print(f"[postgres-suite] {line}", flush=True)
            return code or int(bool(problems))
        after = [n for n in AFTER_SPLIT if n in names] if split else []
        cmd = [sys.executable, "-P", "-m", "pytest", "-q", "--timeout=300", "-m", args.marker, "-rs",
               f"--junitxml={report}", *(NO_SHARED_CACHE if split else ()), *passthrough,
               *sorted(names - set(split) - set(after))]
        print(f"[postgres-suite] {len(files)} files carry the {args.marker} marker", flush=True)
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as beside:
            parts = beside.submit(run_split, split, args.marker, Path(tmp), args.lane or "") if jobs else None
            # pytest exits 5 when the marker selects nothing: that fails the job too.
            code = subprocess.call(cmd, cwd=str(ROOT))
            split_code, problems = parts.result() if parts else (0, [])
        code = code or split_code
        if after:
            print(f"[postgres-suite] {len(after)} files that change the server's roles, now nothing runs beside them",
                  flush=True)
            # Every split file is MARKER's (tests/test_postgres_suite.py), so these are too.
            code = subprocess.call([sys.executable, "-P", "-m", "pytest", "-q", "--timeout=300", "-m", MARKER, "-rs",
                                    *after], cwd=str(ROOT)) or code
        problems += (named_problems(report.read_text(encoding="utf-8"), MUST_RUN[args.marker])
                     if report.is_file() else ["pytest wrote no report: the named tests cannot be checked"])
    for line in problems:
        print(f"[postgres-suite] {line}", flush=True)
    return (code or 1) if problems else code


def _run_set(name: str, passthrough: list[str]) -> int:
    """Every test of the files of :data:`SETS` *name*; one of
    :data:`SET_MUST_RUN` that skips, fails or does not run fails the job."""
    with tempfile.TemporaryDirectory(prefix="kazma-pg-set-") as tmp:
        report = Path(tmp) / "junit.xml"
        cmd = [sys.executable, "-P", "-m", "pytest", "-q", "--timeout=900", "-rs", f"--junitxml={report}", *passthrough,
               *SETS[name]]
        print(f"[postgres-suite] the set {name}: {', '.join(SETS[name])}", flush=True)
        code = subprocess.call(cmd, cwd=str(ROOT))
        problems = (named_problems(report.read_text(encoding="utf-8"), SET_MUST_RUN[name])
                    if report.is_file() else ["pytest wrote no report: the named tests cannot be checked"])
    for line in problems:
        print(f"[postgres-suite] {line}", flush=True)
    return (code or 1) if problems else code


if __name__ == "__main__":
    sys.exit(main())
