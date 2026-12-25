"""Every test file runs in exactly one CI shard, and one check says so.

The Tests and Playwright jobs are matrix shards since 2026-11-25
(``scripts/ci_shards.py``). Held here: the shards partition what git lists (no
file lost, none twice, the browser files included), a new file lands in one
shard and moves no other, and the aggregate jobs keep the names branch
protection requires and pass only when every shard did. Each rule has its
negative control.
"""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests._bash import find_bash

REPO = Path(__file__).resolve().parents[1]
CI = REPO / ".github" / "workflows" / "ci.yml"

#: The aggregate job of each shard matrix, and the check name it reports.
AGGREGATES = {"tests": "Tests", "playwright-smoke": "Playwright smoke"}


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"{name}_under_test", REPO / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


prepush = _load("prepush")
ci_shards = _load("ci_shards")


def _full_count(kind: str) -> int:
    numbers = ci_shards.plan_shards(prepush.full_plan("push"), kind)
    assert numbers == list(range(1, 13 if kind == "unit" else 9))
    return len(numbers)


def _jobs(text: str | None = None) -> dict:
    return yaml.safe_load(text if text is not None else CI.read_text(encoding="utf-8"))["jobs"]


def _git_listed(*patterns: str) -> set[str]:
    out = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", *patterns],
                         cwd=REPO, capture_output=True, check=True).stdout.decode()
    return {name for name in out.split("\0") if name and (REPO / name).is_file()}


def partition_problems(shards: list[list[str]], expected: set[str], everywhere: str | None = None) -> list[str]:
    """Why *shards* is not a partition of *expected*; *everywhere* is the one
    file that each of them holds once, on purpose."""
    dealt = [name for shard in shards for name in shard]
    if everywhere:
        lacking = [f"not once in shard {n}: {everywhere}" for n, shard in enumerate(shards, 1) if shard.count(everywhere) != 1]
        dealt = [*(name for name in dealt if name != everywhere), everywhere]
        return lacking + partition_problems([dealt], expected)
    problems = [f"in no shard: {name}" for name in sorted(expected - set(dealt))]
    problems += [f"in two shards: {name}" for name in sorted({n for n in dealt if dealt.count(n) > 1})]
    problems += [f"not a test file: {name}" for name in sorted(set(dealt) - expected)]
    return problems


# ── the partition ────────────────────────────────────────────────────────

def _unit_shards_as_ci_runs_them() -> list[list[str]]:
    """What each Tests shard's own command would run, asked of that command."""
    count = _full_count("unit")
    shards = []
    for n in range(1, count + 1):
        out = subprocess.run([sys.executable, str(REPO / "scripts" / "fast_test.py"), "--shard", f"{n}/{count}",
                              "--list"], cwd=REPO, capture_output=True, text=True, timeout=120)
        assert out.returncode == 0, out.stderr
        shards.append([line for line in out.stdout.splitlines() if line.endswith(".py")])
    return shards


def test_every_unit_test_file_runs_in_exactly_one_shard():
    fast_test = _load("fast_test")
    roots = tuple(f"{d.rstrip('/')}/" for d in fast_test.TEST_DIRS)
    listed = {name for name in _git_listed("*.py")
              if name.startswith(roots) and "e2e" not in Path(name).parts
              and (Path(name).name.startswith("test_") or name.endswith("_test.py"))}
    assert len(listed) > 1500, len(listed)  # the enumeration itself is not blind
    shards = _unit_shards_as_ci_runs_them()
    ignored = set(ci_shards.unit_files()) - listed  # a file git does not list runs here and nowhere else
    assert partition_problems([[n for n in s if n not in ignored] for s in shards], listed) == []
    assert all(shards), "a shard with no file"


def _bash_words(script: str) -> str:
    return "\n".join(re.sub(r"(^|\s)#.*$", "", line) for line in script.splitlines())


def browser_files_by_job(jobs: dict) -> dict[str, list[str]]:
    """The tests/e2e files each job's ``run:`` scripts name, comments dropped."""
    found: dict[str, list[str]] = {}
    for key, job in jobs.items():
        for step in job.get("steps") or []:
            names = re.findall(r"tests/e2e/test_\w+\.py", _bash_words(str(step.get("run") or "")))
            if names:
                found.setdefault(key, []).extend(names)
    return found


def test_every_browser_file_runs_in_exactly_one_shard():
    named = browser_files_by_job(_jobs())
    expected = _git_listed("tests/e2e/test_*.py")
    assert len(expected) > 80, len(expected)
    # Only the unified turn job names its files, once each. The shards' come from the folder.
    assert set(named) == {"unified-turn-lifecycle"}, sorted(named)
    assert sorted(named["unified-turn-lifecycle"]) == sorted(ci_shards.LIFECYCLE)
    smoke = ci_shards.browser_files()
    assert partition_problems([smoke, named["unified-turn-lifecycle"]], expected) == []
    count = _full_count("e2e")
    shards = ci_shards.assign(smoke, count, "e2e")
    assert partition_problems(shards, set(smoke)) == []
    assert all(shards), "a shard with no file"


def _passing(ran: list[list[str]]):
    """A pytest that notes its command in *ran* and leaves the report of one test that passed."""
    def call(cmd, cwd):
        ran.append(cmd)
        report = next(word.partition("=")[2] for word in cmd if word.startswith("--junitxml="))
        Path(report).write_text('<testsuites><testsuite><testcase classname="x" name="t"/></testsuite></testsuites>')
        return 0
    return call


def test_a_new_browser_file_runs_by_being_there_and_a_gone_one_is_an_error(tmp_path, monkeypatch):
    """Six runs of the audit's hundred failed because a new file was not also
    typed into ci.yml. There is no list to forget now."""
    for name in (*ci_shards.LIFECYCLE, "tests/e2e/test_a.py", "tests/e2e/helper.py"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).touch()
    monkeypatch.setattr(ci_shards, "REPO", tmp_path)
    assert ci_shards.browser_files() == ["tests/e2e/test_a.py"]
    (tmp_path / "tests/e2e/test_written_today.py").touch()
    assert ci_shards.browser_files() == ["tests/e2e/test_a.py", "tests/e2e/test_written_today.py"]
    ran: list[list[str]] = []
    monkeypatch.setattr(ci_shards.subprocess, "call", _passing(ran))
    assert ci_shards.main(["e2e", "--shard", "1/1"]) == 0
    assert [word for word in ran[0] if word.startswith("tests/")] == ci_shards.browser_files()
    # A lifecycle file renamed or removed without its step is refused, not passed over.
    (tmp_path / min(ci_shards.LIFECYCLE)).unlink()
    with pytest.raises(ValueError, match="do not exist"):
        ci_shards.main(["e2e", "--shard", "1/1"])


