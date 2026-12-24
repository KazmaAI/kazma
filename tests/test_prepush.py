"""scripts/prepush.py runs what CI would, and refuses to start when it may not.

The parts that decide what runs: the tests near a change, the gates that read
the source, the commands ci.yml gates on, the snapshot a container gets, and
the refusals. Each has the case it must not get wrong beside the case it must.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import itertools
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import threading
from collections.abc import Callable, Iterable
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location("prepush_under_test", REPO / "scripts" / "prepush.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


prepush = _load()
_TESTED = prepush.tested


# ── the tests near a change ──────────────────────────────────────────────

@pytest.mark.parametrize("text", [
    "from kazma_core.memory.recall import recall",
    "import kazma_core.memory.recall as r",
    "from kazma_core.memory import forget, recall",
    "from kazma_core.memory import (\n    forget,\n    recall,\n)",
    'monkeypatch.setattr("kazma_core.memory.recall.x", 1)',
    'SRC = ROOT / "kazma-core" / "kazma_core" / "memory" / "recall.py"',
    'SRC = "kazma-core/kazma_core/memory/recall.py"',
])
def test_a_test_that_imports_names_or_reads_a_changed_module_is_near_it(text):
    assert prepush.near_tests(["kazma-core/kazma_core/memory/recall.py"], {"tests/test_a.py": text}) == ["tests/test_a.py"]


@pytest.mark.parametrize("text", [
    "from kazma_core.memory.recall_records import x",
    "from kazma_core.memory import forget\nrecall = 1",
    "from kazma_core.swarm.recall_x import y",
    "# what a user may recall",
    'SRC = "kazma_core/memory/query_recall.py"',
])
def test_control_a_test_that_does_not_is_not_near_it(text):
    assert prepush.near_tests(["kazma-core/kazma_core/memory/recall.py"], {"tests/test_a.py": text}) == []


@pytest.mark.parametrize("changed,text", [
    ("kazma-core/kazma_core/memory/__init__.py", "from kazma_core.memory import recall"),
    ("kazma-ui/kazma_ui/static/js/chat.js", 'JS = STATIC / "js" / "chat.js"'),
    (".github/workflows/ci.yml", 'CI = REPO / ".github" / "workflows" / "ci.yml"'),
    ("scripts/fast_test.py", "import fast_test"),
    ("scripts/ci_shards.py", 'ci_shards = _load("ci_shards")'),
    ("tests/_no_models.py", "from tests._no_models import keep_models_out"),
    ("tests/e2e/_unified_turn_harness.py", "from tests.e2e._unified_turn_harness import boot"),
    ("uv.lock", 'LOCK = REPO / "uv.lock"'),
    ("kazma-ui/kazma_ui/gone.py", "from kazma_ui.gone import x"),  # a deleted module's tests too
])
def test_a_package_a_script_a_helper_and_a_file_that_is_not_python(changed, text):
    assert prepush.near_tests([changed], {"tests/test_a.py": text}) == ["tests/test_a.py"]


def test_control_names_that_only_look_alike():
    texts = {"tests/test_a.py": 'x = "unified_chat.js"', "tests/test_b.py": "from kazma_core.memory.recall import x"}
    assert prepush.near_tests(["kazma-ui/kazma_ui/static/js/chat.js"], texts) == []
    assert prepush.near_tests(["kazma-core/kazma_core/memory/__init__.py"], texts) == []


def test_the_nearest_come_first_and_the_budget_says_what_it_left():
    texts = {"tests/test_own.py": "", "tests/test_few.py": "kazma_core.rare",
             **{f"tests/test_many_{i}.py": "kazma_core.common" for i in range(5)}}
    near = prepush.near_tests(["tests/test_own.py", "kazma-core/kazma_core/rare.py", "kazma-core/kazma_core/common.py"], texts)
    assert near[:2] == ["tests/test_own.py", "tests/test_few.py"] and len(near) == 7
    kept, left = prepush.cut_to_budget(near, dict.fromkeys(near, 10.0), 35)
    assert (len(kept), len(left)) == (3, 4) and kept + left == near
    assert prepush.cut_to_budget(near[:1], {near[0]: 999.0}, 35) == (near[:1], [])  # never nothing


def test_a_deferred_gate_cannot_spend_the_budget_of_later_files():
    files = ["small", "debt", "later"]
    assert prepush.cut_to_budget(files, dict(zip(files, (2, 128, 1), strict=True)), 90) == (
        ["small", "later"], ["debt"])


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


def test_every_gate_that_lists_the_source_is_found_and_the_plan_holds_them():
    plan = prepush.plan_files("HEAD", 40, gates=True)
    assert {"tests/test_ci_shards.py", "tests/test_static_gates.py", "tests/test_debt_ratchet.py"} <= set(plan["gates"])
    # It hands the scan to scripts/generate_env_reference.py (main red, 2026-12-05).
    assert "tests/test_env_reference.py" in plan["gates"]
    # It reads the checkout with git grep (main red, 2026-12-09).
    assert "tests/test_source_segment.py" in plan["gates"]
    assert len(plan["gates"]) > 100
    # The rule checks that failed most pull requests' CI (100 runs to 2026-12-23), by the function that did:
    # they walk TEMPLATES or CSS_FILES, or call another module's scan.
    for name, test in {
        "resizable_columns_gate": "test_every_side_by_side_layout_has_a_resizer", "count_labels": "test_no_count_label_is_in_one_form",
        "memory_prefix_rule": "test_every_regex_prefix_is_declared", "regex_sweep": "test_every_product_regex_literal_is_linear_or_declared",
        "scripts_keep_their_translator": "test_no_script_reuses_its_translators_name",
        "route_errors_carry_no_exception_text": "test_no_response_carries_exception_text",
        "arabic_patterns_folded": "test_no_pattern_waits_for_a_spelling_the_fold_took_away",
        "arabic_name_feminine": "test_the_name_is_feminine", "js_suites": "test_javascript_test_file_passes",
        "setting_writes_validated": "test_every_validated_setting_keeps_its_rule_and_its_name",
        # A command added needs a line in SAMPLES; the budget for near tests could leave its check out.
        "chat_commands_act_as_the_account": "test_every_command_has_a_sample",
        "space_export_erase": "test_a_count_says_what_a_holds",
        # A table that keeps a space's rows needs a move rule, a queued task where its space comes from.
        "space_move_review": "test_every_table_a_space_keeps_says_how_it_moves",
        "memory_spaces": "test_every_queued_task_type_says_how_it_finds_its_space",
    }.items():
        assert test in plan["checks"][f"tests/test_{name}.py"], name
    # CI's README job runs these before any deep job starts; the handoff takes them from ci.yml.
    assert "tests/test_activity_words.py" in prepush.workflow_tests()["readme-metrics"]
    # Every choice is a test pytest can collect, not a file that vanished with its checks.
    whole = prepush.whole_files(plan["here"])
    assert not [name for name, tests in plan["checks"].items() if not tests], "files run whole for want of a parse"
    assert prepush.MANDATORY <= whole and not whole.intersection(map(prepush.file_of, set(plan["here"]) - whole))
    assert set(plan["browser"]) == {p.relative_to(REPO).as_posix() for p in (REPO / "tests" / "e2e").glob("test_*.py")}
    assert not any("e2e" in n for n in plan["gates"] + plan["near"])


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@localhost", *args], cwd=repo, check=True,
                       capture_output=True)

    git("init", "-q", "-b", "main")
    (repo / ".gitignore").write_text("secret.env\n")
    for name in ("kept.py", "edited.py", "removed.py"):
        (repo / name).write_text("x = 1\n")
    git("add", "-A")
    git("commit", "-q", "-m", "one")
    (repo / "committed.py").write_text("y = 1\n")
    git("add", "-A")
    git("commit", "-q", "-m", "two")
    (repo / "edited.py").write_text("x = 2\n")
    (repo / "removed.py").unlink()
    (repo / "new.py").write_text("z = 1\n")
    (repo / "secret.env").write_text("KEY=demo\n")
    return repo


def test_the_change_is_the_commits_the_working_tree_and_what_git_does_not_track(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(prepush, "REPO", repo)
    assert prepush.changed_files("HEAD~1") == ["committed.py", "edited.py", "new.py", "removed.py"]
    assert prepush.untracked_files() == ["new.py"]
    assert prepush.pr_plan(prepush.changed_files("HEAD~1"))["reason"] == "deleted or renamed Python file: removed.py"
    (repo / "removed.py").write_text("x = 1\n")
    (repo / "kept.py").rename(repo / "renamed.py")
    assert prepush.pr_plan(prepush.changed_files("HEAD"))["reason"] == "deleted or renamed Python file: kept.py"


def test_the_changelog_gate_sees_uncommitted_edits_without_changing_the_index(tmp_path, monkeypatch):
    import refresh_repository

    repo = _repo(tmp_path)
    monkeypatch.setattr(prepush, "REPO", repo)
    monkeypatch.setattr(refresh_repository, "ROOT", repo)
    with pytest.raises(ValueError, match="stage new files"):
        prepush.candidate("HEAD")
    (repo / "CHANGELOG.md").write_text("# CHANGELOG\n")
    prepush.git("add", "-A")
    prepush.git("-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-qm", "log")
    folder = repo / "changelog.d"
    folder.mkdir()
    entry = folder / "dev.md"
    entry.write_text("## A fix (2026-12-22)\n\n**Developer** · Check every test.\n\nMore details.\n", encoding="utf-8")
    prepush.git("add", "changelog.d")
    source = prepush.candidate("HEAD")
    prepush.check_changelog(source)
    entry.write_text("invalid\n")
    edited = prepush.candidate("HEAD")
    assert source["tree"] != edited["tree"] and source["index"] == edited["index"]
    with pytest.raises(ValueError):
        prepush.check_changelog(edited)
    assert prepush.git("write-tree").strip() == source["index"]


def test_report_requires_a_successful_unchanged_commit_and_base(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(prepush, "REPO", repo)
    monkeypatch.setattr(prepush, "LOG_DIR", tmp_path)
    prepush.git("add", "-A")
    prepush.git("-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-qm", "candidate")
    receipt = tmp_path / "report.json"
    monkeypatch.setattr(prepush, "has_push_check", lambda commit: True)  # this small history holds no prepush.py
    assert prepush.verify_report("HEAD~1") == 1
    report = {"candidate": prepush.candidate("HEAD~1"), "result": "failed", "unaccounted": [],
              "parts": {name: {"ok": True} for name in prepush.DEFAULT_PARTS}}
    receipt.write_text(json.dumps(report))
    assert prepush.verify_report("HEAD~1") == 1
    report["result"] = "ready for CI"
    receipt.write_text(json.dumps(report))
    assert prepush.verify_report("HEAD~1") == 0
    path = repo / "edited.py"
    before = path.stat()
    path.write_text("x = 4\n")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_size == before.st_size
    assert prepush.verify_report("HEAD~1") == 1


def test_changed_tests_and_related_rules_are_independent_of_the_budget():
    required = prepush.required_local(["tests/test_prepush.py", "scripts/postgres_suite.py",
                                       "kazma-core/kazma_core/x_api/account_voice.py", "uv.lock"])
    assert {"tests/test_prepush.py", "tests/test_kazmas_own_database.py", "tests/test_memory_prefix_rule.py",
            "tests/test_document_worker_locks.py", "tests/test_install_edits_refused.py"} <= required
    assert not prepush.required_local(["docs/example.md"])


def test_what_failed_is_read_from_the_runner_in_one_way():
    """By its whole id, spaces and all; two readers gave two answers for a case like this."""
    output = "  FAILED tests/test_a.py::test_x[one two]\n  FAILED tests/test_a.py::test_x[other]\nFAILED tests/test_b.py::test_y\n"
    assert prepush.failed_tests(output) == ["tests/test_a.py::test_x[one two]", "tests/test_a.py::test_x[other]"]


def _left_over(source: str, others: str = "") -> list[str]:
    """The functions of a script that nothing calls or names, there or in *others*."""
    import ast

    names = [node.name for node in ast.parse(source).body if isinstance(node, (ast.FunctionDef, ast.ClassDef))]
    return [name for name in names if len(re.findall(rf"\b{name}\b", source + others)) < 2]


def test_nothing_of_the_handoff_is_left_over_from_what_it_no_longer_does():
    scripts = "".join(path.read_text(encoding="utf-8") for path in (REPO / "scripts").glob("*.py") if path.name != "prepush.py")
    assert _left_over((REPO / "scripts/prepush.py").read_text(encoding="utf-8"), scripts) == []
    assert _left_over("def used(): pass\ndef left(): pass\nused()\n") == ["left"]


def test_the_next_run_rechecks_only_real_previously_failed_files(monkeypatch, tmp_path):
    import ci_shards

    monkeypatch.setattr(prepush, "LOG_DIR", tmp_path)
    monkeypatch.setattr(ci_shards, "unit_files", lambda: ["tests/test_a.py", "tests/test_b.py"])
    assert not prepush.previous_failures()
    (tmp_path / "tests.log").write_text("  FAILED tests/test_a.py::test_a[0]\n  FAILED --flag::test_bad\n")
    (tmp_path / "linux.log").write_text("  FAILED tests/test_b.py::test_b\n  FAILED ../outside.py::test_bad\n")
    assert prepush.previous_failures() == {"tests/test_a.py", "tests/test_b.py"}


def test_limited_checks_cannot_erase_a_browser_failure_or_clear_it_with_a_smaller_run(tmp_path, monkeypatch):
    import ci_shards

    monkeypatch.setattr(ci_shards, "e2e_files", lambda: ["tests/e2e/test_a.py", "tests/e2e/test_b.py"])
    monkeypatch.setattr(prepush, "LOG_DIR", tmp_path)
    failure = prepush.Part("browser")
    monkeypatch.setattr(prepush, "tested", lambda: {"commit": "c" * 40, "tree": "d" * 40})
    monkeypatch.setattr(prepush, "untracked_files", list)

    def left():
        return prepush.open_failure("d" * 40, "it", prepush.PARTS)

    _killed("browser", ["tests/e2e/test_a.py"])
    _run("ruff", [], True)
    assert left().startswith("browser failed")
    _run("browser", ["tests/e2e/test_b.py"], True)
    assert left().startswith("browser failed")
    _run("browser", ["tests/e2e/test_a.py", "tests/e2e/test_b.py"], True)
    assert not left()
    _killed("browser", ["tests/e2e/test_removed.py"])
    _run("browser", [], True)
    assert not left()


def test_a_skipped_local_only_file_cannot_borrow_another_files_pass(tmp_path, monkeypatch):
    monkeypatch.setattr(prepush, "LOG_DIR", tmp_path)
    names = ["examples/test_a.py", "examples/test_b.py"]
    monkeypatch.setattr(prepush, "run_logged", lambda cmd, *a, **kw: (
        0, "1 passed in 0.01s" if names[0] in cmd else "1 skipped in 0.01s"))
    assert prepush.local_only_failures(names[:1]) == []
    assert prepush.local_only_failures(names[1:], "linux-here") == names[1:]
    assert prepush.local_only_failures(names) == names[1:]


def test_a_runner_and_a_shipped_module_are_not_tests_despite_the_suffix():
    names = ["scripts/fast_test.py", "kazma-gateway/kazma_gateway/connector_test.py"]
    example = "examples/hands-demo/test_app.py"
    plan = {"changed": [*names, example], "near": [], "left": [], "gates": [], "browser near": [], "named": {}}
    local = prepush.required_local(plan["changed"])
    assert example in local and not local.intersection(names)
    report = prepush.coverage_plan(plan, prepush.full_plan("runner"), sorted(local))
    assert not report["unaccounted"]
    assert report["changed_tests"] == {example: "local only"}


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
        assert not failed and said == [f"{absent}: pytest finds no test in it; nothing here shows that any CI job runs it"]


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


def test_no_job_that_names_its_files_leaves_a_marker_out():
    """What the two answers above rest on: the runner of Tests leaves slow tests out, and ci.yml's own pytest steps leave out none."""
    import fast_test

    args = fast_test.pytest_args([], Path(), 1)
    assert args[args.index("-m") + 1] == "not slow"
    text = (REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert _marker_expressions(text) == []
    assert _marker_expressions('python -m pytest \\\n  -q -m "not slow" tests/test_x.py') == ['"not slow"']


def _marker_expressions(text: str) -> list[str]:
    return re.findall(r"""-m[ =]+(["'][^"']+["']|not\b)""", text)


def test_default_handoff_blocks_before_running_when_a_required_assignment_is_missing(monkeypatch, tmp_path):
    import fast_test

    monkeypatch.setattr(prepush, "LOG_DIR", tmp_path)
    monkeypatch.setattr(prepush, "lower_priority", lambda: None)
    monkeypatch.setattr(fast_test, "read_schedule", lambda: None)
    monkeypatch.setattr(prepush, "candidate", lambda base: dict(head="h", base="b", start="b", index="t", tree="t"))
    monkeypatch.setattr(prepush, "uncommitted", lambda source: False)
    monkeypatch.setattr(prepush, "base_notes", lambda *args: pytest.fail("asked the network"))
    monkeypatch.setattr(prepush, "plan_files", lambda *args, **kw: {
        "changed": [], "near": [], "left": [], "gates": [], "here": [], "named": {}, "browser": [], "browser near": []})
    monkeypatch.setattr(prepush, "pr_plan", lambda *args, **kw: {
        "unit": [], "e2e": [], "jobs": {}, "reason": "control"})
    monkeypatch.setattr(prepush, "check_changelog", lambda source: pytest.fail("uncovered test accepted"))
    monkeypatch.setattr(prepush, "run_tests", lambda *args: pytest.fail("ran tests"))
    assert prepush.run_parts(prepush.parser().parse_args([]), list(prepush.DEFAULT_PARTS)) == 1
    report = json.loads((tmp_path / "report.json").read_text())
    assert report["blocked_by"] == "coverage" and "tests/test_imports.py" in report["unaccounted"]


def test_the_container_gets_the_tree_as_it_is_with_its_history_and_nothing_ignored(tmp_path, monkeypatch):
    # A bundle fetch writes .git/objects/pack/pack-<40 hex>.pack. Exercise
    # the long checkout used by Windows workers, including its index-pack
    # child, without changing the user's or the checkout's git config.
    if sys.platform == "win32":
        count = int(os.environ.get("GIT_CONFIG_COUNT", "0"))
        monkeypatch.setenv("GIT_CONFIG_COUNT", str(count + 1))
        monkeypatch.setenv(f"GIT_CONFIG_KEY_{count}", "core.longpaths")
        monkeypatch.setenv(f"GIT_CONFIG_VALUE_{count}", "true")
        if len(str(tmp_path)) < 194:
            tmp_path = tmp_path / ("x" * (194 - len(str(tmp_path))))
            tmp_path.mkdir()
    repo = _repo(tmp_path)
    monkeypatch.setattr(prepush, "REPO", repo)
    before = subprocess.run(["git", "status", "--porcelain"], cwd=repo, capture_output=True, check=True).stdout
    bundle, ref = prepush.snapshot_bundle(tmp_path)
    clone = tmp_path / "clone"
    subprocess.run(["git", "init", "-q", str(clone)], check=True)
    for args in (["fetch", "-q", str(bundle), ref], ["reset", "-q", "--hard", "FETCH_HEAD"]):
        subprocess.run(["git", *args], cwd=clone, check=True, capture_output=True)
    files = {p.name for p in clone.iterdir() if p.is_file()}
    assert files == {".gitignore", "kept.py", "edited.py", "committed.py", "new.py"}
    assert (clone / "edited.py").read_text().strip() == "x = 2"
    log = subprocess.run(["git", "log", "--format=%s"], cwd=clone, capture_output=True, text=True, encoding="utf-8", errors="replace", check=True).stdout
    assert log.split() == ["prepush", "two", "one"]
    after = subprocess.run(["git", "status", "--porcelain"], cwd=repo, capture_output=True, check=True).stdout
    refs = subprocess.run(["git", "for-each-ref"], cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace", check=True).stdout
    assert after == before and "prepush" not in refs


# ── what CI gates on ─────────────────────────────────────────────────────

def test_ruff_and_bandit_run_as_ci_gates_them():
    ruff = prepush.ci_commands("lint", "ruff")
    assert len(ruff) == 1 and "--select" in ruff[0] and "--exit-zero" not in ruff[0]
    bandit = prepush.ci_commands("security", "bandit")
    assert len(bandit) == 1 and {"-lll", "-ii"} <= set(bandit[0])
    assert all({"tests", "scripts"} <= set(c) and "json" not in c for c in bandit)
    # Control: a command that cannot fail is not a gate, and a job without one is said.
    text = "jobs:\n  lint:\n    steps:\n      - run: ruff check a --exit-zero\n      - run: ruff check b || true\n"
    assert prepush.ci_commands("lint", "ruff", text) == []
    part = prepush.Part("ruff")
    prepush.run_commands(part, [])
    assert not part.ok and part.failures


def test_the_container_has_the_tests_jobs_set():
    """The same extras and groups as ci.yml's Tests shards, and no psycopg."""
    import yaml

    steps = yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))["jobs"]["tests"]["steps"]
    install = next(s["with"] for s in steps if s.get("uses") == "./.github/actions/install-locked")
    source = (REPO / "scripts" / "prepush.py").read_text(encoding="utf-8")
    for extra in str(install["extras"]).split():
        assert f'"--extra", "{extra}"' in source
    for group in str(install["groups"]).split():
        assert f'"--group", "{group}"' in source
    assert "postgres" not in str(install["extras"]).split()
    dockerfile = (REPO / "deploy" / "prepush" / "Dockerfile").read_text(encoding="utf-8")
    apt = next(s["run"] for s in steps if "apt-get install" in str(s.get("run")))
    for package in ("fonts-noto-core", "tesseract-ocr-ara", "tesseract-ocr-eng", "ripgrep", "libreoffice-writer"):
        assert package in apt and package in dockerfile, package
    assert "FROM python:3.11" in dockerfile and "USER runner" in dockerfile


def test_one_image_per_lock_and_dockerfile():
    a = prepush.image_tag("FROM x", "one==1")
    assert a == prepush.image_tag("FROM x", "one==1") and a.startswith("kazma-prepush:")
    assert len({a, prepush.image_tag("FROM x", "one==2"), prepush.image_tag("FROM y", "one==1")}) == 3


def test_linux_probes_only_desktop_even_when_the_live_engine_answers(monkeypatch):
    asked: list[str] = []
    with pytest.raises(ValueError, match="Docker Desktop"):
        prepush.docker_route("kazma-engine")

    def docker(answers):
        def run(cmd, **kw):
            asked.append(cmd[2])
            ok = cmd[2] in answers
            return subprocess.CompletedProcess(cmd, 0 if ok else 1, "linux\n" if ok else "", "")
        return run

    monkeypatch.setattr(prepush, "docker_exe", lambda: "docker")
    monkeypatch.setattr(prepush._docker_cli_module(), "docker_command", lambda *args, **kwargs: None)
    monkeypatch.setattr(prepush.subprocess, "run", docker({"desktop-linux", "kazma-engine"}))
    assert prepush.docker_context() == "desktop-linux" and asked == ["desktop-linux"]
    monkeypatch.setattr(prepush, "ensure_image", lambda *_: pytest.fail("attempted a build without Desktop"))
    for answers in ({"kazma-engine"}, set()):
        asked.clear()
        monkeypatch.setattr(prepush.subprocess, "run", docker(answers))
        part = prepush.Part("linux")
        prepush.run_linux(part, ["tests/test_a.py"], 2)
        assert asked == ["desktop-linux"]
        assert not part.ok and "start Docker Desktop, or --skip linux" in part.failures


