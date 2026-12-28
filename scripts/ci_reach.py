#!/usr/bin/env python
"""Run the tests that skip themselves in CI's unit shards, in a job that has what they need.

A test that needs psycopg, restic or Windows skips where it is missing. The unit
shards have none of them: they show that a plain install works, on Linux. A skip
is green, so on 2026-12-24 some 350 tests ran in no job, and nobody could see it.

Each :class:`Group` is one such need and the job of CI that meets it. The
tests are found by reading their skip conditions, so a new test with the same
condition runs in that job without being named anywhere. One of them that
skips there too fails the job: it was sent there to run.

    python scripts/ci_reach.py psycopg          # run the group (options go to fast_test.py)
    python scripts/ci_reach.py psycopg --list   # say its tests
    python scripts/ci_reach.py nowhere FOLDER   # judge what a run skipped (fast_test.py --results-dir FOLDER)

The last is the unit shards' gate: a test they skip is in a group, or in a file
another job names, or :data:`BY_HAND` says why no job runs it.

Standard library only: CI's plan step reads it before anything is installed.
"""
from __future__ import annotations

import ast
import copy
import functools
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import NamedTuple

REPO = Path(__file__).resolve().parent.parent
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parent))


_SYSTEM = r"(?:os\.name|__import__\('os'\)\.name|sys\.platform|platform\.system\(\))"
_IS = r"'(?:nt|win32|Windows)'"
#: Skips a test, or a case of it, where the system is not Windows. Not when Linux runs it with a shell or without root.
WINDOWS = re.compile(rf"^(?!.*\b(?:access|geteuid)\().*(?:(?<!not ){_SYSTEM} != {_IS}|not {_SYSTEM} == {_IS}"
                     r"|not hasattr\(ctypes, 'WinDLL'\))", re.S)
#: Only where a variable of Kazma's says so: a database, an image, a drill somebody asks for. The job that sets it runs it.
OPT_IN = re.compile(r"\bKAZMA_[A-Z]")


class Group(NamedTuple):
    #: The job of ci.yml that runs the group.
    job: str
    #: In the text of every file that has one of its tests: the others are not parsed.
    word: re.Pattern[str]
    #: Found in the skip condition of each of its tests.
    needs: re.Pattern[str]
    #: Tests with one of these marks have a job of their own.
    not_marked: frozenset[str] = frozenset()
    #: Tests with one of these conditions too: this group's job does not meet it.
    unless: tuple[re.Pattern[str], ...] = (OPT_IN, WINDOWS)
    #: Other jobs whose named files are left to them.
    beside: tuple[str, ...] = ()
    #: Its tests whose condition says nothing of the need, by how their id begins. Each is there, or the group fails.
    named: tuple[str, ...] = ()


GROUPS: dict[str, Group] = {
    "psycopg": Group("recovery-drills", re.compile("psycopg"),
                     re.compile(r"importorskip\('psycopg|\bpsycopg is None"),
                     frozenset({"postgres", "pgvector"})),
    "restic": Group("recovery-drills", re.compile("restic"), re.compile(r"\brestic_available\(")),
    "windows": Group("windows-only", re.compile(r"\.name\b|\bplatform\b|WinDLL"), WINDOWS, unless=(OPT_IN,),
                     beside=("windows-selector-loop", "runtime-compatibility")),
}


def _but_for(names: str) -> tuple[re.Pattern[str], ...]:
    """Not where a variable of Kazma's other than these decides: the job sets these."""
    return re.compile(rf"\bKAZMA_(?!(?:{names})\b)[A-Z]"), WINDOWS