def test_control_a_lost_a_repeated_and_an_unknown_file_are_found():
    assert partition_problems([["a", "b"], ["c"]], {"a", "b", "c"}) == []
    assert partition_problems([["a"], ["c"]], {"a", "b", "c"}) == ["in no shard: b"]
    assert partition_problems([["a", "b"], ["b", "c"]], {"a", "b", "c"}) == ["in two shards: b"]
    assert partition_problems([["a", "x"]], {"a"}) == ["not a test file: x"]
    only_explained = {"p": {"steps": [{"run": "files=(\n  # tests/e2e/test_a.py\n  tests/e2e/test_b.py\n)"}]}}
    assert browser_files_by_job(only_explained) == {"p": ["tests/e2e/test_b.py"]}


@pytest.mark.parametrize("kind", ["unit", "e2e"])
def test_a_new_file_lands_in_one_shard_and_moves_no_other(kind):
    table = ci_shards.load_table(kind)
    files = sorted(table)
    before = ci_shards.assign(files, 6, kind)
    new = "tests/test_written_tomorrow.py"
    after = ci_shards.assign([*files, new], 6, kind)
    assert sum(new in shard for shard in after) == 1
    assert [[n for n in s if n != new] for s in after] == before
    assert ci_shards.assign([*files, new], 6, kind) == after  # one answer, every time
    gone = files[0]
    assert [[n for n in s if n != gone] for s in before] == ci_shards.assign(files[1:], 6, kind)


def test_the_browser_runner_runs_its_shard_and_refuses_a_wrong_list(monkeypatch, capsys):
    ran: list[list[str]] = []
    monkeypatch.setattr(ci_shards.subprocess, "call", _passing(ran))
    files = ci_shards.browser_files()
    for n in (1, 2, 3):
        assert ci_shards.main(["e2e", "--shard", f"{n}/3"]) == 0
    dealt = [[word for word in cmd if word.startswith("tests/e2e/")] for cmd in ran]
    assert partition_problems(dealt, set(files)) == []
    ran.clear()
    assert ci_shards.run_e2e((1, 3), [*files, files[0]], None) == 2
    assert ci_shards.run_e2e((1, 3), [*files, "tests/e2e/test_gone.py"], None) == 2
    for wrong in (["--shard", "4/3"], ["--shard", "1/3", files[0]]):  # no such shard; no list by hand
        with pytest.raises(SystemExit):
            ci_shards.main(["e2e", *wrong])
    assert ran == []


def test_a_failing_browser_shard_fails(tmp_path, monkeypatch):
    """A real pytest: its exit code is the shard's, and what it took is written."""
    suite = tmp_path / "tests" / "e2e"
    suite.mkdir(parents=True)
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (suite / "test_fails.py").write_text("def test_fails():\n    assert False\n", encoding="utf-8")
    (suite / "test_passes.py").write_text("def test_passes():\n    pass\n", encoding="utf-8")
    monkeypatch.setattr(ci_shards, "REPO", tmp_path)
    took = tmp_path / "took.json"
    assert ci_shards.run_e2e((1, 1), ["tests/e2e/test_passes.py", "tests/e2e/test_fails.py"], took) == 1
    assert set(json.loads(took.read_text())["e2e"]) == {"tests/e2e/test_passes.py", "tests/e2e/test_fails.py"}
    assert ci_shards.run_e2e((1, 1), ["tests/e2e/test_passes.py"], None) == 0


def test_a_browser_shard_that_passed_nothing_fails(tmp_path, monkeypatch, capsys):
    """Every test skipped (no browser in the job) ended with 0, and the shard was green."""
    suite = tmp_path / "tests" / "e2e"
    suite.mkdir(parents=True)
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    for name, text in {
        "gone": "import pytest\npytest.importorskip('no_such_browser')\ndef test_x():\n    pass\n",
        "skips": "import pytest\ndef test_x():\n    pytest.skip('no browser')\n",
        "expected": "import pytest\n@pytest.mark.xfail\ndef test_x():\n    assert False\n",
        "passes": "def test_x():\n    pass\n",
    }.items():
        (suite / f"test_{name}.py").write_text(text, encoding="utf-8")
    monkeypatch.setattr(ci_shards, "REPO", tmp_path)
    skipping = [f"tests/e2e/test_{name}.py" for name in ("gone", "skips", "expected")]
    for files in (skipping[1:2], skipping[1:], skipping):
        assert ci_shards.run_e2e((1, 1), files, None) != 0, files
    assert "no browser test passed" in capsys.readouterr().out
    # Control: one that passes is enough, whatever the others needed.
    assert ci_shards.run_e2e((1, 1), [*skipping, "tests/e2e/test_passes.py"], None) == 0


# ── the shards' balance ──────────────────────────────────────────────────