# ── the refusals ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("cmdline,whole", [
    (["python.exe", "scripts/fast_test.py"], True),
    (["C:/x/.venv/Scripts/python.exe", r"G:\repo\scripts\fast_test.py", "--chunks", "8"], True),
    (["python", "scripts/fast_test.py", "--shard", "1/6"], True),
    (["python", "scripts/prepush.py"], True),  # the handoff: half the suite, one at a time
    (["python", "scripts/prepush.py", "--only", "tests"], True),
    (["python", "scripts/prepush.py", "--quick"], False),
    (["python", "scripts/prepush.py", "--only", "ruff,bandit,readme"], False),
    (["python", "scripts/prepush.py", "--verify-report"], False),
    (["python", "scripts/prepush.py", "--verify-push"], False),
    (["python", "scripts/fast_test.py", "--files-from", "near.txt"], False),
    (["python", "scripts/prepush.py", "--list"], False),
    (["python", "-m", "pytest", "tests/test_fast_test_runner.py"], False),
    (["notepad.exe", "scripts/fast_test.py"], False),
    (["bash", "-c", "python scripts/fast_test.py"], False),  # the shell; its python is found itself
    ([], False),
])
def test_what_counts_as_a_run_nothing_may_start_over(cmdline, whole):
    assert bool(prepush.is_whole_run(cmdline)) is whole


def test_a_running_suite_is_found_and_this_runs_own_is_not(tmp_path):
    stand_in = tmp_path / "fast_test.py"
    stand_in.write_text("import time\nprint('up', flush=True)\ntime.sleep(60)\n", encoding="utf-8")
    mine = subprocess.Popen([sys.executable, str(stand_in)], stdout=subprocess.PIPE)
    try:
        mine.stdout.readline()
        assert not any(str(mine.pid) in line for line in prepush.other_runs(required=True))  # this process's own child
        probe = subprocess.run([sys.executable, "-c", (
            "import importlib.util,sys;"
            f"s=importlib.util.spec_from_file_location('p',{str(REPO / 'scripts' / 'prepush.py')!r});"
            "m=importlib.util.module_from_spec(s);s.loader.exec_module(m);print(m.other_runs(required=True))")],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, cwd=REPO)
        assert str(mine.pid) in probe.stdout, probe.stdout + probe.stderr
    finally:
        mine.kill()
        mine.wait(30)


def test_the_lock_is_held_once(tmp_path, monkeypatch):
    monkeypatch.setattr(prepush, "lock_path", lambda: tmp_path / "test.lock")
    with prepush.only_one(required=True) as first:
        assert first is True
        out = subprocess.run([sys.executable, "-c", (
            "import importlib.util,pathlib;"
            f"s=importlib.util.spec_from_file_location('p',{str(REPO / 'scripts' / 'prepush.py')!r});"
            "m=importlib.util.module_from_spec(s);s.loader.exec_module(m);"
            f"m.lock_path=lambda: pathlib.Path({str(tmp_path / 'test.lock')!r})\n"
            "with m.only_one(required=True) as got: print(got)")], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, cwd=REPO)
        assert out.stdout.strip() == "False", out.stderr
    with prepush.only_one(required=True) as again:
        assert again is True


def test_another_checkouts_code_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(str(REPO / name) for name in prepush.PACKAGES))
    assert prepush.imports_this_checkout(Path(sys.executable)) == ""
    for name in ("kazma_core", "kazma_ui"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "__init__.py").write_text("")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    assert "not this checkout" in prepush.imports_this_checkout(Path(sys.executable))


def test_less_free_memory_is_fewer_at_a_time():
    every = list(prepush.PARTS)
    full = prepush.sized(every, False, 64)
    assert full == {"tests": prepush.TEST_PROCESSES, "browser": prepush.BROWSER_PROCESSES, "linux": prepush.LINUX_PROCESSES}
    half = prepush.sized(every, False, 14)
    assert all(2 <= half[p] < full[p] for p in full)
    assert prepush.sized(every, False, 1) == {"tests": 2, "browser": 2, "linux": 2}
    assert prepush.sized(["tests"], False, 14)["tests"] == prepush.TEST_PROCESSES  # the others' share is its own
    assert prepush.sized(["linux"], True, 64)["linux"] == prepush.LINUX_WHOLE_PROCESSES


def test_linux_runs_the_exact_pr_units_even_beyond_the_handoff_budget(monkeypatch, tmp_path):
    import ci_shards
    import fast_test

    changed = ["docs/example.md"]
    near = ["tests/test_upgrade_drill.py", "tests/test_fresh_install_ready.py"]
    gates = ["tests/test_setup_downloads_verified.py"]
    scan = {"near": near, "gates": gates, "browser": ci_shards.e2e_files(), "browser near": [], "unmatched": [],
            "named": {}, "checks": {gates[0]: ["test_a"]}}
    monkeypatch.setattr(prepush, "_scan", lambda *args, **kwargs: scan)
    monkeypatch.setattr(prepush, "changed_files", lambda base: changed)
    monkeypatch.setattr(prepush, "untracked_files", list)
    # Of this checkout as it is now nothing here is asked: with an edit in it each part takes a snapshot of it.
    monkeypatch.setattr(prepush, "tested", lambda: {"commit": "c" * 40, "tree": "d" * 40, "clean": True})
    monkeypatch.setattr(prepush, "lower_priority", lambda: None)
    monkeypatch.setattr(prepush, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(prepush.wt_pytest, "temp_root", lambda: tmp_path)
    monkeypatch.setattr(fast_test, "read_schedule", lambda: None)
    monkeypatch.setattr(ci_shards, "load_table", lambda kind: dict.fromkeys(near, 90))
    seen = {}

    def linux(part, files, processes, whole, quiet):
        seen["linux"] = (files, whole)
        part.ok = True

    def host(part, files, *_):
        seen["tests"] = files
        part.ok = True

    monkeypatch.setattr(prepush, "run_tests", host)
    monkeypatch.setattr(prepush, "run_linux", linux)

    def check(*flags):
        seen.clear()
        args = prepush.parser().parse_args(list(flags))
        assert prepush.run_parts(args, prepush.selected_parts(args)) == 0

    expected = prepush.pr_plan(changed)["unit"]
    assert set(near + gates) < set(expected)  # even all nearby files and gates miss mandatory tests
    check("--only", "linux")
    assert seen["linux"] == (expected, False)
    check("--only", "tests,linux")
    # Here, all of the pull request's plan but the near file the budget left and the rest of
    # the gate's file, and the files CI's own early step names.
    assert set(seen["tests"]) == (set(expected) - {near[1], gates[0]}) | prepush.workflow_tests()["readme-metrics"] | {gates[0] + "::test_a"}
    assert seen["linux"] == (expected, False)
    check("--only", "linux", "--whole")
    assert seen["linux"][1] is True
    changed[:] = ["scripts/prepush.py"]
    assert prepush.pr_plan(changed)["unit"] is None
    check("--only", "linux")
    assert seen["linux"][1] is True


@pytest.mark.parametrize(("changed", "near", "every", "expected"), [
    (("kazma-core/kazma_core/x_api/client.py",), False, False, ["tests/e2e/test_d.py"]),
    (("kazma-ui/kazma_ui/static/js/chat.js",), False, False, ["tests/e2e/test_d.py"]),
    (("tests/e2e/conftest.py",), False, False, ["tests/e2e/test_d.py"]),
    (("kazma-core/kazma_core/x_api/client.py",), False, True, ["tests/e2e/test_c.py", "tests/e2e/test_d.py"]),
    (("kazma-ui/kazma_ui/static/js/chat.js",), True, False, ["tests/e2e/test_d.py"]),
])
def test_every_browser_only_on_explicit_request(
        monkeypatch, tmp_path, capsys, changed, near, every, expected):
    seen: dict[str, list[str]] = {}

    def run(part, files, *_):
        seen["browser"] = files
        part.ok = True

    assert _run_main(monkeypatch, tmp_path, changed=changed, near=near, all_browsers=every, browser=run) == 0
    assert seen["browser"] == expected
    said = "--all-browsers for every file" in capsys.readouterr().out
    assert said == (len(expected) == 1)


def test_the_register_gates_that_turned_main_red_are_in_the_plan():
    """Each turned main's CI red in the week of 2026-12-07 after a branch passed prepush."""
    gates = set(prepush.plan_files("HEAD", 40, gates=True)["gates"])
    assert {"tests/test_space_matrix.py", "tests/test_feature_grants.py", "tests/test_shipped_config_defaults.py",
            "tests/test_chat_state_spaces.py", "tests/test_x_account_spaces.py", "tests/test_store_registry.py",
            "tests/test_static_gates.py"} <= gates


def test_plan_reuses_only_the_same_inputs_and_defers_heavy_scans(monkeypatch, tmp_path):
    repo = _repo(tmp_path)
    ci = repo / ".github/workflows/ci.yml"
    ci.parent.mkdir(parents=True)
    ci.write_text("  readme-metrics:\n    run: pytest tests/test_early.py\n")
    monkeypatch.setattr(prepush, "REPO", repo)
    monkeypatch.setattr(prepush.wt_pytest, "temp_root", lambda: tmp_path)
    calls = []
    real = prepush.gate_scan.Scan
    monkeypatch.setattr(prepush.gate_scan, "Scan", lambda *args: calls.append("scan") or real(*args))
    test = repo / "tests/test_x.py"
    test.parent.mkdir()
    test.write_text("import kept\n")
    scans = []
    scan = prepush._scan
    monkeypatch.setattr(prepush, "_scan", lambda *args: scans.append(1) or scan(*args))
    assert "tests/test_x.py" in prepush.plan_files("HEAD", 1)["near"]
    prepush.plan_files("HEAD", 2)
    assert len(scans) == 1 and not calls
    test.write_text("import edited\n")
    prepush.plan_files("HEAD", 1)
    subprocess.run(["git", "add", "tests"], cwd=repo, check=True)
    prepush.plan_files("HEAD", 1)
    test.write_text("import new\n")
    prepush.plan_files("HEAD", 1)
    assert len(scans) == 4 and not calls
    assert "tests/test_early.py" in prepush.plan_files("HEAD", 1, gates=True)["here"]
    assert calls == ["scan"]


def _planned(monkeypatch, tmp_path, changed, scan, seconds):
    """plan_files over an invented scan and table; the real MANDATORY and ci.yml."""
    import ci_shards

    monkeypatch.setattr(prepush, "_scan", lambda *args: {"near": [], "gates": [], "browser": [], "browser near": [],
                                                         "unmatched": [], "named": {}, "checks": {}, **scan})
    monkeypatch.setattr(prepush, "changed_files", lambda base: changed)
    monkeypatch.setattr(prepush.wt_pytest, "temp_root", lambda: tmp_path)
    monkeypatch.setattr(ci_shards, "load_table", lambda kind: seconds)
    return {quick: prepush.plan_files("HEAD", 1.5, gates=True, quick=quick) for quick in (False, True)}


def test_the_handoff_runs_every_rule_check_and_quick_only_the_short_files(monkeypatch, tmp_path):
    """The gate that failed most pull requests measures 3.3 s, over the 3.0 the
    handoff allowed, and one nobody had measured was left to CI whatever it took."""
    short, slow, new, near, far = (f"tests/test_x{n}.py" for n in ("short", "slow", "new", "near", "far"))
    unread = "tests/test_xunread.py"
    checks = {short: ["test_a"], slow: ["test_a", "TestB::test_c"], new: ["test_a"], near: ["test_a"], unread: []}
    plans = _planned(monkeypatch, tmp_path, ["docs/a.md"], {"gates": sorted(checks), "checks": checks, "near": [near, far]},
                     {short: 3.0, slow: 3.3, near: 80.0, far: 80.0})
    handoff, quick = plans[False], plans[True]
    chosen = {entry for entry in handoff["here"] if "::" in entry}
    assert chosen == {f"{short}::test_a", f"{slow}::test_a", f"{slow}::TestB::test_c", f"{new}::test_a"}
    whole = prepush.whole_files(handoff["here"])
    assert prepush.MANDATORY | {near, unread} <= whole and near not in {prepush.file_of(e) for e in chosen}
    assert handoff["left"] == [far] and not whole & {short, slow, new}
    assert quick["here"] == [near, f"{short}::test_a"] and quick["left"] == [far]


def test_a_test_that_reads_a_changed_file_is_not_left_to_the_budget(monkeypatch, tmp_path):
    page = "kazma-ui/kazma_ui/static/js/chat.js"
    slow = {f"tests/test_{n}.py": 80.0 for n in "abcd"}
    names = list(slow)
    plans = _planned(monkeypatch, tmp_path, [page], {"near": names, "named": {page: {n: ["test_text"] for n in names[1:3]}}}, slow)
    assert {names[0], *(f"{n}::test_text" for n in names[1:3])} <= set(plans[False]["here"])
    assert plans[False]["left"] == names[1:]  # their other tests are CI's
    assert plans[True]["here"] == names[:1]  # control: the edit loop keeps its budget


def test_a_file_run_in_part_is_still_owed_whole_to_ci(monkeypatch):
    monkeypatch.setattr(prepush, "MANDATORY", {"tests/test_prepush.py"})
    plan = {"changed": [], "near": [], "left": [], "gates": ["tests/test_ci_shards.py"], "browser near": [], "named": {}}
    report = prepush.coverage_plan(plan, prepush.full_plan("x"), ["tests/test_prepush.py", "tests/test_ci_shards.py::test_a"])
    assert report["ci_only"] == ["tests/test_ci_shards.py"]


def test_a_failed_run_of_chosen_tests_is_owed_until_they_run_again_or_are_gone(tmp_path, monkeypatch):
    import ci_shards

    monkeypatch.setattr(prepush, "REPO", tmp_path)
    monkeypatch.setattr(prepush, "LOG_DIR", tmp_path)
    monkeypatch.setattr(ci_shards, "unit_files", lambda: ["tests/test_a.py"])
    monkeypatch.setattr(prepush, "tested", lambda: {"commit": "c" * 40, "tree": "d" * 40})
    monkeypatch.setattr(prepush, "untracked_files", list)
    test = tmp_path / "tests/test_a.py"
    test.parent.mkdir()
    test.write_text("def test_x():\n    pass\nclass TestB:\n    def test_y(self): pass\n")
    owed = ["tests/test_a.py::TestB::test_y", "tests/test_a.py::test_x"]
    _killed("tests", owed)
    assert prepush.previous_failures() == set(owed)
    _run("tests", owed[:1], True)  # less of it answers nothing
    assert prepush.previous_failures() == set(owed)
    _run("tests", ["tests/test_a.py"], True)  # the whole file holds both
    assert not prepush.previous_failures()
    _killed("tests", owed)
    test.write_text("def test_x():\n    pass\n")
    assert prepush.previous_failures() == set(owed[1:])
    _run("tests", owed[1:], True)  # a test that was removed is not demanded for ever
    assert not prepush.previous_failures()


def test_the_default_run_hands_the_plans_files_to_the_tests_part(monkeypatch, tmp_path):
    ran = []

    def tests(part, files, *_):
        ran.append((part.name, files))
        part.ok = True

    assert _run_main(monkeypatch, tmp_path, tests=tests) == _run_main(monkeypatch, tmp_path, quick=True, tests=tests) == 0
    assert ran == [("tests", ["tests/test_a.py", "tests/test_b.py"]), ("quick-tests", ["tests/test_a.py"])]


def test_a_quick_run_leaves_no_report_and_no_mark_but_its_failure_ends_a_passed_one(monkeypatch, tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    receipt, mark = logs / "report.json", logs / f"tests.{'d' * 40}.0.{_GONE}.failed.json"
    result = [True]

    def tests(part, *_):
        part.ok = result[0]

    def parts(name):
        return lambda part, *_: setattr(part, "ok", True)

    monkeypatch.setattr(prepush, "run_commands", parts("ruff"))
    monkeypatch.setattr(prepush, "tested", lambda: {"commit": "c" * 40, "tree": "d" * 40})
    monkeypatch.setattr(prepush, "candidate", lambda base: pytest.fail("a quick run is no handoff"))
    everything = {"tests": tests, "commands": parts("commands")}
    assert _run_main(monkeypatch, tmp_path, quick=True, chosen=["tests", "ruff", "bandit", "readme"], **everything) == 0
    assert not receipt.exists() and not list(logs.glob("*.failed.json"))
    # Beside a handoff: its mark and its report stay.
    receipt.write_text(json.dumps({"candidate": {"tree": "d" * 40}}))
    mark.write_text(json.dumps({"tree": "d" * 40, "scope": ["tests/test_z.py"]}))
    assert _run_main(monkeypatch, tmp_path, quick=True, chosen=["tests", "ruff"], **everything) == 0
    assert receipt.exists() and mark.exists()
    result[0] = False
    assert _run_main(monkeypatch, tmp_path, quick=True, chosen=["tests", "ruff"], **everything) == 1
    assert not receipt.exists() and mark.exists()


def test_a_quick_run_repeats_what_failed_not_the_whole_of_a_failed_handoff(monkeypatch, tmp_path):
    import ci_shards

    monkeypatch.setattr(prepush, "LOG_DIR", tmp_path)
    monkeypatch.setattr(ci_shards, "unit_files", lambda: ["tests/test_a.py", "tests/test_b.py"])
    monkeypatch.setattr(prepush, "tested", lambda: {"commit": "c" * 40, "tree": "d" * 40})
    _killed("tests", ["tests/test_a.py", "tests/test_b.py"])
    (tmp_path / "tests.log").write_text("  FAILED tests/test_a.py::test_a\n")
    assert prepush.previous_failures() == {"tests/test_a.py", "tests/test_b.py"}
    assert prepush.previous_failures(scope=False) == {"tests/test_a.py"}


def test_a_quick_run_never_touches_the_heavy_lock_or_process_table_and_a_handoff_does(monkeypatch):
    seen = []
    monkeypatch.setattr(prepush, "find_python", lambda: Path(sys.executable))
    monkeypatch.setattr(prepush, "prepare_environment", lambda python: None)
    monkeypatch.setattr(prepush, "imports_this_checkout", lambda python: "")
    monkeypatch.setattr(prepush, "run_parts", lambda args, parts: seen.append((parts, args.near_minutes)) or 0)
    monkeypatch.setattr(prepush, "lock_path", lambda: pytest.fail("fast run touched the lock"))
    monkeypatch.setattr(prepush, "other_runs", lambda **kw: pytest.fail("fast run inspected processes"))
    assert prepush.main(["--quick"]) == prepush.main(["--quick", "--near-minutes", "0.5"]) == 0
    assert prepush.main(["--only", "ruff"]) == prepush.main(["--list"]) == 0
    assert seen == [(["tests", "ruff"], 1.5), (["tests", "ruff"], 0.5), (["ruff"], 1.5),
                    (["tests", "ruff", "bandit", "readme"], 1.5)]
    locks = []
    monkeypatch.setattr(prepush, "only_one", lambda required: contextlib.nullcontext(locks.append(required) or True))
    monkeypatch.setattr(prepush, "other_runs", lambda required: ["occupied"] if required else [])
    heavy = ([], ["--commit"], ["--only", "tests"], ["--whole"], ["--only", "linux"], ["--all-browsers"],
             ["--quick", "--near-minutes=5.01"])
    for args in heavy:
        assert prepush.main(args) == 2, args
        assert prepush.is_whole_run(["python", "prepush.py", *args]), args
    assert locks == [True] * len(heavy)
    # A handoff with less than its budget would be another handoff under the same name.
    with pytest.raises(SystemExit, match="--quick"):
        prepush.main(["--near-minutes", "1"])


def test_the_budget_of_the_tests_part_grows_with_what_it_runs(monkeypatch):
    import ci_shards

    monkeypatch.setattr(ci_shards, "load_table", lambda kind: {"a": 9000.0, "b": 1.0, "c": 1.0})
    assert prepush.tests_timeout(["b"], 8) == prepush.TESTS_TIMEOUT
    assert prepush.expected_seconds(["a", "b", "new"], 2) == 4501
    assert prepush.tests_timeout(["a"], 2) == 13500  # two processes, little free memory: no kill at an hour


def test_chosen_tests_are_expected_to_take_their_share_and_may_take_the_whole(monkeypatch, tmp_path):
    import ci_shards

    monkeypatch.setattr(prepush, "REPO", tmp_path)
    (tmp_path / "t.py").write_text("def test_a(): pass\nclass TestB:\n    async def test_b(self): pass\n" + "def test_c(): pass\n" * 2)
    monkeypatch.setattr(ci_shards, "load_table", lambda kind: {"t.py": 8000.0})
    assert prepush.expected_seconds(["t.py::test_a", "t.py::TestB::test_b"], 2) == 2000
    assert prepush.tests_timeout(["t.py::test_a"], 2) == 12000


class _Recorded:
    """``subprocess.Popen``, which ``run``, ``call`` and ``check_output`` start through as well,
    from any thread and any helper. Nothing starts: each start is noted, and the *failing* one ends with 1."""

    def __init__(self, started: list[tuple[str, int]], failing: tuple[str, int] | None) -> None:
        self.started, self.failing, self.lock = started, failing, threading.Lock()

    def __call__(self, cmd, *_, stdout=None, **kw):
        line = cmd if isinstance(cmd, str) else subprocess.list2cmdline(map(str, cmd))
        line = re.sub(r"results-[^\\/ ]+", "results", line)  # a folder of a random name
        with self.lock:
            start = (line, 1 + sum(line == other for other, _ in self.started))
            self.started.append(start)
        failed = start == self.failing
        said = "  FAILED tests/test_a.py::test_x\n1 failed in 1s\n" if failed else "4 passed in 1s\n"
        if hasattr(stdout, "write"):
            stdout.write(said.encode())
        answer = said if kw.get("text") or kw.get("encoding") else said.encode()
        process = SimpleNamespace(args=cmd, pid=0, returncode=int(failed), stdin=None, stdout=None, stderr=None, kill=lambda: None,
                                  communicate=lambda *_, **__: (answer, answer[:0]), wait=lambda *_, **__: int(failed), poll=lambda: int(failed))
        return _Entered(process)


class _Entered:
    """A process as :class:`_Recorded` gives it: hashable, and a context manager."""

    def __init__(self, process: SimpleNamespace) -> None:
        self.__dict__.update(vars(process))

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None


def _unjudged_pytests(monkeypatch, tmp_path) -> list[str]:
    """The pytests the handoff's tests part starts whose failure, and no other's, leaves the handoff green."""
    real = subprocess.Popen

    def handoff(failing=None):
        started: list[tuple[str, int]] = []
        before = set(threading.enumerate())
        monkeypatch.setattr(subprocess, "Popen", _Recorded(started, failing))
        try:
            code = _run_main(monkeypatch, tmp_path, chosen=["tests"])
            for thread in set(threading.enumerate()) - before:
                thread.join(30)
        finally:
            monkeypatch.setattr(subprocess, "Popen", real)
        return code, [start for start in started if re.search(r"pytest|fast_test", start[0])]

    code, started = handoff()
    assert code == 0 and any("fast_test.py" in line for line, _ in started)
    return [start[0] for start in started if handoff(start)[0] == 0]


def test_the_tests_part_starts_nothing_whose_failure_it_does_not_tell(monkeypatch, tmp_path):
    """A second pytest measured the pace beside the run, on the run's own
    files, and its exit code was dropped: a failure only it saw was lost."""
    assert _unjudged_pytests(monkeypatch, tmp_path) == []


def _helper(command, start):
    start(command)


_PACE = [sys.executable, "-m", "pytest", "tests/test_a.py"]


@pytest.mark.parametrize("start", [
    lambda: threading.Thread(target=subprocess.run, args=(_PACE,)).start(),
    lambda: _helper(_PACE, subprocess.call),
    lambda: _helper(_PACE, lambda command: subprocess.Popen(command)),
    lambda: prepush.run_logged(_PACE, prepush.LOG_DIR / "pace.log"),
], ids=["a thread's target", "a helper is given the command", "never waited for", "its answer dropped"])
def test_control_a_pytest_nobody_judges_is_found_however_it_is_started(monkeypatch, tmp_path, start):
    """Reading the source for a dropped result (below) finds none of these."""
    monkeypatch.setattr(prepush, "say_pace", lambda *_: start())
    unjudged = _unjudged_pytests(monkeypatch, tmp_path)
    assert len(unjudged) == 1 and unjudged[0].endswith("-m pytest tests/test_a.py"), unjudged


def _reads_text_by_the_systems_code_page(source: str) -> list[int]:
    """The lines that start a child and read its output as text without naming the encoding."""
    import ast

    found = []
    for node in ast.walk(ast.parse(source)):
        given = {word.arg: word.value for word in node.keywords} if isinstance(node, ast.Call) else {}
        if any(getattr(given.get(word), "value", False) is True for word in ("text", "universal_newlines")) and "encoding" not in given:
            found.append(node.lineno)
    return found


@pytest.mark.parametrize("name", ["scripts/prepush.py", "tests/test_prepush.py", "tests/test_gate_scan.py"])
def test_what_a_child_says_is_never_read_by_the_systems_code_page(name):
    """git answers in UTF-8. Read by Windows' code page, a branch with an Arabic name left no output at
    all, only where the runner starts pytest: wt_pytest.py starts it in UTF-8 mode."""
    assert _reads_text_by_the_systems_code_page((REPO / name).read_text(encoding="utf-8")) == []
    # Control: as they were read, and as they are.
    assert _reads_text_by_the_systems_code_page("import subprocess\nsubprocess.run(['git'], text=True)\n") == [2]
    assert not _reads_text_by_the_systems_code_page("subprocess.run(['git'], text=True, encoding='utf-8')\nsubprocess.run(['git'])\n")


_STARTERS = {"run_logged", "run_pytest", "run", "call", "Popen"}


def _dropped_pytests(source: str) -> list[str]:
    """Statements that start a pytest and keep nothing of how it ended."""
    import ast

    def exit_kept(node):
        if isinstance(node, ast.Expr):
            return False
        target = node.targets[0]
        first = target.elts[0] if isinstance(target, ast.Tuple) else target
        return not (isinstance(first, ast.Name) and first.id == "_")

    dropped = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, (ast.Expr, ast.Assign)) or not isinstance(node.value, ast.Call) or exit_kept(node):
            continue
        called, text = node.value.func, ast.unparse(node)
        if getattr(called, "id", getattr(called, "attr", "")) in _STARTERS and ("pytest" in text or "fast_test.py" in text):
            dropped.append(text)
    return dropped


def test_no_statement_of_the_handoff_drops_a_pytests_result():
    assert _dropped_pytests((REPO / "scripts/prepush.py").read_text(encoding="utf-8")) == []
    # Control: as the second pytest was started, and as the run itself is.
    assert _dropped_pytests('def f():\n    run_logged([py, str(REPO / "scripts/wt_pytest.py"), *files], log)\n')
    assert _dropped_pytests('subprocess.run([py, "-m", "pytest", name])\n')
    assert _dropped_pytests('_, log = run_logged([py, "scripts/fast_test.py"], log)\n')
    assert not _dropped_pytests('code, output = run_logged([py, "scripts/fast_test.py"], log)\nprint("pytest")\n')


def _write_results(folder: Path, name: str, took: dict[str, float], *, of: int = 1) -> None:
    """What a process of the run has written: one test ended in each file of
    *took*, of the *of* tests the file holds."""
    lines = [{"collected": dict.fromkeys([*took, "tests/test_z.py"], of)}]
    for file, seconds in took.items():
        lines += [{"start": f"{file}::t", "limit": 120.0, "at": 1.0},
                  {"test": f"{file}::t", "outcomes": ["passed"], "seconds": seconds}]
    lines.append({"start": "tests/test_z.py::t", "limit": 120.0, "at": 1.0})
    (folder / name).write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="ascii")