#: What the pull requests' jobs do not install or start, once a day (daily-tests.yml).
DAILY: dict[str, Group] = {
    "chromadb": Group("daily", re.compile("chromadb"), re.compile(r"importorskip\('chromadb'"), frozenset({"real_model"})),
    "neo4j": Group("daily", re.compile("neo4j|NEO4J"), re.compile(r"importorskip\('neo4j'|\bKAZMA_TEST_NEO4J_URL\b"),
                   unless=_but_for("TEST_NEO4J_URL|TEST_NEO4J_THROWAWAY")),
    "pywebpush": Group("daily", re.compile("pywebpush"), re.compile(r"importorskip\('pywebpush'")),
    "postgres-upgrade": Group("daily", re.compile("KAZMA_TEST_PG_"), re.compile(r"\bKAZMA_TEST_PG_(?:COMPOSE_UPGRADE|UPGRADE_BIN)\b"),
                              unless=_but_for("TEST_PG_COMPOSE_UPGRADE|TEST_PG_UPGRADE_BIN")),
    "chromium": Group("daily", re.compile("playwright|chromium"),
                      re.compile(r"importorskip\('playwright"), beside=("unified-turn-lifecycle",),
                      named=("tests/test_crawl_canary.py::test_a_real_chromium_",)),
    "temporal": Group("daily", re.compile("temporal"),
                      re.compile(r"importorskip\('temporalio'"), beside=("temporal-recovery-drill", "runtime-compatibility"),
                      named=("tests/test_swarm_chaos.py::test_each_fault_", "tests/test_swarm_chaos.py::test_the_chaos_harness_")),
    "bandit": Group("daily", re.compile("bandit"), re.compile(r"importorskip\('bandit")),
    "sandbox-image": Group("daily", re.compile("_docker_with_image"), re.compile(r"\b_docker_with_image\(")),
    "neural-ocr": Group("daily", re.compile("neural_models|OCR_ENGINES|cv2"),
                        re.compile(r"\bneural_models\.verify_model_directory\(|importorskip\('cv2'"),
                        named=("tests/test_document_fidelity.py::test_case_holds_its_floor_",)),
}
EVERY = {**GROUPS, **DAILY}

#: What a test needs that no job of CI has, and why: found in a skip condition, as ``mark.x`` in what the test carries, or in its id.
BY_HAND: dict[str, str] = {
    r"^mark\.network$": "reaches the network",
    r"^mark\.real_model$": "asks a real model",
    r"\bKAZMA_LIVE_EVAL\b": "asks a real model",
    r"importorskip\('agentdojo'": "a benchmark; its package is in no lock",
    r"\bKAZMA_SITE_SHOTS_DIR\b": "makes the website's pictures",
    r"\bKAZMA_TEST_REAL_SCANS_MANIFEST\b": "reads scans that are private",
    r"\bKAZMA_TEST_UPGRADE_DRILL\b": "the release job runs the drill itself",
    r"\bKAZMA_TEST_DOCUMENT_WORKER_IMAGE\b": "the job that builds the image does not name the file yet",
    r"\bKAZMA_TEST_CONTAINER_LEASE_DRILL_IMAGE\b": "no job builds the image yet",
    r"\bKAZMA_TEST_EGRESS_ENGINE\b": "needs Kazma's own Docker engine on Windows",
    r"\bKAZMA_AUDIT_\w+_DSN\b": "no job names a server for it yet",
    r"\bKAZMA_DB_CONTAINER\b": "the recovery job has the container and does not name the file yet",
    r"\bKAZMA_TEST_(?:RESTORE_DRILL_DOCUMENTS|MEMORY_SCALE)\b": "a measurement at a size that is asked for",
    r"importorskip\('(?:tree_sitter_\w+|scipy[\w.]*)'": "in uv.lock; no job installs it yet",
    r"no longer exist \(store removed or migrated\)": "what it tested is gone",
    r"\bKAZMA_\w+_PROBES?\b": "a probe: its own file runs it, in a pytest of its own",
    r"Impress or Calc is not installed": "CI installs LibreOffice's Writer only",
    r"importorskip\('pandas'|importorskip\(module\)|no interpreter that audits": "asks a library or an interpreter that Kazma does not ship",
    r"verified real redaction engine is available": "asks what happens without an engine that CI has",
    r"\balias is None =>": "needs the machine's own administrative share",
    r"the old writer's fault is a Windows path": "needs Postgres's own programs on Windows",
    r"a stream for a task that does not exist": "another test asks this route",
    r"a reminder runs no turn": "a case that cannot happen: the test is made of all pairs",
}

_SKIPS = ("pytest.skip", "pytest.importorskip")
_FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)
#: Another test module that a test takes a fixture or a helper from.
_TAKES_FROM = re.compile(r"^from (tests\.[\w.]+) import ", re.M)