@pytest.mark.parametrize("kind", ["unit", "e2e"])
def test_no_shard_is_much_longer_than_the_others(kind):
    """The slowest shard is the wait. Refresh the table when this fails:
    ``python scripts/ci_shards.py update <a green CI run's id>``."""
    table = ci_shards.load_table(kind)
    files = ci_shards.unit_files() if kind == "unit" else ci_shards.browser_files()
    median = sorted(table.values())[len(table) // 2]
    count = _full_count(kind)
    loads = [sum(table.get(n, median) for n in shard) for shard in ci_shards.assign(files, count, kind)]
    assert max(loads) <= max(1.35 * sum(loads) / count, max(table.values())), [round(x) for x in loads]


# ── the aggregate jobs ───────────────────────────────────────────────────

def aggregate_problems(jobs: dict) -> list[str]:
    problems: list[str] = []
    for shards, name in AGGREGATES.items():
        holders = [key for key, job in jobs.items() if job.get("name") == name]
        if len(holders) != 1 or holders[0] == shards:
            problems.append(f"{name!r} is reported by {holders}")
            continue
        job = jobs[holders[0]]
        if shards not in (job.get("needs") or []):
            problems.append(f"{name!r} does not need {shards!r}")
        if str(job.get("if") or "").strip("${} ") != "always()":
            problems.append(f"{name!r} is skipped when a shard fails: a skipped check can count as passed")
        steps = job.get("steps") or []
        env = (steps[0].get("env") or {}) if steps else {}
        kind = "unit" if shards == "tests" else "e2e"
        reads = {"WANTED": "${{ fromJSON(needs.plan.outputs.selection || '{}').jobs." + shards + " }}",
                 "PLAN": "${{ needs.plan.result }}", "RESULT": "${{ needs." + shards + ".result }}",
                 "RESULTS": "${{ join(needs.*.result, ' ') }}"}
        if kind == "unit":
            reads |= {"README": "${{ needs.readme-metrics.result }}", "SONAR": "${{ needs.sonar-merge.result }}",
                      "WINDOWS": "${{ needs.windows-only.result }}",
                      "WINDOWS_WANTED": "${{ fromJSON(needs.plan.outputs.selection || '{}').jobs.windows-only }}"}
        if len(steps) != 1 or {key: env.get(key) for key in reads} != reads:
            problems.append(f"{name!r} does not read every result")
        if any(step.get("continue-on-error") or step.get("if") for step in steps) or job.get("continue-on-error"):
            problems.append(f"{name!r} can pass without its gate")
        matrix = (jobs[shards].get("strategy") or {}).get("matrix") or {}
        expected = "${{ fromJSON(needs.plan.outputs.selection)." + kind + "_shards }}"
        if matrix != {"shard": expected}:
            problems.append(f"{shards!r} ignores its planned shards")
        if ("plan" not in job["needs"] or jobs[shards].get("needs") != ["plan"]
                or jobs[shards].get("env", {}).get("CI_SELECTION") != "${{ needs.plan.outputs.selection }}"):
            problems.append(f"{shards!r} disconnected from the plan")
        if jobs[shards].get("continue-on-error") or (jobs[shards].get("strategy") or {}).get("fail-fast") is not False:
            problems.append(f"{shards!r} must run every shard to its end, and let none fail quietly")
        runs = [str(s.get("run") or "") for s in jobs[shards].get("steps") or []]
        command = [r for r in runs if "--shard" in r]
        own = "--shard ${{ matrix.shard }}/${{ strategy.job-total }}"
        required = (["ci_shards.py unit " + own, "selection=(" + own, '--files-from "$files"',
                     'fast_test.py "${selection[@]}"'] if kind == "unit"
                    else ["ci_shards.py e2e --planned " + own])
        if (len(command) != 1 or not all(word in command[0] for word in required)
                or kind == "e2e" and "||" in command[0]):
            problems.append(f"{shards!r} does not run its own shard of all of them")
    return problems


def test_the_aggregates_keep_the_required_names_and_need_every_shard():
    jobs = _jobs()
    assert aggregate_problems(jobs) == []
    assert {"windows-only", "readme-metrics", "sonar-merge"} <= set(jobs["tests-passed"]["needs"])
    assert jobs["plan"]["outputs"]["selection"] == "${{ steps.select.outputs.selection }}"
    assert any(step.get("id") == "select" and step.get("run") == "python scripts/ci_shards.py plan"
               for step in jobs["plan"]["steps"])


@pytest.mark.parametrize("old,new", [
    ("    needs: [plan, tests, windows-only, readme-metrics, sonar-merge]\n", "    needs: [readme-metrics, sonar-merge]\n"),
    ("\n    if: always()\n", "\n"),
    ("\n    if: always()\n", "\n    if: success()\n"),
    ("\n    if: always()\n", "\n    if: github.event_name != 'merge_group'\n"),
    ("RESULTS: ${{ join(needs.*.result, ' ') }}", "RESULTS: success"),
    ("RESULT: ${{ needs.tests.result }}", "RESULT: success"),
    ("SONAR: ${{ needs.sonar-merge.result }}", "SONAR: success"),
    ("WINDOWS: ${{ needs.windows-only.result }}", "WINDOWS: success"),
    ("WINDOWS_WANTED: ${{ fromJSON(needs.plan.outputs.selection || '{}').jobs.windows-only }}", "WINDOWS_WANTED: false"),
    ("WANTED: ${{ fromJSON(needs.plan.outputs.selection || '{}').jobs.playwright-smoke }}", "WANTED: false"),
    (".unit_shards }}", ".e2e_shards }}"),
    ("e2e --planned", "e2e"),
    ('--durations-json "$RUNNER_TEMP/test-durations.json"\n        env:\n',
     '--durations-json "$RUNNER_TEMP/test-durations.json" || true\n        env:\n'),
    ('--files-from "$files"', '--files-from wrong'),
    ("--shard ${{ matrix.shard }}/${{ strategy.job-total }}", "--shard ${{ matrix.shard }}/5"),
    ("    name: Tests, shard ${{ matrix.shard }}\n", "    name: Tests\n"),
])
def test_control_an_aggregate_that_would_pass_anyway_is_found(old, new):
    text = CI.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert old in text
    assert aggregate_problems(_jobs(text.replace(old, new))) != []


@pytest.mark.parametrize("plan,wanted,result,passes", [
    ("success", "true", "success", True),
    ("success", "false", "skipped", True),  # the one skip allowed: the plan's own
    ("success", "true", "skipped", False), ("success", "true", "failure", False),
    ("success", "true", "cancelled", False), ("success", "true", "", False),
    ("success", "", "skipped", False),  # a plan that says nothing is not a "no"
    ("success", "false", "cancelled", False), ("success", "false", "failure", False),
    ("failure", "", "skipped", False), ("cancelled", "", "skipped", False), ("skipped", "", "skipped", False),
    ("failure", "true", "success", False), ("", "", "", False),
])
def test_the_aggregates_gate_itself(plan, wanted, result, passes):
    bash = find_bash()
    if bash is None:
        pytest.skip("no bash on this machine (CI has one)")

    def outcome(key, **others):
        env = {"PLAN": plan, "WANTED": wanted, "RESULT": result, "README": "success", "SONAR": "success",
               "WINDOWS_WANTED": "true", "WINDOWS": "success", **others}
        return subprocess.run([bash, "-e", "-c", _jobs()[key]["steps"][0]["run"]], capture_output=True, timeout=60,
                              env={**env, "PATH": "/usr/bin:/bin"}).returncode == 0

    assert outcome("tests-passed") is passes
    assert outcome("playwright-smoke-passed") is passes
    if passes:
        for other in ("README", "SONAR"):
            for ended in ("failure", "cancelled", "skipped", ""):
                assert not outcome("tests-passed", **{other: ended}), (other, ended)
        # The Windows-only tests: their one skip that passes is the plan's own, like the shards'.
        assert outcome("tests-passed", WINDOWS_WANTED="false", WINDOWS="skipped")
        for asked, ended in (("true", "failure"), ("true", "skipped"), ("true", "cancelled"), ("true", ""), ("", "skipped"),
                             ("false", "failure"), ("false", "cancelled")):
            assert not outcome("tests-passed", WINDOWS_WANTED=asked, WINDOWS=ended), (asked, ended)


# ── the packages each Tests shard downloads ──────────────────────────────

_STUBS = r'''
sudo() { "$@"; }
timeout() { shift; "$@"; }
tee() { cat > /dev/null; echo "mirror" >> "$LOG"; }
fc-list() { echo "Noto Naskh Arabic"; }
apt-get() {
  case "$*" in
    update) echo update >> "$LOG" ;;
    *--download-only*) echo download >> "$LOG"; [ "$(grep -c download "$LOG")" -gt "$SLOW" ] ;;
    *) echo install >> "$LOG"; [ "$INSTALLS" = yes ] ;;
  esac
}
'''


def _package_step(bash: str, script: str, log: Path, slow: int, installs: str = "yes") -> tuple[bool, list[str]]:
    """The step with the first *slow* downloads cut off: whether it passed, and what it asked for."""
    log.write_text("", encoding="utf-8")
    out = subprocess.run([bash, "-e", "-c", _STUBS + script], capture_output=True, timeout=60,
                         env={"LOG": log.as_posix(), "SLOW": str(slow), "INSTALLS": installs, "PATH": "/usr/bin:/bin"})
    return out.returncode == 0, log.read_text(encoding="utf-8").split()


def _unscoped_downloads(jobs):
    missing = []
    for job, spec in jobs.items():
        scoped = False
        for step in spec.get("steps", []):
            script = step.get("run", "")
            if "ubuntu.sources" in script and "Dir::Etc::sourceparts" in script:
                scoped = True
            if not scoped and ("apt-get update" in script or "--with-deps" in script):
                missing.append(job)
    return missing


def test_package_downloads_do_not_depend_on_unrelated_runner_feeds():
    assert not _unscoped_downloads(_jobs())
    for command in ("sudo apt-get update", "python -m playwright install chromium --with-deps"):
        assert _unscoped_downloads({"unscoped": {"steps": [{"run": command}]}}) == ["unscoped"]


def test_a_slow_package_mirror_is_left_and_a_missing_package_still_fails(tmp_path):
    bash = find_bash()
    if bash is None:
        pytest.skip("no bash on this machine (CI has one)")
    script = next(s["run"] for s in _jobs()["tests"]["steps"] if s.get("name") == "Install Arabic rendering system deps")
    log = tmp_path / "asked.txt"
    other = ["update", "download", "download", "mirror", "update", "download"]
    assert _package_step(bash, script, log, 0) == (True, ["update", "download", "install"])
    assert _package_step(bash, script, log, 1) == (True, ["update", "download", "download", "install"])
    assert _package_step(bash, script, log, 2) == (True, [*other, "install"])
    assert _package_step(bash, script, log, 3) == (False, other)  # no mirror has them
    assert _package_step(bash, script, log, 0, installs="no") == (False, ["update", "download", "install"])
    # Every download is bounded, and what is installed is what was downloaded.
    asked = re.findall(r"apt-get install .*", script)
    assert len(asked) == 2 and all('"${packages[@]}"' in line for line in asked)
    assert 'sudo timeout "$1" apt-get install' in script and re.findall(r"\bdownload (\d+)", script) == ["90", "90", "900"]
    assert "https://archive.ubuntu.com/ubuntu/" in script and "http://" not in script
    # Control: a step that forgives its install is found by the same run.
    forgiving = script.replace('--no-install-recommends "${packages[@]}"\nfonts', '--no-install-recommends "${packages[@]}" || true\nfonts')
    assert forgiving != script
    assert _package_step(bash, forgiving, log, 0, installs="no")[0]


# ── the table ────────────────────────────────────────────────────────────

@pytest.fixture
def a_download(tmp_path, monkeypatch):
    """The table, and what ``gh run download`` brings: every shard's upload, for a test to spoil."""
    unit = [f"tests/test_{n}.py" for n in range(24)]
    e2e = [f"tests/e2e/test_{n}.py" for n in range(16)]
    table = tmp_path / "table.json"
    table.write_text(json.dumps({"unit": dict.fromkeys([*unit[:-1], "tests/test_gone.py"], 9.0),
                                 "e2e": dict.fromkeys(e2e, 9.0), "measured": "CI run 1"}))
    monkeypatch.setattr(ci_shards, "TABLE", table)
    monkeypatch.setattr(ci_shards, "unit_files", lambda: unit)
    monkeypatch.setattr(ci_shards, "e2e_files", lambda: e2e)
    held = {f"test-durations-{kind}-{n + 1}": json.dumps({kind: dict.fromkeys(names, 2.5)})
            for kind, files in (("unit", unit), ("e2e", e2e))
            for n, names in enumerate(files[i::ci_shards.MOST_SHARDS[kind]] for i in range(ci_shards.MOST_SHARDS[kind]))}

    def download(cmd, cwd):
        folder = Path(cmd[cmd.index("--dir") + 1])
        for name, text in held.items():
            (folder / name).mkdir()
            if text is not None:
                (folder / name / "test-durations.json").write_text(text)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(ci_shards.subprocess, "run", download)
    return table, held


def test_update_merges_a_runs_measurements(a_download):
    table, held = a_download
    # One file of the table was never run to its end there: it keeps the seconds
    # it had. One that only skipped costs a shard nothing, and is written as 0.0.
    held["test-durations-unit-1"] = json.dumps({"unit": {"tests/test_12.py": 0.0}, "ran_nothing": {
        "tests/test_12.py": {"skipped": 1, "deselected": 0}}})
    assert ci_shards.update(123) == 0
    data = json.loads(table.read_text(encoding="utf-8"))
    assert data == {"unit": {**{f"tests/test_{n}.py": 2.5 for n in range(24)}, "tests/test_0.py": 9.0, "tests/test_12.py": 0.1},
                    "e2e": {f"tests/e2e/test_{n}.py": 2.5 for n in range(16)}, "measured": "CI run 123"}


def _uploaded(jobs):
    """The durations artifacts ci.yml's shards upload on a full plan."""
    steps = [(kind, step["with"]["name"]) for kind, job in (("unit", "tests"), ("e2e", "playwright-smoke"))
             for step in jobs[job]["steps"]
             if str((step.get("with") or {}).get("path")).endswith("/test-durations.json")]
    return [name.replace("${{ matrix.shard }}", str(n)) for kind, name in steps
            for n in ci_shards.plan_shards(prepush.full_plan("schedule"), kind)]


def test_a_complete_set_is_what_the_workflow_uploads(monkeypatch):
    assert ci_shards.durations_missing(_uploaded(_jobs())) == []
    # Controls: an artifact renamed in the workflow alone, and a kind that uploads none.
    text = CI.read_text(encoding="utf-8")
    for old, new in (("test-durations-e2e-", "test-durations-browser-"), ("/test-durations.json\n", "/other.json\n")):
        assert old in text
        assert ci_shards.durations_missing(_uploaded(_jobs(text.replace(old, new))))
    # One count: what a full plan runs is what a refresh asks for.
    monkeypatch.setitem(ci_shards.MOST_SHARDS, "unit", 14)
    assert ci_shards.durations_missing(_uploaded(_jobs())) == []


@pytest.mark.parametrize(("spoil", "says"), [
    (dict.clear, "test-durations-e2e-1"),  # the queue had tested the commit: no shard ran
    (lambda held: held.pop("test-durations-unit-7"), "test-durations-unit-7"),  # expired: gh leaves it out and succeeds
    (lambda held: held.update({"test-durations-unit-13": '{"unit": {"tests/test_1.py": 1}}'}), "test-durations-unit-13"),
    (lambda held: held.update({"test-durations-unit-7": '{"unit": {}}'}), "test-durations-unit-7"),
    (lambda held: held.update({"test-durations-unit-7": '{"e2e": {"tests/e2e/test_1.py": 1}}'}), "test-durations-unit-7"),
    (lambda held: held.update({"test-durations-e2e-2": '{"e2e": {"tests/e2'}), "test-durations-e2e-2"),
    (lambda held: held.update({"test-durations-e2e-2": '["e2e"]'}), "test-durations-e2e-2"),
    (lambda held: held.update({"test-durations-e2e-2": "{}"}), "test-durations-e2e-2"),
    (lambda held: held.update({"test-durations-e2e-2": None}), "test-durations-e2e-2"),  # its folder, and no file in it
    (lambda held: [held.pop(name) for name in list(held) if "e2e" in name], "test-durations-e2e-1"),
    # A pull request's shards: all there, for the files it selected.
    (lambda held: held.update({f"test-durations-unit-{n}": '{"unit": {"tests/test_1.py": 1}}' for n in range(1, 13)}),
     "1 of the 23 unit"),
    (lambda held: held.update({f"test-durations-e2e-{n}": '{"e2e": {"tests/e2e/test_1.py": 1}}' for n in range(1, 9)}),
     "1 of the 16 e2e"),
])
def test_a_partial_download_changes_nothing(a_download, capsys, spoil, says):
    table, held = a_download
    before = table.read_bytes()
    spoil(held)
    assert ci_shards.main(["update", "123"]) == 1
    said = capsys.readouterr().err
    assert says in said and "CI run 123" in said and "unchanged" in said
    assert table.read_bytes() == before


def test_durations_are_read_from_a_real_report(tmp_path):
    suite = tmp_path / "suite"
    suite.mkdir()
    (suite / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (suite / "test_slow.py").write_text(
        "import time\ndef test_a():\n    time.sleep(0.3)\ndef test_b():\n    time.sleep(0.3)\n", encoding="utf-8")
    report = tmp_path / "junit.xml"
    subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={report}",
                    *ci_shards.JUNIT_OPTIONS], cwd=suite, check=True, capture_output=True, timeout=120)
    seconds = ci_shards.durations_of(report)
    assert list(seconds) == ["test_slow.py"] and 0.5 < seconds["test_slow.py"] < 20