def test_the_pace_is_that_of_what_the_run_has_done(tmp_path):
    table = {"tests/test_long.py": 100.0, **{f"tests/test_{n}.py": 5.0 for n in "abcd"}}
    entries = [*table, "tests/test_part.py::test_x", "tests/test_new.py"]
    _write_results(tmp_path, "1.jsonl", {"tests/test_a.py": 20.0, "tests/test_new.py": 900.0})
    _write_results(tmp_path, "2.jsonl", {"tests/test_b.py": 10.0, "tests/test_part.py": 900.0})
    (tmp_path / "3.jsonl").write_text('{"collecting": "tests/test_c.py"}\n{"coll', encoding="ascii")  # just started
    so_far = prepush.progress(tmp_path)
    assert so_far == {"tests/test_a.py": (1.0, 20.0), "tests/test_new.py": (1.0, 900.0),
                      "tests/test_b.py": (1.0, 10.0), "tests/test_part.py": (1.0, 900.0)}
    assert prepush.pace_of(entries, so_far, table) == 0.0, "two short files speak for nobody"
    _write_results(tmp_path, "3.jsonl", {"tests/test_c.py": 30.0})
    # Four times: neither a file CI never measured nor a part of one counts.
    assert prepush.pace_of(entries, prepush.progress(tmp_path), table) == 4.0
    # A file under way counts by its share: a tenth of 100 s took 90.
    _write_results(tmp_path, "4.jsonl", {"tests/test_long.py": 90.0}, of=10)
    assert prepush.progress(tmp_path)["tests/test_long.py"] == (0.1, 90.0)
    assert prepush.pace_of(entries, prepush.progress(tmp_path), table) == 150.0 / 25.0
    # Its process died and it ran again: that run speaks for it, not both.
    _write_results(tmp_path, "5.jsonl", {"tests/test_long.py": 350.0})
    assert prepush.pace_of(entries, prepush.progress(tmp_path), table) == 410.0 / 115.0
    # Controls: a run of which that is a small part, and one long file.
    assert prepush.pace_of([*entries, "big"], prepush.progress(tmp_path), {**table, "big": 9000.0}) == 0.0
    assert prepush.pace_of(entries, {"tests/test_long.py": (1.0, 400.0)}, table) == 0.0


def test_the_pace_is_said_once_while_the_run_goes_on_or_never(monkeypatch, tmp_path, capsys):
    import ci_shards

    files = [f"tests/test_{n}.py" for n in "abcd"]
    monkeypatch.setattr(ci_shards, "load_table", lambda kind: dict.fromkeys(files, 5.0))
    monkeypatch.setattr(prepush, "LOG_DIR", tmp_path)
    monkeypatch.setattr(prepush, "PACE_LOOK", 0.01)
    monkeypatch.setattr(prepush, "expected_seconds", lambda entries, processes, **kw: 600.0)
    say, said = prepush.say_pace, []
    looked = threading.Event()

    def say_pace(*args):
        said.append(say(*args))
        looked.set()

    monkeypatch.setattr(prepush, "say_pace", say_pace)

    def run_with(finished):
        looked.clear()

        def run(cmd, log, **kw):
            _write_results(Path(_flag(cmd, "--results-dir")), "1.jsonl", dict.fromkeys(finished, 20.0))
            if len(finished) > 2:
                assert looked.wait(60), "the run ended before anyone looked"
            return 0, "[fast-test] TOTALS in 1s: 3 passed\n"

        monkeypatch.setattr(prepush, "run_logged", run)
        part = prepush.Part("quick-tests")
        prepush.run_tests(part, files, 4)
        assert part.ok and not list(tmp_path.glob("*-results-*")), "the results folder is the run's own"
        return capsys.readouterr().out

    assert run_with(files[:3]) == ("[prepush] quick-tests: this machine takes 4.0 times CI's time now, so about 40 minutes in all\n")
    # Control: too little was done when the run ended, and nothing is guessed.
    assert run_with(files[:2]) == "" and said == [4.0, 0.0]