class Case(NamedTuple):
    """A test function, the marks it carries and every condition it skips on."""
    id: str
    marks: frozenset[str]
    conditions: tuple[str, ...]


def _skips_inside(function: ast.AST, text: Callable[[ast.AST], str]) -> list[str]:
    """Each ``pytest.skip`` and ``importorskip`` in *function*, after the conditions it stands under."""
    found: list[str] = []

    def walk(node: ast.AST, under: tuple[str, ...]) -> None:
        if isinstance(node, ast.Call) and ast.unparse(node.func) in _SKIPS:
            found.append(" => ".join([*under, text(node)]))
        for child in ast.iter_child_nodes(node):
            walk(child, (*under, text(node.test)) if isinstance(node, ast.If) and child is not node.test else under)

    walk(function, ())
    return found


@functools.cache
def _text_of(module: str) -> str:
    file = REPO / f"{module.replace('.', '/')}.py"
    return file.read_text(encoding="utf-8", errors="replace") if file.is_file() else ""


@functools.cache
def _taken_from(module: str) -> dict[str, tuple[ast.AST, tuple[str, ...]]]:
    """What another test module has to give: see :func:`_functions`."""
    return _functions(ast.parse(_text_of(module)))


def _functions(tree: ast.Module, text: Callable[[ast.AST], str] = ast.unparse) -> dict[str, tuple[ast.AST, tuple[str, ...]]]:
    """The functions a test of the module *tree* can ask for or call, its own and those it
    takes from other test modules, each with every condition it skips on, itself or by another."""
    own = {s.name: (s, _skips_inside(s, text)) for s in tree.body if isinstance(s, _FUNCTION) and not s.name.startswith("test_")}
    taken = {a.asname or a.name: _taken_from(s.module)[a.name] for s in tree.body
             if isinstance(s, ast.ImportFrom) and (s.module or "").startswith("tests.") for a in s.names
             if a.name in _taken_from(s.module)}

    def every(name: str, seen: frozenset[str] = frozenset()) -> tuple[str, ...]:
        if name in taken or name in seen:
            return () if name in seen else taken[name][1]
        node, skips = own[name]
        return (*skips, *(said for other in sorted(_asks_for(node).intersection(own.keys() | taken.keys()))
                          for said in every(other, seen | {name})))

    return taken | {name: (node, every(name)) for name, (node, _) in own.items()}


def _asks_for(function: ast.AST) -> set[str]:
    """The names *function* has as an argument (a fixture) or calls."""
    return {a.arg for a in function.args.args} | {c.func.id for c in ast.walk(function)
                                                  if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)}


def cases_in(source: str, name: str) -> Iterator[Case]:
    """The tests of the file *name*: a mark or a condition may come from the
    test, its class, the module, a fixture it asks for or a helper it calls."""
    tree = ast.parse(source)
    named = {s.targets[0].id: s.value for s in tree.body
             if isinstance(s, ast.Assign) and len(s.targets) == 1 and isinstance(s.targets[0], ast.Name)}

    class InPlace(ast.NodeTransformer):
        """A module's own names replaced by what they stand for."""
        def __init__(self, depth: int = 3) -> None:
            self.depth = depth

        def visit_Name(self, node: ast.Name) -> ast.AST:
            stands_for = named.get(node.id) if self.depth else None
            if stands_for is None or isinstance(stands_for, (ast.Dict, ast.List, ast.Set)):
                return node
            return InPlace(self.depth - 1).visit(copy.deepcopy(stands_for))

    def text(node: ast.AST) -> str:
        return ast.unparse(InPlace().visit(copy.deepcopy(node)))

    def marks_of(node: ast.AST) -> list[tuple[str, str]]:
        if isinstance(node, ast.Name) and node.id in named:
            return marks_of(named[node.id])
        if isinstance(node, (ast.List, ast.Tuple)):
            return [mark for part in node.elts for mark in marks_of(part)]
        mark = re.search(r"\bmark\.(\w+)", ast.unparse(node))
        return [(mark[1], text(node))] if mark else []

    functions = _functions(tree, text)

    def visit(node: ast.AST, prefix: str, above: list[tuple[str, str]]) -> Iterator[Case]:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.ClassDef, *_FUNCTION)):
                marks = above + [m for d in child.decorator_list for m in marks_of(d)]
            if isinstance(child, ast.ClassDef):
                yield from visit(child, f"{prefix}{child.name}::", marks)
            elif isinstance(child, _FUNCTION) and child.name.startswith("test_"):
                inside = _skips_inside(child, text) + [c for f in sorted(_asks_for(child) & functions.keys()) for c in functions[f][1]]
                yield Case(f"{name}::{prefix}{child.name}", frozenset(m for m, _ in marks),
                           (*(said for m, said in marks if m in ("skip", "skipif")), *inside))

    whole = marks_of(named["pytestmark"]) if "pytestmark" in named else []
    # What the module itself skips on, as it is imported, is each of its tests' condition.
    whole += [("skip", said) for s in tree.body if not isinstance(s, (ast.ClassDef, *_FUNCTION)) for said in _skips_inside(s, text)]
    yield from visit(tree, "", whole)