def test_a_shared_case_is_measured_on_the_file_that_ran_it(tmp_path, monkeypatch):
    """Run 51180076998 credited 477 s of its browser tests to 14 helper modules
    (`_council_browser_cases.py`: 82 s). The table drops a name that is no test
    file, so the shards were balanced as if those tests took nothing."""
    suite = tmp_path / "tests" / "e2e"
    suite.mkdir(parents=True)
    (tmp_path / "pytest.ini").write_text("[pytest]\npythonpath = tests/e2e\n", encoding="utf-8")
    (suite / "_cases.py").write_text(
        "import time\nclass Cases:\n    def test_in_a_class(self):\n        time.sleep(0.2)\n"
        "def test_imported():\n    time.sleep(0.2)\n", encoding="utf-8")
    for name in ("test_one.py", "test_two.py"):
        (suite / name).write_text(
            "from _cases import Cases, test_imported\nclass TestOwn(Cases):\n    pass\n", encoding="utf-8")
    monkeypatch.setattr(ci_shards, "REPO", tmp_path)
    took = tmp_path / "took.json"
    files = ["tests/e2e/test_one.py", "tests/e2e/test_two.py"]
    assert ci_shards.run_e2e((1, 1), files, took) == 0
    seconds = json.loads(took.read_text(encoding="utf-8"))["e2e"]
    assert sorted(seconds) == files and all(value >= 0.4 for value in seconds.values())