def test_what_start_up_cost_is_in_the_minutes(monkeypatch, tmp_path, capsys):
    """Ten minutes in, two processes have run two minutes of tests: the nine
    they lost come on top of what is expected."""
    import ci_shards

    files = [f"tests/test_{n}.py" for n in "abcd"]
    monkeypatch.setattr(ci_shards, "load_table", lambda kind: dict.fromkeys(files, 30.0))
    monkeypatch.setattr(prepush, "PACE_LOOK", 0.0)
    monkeypatch.setattr(prepush, "expected_seconds", lambda entries, processes, **kw: 600.0)
    clock = iter([0.0, 600.0])
    monkeypatch.setattr(prepush, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    _write_results(tmp_path, "1.jsonl", dict.fromkeys(files, 30.0))
    assert prepush.say_pace(prepush.Part("tests"), files, 2, tmp_path, threading.Event()) == 1.0
    assert capsys.readouterr().out.endswith("so about 19 minutes in all\n")


# ── a changed file nobody names, and why a check was added ───────────────

@pytest.mark.parametrize("name", [
    "kazma-ui/kazma_ui/i18n/new_words.json", "kazma-core/kazma_core/prompts/system.md", "kazma-core/kazma_core/prompts/a.txt",
    "kazma-core/kazma_core/db/schema.sql", "kazma-skills/kazma_skills/native/planted/skill_manifest.yaml",
    "kazma-core/kazma_core/agent_skills/bundled/planted/SKILL.md", "kazma-core/kazma_core/added.py",
])
def test_a_product_file_no_test_names_runs_everything_whatever_its_kind(name):
    unmatched = prepush.unmatched_files([name], [name], ["tests"])
    assert unmatched == [name]
    plan = prepush.pr_plan([], scan=_empty_scan(unmatched))
    assert plan["unit"] is plan["e2e"] is None and name in plan["reason"]


@pytest.mark.parametrize("name,every_browser", [
    ("kazma-ui/kazma_ui/static/css/added.css", True),
    ("kazma-ui/kazma_ui/static/fonts/added.woff2", True),
    ("kazma-tui/README.md", False),
    ("kazma-ui/kazma_ui/static/vendor/x/LICENSE", False),
    ("kazma-core/kazma_core/documents/assets/fonts/OFL.txt", False),
    ("docs/docs/guide/added.md", False),
    ("changelog.d/added.md", False),
    ("examples/data.json", False),
])
def test_control_words_and_pages_do_not_run_every_unit_test(name, every_browser):
    plan = prepush.pr_plan([], scan=_empty_scan(prepush.unmatched_files([name], [name], ["tests"])))
    assert plan["unit"] and (plan["e2e"] is None) is every_browser


def test_a_served_file_some_unit_test_names_needs_no_browser_but_a_page_does():
    icon, page = "kazma-ui/kazma_ui/static/img/icon.png", "kazma-ui/kazma_ui/templates/page.html"
    assert prepush.unmatched_files([], [icon, page], ["tests"]) == [page]


def test_the_scan_finds_a_planted_catalog_that_nothing_names(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(prepush, "REPO", repo)
    test = repo / "tests/test_x.py"
    test.parent.mkdir()
    test.write_text('WORDS = "kazma_ui/i18n/named.json"\n')
    named, alone = ("kazma-ui/kazma_ui/i18n/named.json", "kazma-ui/kazma_ui/i18n/alone.json")
    test.write_text(test.read_text() + "def test_words():\n    open(WORDS)\ndef test_other():\n    pass\n")
    scan = prepush._scan(["tests"], [named, alone, "kazma-ui/README.md"], True)
    assert scan["near"] == ["tests/test_x.py"] and scan["named"] == {named: {"tests/test_x.py": ["test_words"]}}
    assert scan["unmatched"] == [alone]


def _empty_scan(unmatched):
    import ci_shards

    return {"near": [], "gates": [], "browser": ci_shards.e2e_files(), "browser near": [], "unmatched": unmatched, "named": {}}


def test_a_submitter_is_told_which_change_added_which_check():
    changed = ["scripts/ci_shards.py", "scripts/wt_pytest.py", "docs/agents/x.md", "kazma-ui/kazma_ui/static/js/chat.js"]
    plan = {"changed": changed, "gates": ["tests/test_gate.py"],
            "named": {changed[3]: {f"tests/test_{n}.py": ["test_x"] for n in "abcd"},
                      "docs/agents/x.md": {"tests/test_static_gates.py": ["test_x"]}}}
    selection = {"unit": None, "e2e": None, "reason": "shared test helper: tests/_x.py"}
    lines = prepush.why(plan, selection)
    assert lines == [
        "scripts/ci_shards.py (and 1 more) changed -> tests/test_install_edits_refused.py, tests/test_script_stream_errors_gate.py",
        "docs/agents/x.md changed -> tests/test_agents_md_names.py, tests/test_agents_md_split.py",
        "kazma-ui/kazma_ui/static/js/chat.js changed -> the tests that read it in 4 files: tests/test_a.py, tests/test_b.py, tests/test_c.py...",
        "CI runs every test -> shared test helper: tests/_x.py"]
    assert "tests/test_d.py" in prepush.why(plan, selection, most=None)[2]
    assert prepush.why(plan, selection, most=1)[1] == "2 more rules (--list says them all)"
    assert not any("read it" in line for line in prepush.why(plan, None, quick=True))
    assert prepush.why({"changed": ["docs/a.md"], "gates": [], "named": {}}, {"unit": [], "e2e": []}) == []


@pytest.mark.parametrize("name", ["scripts/postgres_suite.py", "scripts/postgres_suite_part.py",
                                  "scripts/postgres_suite_inventory.json"])
def test_the_postgres_runners_companions_select_its_jobs_and_tests(name):
    """The plugin and the inventory decide what those jobs run, as the runner does."""
    jobs = prepush.specialists([name], [], prepush.workflow_tests())
    assert all(jobs[job] for job in ("postgres", "pgvector", "second-lock-pgvector", "recovery-drills")), jobs
    assert not prepush.specialists(["scripts/postgres.txt"], [], prepush.workflow_tests())["postgres"]
    assert {"tests/test_postgres_suite.py", "tests/test_kazmas_own_database.py"} <= prepush.required_local([name])


def test_every_path_rule_names_tests_that_exist():
    for _rule, tests in prepush.PATH_RULES:
        assert all((REPO / name).is_file() for name in tests), tests


# ── the push ─────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def clones(tmp_path_factory) -> Path:
    """``one``: a clone whose ``feature`` is one commit past its ``origin/main``; ``two``: the same with a worktree
    beside it. Made once: some 130 tests need one, and a start of git took a busy PC a quarter of a second."""
    made = tmp_path_factory.mktemp("clones")
    root = made / "one"
    root.mkdir()
    repo, origin = _repo(root), root / "origin.git"
    git = _git_in(repo)
    git("init", "-q", "--bare", str(origin))
    (repo / ".gitignore").write_text("secret.env\n.pytest-tmp/\n__pycache__/\n")
    (repo / "scripts").mkdir()
    for name in ("prepush.py", "gate_scan.py", "wt_pytest.py"):
        (repo / "scripts" / name).write_bytes((REPO / "scripts" / name).read_bytes())
    git("add", "-A")
    git("commit", "-qm", "three")
    git("remote", "add", "origin", str(origin))
    git("push", "-q", "origin", "main")
    git("checkout", "-qb", "feature")
    (repo / "kept.py").write_text("x = 3\n")
    git("commit", "-qam", "feature")
    _clone(root, made / "two")
    _git_in(made / "two/repo")("worktree", "add", "-q", "--detach", str(made / "two/other"), "HEAD")
    return made


def _git_in(folder: Path) -> Callable[..., str]:
    def git(*args, cwd=folder):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@localhost", *args], cwd=cwd, check=True,
                              capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.strip()
    return git


def _clone(made: Path, here: Path) -> None:
    """A copy of *made* with its own paths: git keeps those of a remote and of a worktree whole."""
    shutil.copytree(made, here, dirs_exist_ok=True)
    for file in ("repo/.git/config", "repo/.git/worktrees/other/gitdir", "other/.git"):
        if (here / file).is_file():
            text = (here / file).read_text(encoding="utf-8")
            for old, new in ((str(made), str(here)), (made.as_posix(), here.as_posix())):
                text = text.replace(old.replace("\\", "\\\\"), new.replace("\\", "\\\\")).replace(old, new)
            (here / file).unlink()  # git hides a worktree's .git on Windows, which refuses to write over a hidden file
            (here / file).write_text(text, encoding="utf-8", newline="\n")


@pytest.fixture
def pushed(request, clones, tmp_path, monkeypatch):
    """The clone, and a way to leave the report a handoff would."""
    repo = tmp_path / "repo"
    _clone(clones / ("two" if "two" in request.fixturenames else "one"), tmp_path)
    monkeypatch.setattr(prepush, "REPO", repo)
    monkeypatch.setattr(prepush, "LOG_DIR", repo / ".pytest-tmp" / "prepush")

    def report(folder=None, **change):
        body = {"candidate": prepush.candidate("origin/main"), "result": "ready for CI", "unaccounted": [],
                "parts": {name: {"ok": True} for name in prepush.DEFAULT_PARTS}, **change}
        folder = folder or prepush.LOG_DIR
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "report.json").write_text(json.dumps(body))
    return _git_in(repo), repo, report


def _pushing(*refs, remote="origin", address=None):
    """What git gives the hook for *refs*: (commit, remote ref) each."""
    return prepush.verify_push("origin/main", remote, [f"refs/heads/x {commit} {ref} {'0' * 40}\n" for commit, ref in refs], address)


def test_a_push_needs_a_passing_report_of_that_very_commit(pushed, capsys):
    git, repo, report = pushed
    commit = git("rev-parse", "HEAD")

    def push(said=""):
        code = _pushing((commit, "refs/heads/feature"))
        out = capsys.readouterr().out
        assert (code == 1) == bool(said) and said in out and out.count("\n") == code, out
        assert not said or ("push of feature refused" in out and "run python scripts/prepush.py" in out.lower())

    push("no handoff has passed")
    report(result="failed")
    push("did not pass")
    report(parts={"tests": {"ok": True}, "ruff": {"ok": True}})
    push("no report this version can read")  # an older handoff, without bandit and the README checks
    report()
    push()
    # Edits after the commit was tested are not pushed, and do not matter.
    (repo / "kept.py").write_text("x = 4\n")
    push()
    mark = prepush.LOG_DIR / f"browser.{git('rev-parse', commit + '^{tree}')}.0.{_GONE}.failed.json"
    mark.write_text("[]")
    push("failed or was interrupted")
    mark.unlink()
    git("commit", "-qam", "later")
    push()  # git names the commit pushed, wherever HEAD is
    commit = git("rev-parse", "HEAD")
    push("the last handoff tested")
    (repo / "kept.py").write_text("x = 5\n")
    report()
    push("changes that are not in the commit")


def test_every_branch_of_one_push_is_checked_and_a_tag_or_a_deletion_is_not(pushed, capsys):
    """pre-commit's push stage reads git's list and hands on the first ref alone: a second branch went unchecked."""
    git, repo, report = pushed
    report()
    good = git("rev-parse", "HEAD")
    (repo / "kept.py").write_text("x = 7\n")
    git("commit", "-qam", "untested")
    bad = git("rev-parse", "HEAD")
    assert _pushing((good, "refs/heads/a")) == 0
    assert _pushing((good, "refs/heads/a"), (bad, "refs/heads/b"), (bad, "refs/heads/c")) == 1
    out = capsys.readouterr().out
    assert "push of b refused" in out and "push of c refused" in out and "push of a" not in out
    assert _pushing((bad, "refs/tags/v1"), ("0" * 40, "refs/heads/gone")) == 0
    assert _pushing((git("rev-parse", "origin/main"), "refs/heads/new")) == 0  # main has it
    git("push", "-q", "--no-verify", "origin", "HEAD:refs/heads/already")
    assert _pushing((bad, "refs/heads/again")) == 0  # the remote has it: only the name is new
    assert _pushing((bad, "refs/heads/again"), remote="other") == 1


def test_a_branch_older_than_the_check_is_told_and_let_through(pushed, capsys):
    """Older by its history: main's own commit before the check, and a branch cut there that went on."""
    git, repo, _report = pushed
    git("checkout", "-qb", "old", "origin/main~1")
    for text in ("x = 1\n", "x = 2\n"):
        (repo / "scripts").mkdir(exist_ok=True)
        (repo / "scripts/prepush.py").write_text(text)
        git("add", "scripts")
        git("commit", "-qm", "as it was")
        assert _pushing((git("rev-parse", "HEAD"), "refs/heads/old")) == 0
        assert "older than the push check" in capsys.readouterr().out
    # Once it takes main in, it has the check, whichever side's file it keeps.
    git("merge", "-q", "-s", "ours", "--no-edit", "origin/main")
    assert (repo / "scripts/prepush.py").read_text() == "x = 2\n"
    assert _pushing((git("rev-parse", "HEAD"), "refs/heads/old")) == 1
    assert "no handoff has passed" in capsys.readouterr().out


@pytest.mark.parametrize("how", ["renamed flag", "removed file", "moved file"])
def test_a_commit_that_drops_the_check_does_not_exempt_itself(pushed, capsys, how):
    git, repo, report = pushed
    script = repo / "scripts/prepush.py"
    if how == "renamed flag":
        script.write_text(script.read_text(encoding="utf-8").replace("--verify-push", "--judge"), encoding="utf-8")
    elif how == "removed file":
        script.unlink()
    else:
        git("mv", "scripts/prepush.py", "scripts/handoff.py")
    git("commit", "-qam", how)
    push = (git("rev-parse", "HEAD"), "refs/heads/feature")
    assert _pushing(push) == 1
    assert "no handoff has passed" in capsys.readouterr().out
    report()
    assert _pushing(push) == 0


def test_what_git_cannot_say_about_a_commits_age_refuses_and_tells_the_way_on(pushed, tmp_path, monkeypatch, capsys):
    git, repo, _report = pushed
    git("checkout", "-qb", "old", "origin/main~1")
    (repo / "kept.py").write_text("x = 5\n")
    git("commit", "-qam", "old work")
    push = (git("rev-parse", "HEAD"), "refs/heads/old")
    assert _pushing(push) == 0  # control: git can say
    capsys.readouterr()
    real = prepush.subprocess.run

    def broken(cmd, *args, **kw):
        if cmd[:2] in (["git", "log"], ["git", "grep"]):
            return subprocess.CompletedProcess(cmd, 128, b"", b"fatal: unable to read tree")
        return real(cmd, *args, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(prepush.subprocess, "run", broken)
        assert _pushing(push) == 1
    said = capsys.readouterr().out
    assert "could not tell whether" in said and "unable to read tree" in said and "git fetch" in said
    # A shallow clone holds no history to prove it by.
    shallow = tmp_path / "shallow"
    git("push", "-q", "--no-verify", "origin", "old")
    git("clone", "-q", "--depth", "2", "--no-single-branch", (tmp_path / "origin.git").as_uri(), str(shallow))
    git("checkout", "-q", "old", cwd=shallow)
    git("commit", "-q", "--allow-empty", "-m", "more", cwd=shallow)
    monkeypatch.setattr(prepush, "REPO", shallow)
    assert prepush.push_problem("origin/old~1", git("rev-parse", "HEAD", cwd=shallow), "origin").endswith(
        "run git fetch --unshallow, then push again")


def test_a_base_git_does_not_know_refuses_and_says_what_to_run(pushed, capsys):
    git, _repo, report = pushed
    report()
    git("update-ref", "-d", "refs/remotes/origin/main")
    assert _pushing((git("rev-parse", "HEAD"), "refs/heads/feature")) == 1
    assert "git fetch" in capsys.readouterr().out


def test_a_refusal_says_one_thing_to_do(pushed, monkeypatch, capsys):
    """After "run it again (--only browser)" stood "Run python scripts/prepush.py", which refuses to start then."""
    git, _repo, _report = pushed
    push = (git("rev-parse", "HEAD"), "refs/heads/feature")
    part = prepush.Part("browser")
    prepush.LOG_DIR.mkdir(parents=True, exist_ok=True)
    prepush.start_check(part, ["tests/e2e/test_a.py"])
    prepush.finish_check(part, passed=False)
    for refused in (lambda: _pushing(push), lambda: prepush.verify_report("origin/main")):
        capsys.readouterr()
        assert refused() == 1
        said = capsys.readouterr().out
        assert "--only browser" in said and said.lower().count("run python scripts/prepush.py") == 1, said
        assert said.rstrip().endswith("run python scripts/prepush.py --only browser"), said
    monkeypatch.setattr(prepush, "has_push_check", lambda commit: (_ for _ in ()).throw(RuntimeError("cut short; run git fetch --unshallow")))
    assert _pushing(push) == 1 and "prepush.py" not in capsys.readouterr().out
    # Control: a reason that names nothing to run gets the one remedy.
    assert prepush.with_remedy("no handoff has passed for abc") == (
        "no handoff has passed for abc. Run python scripts/prepush.py on the commit you push")


def test_the_last_line_the_hook_and_verify_report_measure_from_the_same_place(pushed, monkeypatch, capsys):
    """The last line asked with the handoff's own --base, and without the remote the hook is given."""
    git, _repo, _report = pushed
    commit = git("rev-parse", "HEAD")

    def answers(*flags):
        code = _prepush(monkeypatch, *flags)
        last = capsys.readouterr().out.strip().splitlines()[-1]
        assert ("NOT READY" in last) == (code == 1), last
        hook = _pushing((commit, "refs/heads/another-name"))
        assert prepush.verify_report("origin/main") == hook
        capsys.readouterr()
        return code, hook, last

    code, hook, last = answers("--base", "HEAD")  # the change is empty from there, and nothing of it ran
    assert code == hook == 1 and "measured from another base" in last
    assert answers()[:2] == (0, 0)
    # A commit the remote has under another name: only the name is new, whatever failed on its files here.
    git("push", "-q", "origin", "HEAD:refs/heads/alias")
    _run("browser", [A], False)
    assert answers()[:2] == (0, 0)
    # Control: one it does not have.
    git("commit", "-q", "--allow-empty", "-m", "same files")
    commit = git("rev-parse", "HEAD")
    assert _prepush(monkeypatch) == 1 and _pushing((commit, "refs/heads/feature")) == 1


def test_every_way_to_name_the_remote_gets_one_answer(pushed, tmp_path, monkeypatch, capsys):
    """HEAD was on origin, and nothing had passed: by the remote's name it was let through, by its address refused."""
    git, _repo, _report = pushed
    commit = git("rev-parse", "HEAD")
    fork = tmp_path / "fork.git"
    git("init", "-q", "--bare", str(fork))
    git("remote", "add", "fork", str(fork))
    address = git("remote", "get-url", "origin")

    def answers(remote):
        capsys.readouterr()
        hook = _pushing((commit, "refs/heads/new"), remote=remote)
        refused = capsys.readouterr().out
        assert prepush.verify_report("origin/main", remote) == hook, remote
        return hook, refused

    git("push", "-q", "origin", "HEAD:refs/heads/feature")
    for remote in ("origin", address):
        assert answers(remote)[0] == 0, remote
    # In other words it may be another place: nothing here shows it is the same.
    for remote in (address + "/", address.removesuffix(".git")):
        code, said = answers(remote)
        assert code == 1 and "is not known here" in said, remote
    # Another remote does not have it, by name or by address.
    for remote in ("fork", str(fork)):
        code, said = answers(remote)
        assert code == 1 and "no handoff has passed" in said and "is not known here" not in said
    git("push", "-q", "fork", "HEAD:refs/heads/feature")
    git("fetch", "-q", "fork")
    assert answers("fork")[0] == answers(str(fork))[0] == 0
    # An address nobody here knows: what it has is not known, and that is said.
    code, said = answers("https://somebody:hidden@example.test/other.git")
    assert code == 1 and "what https://example.test/other.git has already is not known here" in said and "hidden" not in said
    # The handoff's last line says for which remote it speaks.
    capsys.readouterr()
    assert _prepush(monkeypatch) == 0
    assert capsys.readouterr().out.strip().endswith(f"a push of {commit[:9]} to origin is clear")
    assert prepush.parser().parse_args(["--verify-report"]).verify_report == ""
    assert prepush.parser().parse_args(["--verify-report", "fork"]).verify_report == "fork"


@pytest.mark.parametrize("how", ["pushurl", "pushInsteadOf", "two addresses", "another remote pushes there", "a new address"])
def test_what_was_fetched_is_no_evidence_of_another_place(pushed, tmp_path, capsys, how):
    """origin's push address was another, empty repository. What origin's history had was taken for its content,
    and a commit with a recorded failure went there unasked."""
    git, _repo, _report = pushed
    commit = git("rev-parse", "HEAD")
    git("push", "-q", "origin", "HEAD:refs/heads/feature")
    fetched, empty = git("remote", "get-url", "origin"), tmp_path / "elsewhere/origin.git"
    empty.parent.mkdir()
    git("init", "-q", "--bare", str(empty))
    assert _pushing((commit, "refs/heads/new"), address=fetched) == 0
    _run("browser", [A], False)
    assert _pushing((commit, "refs/heads/new"), address=fetched) == 0  # it is there already, whatever failed
    addresses = [str(empty)]
    if how == "pushurl":
        git("remote", "set-url", "--push", "origin", str(empty))
    elif how == "pushInsteadOf":
        git("config", f"url.{empty}.pushInsteadOf", fetched)
    elif how == "two addresses":
        git("remote", "set-url", "--add", "--push", "origin", fetched)
        git("remote", "set-url", "--add", "--push", "origin", str(empty))
        addresses.append(fetched)
    elif how == "another remote pushes there":
        git("remote", "add", "mirror", str(empty))
        git("remote", "set-url", "--push", "mirror", fetched)
        addresses = [fetched]
    else:
        addresses = [str(empty)]  # git was told another as the hook was asked
    capsys.readouterr()
    for address in addresses:
        for remote in {"origin", address}:
            for main in (commit, git("rev-parse", "origin/main")):  # main's own commits are origin's as well
                assert _pushing((main, "refs/heads/new"), remote=remote, address=address) == 1, (remote, address)
        assert "is not known here" in capsys.readouterr().out
    if how != "a new address":
        assert prepush.verify_report("origin/main", "origin") == 1


def test_git_gives_the_hook_the_address_it_pushes_to(pushed, tmp_path):
    """The hook as git runs it: the remote's name is not all of it."""
    git, repo, _report = pushed
    seen = tmp_path / "seen.txt"
    text = prepush.hook_text(sys.executable)
    assert text.rstrip().endswith('--verify-push "$1" "$2"')
    prepush.hook_path().parent.mkdir(exist_ok=True)
    prepush.hook_path().write_text(f'#!/bin/sh\nprintf "%s|%s" "$1" "$2" > {seen.as_posix()!r}\n', newline="\n")
    prepush.hook_path().chmod(0o755)
    other = tmp_path / "other.git"
    git("init", "-q", "--bare", str(other))
    git("remote", "set-url", "--push", "origin", str(other))
    git("push", "-q", "origin", "HEAD:refs/heads/x")
    assert seen.read_text() == f"origin|{other}"
    assert prepush.parser().parse_args(["--verify-push", "origin", "there"]).verify_push == ["origin", "there"]


def test_verify_report_and_the_hook_give_one_answer_about_every_commit(pushed, monkeypatch, capsys):
    """HEAD already on the base: the hook had nothing to ask, and --verify-report said no handoff had passed."""
    git, repo, report = pushed

    def both(base):
        commit = git("rev-parse", "HEAD")
        hook = prepush.verify_push(base, "origin", [f"refs/heads/x {commit} refs/heads/feature {'0' * 40}\n"])
        assert prepush.verify_report(base, "origin") == hook, capsys.readouterr().out
        return hook

    assert both("HEAD") == both("origin/main") == 1  # a commit nobody tested, and a base of one's own is no place that has it
    report()
    assert both("origin/main") == 0
    report(candidate=prepush.candidate("HEAD"))
    assert both("origin/main") == 1  # measured from another base
    with monkeypatch.context() as older:
        older.setattr(prepush, "has_push_check", lambda commit: False)
        assert both("origin/main") == 0
    git("push", "-q", "origin", "HEAD:refs/heads/main")
    assert both("origin/main") == 0  # on the base already
    # The clean worktree is --verify-report's own question, whatever the hook says of the commit.
    (repo / "kept.py").write_text("x = 17\n")
    capsys.readouterr()
    assert prepush.verify_report("origin/main") == 1 and "uncommitted changes" in capsys.readouterr().out


def test_a_line_of_gits_list_is_read_whatever_was_typed_and_never_skipped(pushed, capsys):
    """git hands the hook the source as it was typed: ``HEAD@{1 day ago}`` has spaces, and went unchecked."""
    git, _repo, report = pushed
    commit = git("rev-parse", "HEAD")
    line = f"HEAD@{{1 day ago}} {commit} refs/heads/feature {'0' * 40}\n"
    assert prepush.verify_push("origin/main", "origin", [line]) == 1
    assert "push of feature refused" in capsys.readouterr().out
    assert prepush.verify_push("origin/main", "origin", ["something new\n"]) == 1
    assert "something new" in capsys.readouterr().out
    report()
    assert prepush.verify_push("origin/main", "origin", [line, "\n"]) == 0


def test_main_moving_keeps_a_report_and_another_base_does_not(pushed):
    """Every worktree shares origin/main: bound to its commit, one agent's fetch
    ended every other's result, though the change and its tests were the same."""
    git, repo, report = pushed
    push = (git("rev-parse", "HEAD"), "refs/heads/feature")
    report()
    before = prepush.candidate("origin/main")
    moved = git("commit-tree", "origin/main^{tree}", "-p", "origin/main", "-m", "someone else's")
    git("update-ref", "refs/remotes/origin/main", moved)
    after = prepush.candidate("origin/main")
    assert before["base"] != after["base"] and prepush.same_candidate(before, after)
    assert _pushing(push) == prepush.verify_report("origin/main") == 0
    report(candidate=prepush.candidate("HEAD"))
    assert _pushing(push) == prepush.verify_report("origin/main") == 1
    (repo / "kept.py").write_text("x = 9\n")
    assert not prepush.same_candidate(before, prepush.candidate("origin/main"))


def test_a_report_of_another_worktree_of_the_clone_counts(pushed, tmp_path):
    git, repo, report = pushed
    other = tmp_path / "other"
    git("worktree", "add", "-q", "--detach", str(other), "HEAD")
    push = (git("rev-parse", "HEAD"), "refs/heads/feature")
    assert _pushing(push) == 1
    report(folder=other / ".pytest-tmp" / "prepush")
    assert _pushing(push) == 0
    assert prepush.verify_report("origin/main") == 0  # the hook's own answer


A, B = "tests/e2e/test_a.py", "tests/e2e/test_b.py"
U, V = "tests/test_u.py", "tests/test_v.py"
#: A scope of each part, and a smaller one.
_SCOPES = {"browser": ([A, B], [A]), "tests": ([U, V], [U]), "linux": (None, [U, V])}


@pytest.fixture
def two(pushed, tmp_path, monkeypatch):
    """The clone's checkout (A, with a passed handoff) and a worktree at the same commit (B)."""
    import ci_shards

    monkeypatch.setattr(ci_shards, "e2e_files", lambda: [A, B])
    monkeypatch.setattr(ci_shards, "unit_files", lambda: [U, V])
    git, repo, report = pushed
    other = tmp_path / "other"

    def stand(tree):
        monkeypatch.setattr(prepush, "REPO", tree)
        monkeypatch.setattr(prepush, "LOG_DIR", tree / ".pytest-tmp" / "prepush")
        prepush.LOG_DIR.mkdir(parents=True, exist_ok=True)

    def cleared(tree) -> bool:
        """The hook's answer from *tree*. That --verify-report gives the same has its own tests: asked here
        as well, a file of 256 tests started so many gits that a busy PC ended it at the runner's 900 s."""
        stand(tree)
        return _pushing((git("rev-parse", "HEAD", cwd=tree), "refs/heads/feature")) == 0

    report()
    return SimpleNamespace(git=git, a=repo, b=other, stand=stand, cleared=cleared, report=report)


def _run(name, scope, passed):
    """A part in the checkout stood in. None: still under way."""
    part = prepush.Part(name)
    prepush.start_check(part, scope)
    if passed is not None:
        prepush.finish_check(part, passed=passed)
    return part


#: Whose a planted mark is: a process nobody has.
_GONE = "2147483646-1.000"


def _killed(name, scope):
    """A part whose process ended on the way."""
    path = prepush.failure_file(_run(name, scope, None).mark)
    path.rename(path.with_name(prepush._OWNER.sub(f".{_GONE}.failed.json", path.name)))


def _handoff():
    """What a handoff that passes leaves in the checkout stood in. Its tests part repeats what failed there."""
    owed = sorted(prepush.previous_failures())
    parts = [_run(name, owed if name == "tests" else [], True) for name in prepush.DEFAULT_PARTS]
    prepush.write_report({"candidate": prepush.candidate("origin/main"), "unaccounted": [],
                          "parts": {name: {"ok": True} for name in prepush.DEFAULT_PARTS}}, result="ready for CI")
    prepush.end_earlier(parts)


@pytest.mark.parametrize(("name", "ended"), [("browser", False), ("linux", False), ("tests", False), ("browser", None)],
                         ids=["browser failed", "linux failed", "tests failed", "browser killed"])
def test_a_part_that_failed_here_refuses_the_push_from_here_whoever_passed(two, capsys, name, ended):
    """B's browser part failed on the commit A's handoff passed: B could push it."""
    whole, less = _SCOPES[name]
    assert two.cleared(two.a) and two.cleared(two.b)  # one passing report serves both
    _run(name, whole, ended) if ended is not None else _killed(name, whole)
    capsys.readouterr()
    assert not two.cleared(two.b)
    said = capsys.readouterr().out
    assert said.count(f"{name} failed or was interrupted") == 1 and "python scripts/prepush.py" in said
    assert prepush.verify_report("origin/main") == 1
    # A's own handoff passed, and A is not stopped by what B saw.
    assert two.cleared(two.a)
    two.stand(two.b)
    _run("ruff", [], True)
    _run(name, less, True)
    assert not two.cleared(two.b)
    two.stand(two.b)
    _killed(f"quick-{name}", whole)
    assert not two.cleared(two.b)
    _run(name, whole, True)
    assert two.cleared(two.b) and two.cleared(two.a)


def test_what_only_another_checkout_has_never_stops_this_one(two):
    """The deadlock: B's failure on files that are not in the commit, or from another base, is not A's to clear."""
    two.stand(two.b)
    (two.b / "tests").mkdir()
    (two.b / U).write_text("def test_wip(): assert False\n")  # git does not hold it: what fails with it is not the commit's
    assert prepush.tested()["tree"] != two.git("rev-parse", "HEAD^{tree}")
    _run("tests", [U, V], False)
    _run("browser", [A, B], False)  # --base HEAD~5
    _run("quick-ruff", [], False)
    assert two.cleared(two.a)
    assert not two.git("ls-files", "--others", cwd=two.a) or not list((two.a / ".git").glob("kazma-*"))
    (two.b / U).unlink()
    two.stand(two.b)
    _run("browser", [A, B], True)
    _handoff()
    assert two.cleared(two.b)


def test_a_mark_of_other_files_neither_blocks_nor_speaks_and_theirs_stays(two, capsys):
    two.stand(two.b)
    _run("browser", [A, B], False)
    first = two.git("rev-parse", "HEAD")
    # It commits a repair, and is cleared for that.
    (two.b / "kept.py").write_text("x = 12\n")
    two.git("commit", "-qam", "repair", cwd=two.b)
    capsys.readouterr()
    two.report()
    assert two.cleared(two.b)
    assert "browser" not in capsys.readouterr().out
    _run("browser", [A, B], True)
    assert two.cleared(two.b)
    # The commit before is as it was: failed here, and nothing passed on it.
    two.git("checkout", "-q", first, cwd=two.b)
    assert not two.cleared(two.b)
    _run("browser", [A, B], True)
    assert two.cleared(two.b)


def test_a_failure_is_of_the_files_tested_not_of_the_commit_they_were_edited_from(two):
    two.stand(two.b)
    (two.b / "kept.py").write_text("x = broken\n")
    _run("browser", [A, B], False)
    _run("quick-tests", [U], False)
    push = (two.git("rev-parse", "HEAD"), "refs/heads/feature")
    assert _pushing(push) == 0  # an edit on top of it failed
    two.git("commit", "-qam", "broken", cwd=two.b)
    two.report()
    assert not two.cleared(two.b)  # committed as it failed
    two.git("commit", "-q", "--amend", "-m", "in other words", cwd=two.b)
    two.report()
    assert not two.cleared(two.b)
    # A pass whose files changed under it clears nothing.
    part = _run("browser", [A, B], None)
    (two.b / "kept.py").write_text("x = 13\n")
    prepush.finish_check(part, passed=True)
    two.git("checkout", "-q", "kept.py", cwd=two.b)
    assert not two.cleared(two.b)


def test_a_failed_quick_run_keeps_what_it_ran_until_all_of_it_passes_here(monkeypatch, tmp_path):
    import ci_shards

    def fails(part, *_):
        part.ok = False

    def passes(part, *_):
        part.ok = True

    tree = {"commit": "c" * 40, "tree": "d" * 40}
    monkeypatch.setattr(prepush, "tested", lambda: tree)
    monkeypatch.setattr(ci_shards, "unit_files", lambda: ["tests/test_a.py", "tests/test_b.py"])
    assert _run_main(monkeypatch, tmp_path, quick=True, chosen=["tests", "ruff"], tests=fails, commands=passes) == 1

    def left():
        return [prepush.read_mark(path)["scope"] for part in prepush.PARTS
                for path in prepush.failed_marks(prepush.LOG_DIR, part, tree["tree"])]

    assert left() == [["tests/test_a.py"]] and prepush.previous_failures() == {"tests/test_a.py"}
    for scope in ([], ["tests/test_b.py"], ["tests/test_a.py::test_one"]):
        _run("tests", scope, True)
        assert left() == [["tests/test_a.py"]], scope
    _run("tests", ["tests/test_a.py", "tests/test_b.py"], True)
    assert left() == []


def _locked(monkeypatch, path):
    """Another process holds *path*, as Windows lets it, and does not let go."""
    monkeypatch.setattr(prepush.time, "sleep", lambda seconds: None)
    for name in ("read_text", "unlink", "replace"):
        real = getattr(Path, name)

        def call(self, *args, _real=real, **kw):
            if self == path or path in args:
                raise PermissionError(13, "in use", str(self))
            return _real(self, *args, **kw)

        monkeypatch.setattr(Path, name, call)


#: What a mark or a report may hold after a crash, a bad disk or another tool.
_UNREADABLE = ["", "{", "null", "123", '"browser"', "[5]", "{}", '{"scope": 5, "tree": "../../x"}', "[" * 200_000, "\x00"]


def _prepush(monkeypatch, *flags: str, fails: tuple[str, ...] = (), near: tuple[str, ...] = (), idle: tuple[str, ...] = (),
             does: Callable[..., None] | None = None) -> int:
    """run_parts for *flags* on this checkout. Every part passes but those in *fails*, and those in *idle*, where
    nothing ran; *near* are the browser files near the change."""
    import fast_test

    monkeypatch.setattr(fast_test, "read_schedule", lambda: None)
    monkeypatch.setattr(prepush, "lower_priority", lambda: None)
    monkeypatch.setattr(prepush, "check_changelog", lambda source: None)
    monkeypatch.setattr(prepush, "MANDATORY", set())
    monkeypatch.setattr(prepush, "plan_files", lambda *args, **kw: {
        "changed": [], "near": [], "left": [], "gates": [], "here": ["tests/test_a.py"], "named": {}, "browser": [A, B], "browser near": list(near)})
    monkeypatch.setattr(prepush, "pr_plan", lambda *args, **kw: {"unit": [], "e2e": [], "jobs": {}, "reason": "control"})
    monkeypatch.setattr(prepush, "workflow_tests", lambda: {"unified-turn-lifecycle": set(), "playwright-smoke": set()})
    monkeypatch.setattr(prepush, "ci_commands", lambda *args: [])
    monkeypatch.setattr(prepush, "locked_tool", lambda group, words: words)

    def ends(part, *_):
        part.ok, part.note, part.ran_nothing = part.name not in (*fails, *idle), "1 passed", {}
        part.nothing = part.name in idle

    for name in ("run_tests", "run_commands", "run_linux", "run_browser"):
        monkeypatch.setattr(prepush, name, does or ends)
    args = prepush.parser().parse_args(list(flags))
    return prepush.run_parts(args, prepush.selected_parts(args))


def _passing_handoff(monkeypatch) -> int:
    """A handoff of the default parts, each part passing."""
    return _prepush(monkeypatch)


def _command_in(said: str) -> list[str]:
    """The flags of the one command a refusal names, as somebody copies it."""
    named = re.findall(r"[Rr]un python scripts/prepush\.py((?: --[\w-]+(?: [a-z,]+)?)*)", said)
    assert len(named) == 1, said
    return named[0].replace(" on", "").split()


def test_the_handoffs_last_line_is_what_the_push_hook_would_answer(pushed, monkeypatch, capsys):
    """It said "ready for CI", and the push that followed was refused."""
    git, repo, _report = pushed
    push = (git("rev-parse", "HEAD"), "refs/heads/feature")

    def handoff() -> tuple[int, str, str]:
        capsys.readouterr()
        code = _passing_handoff(monkeypatch)
        said = capsys.readouterr().out
        return code, said, said.strip().splitlines()[-1]

    code, said, last = handoff()
    assert code == 0 and "[prepush] ready for CI." in said and last.startswith("[prepush] all ok")
    assert _pushing(push) == 0
    # The hook refuses these files whatever passed: they are not what the commit holds.
    (repo / "kept.py").write_text("x = 16\n")
    code, said, last = handoff()
    assert code == 1 and "ready for CI" not in said and "all ok" not in said and "FAILED" not in said, said
    assert last.startswith("[prepush] NOT READY") and prepush.push_problem("origin/main", push[0], "") in last, last
    assert _pushing(push) == 1
    # Whatever it is that the hook asks, the handoff asks the same: nothing here knows its reasons.
    git("checkout", "-q", "kept.py")
    with monkeypatch.context() as hook:
        hook.setattr(prepush, "push_problem", lambda base, commit, *_: f"browser failed on {commit[:9]}; run --only browser")
        code, said, last = handoff()
        assert code == 1 and last.endswith(f"browser failed on {push[0][:9]}; run --only browser"), last
        assert _pushing(push) == 1
    # What passed stays passed: once the hook has no more to say, nothing runs again.
    assert _pushing(push) == 0


def test_every_mark_nobody_can_read_refuses_and_raises_nothing(two, monkeypatch):
    two.stand(two.b)
    commit, tree = two.git("rev-parse", "HEAD"), two.git("rev-parse", "HEAD^{tree}")
    whole = {"browser": " --only browser --all-browsers", "linux": " --only linux --whole"}
    for name in ("tests", "browser", "linux", "ruff"):
        for mark in (prepush.LOG_DIR / f"{name}.{tree}.0.{_GONE}.failed.json", prepush.LOG_DIR / f"{name}.unknown.0.{_GONE}.failed.json"):
            for text in _UNREADABLE:
                mark.write_text(text, encoding="utf-8")
                assert prepush.unanswered(commit).endswith(f"run python scripts/prepush.py{whole.get(name, '')}"), (mark, text)
                assert prepush.read_mark(mark) == {"tree": "", "scope": None, "state": "", "held": False}
                prepush.previous_failures()
            with monkeypatch.context() as held:
                _locked(held, mark)
                assert prepush.unanswered(commit)
                prepush.finish_check(prepush.Part(name), passed=True)
                assert prepush.unanswered(commit)
            mark.unlink()
    assert prepush.unanswered(commit) == ""


@pytest.mark.parametrize("kind", ["unknown", "tree"])
def test_what_nobody_can_read_ends_only_with_all_of_the_part(two, kind):
    tree = two.git("rev-parse", "HEAD^{tree}")
    for name in ("tests", "browser", "linux"):
        two.stand(two.b)
        mark = prepush.LOG_DIR / f"{name}.{tree if kind == 'tree' else kind}.0.{_GONE}.failed.json"
        mark.write_text("{")
        _run(name, [], True)
        assert not two.cleared(two.b)
        assert two.cleared(two.a)
        two.stand(two.b)
        if name == "tests":
            _handoff()
        else:
            _run(name, None if name == "linux" else [A, B], True)
        assert two.cleared(two.b)


def test_a_report_nobody_can_read_clears_nothing_and_stops_no_other(two, monkeypatch):
    receipt = two.a / ".pytest-tmp" / "prepush" / "report.json"
    good, commit = receipt.read_text(), two.git("rev-parse", "HEAD")
    start = two.git("rev-parse", "origin/main")
    for text in [*_UNREADABLE, "[]", '{"candidate": 5}', '{"candidate": {"head": null}}']:
        receipt.write_text(text, encoding="utf-8")
        assert prepush.refusal(receipt.parent, commit, start) == "the last handoff left no report this version can read", text
    receipt.write_text(good)
    with monkeypatch.context() as held:
        _locked(held, receipt)
        assert not two.cleared(two.a) and not two.cleared(two.b)
        two.report()  # B's own
        assert two.cleared(two.b) and two.cleared(two.a)


def test_a_handoff_that_cannot_remove_the_last_report_does_not_start(monkeypatch, tmp_path, capsys):
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "report.json").write_text("{}")
    _locked(monkeypatch, logs / "report.json")
    monkeypatch.setattr(prepush, "candidate", lambda base: pytest.fail("it started"))
    assert _run_main(monkeypatch, tmp_path, chosen=list(prepush.DEFAULT_PARTS)) == 1
    assert "could not remove" in capsys.readouterr().out


def test_the_end_of_a_part_and_of_a_handoff_never_raises(two, monkeypatch, capsys):
    """finish_check and write_report run where nothing catches: what they cannot write is said, and clears nothing."""
    two.stand(two.b)
    parts = [_run(name, [], None) for name in ("ruff", "bandit")]
    two.report()

    def refuse(*args, **kw):
        raise PermissionError(13, "in use")

    unlink = Path.unlink
    monkeypatch.setattr(prepush.time, "sleep", lambda seconds: None)
    with monkeypatch.context() as held:
        held.setattr(prepush.os, "listdir", refuse)
        held.setattr(Path, "replace", refuse)
        held.setattr(Path, "unlink", lambda self, **kw: refuse() if self.name.endswith(".failed.json") else unlink(self, **kw))
        for part, passed in zip(parts, (True, False), strict=True):
            prepush.finish_check(part, passed=passed)
        prepush.write_report({"candidate": prepush.candidate("origin/main")}, result="ready for CI")
    assert capsys.readouterr().out.count("could not") == 3
    assert not list(prepush.LOG_DIR.glob("*.tmp")) and not two.cleared(two.b)


def test_a_file_held_for_a_moment_is_waited_for(monkeypatch, tmp_path):
    """Windows, with a scanner: a new file cannot be renamed while it is looked at."""
    real, refusals, waits = Path.replace, [1, 1, 1], []
    monkeypatch.setattr(prepush.time, "sleep", waits.append)

    def replace(self, target):
        if refusals:
            refusals.pop()
            raise PermissionError(13, "in use", str(self))
        return real(self, target)

    monkeypatch.setattr(Path, "replace", replace)
    folder = tmp_path / "marks"
    folder.mkdir()
    prepush.write_whole(folder / "mark.json", {"scope": []})
    assert len(waits) == 3 and [path.name for path in folder.iterdir()] == ["mark.json"]


def test_two_runs_at_once_in_one_checkout_and_the_later_result_stands(two):
    two.stand(two.b)
    first, second = _run("quick-tests", [U], None), _run("quick-tests", [V], None)
    ends = [threading.Thread(target=prepush.finish_check, args=(part,), kwargs={"passed": False}) for part in (first, second)]
    for end in ends:
        end.start()
    for end in ends:
        end.join()
    assert prepush.previous_failures() == {U, V}  # neither took the other's place
    _run("tests", [U], True)
    assert prepush.previous_failures() == {V} and not two.cleared(two.b)
    _run("tests", [U, V], True)
    assert two.cleared(two.b)
    # Two of the same scope side by side: neither knew of the other's failure, so it stands whoever ends last.
    for first_passed in (True, False):
        parts = _run("browser", [A, B], None), _run("browser", [A, B], None)
        for part, passed in zip(parts, (first_passed, not first_passed), strict=True):
            end = threading.Thread(target=prepush.finish_check, args=(part,), kwargs={"passed": passed})
            end.start()
            end.join()
        two.stand(two.b)
        two.report()
        assert not two.cleared(two.b)
        # A run that starts after it answers it.
        two.stand(two.b)
        _run("browser", [A, B], True)
        assert two.cleared(two.b)


def test_a_pass_ends_no_mark_of_a_run_that_started_after_it(two):
    """The sweep of a pass, and the one file that says which part is under way: both ended a newer run's."""
    two.stand(two.b)
    older = _run("browser", [A, B], None)
    newer = _run("browser", [A, B], None)
    prepush.finish_check(older, passed=True)
    assert not two.cleared(two.b)  # the newer one is under way, or was killed
    two.stand(two.b)
    prepush.finish_check(newer, passed=True)
    assert two.cleared(two.b)
    # A quick run that fails while a part runs, and the part passes then.
    two.stand(two.b)
    part = _run("tests", [U, V], None)
    _run("quick-tests", [U], False)
    prepush.finish_check(part, passed=True)
    assert not two.cleared(two.b)
    # Control: it failed before the part was planned.
    two.stand(two.b)
    _run("tests", [U, V], True)
    assert two.cleared(two.b)


@pytest.mark.parametrize("moment", ["before the plan", "while it runs", "before the report", "between the two writes", "after the answer"])
def test_a_handoff_answers_what_had_failed_when_it_was_planned_and_nothing_newer(two, monkeypatch, capsys, moment):
    """An older handoff published its report, and that deleted the failure a quick run had left meanwhile."""
    two.stand(two.a)
    push = (two.git("rev-parse", "HEAD"), "refs/heads/feature")
    write, answer = prepush.write_report, prepush.push_answer
    failed = []

    def quick_fails(now):
        if now == moment and not failed:
            failed.append(_run("quick-tests", ["tests/test_u.py"], False))

    def written(report, **kw):
        quick_fails("before the report")
        write(report, **kw)

    def answered(*asked):
        quick_fails("between the two writes")
        said = answer(*asked)
        quick_fails("after the answer")
        return said

    monkeypatch.setattr(prepush, "write_report", written)
    monkeypatch.setattr(prepush, "push_answer", answered)
    quick_fails("before the plan")
    monkeypatch.setattr(prepush, "base_notes", lambda *args: quick_fails("while it runs") or [])
    capsys.readouterr()
    code = _passing_handoff(monkeypatch)
    last = capsys.readouterr().out.strip().splitlines()[-1]
    assert failed
    if moment == "before the plan":  # control: planned with it, it ran that test again, and it passed
        assert code == 0 and "all ok" in last and _pushing(push) == 0
        return
    assert _pushing(push) == prepush.verify_report("origin/main") == 1
    if moment != "after the answer":  # what it then said was so: the push is refused by what came later
        assert code == 1 and "NOT READY" in last and "tests failed or was interrupted" in last, last
    if moment != "between the two writes":
        return
    # A handoff planned after it ends it.
    monkeypatch.setattr(prepush, "write_report", write)
    monkeypatch.setattr(prepush, "push_answer", answer)
    assert _passing_handoff(monkeypatch) == 0 and _pushing(push) == 0


def test_a_failure_on_other_files_blocks_nothing_and_asks_for_nothing(two, monkeypatch, capsys):
    """The mark of a part's latest start named no files anyone compared: a repaired commit, or another branch
    in the same worktree, was blocked by it, and the command it named was refused."""
    two.stand(two.b)
    assert _prepush(monkeypatch, "--only", "browser", fails=("browser",), near=(A,)) == 1
    assert _prepush(monkeypatch, "--only", "linux", "--whole", fails=("linux",)) == 1
    first = two.git("rev-parse", "HEAD")
    (two.b / "kept.py").write_text("x = 'repaired'\n")
    two.git("commit", "-qam", "repair", cwd=two.b)
    capsys.readouterr()
    assert _prepush(monkeypatch) == 0, capsys.readouterr().out
    assert _prepush(monkeypatch, "--only", "browser") == 0 and two.cleared(two.b)
    # Control: on the files that failed it does block, a handoff too.
    two.git("checkout", "-q", first, cwd=two.b)
    capsys.readouterr()
    assert _prepush(monkeypatch) == 1 and "blocked" in capsys.readouterr().out
    assert not two.cleared(two.b)


@pytest.mark.parametrize("how", ["another base", "whole", "unreadable browser", "unreadable linux", "unreadable tests", "ruff", "killed"])
def test_every_refusal_names_a_command_that_answers_it(two, monkeypatch, capsys, how):
    """Followed word for word, and again as long as it refuses."""
    two.stand(two.b)
    tree = two.git("rev-parse", "HEAD^{tree}")
    if how == "another base":  # near the change against that base, and not against origin/main
        assert _prepush(monkeypatch, "--base", "HEAD~1", "--only", "browser", fails=("browser",), near=(A,)) == 1
    elif how == "whole":
        assert _prepush(monkeypatch, "--only", "linux", "--whole", fails=("linux",)) == 1
        assert _prepush(monkeypatch, "--only", "linux,browser", fails=("browser",), near=(B,)) == 1
    elif how == "ruff":
        assert _prepush(monkeypatch, "--quick", fails=("quick-ruff", "quick-tests")) == 1
    elif how == "killed":
        for name in ("browser", "tests"):
            _killed(name, [A] if name == "browser" else [U])
    else:
        (prepush.LOG_DIR / f"{how.split()[1]}.{tree}.0.{_GONE}.failed.json").write_text("{")
    followed = []
    capsys.readouterr()
    while not two.cleared(two.b):
        said = capsys.readouterr().out.splitlines()[0]
        followed.append(_command_in(said))
        assert len(followed) < 4, followed
        two.stand(two.b)
        assert _prepush(monkeypatch, *followed[-1]) == 0, capsys.readouterr().out
        capsys.readouterr()
    assert followed
    # A handoff that is blocked by it names the same command.
    if how == "another base":
        two.stand(two.b)
        assert _prepush(monkeypatch, "--base", "HEAD~1", "--only", "browser", fails=("browser",), near=(A,)) == 1
        capsys.readouterr()
        assert _prepush(monkeypatch) == 1
        assert _prepush(monkeypatch, *_command_in(capsys.readouterr().out)) == 0 and _prepush(monkeypatch) == 0


@pytest.mark.parametrize("how", ["edited", "staged", "not in git"])
def test_a_run_on_other_files_says_it_does_not_answer_the_commits_failure(two, monkeypatch, capsys, how):
    """The remedy, copied word for word beside an edit: nothing ran, "all ok", and the push was refused as before."""
    two.stand(two.b)
    _run("browser", [A], False)
    commit = two.git("rev-parse", "HEAD")
    assert not two.cleared(two.b)
    file = "notes one.txt" if how == "not in git" else "kept.py"
    (two.b / file).write_text("x = 'edited'\n")
    if how == "staged":
        two.git("add", "-A", cwd=two.b)
    ran = []

    def works(part, files, *_):
        ran.append((files, capsys.readouterr().out))
        part.ok = True

    two.stand(two.b)
    capsys.readouterr()
    assert _prepush(monkeypatch, "--only", "browser", does=works) == 1
    ((files, before),), last = ran, capsys.readouterr().out.strip().splitlines()[-1]
    # Said before anything runs, with what differs; and what failed on the commit runs again on the edit.
    assert f"browser failed on {commit[:9]}, and these files are not that commit's: {file}" in before and files == [A]
    assert "NOT ANSWERED" in last and "all ok" not in last and file in last
    assert _pushing((commit, "refs/heads/feature")) == 1
    # Control: without it, the same command answers.
    two.git("reset", "-q", "--hard", cwd=two.b)
    (two.b / "notes one.txt").unlink(missing_ok=True)
    capsys.readouterr()
    assert _prepush(monkeypatch, "--only", "browser") == 0
    assert "all ok" in capsys.readouterr().out and two.cleared(two.b)
    # Nor is anything said where nothing failed.
    two.stand(two.b)
    (two.b / "kept.py").write_text("x = 'edited'\n")
    assert _prepush(monkeypatch, "--only", "browser") == 0 and "all ok" in capsys.readouterr().out


def test_a_unit_test_that_failed_on_the_commit_runs_again_on_the_edit(two, monkeypatch):
    two.stand(two.b)
    _run("quick-tests", [V], False)
    (two.b / "kept.py").write_text("x = 'edited'\n")
    ran = []

    def works(part, files, *_):
        ran.append(files)
        part.ok, part.ran_nothing = True, {}

    assert _prepush(monkeypatch, "--only", "tests", does=works) == 1
    assert V in ran[0]


def test_a_failure_in_a_file_git_does_not_hold_is_not_the_commits(two, monkeypatch, capsys):
    """It was recorded on the commit's files, with a test in its scope that no run without the file could answer."""
    two.stand(two.b)
    push = (two.git("rev-parse", "HEAD"), "refs/heads/feature")
    (two.b / "tests").mkdir()
    (two.b / U).write_text("def test_wip(): assert False\n")
    _run("tests", [U, V], False)
    _run("quick-tests", [U], False)
    assert _pushing(push) == 0
    # A pass beside it is no pass of the commit either, and says so.
    (two.b / U).unlink()
    two.stand(two.b)
    _run("browser", [A], False)
    (two.b / U).write_text("def test_wip(): pass\n")
    capsys.readouterr()
    _run("browser", [A], True)
    assert U in (said := capsys.readouterr().out) and "clears no commit" in said and _pushing(push) == 1
    # Committed as it was tested, it is of that commit.
    two.stand(two.b)
    (two.b / U).write_text("def test_wip(): assert False\n")
    two.git("add", "-A", cwd=two.b)
    two.git("commit", "-qm", "wip", cwd=two.b)
    two.report()
    capsys.readouterr()
    assert not two.cleared(two.b) and "tests failed" in capsys.readouterr().out


def test_a_quick_run_that_ran_nothing_found_no_failure_and_is_no_pass(two, monkeypatch, capsys):
    """A quick run of a test that needs a database, and nothing else, left a mark that stopped the push."""
    flags, name = ("--quick",), "quick-tests"
    assert two.cleared(two.a)
    capsys.readouterr()
    assert _prepush(monkeypatch, *flags, idle=(name,), near=(A,)) != 0
    last = capsys.readouterr().out.strip().splitlines()[-1]
    assert f"NOTHING CHECKED: {name}" in last and "FAILED" not in last and "all ok" not in last
    assert two.cleared(two.a) and not list(prepush.LOG_DIR.glob("*.failed.json"))
    # What had failed there still has: nothing ran, so nothing passed.
    _run(name, ["tests/test_a.py"], False)
    assert _prepush(monkeypatch, *flags, idle=(name,), near=(A,)) != 0
    two.stand(two.a)
    two.report()
    assert not two.cleared(two.a)


_NONE_RAN = "[fast-test] TOTALS in 1s: 3 skipped\n\n[fast-test] suite ran no tests (passed=0 < MIN_EXPECTED=1): no test passed, so nothing was checked\n"
_TOO_FEW = "[fast-test] TOTALS in 1s: 40 passed\n\n[fast-test] suite ran no tests (passed=40 < MIN_EXPECTED=500)\n"


@pytest.mark.parametrize(("name", "output", "nothing"), [
    ("quick-tests", _NONE_RAN, True), ("tests", _NONE_RAN, False), ("linux", _NONE_RAN, False), ("linux", _TOO_FEW, False)])
def test_only_a_quick_run_can_have_checked_nothing(name, output, nothing):
    """The rows of Part's table that fast_test.py ends with 2: a full selection holds what runs anywhere, and
    CI fails a whole suite below its minimum."""
    part = prepush.Part(name)
    prepush.judge(part, 2, output, _nothing_on_record, lambda ids: [])
    assert not part.ok and part.nothing is nothing


@pytest.mark.parametrize("text", ["def test_a():\n    pytest.skip('no browser')\n", "@pytest.mark.skip\ndef test_a(): pass\n"])
def test_a_browser_part_in_which_no_test_passed_failed(monkeypatch, tmp_path, text):
    """CI's browser shard ends with "no browser test passed": called nothing, it left no mark, and the push went out to fail there."""
    import fast_test

    suite = _browser_suite(monkeypatch, tmp_path)
    (suite / "test_x.py").write_text("import pytest\n" + text, encoding="utf-8")
    monkeypatch.setattr(fast_test, "REPO", tmp_path)
    part = prepush.Part("browser")
    prepush.run_browser(part, ["tests/e2e/test_x.py"], 1)
    assert not part.ok and not part.nothing and part.failures == "no browser test ran"


@pytest.mark.parametrize(("flags", "name"), [(("--only", "browser"), "browser"), (("--only", "linux", "--whole"), "linux"),
                                             (("--only", "tests"), "tests"), (("--only", "ruff"), "ruff"), (("--quick",), "quick-ruff")])
def test_what_ci_fails_leaves_a_mark_here(two, monkeypatch, capsys, flags, name):
    assert two.cleared(two.a)
    assert _prepush(monkeypatch, *flags, fails=(name,), near=(A,)) == 1
    assert f"FAILED: {name}" in capsys.readouterr().out and not two.cleared(two.a)


def test_a_handoff_whose_tests_ran_nothing_is_not_ready(two, monkeypatch, capsys):
    two.stand(two.a)
    assert _prepush(monkeypatch, idle=("tests",)) == 1
    assert "ready for CI" not in capsys.readouterr().out and not two.cleared(two.a)
    # It cannot come to that: every handoff holds the mandatory files, which run anywhere.
    monkeypatch.undo()
    assert prepush.MANDATORY <= set(prepush.plan_files("HEAD", 1.5, gates=True)["here"])


class _Kill(BaseException):
    """The process ends here: nothing after it runs."""


def _ended_at(monkeypatch, step: int, error: type[BaseException], end: Callable[[], object]) -> bool:
    """*end*, whose file operations go on until the one numbered *step*, which raises *error* before it is
    done, as every one after it does. Whether it came that far."""
    count = [0]

    def before(real):
        def operation(self, *args, **kw):
            if self.name == "report.json" or self.suffix in (".json", ".tmp"):
                count[0] += 1
                if count[0] > step:
                    raise error(13, "stopped", str(self))
            return real(self, *args, **kw)
        return operation

    with monkeypatch.context() as watched:
        for name in ("write_text", "replace", "unlink"):
            watched.setattr(Path, name, before(getattr(Path, name)))
        watched.setattr(prepush.time, "sleep", lambda seconds: None)
        try:
            end()
        except _Kill:
            pass
    return count[0] > step


@pytest.mark.parametrize("name", ["tests", "quick-tests", "browser", "linux", "quick-ruff"])
def test_no_moment_of_a_run_leaves_less_than_a_refusal(two, monkeypatch, name):
    """A quick run had no mark until it failed: killed at the rename of that one, or refused the write,
    it left nothing, and the push went through on a report that had passed."""
    scope = _SCOPES.get(name.removeprefix("quick-"), ([], []))[0]
    two.stand(two.b)
    marks, given = prepush.LOG_DIR, {}

    def refused(*left: Path) -> bool:
        """The hook's answer, asked once for each state of the folder: it knows nothing else of the run."""
        states = tuple(sorted(str(json.loads(path.read_text(encoding="utf-8"))["state"]) for path in left))
        if states not in given:
            given[states] = not two.cleared(two.b)
            two.stand(two.b)
        return given[states]

    now = prepush.tested()
    monkeypatch.setattr(prepush, "tested", lambda: now)  # nothing here changes a file
    assert not refused()
    for error, passed in itertools.product((_Kill, PermissionError), (False, True, None)):
        step, stopped = 0, True
        while stopped:
            part = _run(name, scope, None)
            assert refused(*marks.glob("*.failed.json")), "before any work"
            stopped = _ended_at(monkeypatch, step, error, lambda: prepush.finish_check(part, passed=passed))
            left = list(marks.glob("*.failed.json"))
            assert (left or not stopped) and refused(*left) == bool(left), (error, passed, step)
            assert left or passed is not False
            for path in left:
                path.unlink()
            step += 1
        assert step > 1  # some step of it was stopped


@pytest.mark.parametrize("error", [_Kill, PermissionError], ids=["killed", "cannot write"])
def test_a_pass_on_files_that_changed_under_it_waits_for_nothing_more(two, monkeypatch, error):
    """Its mark stays, and says of itself that this run is over: "still runs" would have sent its reader to wait."""
    step, stopped = 0, True
    while stopped:
        two.stand(two.b)
        part = _run("browser", [A], None)
        (two.b / "kept.py").write_text(f"x = {step + 20}\n")
        stopped = _ended_at(monkeypatch, step, error, lambda: prepush.finish_check(part, passed=True))
        two.git("checkout", "-q", "kept.py", cwd=two.b)
        (path,) = prepush.LOG_DIR.glob("*.failed.json")
        assert not two.cleared(two.b), step
        said = prepush.push_answer(two.git("rev-parse", "HEAD"))
        assert ("still runs" in said) is stopped, said
        step += 1
        two.stand(two.b)
        path.unlink()
    assert step > 1
    # What it says to run answers it.
    part = _run("browser", [A], None)
    (two.b / "kept.py").write_text("x = 99\n")
    prepush.finish_check(part, passed=True)
    two.git("checkout", "-q", "kept.py", cwd=two.b)
    _run("browser", [A], True)
    assert two.cleared(two.b)


@pytest.mark.parametrize("flags", [(), ("--quick",), ("--only", "browser"), ("--only", "linux", "--whole"), ("--quick", "--only", "browser", "--near")])
def test_every_kind_of_run_has_its_mark_on_disk_before_any_work(two, monkeypatch, flags):
    """And where the mark cannot be written, no work starts."""
    two.stand(two.b)
    worked = []

    def works(part, *_):
        worked.append(part.name)
        marks = prepush.failed_marks(prepush.LOG_DIR, part.name.removeprefix("quick-"), two.git("rev-parse", "HEAD^{tree}"))
        assert marks, f"{part.name} works without a mark"
        assert not two.cleared(two.b)
        two.stand(two.b)
        part.ok, part.ran_nothing = True, {}

    assert _prepush(monkeypatch, *flags, near=(A,) if flags else (), does=works) == 0
    assert worked and not list(prepush.LOG_DIR.glob("*.failed.json"))
    del worked[:]
    monkeypatch.setattr(prepush, "write_whole", lambda *args: (_ for _ in ()).throw(PermissionError(13, "in use")))
    assert _prepush(monkeypatch, *flags, near=(A,) if flags else (), does=works) == 1 and not worked


def test_a_pass_ends_no_mark_of_a_run_still_under_way(two, monkeypatch, capsys):
    """That run may fail yet, and be killed before it can say so."""
    two.stand(two.a)
    quick = _run("quick-tests", ["tests/test_u.py"], None)
    capsys.readouterr()
    assert _prepush(monkeypatch) == 1
    last = capsys.readouterr().out.strip().splitlines()[-1]
    assert "NOT READY" in last and f"tests still runs on" in last and f"process {os.getpid()}" in last, last
    assert not two.cleared(two.a)
    # It passes: the handoff has nothing to run again.
    two.stand(two.a)
    prepush.finish_check(quick, passed=True)
    assert two.cleared(two.a)
    # Control: one whose process is gone is ended by what covers it.
    two.stand(two.a)
    _killed("quick-tests", ["tests/test_u.py"])
    assert not two.cleared(two.a)
    two.stand(two.a)
    assert _prepush(monkeypatch) == 0 and two.cleared(two.a)


def test_whose_mark_it_is_is_told_by_its_name(monkeypatch):
    """The number of an ended process is given again; where nobody can say, the run is not said to be over."""
    mark = prepush.new_mark("ruff", [], {"commit": "c" * 40, "tree": "d" * 40})
    path, unread = prepush.failure_file(mark), {"state": ""}
    assert prepush.under_way(path, mark) is True and prepush.under_way(path, unread) is True
    with subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE) as other:
        assert prepush.under_way(prepush.failure_file({**mark, "owner": [other.pid, 1.0]}), mark) is not True  # another has the number
        other.communicate(b"\n")
    assert prepush.under_way(prepush.failure_file({**mark, "owner": [2147483646, 1.0]}), unread) is False
    assert prepush.under_way(path, {**mark, "state": "failed"}) is False
    for name in ("ruff.x.0.failed.json", "ruff.x.0.-1.000.failed.json", "ruff.x.0.99999999999-1.000.failed.json"):
        assert prepush.under_way(Path(name), unread) is None, name
    # A Linux stamp stands in the name as well.
    stamped = prepush.failure_file({**mark, "owner": [7, 1.5, "linux:0a-1b:123"]}).name
    assert prepush._OWNER.search(stamped).groups() == ("7", "1.500", "linux:0a-1b:123")
    monkeypatch.setattr(prepush, "_process_start", lambda: None)
    assert prepush.under_way(path, mark) is None and prepush.new_mark("ruff", [], mark)["owner"] == [os.getpid(), None]