def of_group(group: str, source: str, name: str) -> list[str]:
    """The ids of the tests of *group* in one file."""
    what, near = EVERY[group], [source, *(_text_of(module) for module in _TAKES_FROM.findall(source))]
    if not any("skip" in text and what.word.search(text) for text in near):
        return []
    return [case.id for case in cases_in(source, name)
            if not case.marks & what.not_marked and (case.id.startswith(what.named) or any(map(what.needs.search, case.conditions)))
            and not any(there.search(said) for there in what.unless for said in case.conditions)]


def tests_of(group: str) -> list[str]:
    """Every test of *group*, but those in a file that its job, or one beside it, already runs whole by name."""
    import fast_test
    import prepush

    named = set().union(*map(prepush.named_whole, (EVERY[group].job, *EVERY[group].beside)))
    files = {fast_test.name_of(f): f for f in fast_test.discover_test_files()}
    return [test for name in sorted(files.keys() - named)
            for test in of_group(group, files[name].read_text(encoding="utf-8", errors="replace"), name)]


def lost(group: str, tests: Iterable[str]) -> list[str]:
    """What :attr:`Group.named` names and *tests* does not have: a test that was renamed would leave its group in silence."""
    return [name for name in EVERY[group].named if not any(test.startswith(name) for test in tests)]


def not_run(tests: Iterable[str], results: Iterable, each_case: bool = False) -> list[str]:
    """Those of *tests* of which no case ran to a pass or a failure, and with *each_case* each case that did
    not: it skipped, was never called (``xfail(run=False)``), or a mark left it out (``slow``)."""
    import fast_test_results

    results = [seen for seen in results if seen]
    ran = {name for seen in results for test, did in seen.calls.items() if did in ("passed", "failed")
           for name in fast_test_results.names_of(test)}
    silent = [test for test in tests if test not in ran]
    if not each_case:
        return silent
    cases = {test for seen in results for test in (*seen.skipped, *seen.ended)} - ran - set(tests)
    return silent + sorted(cases) + [f"a case of {name} that its mark leaves out" for seen in results
                                     for name, came in seen.outcomes.items() if came["deselected"]]