def test_only_a_run_number_is_passed_to_gh(monkeypatch):
    asked: list[int] = []
    monkeypatch.setattr(ci_shards, "update", lambda run_id: asked.append(run_id) or 0)
    assert ci_shards.main(["update", "45712858239"]) == 0
    for wrong in ("--repo=other/one", "latest", "1; rm"):
        with pytest.raises(SystemExit):
            ci_shards.main(["update", wrong])
    assert asked == [45712858239]


def test_a_path_outside_the_repository_and_the_temp_folders_is_refused(tmp_path, monkeypatch):
    assert ci_shards.contained(tmp_path / "x.json") == (tmp_path / "x.json").resolve()
    assert ci_shards.contained(REPO / ".pytest-tmp" / "x.json")
    outside = Path(REPO.anchor) / "elsewhere" / "x.json"
    for wrong in (outside, REPO / ".." / ".." / ".." / ".." / ".." / ".." / "x.json"):
        with pytest.raises(SystemExit):
            ci_shards.contained(wrong)
    with pytest.raises(SystemExit):
        ci_shards.write_durations(outside, "unit", {})
    assert not outside.exists()
    monkeypatch.setenv("RUNNER_TEMP", str(outside.parent))  # GitHub's own temp folder
    assert ci_shards.contained(outside) == outside.resolve()