@pytest.mark.parametrize("how", ["in use", "half written", "another shape"])
def test_a_mark_that_cannot_be_read_is_never_a_run_that_is_over(two, monkeypatch, capsys, how):
    """A read that failed made another handoff take the mark of a run still under way for one nobody can
    read, and remove it. The run then failed, and was killed before it could say so."""
    two.stand(two.a)
    path = prepush.failure_file(_run("quick-tests", ["tests/test_u.py"], None).mark)
    whole, real, given = path.read_text(encoding="utf-8"), prepush.read_mark, []

    def read(mark):
        if mark == path and how == "in use":
            given.append(mark)
            with monkeypatch.context() as held:
                _locked(held, path)
                return real(mark)
        return real(mark)

    monkeypatch.setattr(prepush, "read_mark", read)
    if how != "in use":
        path.write_text(whole[:20] if how == "half written" else "[]", encoding="utf-8")
    assert _prepush(monkeypatch) == 1
    assert "tests still runs on" in capsys.readouterr().out.strip().splitlines()[-1]
    assert path.is_file() and (given or how != "in use")
    assert not two.cleared(two.a) and "tests still runs on" in capsys.readouterr().out
    # Its process is gone: what can be opened a handoff ends, readable or not, and what cannot stands.
    two.stand(two.a)
    path = path.rename(path.with_name(prepush._OWNER.sub(f".{_GONE}.failed.json", path.name)))
    assert _prepush(monkeypatch) == (how == "in use") and path.is_file() is (how == "in use")
    assert ("could not open" in capsys.readouterr().out) is (how == "in use")
    monkeypatch.setattr(prepush, "read_mark", real)
    two.stand(two.a)
    assert _prepush(monkeypatch) == 0 and two.cleared(two.a) and not path.exists()