class _Elsewhere:
    """Which tests a job of CI other than the unit shards runs, read once from ci.yml and the test files.
    A job that names a file is taken at its word: whether the test skips there too is that job's to say."""

    def __init__(self) -> None:
        import postgres_suite
        import prepush

        self.named = set().union(*prepush._named_in_ci().values())
        self.postgres_marks = set(postgres_suite.MARKERS)
        lines = [line for job in ("postgres", "pgvector") for line in prepush._ci_jobs().get(job, ())]
        self.postgres_sets = set(re.findall(r"\b(KAZMA_\w+):", "\n".join(lines)))
        self._files: dict[str, tuple[dict[str, Case], set[str]]] = {}

    def file(self, name: str) -> tuple[dict[str, Case], set[str]]:
        """The tests of the file *name*, and those of them a group runs."""
        if name not in self._files:
            source = (REPO / name).read_text(encoding="utf-8", errors="replace")
            grouped = {test for group in EVERY for test in of_group(group, source, name)}
            self._files[name] = {case.id: case for case in cases_in(source, name)}, grouped
        return self._files[name]

    def runs(self, test: str, marks: Iterable[str]) -> bool:
        """Some job runs *test*, which carries *marks*, or :data:`BY_HAND` says why none does."""
        import fast_test_results

        name, ids = fast_test_results.file_of(test), fast_test_results.names_of(test)
        cases, grouped = self.file(name)
        if self.named.intersection([name, *ids]) or grouped.intersection(ids):
            return True
        conditions = [condition for i in ids if i in cases for condition in cases[i].conditions]
        if not self.postgres_marks.isdisjoint(marks) and set(re.findall(r"\bKAZMA_[A-Z0-9_]+", " ".join(conditions))) <= self.postgres_sets:
            return True
        said = [test, *(f"mark.{mark}" for mark in marks), *conditions]
        return any(re.search(need, what) for need in BY_HAND for what in said)


def run_nowhere(results: Iterable) -> list[str]:
    """Those of the tests a run skipped that no job of CI runs, and for which :data:`BY_HAND` has no reason."""
    results, elsewhere = [seen for seen in results if seen], _Elsewhere()
    ran = {test for seen in results for test, did in seen.calls.items() if did in ("passed", "failed")}
    marks = {test: carried for seen in results for test, carried in seen.skipped.items() if test not in ran}
    for whole in set().union(*(seen.left_out for seen in results)):  # a file or class skipped whole: its tests have no line
        cases = elsewhere.file(whole.split("::")[0])[0].values()
        marks |= {case.id: sorted(case.marks) for case in cases if case.id.startswith(f"{whole}::")}
    return sorted(test for test, carried in marks.items() if not elsewhere.runs(test, carried))


def judge(folder: Path) -> int:
    """The unit shards' gate over the results of a run in *folder*."""
    import fast_test_results

    results = [fast_test_results.read_results(f) for f in sorted(folder.glob("*.jsonl"))]
    if not any(results):
        print(f"[ci-reach] no results in {folder}: refusing to report an empty pass")
        return 1
    nowhere = run_nowhere(results)
    for test in nowhere:
        print(f"::error::{test} skipped here and runs in no other job: give its need a group in scripts/ci_reach.py, "
              "or say in BY_HAND why no job runs it")
    skipped = sum(len(seen.skipped) for seen in results if seen)
    print(f"[ci-reach] {skipped} tests skipped here; {len(nowhere)} of them run nowhere")
    return int(bool(nowhere))


def main(argv: list[str] | None = None) -> int:
    import fast_test_results

    group, *options = argv if argv is not None else sys.argv[1:]
    if group == "nowhere":
        return judge(Path(options[0]))
    tests = tests_of(group)
    if options == ["--list"]:
        print("\n".join(tests))
        return 0
    if not tests:
        print(f"[ci-reach] no test needs {group}: refusing to report an empty pass")
        return 1
    gone = lost(group, tests)
    for name in gone:
        print(f"::error::no test's id begins with {name}: name the new one in scripts/ci_reach.py")
    with tempfile.TemporaryDirectory(prefix="kazma-reach-") as folder:
        chosen, results = Path(folder) / "tests.txt", Path(folder) / "results"
        chosen.write_text("\n".join(tests) + "\n", encoding="utf-8")
        code = subprocess.call([sys.executable, "-P", str(REPO / "scripts" / "fast_test.py"), "--files-from", str(chosen),
                                "--results-dir", str(results), *options], cwd=str(REPO))
        # Once a day every case of a test runs: the unit shards run its other cases, and those hid the one that needs this job.
        silent = not_run(tests, [fast_test_results.read_results(f) for f in results.glob("*.jsonl")], group in DAILY)
    for test in silent:
        print(f"::error::{test} did not run: this job has {group} so that it does")
    print(f"[ci-reach] {group}: {len(set(tests) - set(silent))} of {len(tests)} tests ran")
    return code or int(bool(silent or gone))


if __name__ == "__main__":
    raise SystemExit(main())