# ── what may hold the runners the required checks wait for ───────────────
# Run 45723281289 (2026-11-25): the shards of main's run ended at 12 minutes
# and `Tests` and `Playwright smoke` started 19 minutes later. A job that needs
# others is queued only when they end, behind every job queued meanwhile: ten
# Dependabot pull requests' runs of 36 jobs each, and Coverage's six.

def queue_problems(ci: dict, coverage: dict, dependabot: dict) -> list[str]:
    problems = []
    group = str((ci.get("concurrency") or {}).get("group") or "")
    cancel = str((ci.get("concurrency") or {}).get("cancel-in-progress"))
    if group != "ci-${{ github.event_name }}-${{ github.event.pull_request.number || github.ref }}":
        problems.append("group by PR, coalesce main and isolate the schedule")
    if cancel != "${{ github.event_name != 'schedule' }}":
        problems.append("cancel superseded pushes and PRs only")
    events = ci.get(True) or ci.get("on") or {}
    if (events.get("push") != {"branches": ["main"]} or not events.get("schedule")
            or events.get("merge_group") != {"types": ["checks_requested"]}
            or events.get("pull_request") != {"branches": ["main"],
                                              "types": ["opened", "synchronize", "reopened"]}):
        problems.append("missing or filtered full/PR trigger")
    triggers = coverage.get(True) or coverage.get("on") or {}
    if "push" in triggers or "pull_request" in triggers:
        problems.append("Coverage runs on a push: its six jobs hold the runners CI's required checks wait for")
    for update in dependabot["updates"]:
        if update["package-ecosystem"] != "npm" and not update.get("groups"):
            problems.append(f"Dependabot opens one pull request per {update['package-ecosystem']} update")
    return problems


def _workflow(name: str) -> dict:
    return yaml.safe_load((REPO / ".github" / "workflows" / name).read_text(encoding="utf-8"))