def test_a_mark_of_nobody_it_can_ask_stands_until_a_person_removes_it(two, monkeypatch, capsys):
    two.stand(two.a)
    path = prepush.LOG_DIR / f"tests.{two.git('rev-parse', 'HEAD^{tree}')}.0.failed.json"
    path.write_text("{")
    assert _prepush(monkeypatch) == 1 and path.is_file()
    last = capsys.readouterr().out.strip().splitlines()[-1]
    assert "not known whether tests still runs" in last and str(path) in last and "remove that file" in last
    path.unlink()  # as it says
    assert two.cleared(two.a)


def test_what_a_handoff_did_not_run_it_does_not_end(two, monkeypatch):
    """The scope could not be read when it was planned, and could when it had passed: it had not run that."""
    two.stand(two.a)
    _killed("quick-tests", ["tests/test_u.py"])
    monkeypatch.setattr(prepush, "previous_failures", lambda *_, **__: set())
    assert _prepush(monkeypatch) == 1 and not two.cleared(two.a)


def test_a_report_that_cannot_be_opened_ends_with_a_failure_beside_it(two, monkeypatch):
    two.stand(two.a)
    receipt = prepush.LOG_DIR / "report.json"
    read = Path.read_text

    def held(self, *args, **kw):
        if self == receipt:
            raise PermissionError(13, "in use", str(self))
        return read(self, *args, **kw)

    monkeypatch.setattr(prepush.time, "sleep", lambda seconds: None)
    with monkeypatch.context() as watched:
        watched.setattr(Path, "read_text", held)
        assert prepush.refusal(prepush.LOG_DIR, two.git("rev-parse", "HEAD"), "") == "the last handoff left no report this version can read"
        _run("quick-ruff", [], False)
    assert not receipt.exists()


def test_a_report_is_dropped_only_by_a_failure_on_its_own_files(two):
    two.stand(two.a)
    receipt = prepush.LOG_DIR / "report.json"
    (two.a / "stray.py").write_text("x = 1\n")
    _run("quick-tests", [U], False)
    _run("quick-ruff", [], False)
    (two.a / "stray.py").unlink()
    assert receipt.is_file() and two.cleared(two.a)
    # Control: on its own files.
    two.stand(two.a)
    _run("quick-ruff", [], False)
    assert not receipt.exists() and not two.cleared(two.a)


def test_writing_a_report_ends_no_mark(two):
    two.stand(two.a)
    for name in prepush.DEFAULT_PARTS:
        _run(name, [], False)
    marks = sorted(prepush.LOG_DIR.glob("*.failed.json"))
    assert len(marks) == len(prepush.DEFAULT_PARTS)
    for result in ("ready for CI", "failed", "blocked"):
        prepush.write_report({"candidate": prepush.candidate("origin/main")}, result=result)
        assert sorted(prepush.LOG_DIR.glob("*.failed.json")) == marks


def test_a_mark_written_by_many_runs_at_once_is_always_one_of_them_whole(tmp_path):
    mark = tmp_path / "marks" / "tests.pending.json"
    mark.parent.mkdir()
    scopes = [[f"tests/test_{n}.py"] * 200 for n in range(8)]
    failed = []

    def write(scope):
        try:
            for _ in range(5):
                prepush.write_whole(mark, {"tree": "t", "scope": scope})
        except Exception as exc:  # noqa: BLE001 - a thread's failure is told below
            failed.append(exc)

    writers = [threading.Thread(target=write, args=(scope,)) for scope in scopes]
    for writer in writers:
        writer.start()
    for writer in writers:
        writer.join()
    assert not failed and prepush.read_mark(mark)["scope"] in scopes
    assert [path.name for path in mark.parent.iterdir()] == [mark.name]


def test_the_hook_asks_about_the_checkout_pushed_from_whoevers_check_it_runs(two, tmp_path, monkeypatch):
    """Through git: B has no check of its own, and A's judges for it."""
    push = _hook(two.git, tmp_path, monkeypatch, Path(sys.executable).as_posix())
    two.stand(two.b)
    two.git("rm", "-q", "scripts/prepush.py", cwd=two.b)
    two.git("commit", "-qm", "without it", cwd=two.b)
    two.report()
    _run("browser", [A, B], False)
    two.report()
    code, said = push("HEAD:refs/heads/feature", cwd=two.b)
    assert code and "browser failed or was interrupted" in said, said
    _run("browser", [A, B], True)
    code, said = push("HEAD:refs/heads/\u0641\u0631\u0639", cwd=two.b)
    assert code == 0, said


def test_git_runs_the_installed_hook_for_every_ref_from_any_worktree(pushed, tmp_path, monkeypatch):
    """The hook file itself, through git push to a local folder."""
    git, repo, report = pushed
    monkeypatch.delenv("GIT_DIR", raising=False)

    def push(*refs, cwd=repo):
        done = subprocess.run(["git", "push", "origin", *refs], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        return done.returncode, done.stdout + done.stderr

    assert prepush.install_hook() == 0 and prepush.install_hook() == 0  # and again, over its own
    code, said = push("feature")
    assert code and "push of feature refused: no handoff has passed" in said, said
    report()
    git("branch", "bad", git("commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "untested"))
    code, said = push("feature", "bad")
    assert code and "push of bad refused" in said and "push of feature" not in said, said
    # From a worktree whose own prepush.py is older: another checkout's judges.
    old = tmp_path / "old tree"
    git("worktree", "add", "-q", "-b", "older", str(old), "origin/main~1")
    assert not (old / "scripts").exists()
    code, said = push("bad", cwd=old)
    assert code and "push of bad refused" in said, said
    assert push("older", cwd=old)[0] == 0
    assert push("feature")[0] == 0
    assert push("--delete", "feature")[0] == 0
    # Control: another tool's hook is not overwritten.
    prepush.hook_path().write_text("#!/bin/sh\nexit 0\n")
    prepush.hook_path().chmod(0o755)
    assert prepush.install_hook() == 1 and "exit 0" in prepush.hook_path().read_text()


def _hook(git, tmp_path, monkeypatch, python: str, *, on_path=()):
    """Install a hook that names *python*, with no Python on PATH but *on_path*'s, and give a push."""
    import shutil

    monkeypatch.delenv("GIT_DIR", raising=False)
    prepush.hook_path().parent.mkdir(exist_ok=True)
    prepush.hook_path().write_text(prepush.hook_text(python), encoding="utf-8", newline="\n")
    prepush.hook_path().chmod(0o755)
    program, tools = shutil.which("git"), tmp_path / "tools"
    assert program
    for name in ("git", "sed", "grep"):
        # On Linux they are beside a python this test must not find.
        if found := shutil.which(name):
            _program(tools / name, f'exec "{Path(found).as_posix()}" "$@"')
    without = [folder for folder in os.environ["PATH"].split(os.pathsep) if folder and not any(
        (Path(folder) / name).exists() for name in ("python", "python3", "python.exe", "python3.exe"))]
    path = os.pathsep.join(map(str, [*on_path, *without, tools]))

    def push(*refs, cwd):
        done = subprocess.run([program, "push", "origin", *refs], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              env={**os.environ, "PATH": path})
        return done.returncode, done.stdout + done.stderr

    return push


def _program(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8", newline="\n")
    path.chmod(0o755)
    return path


def _python(path: Path, said: Path) -> Path:
    """A python at *path* that notes it was used."""
    return _program(path, f'printf x >> "{said.as_posix()}"\nexec "{Path(sys.executable).as_posix()}" "$@"')


@pytest.mark.parametrize("where", [".venv/Scripts/python.exe", ".venv/bin/python"])
def test_the_hook_takes_the_checkouts_own_python_when_the_installed_one_is_gone(pushed, tmp_path, monkeypatch, where):
    git, repo, report = pushed
    used, wrong = tmp_path / "used", tmp_path / "wrong"
    (repo / ".git/info/exclude").write_text(".venv/\n")
    _python(repo / where, used)
    _python(tmp_path / "path/python3", wrong)
    push = _hook(git, tmp_path, monkeypatch, (tmp_path / "gone/python.exe").as_posix(), on_path=[tmp_path / "path"])
    code, said = push("feature", cwd=repo)
    assert code and "no handoff has passed" in said, said
    report()
    # A worktree has no environment of its own: the clone's serves it.
    other = tmp_path / "other tree"
    git("worktree", "add", "-q", "--detach", str(other), "HEAD")
    code, said = push("HEAD:refs/heads/feature", cwd=other)
    assert code == 0, said
    assert used.exists() and not wrong.exists()


def test_the_hook_passes_over_a_python_that_does_not_run(pushed, tmp_path, monkeypatch):
    """The Microsoft Store's stand-in is first on PATH under Git Bash, and an environment outlives its python."""
    git, repo, report = pushed
    report()
    used = tmp_path / "used"
    stub = _program(tmp_path / "store/python3", "echo Python was not found >&2\nexit 49")
    _program(tmp_path / "store/python", "exit 49")
    _program(repo / ".venv/bin/python", "exit 103")
    (repo / ".git/info/exclude").write_text(".venv/\n")
    _python(tmp_path / "real one/python3", used)
    push = _hook(git, tmp_path, monkeypatch, stub.as_posix(), on_path=[stub.parent, tmp_path / "real one"])
    code, said = push("feature", cwd=repo)
    assert code == 0 and used.exists(), said


def test_the_hook_runs_nothing_from_the_folder_pushed_from_or_pythonpath(pushed, tmp_path, monkeypatch):
    git, repo, report = pushed
    report()
    planted, ran = tmp_path / "planted", tmp_path / "ran"
    planted.mkdir()
    for name in ("sitecustomize.py", "argparse.py"):
        for folder in (planted, repo):
            (folder / name).write_text(f"open({str(ran)!r}, 'a').write({name!r})\n")
    _python(repo / "bin here/python3", ran)
    (repo / ".git/info/exclude").write_text("bin here/\n*.py\n")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(planted), "."]))
    _python(tmp_path / "real/python3", tmp_path / "used")
    push = _hook(git, tmp_path, monkeypatch, "/gone/python", on_path=["bin here", "", tmp_path / "real"])
    hook = prepush.hook_path()
    hook.write_text(hook.read_text().replace("#!/bin/sh\n", "#!/bin/sh -x\n", 1), newline="\n")
    code, said = push("feature", cwd=repo)
    assert code == 0 and (tmp_path / "used").exists(), said
    assert not ran.exists() and "+ take /python3" not in said, said


def test_the_hook_refuses_and_names_the_repair_when_no_python_runs(pushed, tmp_path, monkeypatch):
    git, repo, report = pushed
    report()
    stub = _program(tmp_path / "store/python3", "exit 49")
    push = _hook(git, tmp_path, monkeypatch, "/gone/python", on_path=[stub.parent])
    code, said = push("feature", cwd=repo)
    assert code and "no Python here runs" in said and "--install-hook" in said, said


def test_the_hook_refuses_when_no_checkout_has_the_check(pushed, tmp_path, monkeypatch):
    git, repo, _report = pushed
    push = _hook(git, tmp_path, monkeypatch, Path(sys.executable).as_posix())
    script = repo / "scripts/prepush.py"
    script.write_text(script.read_text(encoding="utf-8").replace("--verify-push", "--judge"), encoding="utf-8")
    git("commit", "-qam", "without it")
    code, said = push("feature", cwd=repo)
    assert code and "no checkout of this clone has the push check" in said and "git worktree add" in said, said


def test_the_handoff_says_what_ci_will_test_that_it_did_not(pushed, tmp_path):
    git, repo, _report = pushed
    source = prepush.candidate("origin/main")
    assert prepush.base_notes("origin/main", source) == []
    other = tmp_path / "other"
    git("worktree", "add", "-q", "--detach", str(other), "origin/main")
    (other / "kept.py").write_text("x = 8\n")
    git("commit", "-qam", "theirs", cwd=other)
    git("push", "-q", str(tmp_path / "origin.git"), "HEAD:main", cwd=other)  # by path: origin/main here stays
    assert prepush.base_notes("origin/main", source) == ["origin/main here is not origin's newest; git fetch origin"]
    git("fetch", "-q", "origin")
    behind, conflict = prepush.base_notes("origin/main", prepush.candidate("origin/main"))
    assert "1 commits this branch lacks" in behind and "conflicts" in conflict
    git("remote", "set-url", "origin", str(tmp_path / "gone"))
    assert any("could not ask" in note for note in prepush.base_notes("origin/main", source))


@pytest.mark.parametrize("base", [
    "-x", "--upload-pack=touch pwned", "--output=kept.py", "origin/main --all", "origin/main\n", "", " ",
    "origin/main..HEAD", "origin:refs/heads/main", "https://example.test/r.git", "ext::sh -c id", "main;id", "@{-1}"])
def test_a_base_git_could_read_as_something_else_is_refused_before_git_runs(base, monkeypatch, capsys):
    monkeypatch.setattr(prepush.subprocess, "run", lambda *a, **k: pytest.fail(f"started {a}"))
    monkeypatch.setattr(prepush.subprocess, "call", lambda *a, **k: pytest.fail(f"started {a}"))
    for mode in (["--verify-report"], ["--verify-push", "origin"], ["--list"], []):
        with pytest.raises(SystemExit) as stopped:
            prepush.main([f"--base={base}", *mode])
        assert stopped.value.code == 2 and "not a git ref" in capsys.readouterr().err


@pytest.mark.parametrize("base", ["origin/main", "main", "HEAD", "HEAD~1", "HEAD^2~3", "v0.23.0", "bc25eafc7",
                                  "claude/ci-reliability", "dependabot/npm_and_yarn/x-1.2"])
def test_a_base_that_names_a_commit_is_taken(base):
    assert prepush.parser().parse_args([f"--base={base}"]).base == base
    assert prepush.parser().parse_args([]).base == "origin/main"


def test_the_branch_a_base_follows_is_the_one_git_names(pushed):
    git, repo, _report = pushed
    assert prepush.tracked_branch("origin/main") == ("origin", "main")
    # A local branch of a remote's name, a commit and a branch here follow none.
    git("branch", "origin/here")
    assert [prepush.tracked_branch(base) for base in ("origin/here", "HEAD~1", "feature")] == [("", "")] * 3


def test_each_worker_owns_the_temp_paths_and_imports_this_tree(tmp_path, monkeypatch):
    wt = prepush.wt_pytest
    # Model the checkout and its scratch directory as siblings even when
    # pytest itself was launched with a checkout-local TMP.
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    monkeypatch.setattr(wt, "REPO_ROOT", checkout)
    monkeypatch.setattr(wt, "temp_root", lambda: tmp_path)
    with wt.isolated_env() as env:
        folder = Path(env["TEMP"])
        assert folder.is_dir() and not folder.is_relative_to(checkout)
        with wt.isolated_env() as other:
            assert Path(other["TEMP"]) != folder
        args = ["tests/test_a.py::test_x", "-k", "one or two"]
        response = wt.argument_file(env, args)
        assert response.startswith("@") and Path(response[1:]).read_text(encoding="utf-8").splitlines() == args
        for bad in ("@another", "test.py\n-p", "test.py\r--collect-only"):
            with pytest.raises(ValueError):
                wt.argument_file(env, [bad])
        assert all(env[k] == str(folder) for k in ("TMP", "TMPDIR", "PYTEST_DEBUG_TEMPROOT"))
        assert env["PYTHONPATH"].split(os.pathsep) == [str(checkout), *(str(checkout / p) for p in prepush.PACKAGES)]
    assert not folder.exists()


# ── a part that fails is said ────────────────────────────────────────────

def test_parts_are_chosen_by_name():
    assert prepush.choose_parts(None, None) == ["tests", "ruff", "bandit", "readme"]
    assert prepush.choose_parts(None, None, quick=True) == ["tests", "ruff"]
    assert prepush.choose_parts("linux,tests", None) == ["tests", "linux"]
    assert "browser" not in prepush.choose_parts(None, "browser")
    with pytest.raises(SystemExit):
        prepush.choose_parts("browsers", None)


def test_the_failing_tests_and_their_tracebacks_are_what_is_said():
    output = ("[fast-test] chunk 00: OK 3p/1f\n" * 50 + "\n[fast-test] TOTALS in 9s: 1 failed, 3 passed\n\n"
              "[fast-test] 1 failing tests:\n  FAILED tests/test_a.py::test_x\n\n[fast-test] failure tracebacks\nassert 1 == 2\n")
    said = prepush.suite_failures(output)
    assert said.startswith("[fast-test] 1 failing tests:") and "assert 1 == 2" in said and "chunk 00" not in said
    assert prepush.suite_totals(output) == "1 failed, 3 passed"
    assert "suite ran no tests" in prepush.suite_failures("x\n[fast-test] suite ran no tests (passed=0)\n")


def _run_main(monkeypatch, tmp_path, *, cores: int | None = None, schedule: dict | None = None,
              held: list[int] | None = None, changed: tuple[str, ...] = ("kazma-ui/kazma_ui/a.py",),
              near: bool = False, all_browsers: bool = False, quick: bool = False,
              chosen: list[str] | None = None, **parts) -> int:
    """run_parts with the plan and the parts stubbed. The machine's setting
    is *schedule* (never the real ``.kazma``), and a hold is noted in *held*,
    never made: the test process keeps its cores. The change is *changed*:
    by default one under the web UI."""
    import fast_test

    monkeypatch.setattr(fast_test, "read_schedule", lambda: schedule)
    monkeypatch.setattr(fast_test, "limit_to_cores", lambda n: (held if held is not None else []).append(n) or True)
    monkeypatch.setattr(prepush, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(prepush, "lower_priority", lambda: None)
    monkeypatch.setattr(prepush, "plan_files", lambda base, minutes, *, gates, quick: {
        "changed": list(changed), "near": ["tests/test_a.py"], "left": [], "gates": ["tests/test_b.py"], "named": {},
        "here": ["tests/test_a.py", *([] if quick else ["tests/test_b.py"])],
        "browser": ["tests/e2e/test_c.py", "tests/e2e/test_d.py"], "browser near": ["tests/e2e/test_d.py"]})
    # These invented paths model a small run. The real planner treats a missing module as a deletion.
    monkeypatch.setattr(prepush, "pr_plan", lambda changed, *, scan: {"unit": ["tests/test_a.py", "tests/test_b.py"]})
    monkeypatch.setattr(prepush, "untracked_files", list)
    if prepush.tested is _TESTED:  # not this checkout's: while it is edited, git reads every file of it for each part
        monkeypatch.setattr(prepush, "tested", lambda: {"commit": "c" * 40, "tree": "d" * 40, "clean": True})
    for name, run in parts.items():
        monkeypatch.setattr(prepush, f"run_{name}", run)
    import argparse

    args = argparse.Namespace(base="x", near=near, all_browsers=all_browsers, commit=False, near_minutes=1.0,
                              whole=False, quick=quick, list=False, processes=None, browsers=None, cores=cores)
    return prepush.run_parts(args, chosen or [p for p in prepush.PARTS if p in parts])


def test_one_failed_part_fails_the_run_and_only_it_is_told(monkeypatch, tmp_path, capsys):
    def passes(part, *_):
        part.ok, part.note = True, "3 passed"

    def fails(part, *_):
        part.failures = "FAILED tests/test_a.py::test_x"

    def breaks(part, *_):
        raise RuntimeError("the runner broke")

    assert _run_main(monkeypatch, tmp_path, tests=passes, linux=passes, browser=passes) == 0
    assert "all ok" in capsys.readouterr().out
    assert _run_main(monkeypatch, tmp_path, tests=passes, linux=fails, browser=passes) == 1
    out = capsys.readouterr().out
    assert "linux FAILED" in out and "test_a.py::test_x" in out and "===== tests" not in out
    assert _run_main(monkeypatch, tmp_path, tests=passes, linux=passes, browser=breaks) == 1
    assert "the runner broke" in capsys.readouterr().out


def _browser_suite(monkeypatch, tmp_path: Path) -> Path:
    """A checkout for real pytest processes, which load only the plugin they are given an option of:
    every other one installed here made each start four times as long, and a start is all these runs are."""
    suite = tmp_path / "tests" / "e2e"
    suite.mkdir(parents=True)
    (tmp_path / "pytest.ini").write_text("[pytest]\naddopts = -p pytest_timeout\n", encoding="utf-8")
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setattr(prepush, "LOG_DIR", tmp_path)
    return suite


def test_a_browser_file_that_fails_alone_fails_and_one_that_does_not_is_named(monkeypatch, tmp_path):
    import fast_test

    suite = _browser_suite(monkeypatch, tmp_path)
    (suite / "test_passes.py").write_text("def test_p():\n    pass\n", encoding="utf-8")
    (suite / "test_once.py").write_text(
        "import pathlib\ndef test_o():\n    m = pathlib.Path(__file__).with_name('seen')\n"
        "    first = not m.exists()\n    m.touch()\n    assert not first\n", encoding="utf-8")
    (suite / "test_fails.py").write_text("def test_f():\n    assert 'planted' == 'x'\n", encoding="utf-8")
    monkeypatch.setattr(fast_test, "REPO", tmp_path)
    part = prepush.Part("browser")
    part.log = tmp_path / "browser.log"
    prepush.run_browser(part, ["tests/e2e/test_passes.py", "tests/e2e/test_once.py"], 2)
    assert not part.ok and "passed alone: tests/e2e/test_once.py" in part.note
    assert "test_once.py" in part.failures and "test_passes" not in part.failures
    part = prepush.Part("browser")
    part.log = tmp_path / "browser.log"
    prepush.run_browser(part, ["tests/e2e/test_fails.py"], 2)
    assert not part.ok and "planted" in part.failures and "passed alone" not in part.note
    # Run again it skips, beside a test that passes: nobody saw it pass.
    (suite / "seen").unlink()
    (suite / "test_once.py").write_text((suite / "test_once.py").read_text(encoding="utf-8").replace(
        "    assert not first\n", "    assert not first\ndef test_other():\n    pass\n").replace(
        "    first = not m.exists()\n", "    first = not m.exists()\n    if not first:\n        __import__('pytest').skip('gone')\n"),
        encoding="utf-8")
    part = prepush.Part("browser")
    part.log = tmp_path / "browser.log"
    prepush.run_browser(part, ["tests/e2e/test_once.py"], 2)
    assert not part.ok and "passed alone" not in part.note, part.note


def test_a_long_browser_file_runs_as_several_processes_every_test_once(monkeypatch, tmp_path):
    import fast_test

    suite = _browser_suite(monkeypatch, tmp_path)
    (suite / "test_long.py").write_text("".join(f"def test_{i}():\n    assert {i} != 5\n" for i in range(10)), encoding="utf-8")
    monkeypatch.setattr(fast_test, "REPO", tmp_path)
    monkeypatch.setattr(prepush, "REPO", tmp_path)
    long = "tests/e2e/test_long.py"
    assert prepush.browser_units(long, 10.0, sys.executable) == [[long]]
    units = prepush.browser_units(long, 900.0, sys.executable)
    assert len(units) == prepush.SPLIT_BROWSER_WAYS
    assert sorted(test for unit in units for test in unit) == [f"{long}::test_{i}" for i in range(10)]
    ci_shards = sys.modules["ci_shards"]
    monkeypatch.setattr(ci_shards, "load_table", lambda kind: {long: 900.0})
    part = prepush.Part("browser")
    part.log = tmp_path / "browser.log"
    prepush.run_browser(part, [long], 4)
    assert not part.ok and "test_5" in part.failures and "1 files, 9 passed" in part.note
    # Control: a file that cannot be collected runs whole, and fails there.
    (suite / "test_long.py").write_text("import nothing_like_it\n", encoding="utf-8")
    assert prepush.browser_units(long, 900.0, sys.executable) == [[long]]


# ── a race is named, and near the change it fails ────────────────────────

_RED = "x\n[fast-test] TOTALS in 9s: 2 failed, 3 passed\n\n[fast-test] 2 failing tests:\n  FAILED tests/test_a.py::test_x[one two]\n  FAILED tests/test_b.py::test_y\n"


def _record(path: Path, outcomes: dict[str, str], *, dies_in_teardown: bool = False, of: str = "call") -> Path:
    """What a process of fast_test.py leaves of the tests in *outcomes*, written by its own plugin.
    An outcome *of* the setup, when it is no pass, has no call after it."""
    import fast_test_results

    stream = fast_test_results.ResultStream()
    path.parent.mkdir(parents=True, exist_ok=True)
    stream._fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0))
    try:
        for test, how in outcomes.items():
            stream.pytest_runtest_protocol(SimpleNamespace(nodeid=test, config=SimpleNamespace(getoption=lambda *_: None),
                                                           get_closest_marker=lambda name: None))
            phases = ("setup", "teardown") if of == "setup" else ("setup", "call", "teardown")
            for when in phases[:-1] if dies_in_teardown else phases:
                outcome = how if when == of else "passed"
                stream.pytest_runtest_logreport(SimpleNamespace(
                    nodeid=test, when=when, outcome=outcome, duration=0.1, longreprtext="E   assert",
                    **{word: word == outcome for word in ("passed", "failed", "skipped")}))
    finally:
        os.close(stream._fd)
    return path


