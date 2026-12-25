"""scripts/prepush.py runs what CI would, and refuses to start when it may not.

The tests near a change, the gates that read the source, the commands ci.yml
gates on, the snapshot a container gets, the refusals, and what a part that ran
says. Each has the case it must not get wrong beside the case it must.

Four files beside this one hold the rest, so that each runs well inside one
process's budget: ``tests/test_prepush_jobs.py`` which CI job runs a test,
``tests/test_prepush_marks.py`` what a run leaves behind and what ends it,
``tests/test_prepush_runs.py`` whole runs against what others left, and
``tests/test_prepush_push.py`` the push hook. ``tests/_prepush.py`` is shared.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import threading
from collections.abc import Callable, Iterable
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests._prepush import _GONE, REPO, _repo, _run_main, prepush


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


def test_the_change_is_the_commits_the_working_tree_and_what_git_does_not_track(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(prepush, "REPO", repo)
    assert prepush.changed_files("HEAD~1") == ["committed.py", "edited.py", "new.py", "removed.py"]
    assert prepush.untracked_files() == ["new.py"]
    assert prepush.every_unit(prepush.changed_files("HEAD~1"), ["tests"]) == "deleted or renamed Python file: removed.py"
    (repo / "removed.py").write_text("x = 1\n")
    (repo / "kept.py").rename(repo / "renamed.py")
    assert prepush.every_unit(prepush.changed_files("HEAD"), ["tests"]) == "deleted or renamed Python file: kept.py"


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
def test_a_product_file_no_test_names_runs_every_unit_test_whatever_its_kind(name):
    unmatched = prepush.unmatched_files([name], [name], ["tests"])
    assert unmatched == [name]
    plan = prepush.pr_plan([name], scan=_empty_scan(unmatched))
    assert plan["unit"] is None and name in plan["reason"]
    # No browser test names it; a specialist job runs where its paths match, and only there.
    assert plan["e2e"] == [] and not all(plan["jobs"].values())
    assert plan["jobs"]["postgres"] is name.startswith("kazma-core/kazma_core/db/")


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
        "scripts/ci_shards.py (and 1 more) changed -> tests/test_ci_delivery.py, tests/test_fast_test_runner.py, "
        "tests/test_gate_scan.py, tests/test_prepush.py, tests/test_prepush_jobs.py, tests/test_prepush_marks.py, "
        "tests/test_prepush_push.py, tests/test_prepush_runs.py",
        "kazma-ui/kazma_ui/static/js/chat.js changed -> the tests that read it in 4 files: tests/test_a.py, tests/test_b.py, tests/test_c.py...",
        "CI runs every test -> shared test helper: tests/_x.py"]
    assert "tests/test_d.py" in prepush.why(plan, selection, most=None)[3]
    assert prepush.why(plan, selection, most=1)[1] == "3 more rules (--list says them all)"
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

    for name in ("a/conftest.py", "pyproject.toml", "uv.lock", ".github/workflows/ci.yml", ".github/actions/a/action.yml",
                 "a\ufffdb", "a\nb", *sorted(prepush._GLOBAL)):
        plan = prepush.pr_plan([name])
        assert plan["unit"] is None and plan["e2e"] is None and all(plan["jobs"].values()), name
    monkeypatch.setattr(prepush, "_scan", lambda *args, **kwargs: {
        "near": [], "gates": [], "browser": ci_shards.e2e_files(), "browser near": [], "unmatched": [], "named": {}})
    # A helper the browser tests share: every unit test and every browser file, no specialist job.
    for name in ("tests/e2e/_unified_turn_harness.py", "tests/e2e/_shell_navigation.py"):
        plan = prepush.pr_plan([name])
        assert plan["unit"] is None and plan["e2e"] is None and not any(plan["jobs"].values()), name
    # One a conftest.py names reaches every test under it: every job.
    scan = {"near": [], "gates": [], "browser": ci_shards.e2e_files(), "browser near": [], "unmatched": [], "named": {},
            "helpers": ["tests/_x.py", "tests/conftest.py"]}
    plan = prepush.pr_plan(["tests/_x.py"], scan=scan)
    assert plan == prepush.full_plan("a conftest.py uses the changed helper: tests/conftest.py")
    for file in ("templates/base.html", "static/css/kazma.css", "static/js/modules/nav.js", "templates/chat.html"):
        plan = prepush.pr_plan(["kazma-ui/kazma_ui/" + file])
        assert plan["unit"] and plan["e2e"] is None and not all(plan["jobs"].values())
    assert prepush.pr_plan(["docs/a.md"])["e2e"] == []


@pytest.mark.parametrize("name,reason,ran,idle,browsers", [
    ("kazma-core/kazma_core/db/__init__.py", "package file", "postgres", "windows-selector-loop", []),
    ("kazma-core/kazma_core/memory/__init__.py", "package file", "pgvector", "fresh-install", []),  # memory/vector is in it
    ("kazma-core/kazma_core/swarm/gone_module.py", "deleted or renamed Python file", "windows-selector-loop", "postgres", []),
    ("tests/_shared_helper_nobody_wrote.py", "shared test helper", "", "postgres", []),
    ("kazma-ui/kazma_ui/sse_chat/__init__.py", "package file", "", "postgres", None),
    ("kazma-ui/kazma_ui/gone_module.py", "deleted or renamed Python file", "", "postgres", None),
])
def test_a_change_no_test_text_can_follow_runs_every_unit_test_and_only_the_jobs_its_path_names(
        monkeypatch, name, reason, ran, idle, browsers):
    """These ran all 55 jobs. Every unit test still runs; a browser or specialist job only where its paths match."""
    import ci_shards

    real = Path.is_file
    monkeypatch.setattr(Path, "is_file", lambda self: "nobody_wrote" in self.name or real(self))
    monkeypatch.setattr(prepush, "_scan", lambda *args, **kwargs: {
        "near": [], "gates": [], "browser": ci_shards.e2e_files(), "browser near": [], "unmatched": [], "named": {}})
    plan = prepush.pr_plan([name])
    assert plan["reason"] == f"{reason}: {name}" and plan["unit"] is None and plan["e2e"] == browsers
    assert not plan["jobs"][idle] and (plan["jobs"][ran] if ran else not any(plan["jobs"].values()))
    assert len(ci_shards.plan_shards(plan, "unit")) == ci_shards.MOST_SHARDS["unit"]
    assert ci_shards.deep_jobs(plan)["tests"] and ci_shards.deep_jobs(plan)["playwright-smoke"] is (browsers is None)


def test_a_helper_behind_a_helper_is_followed_to_the_tests_that_use_it(tmp_path, monkeypatch):
    """A test's text names only the helper it imports. tests/_x_workday.py reached its
    browser tests through tests/e2e/_x_inbox_browser_cases.py, and none of them ran."""
    import ci_shards

    repo = _repo(tmp_path)
    (repo / "tests/e2e").mkdir(parents=True)
    for name, text in {
        "tests/_first.py": "X = 1\n", "tests/_other.py": "Y = 1\n",
        "tests/_second.py": "from tests._first import X\n",
        "tests/e2e/_cases.py": "from tests._second import X\n",
        "tests/test_rows.py": "import pytest\nfrom tests._second import X\n@pytest.mark.postgres\ndef test_rows():\n    pass\n",
        "tests/e2e/test_page_browser.py": "from tests.e2e._cases import X\ndef test_page():\n    pass\n",
    }.items():
        (repo / name).write_text(text)
    monkeypatch.setattr(prepush, "REPO", repo)
    monkeypatch.setattr(prepush, "MANDATORY", set())
    scan = prepush._scan(["tests"], ["tests/_first.py"], False)
    assert scan["helpers"] == ["tests/_first.py", "tests/_second.py", "tests/e2e/_cases.py"]
    assert scan["near"] == ["tests/test_rows.py"] and scan["browser near"] == ["tests/e2e/test_page_browser.py"]
    assert not prepush._scan(["tests"], ["tests/_other.py"], False)["near"]  # the control: nobody uses it
    inputs = {**dict.fromkeys(prepush.SPECIALISTS, set()), "playwright-smoke": {"tests/e2e/test_page_browser.py"},
              "unified-turn-lifecycle": set()}
    monkeypatch.setattr(prepush, "workflow_tests", lambda: inputs)
    plan = prepush.pr_plan(["tests/_first.py"], scan={**scan, "gates": []})
    assert plan["unit"] is None and plan["e2e"] is None and plan["jobs"]["postgres"] and not plan["jobs"]["pgvector"]
    assert ci_shards.deep_jobs(plan)["playwright-smoke"]


def test_a_selection_too_long_to_send_runs_every_unit_test(monkeypatch):
    import ci_shards

    monkeypatch.setattr(prepush, "_scan", lambda *args, **kwargs: {
        "near": [], "gates": [], "browser": ci_shards.e2e_files(), "browser near": [], "unmatched": [], "named": {}})
    monkeypatch.setattr(prepush, "always_run", lambda gates: {"tests/test_prepush.py" + " " * 100000})
    monkeypatch.setattr(Path, "is_file", lambda self: True)
    plan = prepush.pr_plan(["kazma-core/kazma_core/db/availability.py"])
    assert plan["reason"] == "selection too large to transmit" and plan["unit"] is None and plan["e2e"] == []
    assert plan["jobs"]["postgres"] and not all(plan["jobs"].values())


def test_the_runners_own_tests_are_held_whole_here_only_when_scripts_change(monkeypatch):
    """Whole in every handoff they were. In a pull request the gate scan still names them:
    each holds tests that read the checkout."""
    import ci_shards

    runner = {f"tests/test_{n}.py" for n in ("ci_delivery", "fast_test_runner", "gate_scan", "prepush", "prepush_jobs",
                                             "prepush_marks", "prepush_push", "prepush_runs")}
    assert not runner & prepush.MANDATORY and not runner & prepush.always_run(())
    monkeypatch.setattr(prepush, "_scan", lambda *args, **kwargs: {
        "near": [], "gates": [], "browser": ci_shards.e2e_files(), "browser near": [], "unmatched": [], "named": {}})
    assert runner <= set(prepush.pr_plan(["scripts/deploy_live.py"])["unit"])
    assert runner <= prepush.required_local(["scripts/deploy_live.py"])
    for name in ("kazma-core/kazma_core/paths.py", "docs/a.md", "tests/test_imports.py"):
        assert not runner & prepush.required_local([name]), name
    # A package file still trips the import check, as when it chose every job.
    assert "tests/test_imports.py" in prepush.required_local(["kazma-core/kazma_core/__init__.py"])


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
    most = prepush.MOST_CHANGED
    assert prepush.pr_plan([f"file{i}" for i in range(most)], scan=scan)["unit"]
    # Too many for the scan: every unit test and browser file, the other jobs by path alone.
    monkeypatch.setattr(prepush, "_scan", lambda *args, **kwargs: pytest.fail("a scan of every path"))
    many = prepush.pr_plan([f"file{i}" for i in range(most)] + ["kazma-core/kazma_core/db/a.sql"])
    assert many["unit"] is many["e2e"] is None and "over" in many["reason"]
    assert many["jobs"]["postgres"] and not many["jobs"]["windows-selector-loop"]
    words = [f"changelog.d/note{i}.md" for i in range(most)] + [f"docs/page{i}.md" for i in range(most)]
    assert prepush.pr_plan(["file.txt", *words], scan=scan)["unit"]
    monkeypatch.setattr(prepush, "MANDATORY", {"tests/test_mandatory_missing.py"})
    with pytest.raises(ValueError, match="Missing selected"):
        prepush.pr_plan([], scan=scan)