def test_nothing_queues_ahead_of_the_required_checks_that_need_not():
    dependabot = yaml.safe_load((REPO / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    assert queue_problems(_workflow("ci.yml"), _workflow("coverage.yml"), dependabot) == []


def test_control_each_rule_finds_what_it_is_for():
    dependabot = yaml.safe_load((REPO / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    ci, coverage = _workflow("ci.yml"), _workflow("coverage.yml")
    assert len(queue_problems({**ci, "concurrency": None}, coverage, dependabot)) == 2
    every_push = {**ci, "concurrency": {**ci["concurrency"], "cancel-in-progress": True}}
    assert queue_problems(every_push, coverage, dependabot) == [
        "cancel superseded pushes and PRs only"]
    assert queue_problems(ci, {True: {"push": {"branches": ["main"]}}}, dependabot) != []
    one_each = {"updates": [{**u, "groups": None} for u in dependabot["updates"]]}
    assert any("github-actions" in p for p in queue_problems(ci, coverage, one_each))


def test_event_policy_and_local_preview_share_one_selector(monkeypatch):
    import prepush as shared

    pr = {"pull_request": {"base": {"sha": "base"}, "labels": []}}
    calls = []
    monkeypatch.setattr(shared, "changed_files", lambda base: ["docs/a.md"] if base == "base" else [])
    monkeypatch.setattr(shared, "pr_plan", lambda names: calls.append(names) or shared.full_plan("preview"))
    assert ci_shards.event_plan("pull_request", pr)["reason"] == "preview"
    pr["pull_request"]["labels"] = [{"name": "full-ci"}]
    for event in ("pull_request", "push", "schedule"):
        plan = ci_shards.event_plan(event, pr)
        assert all(plan["jobs"].values()) and plan["unit"] is plan["e2e"] is None
    assert calls == [["docs/a.md"]]
    assert ci_shards.event_plan("pull_request", {})["unit"] is None
    monkeypatch.setattr(shared, "changed_files", lambda base: (_ for _ in ()).throw(RuntimeError("no base")))
    pr["pull_request"]["labels"] = []
    assert ci_shards.event_plan("pull_request", pr)["unit"] is None


def test_the_label_is_read_from_the_pull_request_as_it_is_now(monkeypatch):
    import ci_delivery
    import prepush as shared

    asked = []

    def now(*names):
        monkeypatch.setattr(ci_delivery, "api", lambda path: asked.append(path) or {
            "labels": [{"name": name} for name in names]})

    monkeypatch.setattr(shared, "changed_files", lambda base: ["docs/a.md"])
    monkeypatch.setattr(shared, "pr_plan", lambda names: shared.full_plan("affected"))
    pr = {"pull_request": {"number": 7, "base": {"sha": "base"}, "labels": []}}

    def reason():
        return ci_shards.event_plan("pull_request", pr)["reason"]

    now("bug", "Full-CI")  # added after the event: a rerun sees it
    assert reason() == "full-ci label" and asked == ["pulls/7"]
    now("bug")
    pr["pull_request"]["labels"] = [{"name": "full-ci"}]  # taken off since
    assert reason() == "affected"
    for wrong in (OSError("no gh"), ValueError("not json"), subprocess.CalledProcessError(1, "gh"),
                  subprocess.TimeoutExpired("gh", 45)):
        monkeypatch.setattr(ci_delivery, "api", lambda path, error=wrong: (_ for _ in ()).throw(error))
        assert reason() == "the labels could not be read"
    for unclear in ({}, None, {"labels": None}, {"labels": [{}]}):
        monkeypatch.setattr(ci_delivery, "api", lambda path, answer=unclear: answer)
        plan = ci_shards.event_plan("pull_request", pr)
        assert plan["reason"] == "the labels could not be read" and plan["unit"] is None


def test_published_plan_runs_exact_partitions_and_empty_browser(monkeypatch, tmp_path):
    chosen = sorted(prepush.MANDATORY)
    smoke = ci_shards.browser_files()
    plan = {"unit": chosen, "e2e": sorted(smoke[:8]), "sha": "commit"}
    monkeypatch.setenv("GITHUB_SHA", "commit")

    def publish():
        for kind in ci_shards.KINDS:
            plan[kind + "_shards"] = ci_shards.plan_shards(plan, kind)
        monkeypatch.setenv("CI_SELECTION", json.dumps(plan))

    publish()
    out = tmp_path / "selected.txt"
    partitions = []
    for n in plan["unit_shards"]:
        assert ci_shards.main(["unit", "--shard", f"{n}/{len(plan['unit_shards'])}", "--out", str(out)]) == 0
        partitions.append(out.read_text().splitlines())
    always = ci_shards.ALWAYS_RUNS
    assert partition_problems(partitions, set(chosen), always) == []
    # Controls: without it in one shard, twice in one, and any other file twice.
    other = next(n for n in partitions[0] if n != always)
    assert partition_problems([partitions[0], *([n for n in part if n != always] for part in partitions[1:])], set(chosen), always)
    assert partition_problems([[*partitions[0], always], *partitions[1:]], set(chosen), always)
    assert partition_problems([partitions[0], [*partitions[1], other], *partitions[2:]], set(chosen), always)
    ran = []
    monkeypatch.setattr(ci_shards.subprocess, "call", lambda cmd, cwd: ran.append(cmd) or 1)
    for n in plan["e2e_shards"]:
        assert ci_shards.main(["e2e", "--planned", "--shard", f"{n}/{len(plan['e2e_shards'])}"]) == 1
    assert partition_problems([[n for n in cmd if n in smoke] for cmd in ran], set(smoke[:8])) == []
    ran.clear()
    plan["e2e"] = []
    publish()
    assert plan["e2e_shards"] == []  # no shard, and ci.yml does not start the job
    with pytest.raises(ValueError, match="count"):
        ci_shards.main(["e2e", "--planned", "--shard", "1/1"])
    assert not ran
    for wrong in ([smoke[0], smoke[0]], ["tests/e2e/test_gone.py"]):
        plan["e2e"] = wrong
        publish()
        with pytest.raises(ValueError):
            ci_shards.selected_files("e2e", (1, 1), smoke)
    plan["unit"] = chosen[1:]
    publish()
    with pytest.raises(ValueError, match="mandatory"):
        ci_shards.prepare_unit((1, 3), out)
    monkeypatch.setenv("GITHUB_SHA", "stale")
    with pytest.raises(ValueError, match="commit"):
        ci_shards.selected_files("e2e", (1, 1), smoke)


def _own_shard(name: str) -> dict:
    """A plan of the gates and *name*, with the shards the table gives."""
    plan = {"unit": sorted({*prepush.MANDATORY, name}), "e2e": [], "sha": "commit"}
    plan.update({f"{kind}_shards": ci_shards.plan_shards(plan, kind) for kind in ci_shards.KINDS})
    return plan


def test_no_selected_shard_is_made_of_tests_that_all_skip(monkeypatch, tmp_path):
    """A shard that passes nothing fails. This file skips in the Tests jobs
    (it needs a Postgres), and twelve shards once gave it one of its own."""
    monkeypatch.setenv("GITHUB_SHA", "commit")
    # Each gate has a shard, and the third has none.
    gates = sorted(prepush.MANDATORY)
    lone = "tests/test_pg_app_role.py"
    monkeypatch.setattr(ci_shards, "assign", lambda files, count, kind: [
        [f for f in files if f in gates and gates.index(f) % 2 == n] if n < 2 else
        [f for f in files if f == lone] for n in range(count)] if count == 3 else [[]] * count)
    plan = _own_shard(lone)
    assert plan["unit_shards"] == [1, 2, 3]
    monkeypatch.setenv("CI_SELECTION", json.dumps(plan))
    out, ran = tmp_path / "selected.txt", []
    for n in plan["unit_shards"]:
        assert ci_shards.prepare_unit((n, 3), out) == 0
        ran.append(out.read_text(encoding="utf-8").splitlines())
    assert all(prepush.MANDATORY.intersection(files) for files in ran)
    assert ran[2] == [lone, ci_shards.ALWAYS_RUNS]
    assert partition_problems(ran, {*gates, lone}, ci_shards.ALWAYS_RUNS) == []


def ways_out(source: str) -> list[str]:
    """What could keep a test of *source* from running: an import from
    outside the standard library (one that is missing, and pytest, whose
    marks, skips and fixtures are the way to do it), unittest, a fixture, a
    test that is not a plain function."""
    import ast

    tree = ast.parse(source)
    found = []
    for node in ast.walk(tree):
        names = [a.name for a in node.names] if isinstance(node, ast.Import) else (
            [("." * node.level) + (node.module or "")] if isinstance(node, ast.ImportFrom) else [])
        found += [f"imports {n}" for n in names if n.split(".")[0] not in sys.stdlib_module_names - {"unittest"}]
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name.lower().startswith("test"):
            plain = isinstance(node, ast.FunctionDef) and node in tree.body and not node.decorator_list and not (
                node.args.args or node.args.kwonlyargs or node.args.posonlyargs)
            found += [] if plain else [f"{node.name} is no plain function"]
        if isinstance(node, ast.Name) and node.id in ("pytestmark", "__test__"):
            found.append(node.id)
    return found


def test_the_gate_every_shard_is_given_runs_and_passes_here(monkeypatch):
    """Here is also Linux CI: this file is mandatory. Neither the durations
    table nor a word in the file's text has a say."""
    import fast_test

    gate = ci_shards.ALWAYS_RUNS
    assert gate in prepush.MANDATORY
    assert ways_out((REPO / gate).read_text(encoding="utf-8")) == []
    options = [gate, "--noconftest", "-m", "not slow"]
    code, log = fast_test.run_pytest(options, None)
    counts = fast_test._parse_summary(log)
    assert code == 0 and set(counts) == {"passed"} and counts["passed"] >= 1, log[-3000:]


def test_control_each_way_out_is_found():
    plain = "import re\nfrom pathlib import Path\ndef test_x():\n    skipped_in_merge_group = re.escape('skip')\n"
    assert ways_out(plain) == [], "a word is no way out"
    for planted in ("import pytest\n", "from pytest import importorskip\n", "import yaml\n", "import unittest\n",
                    "from . import helper\n", "def test_y(tmp_path): pass\n", "class TestA:\n    pass\n",
                    "import re\n@re.escape\ndef test_z(): pass\n", "pytestmark = []\n", "__test__ = False\n",
                    "def test_late():\n    import pytest\n"):
        assert ways_out(plain + planted), planted


@pytest.mark.parametrize("quickest", ["tests/test_branch_protection_runbook.py", "tests/test_metrics_say_what_they_name.py"])
def test_no_refresh_of_the_table_changes_the_gate(monkeypatch, quickest):
    """The quickest gate of a refreshed table was given: one with "skip" in a
    name, which turned a check of its text red, or one that may skip itself."""
    table = ci_shards.load_table("unit")
    monkeypatch.setattr(ci_shards, "load_table", lambda kind: {**table, quickest: 0.01})
    assert ci_shards.with_a_gate(["tests/test_pg_app_role.py"]) == ["tests/test_pg_app_role.py", ci_shards.ALWAYS_RUNS]
    # One gate of its own is not enough: this one is left out where its package is missing.
    assert ci_shards.with_a_gate(["tests/test_metrics_say_what_they_name.py"])[1:] == [ci_shards.ALWAYS_RUNS]
    assert ci_shards.with_a_gate([ci_shards.ALWAYS_RUNS]) == [ci_shards.ALWAYS_RUNS]


def test_every_specialist_tracks_its_inputs_and_rejects_unrelated_changes():
    inputs = prepush.workflow_tests()
    jobs = _jobs()
    paths = {
        "fresh-install": "setup.ps1", "upgrade-drill": "scripts/upgrade_drill.py",
        "document-worker-container": "deploy/document-worker/Dockerfile",
        "postgres": "kazma-core/kazma_core/stores/knowledge.py",
        "pgvector": "kazma-core/kazma_core/memory/vector_engine.py",
        "second-lock-pgvector": "kazma-core/kazma_core/db/row_security.py",
        "recovery-drills": "kazma-core/kazma_core/backup/restic_repo.py",
        "temporal-recovery-drill": "kazma-core/kazma_core/swarm/durable_temporal.py",
        "windows-selector-loop": "kazma-core/kazma_core/process_start.py",
        "windows-only": "kazma-core/kazma_core/windows_trust.py",
        "runtime-compatibility": "kazma-core/kazma_core/runtime/ownership.py",
    }
    assert paths.keys() == prepush.SPECIALISTS.keys()
    assert not any(prepush.specialists(["docs/readme.md"], [], inputs).values())
    for job, path in paths.items():
        assert prepush.specialists([path], [], inputs)[job]
        steps = jobs[job]["steps"]
        named = set(re.findall(r"tests/test_\w+\.py", " ".join(str(s.get("run", "")) for s in steps)))
        for name in named:
            assert prepush.specialists([name], [name], inputs)[job], name
    for job, name in (("postgres", "tests/test_memory_pg_primary.py"),
                      ("pgvector", "tests/test_memory_benchmark_pg.py"),
                      ("second-lock-pgvector", "tests/test_pg_row_security.py")):
        assert prepush.specialists([name], [name], inputs)[job]
    assert inputs["playwright-smoke"] == set(ci_shards.browser_files())
    assert inputs["unified-turn-lifecycle"] >= ci_shards.LIFECYCLE


def test_merge_group_runs_every_shard_and_specialist():
    plan = ci_shards.event_plan("merge_group", {"merge_group": {"base_sha": "base", "head_sha": "queued"}})
    assert plan == prepush.full_plan("merge_group")
    for kind in ("unit", "e2e"):
        assert len(ci_shards.plan_shards(plan, kind)) == _full_count(kind)


def test_control_triggers_cannot_filter_the_workflow_or_drop_nightly():
    ci = _workflow("ci.yml")
    triggers = ci[True]
    for broken in ({k: v for k, v in triggers.items() if k != "merge_group"},
                   {**triggers, "schedule": []}, {**triggers, "pull_request": {"paths": ["tests/**"]}},
                   {**triggers, "push": {"branches": ["other"]}},
                   # A label would cancel the run in progress and start another.
                   {**triggers, "pull_request": {**triggers["pull_request"], "types": [
                       *triggers["pull_request"]["types"], "labeled"]}}):
        assert queue_problems({**ci, True: broken}, _workflow("coverage.yml"), {"updates": []})


def test_actions_output_round_trip_and_commit_binding(monkeypatch, tmp_path):
    plan = prepush.full_plan("push")
    event = tmp_path / "event.json"
    event.write_text("{}", encoding="utf-8")
    output = tmp_path / "output"
    summary = tmp_path / "summary"
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.setenv("GITHUB_SHA", "tested")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert ci_shards.main(["plan"]) == 0  # no repository and no whole commit: nothing is asked
    line = output.read_text(encoding="utf-8")
    assert line.startswith("selection=")
    payload = line.removeprefix("selection=")
    value = json.loads(payload)
    assert value["jobs"] == ci_shards.deep_jobs(plan) and all(value["jobs"].values()) and value["sha"] == "tested"
    assert "12 shards" in summary.read_text(encoding="utf-8")
    monkeypatch.setenv("CI_SELECTION", payload)
    assert ci_shards.selected_files("unit", (1, 12), []) is None
    with pytest.raises(ValueError, match="count"):
        ci_shards.selected_files("unit", (1, 3), [])
    monkeypatch.setenv("CI_SELECTION", "")
    with pytest.raises(ValueError):
        ci_shards.selected_files("unit", (1, 12), [])