def _results(folder: Path, outcomes: dict[str, str], *, name: str = "alone") -> list:
    _record(folder / f"{name}.jsonl", outcomes)
    return prepush.finished_runs(folder.glob("*.jsonl"))


_X, _Y = "tests/test_a.py::test_x[one two]", "tests/test_b.py::test_y"


def _broke(tmp_path, *tests: str, judged: Iterable[str] | None = ()) -> Callable[[], prepush.Record]:
    """The record of a run in which *tests* failed; the runner has its verdict on *judged*."""
    return lambda: prepush.Record(_results(tmp_path / "first", dict.fromkeys(tests, "failed")), None if judged is None else set(judged))


def _nothing_on_record():
    return prepush.Record([], set())


def _judged(runs, tmp_path):
    part = prepush.Part("linux")
    asked: list[list[str]] = []

    def alone(ids):
        asked.append(ids)
        return runs

    prepush.judge(part, 1, _RED, _broke(tmp_path, _X, _Y), alone)
    assert asked == [["tests/test_a.py::test_x", "tests/test_b.py::test_y"]]
    return part


def test_a_test_that_fails_alone_too_failed(tmp_path):
    part = _judged(_results(tmp_path, {_X: "passed", _Y: "failed"}), tmp_path)
    assert not part.ok and "failing tests" in part.failures and part.note.endswith(f"passed alone: {_X}")


def test_a_retry_cannot_clear_the_original_failure(tmp_path):
    runs = _results(tmp_path, {_X: "passed", _Y: "passed"})
    part = _judged(runs, tmp_path)
    assert not part.ok and f"passed alone: {_X}, {_Y}" in part.note and "possible race" in part.failures


def test_only_a_test_seen_to_run_and_pass_alone_is_said_to_have(tmp_path):
    """The second run ended with 0 when it skipped the test, and that was read as a pass."""
    for how in ("skipped", "failed", "passed"):
        # Another case of the same function passes each time: it speaks for itself alone.
        runs = _results(tmp_path / how, {_X: how, "tests/test_a.py::test_x[other]": "passed"})
        part = _judged(runs, tmp_path)
        assert not part.ok and (f"passed alone: {_X}" in part.note) is (how == "passed"), how
        assert "test_y" not in part.note, "a test that did not run passed nothing"


@pytest.mark.parametrize("foreign", [b"", b"\0\0\0\0", b"Fatal Python error: \xff", b"0"],
                         ids=["empty", "NUL bytes", "foreign text", "a number"])
def test_a_line_that_is_none_of_the_runners_stops_no_pace_and_passes_nothing(tmp_path, monkeypatch, capsys, foreign):
    """The thread that says the pace ended in a traceback on one, in the middle of a stream (2026-12-24)."""
    whole, broken = (_record(tmp_path / f"{n}.jsonl", {test: "passed"}) for n, test in ((1, _X), (2, _Y)))
    assert prepush.passed_alone(prepush.finished_runs([whole, broken]), _Y)
    lines = broken.read_bytes().splitlines()
    broken.write_bytes(b"\n".join([lines[0], foreign, *lines[1:]]) + b"\n")
    said: set[str] = set()
    for _ in range(2):  # read again at the next look, and said once
        assert set(prepush.progress(tmp_path, said)) == {"tests/test_a.py"}
    (line,) = capsys.readouterr().out.splitlines()
    assert line == "[prepush] the pace leaves out 2.jsonl: line 2 of it is none of the runner's"
    # What failed may be in what cannot be read: that run shows nothing, of any test.
    runs = prepush.finished_runs([whole, broken])
    assert not prepush.passed_alone(runs, _Y) and not prepush.passed_alone(runs, _X)
    part = prepush.Part("tests")
    prepush.judge(part, 1, _RED, _broke(tmp_path, _X, _Y), lambda ids: runs)
    assert not part.ok and "passed alone" not in part.note
    # And the thread goes on to its end.
    looks = []
    monkeypatch.setattr(prepush, "pace_of", lambda entries, so_far, seconds: looks.append(so_far) or float(len(looks) == 2))
    monkeypatch.setattr(prepush, "PACE_LOOK", 0.01)
    assert prepush.say_pace(prepush.Part("tests"), ["tests/test_a.py"], 1, tmp_path, threading.Event()) == 1.0
    assert capsys.readouterr().out.count("2.jsonl") == 1
    # An object of somebody else's stops nothing either, whatever the reader makes of it.
    for other in (b'{"seen": 1}', b'{"collected": 5}'):
        broken.write_bytes(b"\n".join([lines[0], other, *lines[1:]]) + b"\n")
        assert "tests/test_a.py" in prepush.progress(tmp_path)
    capsys.readouterr()
    # Control: a last line half written is a write that has not ended yet, and all before it counts.
    broken.write_bytes(b"\n".join(lines) + b'\n{"start": "tes')
    assert set(prepush.progress(tmp_path)) == {"tests/test_a.py", "tests/test_b.py"} and not capsys.readouterr().out
    assert prepush.passed_alone(prepush.finished_runs([whole, broken]), _Y)


@pytest.mark.parametrize("how", ["skipped", "failed"])
def test_a_process_that_died_in_the_teardown_after_a_setup_that_did_not_pass_clears_nothing(tmp_path, how):
    """No call of it is on record, and a pass beside it says nothing of what that teardown found."""
    died = _record(tmp_path / "2.jsonl", {_X: how}, dies_in_teardown=True, of="setup")
    runs = prepush.finished_runs([died])
    assert not prepush.passed_alone(runs, _X) and runs[0].running == _X
    runs += prepush.finished_runs([_record(tmp_path / "1.jsonl", {_X: "passed", _Y: "passed"})])
    assert not prepush.passed_alone(runs, _X) and prepush.passed_alone(runs, _Y)
    # Control: that pass by itself is one.
    assert prepush.passed_alone(runs[1:], _X)


def test_a_call_that_passed_before_its_process_died_in_the_teardown_clears_nothing(tmp_path):
    """What the teardown found nobody knows: a later run of it that ends well does not say either."""
    _record(tmp_path / "1.jsonl", {_X: "passed"}, dies_in_teardown=True)
    runs = _results(tmp_path, {_X: "passed", _Y: "passed"}, name="2")
    part = _judged(runs, tmp_path)
    assert _X not in part.note and part.note.endswith(f"passed alone: {_Y}")


def test_two_tests_whose_ids_print_alike_are_told_apart(tmp_path, monkeypatch):
    """With pytest's escaping turned off an id may hold a real line break, and another a backslash and an n.
    One was skipped and the other passed, and both were said to have passed alone."""
    import fast_test

    real, written = "tests/test_a.py::test_x[a\nb]", "tests/test_a.py::test_x[a\\nb]"
    monkeypatch.setattr(fast_test, "_one_line", lambda text: text.replace("\n", "\\n"), raising=False)
    assert prepush.printed_id(real) == prepush.printed_id(written) == written
    output = f"[fast-test] TOTALS in 9s: 1 failed\n\n[fast-test] 1 failing tests:\n  FAILED {written}\n"
    for number, (broke, how, passed) in enumerate((
            (real, {real: "skipped", written: "passed"}, False), (written, {real: "skipped", written: "passed"}, True),
            (real, {real: "passed", written: "failed"}, True), (real, {real: "failed", written: "passed"}, False))):
        folder = tmp_path / str(number)
        runs = _results(folder, how)
        assert prepush.passed_alone(runs, broke) is passed
        part = prepush.Part("tests")
        prepush.judge(part, 1, output, _broke(folder, broke), lambda ids: runs)
        assert part.note.endswith(f"passed alone: {written}") is passed, broke


def test_what_the_runner_ran_again_is_judged_by_the_runner_alone(tmp_path):
    """Above the runner's "was not seen to pass when run again" stood "passed when run alone (possible race)".
    It is known by the field of the runner's list, whatever the reason beside it: one nobody here has heard of
    is no pass either."""
    import fast_test

    told = tmp_path / "told"
    told.mkdir()
    _record(tmp_path / "results/1.jsonl", {_X: "failed", _Y: "failed"})

    def judged(text: str):
        (told / fast_test.RECOVERIES_NAME).write_text(text, encoding="utf-8")
        asked: list[list[str]] = []
        part = prepush.Part("tests")
        prepush.judge(part, 1, _RED, lambda: prepush.recorded(tmp_path / "results", told),
                      lambda ids: asked.append(ids) or _results(tmp_path / "all", {_X: "passed", _Y: "passed"}))
        return part, asked

    for reason in (*fast_test._AFTER_A_RETRY, fast_test.DIED, "a reason of tomorrow"):
        row = {"name": _X, "file": "tests/test_a.py", "test": _X, "reason": reason, "process": "chunk 00"}
        part, asked = judged(json.dumps({"recoveries": [row, {"name": "chunk 01", "test": None, "reason": fast_test.DIED}]}))
        assert asked == [["tests/test_b.py::test_y"]], "it had its second run"
        assert part.note.endswith(f"passed alone: {_Y}") and _X not in part.failures.partition("\n")[0], reason
    # Controls: a list nobody can read leaves it open which those are, and with none at all nothing ran again.
    for text in ("{", "[]", '{"recoveries": [3]}'):
        assert judged(text)[1] == [], text
    (told / fast_test.RECOVERIES_NAME).unlink()
    assert prepush.recorded(tmp_path / "results", told).judged == set()


def test_control_a_rerun_that_says_nothing_changes_nothing(tmp_path):
    for bad in ("--override-ini=x::test_x", "@args::test_y", "tests/a\nb.py::test_z"):
        part = prepush.Part("tests")
        prepush.judge(part, 1, _RED + f"  FAILED {bad}\n", _broke(tmp_path / str(len(bad)), _X, bad), lambda ids: pytest.fail("unsafe retry"))
        assert not part.ok
    (tmp_path / "cut.jsonl").write_text('{"coll\n{"collected": {}}\n', encoding="ascii")
    for runs in ([], prepush.finished_runs(tmp_path.glob("*.jsonl"))):
        part = _judged(runs, tmp_path)
        assert not part.ok and "passed alone" not in part.note
    # It failed in one process of the second run, whatever another says.
    folder = tmp_path / "two"
    _results(folder, {_X: "failed"}, name="1")
    part = _judged(_results(folder, {_X: "passed"}, name="2"), tmp_path)
    assert not part.ok and "passed alone" not in part.note
    part = prepush.Part("linux")
    prepush.judge(part, 1, _RED + "[fast-test] POISON files\n  POISON tests/test_c.py\n", _nothing_on_record, lambda ids: [])
    assert not part.ok  # a file that crashed has no test to run again
    part = prepush.Part("linux")
    prepush.judge(part, 0, "[fast-test] TOTALS in 1s: 3 passed\n", _nothing_on_record, None)
    assert part.ok and part.failures == ""


@pytest.mark.parametrize(("tests", "nothing"), [
    ("def test_a():\n    pytest.skip('no database')\n", True), ("@pytest.mark.slow\ndef test_a():\n    pass\n", True),
    ("def test_a():\n    assert False\n", False), ("def test_a():\n    pytest.skip('x')\ndef test_b():\n    assert False\n", False)])
def test_what_the_runner_calls_no_test_run_is_no_failure(monkeypatch, tmp_path, tests, nothing):
    """Real processes; and an end with 2 that is not the runner's word for it is a failure."""
    _own_runner(monkeypatch, tmp_path, {"tests/test_x.py": "import pytest\n" + tests})
    part = prepush.Part("quick-tests")
    prepush.run_tests(part, ["tests/test_x.py"], 1)
    assert not part.ok and part.nothing is nothing, part.failures
    part = prepush.Part("quick-tests")
    prepush.judge(part, 2, "usage: fast_test.py\nerror: unrecognized arguments\n", _nothing_on_record, lambda ids: [])
    assert not part.ok and not part.nothing


def _own_runner(monkeypatch, tmp_path, tests: dict[str, str]) -> None:
    """A checkout of its own with the runner and *tests*, for real processes."""
    for file in ("pyproject.toml", *(f"scripts/{n}" for n in (
            "fast_test.py", "fast_test_results.py", "ci_shards.py", "wt_pytest.py", "ci_test_durations.json"))):
        (tmp_path / file).parent.mkdir(exist_ok=True)
        (tmp_path / file).write_bytes((REPO / file).read_bytes())
    for name, text in tests.items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    for variable in ("GITHUB_ACTIONS", "GITHUB_STEP_SUMMARY", "RUNNER_TEMP"):  # it is no shard of this run
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setattr(prepush, "REPO", tmp_path)
    monkeypatch.setattr(prepush, "LOG_DIR", tmp_path / "logs")
    prepush.LOG_DIR.mkdir()


@pytest.mark.parametrize(("second", "passed"), [
    ("pytest.skip('gone')", False), ("pytest.xfail('known')", False), ("pass", True)])
def test_the_second_run_here_is_the_runners_own_and_only_a_call_that_passed_counts(monkeypatch, tmp_path, second, passed):
    """Real processes: fast_test.py runs a file that fails, and what failed runs again alone."""
    name = "tests/test_once.py"
    _own_runner(monkeypatch, tmp_path, {
        name: "import pathlib\nimport pytest\ndef test_o():\n    m = pathlib.Path(__file__).with_name('seen')\n"
              f"    if m.exists():\n        {second}\n    else:\n        m.touch()\n        assert 'planted' == ''\n",
        "tests/test_none.py": "import pytest\ndef test_n():\n    pytest.skip('x')\n"})
    part = prepush.Part("tests")
    prepush.run_tests(part, [name, "tests/test_none.py"], 1)
    assert part.ran_nothing == {"tests/test_none.py": "1 skipped, 0 deselected"}
    assert not part.ok and "planted" in part.failures
    assert (f"passed alone: {name}::test_o" in part.note) is passed, part.note


def _brought(files: list[Path], command: str) -> bytes:
    """What the container answers when it is asked for the runner's record."""
    folder = re.search(r" tar -cf - (results told|alone)$", command)[1].split()[0]
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w") as archive:
        for path in files:
            archive.add(path, f"{folder}/{path.name}")
    return packed.getvalue()


@pytest.mark.parametrize("torn", [False, True], ids=["whole lines", "a line half written"])
def test_what_each_process_in_the_container_wrote_is_read_by_itself(monkeypatch, tmp_path, torn):
    """Joined, the next process's first line said of a test whose teardown had ended its process that it was over,
    and a line half written at the end of one file stood in the middle and nothing was read at all."""
    first = _record(tmp_path / "in/1.jsonl", {_X: "passed"}, dies_in_teardown=True)
    if torn:
        with open(first, "ab") as out:
            out.write(b'{"test": "tests/test_a')
    alone = [first, _record(tmp_path / "in/2.jsonl", {_Y: "passed"})]
    broke = [_record(tmp_path / "first/1.jsonl", dict.fromkeys((_X, _Y), "failed"))]

    def logged(cmd, log, **kw):
        return (1, _RED) if "scripts/fast_test.py" in cmd else (0, "")

    def run(cmd, **kw):
        told = _brought(alone if "alone" in cmd[-1] else broke, cmd[-1]) if " tar " in cmd[-1] else b""
        return subprocess.CompletedProcess(cmd, 0, told, b"")

    part = _linux_part(monkeypatch, tmp_path, prepush.Quiet.unheld(32), logged, run)
    assert not part.ok and part.note.endswith(f"passed alone: {_Y}"), part.note


def test_the_second_run_in_the_container_is_read_from_what_its_runner_wrote(monkeypatch, tmp_path):
    seen: list[tuple[list[str], float]] = []
    outcome = {"how": "skipped"}

    def logged(cmd, log, **kw):
        seen.append((list(cmd), 0.0))
        return (1, _RED) if "scripts/fast_test.py" in cmd else (0, "")

    def run(cmd, **kw):
        told = b""
        if " tar " in cmd[-1]:
            how = outcome["how"] if "alone" in cmd[-1] else "failed"
            told = _brought([_record(tmp_path / outcome["how"] / f"{how}.jsonl", dict.fromkeys((_X, _Y), how))], cmd[-1])
        return subprocess.CompletedProcess(cmd, 0, told, b"")

    for how in ("skipped", "passed"):
        outcome["how"] = how
        part = _linux_part(monkeypatch, tmp_path, prepush.Quiet.unheld(32), logged, run)
        assert not part.ok and (f"passed alone: {_X}, {_Y}" in part.note) is (how == "passed"), part.note
    first, again = [cmd for cmd, _ in seen if "scripts/fast_test.py" in cmd][:2]
    assert _flag(first, "--results-dir") != _flag(again, "--results-dir") and _flag(again, "--chunks") == "1"


# ── a program Windows refuses (2026-11-26) ───────────────────────────────


def _cli_module_with(monkeypatch, tmp_path, refused: set[str]) -> list[Path]:
    """prepush's docker_cli (``kazma_core/docker_cli.py`` loaded by path),
    with two CLIs on disk and a stand-in start that Windows refuses for *refused*."""
    module = prepush._docker_cli_module()
    clis = []
    for name in ("first", "second"):
        exe = tmp_path / name / "docker.exe"
        exe.parent.mkdir()
        exe.write_bytes(b"")
        clis.append(exe)
    started: list[str] = []

    def start(candidate):
        started.append(Path(candidate).parent.name)
        if Path(candidate).parent.name in refused:
            exc = OSError(22, "An Application Control policy has blocked this file")
            exc.winerror = 4551
            raise exc

    monkeypatch.delenv("KAZMA_DOCKER_BIN", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(module, "_candidates", lambda: clis)
    monkeypatch.setattr(module.shutil, "which", lambda name: None)
    monkeypatch.setattr(module, "_on_windows", lambda: True)
    monkeypatch.setattr(module, "_checks_files", lambda: False)
    monkeypatch.setattr(module, "_start", start)
    monkeypatch.setattr(module, "_started", {})
    monkeypatch.setattr(module, "_reported", set())
    monkeypatch.setattr(prepush, "_DOCKER", [])
    clis.append(started)  # the starts, for the assertions
    return clis


def test_a_docker_cli_the_system_refuses_is_passed_over(monkeypatch, tmp_path):
    """prepush takes Kazma's own lookup (the audit's F6/F7, 2026-11-26): its
    copy passed over any OSError and never read ``winerror``."""
    first, second, started = _cli_module_with(monkeypatch, tmp_path, {"first"})
    assert prepush.docker_exe() == str(second)
    assert prepush.docker_exe() == str(second) and started == ["first", "second"]


def test_control_the_first_docker_that_starts_is_kept(monkeypatch, tmp_path):
    first, _second, _started = _cli_module_with(monkeypatch, tmp_path, set())
    assert prepush.docker_exe() == str(first)


def test_bandit_runs_as_a_module_and_other_tools_as_named():
    assert prepush.locked_tool("scan", ["bandit", "-r", "x"])[-6:] == ["python", "-P", "-m", "bandit", "-r",
                                                                  "x"]
    assert prepush.locked_tool("lint", ["ruff", "check"])[-2:] == ["ruff", "check"]


def test_the_locked_export_never_carries_colour(monkeypatch):
    """A shell that forces colour put an ANSI code into the exported
    requirements, and the Linux image refused it (2026-11-27)."""
    seen = {}

    def run(argv, **kwargs):
        seen["argv"] = list(argv)
        return subprocess.CompletedProcess(argv, 0, stdout=b"pytest==8.3.5 \\n    --hash=sha256:00\n", stderr=b"")

    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.setattr(prepush.subprocess, "run", run)
    out = prepush.locked_requirements()
    argv = seen["argv"]
    assert argv[:2] == ["uv", "export"]
    # The call before named no colour setting: index() raised there (the control).
    assert argv[argv.index("--color") + 1] == "never"
    assert "\x1b[" not in out

def test_the_linux_container_gets_ci_s_open_file_limit():
    """29 Nov: Kazma's engine gives a container a soft limit of 1,024 open files and whole Linux chunks died
    with "Too many open files"; GitHub's runners give 65,536. The container is started with CI's limit."""
    import inspect

    soft, hard = (int(n) for n in prepush.LINUX_NOFILE.removeprefix("nofile=").split(":"))
    assert soft >= 65536 and hard >= soft
    source = inspect.getsource(prepush)
    run_call = source[source.index('docker(["run", "-d"'):]
    run_call = run_call[:run_call.index('"sleep"')]
    assert '"--ulimit", LINUX_NOFILE' in run_call


def test_control_a_run_without_the_limit_is_seen():
    run_call = 'docker(["run", "-d", "--rm", "--pids-limit", "4096", tag, "sleep"'
    assert '"--ulimit", LINUX_NOFILE' not in run_call


# ── quiet: the machine's one setting (2026-12-02) ────────────────────────
# The owner: "any pre-push and tests should be performed with less pc
# resources". prepush ran 8 + 8 + 8 processes and an 18-CPU container
# whatever .kazma/fast_test.json said; fast_test.py alone obeyed it.

_ALL_DAY = {"time_zone": "Asia/Kuwait", "quiet": {"from": "00:00", "to": "00:00", "cores": 8}}


@pytest.fixture
def owners_setting(monkeypatch):
    """The owner's setting, 8 cores all day, read through fast_test's own
    reader (never the real ``.kazma``) and named as the main checkout names it."""
    import fast_test

    monkeypatch.setattr(fast_test, "read_schedule", lambda: dict(_ALL_DAY))
    monkeypatch.setattr(fast_test, "LOCAL_SCHEDULE", fast_test.REPO / ".kazma" / "fast_test.json")


def test_the_machines_setting_splits_its_cores_between_here_and_the_container(owners_setting):
    quiet = prepush.quiet_cores(None, 32, True)
    assert quiet.held and (quiet.cap, quiet.host, quiet.container) == (8, 4, 4)
    assert quiet.line() == ("[prepush] quiet: 8 of 32 cores (host 4, container 4) -- .kazma/fast_test.json; "
                            "--cores 0 for every core")
    assert [(q.host, q.container) for q in (prepush.quiet_cores(c, 32, True) for c in (2, 3, 5, 16))] == [
        (2, 1), (2, 1), (2, 3), (8, 8)]
    alone = prepush.quiet_cores(None, 32, False)  # no Linux part: every core of the cap here
    assert (alone.host, alone.container) == (8, 0) and "(host 8)" in alone.line()


def test_cores_0_is_every_core_whatever_the_setting_says(owners_setting):
    every = prepush.quiet_cores(0, 32, True)
    assert every == prepush.Quiet.unheld(32) and every.container == prepush.LINUX_CPUS
    given = prepush.quiet_cores(6, 32, True)
    assert (given.cap, given.host, given.container, given.source) == (6, 3, 3, "--cores 6")


def test_control_no_setting_or_outside_its_hours_changes_nothing(monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    import fast_test

    monkeypatch.setattr(fast_test, "read_schedule", lambda: None)
    assert prepush.quiet_cores(None, 32, True) == prepush.Quiet.unheld(32)
    night = {"time_zone": "Asia/Kuwait", "quiet": {"from": "01:00", "to": "06:00", "cores": 8}}
    monkeypatch.setattr(fast_test, "read_schedule", lambda: night)
    noon = datetime(2026, 12, 2, 12, 0, tzinfo=ZoneInfo("Asia/Kuwait"))
    assert prepush.quiet_cores(None, 32, True, now=noon) == prepush.Quiet.unheld(32)
    assert prepush.quiet_cores(None, 32, True, now=noon.replace(hour=3)).held
    every = list(prepush.PARTS)
    assert prepush.sized(every, False, 64, prepush.Quiet.unheld(32)) == prepush.sized(every, False, 64)


def test_under_a_cap_each_part_runs_no_more_processes_than_its_cores(owners_setting):
    every = list(prepush.PARTS)
    quiet = prepush.quiet_cores(None, 32, True)
    assert prepush.sized(every, False, 64, quiet) == {"tests": 4, "browser": 4, "linux": 4}
    assert prepush.sized(every, True, 64, quiet)["linux"] == 4
    assert prepush.sized(every, False, 64, prepush.quiet_cores(3, 32, True)) == {"tests": 2, "browser": 2, "linux": 1}
    # The memory rule still applies on top.
    assert prepush.sized(every, False, 6, quiet) == {"tests": 2, "browser": 2, "linux": 2}
    # Control: with nothing holding the run, the counts measured on the whole machine.
    assert prepush.sized(every, False, 64) == {"tests": 8, "browser": 8, "linux": 8}


def test_a_hold_the_system_refuses_is_said_and_uses_every_core(owners_setting, monkeypatch, capsys):
    import fast_test

    asked: list[int] = []
    monkeypatch.setattr(fast_test, "limit_to_cores", lambda n: asked.append(n) or False)
    assert prepush.hold(prepush.quiet_cores(None, 32, True)) == prepush.Quiet.unheld(32)
    assert asked == [4] and "could not hold the run to 4 cores" in capsys.readouterr().out
    assert prepush.hold(prepush.Quiet.unheld(32)) == prepush.Quiet.unheld(32) and asked == [4]  # nothing to hold


def _logged(seen: list[tuple[list[str], float]]):
    def run(cmd, log, *, stdin=None, timeout=3600):
        seen.append((list(cmd), timeout))
        return 0, "[fast-test] TOTALS in 1s: 3 passed\n"
    return run


def _linux_part(monkeypatch, tmp_path, quiet, logged, run=None) -> prepush.Part:
    """run_linux; Docker and the snapshot stubbed, and every process: *logged* and *run* answer."""
    monkeypatch.setattr(prepush, "LOG_DIR", tmp_path)
    monkeypatch.setattr(prepush, "docker_context", lambda: "desktop-linux")
    monkeypatch.setattr(prepush, "ensure_image", lambda context, log: "kazma-prepush:test")
    monkeypatch.setattr(prepush, "docker_route", lambda context: (lambda args: ["docker", *args]))
    monkeypatch.setattr(prepush, "snapshot_bundle", lambda folder: (folder / "repo.bundle", "refs/prepush/1"))
    monkeypatch.setattr(prepush, "send_file", lambda *args: "")
    monkeypatch.setattr(prepush, "run_logged", logged)
    monkeypatch.setattr(prepush.subprocess, "run", run or (lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, b"", b"")))
    part = prepush.Part("linux")
    part.log = tmp_path / "linux.log"
    prepush.run_linux(part, ["tests/test_a.py"], 4, quiet=quiet)
    return part


def _linux_run(monkeypatch, tmp_path, quiet) -> tuple[list[str], list[str], float]:
    """run_linux's ``docker run``, its suite command and the suite's budget."""
    seen: list[tuple[list[str], float]] = []
    part = _linux_part(monkeypatch, tmp_path, quiet, _logged(seen))
    assert part.ok, part.failures
    run = next(cmd for cmd, _ in seen if cmd[1] == "run")
    suite, budget = next((cmd, t) for cmd, t in seen if "scripts/fast_test.py" in cmd)
    return run, suite, budget


def _flag(cmd: list[str], name: str) -> str:
    return cmd[cmd.index(name) + 1]


def test_a_held_run_gives_the_container_the_rest_and_more_time(monkeypatch, tmp_path):
    import fast_test

    assert fast_test.budget_factor(4, prepush.LINUX_CPUS) == 2.0
    run, suite, budget = _linux_run(monkeypatch, tmp_path, prepush.quiet_cores(8, 32, True))
    assert _flag(run, "--cpus") == "4" and run[-2:] == ["sleep", str(prepush.LINUX_LIFETIME * 2)]
    assert _flag(suite, "--cores") == "4" and budget == prepush.LINUX_RUN_TIMEOUT * 2
    # Control: nothing holds the run -- the container as it was measured.
    run, suite, budget = _linux_run(monkeypatch, tmp_path, prepush.Quiet.unheld(32))
    assert _flag(run, "--cpus") == str(prepush.LINUX_CPUS) == "18" and run[-1] == str(prepush.LINUX_LIFETIME)
    assert "--cores" not in suite and budget == prepush.LINUX_RUN_TIMEOUT


def test_the_tests_part_tells_fast_test_the_cores_this_run_chose(monkeypatch, tmp_path):
    """fast_test.py reads the schedule itself: told nothing, it would widen
    this process's hold to the schedule's 8, or cap a ``--cores 0`` run."""
    for quiet, cores, budget in ((prepush.quiet_cores(8, 32, True), "4", prepush.TESTS_TIMEOUT * 2),
                                 (prepush.Quiet.unheld(32), "0", prepush.TESTS_TIMEOUT)):
        seen: list[tuple[list[str], float]] = []
        monkeypatch.setattr(prepush, "LOG_DIR", tmp_path)
        monkeypatch.setattr(prepush, "run_logged", _logged(seen))
        part = prepush.Part("tests")
        prepush.run_tests(part, ["tests/test_a.py"], 4, quiet)
        (cmd, timeout), = seen
        assert part.ok and _flag(cmd, "--cores") == cores and timeout == budget


def test_a_held_browser_run_gives_each_test_and_process_more_time(monkeypatch, tmp_path):
    import fast_test

    ci_shards = sys.modules["ci_shards"]
    monkeypatch.setattr(ci_shards, "load_table", lambda kind: {})
    monkeypatch.setattr(prepush, "LOG_DIR", tmp_path)
    monkeypatch.setattr(fast_test, "THREADS_PER_PROCESS", None)
    for quiet, per_test, per_process, threads in ((prepush.quiet_cores(8, 32, True), 1200, 3600.0, 1),
                                                  (prepush.Quiet.unheld(32), 600, 1800.0, 2)):
        asked: list[tuple[list[str], float]] = []
        monkeypatch.setattr(fast_test, "run_pytest", lambda args, timeout: asked.append((args, timeout)) or (0, "1 passed in 1s"))
        part = prepush.Part("browser")
        part.log = tmp_path / "browser.log"
        prepush.run_browser(part, ["tests/e2e/test_c.py"], 4, quiet)
        ((args, limit),) = asked
        assert part.ok and args[:2] == ["tests/e2e/test_c.py", f"--timeout={per_test}"] and limit == per_process
        assert fast_test.THREADS_PER_PROCESS == threads


def test_a_held_run_holds_itself_says_so_and_hands_every_part_the_split(monkeypatch, tmp_path, capsys):
    import fast_test

    handed: dict[str, object] = {}

    def note(name):
        def run(part, files, *rest):
            handed[name] = rest[-1]
            part.ok = True
        return run

    monkeypatch.setattr(prepush.os, "cpu_count", lambda: 32)
    monkeypatch.setattr(prepush, "available_gb", lambda: 64.0)
    monkeypatch.setattr(fast_test, "LOCAL_SCHEDULE", fast_test.REPO / ".kazma" / "fast_test.json")
    parts = {name: note(name) for name in ("tests", "linux", "browser")}
    held: list[int] = []
    assert _run_main(monkeypatch, tmp_path, schedule=_ALL_DAY, held=held, **parts) == 0
    out = capsys.readouterr().out
    assert "[prepush] quiet: 8 of 32 cores (host 4, container 4) -- .kazma/fast_test.json; --cores 0 for every core" in out
    assert "at a time: tests 4, browser 4, linux 4" in out
    assert held == [4] and {q.host for q in handed.values()} == {4} and handed["linux"].container == 4
    # --cores 0: every core, whatever the setting says; nothing held, nothing said.
    held.clear()
    assert _run_main(monkeypatch, tmp_path, cores=0, schedule=_ALL_DAY, held=held, **parts) == 0
    out = capsys.readouterr().out
    assert "quiet:" not in out and held == [] and "at a time: tests 8, browser 8, linux 8" in out
    assert all(not q.held for q in handed.values())


def test_git_config_is_still_complete_without_host_credentials(request):
    root = next(plugin for plugin in request.config.pluginmanager.get_plugins()
                if hasattr(plugin, "_isolate_git_credentials"))
    env = {"GIT_CONFIG_COUNT": "3", "GIT_CONFIG_KEY_0": "credential.helper", "GIT_CONFIG_VALUE_0": "",
           "GIT_CONFIG_KEY_1": "credential.https://example.test.helper", "GIT_CONFIG_VALUE_1": "demo",
           "GIT_CONFIG_KEY_2": "safe.directory", "GIT_CONFIG_VALUE_2": "checkout"}
    root._isolate_git_credentials(env)
    assert env == {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": "checkout"}


def test_pr_keeps_the_matches_outside_the_local_budget_and_mandatory_gates(monkeypatch):
    import ci_shards

    near = ["tests/test_upgrade_drill.py", "tests/test_fresh_install_ready.py"]
    assert prepush.cut_to_budget(near, dict.fromkeys(near, 90), 90)[1] == near[1:]
    scan = {"near": near, "gates": ["tests/test_js_suites.py"], "browser": ci_shards.e2e_files(),
            "browser near": [], "unmatched": [], "named": {}}
    monkeypatch.setattr(prepush, "_scan", lambda *args, **kwargs: scan)
    plan = prepush.pr_plan(["docs/example.md"])
    assert set(near + scan["gates"]) <= set(plan["unit"])
    assert {"tests/test_imports.py", "tests/test_changelog_sections_once.py",
            "tests/test_metrics_receipt_current.py", "tests/test_static_gates.py",
            "tests/test_debt_ratchet.py", "tests/test_ci_shards.py"} <= set(plan["unit"])
    assert not any(plan["jobs"].values())
    assert plan["e2e"] == []
    shards = len(ci_shards.plan_shards(plan, "unit"))
    assert 3 < shards <= ci_shards.MOST_SHARDS["unit"]
    assert all(ci_shards.assign(plan["unit"], shards, "unit")), "a shard with no file"
    assert "tests/test_unrelated.py" not in plan["unit"]


def test_a_test_only_a_helper_ties_to_a_change_is_in_every_list(monkeypatch, tmp_path):
    """The local list held it, and the pull request's plan, the Linux list and the coverage plan did not."""
    import ci_shards

    owner, rows, plain, page = ("tests/test_owner.py", "tests/test_rows.py", "tests/test_plain.py",
                                "kazma-ui/kazma_ui/templates/probe.html")
    repo = _repo(tmp_path)
    (repo / "tests").mkdir()
    for name, text in {
        "tests/_probe.py": 'PROBE = "probe.html"\ndef page():\n    return open(PROBE).read()\n',
        owner: "from tests._probe import page\ndef test_page():\n    page()\ndef test_other():\n    pass\n",
        rows: "import pytest\nfrom tests._probe import page\n@pytest.mark.postgres\ndef test_rows():\n    page()\n",
        plain: "def test_x():\n    pass\n",
    }.items():
        (repo / name).write_text(text)
    for name in ci_shards.e2e_files():
        (repo / name).parent.mkdir(exist_ok=True)
        (repo / name).write_text("")
    monkeypatch.setattr(prepush, "REPO", repo)
    monkeypatch.setattr(prepush, "MANDATORY", set())
    monkeypatch.setattr(prepush.wt_pytest, "temp_root", lambda: tmp_path)
    monkeypatch.setattr(prepush, "changed_files", lambda base: [page])
    inputs = {**dict.fromkeys(prepush.SPECIALISTS, set()), "readme-metrics": set(),
              "playwright-smoke": set(ci_shards.browser_files()), "unified-turn-lifecycle": set(ci_shards.LIFECYCLE)}
    monkeypatch.setattr(prepush, "workflow_tests", lambda: inputs)
    plan = prepush.plan_files("HEAD", 1.5, gates=True)
    assert not plan["near"] and not plan["gates"]  # nothing else ties them to the page
    assert set(plan["here"]) == {f"{owner}::test_page", f"{rows}::test_rows"}
    selection = prepush.pr_plan([page], scan=plan)  # what run_parts hands to the Linux part too
    assert selection["unit"] == [owner, rows]
    assert selection["jobs"]["postgres"] and not selection["jobs"]["pgvector"]
    report = prepush.coverage_plan(plan, selection, plan["here"])
    assert report["ci_only"] == [owner, rows] and not report["unaccounted"]
    assert owner in prepush.coverage_plan(plan, {**selection, "unit": []}, plan["here"])["unaccounted"]


def test_pr_full_fallbacks_and_browser_only_shell(monkeypatch):
    import ci_shards

    for name in ("a/conftest.py", "pyproject.toml", "uv.lock", "a/__init__.py",
                 ".github/workflows/ci.yml", ".github/actions/a/action.yml", "scripts/ci_shards.py",
                 "scripts/fast_test.py", "scripts/fast_test_results.py", "scripts/prepush.py", "scripts/wt_pytest.py",
                 "tests/e2e/_unified_turn_harness.py", "tests/e2e/_shell_navigation.py"):
        plan = prepush.pr_plan([name])
        assert plan["unit"] is None and plan["e2e"] is None and all(plan["jobs"].values()), name
    monkeypatch.setattr(prepush, "_scan", lambda *args, **kwargs: {
        "near": [], "gates": [], "browser": ci_shards.e2e_files(), "browser near": [], "unmatched": [], "named": {}})
    for file in ("templates/base.html", "static/css/kazma.css", "static/js/modules/nav.js", "templates/chat.html"):
        plan = prepush.pr_plan(["kazma-ui/kazma_ui/" + file])
        assert plan["unit"] and plan["e2e"] is None and not all(plan["jobs"].values())
    assert prepush.pr_plan(["docs/a.md"])["e2e"] == []


def test_local_preview_passes_every_match_to_the_ci_planner(monkeypatch, capsys):
    import fast_test

    monkeypatch.setattr(fast_test, "read_schedule", lambda: None)
    monkeypatch.setattr(prepush, "lower_priority", lambda: None)
    monkeypatch.setattr(prepush, "untracked_files", list)
    seen = []

    def near(base, minutes, *, gates, quick):
        assert gates and not quick
        return {"changed": ["docs/change.md"], "near": ["first"], "left": ["second"], "here": ["first", "guard"], "named": {},
                "gates": ["guard"], "browser near": [], "browser": []}

    def preview(changed, *, scan):
        seen.append((changed, scan["near"], scan["gates"]))
        return prepush.full_plan("preview")

    monkeypatch.setattr(prepush, "plan_files", near)
    monkeypatch.setattr(prepush, "pr_plan", preview)
    args = prepush.parser().parse_args(["--list"])
    assert prepush.run_parts(args, list(prepush.DEFAULT_PARTS)) == 0
    assert seen == [(["docs/change.md"], ["first", "second"], ["guard"])]
    assert "PR plan: preview" in capsys.readouterr().out


def test_pr_unmatched_paths_and_missing_gates(monkeypatch):
    import ci_shards

    scan = {"near": [], "gates": [], "browser": ci_shards.e2e_files(), "browser near": [], "named": {},
            "unmatched": ["kazma-core/kazma_core/added.py"]}
    assert prepush.pr_plan([], scan=scan)["unit"] is None
    scan["unmatched"] = ["kazma-ui/kazma_ui/templates/added.html"]
    assert prepush.pr_plan([], scan=scan)["e2e"] is None
    assert prepush.pr_plan([], scan=scan)["unit"]
    assert prepush.pr_plan([f"file{i}" for i in range(51)], scan=scan)["unit"] is None
    assert prepush.pr_plan([f"file{i}" for i in range(50)], scan=scan)["unit"]
    monkeypatch.setattr(prepush, "MANDATORY", {"tests/test_mandatory_missing.py"})
    with pytest.raises(ValueError, match="Missing selected"):
        prepush.pr_plan([], scan=scan)
