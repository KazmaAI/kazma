"""The chunk runner must isolate a hang in two runs, not a hundred and sixty.

`--timeout-method=thread` kills the process when a test hangs, so the chunk's
tally dies with it. The runner then re-ran every one of that chunk's ~160 files
in its own process to find the culprit — and on CI the culprit is usually the
FOURTH file, so ~156 of those runs were pure waste. That doubled the job's wall
clock (1,034s green versus 1,693s when a chunk died) on every run where a chunk
hung, which was most of them.

pytest -q prints a progress line per file before it dies, so the culprit is
already in the output nobody was reading. `last_file_reached` recovers it; the
caller then re-runs the chunk MINUS that file as one process, plus the file
alone.

Since 2026-12-23 each process also writes every test's outcome as it ends
(scripts/fast_test_results.py), so what it finished before it died is not run
again; the output is read only when a process wrote nothing.
"""

from __future__ import annotations

import contextlib
import importlib.util
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[1]


def _runner():
    spec = importlib.util.spec_from_file_location(
        "fast_test_mod", REPO / "scripts" / "fast_test.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


class _FakeProc:
    """A finished pytest process, for tests that intercept ``_start``."""

    returncode = 0

    def communicate(self, timeout=None):
        return "1 passed in 0.1s", ""


class _FakeTree:
    def kill(self) -> None:
        pass

    def close(self) -> None:
        pass


def _no_budget_decides(monkeypatch) -> None:
    """From here on a machine so slow that whatever time a child process is
    given is over before it has done anything. A test that only needs a real
    child passes on it: it waits for the child to end, and gives it no time.
    A child that never ends is ended by the test's own limit (pytest-timeout),
    like anything else that hangs."""
    communicate = subprocess.Popen.communicate

    def too_slow(proc, input=None, timeout=None):
        if timeout is not None:
            raise subprocess.TimeoutExpired(proc.args, timeout)
        return communicate(proc, input)

    monkeypatch.setattr(subprocess.Popen, "communicate", too_slow)


def _few_plugins(monkeypatch) -> None:
    """A child pytest loads the one plugin the runner needs: every installed
    one is three quarters of its start (0.5 s instead of 1.8, 2026-12-24)."""
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setenv("PYTEST_PLUGINS", "pytest_timeout")


#: The exact shape CI produced on 2026-09-20, trimmed.
_KILLED_CHUNK_LOG = """============================= test session starts ==============================
collected 2252 items / 2 skipped
kazma-core/kazma_core_tests/integration/test_multi_platform.py ......... [  0%]
kazma-core/kazma_core_tests/unit/test_reliability.py ................... [  1%]
kazma-core/tests/test_empty_answer_recovery.py ....                      [  2%]
kazma-core/tests/test_github_app_integration.py ....+++++++++ Timeout ++++++++++
~~~~~~~~~~~ Stack of MainThread (140366038940544) ~~~~~~~~~~~
  File "/x/_pytest/runner.py", line 184, in pytest_runtest_call
"""


def test_the_culprit_is_recovered_from_a_killed_chunk() -> None:
    """The hung file is named in the output; find it there."""
    mod = _runner()
    assert (
        mod.last_file_reached(_KILLED_CHUNK_LOG)
        == "kazma-core/tests/test_github_app_integration.py"
    )


def test_no_progress_lines_is_not_a_crash() -> None:
    """A chunk that printed nothing must yield None, not raise or guess."""
    mod = _runner()
    assert mod.last_file_reached("") is None
    assert mod.last_file_reached("collected 0 items\n") is None


def test_a_clean_run_names_its_last_file() -> None:
    """On a healthy chunk the last file is simply the last one printed."""
    mod = _runner()
    log = (
        "tests/test_a.py ....   [ 30%]\n"
        "tests/test_b.py ..     [ 70%]\n"
        "tests/test_c.py .      [100%]\n"
        "===== 7 passed in 1.20s =====\n"
    )
    assert mod.last_file_reached(log) == "tests/test_c.py"


@pytest.mark.parametrize(
    "line,expected",
    [
        ("kazma-ui/kazma_ui_tests/test_x.py ..  [ 5%]", "kazma-ui/kazma_ui_tests/test_x.py"),
        ("tests/e2e/test_smoke.py s            [ 9%]", "tests/e2e/test_smoke.py"),
    ],
)
def test_progress_line_shapes(line: str, expected: str) -> None:
    """Both nested package tests and skipped-first files parse."""
    assert _runner().last_file_reached(line + "\n") == expected


@pytest.mark.parametrize(
    ("cpus", "expected"),
    [(32, 8), (16, 8), (8, 8), (4, 4), (1, 2), (None, 4)],
)
def test_the_default_chunk_count_is_capped(cpus, expected) -> None:
    """One chunk per CPU started 32 torch-loading pytest processes on a
    32-thread box: 12 died in torch's embedding and the run took 23 minutes
    (2026-09-25). README's plain `python scripts/fast_test.py` must be safe."""
    assert _runner().default_chunk_count(cpus) == expected


def test_the_uncapped_default_would_start_one_chunk_per_cpu() -> None:
    """Negative control: the old default on the same box."""

    def old_default(cpus):
        return max(2, (cpus or 4))

    assert old_default(32) == 32 != _runner().default_chunk_count(32)


# ── a run never starves the server on the same machine ──────────────────

#: A test that prints the priority of the pytest process running it: on
#: Windows the CPU class, the memory priority (5 normal, 2 low) and the I/O
#: priority (2 normal, 1 low); elsewhere the nice value.
_PRIORITY_PROBE = '''
import os


def _priority():
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        k = ctypes.WinDLL("kernel32", use_last_error=True)
        nt = ctypes.WinDLL("ntdll")
        k.GetCurrentProcess.restype = wintypes.HANDLE
        k.GetPriorityClass.argtypes = [wintypes.HANDLE]
        k.GetProcessInformation.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        nt.NtQueryInformationProcess.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p]
        me = k.GetCurrentProcess()
        memory, io = wintypes.ULONG(0), wintypes.ULONG(0)
        assert k.GetProcessInformation(me, 0, ctypes.byref(memory), 4)
        assert nt.NtQueryInformationProcess(me, 33, ctypes.byref(io), 4, None) == 0
        return hex(k.GetPriorityClass(me)), memory.value, io.value
    return "nice", os.nice(0), 0


def test_report_priority():
    print("PRIORITY", *_priority())
'''

#: Starts the command it is given from a parent at normal priority. A child
#: inherits its parent's memory and I/O priority (measured: even when it is
#: created at the NORMAL class), so under the runner itself -- where this test
#: runs lowered -- the old command would report the runner's priority, and
#: the negative control would prove nothing.
_NORMAL_PARENT = r'''
import os, subprocess, sys
if os.name == "nt":
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32"); nt = ctypes.WinDLL("ntdll")
    k.GetCurrentProcess.restype = wintypes.HANDLE
    k.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k.SetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    nt.NtSetInformationProcess.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG]
    me = k.GetCurrentProcess()
    memory, io = wintypes.ULONG(5), wintypes.ULONG(2)
    assert k.SetPriorityClass(me, 0x20)
    assert k.SetProcessInformation(me, 0, ctypes.byref(memory), 4)
    assert nt.NtSetInformationProcess(me, 33, ctypes.byref(io), 4) == 0
sys.exit(subprocess.run(sys.argv[1:]).returncode)
'''


def _priority_of(cmd: list[str], cwd: Path) -> tuple[str, int, int]:
    import re
    import subprocess
    import sys

    python = getattr(sys, "_base_executable", None) or sys.executable
    done = subprocess.run([python, "-c", _NORMAL_PARENT, *cmd, "-s"], cwd=str(cwd),
                          capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    found = re.search(r"PRIORITY (\S+) (\d+) (\d+)", done.stdout)
    assert done.returncode == 0 and found, done.stdout + done.stderr
    return found.group(1), int(found.group(2)), int(found.group(3))


def test_a_chunk_runs_below_a_normal_program(tmp_path, monkeypatch) -> None:
    """2026-09-29: two minutes into a 4-chunk run on the machine that also
    runs the live install, the server's event loop froze for 18.5 s. Every
    pytest process the runner starts now lowers itself before pytest imports
    anything: CPU below normal, memory and I/O priority low."""
    probe = tmp_path / "test_priority_probe.py"
    probe.write_text(_PRIORITY_PROBE, encoding="utf-8")
    runner = _runner()
    _few_plugins(monkeypatch)
    _no_budget_decides(monkeypatch)

    lowered = _priority_of(runner.pytest_command([str(probe)], background=True), tmp_path)
    # Negative control: the old command, from the same normal parent.
    normal = _priority_of(runner.pytest_command([str(probe)], background=False), tmp_path)

    if lowered[0] == "nice":
        assert lowered[1] > normal[1] or lowered[1] == 19, (lowered, normal)
    else:
        assert lowered == ("0x4000", 2, 2), lowered     # BELOW_NORMAL, memory low, I/O as it was
        assert normal == ("0x20", 5, 2), normal         # NORMAL, memory normal, I/O normal


def test_the_lowered_priority_does_not_slow_the_tests() -> None:
    """Measured on 476 SQLite-heavy tests, one process each (2026-09-30):
    normal 87 s, CPU + memory lowered 78-80 s, low I/O priority as well
    147-199 s -- and a full run with it had every chunk hit its timeout.
    Windows' background mode was worse: ``import torch`` took 244 s, not 4.4.
    The bootstrap touches neither."""
    bootstrap = _runner()._BACKGROUND_BOOTSTRAP
    assert "0x00100000" not in bootstrap and "0x100000" not in bootstrap, "no background mode"
    assert "NtSetInformationProcess" not in bootstrap, "no I/O priority change"
    assert "0x4000" in bootstrap and "SetProcessInformation(me, 0," in bootstrap


def test_each_pytest_process_gets_its_share_of_math_threads(monkeypatch) -> None:
    """torch, MKL and OpenBLAS start a thread per CPU in every process: four
    chunks on 32 CPUs would ask for 128. Each gets the CPUs over the chunks,
    unless the caller set a cap."""
    runner = _runner()
    seen: list[dict] = []

    def fake_start(cmd, env):
        seen.append(env or {})
        return _FakeProc(), _FakeTree()

    monkeypatch.setattr(runner, "_start", fake_start)
    monkeypatch.setattr(runner, "THREADS_PER_PROCESS", 8)
    for var in runner._THREAD_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("MKL_NUM_THREADS", "2")          # the caller's cap wins
    runner.run_pytest(["tests/test_x.py"], 10)
    env = seen[0]
    assert (env["OMP_NUM_THREADS"], env["MKL_NUM_THREADS"], env["OPENBLAS_NUM_THREADS"]) == ("8", "2", "8")

    # Negative control: without a share (the old runner), nothing is capped.
    monkeypatch.setattr(runner, "THREADS_PER_PROCESS", None)
    runner.run_pytest(["tests/test_x.py"], 10)
    assert "OMP_NUM_THREADS" not in seen[1]


def test_a_worktrees_tests_import_the_worktrees_code(tmp_path, monkeypatch) -> None:
    """2026-12-23: 17 of 493 files could not even be collected in a worktree;
    the others were testing the main checkout's code."""
    runner = _runner()
    monkeypatch.setattr(runner, "REPO", tmp_path)
    monkeypatch.delenv("PYTHONPATH", raising=False)
    (tmp_path / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
    paths = runner.pytest_env()["PYTHONPATH"].split(os.pathsep)
    assert paths[0] == str(tmp_path) and str(tmp_path / "kazma-core") in paths
    monkeypatch.setenv("PYTHONPATH", "the caller's")
    assert runner.pytest_env()["PYTHONPATH"] == "the caller's"
    # Control: a checkout of its own (CI's) is installed itself, and gets nothing.
    monkeypatch.delenv("PYTHONPATH")
    (tmp_path / ".git").unlink()
    (tmp_path / ".git").mkdir()
    assert "PYTHONPATH" not in runner.pytest_env()


def test_the_runner_starts_every_pytest_through_the_command_builder(monkeypatch) -> None:
    """Every run -- chunks and the per-file retries -- goes through
    ``run_pytest``, which builds its command with ``pytest_command``."""
    import ast

    runner = _runner()
    seen: list[list[str]] = []

    def fake_start(cmd, env):
        seen.append(cmd)
        return _FakeProc(), _FakeTree()

    monkeypatch.setattr(runner, "_start", fake_start)
    runner.run_pytest(["tests/test_x.py"], 10)
    basetemp = [a for a in seen[0] if a.startswith("--basetemp=")]
    assert len(basetemp) == 1, "every run has a temporary folder of its own"
    assert [a for a in seen[0] if a not in basetemp] == runner.pytest_command(["tests/test_x.py"])
    assert seen[0][1:4] == ["-P", "-c", runner._BACKGROUND_BOOTSTRAP], "background is the default"

    # One process launch in the whole runner, inside ``_start`` (which only
    # ``run_pytest`` calls), so no pytest process escapes the command builder.
    tree = ast.parse((REPO / "scripts" / "fast_test.py").read_text(encoding="utf-8"))
    spawners = sorted(
        getattr(node.func, "attr", getattr(node.func, "id", ""))
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and getattr(node.func, "attr", getattr(node.func, "id", "")) in {"run", "Popen", "call", "check_output"}
    )
    assert spawners == ["Popen"], f"one process launch, in _start: {spawners}"
    callers = sorted(
        fn.name
        for fn in ast.walk(tree)
        if isinstance(fn, ast.FunctionDef)
        for node in ast.walk(fn)
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "_start"
    )
    assert callers == ["run_pytest"], callers


# ── a timeout ends the whole run, and bounds the wait (2026-09-30) ──────
#
# A 4-chunk run took 1 h 22 min: ``subprocess.run(timeout=)`` killed only
# the direct child (on Windows the venv's launcher, not the interpreter
# running the tests), then waited with no timeout for the output pipe the
# interpreter still held; a test's own child was orphaned for over an hour.
# These run REAL processes: a pytest run whose test starts a grandchild.

_GRANDCHILD_TEST = '''
import os
import subprocess
import sys
import time


def test_leaves_a_grandchild():
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(600)  # " + os.environ["KZ_MARKER"]],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    with open(os.environ["KZ_PID_FILE"], "w") as f:
        f.write(str(child.pid))
    if os.environ.get("KZ_HANG") == "1":
        time.sleep(600)
'''


def _grandchild_run(tmp_path: Path, monkeypatch, *, hang: bool) -> tuple[list[str], Path]:
    """pytest args for a run of the probe, isolated from the repo's config,
    and the file its child's pid comes to. The folder that file is in has a
    name no other run has: it is in the command line of every process of this
    one, the pytest that runs the folder's test and the child it starts."""
    marker = f"kz-probe-{uuid.uuid4().hex}"
    folder = tmp_path / marker
    folder.mkdir()
    test = folder / "test_grandchild_probe.py"
    test.write_text(_GRANDCHILD_TEST, encoding="utf-8")
    ini = folder / "pytest.ini"
    ini.write_text("[pytest]\n", encoding="utf-8")
    pid_file = folder / "grandchild.pid"
    monkeypatch.setenv("KZ_MARKER", marker)
    monkeypatch.setenv("KZ_PID_FILE", str(pid_file))
    monkeypatch.setenv("KZ_HANG", "1" if hang else "0")
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")  # the probe needs none, and they are most of its start
    return [str(test), "-c", str(ini), "--rootdir", str(folder), "--noconftest"], pid_file


#: Seconds after which something that has to come is called a hang, below the
#: test's own limit so that it cleans up. A busy machine once needed a minute
#: to start one pytest: nothing here is judged by a shorter time.
_HANGS_AFTER = 100


def _holds_something(path: Path) -> bool:
    """Whether a child has said it here. A file is there before its first byte
    is: a child ended between the two has said nothing, and does it again."""
    with contextlib.suppress(OSError):
        return path.stat().st_size > 0
    return False


def waits_for_a_file_to_exist(source: str) -> list[int]:
    """The loops that wait for a file to be there, which is before it says anything."""
    import ast

    return sorted(loop.lineno for loop in ast.walk(ast.parse(source)) if isinstance(loop, ast.While) and any(
        isinstance(node, ast.Attribute) and node.attr in ("exists", "is_file") for node in ast.walk(loop.test)))


def test_no_wait_here_takes_a_file_for_what_it_says(tmp_path) -> None:
    """A child was ended between opening its file and writing to it. Its next
    run found the file empty, took itself for the first, and hung (2026-12-24)."""
    assert waits_for_a_file_to_exist(Path(__file__).read_text(encoding="utf-8")) == []
    # Controls: the wait as it was, and the moment it took for the event.
    assert waits_for_a_file_to_exist("def f(reached):\n    while not reached.exists():\n        pass\n") == [2]
    said = tmp_path / "teardown"
    with open(said, "a") as f:
        assert said.exists() and not _holds_something(said)
        f.write("x")
    assert _holds_something(said) and not _holds_something(tmp_path / "none")


def _started(pid_file: Path) -> bool:
    """Whether the probe's test came to start its child, and to say so."""
    deadline = time.monotonic() + _HANGS_AFTER
    while not _holds_something(pid_file) and time.monotonic() < deadline:
        time.sleep(0.1)
    return _holds_something(pid_file)


def _alive(pid_file: Path) -> bool:
    """Whether the probe's grandchild (by its marker, not a reused PID) runs."""
    import psutil

    try:
        proc = psutil.Process(int(pid_file.read_text()))
        return (
            proc.is_running()
            and proc.status() not in (psutil.STATUS_ZOMBIE, psutil.STATUS_DEAD)
            and pid_file.parent.name in " ".join(proc.cmdline())
        )
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return False


def _stays_alive(pid_file: Path, seconds: float) -> bool:
    """Alive at every check across the whole window (not just at one instant)."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not _alive(pid_file):
            return False
        time.sleep(0.1)
    return True


def _gone(pid_file: Path) -> bool:
    deadline = time.monotonic() + _HANGS_AFTER
    while time.monotonic() < deadline:
        if not _alive(pid_file):
            return True
        time.sleep(0.2)
    return False


def _marked(marker: str) -> list:
    """The processes with *marker* in their command line. An orphan has no
    parent left to find it by."""
    import psutil

    return [proc for proc in psutil.process_iter(["cmdline"]) if marker in " ".join(proc.info.get("cmdline") or [])]


def _reap(pid_file: Path) -> None:
    """Kill what this probe run left behind (the negative control does), and
    nothing else: several checkouts run this file at once on one PC."""
    import psutil

    for proc in _marked(pid_file.parent.name):
        with contextlib.suppress(psutil.Error):
            proc.kill()


def test_a_run_reaps_no_other_runs_processes(tmp_path, monkeypatch) -> None:
    """The marker was one constant for every run: one checkout's cleanup
    killed the child another's test was watching (2026-12-24)."""
    runner = _runner()
    runs, started = [], []
    try:
        for name in ("one", "other"):
            (tmp_path / name).mkdir()
            args, pid_file = _grandchild_run(tmp_path / name, monkeypatch, hang=True)
            runs.append(pid_file)
            started.append(subprocess.Popen(runner.pytest_command(args), cwd=str(REPO), env=runner.pytest_env(),
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        one, other = runs
        assert _started(one) and _started(other), "the probes never ran"
        _reap(one)
        assert _gone(one) and _stays_alive(other, 1.0), "a run's cleanup reached another run"
        assert started[1].poll() is None, "its pytest runs on too"
        # Control: by what the two have in common, as before, the other goes as
        # well. Only its own child is killed here: this PC has other runs.
        common = os.path.commonprefix([one.parent.name, other.parent.name])
        assert common.startswith("kz-probe-")
        for proc in _marked(common):
            if proc.pid == int(other.read_text()):
                proc.kill()
        assert _gone(other)
    finally:
        for pid_file in runs:
            _reap(pid_file)
        for proc in started:
            proc.wait()


def test_a_timeout_kills_the_whole_tree_and_bounds_the_wait(tmp_path, monkeypatch) -> None:
    runner = _runner()
    args, pid_file = _grandchild_run(tmp_path, monkeypatch, hang=True)
    waits: list[float | None] = []
    communicate = subprocess.Popen.communicate

    def the_time_is_over_once_the_child_runs(proc, input=None, timeout=None):
        waits.append(timeout)
        return communicate(proc, input, 0.1 if len(waits) == 1 and _started(pid_file) else timeout)

    monkeypatch.setattr(subprocess.Popen, "communicate", the_time_is_over_once_the_child_runs)
    try:
        code, log = runner.run_pytest(args, timeout=5)
        assert code == 124, log[-2000:]
        assert _holds_something(pid_file), "the probe never ran: " + log[-2000:]
        assert waits == [5, runner._DRAIN_S], "a wait for the run's output has no bound, or another"
        assert _gone(pid_file), "a test's child outlived its timed-out run"
    finally:
        _reap(pid_file)


def test_killing_only_the_direct_child_leaves_the_tree_running(tmp_path, monkeypatch) -> None:
    """Negative control: the old kill (the direct child only) orphans the rest
    -- the grandchild the test started keeps running."""
    runner = _runner()
    args, pid_file = _grandchild_run(tmp_path, monkeypatch, hang=True)
    proc = subprocess.Popen(
        runner.pytest_command(args), cwd=str(REPO), env=runner.pytest_env(),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        assert _started(pid_file), "the probe never ran"
        proc.kill()
        proc.wait(timeout=_HANGS_AFTER)
        assert _stays_alive(pid_file, 1.5), "expected the orphan the old kill leaves"
    finally:
        _reap(pid_file)


@pytest.mark.skipif(
    os.name != "nt",
    reason="POSIX reaps only on timeout: after a finished run the group id may be reused",
)
def test_a_finished_run_reaps_what_its_tests_left_running(tmp_path, monkeypatch) -> None:
    runner = _runner()
    args, pid_file = _grandchild_run(tmp_path, monkeypatch, hang=False)
    _no_budget_decides(monkeypatch)
    try:
        code, log = runner.run_pytest(args, timeout=None)
        assert code == 0, log[-2000:]
        assert _gone(pid_file), "a finished run left its test's child running"
    finally:
        _reap(pid_file)


# ── a chunk's budget follows its size; running out of time is not a crash ─

def test_a_budget_follows_what_the_files_took(monkeypatch) -> None:
    runner = _runner()
    files = [REPO / "tests" / f"test_fake_{i}.py" for i in range(53)]
    table = {runner.name_of(f): 500 / 53 for f in files}
    monkeypatch.setattr(runner, "measured_seconds", lambda: table)
    # 53 files that take 500 s: a slow runner needed about 950 (2026-12-22).
    assert runner.chunk_timeout_for(files, None) == pytest.approx(1500)
    assert runner.chunk_timeout_for(files[:5], None) == runner._MIN_CHUNK_TIMEOUT
    assert runner.chunk_timeout_for(files, 700.0) == 700.0  # an explicit value wins
    monkeypatch.setattr(runner, "BUDGET_FACTOR", 2.0)
    assert runner.chunk_timeout_for(files, None) == pytest.approx(3000)
    monkeypatch.setattr(runner, "BUDGET_FACTOR", 1.0)
    # A file nobody measured counts as one of ten seconds.
    table.clear()
    assert runner.chunk_timeout_for(files, None) == pytest.approx(3 * 10 * 53)
    # Negative control: the budget by the number of files gave those 53 the floor.
    assert max(900.0, 10.0 * len(files)) == 900.0 < 950


@pytest.mark.parametrize('old_limit', [False, True], ids=['fixed', 'old-180s-control'])
def test_a_long_file_recovered_alone_is_not_called_a_hang(monkeypatch, capsys, old_limit) -> None:
    """CI 2026-11-11: a slow runner sent a chunk to per-file recovery, and a
    fixed 180 s per file killed tests/test_guard_integration.py (25 tests
    against real guard processes, minutes when healthy) at its tenth test --
    reported POISON, the build red. A file run alone gets a one-file chunk's
    budget; the hang diagnosis gets the same, or it names whatever test was
    running when a shorter clock ran out."""
    runner = _runner()
    file = REPO / "tests" / "test_fake_0.py"
    assert runner.file_timeout_for(file, None, None) == runner._MIN_CHUNK_TIMEOUT
    assert runner.file_timeout_for(file, None, 1500.0) == 1500.0
    assert runner.file_timeout_for(file, 240.0, 1500.0) == 240.0  # an explicit value wins
    _drive_main(runner, monkeypatch, lambda n: 0)
    if old_limit:
        monkeypatch.setattr(runner.sys, 'argv', ['fast_test.py', '--chunks', '2',
                                                 '--file-timeout', '180'])
    budgets: list[float] = []

    def chunk(idx, files, timeout):
        code, log = -11, ''
        if len(files) == 1:
            budgets.append(timeout)
            # a healthy file that needs 300 s
            code, log = (0, '1 passed in 300.0s') if timeout >= 300 else (runner.OutOfTime(), 'timed out')
        return dict(idx=idx, code=code, counts=runner._parse_summary(log), failed=[], log=log, files=files)

    monkeypatch.setattr(runner, 'run_chunk', chunk)
    monkeypatch.setattr(runner, 'run_pytest', lambda args, timeout: budgets.append(timeout) or (runner.OutOfTime(), ''))
    assert runner.main() == (1 if old_limit else 0)
    assert ('POISON' in capsys.readouterr().out) is old_limit
    assert budgets and set(budgets) == {180.0 if old_limit else runner._MIN_CHUNK_TIMEOUT}


#: GitHub's own variables: a run of ``main`` in a test must not write into the
#: job's real summary, warnings or recoveries file.
_GITHUB_VARS = ("GITHUB_ACTIONS", "GITHUB_STEP_SUMMARY", "RUNNER_TEMP")


def _drive_main(runner, monkeypatch, code_for) -> list[int]:
    """Run ``main`` over 8 fake files in 2 chunks; ``code_for(n_files)`` is the
    exit code a chunk of that size gets. Returns the sizes it was run at."""
    files = [REPO / "tests" / f"test_fake_{i}.py" for i in range(8)]
    sizes: list[int] = []

    def fake_run_chunk(idx, chunk, timeout):
        sizes.append(len(chunk))
        code = code_for(len(chunk))
        counts = {"passed": len(chunk)} if code == 0 else {}
        return {"idx": idx, "code": code, "counts": counts, "failed": [], "log": "", "files": chunk}

    monkeypatch.setattr(runner, "discover_test_files", lambda: files)
    monkeypatch.setattr(runner, "run_chunk", fake_run_chunk)
    monkeypatch.setattr(runner, "MIN_EXPECTED_PASSED", 1)
    monkeypatch.setattr(runner.sys, "argv", ["fast_test.py", "--chunks", "2"])
    # The machine's own quiet-hours schedule (.kazma/fast_test.json) must not
    # reach a test of main(): inside its hours it doubled every budget (a run
    # at 08:00 Kuwait time failed the budget test, 2026-11-18) and held the
    # test process itself to fewer cores.
    monkeypatch.setattr(runner, "read_schedule", lambda: None)
    monkeypatch.setattr(runner, "limit_to_cores", lambda cores: False)
    for var in _GITHUB_VARS:
        monkeypatch.delenv(var, raising=False)
    return sizes


def test_a_timed_out_chunk_is_split_into_parallel_pieces(monkeypatch, capsys) -> None:
    runner = _runner()
    sizes = _drive_main(runner, monkeypatch, lambda n: runner.OutOfTime() if n > 2 else 0)

    def serial(*a, **kw):
        raise AssertionError("a timed-out chunk fell back to one process per file")

    monkeypatch.setattr(runner, "run_pytest", serial)
    assert runner.main() == 0
    out = capsys.readouterr().out
    assert "8 passed" in out and "parallel pieces" in out
    assert sizes[:2] == [4, 4] and max(sizes[2:]) <= 2, sizes


def test_a_crashed_chunk_still_goes_to_isolation(monkeypatch, capsys) -> None:
    """The split is for running out of TIME. A crash still isolates its
    culprit file by file (a segfault is not fixed by smaller pieces)."""
    runner = _runner()
    sizes = _drive_main(runner, monkeypatch, lambda n: -11 if n > 1 else 0)
    assert runner.main() == 0
    assert sizes == [4, 4] + [1] * 8, "each file of a crashed chunk by itself"
    assert "parallel pieces" not in capsys.readouterr().out


@pytest.mark.parametrize('exit_code', [0, 1])
@pytest.mark.parametrize('original_boundary', [False, True], ids=['fixed', 'original-control'])
def test_file_recovery_without_a_terminal_tally_cannot_disappear(monkeypatch, capsys, exit_code, original_boundary) -> None:
    """pytest-timeout exits 1 without a summary; that is not a passed file."""
    runner = _runner()
    _drive_main(runner, monkeypatch, lambda n: 0)
    if original_boundary:  # a benign exit code was enough
        monkeypatch.setattr(runner, 'needs_recovery', lambda r: r['code'] not in runner._BENIGN_EXIT_CODES)

    def chunk(idx, files, timeout):
        code, log = (-11, '') if idx == 0 and len(files) == 4 else (0, f'{len(files)} passed in 0.1s')
        if len(files) == 1:
            code, log = exit_code, 'tests/test_fake.py ..........\n+++ Timeout +++\n'
        return dict(idx=idx, code=code, counts=runner._parse_summary(log), failed=[], log=log, files=files)

    monkeypatch.setattr(runner, 'run_chunk', chunk)
    assert runner.main() == (0 if original_boundary else 1)
    out = capsys.readouterr().out
    # Without a tally: a test over its limit twice (exit 1), or no verdict at all.
    assert ('  FAILED tests/test_fake_0.py' in out) is (not original_boundary and exit_code == 1)
    assert ('POISON' in out) is (not original_boundary and exit_code == 0)


def test_file_recovery_accepts_no_tests_collected_as_an_explicit_skip(monkeypatch, capsys) -> None:
    runner = _runner()
    # One measurable file plus optional importorskip files keeps the normal
    # sanity floor meaningful, while exit 5 alone is an explicit skip.
    ends = iter([-11, -11, 0] + [5] * 7)
    _drive_main(runner, monkeypatch, lambda n: next(ends))
    assert runner.main() == 0
    assert 'POISON' not in capsys.readouterr().out and next(ends, None) is None


@pytest.mark.parametrize('exit_code', [124, -11], ids=['shutdown-timeout', 'post-summary-crash'])
def test_recovered_terminal_tallies_are_counted_once(monkeypatch, capsys, exit_code):
    runner = _runner()
    _drive_main(runner, monkeypatch, lambda n: 0)
    printed = []

    def chunk(idx, files, timeout):
        count = len(files)
        ended = runner.OutOfTime() if exit_code == 124 else exit_code
        log = f'{count} passed, {count} skipped, {count} deselected in 0.1s'
        printed.append(count)
        return dict(idx=idx, code=ended if count > 2 else 0,
            counts=runner._parse_summary(log), failed=[], log=log, files=files)
    monkeypatch.setattr(runner, 'run_chunk', chunk)
    assert runner.main() == 0
    assert '8 deselected, 8 passed, 8 skipped' in capsys.readouterr().out
    assert sum(printed) == 16  # the control: every tally that was printed, added


def test_recovery_never_erases_an_observed_failure_from_a_timed_out_chunk(monkeypatch, capsys):
    runner = _runner()
    _drive_main(runner, monkeypatch, lambda n: 0)
    def chunk(idx, files, timeout):
        failing = len(files) > 2 and idx == 0
        log = f'{len(files)} passed' + (', 1 failed' if failing else '') + ' in 0.1s'
        return dict(idx=idx, code=runner.OutOfTime() if failing else 0, counts=runner._parse_summary(log),
            failed=['tests/test_fake_0.py::observed_failure'] if failing else [], log=log, files=files)
    monkeypatch.setattr(runner, 'run_chunk', chunk)
    assert runner.main() == 1
    output = capsys.readouterr().out
    assert '8 passed' in output and 'observed_failure' in output


@pytest.mark.parametrize('phase', ['split-piece', 'minus-suspect', 'per-file'])
def test_nested_recovery_keeps_observed_failures_before_a_clean_retry(monkeypatch, capsys, phase):
    runner = _runner()
    _drive_main(runner, monkeypatch, lambda n: 0)
    observed = []
    failure = 'FAILED tests/test_fake_0.py::nested_failure - fixture\n1 failed in 0.1s'

    def chunk(idx, files, timeout):
        initial = len(files) == 4 and idx == 0
        wanted = {'split-piece': 2, 'minus-suspect': 3, 'per-file': 1}[phase]
        nested = idx == 0 and len(files) == wanted and not observed
        if nested:
            observed.append(True)
        code = (runner.OutOfTime() if phase == 'split-piece' else -11) if initial or nested else 0
        log = failure if nested else (f'{len(files)} passed in 0.1s' if not initial else '')
        return dict(idx=idx, files=files, code=code, log=log, counts=runner._parse_summary(log),
                    failed=['tests/test_fake_0.py::nested_failure'] if nested else [])

    monkeypatch.setattr(runner, 'run_chunk', chunk)
    monkeypatch.setattr(runner, 'last_file_reached', lambda log:
                        'tests/test_fake_0.py' if phase == 'minus-suspect' else None)
    assert runner.main() == 1
    output = capsys.readouterr().out
    assert observed and 'nested_failure' in output and 'POISON' not in output


def test_long_serial_suite_uses_owned_argument_file_and_runs_real_pytest(tmp_path, monkeypatch):
    runner = _runner()
    probe = tmp_path / 'test_serial_argument_file.py'
    probe.write_text('def test_real_argument_file(): assert True\n', encoding='utf8')
    monkeypatch.setattr(runner, 'REPO', tmp_path)
    original = runner._start
    observed = []
    def start(cmd, env):
        argument, = [value for value in cmd if value.startswith('@')]
        path = Path(argument[1:])
        assert path.is_file() and len(subprocess.list2cmdline(cmd)) < 24000
        observed.append(path)
        return original(cmd, env)
    monkeypatch.setattr(runner, '_start', start)
    _few_plugins(monkeypatch)
    _no_budget_decides(monkeypatch)
    args = [str(probe), *['--deselect=unselected_fixture_' + str(i) + '_' * 30 for i in range(1400)]]
    code, log = runner.run_pytest(args, None)
    assert code == 0 and runner._parse_summary(log)['passed'] == 1, log
    assert len(observed) == 1 and not observed[0].exists()


def test_control_a_slow_machine_ends_a_healthy_child_that_is_given_a_time(tmp_path, monkeypatch) -> None:
    """The test above gave its child 45 s and failed on a busy PC (2026-12-24),
    where 2 s were enough alone: the budget proved nothing it was there for."""
    runner = _runner()
    probe = tmp_path / "test_healthy.py"
    probe.write_text("def test_healthy(): pass\n", encoding="utf-8")
    monkeypatch.setattr(runner, "REPO", tmp_path)
    _few_plugins(monkeypatch)
    _no_budget_decides(monkeypatch)
    for budget in (45, 45_000):
        code, log = runner.run_pytest([str(probe)], budget)
        assert code == 124 and "RUNNER: chunk timed out" in log, "a larger number is no answer"
    assert runner.run_pytest([str(probe)], None)[0] == 0


def test_a_run_removes_its_temporary_folders_and_keeps_pytests_default(tmp_path, monkeypatch) -> None:
    """2026-11-14: one day of chunked runs left 54 runs (23 GB) in the temp
    folder (a run cut off keeps pytest's lock for three days). Each run now
    has a base folder of its own, removed when it ends -- a real pytest run
    whose test wrote into tmp_path leaves nothing. pytest's "failed"
    retention, the first fix, broke later tests on Linux: it stays out."""
    import tomllib

    options = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8"))
    assert "tmp_path_retention_policy" not in options["tool"]["pytest"]["ini_options"]
    runner = _runner()
    probe = tmp_path / "test_writes_tmp.py"
    lines = ["def test_writes(tmp_path):",
             "    (tmp_path / 'f.txt').write_text('x')",
             "    print('TMP=' + str(tmp_path))", ""]
    probe.write_text(chr(10).join(lines), encoding="utf8")
    monkeypatch.setattr(runner, "REPO", tmp_path)
    _few_plugins(monkeypatch)
    _no_budget_decides(monkeypatch)
    code, log = runner.run_pytest([str(probe), "-s"], None)
    assert code == 0, log
    used = Path(next(line.split("TMP=", 1)[1].strip() for line in log.splitlines() if "TMP=" in line))
    assert "kazma-pytest-run-" in str(used) and not used.exists()


def test_the_digest_names_the_test_a_leaked_thread_came_after() -> None:
    """The root conftest says which test a non-daemon thread first appeared
    after; the digest keeps that line (2026-11-14: two leaked threads, and the
    run's output said only their ids)."""
    runner = _runner()
    log = (
        "...\n"
        "========================= threads left running =========================\n"
        "ERROR conftest.py::thread_left_running[Thread-9 (_worker)] - a non-daemon thread "
        "'Thread-9 (_worker)' was still running at the end of the session, so the process "
        "could never exit; it first appeared after tests/test_x.py::test_y\n"
        "=========================== short test summary info ===========================\n"
        "ERROR conftest.py::thread_left_running[Thread-9 (_worker)]\n"
        "======================== 3 passed, 1 error in 1.00s ========================\n"
    )
    digest = runner._failure_digest(log)
    assert "first appeared after tests/test_x.py::test_y" in digest
    # Negative control: the FAILURES/ERRORS banners alone never held it.
    assert not re.search(r"=+\s*(FAILURES|ERRORS)\s*=+", log)


#: What a test may print that a pattern could read again and again, *n* times something.
_LONG_OUTPUT = {
    "one line of =": lambda n: "=" * n,
    "= and spaces": lambda n: "=" * n + " " * n,
    "spaces after =": lambda n: "= " * n,
    "lines of =": lambda n: "==\n" * n,
    "a banner cut off": lambda n: "= FAILURES " + "=" * n + "x",
    "after the failures": lambda n: "=== FAILURES ===\n" + "=" * n,
    "after the failures, nearly their end": lambda n: "=== FAILURES ===\n" + "= slowest " * n,
    "after the failures, a tally's digits": lambda n: "=== FAILURES ===\n= " + "1" * n,
    "after the failures, a tally with no end": lambda n: "=== FAILURES ===\n" + "= 1 failed\n" * n,
    "in a failure, lines of _": lambda n: "=== FAILURES ===\n" + "__ a " + "_" * n + " _",
    "in a failure, words of _": lambda n: "=== FAILURES ===\n" + "__ a" + " __" * n + "x",
    "in a failure, one line of -": lambda n: "=== FAILURES ===\n__ a __\n" + "-" * n,
    "in a failure, its errors": lambda n: "=== FAILURES ===\n__ a __\n" + "E   x\n" * n,
    "after the threads": lambda n: "=== threads left running ===\n" + "=" * n,
}


@pytest.mark.parametrize("text", _LONG_OUTPUT)
def test_the_digest_reads_a_long_output_once(monkeypatch, text) -> None:
    """By the engine's steps, never by a clock. The runner's own patterns are
    counted because it stands among the test modules while it lasts."""
    from tests._growth import stays_linear

    runner = _runner()
    monkeypatch.setitem(sys.modules, "tests_fast_test_mod", runner)
    assert stays_linear(runner._failure_digest, _LONG_OUTPUT[text], 100)


@pytest.mark.parametrize("old", [r"=+\s*FAILURES\s*=+", r"=+\s*ERRORS\s*=+", r"=+\s*threads left running\s*=+\n"])
def test_control_the_banners_as_they_were_looked_for_read_a_line_of_equals_over_and_over(old) -> None:
    from tests._growth import grows_faster_than_linear

    assert grows_faster_than_linear(re.compile(old).search, _LONG_OUTPUT["one line of ="], 100)


def test_a_banner_is_a_line_of_its_own() -> None:
    runner = _runner()
    said = "said x === FAILURES === y\n"
    assert runner._failure_digest(said) == "" and "E   real" in runner._failure_digest(
        said + "=== ERRORS ===\n_____ a _____\nE   real\n=== 1 error in 0.1s ===\n")
    both = "=== ERRORS ===\n__ a __\nE   first\n=== FAILURES ===\n__ b __\nE   second\n=== threads left running ===\nERROR c\n=== 1 failed in 1s ==="
    digest = runner._failure_digest(both)
    assert [digest.count(word) for word in ("first", "second", "ERROR c", "1 failed")] == [1, 1, 1, 0]


# ── The tally, and every other pattern, read a text once ─────────────────

#: How the tally was read: from every count of a line to its end, and from every digit of a number to its last.
_OLD_TALLY = re.compile(r"^.*?\b\d+ (?:passed|failed|error|errors|skipped|xfailed|xpassed)\b.*?\bin \d[\d.]*s.*$", re.M)
_KINDS = ("passed", "failed", "skipped", "error", "deselected", "xfailed", "xpassed")


def _old_summary(log: str) -> dict[str, int]:
    matches = _OLD_TALLY.findall(log)
    window = matches[-1] if matches else log[-4000:]
    found = {kind: re.search(rf"(\d+) {kind}", window) for kind in _KINDS}
    return {kind: int(m.group(1)) for kind, m in found.items() if m}


#: Lines pytest wrote, or these tests say it did, and what is nearly one.
_TALLIES = (
    "1 passed in 0.1s", "1 passed in 300.0s", "===== 7 passed in 1.20s =====", "2 passed, 1 failed in 0.1s", "1 failed in 1s",
    "======================== 3 passed, 1 error in 1.00s ========================", "=== 1 failed in 1s ===",
    "==== 2526 passed, 12 skipped in 84.21s ====", "1 passed, 1 error in 0.1s", "1 skipped in 0.01s", "2 errors in 0.31s",
    "7 failed, 2 passed, 209 deselected in 16.04s", "13000 tests collected, 1 error in 4s", "5 deselected in 0.02s",
    "477 passed, 3 skipped, 6 warnings in 628.10s (0:10:28)", "1 failed, 4 passed, 1 xfailed, 2 xpassed, 3 errors in 9.9s",
    "no tests ran in 0.01s", "", "12 passed", "in 3s", "3 passed yesterday, in 2 steps", "x12 passed in 1s", "3 passedin 1s",
    "3 passed in 1.2.3s", "3 passed in s", "waited 5 failed in 2s more", "1 passed 2 passed in 3s 4 passed in 5s", "٣ passed in 1s",
)


def test_the_tally_is_read_as_it_was() -> None:
    import random

    runner, chance = _runner(), random.Random(7)
    logs = [*_TALLIES, "\n".join(_TALLIES), "\n".join(reversed(_TALLIES)), "3 passed in 1s\n" + "a warning\n" * 900,
            "\n".join(["12 passed, 1 failed"] * 500)]
    pieces = [*"0123 .,\n=", "in ", " in 1s", "1 ", "12 passed", " failed", "error", "errors", " skipped", "xfailed", " deselected", "\r", "s"]
    logs += ["".join(chance.choices(pieces, k=chance.randrange(1, 40))) for _ in range(4000)]
    assert {log: got for log in logs if (got := runner._parse_summary(log)) != _old_summary(log)} == {}
    assert sum(bool(_old_summary(log)) for log in logs) > 500, "and they do hold tallies"
    # The one difference: a number of thousands of digits is no count, and it ended the runner.
    absurd = "9" * 5000 + " passed, 2 failed in 1s"
    assert runner._parse_summary(absurd) == {"failed": 2}
    with pytest.raises(ValueError):
        _old_summary(absurd)


def _runners_patterns(runner) -> list[tuple[re.Pattern[str], str]]:
    """Every pattern of the runner's two files, and how it is used: each that
    is written out where it is used, and each its modules hold."""
    import ast

    from tests.test_regex_sweep import regex_literals

    files = [REPO / "scripts" / name for name in ("fast_test.py", "fast_test_results.py")]
    literals = regex_literals(files)
    held = [value for module in (runner, runner.fast_test_results) for each in vars(module).values()
            for value in (each.values() if isinstance(each, dict) else [each]) if isinstance(value, re.Pattern)]
    # One built in a function from what only the run knows would be in neither.
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        known = {literal.line for literal in literals if literal.path.endswith("/" + path.name)}
        for function in (node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)):
            unread = [node.lineno for node in ast.walk(function) if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                      and isinstance(node.func.value, ast.Name) and node.func.value.id == "re" and node.lineno not in known]
            assert not unread, f"{path.name} builds a pattern at {unread}: hold it in the module, where it is counted"
    return [*((re.compile(literal.pattern, literal.flags), literal.op) for literal in literals), *((pattern, "scan") for pattern in held)]


def _reads_over_and_over(pattern: re.Pattern[str], op: str) -> list[str]:
    """The texts that cost *pattern* more than their length, by the engine's
    steps: made of its own characters, and of the words pytest writes."""
    from tests.test_regex_sweep import Recipe, counted_growth, hostile_inputs

    words = ("1 passed ", "1 passed in ", "in 1", "in 1.", "FAILED ", "FAILED a::", "a.py", "= slowest ", "= 1 failed\n", "__ a ", " __",
             "E   x\n", "- Captured ", "async ", "def test", "::", "11", "1 ")
    return [str(recipe) for recipe in [*hostile_inputs(pattern.pattern, pattern.flags), *(Recipe("", word) for word in words)]
            if counted_growth(pattern, op, recipe) is not None]


def test_no_pattern_of_the_runner_reads_a_text_over_and_over() -> None:
    patterns = _runners_patterns(_runner())
    assert len({pattern.pattern for pattern, _ in patterns}) >= 20
    assert {pattern.pattern: slow for pattern, op in patterns if (slow := _reads_over_and_over(pattern, op))} == {}
    # Control: the two the tally was read with.
    assert "'1 passed ' * n" in _reads_over_and_over(_OLD_TALLY, "scan")
    assert "'11' * n" in _reads_over_and_over(re.compile(r"(\d+) passed"), "scan")


@pytest.mark.parametrize("unit", ["1 passed ", "1 passed\n", "1", "1 passed in 1", "in 1s "])
def test_the_tally_of_a_long_output_is_read_once(monkeypatch, unit) -> None:
    from tests._growth import grows_faster_than_linear, stays_linear

    runner = _runner()
    monkeypatch.setitem(sys.modules, "tests_fast_test_mod", runner)
    assert stays_linear(runner._parse_summary, lambda n: unit * n, 100)
    if unit in ("1 passed ", "1"):
        assert grows_faster_than_linear(_old_summary, lambda n: unit * n, 100), "control"


# ── Quiet hours (2026-11-17) ─────────────────────────────────────────────
# The owner: "My pc is whining because of the test suite". A schedule kept
# beside the checkout holds a run to fewer cores at the hours it names; every
# process the run starts inherits the cap.

_KUWAIT = {"time_zone": "Asia/Kuwait", "quiet": {"from": "01:00", "to": "13:00", "cores": 8}}


def _at(hour: int, minute: int = 0):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    return datetime(2026, 11, 17, hour, minute, tzinfo=ZoneInfo("Asia/Kuwait"))


@pytest.mark.parametrize(("hour", "minute", "expected"), [
    (0, 59, 32), (1, 0, 8), (9, 30, 8), (12, 59, 8), (13, 0, 32), (18, 0, 32), (23, 59, 32),
])
def test_quiet_hours_hold_the_run_to_its_cores(hour, minute, expected) -> None:
    runner = _runner()
    cores, why = runner.scheduled_cores(_KUWAIT, 32, now=_at(hour, minute))
    assert cores == expected
    assert ("quiet hours 01:00-13:00 Asia/Kuwait" in why) == (expected == 8)


def test_a_quiet_window_across_midnight() -> None:
    runner = _runner()
    night = {"time_zone": "Asia/Kuwait", "quiet": {"from": "22:00", "to": "06:00", "cores": 4}}
    assert [runner.scheduled_cores(night, 32, now=_at(h))[0] for h in (21, 22, 2, 5, 6, 12)] == [32, 4, 4, 4, 32, 32]


def test_the_window_is_read_in_its_own_zone() -> None:
    from datetime import datetime, timezone

    runner = _runner()
    # 22:30 UTC is 01:30 in Kuwait: inside the quiet hours.
    assert runner.scheduled_cores(_KUWAIT, 32, now=datetime(2026, 11, 16, 22, 30, tzinfo=timezone.utc))[0] == 8


@pytest.mark.parametrize("schedule", [None, {}, {"quiet": None}, {"quiet": {"from": "1am", "to": "13:00", "cores": 8}},
                                      {"time_zone": "Mars/Base", "quiet": {"from": "01:00", "to": "13:00", "cores": 8}}])
def test_no_schedule_or_an_unreadable_one_uses_every_core(schedule) -> None:
    runner = _runner()
    cores, why = runner.scheduled_cores(schedule, 32, now=_at(9))
    assert cores == 32
    assert bool(why) == bool(schedule)  # an unreadable schedule says so


def test_a_schedule_file_is_read_from_beside_the_checkout(tmp_path, monkeypatch) -> None:
    import json

    runner = _runner()
    monkeypatch.setattr(runner, "LOCAL_SCHEDULE", tmp_path / "fast_test.json")
    assert runner.read_schedule() is None
    (tmp_path / "fast_test.json").write_text(json.dumps(_KUWAIT), encoding="utf-8")
    assert runner.read_schedule() == _KUWAIT
    (tmp_path / "fast_test.json").write_text("{not json", encoding="utf-8")
    assert runner.scheduled_cores(runner.read_schedule(), 32, now=_at(9))[0] == 32


def test_a_held_run_gets_a_longer_chunk_budget(monkeypatch) -> None:
    runner = _runner()
    files = [REPO / "tests" / f"test_fake_{i}.py" for i in range(200)]
    plain = runner.chunk_timeout_for(files, None)
    monkeypatch.setattr(runner, "BUDGET_FACTOR", 2.0)
    assert runner.chunk_timeout_for(files, None) == plain * 2
    assert runner.chunk_timeout_for(files, 300.0) == 300.0  # an explicit budget wins


def test_the_budget_grows_with_the_cores_a_run_gives_up() -> None:
    """One answer for fast_test.py and scripts/prepush.py."""
    runner = _runner()
    assert runner.budget_factor(8, 32) == 2.0 and runner.budget_factor(16, 32) == pytest.approx(2 ** 0.5)
    assert runner.budget_factor(1, 32) == 2.0  # at most twice
    assert runner.budget_factor(0, 32) == runner.budget_factor(32, 32) == runner.budget_factor(40, 32) == 1.0


# ── One schedule for the machine (2026-12-02) ────────────────────────────
# The owner: "any pre-push and tests should be performed with less pc
# resources". A worktree read its own .kazma/fast_test.json, which has none:
# every run from .claude/worktrees/ took every core.


def test_a_worktree_reads_the_main_checkouts_schedule(tmp_path, monkeypatch) -> None:
    import json

    empty = tmp_path / "gitconfig"
    empty.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")

    def git(cwd: Path, *args: str) -> str:
        # No maintenance: a commit starts one that outlives it, and it may remove
        # the entry a ``worktree add`` has not finished (CI, 2026-12-22).
        return subprocess.run(["git", "-c", "commit.gpgsign=false", "-c", "user.name=Kazma Test",
                               "-c", "user.email=test@example.invalid", "-c", "maintenance.auto=false",
                               "-c", "gc.auto=0", *args],
                              cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()

    main, linked = tmp_path / "main", tmp_path / "linked"
    main.mkdir()
    git(main, "init", "-q")
    git(main, "commit", "-q", "--allow-empty", "-m", "a commit")
    git(main, "worktree", "add", "-q", str(linked))
    schedule = main / ".kazma" / "fast_test.json"
    schedule.parent.mkdir()
    schedule.write_text(json.dumps(_KUWAIT), encoding="utf-8")
    runner = _runner()
    for checkout in (main, linked):
        found = runner.machine_schedule_path(checkout)
        assert found.is_file() and os.path.samefile(found, schedule), (checkout, found)
        # The answer git gives: the folder above its common folder.
        common = Path(git(checkout, "rev-parse", "--path-format=absolute", "--git-common-dir"))
        assert os.path.samefile(found.parent.parent, common.parent)
    monkeypatch.setattr(runner, "LOCAL_SCHEDULE", runner.machine_schedule_path(linked))
    assert runner.read_schedule() == _KUWAIT
    # Control: the worktree's own file -- what a run there read before -- is not there.
    assert not (linked / ".kazma" / "fast_test.json").exists()


@pytest.mark.parametrize("dot_git", [None, "not a pointer\n", "gitdir: ../elsewhere/modules/kazma\n"])
def test_when_it_cannot_be_told_the_schedule_is_the_checkouts_own(tmp_path, dot_git) -> None:
    """No ``.git``, one that is not a pointer, and a submodule's (its folder
    has no ``commondir``): the checkout's own file, as before."""
    if dot_git is not None:
        (tmp_path / ".git").write_text(dot_git, encoding="utf-8")
    assert _runner().machine_schedule_path(tmp_path) == tmp_path / ".kazma" / "fast_test.json"


def test_a_schedule_outside_the_checkout_is_named_by_its_whole_path(monkeypatch) -> None:
    """From a worktree the schedule is not under the checkout: naming it
    relative to the checkout raised ValueError there."""
    runner = _runner()
    elsewhere = runner.REPO.parent / "another-checkout" / ".kazma" / "fast_test.json"
    monkeypatch.setattr(runner, "LOCAL_SCHEDULE", elsewhere)
    cores, why = runner.scheduled_cores(_KUWAIT, 32, now=_at(9))
    assert cores == 8 and f"({elsewhere.as_posix()}; --cores 0 for every core)" in why
    monkeypatch.setattr(runner, "LOCAL_SCHEDULE", runner.REPO / ".kazma" / "fast_test.json")
    assert "(.kazma/fast_test.json; --cores 0 for every core)" in runner.scheduled_cores(_KUWAIT, 32, now=_at(9))[1]


_REPORT_CHILD_CORES = r"""
import importlib.util, json, os, subprocess, sys
spec = importlib.util.spec_from_file_location("ft", sys.argv[1])
ft = importlib.util.module_from_spec(spec); spec.loader.exec_module(ft)
if sys.argv[2] != "0":
    assert ft.limit_to_cores(int(sys.argv[2]))
probe = "import psutil; print(len(psutil.Process().cpu_affinity()))"
print(subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=True).stdout.strip())
"""


def test_the_cap_reaches_every_process_the_run_starts(monkeypatch) -> None:
    psutil = pytest.importorskip("psutil")
    _no_budget_decides(monkeypatch)
    own = len(psutil.Process().cpu_affinity())  # this run may itself be held
    if own < 4:
        pytest.skip("needs four cores to hold a run to two")

    def grandchild_cores(cap: int) -> int:
        out = subprocess.run([sys.executable, "-c", _REPORT_CHILD_CORES, str(REPO / "scripts" / "fast_test.py"),
                              str(cap)], capture_output=True, text=True, check=True)
        return int(out.stdout.strip().splitlines()[-1])

    assert grandchild_cores(2) == 2
    # The control: without the cap (the runner before quiet hours), a process
    # the run starts sees every core this one has.
    assert grandchild_cores(0) == own


# ── A pytest process runs a bounded number of files (2026-11-23) ─────────
# CI's runner (4 vCPUs, 16 GB, ``--chunks 4``: ~470 files per process) was
# ended from outside 30-40 minutes in: every chunk process grew for the whole
# run (3.8, 3.6, 3.5, 2.8 GB at 40 minutes; 5.1 GB at 52 on an earlier run),
# and ``MALLOC_ARENA_MAX=2`` did not change it. A chunk now runs its files as
# consecutive pytest processes of at most ``--files-per-process`` files.


def test_a_chunk_splits_into_even_consecutive_pieces() -> None:
    runner = _runner()
    files = [Path(f"tests/test_{i:03d}.py") for i in range(471)]
    pieces = runner.split_into_pieces(files, 120)
    assert [len(p) for p in pieces] == [118, 118, 118, 117]
    assert [f for p in pieces for f in p] == files, "every file once, in the chunk's order"
    assert max(len(p) for p in runner.split_into_pieces(files, 150)) <= 150
    assert runner.split_into_pieces(files[:120], 120) == [files[:120]]
    assert runner.split_into_pieces([], 120) == []
    # 0 (or none): the whole chunk in one process, the runner before pieces.
    assert runner.split_into_pieces(files, 0) == [files]
    assert runner.split_into_pieces(files, None) == [files]


def test_each_process_gets_the_budget_of_its_own_size(monkeypatch) -> None:
    runner = _runner()
    _drive_main(runner, monkeypatch, lambda n: 0)
    budgets: list[tuple[int, float]] = []

    def chunk(idx, files, timeout):
        budgets.append((len(files), timeout))
        return {"idx": idx, "code": 0, "counts": {"passed": len(files)}, "failed": [],
                "log": "", "files": files}

    monkeypatch.setattr(runner, "run_chunk", chunk)
    monkeypatch.setattr(runner, "_MIN_CHUNK_TIMEOUT", 0.0)
    monkeypatch.setattr(runner.sys, "argv", ["fast_test.py", "--chunks", "2", "--files-per-process", "2"])
    assert runner.main() == 0
    assert sorted(budgets) == [(2, 60.0)] * 4, budgets
    # The control: one process per chunk gets the whole chunk's budget.
    budgets.clear()
    monkeypatch.setattr(runner.sys, "argv", ["fast_test.py", "--chunks", "2", "--files-per-process", "0"])
    assert runner.main() == 0
    assert sorted(budgets) == [(4, 120.0)] * 2, budgets


def test_the_default_bounds_every_process() -> None:
    """``python scripts/fast_test.py`` with no option is bounded too: the
    machine the owner runs it on is the one the live install runs on. The
    bound is the measured one (2026-11-23, 471 files: one process 5.53 GB,
    at most 120 files a process up to 2.34 GB, at most 60 up to 1.72 GB)."""
    runner = _runner()
    assert 0 < runner.DEFAULT_FILES_PER_PROCESS <= 60
    ci = (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    coverage = (REPO / ".github" / "workflows" / "coverage.yml").read_text(encoding="utf-8")
    for name, text in (("ci.yml", ci), ("coverage.yml", coverage)):
        runs = re.findall(r"scripts/fast_test\.py[^\n|]*", text)
        commands = [run for run in runs if "--chunks" in run]
        assert commands, f"{name} runs no fast_test.py"
        for command in commands:
            found = re.search(r"--files-per-process\s+(\d+)", command)
            assert found and 0 < int(found.group(1)) <= 60, f"{name}: {command}"


#: A test file of the probe suite: it records which process ran it and when.
_PIECE_TEST = '''
import os
import time


def test_records_its_process():
    # One file per process: appends from two processes at once can collide.
    log = os.path.join(os.environ["KZ_PIECE_LOG"], f"{os.getpid()}.log")
    with open(log, "a") as f:
        f.write(f"{os.getpid()} {__name__} start {time.time()!r}\\n")
    if __name__.endswith("crashes") and not os.path.exists(os.environ["KZ_CRASHED"]):
        open(os.environ["KZ_CRASHED"], "w").close()
        os._exit(139)  # how a shell reports a segfault: the runner's crash code
    time.sleep(0.4)
    with open(log, "a") as f:
        f.write(f"{os.getpid()} {__name__} end {time.time()!r}\\n")
'''


def _piece_suite(tmp_path: Path, monkeypatch, runner, names: list[str]) -> Path:
    """Real test files in a folder of their own, run by ``main`` with real
    pytest processes; returns the folder their records are written to."""
    suite = tmp_path / "suite"
    suite.mkdir()
    # As pyproject.toml has it: a test over its limit ends the whole process.
    (suite / "pytest.ini").write_text("[pytest]\ntimeout_method = thread\n", encoding="utf-8")
    files = []
    for name in names:
        path = suite / f"{name}.py"
        path.write_text(_PIECE_TEST, encoding="utf-8")
        files.append(path)
    (suite / "conftest.py").write_text(_COUNTS_CALLS, encoding="utf-8")
    log, calls = tmp_path / "pieces", tmp_path / "calls"
    log.mkdir()
    calls.mkdir()
    monkeypatch.setenv("KZ_CALLS", str(calls))
    _few_plugins(monkeypatch)
    monkeypatch.setenv("KZ_PIECE_LOG", str(log))
    monkeypatch.setenv("KZ_CRASHED", str(tmp_path / "crashed.once"))
    monkeypatch.setattr(runner, "REPO", suite)
    monkeypatch.setattr(runner, "discover_test_files", lambda: files)
    monkeypatch.setattr(runner, "MIN_EXPECTED_PASSED", 1)
    monkeypatch.setattr(runner, "read_schedule", lambda: None)
    monkeypatch.setattr(runner, "limit_to_cores", lambda cores: False)
    monkeypatch.setattr(runner, "remove_ended_run_folders", lambda: 0)
    for var in _GITHUB_VARS:
        monkeypatch.delenv(var, raising=False)
    return log


def _records(log: Path) -> list[list[str]]:
    """Every line the probe tests wrote: pid, module, start or end, time."""
    return [line.split() for path in sorted(log.glob("*.log"))
            for line in path.read_text(encoding="utf-8").splitlines()]


def _runs(log: Path) -> dict[int, dict]:
    """Per pytest process: the files it ran and when it was working."""
    runs: dict[int, dict] = {}
    for pid, name, what, when in _records(log):
        run = runs.setdefault(int(pid), {"files": [], "first": float(when), "last": float(when)})
        if what == "start":
            run["files"].append(name)
        run["first"] = min(run["first"], float(when))
        run["last"] = max(run["last"], float(when))
    return runs


@pytest.mark.parametrize("per_process", [2, 0], ids=["pieces", "one-process-control"])
def test_a_chunk_runs_its_pieces_one_after_another(tmp_path, monkeypatch, capsys, per_process) -> None:
    """Real pytest processes: two chunks of four files, at most two files a
    process. Each chunk's processes run one after the other, never two of a
    chunk at once, and the tallies of all of them add up. The control: with
    0 (the runner before), one process runs every file of its chunk."""
    runner = _runner()
    names = [f"test_p{i}" for i in range(8)]
    log = _piece_suite(tmp_path, monkeypatch, runner, names)
    monkeypatch.setattr(runner.sys, "argv", ["fast_test.py", "--chunks", "2",
                                             "--files-per-process", str(per_process)])
    assert runner.main() == 0
    out = capsys.readouterr().out
    assert "TOTALS" in out and "8 passed" in out, out
    runs = _runs(log)
    chunk_of = {name: i % 2 for i, name in enumerate(names)}  # round-robin
    assert sorted(f for run in runs.values() for f in run["files"]) == sorted(names)
    if per_process == 0:
        assert len(runs) == 2 and sorted(len(r["files"]) for r in runs.values()) == [4, 4], runs
        return
    assert len(runs) == 4, runs
    assert all(len(run["files"]) <= 2 for run in runs.values()), runs
    assert "process 2/2" in out, out
    for chunk in (0, 1):
        mine = sorted((r for r in runs.values() if chunk_of[r["files"][0]] == chunk),
                      key=lambda r: r["first"])
        assert len(mine) == 2 and all(chunk_of[f] == chunk for r in mine for f in r["files"])
        assert mine[0]["last"] < mine[1]["first"], f"two processes of chunk {chunk} ran at once: {mine}"
        # In the chunk's own order: its first two files, then the next two.
        assert mine[0]["files"] == [n for n in names if chunk_of[n] == chunk][:2]


@pytest.mark.parametrize("per_process", [2, 0], ids=["pieces", "one-process-control"])
def test_a_crashed_process_is_recovered_and_costs_the_others_nothing(tmp_path, monkeypatch, capsys, per_process) -> None:
    """Real pytest processes: one chunk of six files, two a process. The
    second process dies in its first file with a crash code (once: a native
    crash is often intermittent). The third process still runs, in the first
    pass; only the crashed one's files are recovered; every file counts once.
    The control: as one process (0, the runner before), the same crash sends
    every file of the chunk back to recovery, the ones that had passed too."""
    runner = _runner()
    names = ["test_a0", "test_a1", "test_b0_crashes", "test_b1", "test_c0", "test_c1"]
    log = _piece_suite(tmp_path, monkeypatch, runner, names)
    monkeypatch.setattr(runner.sys, "argv", ["fast_test.py", "--chunks", "1",
                                             "--files-per-process", str(per_process)])
    assert runner.main() == 0
    out = capsys.readouterr().out
    assert "6 passed" in out and "POISON" not in out, out
    lines = _records(log)
    starts = [(name, float(when)) for _pid, name, what, when in lines if what == "start"]
    runs_of = {name: sum(1 for started, _ in starts if started == name) for name in names}
    if per_process == 0:
        assert "chunk 00 crashed (exit=139)" in out, out
        assert runs_of["test_a0"] == runs_of["test_a1"] == 2, runs_of
        return
    assert "chunk 00, process 2/3 crashed (exit=139)" in out, out
    ended = [name for _pid, name, what, _when in lines if what == "end"]
    assert sorted(ended) == sorted(names), "every file ran to its end exactly once"
    assert runs_of == {**{name: 1 for name in names}, "test_b0_crashes": 2}, runs_of
    crashed = sorted(when for name, when in starts if name == "test_b0_crashes")
    third = [when for name, when in starts if name == "test_c0"]
    assert crashed[0] < third[0] < crashed[1], "the process after the crash ran in the first pass"


# ── A failure is told to its end (2026-11-26) ────────────────────────────
# CI's first sharded run printed 46 failures of one kind as the first lines of
# one traceback: the test client's frames, and never the error.

def _block(name: str, error: str, frames: int = 60) -> str:
    return (f"_____ {name} _____\n" + "".join(f"lib/frame_{i}.py:{i}: in call\n    return await app(scope)\n" for i in range(frames))
            + f"E   {error}\n----- Captured stdout call -----\n" + "noise of the test\n" * 400)


def _pytest_log(blocks: list[str]) -> str:
    return ("....\n=================== FAILURES ===================\n" + "".join(blocks)
            + "=============================== warnings summary ===============================\nsome warning\n"
            + "=========================== short test summary info ===========================\nFAILED tests/test_x.py::test_y\n")


def test_a_failure_is_told_to_its_end() -> None:
    runner = _runner()
    log = _pytest_log([_block("test_swarm_page", "sqlite3.OperationalError: unable to open database file")])
    digest = runner._failure_digest(log, limit=3000)
    assert "sqlite3.OperationalError: unable to open database file" in digest
    assert "_____ test_swarm_page _____" in digest and "characters left out" in digest
    assert "some warning" not in digest and len(digest) < 4500
    # Control: the first 3,000 characters of the section, as it was, held no error.
    assert "OperationalError" not in log[log.index("FAILURES"):][:3000]


def test_one_error_many_times_is_told_once_and_a_second_error_beside_it() -> None:
    runner = _runner()
    log = _pytest_log([_block(f"test_{i}", "unable to open database file") for i in range(45)]
                      + [_block("test_other", "assert 1 == 2")])
    digest = runner._failure_digest(log, limit=3000)
    assert "... and 44 more with this error" in digest and "assert 1 == 2" in digest
    many = runner._failure_digest(_pytest_log([_block(f"test_{i}", f"error number {i}") for i in range(30)]), limit=3000)
    assert "error number 0" in many and "more different errors" in many and len(many) < 8000


def test_what_a_test_printed_does_not_end_the_section() -> None:
    runner = _runner()
    printed = _block("test_a", "first error").replace("noise of the test\n", "======= a banner of the test's own =======\n", 1)
    digest = runner._failure_digest(_pytest_log([printed, _block("test_b", "second error")]), limit=3000)
    assert "first error" in digest and "second error" in digest


# ── What a process finished stands when it dies (2026-12-23) ─────────────
# One test over its 120 s ended a process of 55 files; the other 54 ran again,
# after the last chunk had ended, and the shard took 2,167 s for 500. Nothing
# in its result said so.

_DIES_ONCE = "@pytest.fixture\ndef dies():\n    yield\n    if _ran('teardown') == 1:\n        os._exit(137)\n"

#: Which run hangs is decided by the file's first import, and only that run has
#: the short limit: a healthy test under 3 s is a busy machine's to fail.
_HANGS_ONCE = ("FIRST = _ran('slow_opened') == 1\n@pytest.mark.timeout(3 if FIRST else 120, func_only=True)\n"
               "def test_slow():\n    if FIRST:\n        time.sleep(600)\n")

#: The suites' own conftest: each test whose call starts, written before the
#: call and before its limit's clock (``func_only``). An import is no call, and
#: neither is a test that is skipped or fails in its setup.
_COUNTS_CALLS = """
import os
import pytest


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_call(item):
    with open(os.path.join(os.environ["KZ_CALLS"], item.originalname), "a") as f:
        f.write("x")
    return (yield)
"""

_TWO_RUNS = "FIRST = _ran('opened') == 1\n"
_THEN_DIES = "def test_z_dies():\n    if FIRST:\n        os._exit(137)\n"

#: One file of each kind. ``slow_once`` hangs until it has been started once.
_STREAM_FILES = {
    "test_a_done": "def test_a(): _ran('a')\ndef test_b(): _ran('b')\n",
    "test_b_slow_once": ("def test_quick(): _ran('quick')\n"
                         + _HANGS_ONCE),
    "test_b_always_slow": "@pytest.mark.timeout(3, func_only=True)\ndef test_slow():\n    time.sleep(600)\n",
    "test_c_not_reached": "def test_c(): _ran('c')\n",
    "test_a_fails": "def test_wrong():\n    _ran('wrong')\n    assert 'seen' == 'expected'\n",
    "test_broken_import": "import no_such_module_kz\ndef test_x(): pass\n",
    "test_leaves": "def test_leaves():\n    pytest.exit('enough')\n",
    "test_exit_0": "def test_leaves():\n    os._exit(0)\n",
    "test_exit_137": "def test_leaves():\n    os._exit(137)\n",
    "test_crash_at_exit": ("import atexit\n"
                           "def test_fine():\n    _ran('fine')\n    atexit.register(os._exit, 139)\n"),
    # What ends its process in its teardown, the first time only: alone, each passes.
    "test_fails_then_dies": _DIES_ONCE + "def test_wrong(dies):\n    assert _ran('wrong') > 1, 'seen once'\n",
    "test_only_dies": _DIES_ONCE + "def test_right(dies): _ran('right')\n",
    "test_setup_fails_then_dies": _DIES_ONCE + ("@pytest.fixture\ndef bad(dies):\n    assert _ran('bad') > 1, 'seen in setup'\n"
                                                "def test_never(bad): pass\n"),
    "test_subtest_fails_then_dies": ("def test_parts(subtests):\n    first = _ran('parts') == 1\n"
                                     "    with subtests.test('one'):\n        assert not first, 'seen in part'\n"
                                     "    if first:\n        os._exit(137)\n"),
    "test_fails_then_leaves": ("@pytest.fixture\ndef leaves():\n    yield\n    if _ran('left') == 1:\n        pytest.exit('enough')\n"
                               "def test_wrong(leaves):\n    assert _ran('wrong') > 1, 'seen once'\n"),
    "test_fails_then_always_dies": ("@pytest.fixture\ndef dies():\n    yield\n    os._exit(137)\n"
                                    "def test_wrong(dies):\n    assert _ran('wrong') > 1, 'seen once'\n"),
    # What ends its process twice and then does not run: no run of it passed.
    "test_dies_then_file_skips": ("if _ran('import') > 2:\n    pytest.skip('not now', allow_module_level=True)\n"
                                  "def test_right():\n    os._exit(139)\n"),
    "test_dies_then_skips": ("def test_other(): _ran('other')\ndef test_right():\n    if _ran('right') > 1:\n"
                             "        pytest.skip('not now')\n    os._exit(137)\n"),
    "test_dies_twice": "def test_right():\n    if _ran('right') < 3:\n        os._exit(139)\n",
    "test_call_fails_then_teardown_does": _TWO_RUNS + ("@pytest.fixture\ndef after():\n    yield\n    if FIRST:\n"
        "        os._exit(137)\n    assert False, 'in teardown'\ndef test_two(after):\n    assert not FIRST, 'in call'\n"),
    "test_teardown_fails_then_call_does": _TWO_RUNS + ("@pytest.fixture\ndef after():\n    yield\n"
        "    assert not FIRST, 'in teardown'\ndef test_two(after):\n    assert FIRST, 'in call'\n") + _THEN_DIES,
    "test_setup_fails_then_teardown_does": _TWO_RUNS + ("@pytest.fixture\ndef around():\n    assert not FIRST, 'in setup'\n"
        "    yield\n    assert False, 'in teardown'\ndef test_two(around): pass\n") + _THEN_DIES,
    "test_teardown_fails_twice": _TWO_RUNS + ("@pytest.fixture\ndef after():\n    yield\n    assert False, 'in teardown'\n"
        "def test_two(after): pass\n") + _THEN_DIES,
    "test_a_fails_once": ("def test_right(): _ran('right')\ndef test_wrong():\n    assert _ran('wrong') > 1, 'seen once'\n"
                          "def test_z_dies():\n    if _ran('z') == 1:\n        os._exit(137)\n"),
}
_STREAM_HEAD = '''
import os
import time

import pytest


def _ran(name):
    path = os.path.join(os.environ["KZ_PIECE_LOG"], name)
    with open(path, "a") as f:
        f.write("x")
    return os.path.getsize(path)


'''


def _stream_suite(tmp_path: Path, monkeypatch, runner, names: list[str]) -> dict[str, int]:
    """``main`` over real files with real pytest processes; how often each
    test ran is read with :func:`_times`."""
    _piece_suite(tmp_path, monkeypatch, runner, names)
    for name in names:
        (tmp_path / "suite" / f"{name}.py").write_text(_STREAM_HEAD + _STREAM_FILES[name], encoding="utf-8")
    monkeypatch.setattr(runner.sys, "argv", ["fast_test.py", "--chunks", "1",
                                             "--durations-json", str(tmp_path / "test-durations.json")])


def _times(tmp_path: Path) -> dict[str, int]:
    return {p.name: p.stat().st_size for p in (tmp_path / "pieces").iterdir()}


def _calls(tmp_path: Path) -> dict[str, int]:
    """How often each test's call started."""
    return {p.name: p.stat().st_size for p in (tmp_path / "calls").iterdir()}


def _recoveries(tmp_path: Path) -> list[dict]:
    import json

    return json.loads((tmp_path / "test-recoveries.json").read_text(encoding="utf-8"))["recoveries"]


def test_a_test_over_its_limit_costs_no_other_file_and_is_reported(tmp_path, monkeypatch, capsys) -> None:
    import json

    runner = _runner()
    _stream_suite(tmp_path, monkeypatch, runner, ["test_a_done", "test_b_slow_once", "test_c_not_reached"])
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert runner.main() == 0
    out = capsys.readouterr().out
    assert "TOTALS" in out and "5 passed; NOT CLEAN: 1 process(es) ended early, 1 passed only when run again" in out, out
    assert "chunk 00: exit=1, no full result" in out, "a lost process was reported as OK"
    # The finished file ran once; the one never reached ran once; the culprit's file twice.
    assert _calls(tmp_path) == {"test_a": 1, "test_b": 1, "test_quick": 2, "test_slow": 2, "test_c": 1}
    test = "test_b_slow_once.py::test_slow"
    alone, death = _recoveries(tmp_path)
    assert (alone["name"], alone["reason"], alone["after"]) == (
        test, "passed only alone", "exceeded the per-test limit of 3 s")
    assert (death["name"], death["reason"], death["limit_seconds"]) == (test, "exceeded the per-test limit", 3)
    assert death["kept"] == 1 and sorted(death["run_again"]) == ["test_b_slow_once.py", "test_c_not_reached.py"]
    for told in (out, summary.read_text(encoding="utf-8")):
        assert f"{test} passed only when run again alone" in told and "exceeded the per-test limit of 3 s" in told
    assert "ran again: test_c_not_reached.py" in out
    assert f"::warning file=test_b_slow_once.py,title=Unreliable test run::passed only alone: {test}" in out
    # The dead process's files are measured too: the table never knew them.
    measured = json.loads((tmp_path / "test-durations.json").read_text(encoding="utf-8"))["unit"]
    assert set(measured) == {"test_a_done.py", "test_b_slow_once.py", "test_c_not_reached.py"}


def test_control_a_clean_run_says_nothing_and_leaves_no_file(tmp_path, monkeypatch, capsys) -> None:
    runner = _runner()
    _stream_suite(tmp_path, monkeypatch, runner, ["test_a_done", "test_c_not_reached"])
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    (tmp_path / "test-recoveries.json").write_text("an earlier run's", encoding="utf-8")
    assert runner.main() == 0
    out = capsys.readouterr().out
    assert "3 passed\n" in out and "NOT CLEAN" not in out and "::warning" not in out
    assert not (tmp_path / "test-recoveries.json").exists() and not (tmp_path / "summary.md").exists()


def test_a_test_over_its_limit_gets_one_retry_and_then_fails_by_name(tmp_path, monkeypatch, capsys) -> None:
    runner = _runner()
    _stream_suite(tmp_path, monkeypatch, runner, ["test_a_done", "test_b_always_slow"])
    assert runner.main() == 1
    out = capsys.readouterr().out
    assert "  FAILED test_b_always_slow.py::test_slow\n" in out and "POISON" not in out, out
    assert "1 failed, 2 passed" in out
    assert _calls(tmp_path) == {"test_a": 1, "test_b": 1, "test_slow": 2}, "one retry, not two"
    assert [item["reason"] for item in _recoveries(tmp_path)] == ["failed again alone", "exceeded the per-test limit"]


def test_a_failure_seen_before_the_process_died_stays_a_failure(tmp_path, monkeypatch, capsys) -> None:
    """The dead process never printed its summary, so its failures were
    known to nobody, and a second run that passed made the job green."""
    runner = _runner()
    _stream_suite(tmp_path, monkeypatch, runner, ["test_a_fails", "test_b_slow_once"])
    assert runner.main() == 1
    captured = capsys.readouterr().out
    assert "  FAILED test_a_fails.py::test_wrong\n" in captured and "assert 'seen' == 'expected'" in captured
    assert _times(tmp_path)["wrong"] == 1
    # Control: the output of such a process names no failure.
    dead = "test_a_fails.py F\ntest_b_slow_once.py .\n+++++++++++ Timeout +++++++++++\n"
    assert runner.failures_of(1, {}, dead, None) == []


def test_a_failure_whose_process_dies_in_its_teardown_stays_a_failure(tmp_path, monkeypatch, capsys) -> None:
    """A test's outcomes were written after its teardown: one that failed and
    whose teardown then ended the process was known as "running", ran again
    alone, passed, and the run was green."""
    runner = _runner()
    _stream_suite(tmp_path, monkeypatch, runner, ["test_a_done", "test_fails_then_dies"])
    code, out = runner.main(), capsys.readouterr().out
    test = "test_fails_then_dies.py::test_wrong"
    assert code == 1 and f"  FAILED {test}\n" in out and "seen once" in out, out
    assert _times(tmp_path)["wrong"] == 2, "it did run again, and passed"
    # Both are said, and the test is one test: failed, not failed and passed.
    assert "1 failed, 2 passed; NOT CLEAN: 1 process(es) ended early, 0 passed only when run again alone, 1 unresolved" in out, out
    alone, death = _recoveries(tmp_path)
    assert (alone["name"], alone["reason"], alone["retry"], alone["failed"]) == (test, "unresolved", "passed only alone", [test])
    assert (death["reason"], death["failed"]) == ("died", [test])
    assert f"{test} had failed before that, and stays failed" in out


#: Files that end their process inside a teardown whose test's call had been
#: reported, the first time only, and the test it is.
_IN_TEARDOWN = {
    # pytest runs the other finalizers too, and tells of the first when all have ended.
    "a finalizer failed first": (_DIES_ONCE + "@pytest.fixture\ndef fails(dies):\n    yield\n    assert _ran('finalizer') > 1, 'inner'\n"
                                 "def test_x(fails): pass\n", "test_x"),
    # The same to whoever reads the record: that is why it is red as well.
    "nothing failed": (_DIES_ONCE + "def test_x(dies): pass\n", "test_x"),
    # What the module's tests share is taken down in the last one's teardown.
    "a module's fixture": (_DIES_ONCE.replace("fixture", "fixture(scope='module', autouse=True)", 1)
                           + "def test_first(): pass\ndef test_x(): pass\n", "test_x"),
    "pytest told to stop": (_DIES_ONCE.replace("os._exit(137)", "pytest.exit('enough')") + "def test_x(dies): pass\n", "test_x"),
    # A test whose setup did not pass has no call, and what had been set up is taken down all the same.
    "skipped in setup, a finalizer failed first": (
        _DIES_ONCE + "@pytest.fixture\ndef fails(dies):\n    yield\n    assert _ran('finalizer') > 1, 'inner'\n"
        "@pytest.fixture\ndef skips(fails):\n    if _ran('setup') == 1:\n        pytest.skip('no')\ndef test_x(skips): pass\n", "test_x"),
    "skipped in setup, nothing failed": (
        _DIES_ONCE + "@pytest.fixture\ndef skips(dies):\n    if _ran('setup') == 1:\n        pytest.skip('no')\n"
        "def test_x(skips): pass\n", "test_x"),
    "an expected failure in setup": (
        _DIES_ONCE + "@pytest.fixture\ndef bad(dies):\n    assert _ran('setup') > 1\n@pytest.mark.xfail\ndef test_x(bad): pass\n", "test_x"),
    "an expected failure": (_DIES_ONCE + "@pytest.mark.xfail\ndef test_x(dies): assert _ran('x') > 1\n", "test_x"),
}


@pytest.mark.parametrize("name", _IN_TEARDOWN)
def test_a_process_that_ends_in_a_teardown_leaves_the_test_unresolved(tmp_path, monkeypatch, capsys, name) -> None:
    """The run was green: one finalizer failed, the next ended the process
    before pytest had told of the first, and alone the test passed."""
    body, test = _IN_TEARDOWN[name]
    test, runner = f"test_ends.py::{test}", _runner()
    monkeypatch.setitem(_STREAM_FILES, "test_ends", body)
    _stream_suite(tmp_path, monkeypatch, runner, ["test_a_done", "test_ends"])
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    code, out = runner.main(), capsys.readouterr().out
    assert code == 1 and f"\n  FAILED {test}\n" in out and "POISON" not in out, out
    assert "1 process(es) ended early, 0 passed only when run again alone, 1 unresolved\n" in out, out
    row, death = _recoveries(tmp_path)
    assert (row["name"], row["test"], row["file"], row["reason"]) == (test, test, "test_ends.py", "unresolved")
    assert row["detail"].startswith("its process ended in its teardown, so what the teardown found is unknown")
    # It did run again, and that is told; it settles nothing.
    assert (row["retry"], row["runs"], row["after"], row["process"]) == ("passed only alone", 2, "died", "chunk 00")
    assert "failed" not in row and death["reason"] == "died" and death["test"] == test
    # The record, the console, the job's summary, the warning and the failures say one thing.
    said = f"{test} lost its process in its teardown, and what the teardown found is unknown (run again alone, it passed"
    assert runner.recovery_line(row).startswith(said) and said in summary.read_text(encoding="utf-8")
    assert f"\n  {said}" in out and f"::unresolved: {said}" in out and f"\nE   {said}" in out, out


@pytest.mark.parametrize(("body", "names", "totals"), [
    # Two tests end two processes: the one in its teardown stays open, the other's call is seen to pass.
    ("@pytest.fixture\ndef after():\n    yield\n    if RUN == 1:\n        os._exit(137)\n"
     "def test_one(after): pass\ndef test_two():\n    if RUN == 2:\n        os._exit(139)\n",
     {"test_one": ("unresolved", 2), "test_two": ("passed only alone", 3)}, "1 failed, 1 passed"),
    # Both in their teardown: each for itself.
    ("@pytest.fixture\ndef after(request):\n    yield\n    if (RUN, request.node.name) in ((1, 'test_one'), (2, 'test_two')):\n"
     "        os._exit(137)\ndef test_one(after): pass\ndef test_two(after): pass\n",
     {"test_one": ("unresolved", 2), "test_two": ("unresolved", 3)}, "2 failed"),
    # One test, first in its call and then in its teardown: a pass clears the first end only.
    ("@pytest.fixture\ndef after():\n    yield\n    if RUN == 2:\n        os._exit(137)\n"
     "def test_one(after):\n    if RUN == 1:\n        os._exit(139)\ndef test_two(): pass\n",
     {"test_one": ("unresolved", 3)}, "1 failed, 1 passed"),
    ("@pytest.fixture\ndef after():\n    yield\n    if RUN == 1:\n        os._exit(137)\n"
     "def test_one(after):\n    if RUN == 2:\n        os._exit(139)\ndef test_two(): pass\n",
     {"test_one": ("unresolved", 3)}, "1 failed, 1 passed"),
], ids=["teardown-and-call", "two-teardowns", "call-then-teardown", "teardown-then-call"])
def test_each_test_is_judged_by_where_its_own_process_ended(tmp_path, monkeypatch, capsys, body, names, totals) -> None:
    runner = _runner()
    monkeypatch.setitem(_STREAM_FILES, "test_ends", "RUN = _ran('opened')\n" + body)
    _stream_suite(tmp_path, monkeypatch, runner, ["test_ends"])
    code, out = runner.main(), capsys.readouterr().out
    rows = [row for row in _recoveries(tmp_path) if "after" in row]
    assert {row["name"].partition("::")[2]: (row["reason"], row["runs"]) for row in rows} == names and len(rows) == len(names), out
    assert {row.get("retry") for row in rows if row["reason"] == "unresolved"} == {"passed only alone"}
    assert code == 1 and f"s: {totals}; NOT CLEAN: 2 process(es)" in out, out
    assert sorted(re.findall(r"^  FAILED test_ends.py::(\w+)$", out, re.M)) == [n for n, (how, _) in names.items() if how == "unresolved"]


def test_a_test_whose_teardown_always_ends_the_process_has_one_verdict(tmp_path, monkeypatch, capsys) -> None:
    runner = _runner()
    monkeypatch.setitem(_STREAM_FILES, "test_ends", "@pytest.fixture\ndef dies():\n    yield\n    os._exit(137)\ndef test_x(dies): pass\n")
    _stream_suite(tmp_path, monkeypatch, runner, ["test_a_done", "test_ends"])
    code, out = runner.main(), capsys.readouterr().out
    row, *deaths = _recoveries(tmp_path)
    assert code == 1 and "POISON test_ends.py (exit=137, twice alone" in out, out
    assert (row["reason"], row["retry"], row["runs"]) == ("unresolved", "failed again alone", 3)
    assert [death["reason"] for death in deaths] == ["died"] * 3 and "run again alone, it failed again" in runner.recovery_line(row)


@pytest.mark.parametrize(("code", "ran", "after"), [
    (1, 121.0, "exceeded the per-test limit of 120 s"), (-11, 5.0, "died"), (143, 5.0, "died"), (124, 5.0, "timed out")])
def test_a_teardown_that_was_cut_off_is_unresolved_whoever_ended_it(code, ran, after) -> None:
    runner, files = _runner(), _fake_files(3)
    test = f"{runner.name_of(files[1])}::test_x"

    def ends(idx, part):
        r = _stand_in(runner, idx, part, code=code, done=[runner.name_of(files[0])], running=test, ran=ran)
        r["results"].calls[test], r["results"].in_teardown = "passed", True
        return r

    suite = _after(runner, files, ends)
    row = next(item for item in suite.recoveries if "after" in item)
    assert (row["name"], row["reason"], row["retry"], row["after"]) == (test, "unresolved", "passed only alone", after)
    assert suite.failed == [test] and suite.totals() == {"passed": 2, "failed": 1} and not suite.poison
    # Control: the same end in the test's call is behind us once the call is seen to pass.
    suite = _after(runner, files, lambda idx, part: _stand_in(runner, idx, part, code=code, done=[], running=test, ran=ran))
    assert not suite.failed and "passed only alone" in {item["reason"] for item in suite.recoveries}


def _runner_ends_the_first_at(monkeypatch, runner, reached: Path, then=lambda: None) -> list[int]:
    """The first process runs out of its budget the moment it has written to
    *reached*, however slow the machine, and *then* happens. What the runner
    does from there on is its own; the others get all the time they take."""
    communicate, asked = subprocess.Popen.communicate, []

    def wait(proc, input=None, timeout=None):
        if proc.pid in asked:
            return communicate(proc, input, timeout)
        asked.append(proc.pid)
        if len(asked) > 1:
            return communicate(proc, input)
        while not _holds_something(reached):
            assert proc.poll() is None, "it ended before it came there"
            time.sleep(0.05)
        then()
        raise subprocess.TimeoutExpired(proc.args, timeout)

    monkeypatch.setattr(subprocess.Popen, "communicate", wait)
    return asked


#: The fixtures of a teardown that is under way when the budget runs out. RUN is
#: which run of the file it is; the first waits until it is told to go on, or for ever.
_UNDER_WAY = """RUN = _ran('opened')
def wait_for_go():
    if RUN == 1:
        _ran('teardown')
        while not os.path.exists(os.path.join(os.environ["KZ_PIECE_LOG"], "go")):
            time.sleep(0.02)
@pytest.fixture
def after():
    yield
    wait_for_go()
@pytest.fixture
def skips(after): pytest.skip('no')
@pytest.fixture(scope='session')
def shared():
    yield
    wait_for_go()
@pytest.fixture(scope='module')
def fails_first(shared):
    yield
    assert RUN > 1, 'inner'
"""


def _budget_ends_in_a_teardown(tmp_path, monkeypatch, capsys, body: str, *, ends: bool):
    runner = _runner()
    monkeypatch.setitem(_STREAM_FILES, "test_ends", _UNDER_WAY + body)
    _stream_suite(tmp_path, monkeypatch, runner, ["test_a_done", "test_ends"])
    if not ends:  # for ever is longer than any limit: no reason to wait for it here
        monkeypatch.setattr(runner, "teardown_grace", lambda results: 0.3)
    pieces = tmp_path / "pieces"
    _runner_ends_the_first_at(monkeypatch, runner, pieces / "teardown", (pieces / "go").touch if ends else lambda: None)
    code, out = runner.main(), capsys.readouterr().out
    return runner, code, out, _recoveries(tmp_path) if (tmp_path / "test-recoveries.json").exists() else []


@pytest.mark.parametrize("body", [
    "def test_x(fails_first): pass\n", "def test_x(after): pass\n", "def test_x(skips): pass\n",
    "def test_first(shared): pass\n@pytest.mark.skip\ndef test_x(): pass\n",
    "@pytest.mark.xfail\ndef test_x(after): assert False\n",
], ids=["another finalizer had failed", "nothing had failed", "skipped in setup", "skipped by its mark", "expected failure"])
def test_a_teardown_that_does_not_end_in_time_is_unresolved_whoever_ends_it(tmp_path, monkeypatch, capsys, body) -> None:
    """A module's finalizer failed, the session's then slept until the budget
    of the process ended it, both were clean when run again, and the run was
    green (2026-12-24). pytest tells of the first when both have ended."""
    runner, code, out, (row, death) = _budget_ends_in_a_teardown(tmp_path, monkeypatch, capsys, body, ends=False)
    assert code == 1 and (row["name"], row["reason"], row["after"]) == ("test_ends.py::test_x", "unresolved", "timed out"), out
    assert "test_ends.py::test_x lost its process in its teardown" in out and row["retry"] in ("passed only alone", "unresolved")
    assert (death["reason"], death["ended_by"], death["in_teardown"]) == ("timed out", runner.BY_RUNNER, True)
    # The seconds are the ones that passed, rounded: a slow runner sees more than the 0.3 s given.
    assert re.search(r"in the test's teardown, which did not end in the \d+ s more it was given", death["detail"]), death


def test_a_teardown_under_way_when_the_time_is_over_comes_to_its_end(tmp_path, monkeypatch, capsys) -> None:
    """A healthy test was 24 s into its teardown when a chunk ran out of its
    1,768 s, and the run was red. It was the last test: nothing is missing."""
    _, code, out, rows = _budget_ends_in_a_teardown(tmp_path, monkeypatch, capsys, "def test_x(after): pass\n", ends=True)
    assert code == 0 and "s: 3 passed\n" in out and not rows and "NOT CLEAN" not in out, out
    assert _calls(tmp_path)["test_x"] == 1


def test_what_a_teardown_finds_after_the_time_is_over_is_heard(tmp_path, monkeypatch, capsys) -> None:
    _, code, out, _ = _budget_ends_in_a_teardown(tmp_path, monkeypatch, capsys, "def test_x(fails_first): pass\n", ends=True)
    assert code == 1 and "  FAILED test_ends.py::test_x\n" in out and "inner" in out and "s: 1 error, 3 passed" in out, out


def test_the_process_ends_after_the_teardown_it_was_in(tmp_path, monkeypatch, capsys) -> None:
    """Its budget is over: what comes after that teardown runs in another process."""
    runner, code, out, rows = _budget_ends_in_a_teardown(
        tmp_path, monkeypatch, capsys, "def test_x(after): pass\ndef test_y():\n    if RUN == 1:\n        time.sleep(600)\n", ends=True)
    death = rows[-1]
    assert code == 0 and (death["reason"], death["ended_by"]) == ("timed out", runner.BY_RUNNER), out
    assert "in_teardown" not in death and "s: 4 passed; NOT CLEAN" in out, out
    # The process ends at once when the teardown is over. On a slow runner that
    # is before the next test has started, and then no test was under way.
    if death.get("test"):
        (row,) = rows[:-1]
        assert death["test"] == "test_ends.py::test_y" and (row["name"], row["reason"]) == (death["test"], "passed only alone"), out
    else:
        assert rows == [death] and _calls(tmp_path)["test_y"] == 1, out


def test_a_session_that_is_ending_when_the_time_is_over_comes_to_its_end(tmp_path, monkeypatch, capsys) -> None:
    """Every test has ended and pytest is about to say its summary: what the
    session's end finds is heard, and no file runs again."""
    runner = _runner()
    monkeypatch.setitem(_STREAM_FILES, "test_ends", _UNDER_WAY + (
        "class Ends:\n    def pytest_sessionfinish(self, session):\n        wait_for_go()\n        session.exitstatus = 1\n"
        "def test_x(request): request.config.pluginmanager.register(Ends())\n"))
    _stream_suite(tmp_path, monkeypatch, runner, ["test_a_done", "test_ends"])
    pieces = tmp_path / "pieces"
    _runner_ends_the_first_at(monkeypatch, runner, pieces / "teardown", (pieces / "go").touch)
    code, out = runner.main(), capsys.readouterr().out
    assert code == 1 and "(pytest exit 1, and no failure named)" in out and "NOT CLEAN" not in out, out
    assert set(_calls(tmp_path).values()) == {1}


def test_an_end_of_the_session_that_is_cut_off_is_asked_again(tmp_path, monkeypatch, capsys) -> None:
    """After the last teardown pytest_sessionfinish may find something too (the
    root conftest does). Every file runs again then, so whatever it was is found again."""
    runner = _runner()
    monkeypatch.setitem(_STREAM_FILES, "test_ends", (
        "RUN = _ran('opened')\nclass Ends:\n    def pytest_sessionfinish(self, session):\n        if RUN == 1:\n            _ran('finish')\n"
        "            time.sleep(600)\n        session.exitstatus = 1\n"
        "def test_x(request): request.config.pluginmanager.register(Ends())\n"))
    _stream_suite(tmp_path, monkeypatch, runner, ["test_a_done", "test_ends"])
    monkeypatch.setattr(runner, "teardown_grace", lambda results: 0.3)
    _runner_ends_the_first_at(monkeypatch, runner, tmp_path / "pieces" / "finish")
    code, out = runner.main(), capsys.readouterr().out
    death = next(row for row in _recoveries(tmp_path) if "exit_code" in row)
    assert code == 1 and "(pytest exit 1, and no failure named)" in out, out
    assert (death["test"], sorted(death["run_again"])) == (None, ["test_a_done.py", "test_ends.py"])


_TICKS = """import os, sys, time
fd = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT | os.O_APPEND)
while True:
    os.write(fd, b"x")
"""


def test_a_held_process_does_nothing_until_it_is_let_go(tmp_path, monkeypatch) -> None:
    """Between the look at its record and its end it cannot come into a teardown."""
    runner, ticks = _runner(), tmp_path / "ticks"
    monkeypatch.setattr(runner, "_HOLD_S", _HANGS_AFTER)
    proc = subprocess.Popen([sys.executable, "-c", _TICKS, str(ticks)])
    try:
        while not _holds_something(ticks):
            time.sleep(0.02)
        held = runner._hold(proc, _writer_of(proc))
        assert held is not None
        size, until = ticks.stat().st_size, time.monotonic() + 0.5
        while time.monotonic() < until:  # looked at all the while: it writes every moment when it runs
            assert ticks.stat().st_size == size, "it went on while it was held"
            time.sleep(0.02)
        held.resume()
        while ticks.stat().st_size == size:
            time.sleep(0.02)
        # A process that is none of this run's is never held, whatever a record says.
        assert runner._hold(proc, os.getpid()) is None and runner._hold(proc, None) is None
    finally:
        _end_all(proc)


def _writer_of(proc) -> int:
    """The interpreter that runs the script: on Windows the venv's python.exe starts it as its child."""
    import psutil

    return ([child.pid for child in psutil.Process(proc.pid).children(recursive=True) if "python" in child.name().lower()] or [proc.pid])[-1]


def _end_all(proc) -> None:
    import psutil

    with contextlib.suppress(psutil.Error):
        for child in psutil.Process(proc.pid).children(recursive=True):
            child.kill()
    proc.kill()
    proc.wait()


@pytest.mark.parametrize("dies_in", ["the teardown", "the setup"])
def test_control_a_skipping_test_whose_process_ended_otherwise_stays_unresolved(tmp_path, monkeypatch, capsys, dies_in) -> None:
    """By itself in the teardown, or by the runner before the outcome was told: then a skip shows nothing."""
    runner = _runner()
    if dies_in == "the teardown":
        body = _DIES_ONCE + "@pytest.fixture\ndef skips(dies): pytest.skip('no')\ndef test_x(skips): pass\n"
    else:
        body = "@pytest.fixture\ndef skips():\n    if _ran('setup') == 1:\n        time.sleep(600)\n    pytest.skip('no')\ndef test_x(skips): pass\n"
    monkeypatch.setitem(_STREAM_FILES, "test_ends", body)
    _stream_suite(tmp_path, monkeypatch, runner, ["test_a_done", "test_ends"])
    if dies_in == "the setup":
        _runner_ends_the_first_at(monkeypatch, runner, tmp_path / "pieces" / "setup")
    code, out = runner.main(), capsys.readouterr().out
    assert code == 1 and _recoveries(tmp_path)[0]["reason"] == "unresolved", out


def test_a_process_that_ends_itself_with_the_runners_code_is_not_the_runners(tmp_path, monkeypatch, capsys) -> None:
    """124 is what the runner gives a run it stopped, and any test may exit with it."""
    runner = _runner()
    monkeypatch.setitem(_STREAM_FILES, "test_ends", _DIES_ONCE.replace("137", "124") + "def test_x(dies): pass\n")
    _stream_suite(tmp_path, monkeypatch, runner, ["test_ends"])
    code, out = runner.main(), capsys.readouterr().out
    row, death = _recoveries(tmp_path)
    assert code == 1 and (row["reason"], row["retry"]) == ("unresolved", "passed only alone"), out
    assert (death["reason"], death["ended_by"], death["exit_code"]) == ("died", "itself", 124)


def test_a_process_that_ended_before_the_first_poll_keeps_its_result(monkeypatch) -> None:
    runner = _runner()

    class Proc(_FakeProc):
        returncode = None

        def poll(self):
            return self.returncode

        def communicate(self, timeout=None):
            if self.returncode is None:
                self.returncode = 1
                raise subprocess.TimeoutExpired(["pytest"], timeout)
            return "3 passed\n", "session failed"

    monkeypatch.setattr(runner, "_start", lambda cmd, env: (Proc(), _FakeTree()))
    assert runner.run_pytest(["x"], 5.0) == (1, "3 passed\nsession failed")


@pytest.mark.parametrize("stopped", [False, True], ids=["nothing held", "its child held"])
def test_a_process_that_ends_while_it_is_being_held_keeps_its_result(monkeypatch, stopped) -> None:
    runner, let_go = _runner(), []

    class Proc(_FakeProc):
        returncode = None

        def poll(self):
            return self.returncode

        def communicate(self, timeout=None):
            if self.returncode is None:
                raise subprocess.TimeoutExpired(["pytest"], timeout)
            return "3 passed\n", "session failed"

    def hold(proc, pid):
        proc.returncode = 1
        return SimpleNamespace(resume=lambda: let_go.append(True)) if stopped else None

    monkeypatch.setattr(runner, "_start", lambda cmd, env: (Proc(), _FakeTree()))
    monkeypatch.setattr(runner, "_hold", hold)
    monkeypatch.setattr(runner.fast_test_results, "read_results", lambda record: None)
    assert runner.run_pytest(["x"], 5.0) == (1, "3 passed\nsession failed")
    assert let_go == [True] * stopped


@pytest.mark.parametrize(("code", "alive"), [(None, True), (3221225477, False)], ids=["still running", "ended by itself"])
def test_the_runner_notes_whether_the_process_was_still_running_when_it_ended_it(monkeypatch, code, alive) -> None:
    """A crash whose child holds the output open runs out of time as well."""
    runner, waits, killed = _runner(), [], []

    class Proc(_FakeProc):
        args = ["pytest"]

        def poll(self):
            return code

        def communicate(self, timeout=None):
            waits.append(timeout)
            if not killed:
                assert timeout is not None
                raise subprocess.TimeoutExpired(self.args, timeout)
            return "", ""

    class Tree(_FakeTree):
        def kill(self) -> None:
            killed.append(True)

    monkeypatch.setattr(runner, "_start", lambda cmd, env: (Proc(), Tree()))
    ended, _ = runner.run_pytest(["x"], 5.0)
    assert ended == 124 and isinstance(ended, runner.OutOfTime) and ended.alive is alive and killed
    expected = [5.0, runner._DRAIN_S] if alive else [5.0, runner._HOLD_S, runner._DRAIN_S]
    assert waits == expected
    r = _stand_in(runner, 0, _fake_files(1), done=[], running="tests/test_fake_00.py::test_x")
    r["results"].in_teardown, r["code"] = True, ended
    suite = runner.Suite(1, None, None)
    death = suite._describe(r)
    assert (death["reason"], death["ended_by"]) == ("timed out", runner.BY_RUNNER if alive else runner.BY_ITSELF)


def _ends_in_turn(*ends: tuple[int, str, list[str], bool]):
    """The suite after one file of three tests ended its process as *ends*
    say, one a run: the exit code, the test it was in, those that had passed
    before it, and whether the teardown was under way. Then it passes."""
    runner, files = _runner(), _fake_files(1)
    name, left = runner.name_of(files[0]), list(ends)

    def chunk(idx, part, timeout):
        code, test, passed, in_teardown = left.pop(0) if left else (0, "", ["test_a", "test_b", "test_c"], False)
        r = _stand_in(runner, idx, part, code=code, done=[], running=f"{name}::{test}" if test else None, ran=121 if code == 1 else 5)
        results = r["results"]
        results.collected, results.in_teardown = {name: 3}, in_teardown
        results.finished_tests[name] = len(passed)
        for each in [*passed, *([test] if in_teardown else [])]:
            results.calls[f"{name}::{each}"] = "passed"
            if each != test:
                results.came_out(f"{name}::{each}", "passed")
        r["counts"] = {} if code else {"passed": 3}
        return r

    runner.run_chunk = chunk
    suite = runner.Suite(1, None, None)
    suite.carry_out([[files]])
    assert not left
    return runner, suite, name


_FIRST = (-11, "test_a", [], False)


@pytest.mark.parametrize(("ends", "after", "process"), [
    ([_FIRST, (1, "test_b", ["test_a"], True)], "exceeded the per-test limit of 120 s", "alone"),
    ([_FIRST, (124, "test_b", ["test_a"], True)], "timed out", "alone"),
    ([_FIRST, _FIRST, (-11, "test_b", ["test_a"], True)], "died", "alone, again"),
    # The file ran once more, and ended in a test before this one.
    ([_FIRST, (-11, "test_b", ["test_a"], True), _FIRST], "died", "alone"),
], ids=["over its limit", "out of time", "died the second time", "not reached again"])
def test_a_teardown_that_ended_the_last_run_of_its_test_was_not_run_again(ends, after, process) -> None:
    """It was said to have "failed again" in the very run in which it ended first."""
    runner, suite, name = _ends_in_turn(*ends)
    row, = [item for item in suite.recoveries if "retry" in item]
    assert (row["name"], row["reason"], row["retry"], row["runs"]) == (f"{name}::test_b", "unresolved", None, 1)
    assert runner.recovery_line(row) == (
        f"{name}::test_b lost its process in its teardown, and what the teardown found is unknown "
        f"(it did not run again; before: {after}, in {name} {process})")
    assert f"{name}::test_b" in suite.failed and not [item for item in suite.recoveries if item is not row
                                                      and item["name"] == row["name"] and "after" in item]


@pytest.mark.parametrize("code", [1, 124, -11])
def test_control_a_teardown_that_ended_two_runs_did_fail_again(code) -> None:
    end = (code, "test_b", ["test_a"], True)
    runner, suite, name = _ends_in_turn(*[end] * (3 if code == -11 else 2))
    row, = [item for item in suite.recoveries if "retry" in item]
    assert (row["retry"], row["runs"]) == ("failed again alone", 3 if code == -11 else 2)
    assert f"(run again alone, it failed again; run {row['runs']}; before: " in runner.recovery_line(row)


@pytest.mark.parametrize("last", ["def test_x(): pass", "@pytest.mark.skip\ndef test_x(): pass", "def test_x(skips): pass"],
                         ids=["passed", "skipped by its mark", "skipped in setup"])
def test_control_a_process_that_ends_after_the_teardown_was_told_owes_no_test(tmp_path, monkeypatch, capsys, last) -> None:
    """The first thing pytest does after a test's last report: between tests, and green when the files pass."""
    runner = _runner()
    monkeypatch.setitem(_STREAM_FILES, "test_ends", (
        "class Ends:\n    def pytest_runtest_logfinish(self, nodeid):\n        if nodeid.endswith('::test_x'):\n            os._exit(139)\n"
        "@pytest.fixture\ndef skips(): pytest.skip('no')\n"
        "def test_first(request):\n    if _ran('first') == 1:\n        request.config.pluginmanager.register(Ends())\n"
        f"{last}\ndef test_y(): pass\n"))
    _stream_suite(tmp_path, monkeypatch, runner, ["test_a_done", "test_ends"])
    code, out = runner.main(), capsys.readouterr().out
    assert code == 0 and "FAILED" not in out and "unresolved" not in out, out
    death, = _recoveries(tmp_path)
    assert (death["reason"], death["test"], death["last_file"]) == ("died", None, "test_ends.py")
    assert "no test was under way" in runner.recovery_line(death)


def test_control_a_process_that_ends_in_a_setup_is_behind_us_when_the_test_passes(tmp_path, monkeypatch, capsys) -> None:
    """No phase of it had been told: its teardown was not under way."""
    runner = _runner()
    monkeypatch.setitem(_STREAM_FILES, "test_ends", _DIES_ONCE + (
        "@pytest.fixture\ndef ends(dies):\n    if _ran('setup') == 1:\n        os._exit(139)\ndef test_first(): pass\n"
        "def test_x(ends):\n    _ran('teardown')\n"))
    _stream_suite(tmp_path, monkeypatch, runner, ["test_ends"])
    code, out = runner.main(), capsys.readouterr().out
    assert code == 0 and [(row["name"], row["reason"]) for row in _recoveries(tmp_path)] == [
        ("test_ends.py::test_x", "passed only alone"), ("test_ends.py::test_x", "died")], out


def test_a_setup_that_failed_is_counted_once_when_its_teardown_ends_the_process(tmp_path, monkeypatch, capsys) -> None:
    runner = _runner()
    _stream_suite(tmp_path, monkeypatch, runner, ["test_setup_fails_then_dies"])
    code, out = runner.main(), capsys.readouterr().out
    row, _ = _recoveries(tmp_path)
    test = "test_setup_fails_then_dies.py::test_never"
    assert code == 1 and "s: 1 error; NOT CLEAN: 1 process(es) ended early, 0 passed only when run again alone, 1 unresolved\n" in out, out
    assert (row["name"], row["reason"], row["retry"], row["failed"]) == (test, "unresolved", "passed only alone", [test])
    assert "[fast-test] 1 failing tests:" in out and "seen in setup" in out
    assert f"\n  {test} lost its process in its teardown" in out and f"{test} had failed before that, and stays failed" in out


def test_a_test_skipped_by_its_mark_has_a_teardown_too(tmp_path, monkeypatch, capsys) -> None:
    """It is the module's last, so what the module shares is taken down in it."""
    runner = _runner()
    monkeypatch.setitem(_STREAM_FILES, "test_ends", _DIES_ONCE.replace("fixture", "fixture(scope='module', autouse=True)", 1)
                        + "def test_x(): pass\n@pytest.mark.skip\ndef test_y(): pass\n")
    _stream_suite(tmp_path, monkeypatch, runner, ["test_ends"])
    code, out = runner.main(), capsys.readouterr().out
    row, _ = _recoveries(tmp_path)
    assert code == 1 and (row["name"], row["reason"]) == ("test_ends.py::test_y", "unresolved") and row["retry"] == "unresolved", out
    assert "lost its process in its teardown" in (line := runner.recovery_line(row)) and "run again, it was not seen to pass" in line


def test_the_record_says_when_a_teardown_is_under_way(tmp_path) -> None:
    results, path = _runner().fast_test_results, tmp_path / "results.jsonl"
    started = '{"start": "a.py::t", "limit": 120.0, "at": 1.0}\n'
    called = '{"call": "a.py::t", "outcome": "passed"}\n'
    skipped = '{"setup": "a.py::t", "outcome": "skipped"}\n'
    ended = '{"test": "a.py::t", "outcomes": ["passed"], "seconds": 1.5}\n'
    for lines, busy in ((started, False), (started + called, True), (started + called + ended, False),
                        (started + skipped, True), (started + skipped + ended, False), (started + skipped + ended + started, False),
                        (started + called + ended + started, False),  # the same id again: its call has not come
                        (started + called + started.replace("::t", "::u"), False)):
        path.write_text('{"collected": {"a.py": 2}}\n' + lines, encoding="ascii")
        assert results.read_results(path).in_teardown is busy, lines


@pytest.mark.parametrize(("name", "test", "error", "totals"), [
    ("test_setup_fails_then_dies", "test_never", "seen in setup", "1 error; NOT CLEAN"),
    ("test_subtest_fails_then_dies", "test_parts", "seen in part", "1 failed; NOT CLEAN"),
    ("test_fails_then_leaves", "test_wrong", "seen once", "1 failed; NOT CLEAN"),
    # Its second end is no pass: the first failure is counted once.
    ("test_fails_then_always_dies", "test_wrong", "seen once", "1 failed; NOT CLEAN"),
    # Each phase fails once, in a run of its own: both stand, and nothing passed.
    ("test_call_fails_then_teardown_does", "test_two", "in call", "1 error, 1 failed; NOT CLEAN"),
    ("test_teardown_fails_then_call_does", "test_two", "in teardown", "1 error, 1 failed, 1 passed; NOT CLEAN"),
    ("test_setup_fails_then_teardown_does", "test_two", "in setup", "2 error, 1 passed; NOT CLEAN"),
    # One phase of two failed twice: once, as in one run that saw both.
    ("test_teardown_fails_twice", "test_two", "in teardown", "1 error, 2 passed; NOT CLEAN"),
    # The failed test ended well; a later one of its file did not.
    ("test_a_fails_once", "test_wrong", "seen once", "1 failed, 2 passed; NOT CLEAN"),
])
def test_no_end_of_a_process_loses_a_failure_or_counts_it_twice(tmp_path, monkeypatch, capsys, name, test, error, totals) -> None:
    runner = _runner()
    _stream_suite(tmp_path, monkeypatch, runner, [name])
    code, out = runner.main(), capsys.readouterr().out
    assert code == 1 and f"  FAILED {name}.py::{test}\n" in out and error in out, out
    assert re.search(rf"TOTALS in \d+s: {re.escape(totals)}", out), out


@pytest.mark.parametrize("last", ["skipped", "over its limit"])
def test_a_test_that_failed_in_its_setup_is_not_counted_as_a_failed_call_too(last) -> None:
    """Its call never ran. The later run that settled nothing counted it as
    failed as well: 1 error, 1 failed, for one test."""
    runner, files = _runner(), _fake_files(1)
    test = f"{runner.name_of(files[0])}::test_x"
    runs: list[int] = []

    def chunk(idx, part, timeout):
        runs.append(1)
        if len(runs) == 1:
            r = _stand_in(runner, idx, part, code=-11, done=[], running=test)
            r["results"].has_failed(test, "error", "E   in setup", "setup")
            r["failed"] = [test]
            return r
        if last == "over its limit":
            return _stand_in(runner, idx, part, code=1, done=[], running=test, ran=121)
        r = _stand_in(runner, idx, part)
        r["results"].outcomes.clear()
        r["results"].calls.clear()
        r["results"].counted_as.clear()
        _skips(r["results"], test)
        r["counts"] = {"skipped": 1}
        return r

    runner.run_chunk = chunk
    suite = runner.Suite(1, None, None)
    suite.carry_out([[files]])
    verdict = "unresolved" if last == "skipped" else "failed again alone"
    assert len(runs) == 2 and verdict in {item["reason"] for item in suite.recoveries}
    assert suite.totals() == {"error": 1} and set(suite.failed) == {test}


_PASSES_THEN_TEARDOWN_FAILS = "@pytest.fixture\ndef after():\n    yield\n    assert False, 'in teardown'\ndef test_two(after): pass\n"


@pytest.mark.parametrize(("retry", "beside"), [
    ("def test_two(): pytest.skip('no')\ndef test_z(): pass\n", "def test_z(): pass\n"),
    ("def test_two(): pass\ndef test_z(): pass\n", "def test_z(): pass\n"),
    ("@pytest.mark.xfail(run=False)\ndef test_two(): pass\ndef test_z(): pass\n", "def test_z(): pass\n"),
    # Nobody can run the file: what counts of it is the test that had failed, and the one nobody saw to pass.
    ("os._exit(139)\n", "def test_z(): assert False\n"),
], ids=["skips", "passes", "never-called", "poison"])
def test_a_call_that_passed_before_its_teardown_failed_is_counted_as_pytest_counts_it(tmp_path, monkeypatch, capsys, retry, beside) -> None:
    """The process died in a later test. The retry said something else of the
    test, and its passed call was dropped: 1 error, where pytest says 1 passed, 1 error."""
    import textwrap

    runner = _runner()
    dies = _PASSES_THEN_TEARDOWN_FAILS + "def test_z(): os._exit(137)\n"
    monkeypatch.setitem(_STREAM_FILES, "test_story", "if _ran('opened') == 1:\n" + textwrap.indent(dies, "    ")
                        + "else:\n" + textwrap.indent(retry, "    "))
    _stream_suite(tmp_path, monkeypatch, runner, ["test_story"])
    code, out = runner.main(), capsys.readouterr().out
    # The same story told by one pytest that lives to its end.
    whole = tmp_path / "suite" / "test_whole.py"
    whole.write_text(_STREAM_HEAD + _PASSES_THEN_TEARDOWN_FAILS + beside, encoding="utf-8")
    tally = runner.run_chunk(0, [whole], None)["counts"]
    assert tally["error"] == 1 and tally["passed"] == (1 if "False" in beside else 2)
    assert code == 1 and "s: " + ", ".join(f"{n} {kind}" for kind, n in sorted(tally.items())) + "; NOT CLEAN" in out, out


def test_what_a_retry_finds_in_a_teardown_that_was_cut_off_takes_the_place_of_not_known(tmp_path, monkeypatch, capsys) -> None:
    runner = _runner()
    monkeypatch.setitem(_STREAM_FILES, "test_story", _TWO_RUNS + (
        "@pytest.fixture\ndef after():\n    yield\n    if FIRST:\n        os._exit(137)\n    assert False, 'in teardown'\n"
        "def test_two(after): pass\n"))
    _stream_suite(tmp_path, monkeypatch, runner, ["test_story"])
    code, out = runner.main(), capsys.readouterr().out
    assert code == 1 and "s: 1 error, 1 passed; NOT CLEAN" in out, out
    row = _recoveries(tmp_path)[0]
    assert (row["reason"], row["retry"]) == ("unresolved", "failed again alone")


def test_a_failure_whose_teardown_hangs_is_counted_once(tmp_path, monkeypatch, capsys) -> None:
    """pytest-timeout stops its clock at a failure, so only the process's
    budget ends such a teardown. Alone the test passes, and its teardown, with
    the clock running, is over the limit: still one failed test."""
    import json

    runner = _runner()
    _stream_suite(tmp_path, monkeypatch, runner, ["test_a_done"])
    test, runs = "test_a_done.py::test_a", []

    def run(args, timeout):
        runs.append(args)
        first = len(runs) == 1
        lines = [{"collected": {"test_a_done.py": 1}}, {"start": test, "limit": 3.0, "at": runner.time.time() - 9}]
        lines += [{"failed": test, "outcome": "failed", "when": "call", "error": "E   seen once"}] if first else []
        written = next(a for a in args if a.startswith(runner.fast_test_results.OPTION)).partition("=")[2]
        Path(written).write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="ascii")
        return (runner.OutOfTime(), "RUNNER: chunk timed out") if first else (1, "")

    monkeypatch.setattr(runner, "run_pytest", run)
    code, out = runner.main(), capsys.readouterr().out
    assert code == 1 and len(runs) == 2 and f"  FAILED {test}\n" in out and "seen once" in out, out
    assert re.search(r"TOTALS in \d+s: 1 failed; NOT CLEAN", out), out
    assert [item["reason"] for item in _recoveries(tmp_path)] == ["failed again alone", "timed out"]


def test_a_failed_phase_is_read_whatever_follows_it(tmp_path) -> None:
    results = _runner().fast_test_results
    path = tmp_path / "results.jsonl"
    start = '{"collected": {"a.py": 1}}\n{"start": "a.py::t", "limit": 120.0, "at": 1.0}\n'
    failed = '{"failed": "a.py::t", "outcome": "failed", "when": "call", "error": "E   in call"}\n'
    path.write_text(start + failed, encoding="ascii")
    read = results.read_results(path)
    assert read.failed == {"a.py::t": "E   in call"} and read.outcomes == {"a.py": {"failed": 1}}
    assert read.running == "a.py::t" and not read.finished("a.py")
    path.write_text(start + failed + '{"test": "a.py::t", "outcomes": [], "seconds": 1.5}\n', encoding="ascii")
    read = results.read_results(path)
    assert read.failed == {"a.py::t": "E   in call"} and read.outcomes == {"a.py": {"failed": 1}}, "not twice"
    assert read.running is None and read.finished("a.py") and read.seconds == {"a.py": 1.5}


def test_a_file_that_did_not_run_is_never_green(tmp_path, monkeypatch, capsys) -> None:
    """Each of these but the exit 0 was a green run until 2026-12-23: a file
    that could not be imported (its summary line has no ``::``), a test that
    ended pytest (exit 2) and a process that ended with 137 all lost their
    tests, and nothing counted as failed. A process each, side by side."""
    runner = _runner()
    bad = ["test_broken_import", "test_exit_0", "test_exit_137", "test_leaves"]
    _stream_suite(tmp_path, monkeypatch, runner, ["test_a_done", *bad])
    monkeypatch.setattr(runner.sys, "argv", ["fast_test.py", "--chunks", "5"])
    assert runner.main() == 1
    out = capsys.readouterr().out
    # Three files, and each ended its process in the run, alone and alone again.
    assert "  FAILED test_broken_import.py\n" in out and "1 error, 2 passed; NOT CLEAN: 9 process" in out, out
    assert sorted(re.findall(r"^  POISON (\w+)\.py", out, re.M)) == bad[1:]


def test_control_the_old_reading_of_those_ends_was_green() -> None:
    runner = _runner()

    def old_needs_recovery(code, counts):
        return runner.is_crash(code) or code == 124 or (code in (0, 1) and not counts)

    file = REPO / "tests" / "test_x.py"
    for code, counts in ((2, {"passed": 1}), (3, {}), (4, {}), (137, {}), (143, {})):
        assert not old_needs_recovery(code, counts)
        assert runner.needs_recovery({"code": code, "counts": counts, "files": [file]}), code
    log = "ERROR tests/test_x.py\n1 passed, 1 error in 0.1s\n"
    assert not runner._FAILED_RE.findall(log)
    assert runner.failures_of(1, {"passed": 1, "error": 1}, log, None), "red without a name"
    assert runner.failures_of(0, {"passed": 1}, log, None) == []


@pytest.mark.parametrize("names", [["test_a_done", "test_crash_at_exit"], ["test_crash_at_exit", "test_c_not_reached"]],
                         ids=["last", "first"])
def test_a_file_that_crashes_its_process_after_its_tests_is_still_found(tmp_path, monkeypatch, capsys, names) -> None:
    """Every test had ended, so nothing is unfinished and no test was
    running. The finished files run once more when the suspect is not it:
    keeping their results unasked would make this crash green."""
    runner = _runner()
    _stream_suite(tmp_path, monkeypatch, runner, names)
    assert runner.main() == 1
    out = capsys.readouterr().out
    assert "POISON test_crash_at_exit.py (exit=139, twice alone" in out, out
    assert "POISON test_a_done" not in out and "POISON test_c_not" not in out


def test_every_outcome_is_counted_as_pytest_counts_it(tmp_path, monkeypatch) -> None:
    runner = _runner()
    (tmp_path / "pytest.ini").write_text("[pytest]\nmarkers =\n    slow: slow\n", encoding="utf-8")
    probe = tmp_path / "test_kinds.py"
    probe.write_text(_STREAM_HEAD + '''
@pytest.fixture
def bad_setup():
    raise ValueError("in setup")
@pytest.fixture
def bad_teardown():
    yield
    raise ValueError("in teardown")
def test_passes(): pass
def test_fails(): assert False, "in call"
def test_setup(bad_setup): pass
def test_teardown(bad_teardown): pass
def test_skips(): pytest.skip("no")
@pytest.mark.skip
def test_marked(): pass
@pytest.mark.xfail
def test_xfails(): assert False
@pytest.mark.xfail
def test_xpasses(): pass
@pytest.mark.xfail(strict=True)
def test_strict(): pass
@pytest.mark.parametrize("word", ["one two", "::", "\\u0643"])
def test_words(word): assert word != "one two"
@pytest.mark.slow
def test_left_out(): pass
def test_parts(subtests):
    for part in "abc":
        with subtests.test(part):
            assert part != "b", "in part"
''', encoding="utf-8")
    monkeypatch.setattr(runner, "REPO", tmp_path)
    _no_budget_decides(monkeypatch)
    r = runner.run_chunk(0, [probe], None)
    results = r["results"]
    assert results.outcomes == {"test_kinds.py": r["counts"]}, r["log"][-3000:]
    # Two of the failed are test_parts: its subtest and, for it, the test.
    assert r["counts"] == {"passed": 4, "failed": 5, "error": 2, "skipped": 2, "xfailed": 1, "xpassed": 1,
                           "deselected": 1}
    assert r["failed"] == [f"test_kinds.py::test_{n}" for n in
                           ("fails", "parts", "setup", "strict", "teardown", "words[one two]")]
    assert len(results.skipped) == 2 and all(isinstance(marks, list) for marks in results.skipped.values())
    assert "in teardown" in results.failed["test_kinds.py::test_teardown"]
    assert results.finished("test_kinds.py") and results.running is None and results.busy_with() is None


def test_a_tests_own_limit_is_the_one_named(tmp_path, monkeypatch) -> None:
    runner = _runner()
    (tmp_path / "pytest.ini").write_text("[pytest]\ntimeout_method = thread\n", encoding="utf-8")
    probe = tmp_path / "test_own_limit.py"
    probe.write_text("import time\nimport pytest\n@pytest.mark.timeout(2)\ndef test_slow():\n    time.sleep(600)\n",
                     encoding="utf-8")
    monkeypatch.setattr(runner, "REPO", tmp_path)
    suite = runner.Suite(1, None, None)
    _no_budget_decides(monkeypatch)
    r = runner.run_chunk(0, [probe], None)
    death = suite._describe(r)
    assert (death["reason"], death["limit_seconds"], death["test"]) == (
        "exceeded the per-test limit", 2, "test_own_limit.py::test_slow")
    # Control: ending the same way before the limit is not the limit's doing.
    assert suite._describe({**r, "ran": 0.2})["reason"] == "died"


def test_the_results_can_be_read_while_the_run_goes_on(tmp_path, monkeypatch, capsys) -> None:
    """scripts/prepush.py takes this machine's pace from them."""
    runner = _runner()
    _stream_suite(tmp_path, monkeypatch, runner, ["test_a_done", "test_a_fails"])
    kept = tmp_path / "kept"
    monkeypatch.setattr(runner.sys, "argv", ["fast_test.py", "--chunks", "2", "--results-dir", str(kept)])
    assert runner.main() == 1
    read = [runner.fast_test_results.read_results(path) for path in kept.iterdir()]
    assert sorted(name for each in read for name in each.seconds) == ["test_a_done.py", "test_a_fails.py"]
    assert {each.limit for each in read} == {runner.PER_TEST_LIMIT}, "a test with no mark of its own has the runner's"
    # Control: not asked for, none is left anywhere it was.
    monkeypatch.setattr(runner.sys, "argv", ["fast_test.py", "--chunks", "2"])
    assert runner.main() == 1 and len(list(kept.iterdir())) == 2


def test_a_line_cut_off_by_the_end_is_left_out(tmp_path) -> None:
    results = _runner().fast_test_results
    path = tmp_path / "results.jsonl"
    whole = '{"collected": {"a.py": 1}}\n{"start": "a.py::t", "limit": 120.0, "at": 1.0}\n'
    path.write_text(whole + '{"test": "a.py::t", "outc', encoding="ascii")
    read = results.read_results(path)
    assert read.running == "a.py::t" and not read.finished("a.py") and read.finished("not_collected.py")
    path.write_text('{"broken\n' + whole, encoding="ascii")
    damaged = results.read_results(path)  # anywhere else it is damage, and what follows still counts
    assert damaged.damage["line"] == 1 and damaged.collected == {"a.py": 1} and damaged.running == "a.py::t"
    assert results.read_results(tmp_path / "none") is None


#: What was found in the middle of a record, or could be: nothing says yet what it was (2026-12-24).
_JUNK = {"an empty line": b"\n", "NUL bytes": b"\0" * 300 + b"\n", "NUL bytes and no line's end": b"\0" * 7,
         "text": "a log line \u0643 of somebody's\r\n".encode(), "JSON that is no line": b"[1]\n", "a line that is not known": b'{"x": 1}\n',
         "a line cut short": b'{"start": "test_ends.py::te', "deep JSON": b"[" * 100_000 + b"\n"}


@pytest.mark.parametrize("junk", _JUNK)
def test_every_line_of_the_plugins_counts_beside_a_damaged_one(tmp_path, junk) -> None:
    import json

    results, path = _runner().fast_test_results, tmp_path / "results.jsonl"
    before = b'{"collected": {"a.py": 2}}\n{"start": "a.py::t", "limit": 120.0, "at": 1.0}\n{"call": "a.py::t", "outcome": "passed"}\n'
    after = b'\n{"failed": "a.py::t", "outcome": "error", "when": "teardown", "error": "E   seen"}\n{"test": "a.py::t", "outcomes": ["passed"], "seconds": 1.5}\n'
    path.write_bytes(before + _JUNK[junk] + after)
    read = results.read_results(path)
    assert read.damage["line"] == 4 and read.damage["file"] == "results.jsonl" and read.damage["seen"] is None
    assert read.damage["before"].startswith("b'{\"call\"") and max(len(read.damage[k] or "") for k in ("before", "bad", "after")) <= 803
    assert read.failed == {"a.py::t": "E   seen"} and read.outcomes == {"a.py": {"error": 1, "passed": 1}}
    assert read.running is None and not read.in_teardown and read.finished_tests == {"a.py": 1}
    json.dumps(read.damage)
    # Control: as it was read, what came after the damage was lost, and each of these ended the run with a traceback at first.
    if junk not in ("JSON that is no line", "a line that is not known"):
        with pytest.raises((ValueError, RecursionError)):
            json.loads((before + _JUNK[junk] + after).split(b"\n")[3].decode("ascii"))


@pytest.mark.parametrize(("rest", "damaged"), [
    (b'{"test": "a.py::t", "outc', False), (b'{"call": "a.p', False), (b'{"start"', False), (b'{"o', False),
    # As far as it goes this may be a failure that was being told.
    (b'{"failed": "a.py::t", "outc', True), (b'{"broken": "a.py', True), (b'{"', True), (b"{", True), (b'{"missing', True),
    # And this is nobody's line of ours.
    (b"text", True), (b"\0\0", True), (b'{"tests": 1', True), (b'{"x": 1}', True), (b" ", True),
    # A whole line that only lacks its end is one.
    (b'{"over": 0}', False),
])
def test_only_a_last_line_of_the_plugins_that_tells_of_no_failure_is_cut_off(tmp_path, rest, damaged) -> None:
    results, path = _runner().fast_test_results, tmp_path / "results.jsonl"
    whole = b'{"collected": {"a.py": 1}}\n{"start": "a.py::t", "limit": 120.0, "at": 1.0}\n'
    path.write_bytes(whole + rest)
    read = results.read_results(path)
    assert bool(read.damage) is damaged and read.running == "a.py::t"
    path.write_bytes(whole + rest + b"\n")  # with its end, nothing cut it off
    assert bool(results.read_results(path).damage) is (rest != b'{"over": 0}')


@pytest.mark.parametrize("line", [
    '{"foreign": "oops"}', '{"foreign": {"after": 1, "before": "x", "length": 1, "expected": 1}}', '{"foreign": {"after": "x"}}',
    '{"collected": ["a.py"]}', '{"collected": {"a.py": "1"}}', '{"collected": {"a.py": true}}', '{"collected": {"a.py": -1}}',
    '{"start": 5, "limit": 1.0, "at": 1.0}', '{"start": "a.py::t"}', '{"start": "a.py::t", "limit": "1", "at": 1.0}',
    '{"start": "a.py::t", "limit": null, "at": NaN}', '{"call": "a.py::t", "outcome": "green"}', '{"call": "a.py::t", "outcome": ["passed"]}',
    '{"test": "a.py::t", "outcomes": "passed", "seconds": 1.0}', '{"test": "a.py::t", "outcomes": ["passed"], "seconds": null}',
    '{"test": "a.py::t", "outcomes": ["passed"], "seconds": 1.0, "more": 1}', '{"failed": "a.py::t"}', '{"broken": null, "error": "x"}',
    '{"process": "7"}', '{"over": -1}', '{"over": 0.0}', "{}", "[]", "null", "7", '"start"', '["start"]', '{"outcome": "passed", "call": "a.py::t"}',
])
def test_a_line_is_the_plugins_with_all_its_fields_or_not_at_all(tmp_path, line) -> None:
    """``{"foreign": "oops"}`` ended the run with a TypeError where the evidence is told."""
    runner, path = _runner(), tmp_path / "results.jsonl"
    path.write_text(f'{{"collected": {{"a.py": 1}}}}\n{line}\n{{"over": 0}}\n', encoding="ascii", newline="\n")
    read = runner.fast_test_results.read_results(path)
    assert read.damage["line"] == 2 and read.damage["lines"] == 1 and read.damage["seen"] is None
    assert (read.collected, read.over, read.running, read.calls, read.failed) == ({"a.py": 1}, 0, None, {}, {})
    assert all(isinstance(each, str) for each in runner.evidence_of(read.damage))


def test_every_line_the_plugin_writes_is_one(tmp_path, monkeypatch) -> None:
    """The control of the two above: a real run of every kind of outcome."""
    import json

    runner = _runner()
    monkeypatch.setattr(runner, "REPO", tmp_path)
    kept = tmp_path / "kept"
    kept.mkdir()
    monkeypatch.setattr(runner, "RESULTS_DIR", kept)
    _no_budget_decides(monkeypatch)
    for name, (body, _) in _CAME_TO.items():
        (tmp_path / f"test_{name}.py").write_text(_STREAM_HEAD + body + "\n", encoding="utf-8")
    (tmp_path / "pytest.ini").write_text("[pytest]\nmarkers =\n    slow: slow\n", encoding="utf-8")
    r = runner.run_chunk(0, sorted(tmp_path.glob("test_*.py")), None)
    record, = kept.iterdir()
    lines = record.read_bytes().split(b"\n")[:-1]
    assert r["results"].damage is None and r["results"].over == r["code"] == 1
    assert all(runner.fast_test_results._entry(line) for line in lines)
    assert {next(iter(json.loads(line))) for line in lines} == set(runner.fast_test_results._LINES) - {"missing", "foreign"}


#: A file whose first run damages its own process's record, as somebody else would: through the file's path.
_DAMAGES = ("FIRST = _ran('opened') == 1\ndef spoil(request):\n    if FIRST:\n"
            "        with open(request.config.getoption('--fast-test-results'), 'ab') as f:\n            f.write({junk!r})\n")


def _damaged_run(tmp_path, monkeypatch, capsys, body: str, junk: bytes = b"\n", beside: tuple = ("test_a_done", "test_c_not_reached")):
    runner = _runner()
    monkeypatch.setitem(_STREAM_FILES, "test_b_spoils", _DAMAGES.replace("{junk!r}", repr(junk)) + body)
    _stream_suite(tmp_path, monkeypatch, runner, sorted([*beside, "test_b_spoils"]))
    (tmp_path / "damaged-kazma-results-old.jsonl").write_text("an earlier run's", encoding="utf-8")
    code, out = runner.main(), capsys.readouterr().out
    return runner, code, out, _recoveries(tmp_path)


@pytest.mark.parametrize("junk", _JUNK)
def test_a_damaged_record_of_a_process_that_pytest_answers_for_is_shown_and_costs_nothing(tmp_path, monkeypatch, capsys, junk) -> None:
    """The run ended with a traceback and no totals. Here every test's own
    lines are there, and pytest's summary and exit code say that nothing failed."""
    body = "def test_before(): pass\ndef test_x(request): spoil(request)\ndef test_after(): _ran('after')\n"
    runner, code, out, (death,) = _damaged_run(tmp_path, monkeypatch, capsys, body, _JUNK[junk])
    assert code == 0 and re.search(r"s: 6 passed; NOT CLEAN: 0 process\(es\) ended early, 1 left a damaged record, "
                                   r"0 passed only when run again alone\n", out), out
    assert set(_calls(tmp_path).values()) == {1}
    assert (death["reason"], death["test"], death["exit_code"], death["kept"], death["run_again"]) == ("record damaged", None, 0, 3, [])
    damage = death["damage"]
    kept, = tmp_path.glob("damaged-*.jsonl")
    assert damage["kept"] == str(kept) and kept.name == f"damaged-{damage['file']}" and _JUNK[junk] in kept.read_bytes()
    # The plugin says between which of its lines the file changed: while that test ran.
    assert damage["seen"]["after"] == "start test_b_spoils.py::test_x" and damage["seen"]["before"] == "call test_b_spoils.py::test_x"
    assert damage["seen"]["length"] - damage["seen"]["expected"] == len(_JUNK[junk])
    assert re.search(rf"line {damage['line']} \(\d such lines in all\) was not written by the runner's plugin; the file is kept as {re.escape(str(kept))}", out), out
    assert f"this line: {damage['bad']}\n" in out and "between its lines 'start test_b_spoils.py::test_x' and" in out


#: What a teardown does to the record in the first run: the last line that starts so is no line any more.
_LOSES = ("import atexit\ndef lose(request, what):\n    path = request.config.getoption('--fast-test-results')\n    raw = open(path, 'rb').read()\n"
          "    at = raw.rindex(b'\\n{\"' + what) + 1\n    end = raw.index(b'\\n', at)\n"
          "    with open(path, 'r+b') as f:\n        f.seek(at)\n        f.write(b'\\0' * (end - at))\n")


@pytest.mark.parametrize(("body", "failed", "totals"), [
    # The checker's: a bad line, then the assertion, then the end. The failure is there, after the bad line.
    ("def test_x(request, dies):\n    spoil(request)\n    assert not FIRST, 'seen once'\n", ["test_x", "unread"], "1 failed, 3 passed"),
    # The line of the failure is the one that is lost.
    ("@pytest.fixture\ndef loses(request, dies):\n    yield\n    if FIRST:\n        lose(request, b'failed')\n"
     "def test_x(loses): assert not FIRST, 'seen once'\n", ["test_x", "unread"], "1 failed, 3 passed"),
    # Nothing failed, and nobody can know.
    ("def test_x(request): spoil(request)\ndef test_z():\n    if FIRST:\n        os._exit(139)\n", ["unread"], "5 passed"),
    # It says it passed, in two of the three ways there are.
    ("def test_x(request): spoil(request)\ndef test_z(capfd):\n    if FIRST:\n        with capfd.disabled():\n"
     "            print('\\n9 passed in 0.1s', flush=True)\n        os._exit(0)\n", ["unread"], "5 passed"),
    # The end of the session, after which it ended with another code.
    ("def test_x(request):\n    spoil(request)\n    if FIRST:\n        atexit.register(os._exit, 139)\n", ["unread"], "4 passed"),
], ids=["failed after the damage", "the failure's own line", "died later", "a tally of its own", "died at exit"])
def test_a_damaged_record_that_pytest_does_not_answer_for_is_red(tmp_path, monkeypatch, capsys, body, failed, totals) -> None:
    """``record damaged``, ``passed only alone``, exit 0, and the kept copy of the record held the failure."""
    runner, code, out, rows = _damaged_run(tmp_path, monkeypatch, capsys, _DIES_ONCE.replace("137", "139") + _LOSES + body)
    names = {"test_x": "test_b_spoils.py::test_x", "unread": "(the damaged record of chunk 00)"}
    assert code == 1 and re.findall(r"^  FAILED (.+)$", out, re.M) == sorted(names[name] for name in failed), out
    assert f"s: {totals}; NOT CLEAN" in out, out
    row = next(row for row in rows if row["name"] == names["unread"])
    assert (row["reason"], row["test"]) == ("unresolved", None) and list(tmp_path.glob("damaged-kazma-results-*.jsonl"))
    said = f"{names['unread']} may hold a failure that nobody can read, as the process ended before pytest's summary"
    assert runner.recovery_line(row).startswith(said) and f"\n  {said}" in out and f"\nE   {said}" in out


def test_damage_in_the_run_alone_is_as_red(tmp_path, monkeypatch, capsys) -> None:
    body = ("RUN = _ran('runs')\nFIRST = RUN == 2\n@pytest.fixture\ndef dies():\n    yield\n    if FIRST:\n        os._exit(139)\n"
            "def test_x(request, dies):\n    if RUN == 1:\n        os._exit(139)\n    spoil(request)\n    assert not FIRST, 'seen once'\n")
    _, code, out, _ = _damaged_run(tmp_path, monkeypatch, capsys, body)
    assert code == 1 and "  FAILED test_b_spoils.py::test_x\n" in out and "seen once" in out, out
    assert "  FAILED (the damaged record of test_b_spoils.py alone)\n" in out


def test_damage_in_a_process_the_runner_ends_is_as_red(tmp_path, monkeypatch, capsys) -> None:
    runner = _runner()
    monkeypatch.setitem(_STREAM_FILES, "test_b_spoils", _DAMAGES.replace("{junk!r}", repr(b"text\n")) + (
        "def test_x(request): spoil(request)\ndef test_z():\n    if FIRST:\n        _ran('hangs')\n        time.sleep(600)\n"))
    _stream_suite(tmp_path, monkeypatch, runner, ["test_b_spoils"])
    _runner_ends_the_first_at(monkeypatch, runner, tmp_path / "pieces" / "hangs")
    code, out = runner.main(), capsys.readouterr().out
    assert code == 1 and "  FAILED (the damaged record of chunk 00)\n" in out and "2 passed" in out, out


@pytest.mark.parametrize(("lost", "again"), [("failed", False), ("test", True), ("call", False), ("collected", True)])
def test_what_a_damaged_record_lacks_runs_again_and_what_failed_stays_failed(tmp_path, monkeypatch, capsys, lost, again) -> None:
    """pytest came to its summary: it names the failure whose line is lost, and
    a file runs again when the record does not have every test of it."""
    body = (_LOSES + "def test_x(): assert not FIRST, 'seen once'\n"
            f"def test_y(request):\n    if FIRST:\n        lose(request, b'{lost}')\n")
    _, code, out, rows = _damaged_run(tmp_path, monkeypatch, capsys, body)
    assert code == 1 and re.findall(r"^  FAILED (.+)$", out, re.M) == ["test_b_spoils.py::test_x"] and "seen once" in out, out
    assert "1 failed, 4 passed; NOT CLEAN: 0 process(es) ended early, 1 left a damaged record" in out, out
    assert _calls(tmp_path)["test_y"] == 1 + again and "unresolved" not in {row["reason"] for row in rows}


def test_a_record_that_somebody_else_added_whole_lines_to_counts_each_test_once(tmp_path) -> None:
    """A second process on the same file writes lines that look like the plugin's."""
    results, path = _runner().fast_test_results, tmp_path / "r.jsonl"
    test = b'{"test": "a.py::t", "outcomes": ["passed"], "seconds": 1.0}\n'
    found = b'{"foreign": {"after": "x", "before": "y", "length": 9, "expected": 5}}\n'
    path.write_bytes(b'{"collected": {"a.py": 2}}\n' + test + test + found)
    read = results.read_results(path)
    assert read.damage["seen"]["length"] == 9 and read.finished_tests == {"a.py": 1} and not read.finished("a.py")


def test_a_record_that_is_damaged_each_time_is_no_pass(tmp_path, monkeypatch, capsys) -> None:
    """Each time the line of a test's end is lost, so no run of the file is whole."""
    body = _LOSES + "def test_x(): pass\ndef test_y(request): lose(request, b'test')\n"
    _, code, out, _ = _damaged_run(tmp_path, monkeypatch, capsys, body)
    assert code == 1 and "POISON test_b_spoils.py (exit=0, twice alone, its record damaged" in out, out
    assert "left a damaged record" in out and "0 process(es) ended early" in out, out


def test_a_damaged_record_costs_the_other_processes_nothing(tmp_path, monkeypatch, capsys) -> None:
    runner = _runner()
    monkeypatch.setitem(_STREAM_FILES, "test_b_spoils", _DAMAGES.replace("{junk!r}", repr(b"\0\0\n")) + "def test_x(request): spoil(request)\n")
    _stream_suite(tmp_path, monkeypatch, runner, ["test_a_done", "test_b_spoils", "test_c_not_reached"])
    monkeypatch.setattr(runner.sys, "argv", ["fast_test.py", "--chunks", "3", "--durations-json", str(tmp_path / "test-durations.json")])
    code, out = runner.main(), capsys.readouterr().out
    assert code == 0 and "s: 4 passed; NOT CLEAN" in out, out
    assert set(_calls(tmp_path).values()) == {1}


def test_a_record_that_was_cut_is_noticed_as_well(tmp_path) -> None:
    results, path = _runner().fast_test_results, tmp_path / "r.jsonl"
    stream = results.ResultStream()
    stream._fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0))
    try:
        stream._line(collected={"a.py": 1})
        stream._line(start="a.py::t", limit=1.0, at=1.0)
        os.truncate(path, 5)
        stream._line(call="a.py::t", outcome="passed")
        stream._line(test="a.py::t", outcomes=["passed"], seconds=1.0)
    finally:
        os.close(stream._fd)
    read = results.read_results(path)
    assert read.damage["line"] == 1 and read.damage["seen"]["length"] == 5 and read.collected is None and read.outcomes == {"a.py": {"passed": 1}}
    assert read.damage["seen"]["after"] == "start a.py::t"


def test_the_runner_is_read_where_there_is_no_pytest(monkeypatch) -> None:
    """CI's Plan job asks this script for the test files on a bare Python."""
    _no_budget_decides(monkeypatch)
    code = ("import sys; sys.modules['pytest'] = None; sys.path.insert(0, sys.argv[1]); "
            "import fast_test; print(len(fast_test.discover_test_files()))")
    done = subprocess.run([sys.executable, "-c", code, str(REPO / "scripts")], capture_output=True, text=True)
    assert done.returncode == 0 and int(done.stdout) > 1500, done.stderr


# The recoveries' order and number, without processes: a stand-in for each.

def _stand_in(runner, idx, files, *, code=0, done=None, running=None, ran=0.0):
    """What ``run_chunk`` returns for a process that finished *done* of
    *files* (all of them unless told), each with its one test ``test_x``, and
    was in the test *running*. 124 stands for the runner's own end of it."""
    code = runner.OutOfTime() if code == 124 else code
    names = [runner.name_of(f) for f in files]
    done = names if done is None else done
    results = runner.fast_test_results.Results(collected=dict.fromkeys(names, 1))
    for name in done:
        results.finished_tests[name] += 1
        results.came_out(f"{name}::test_x", "passed")
        results.calls[f"{name}::test_x"] = "passed"
        results.last_file = name
    results.running, results.limit = running, 120.0
    return {"idx": idx, "code": code, "counts": {"passed": len(done)} if code == 0 else {}, "failed": [], "log": "",
            "files": files, "results": results, "ran": ran, "budget": 900.0}


def _fake_files(n: int) -> list[Path]:
    return [REPO / "tests" / f"test_fake_{i:02d}.py" for i in range(n)]


def test_a_process_out_of_time_keeps_what_it_finished() -> None:
    runner, files = _runner(), _fake_files(12)
    ran: list[list[str]] = []

    def chunk(idx, part, timeout):
        ran.append([runner.name_of(f) for f in part])
        if len(part) == 12:
            return _stand_in(runner, idx, part, code=124, done=ran[0][:8], running=f"{ran[0][8]}::test_x")
        return _stand_in(runner, idx, part)

    runner.run_chunk = chunk
    suite = runner.Suite(4, None, None)
    suite.carry_out([[files]])
    again = ran[1:]
    assert sorted(n for part in again for n in part) == ran[0][8:], "only what had not finished"
    assert again[-1] == [ran[0][8]], "the file it was in runs by itself, when nothing else does"
    assert suite.totals() == {"passed": 12} and not suite.failed and not suite.poison
    assert suite.recoveries[0]["reason"] == "timed out" and suite.recoveries[0]["kept"] == 8


def test_a_process_that_hangs_after_its_last_test_is_run_apart_until_the_file_is_found() -> None:
    runner, files = _runner(), _fake_files(8)
    hangs = files[5]
    runner.run_chunk = lambda idx, part, timeout: _stand_in(runner, idx, part, code=124 if hangs in part else 0)
    runner.run_pytest = lambda args, timeout: (runner.OutOfTime(), "tests/test_fake_05.py::test_x PASSED\n")
    suite = runner.Suite(4, None, None)
    suite.carry_out([[files]])
    assert len(suite.poison) == 1 and "test_fake_05.py (hang; last test line: " in suite.poison[0]
    assert suite.totals() == {"passed": 7} and set(suite.settled) == set(files)


@pytest.mark.parametrize("workers", [2, 1], ids=["side-by-side", "one-at-a-time-control"])
def test_recoveries_run_beside_each_other_and_never_over_the_bound(workers) -> None:
    """Two chunks die; the recovery of each waits for the other's to have
    started, which only two at once can do. One slot: never two."""
    import threading

    runner, files = _runner(), _fake_files(24)
    together, lock = threading.Barrier(2), threading.Lock()
    now, most, met = [0], [0], []

    def chunk(idx, part, timeout):
        with lock:
            now[0] += 1
            most[0] = max(most[0], now[0])
        try:
            if len(part) == 12:
                first = runner.name_of(part[0])
                return _stand_in(runner, idx, part, code=1, done=[], running=f"{first}::test_x", ran=121)
            if len(part) > 1:
                try:
                    together.wait(timeout=_HANGS_AFTER if workers == 2 else 0.2)
                    met.append(True)
                except threading.BrokenBarrierError:
                    met.append(False)
            return _stand_in(runner, idx, part)
        finally:
            with lock:
                now[0] -= 1

    runner.run_chunk = chunk
    suite = runner.Suite(workers, None, None)
    suite.carry_out([[files[:12]], [files[12:]]])
    assert met == [workers == 2] * 2 and most[0] == workers
    assert suite.totals() == {"passed": 24}
    assert [item["reason"] for item in suite.recoveries].count("passed only alone") == 2


def test_the_retry_of_a_slow_test_waits_until_no_chunk_runs() -> None:
    """Its one retry must not meet the load that made it slow."""
    import threading

    runner, files = _runner(), _fake_files(4)
    order: list[str] = []
    retried = threading.Event()

    def chunk(idx, part, timeout):
        if idx == 1:
            assert not retried.wait(1.0), "the retry started beside a running chunk"
            order.append("chunk 1")
        elif len(part) == 2:
            return _stand_in(runner, idx, part, code=1, done=[], running="tests/test_fake_00.py::test_x", ran=121)
        elif part == files[:1]:
            retried.set()
            order.append("retry")
        return _stand_in(runner, idx, part)

    runner.run_chunk = chunk
    suite = runner.Suite(2, None, None)
    suite.carry_out([[files[:2]], [files[2:]]])
    assert order == ["chunk 1", "retry"] and suite.totals() == {"passed": 4}


def test_crashes_that_move_from_file_to_file_end() -> None:
    """A second unexplained crash isolates every file: the queue drains."""
    runner, files = _runner(), _fake_files(12)
    ran: list[int] = []

    def chunk(idx, part, timeout):
        ran.append(len(part))
        if len(part) > 1:
            names = [runner.name_of(f) for f in part]
            return _stand_in(runner, idx, part, code=-11, done=names[:-1], running=f"{names[-1]}::test_x")
        return _stand_in(runner, idx, part)

    runner.run_chunk = chunk
    suite = runner.Suite(2, None, None)
    suite.carry_out([[files]])
    assert ran == [12, 1, 11] + [1] * 11
    assert suite.totals() == {"passed": 12} and not suite.poison


def test_a_file_with_no_result_is_never_green() -> None:
    runner, files = _runner(), _fake_files(2)
    suite = runner.Suite(1, None, None)
    suite._ended = lambda job, r: None  # whatever the reason: its result went nowhere
    runner.run_chunk = lambda idx, part, timeout: _stand_in(runner, idx, part)
    suite.carry_out([[files]])
    assert len(suite.poison) == 2 and "no result" in suite.poison[0]


# ── What a retry shows, and who is accused (2026-12-24) ──────────────────

@pytest.mark.parametrize(("name", "accused", "deaths", "totals"), [
    ("test_dies_then_file_skips", "test_dies_then_file_skips.py::test_right", 2, "1 failed, 2 passed, 1 skipped"),
    ("test_dies_then_skips", "test_dies_then_skips.py::test_right", 1, "1 failed, 3 passed"),
])
def test_a_retry_that_did_not_run_the_test_clears_nothing(tmp_path, monkeypatch, capsys, name, accused, deaths, totals) -> None:
    """Two crashes and then a skip were "passed only alone", and green."""
    runner = _runner()
    _stream_suite(tmp_path, monkeypatch, runner, ["test_a_done", name])
    code, out = runner.main(), capsys.readouterr().out
    assert code == 1 and f"  FAILED {accused}\n" in out, out
    assert (f"{totals}; NOT CLEAN: {deaths} process(es) ended early, 0 passed only when run again alone, "
            "1 unresolved\n") in out, out
    assert "an expected failure, or not run), which clears nothing" in out.partition("failure tracebacks")[2], "and why"
    records = _recoveries(tmp_path)
    assert [item["reason"] for item in records] == ["unresolved"] + ["died"] * deaths
    assert records[0]["name"] == accused and records[0]["runs"] == deaths + 1


def test_control_a_retry_that_ran_the_test_clears_both_of_its_crashes(tmp_path, monkeypatch, capsys) -> None:
    runner = _runner()
    _stream_suite(tmp_path, monkeypatch, runner, ["test_a_done", "test_dies_twice"])
    code, out = runner.main(), capsys.readouterr().out
    assert code == 0 and "3 passed; NOT CLEAN: 2 process(es) ended early, 1 passed only when run again alone\n" in out, out
    records = _recoveries(tmp_path)
    assert [item["reason"] for item in records] == ["passed only alone", "died", "died"], "every attempt is kept"
    assert records[0]["runs"] == 3 and records[2]["process"] == "test_dies_twice.py alone"


#: What the retry of a test that killed its process may come to: the test as it
#: then is, how the end is judged, the exit code, the totals beside the
#: neighbour's pass, and whether its own call passed.
_FIXTURE = "@pytest.fixture\ndef around():\n    {before}\n    yield\n    {after}\n"
_RETRIES = {
    "passed": ("def test_right(): pass", "passed only alone", 0, "2 passed"),
    "xpassed": ("@pytest.mark.xfail\ndef test_right(): pass", "passed only alone", 0, "1 passed, 1 xpassed"),
    "passed, teardown skips": (_FIXTURE.format(before="pass", after="pytest.skip('no')") + "def test_right(around): pass",
                               "passed only alone", 0, "2 passed, 1 skipped"),
    "xpassed strictly": ("@pytest.mark.xfail(strict=True)\ndef test_right(): pass", "failed again alone", 1,
                         "1 failed, 1 passed"),
    "failed": ("def test_right(): assert False", "failed again alone", 1, "1 failed, 1 passed"),
    "error in setup": (_FIXTURE.format(before="assert False", after="pass") + "def test_right(around): pass",
                       "failed again alone", 1, "1 error, 1 passed"),
    "passed, error in teardown": (_FIXTURE.format(before="pass", after="assert False") + "def test_right(around): pass",
                                  "failed again alone", 1, "1 error, 2 passed"),
    "xfailed, never called": ("@pytest.mark.xfail(run=False)\ndef test_right(): pass", "unresolved", 1, "1 failed, 1 passed"),
    "xfailed in call": ("@pytest.mark.xfail\ndef test_right(): assert False", "unresolved", 1, "1 failed, 1 passed"),
    "xfailed by name in call": ("def test_right(): pytest.xfail('known')", "unresolved", 1, "1 failed, 1 passed"),
    "xfailed in setup": (_FIXTURE.format(before="assert False", after="pass")
                         + "@pytest.mark.xfail\ndef test_right(around): pass", "unresolved", 1, "1 failed, 1 passed"),
    "skipped by mark": ("@pytest.mark.skip\ndef test_right(): pass", "unresolved", 1, "1 failed, 1 passed"),
    "skipped in setup": (_FIXTURE.format(before="pytest.skip('no')", after="pass") + "def test_right(around): pass",
                         "unresolved", 1, "1 failed, 1 passed"),
    "skipped in call": ("def test_right(): pytest.skip('no')", "unresolved", 1, "1 failed, 1 passed"),
    "deselected": ("@pytest.mark.slow\ndef test_right(): pass", "unresolved", 1, "1 deselected, 1 failed, 1 passed"),
    "another id": ("@pytest.mark.parametrize('n', [1])\ndef test_right(n): pass", "unresolved", 1, "1 failed, 2 passed"),
    "file not importable": ("import no_such_module_kz", "unresolved", 1, "1 error, 1 failed"),
}


@pytest.mark.parametrize("retry", _RETRIES)
def test_only_a_passed_call_of_the_test_itself_clears_its_crash(tmp_path, monkeypatch, capsys, retry) -> None:
    """A crash, then the same id marked ``xfail(run=False)`` beside a passing
    neighbour, was "passed only alone" and green (2026-12-24)."""
    import textwrap

    body, reason, exit_code, totals = _RETRIES[retry]
    runner = _runner()
    monkeypatch.setitem(_STREAM_FILES, "test_then", "if _ran('opened') == 1:\n    def test_right(): os._exit(139)\nelse:\n"
                        + textwrap.indent(body, "    ") + "\ndef test_neighbour(): pass\n")
    _stream_suite(tmp_path, monkeypatch, runner, ["test_then"])
    (tmp_path / "suite" / "pytest.ini").write_text("[pytest]\ntimeout_method = thread\nmarkers =\n    slow: slow\n",
                                                   encoding="utf-8")
    code, out = runner.main(), capsys.readouterr().out
    assert [(item["reason"], item["name"]) for item in _recoveries(tmp_path)] == [
        (reason, "test_then.py::test_right"), ("died", "test_then.py::test_right")], out
    assert code == exit_code and re.search(rf"TOTALS in \d+s: {re.escape(totals)}; NOT CLEAN", out), out


#: What a file's only test may come to, and whether a call of it ran and
#: passed or failed: if none did, the run says nothing about the file.
_CAME_TO = {
    "passed": ("def test_x(): pass", True), "failed": ("def test_x(): assert False", True),
    "xpassed": ("@pytest.mark.xfail\ndef test_x(): pass", True),
    "xpassed_strictly": ("@pytest.mark.xfail(strict=True)\ndef test_x(): pass", True),
    "xfailed_in_call": ("@pytest.mark.xfail\ndef test_x(): assert False", True),
    "error_in_teardown": (_FIXTURE.format(before="pass", after="assert False") + "def test_x(around): pass", True),
    "subtest_failed": ("def test_x(subtests):\n    with subtests.test('one'):\n        assert False", True),
    "xfailed_never_called": ("@pytest.mark.xfail(run=False)\ndef test_x(): pass", False),
    "xfailed_in_setup": (_FIXTURE.format(before="assert False", after="pass")
                         + "@pytest.mark.xfail\ndef test_x(around): pass", False),
    "error_in_setup": (_FIXTURE.format(before="assert False", after="pass") + "def test_x(around): pass", False),
    "skipped_by_mark": ("@pytest.mark.skip\ndef test_x(): pass", False),
    "skipped_in_call": ("def test_x(): pytest.skip('no')", False),
    "skipped_whole": ("pytest.skip('no', allow_module_level=True)", False),
    "deselected": ("@pytest.mark.slow\ndef test_x(): pass", False),
    "not_importable": ("import no_such_module_kz", False), "holds_no_test": ("WORDS = ()", False),
}


def test_a_file_ran_when_a_call_of_it_passed_or_failed(tmp_path, monkeypatch, capsys) -> None:
    """A file whose only test was an xfail that never runs was not listed."""
    import json

    runner = _runner()
    for name, (body, _) in _CAME_TO.items():
        monkeypatch.setitem(_STREAM_FILES, f"test_{name}", body + "\n")
    _stream_suite(tmp_path, monkeypatch, runner, [f"test_{name}" for name in _CAME_TO])
    (tmp_path / "suite" / "pytest.ini").write_text("[pytest]\ntimeout_method = thread\nmarkers =\n    slow: slow\n",
                                                   encoding="utf-8")
    assert runner.main() == 1
    out = capsys.readouterr().out
    assert "POISON" not in out and "NOT CLEAN" not in out, out
    nothing = sorted(f"test_{name}.py" for name, (_, ran) in _CAME_TO.items() if not ran)
    written = json.loads((tmp_path / "test-durations.json").read_text(encoding="utf-8"))["ran_nothing"]
    assert sorted(written) == nothing == sorted(re.findall(r"^  ran nothing: (\S+) \(", out, re.M))
    assert {n: written[f"test_{n}.py"] for n in ("skipped_in_call", "deselected", "xfailed_never_called")} == {
        "skipped_in_call": {"skipped": 1, "deselected": 0}, "deselected": {"skipped": 0, "deselected": 1},
        "xfailed_never_called": {"skipped": 0, "deselected": 0}}


def _after(runner, plan: list[Path], *ends) -> object:
    """A finished suite of one process over *plan*. The first of *ends* is
    what the process did, the next the second of several files, and so on;
    after them every process passes. A callable gets ``(idx, files)``."""
    left = list(ends)

    def chunk(idx, part, timeout):
        end = left.pop(0) if left and len(part) > 1 else None
        return end(idx, part) if end else _stand_in(runner, idx, part)

    runner.run_chunk = chunk
    suite = runner.Suite(1, None, None)
    suite.carry_out([[plan]])
    return suite


# ── Nothing the runner says can end it (2026-12-24) ─────────────────────

def bare_prints(source: str) -> list[int]:
    """The lines that print other than through the two that cannot fail:
    ``_safe_print``, and ``_print_tracebacks``, which writes bytes."""
    import ast

    tree = ast.parse(source)
    inside = {node for f in tree.body if isinstance(f, ast.FunctionDef) and f.name in ("_safe_print", "_print_tracebacks")
              for node in ast.walk(f)}
    return sorted(node.lineno for node in ast.walk(tree) if node not in inside and (
        (isinstance(node, ast.Name) and node.id == "print")
        or (isinstance(node, ast.Attribute) and node.attr == "stdout" and isinstance(node.value, ast.Name))))


def test_every_line_goes_through_the_safe_printer() -> None:
    source = (REPO / "scripts" / "fast_test.py").read_text(encoding="utf-8")
    assert bare_prints(source) == [], "a test's name the console cannot encode would end the run before its report"
    # Control: a line of run data printed by itself, or written, or handed on.
    for planted in ("print(f'  FAILED {t}')", "sys.stdout.write(t)", "list(map(print, tests))"):
        assert bare_prints(source + f"\n\ndef more(t, tests):\n    {planted}\n"), planted


def test_an_arabic_test_name_does_not_cost_the_report_on_a_western_console(tmp_path, monkeypatch) -> None:
    """``print`` raised before the tracebacks and both files were written."""
    import io

    runner = _runner()
    name = "test_\u0641\u0634\u0644"
    monkeypatch.setitem(_STREAM_FILES, "test_named", f"def {name}(): assert 'seen' == 'expected'\n")
    _stream_suite(tmp_path, monkeypatch, runner, ["test_named", "test_only_dies"])
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252", errors="strict", write_through=True))
    assert runner.main() == 1
    out = raw.getvalue().decode("cp1252", "replace")
    assert "  FAILED test_named.py::test_\\u0641\\u0634\\u0644" in out and "assert 'seen' == 'expected'" in out, out
    assert (tmp_path / "test-durations.json").exists() and _recoveries(tmp_path)


#: pytest escapes such an id unless the project turns that off.
_WILD_ID = "a\udce9\n::error::b\x1b[2J\x00\u2028c"
_WILD_SHOWN = r"a\udce9\n::error::b\x1b[2J\x00\u2028c"


@pytest.mark.parametrize("encoding", ["utf-8", "cp1252"])
def test_no_name_of_a_test_ends_the_report_or_starts_a_line_of_it(tmp_path, monkeypatch, encoding) -> None:
    """Half a surrogate pair in a name ended the run at the job's summary:
    ``UnicodeEncodeError``, and no recoveries file."""
    import io
    import json

    runner = _runner()
    # One test dies in its call, one in its teardown, one fails: every kind of line has such a name.
    monkeypatch.setitem(_STREAM_FILES, "test_wild", _DIES_ONCE + f"""
RUN = _ran('opened')
wild = pytest.mark.parametrize('n', [1], ids=[{_WILD_ID!a}])
@wild
def test_fails(n): assert RUN > 1, 'seen once'
@wild
def test_teardown(n, dies): pass
@wild
def test_call(n):
    if RUN == 2:
        os._exit(139)
""")
    _stream_suite(tmp_path, monkeypatch, runner, ["test_wild"])
    (tmp_path / "suite" / "pytest.ini").write_text(
        "[pytest]\ntimeout_method = thread\naddopts = -p no:cacheprovider\n"
        "disable_test_id_escaping_and_forfeit_all_rights_to_community_support = true\n", encoding="utf-8")
    summary, raw = tmp_path / "summary.md", io.BytesIO()
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding=encoding, errors="strict", write_through=True))
    assert runner.main() == 1
    out = raw.getvalue().decode(encoding).replace("\r\n", "\n")
    rows = _recoveries(tmp_path)
    ids = {f"test_{n}": f"test_wild.py::test_{n}[{_WILD_ID}]" for n in ("fails", "teardown", "call")}
    assert {(row["name"], row["reason"]) for row in rows if "after" in row} == {
        (ids["test_teardown"], "unresolved"), (ids["test_call"], "passed only alone")}, "the record has the name itself"
    for name in ("test_fails", "test_teardown"):
        assert f"\n  FAILED test_wild.py::{name}[{_WILD_SHOWN}]\n" in out
        assert f"\n_____ test_wild.py::{name}[{_WILD_SHOWN}] _____\n" in out, "among the tracebacks"
    assert not re.search(r"^::error::", out, re.M) and len(re.findall(r"^::warning ", out, re.M)) == len(rows)
    assert re.search(rf"^::warning .*{re.escape(_WILD_SHOWN.replace(chr(92) + 'n', '%0A'))}", out, re.M), "GitHub's own escape"
    told = summary.read_text(encoding="utf-8").split("\n")
    assert told[0] == "### Tests: failed" and [line[:2] for line in told if line] == ["##"] + ["- "] * len(rows)
    assert sum(_WILD_SHOWN in line for line in told) == len(rows)
    assert json.loads((tmp_path / "test-durations.json").read_text(encoding="utf-8"))["unit"].keys() == {"test_wild.py"}


def test_a_name_is_shown_on_one_line_and_an_ordinary_text_as_it_is(capsys) -> None:
    runner = _runner()
    assert runner._one_line(_WILD_ID) == _WILD_SHOWN and runner._one_line("a\r\x85\ud800\udc00") == r"a\r\x85\ud800\udc00"
    for text in ("tests/test_x.py::test_\u0641\u0634\u0644[a b]", "  | \tindented \U0001f600 100% \\n"):
        assert runner._one_line(text) == text
    runner._safe_print("\n[fast-test] FAILED a\n::error::b")
    assert capsys.readouterr().out == "\n[fast-test] FAILED a\\n::error::b\n", "a blank line before is the runner's own"
    # Control: as it is, the name can be written to no UTF-8 file, and it is three lines.
    with pytest.raises(UnicodeEncodeError):
        _WILD_ID.encode("utf-8")
    assert len(_WILD_ID.splitlines()) > 1


def test_a_named_run_of_expected_failures_ran(tmp_path, monkeypatch, capsys) -> None:
    """Exit 2 said nothing was checked, and the list of what ran nothing was
    empty: the code and the list now ask one question."""
    import json

    runner = _runner()
    monkeypatch.setitem(_CHOSEN_FILES, "test_expected", "@pytest.mark.xfail\ndef test_x(): assert False\n")
    monkeypatch.setitem(_CHOSEN_FILES, "test_never", "@pytest.mark.xfail(run=False)\ndef test_x(): assert False\n")
    assert _run_chosen(tmp_path, monkeypatch, runner, ["test_expected.py"]) == 0
    out = capsys.readouterr().out
    assert "1 xfailed" in out and "ran no tests" not in out and "RAN NOTHING" not in out
    assert json.loads((tmp_path / "test-durations.json").read_text(encoding="utf-8"))["ran_nothing"] == {}


def test_control_a_named_run_of_tests_that_are_never_called_did_not_run(tmp_path, monkeypatch, capsys) -> None:
    runner = _runner()
    monkeypatch.setitem(_CHOSEN_FILES, "test_never", "@pytest.mark.xfail(run=False)\ndef test_x(): assert False\n")
    assert _run_chosen(tmp_path, monkeypatch, runner, ["test_never.py"]) == 2
    out = capsys.readouterr().out
    assert "1 xfailed" in out and "  ran nothing: test_never.py (0 skipped, 0 deselected)\n" in out


def test_what_is_measured_of_a_file_that_ran_nothing(tmp_path, monkeypatch) -> None:
    """A file that skips costs its shard nothing, and that is what the table
    is for: 0.0, which ``ci_shards.update`` keeps as 0.1. A file pytest could
    not collect was not measured."""
    import json

    runner = _runner()
    monkeypatch.setitem(_STREAM_FILES, "test_skips", "pytest.skip('no', allow_module_level=True)\n")
    monkeypatch.setitem(_STREAM_FILES, "test_marked", "@pytest.mark.skip\ndef test_x(): pass\n")
    _stream_suite(tmp_path, monkeypatch, runner, ["test_a_done", "test_skips", "test_marked", "test_broken_import"])
    assert runner.main() == 1
    written = json.loads((tmp_path / "test-durations.json").read_text(encoding="utf-8"))
    assert set(written) == {"unit", "ran_nothing"} and sorted(written["unit"]) == ["test_a_done.py", "test_marked.py", "test_skips.py"]
    assert written["unit"]["test_skips.py"] == 0.0 and written["ran_nothing"].keys() == {
        "test_skips.py", "test_marked.py", "test_broken_import.py"}


def _reasons(suite) -> list[tuple[str, str]]:
    return [(item["reason"], item["name"]) for item in suite.recoveries]


def _two_deaths(runner, last) -> object:
    """A file that dies in ``test_one``, alone in ``test_two`` (having skipped
    the first), and then ends as *last* makes it."""
    first, second = "tests/test_fake_00.py::test_one", "tests/test_fake_00.py::test_two"
    ends = [first, second]

    def chunk(idx, part, timeout):
        if ends:
            return _stand_in(runner, idx, part, code=-11, done=[], running=ends.pop(0))
        r = _stand_in(runner, idx, part)
        last(r, r["results"], first, second)
        r["failed"] = sorted(r["results"].failed)
        return r

    runner.run_chunk = chunk
    suite = runner.Suite(1, None, None)
    suite.carry_out([[_fake_files(1)]])
    return suite


def _skips(results, *tests) -> None:
    for test in tests:
        results.came_out(test, "skipped")
        results.calls[test] = "skipped"


def test_every_death_is_answered_for_itself() -> None:
    """Of two deaths one was judged: that of the first test that failed, or
    the first of two that were skipped. The other was told nowhere."""
    first, second = "tests/test_fake_00.py::test_one", "tests/test_fake_00.py::test_two"

    def one_passes(r, results, one, two):
        _skips(results, one)
        results.came_out(two, "passed")
        results.calls[two] = "passed"

    suite = _two_deaths(_runner(), one_passes)
    assert _reasons(suite)[2:] == [("unresolved", first), ("passed only alone", second)] and suite.failed == [first]
    assert suite.totals() == {"passed": 2, "failed": 1}

    def one_fails(r, results, one, two):
        results.has_failed(one, "failed", "E   seen", "call")
        results.calls[one] = "failed"
        _skips(results, two)

    suite = _two_deaths(_runner(), one_fails)
    assert _reasons(suite)[2:] == [("failed again alone", first), ("unresolved", second)]
    assert sorted(suite.failed) == [first, second] and suite.totals() == {"passed": 1, "failed": 2}

    suite = _two_deaths(_runner(), lambda r, results, one, two: _skips(results, one, two))
    assert _reasons(suite)[2:] == [("unresolved", first), ("unresolved", second)]
    assert sorted(suite.failed) == [first, second] and suite.totals() == {"passed": 1, "failed": 2}


def test_a_death_seen_to_pass_before_the_next_one_is_answered() -> None:
    """The second process passed ``test_x`` and died in another test, twice:
    the first death is answered, the second is not."""
    runner, files = _runner(), _fake_files(1)
    name = runner.name_of(files[0])
    ends = [{"done": [], "running": f"{name}::test_x"}] + [{"running": f"{name}::test_y"}] * 2
    runner.run_chunk = lambda idx, part, timeout: _stand_in(runner, idx, part, code=-11, **ends.pop(0))
    suite = runner.Suite(1, None, None)
    suite.carry_out([[files]])
    assert not ends and len(suite.poison) == 1
    assert sorted(_reasons(suite)) == [("died", f"{name}::test_x"), ("died", f"{name}::test_y"),
                                       ("failed again alone", f"{name}::test_y"), ("passed only alone", f"{name}::test_x")]


def test_when_nothing_says_which_file_it_was_each_is_run_alone_and_none_accused() -> None:
    runner, files = _runner(), _fake_files(3)
    names = [runner.name_of(f) for f in files]
    skips = runner.name_of(files[1])

    def chunk(idx, part, timeout):
        if len(part) == 3:
            return _stand_in(runner, idx, part, code=-11, done=[])
        r = _stand_in(runner, idx, part)
        if names[1] == runner.name_of(part[0]):
            r["results"].outcomes[skips] = runner.collections.Counter(skipped=1)
            r["results"].calls.clear()
            r["counts"] = {"skipped": 1}
        return r

    runner.run_chunk = chunk
    suite = runner.Suite(2, None, None)
    suite.carry_out([[files]])
    death, = suite.recoveries
    assert (death["reason"], death["cause"], death["file"]) == ("died", None, None)
    assert death["alone"] == {names[0]: "passed", names[1]: "ran nothing", names[2]: "passed"}
    assert "what ended it is not known" in runner.recovery_line(death)
    assert runner.recovered_in_short(suite.recoveries).endswith("0 passed only when run again alone, 1 of unknown cause")
    assert not suite.failed, "a file that always skips is no failure beside files that passed"


@pytest.mark.parametrize(("code", "reason"), [(124, "timed out"), (-11, "died")])
def test_a_file_that_had_not_started_is_settled_by_a_clean_process(code, reason) -> None:
    """The process ended between a file that passed and one that skips by
    itself: a skip is a skip, and no test had been under way."""
    runner, files = _runner(), _fake_files(2)
    names = [runner.name_of(f) for f in files]

    def chunk(idx, part, timeout):
        if len(part) == 2:
            return _stand_in(runner, idx, part, code=code, done=names[:1])
        r = _stand_in(runner, idx, part)
        if part == files[1:]:
            r["results"].outcomes[names[1]] = runner.collections.Counter(skipped=1)
            r["results"].calls.clear()
            r["counts"] = {"skipped": 1}
        return r

    runner.run_chunk = chunk
    suite = runner.Suite(2, None, None)
    suite.carry_out([[files]])
    death, = suite.recoveries
    assert (death["reason"], death["cause"]) == (reason, None) and names[1] in death["run_again"]
    assert "what ended it is not known" in runner.recovery_line(death)
    assert not suite.failed and not suite.poison and suite.totals() == {"passed": 1, "skipped": 1}


@pytest.mark.parametrize(("again", "code"), [("pytest.skip('no', allow_module_level=True)", 0), ("def test_x(): pass", 0),
                                             ("def test_x(): assert False", 1), ("os._exit(139)", 1)])
def test_a_death_at_collection_is_settled_by_a_clean_process(tmp_path, monkeypatch, capsys, again, code) -> None:
    runner = _runner()
    monkeypatch.setitem(_STREAM_FILES, "test_b_collects", f"if _ran('opened') == 1:\n    os._exit(139)\n{again}\n")
    _stream_suite(tmp_path, monkeypatch, runner, ["test_a_done", "test_b_collects"])
    ended, out = runner.main(), capsys.readouterr().out
    death = next(d for d in _recoveries(tmp_path) if d["process"] == "chunk 00")
    assert ended == code and (death["test"], death["file"]) == (None, "test_b_collects.py"), out
    assert death["cause"] == ("test_b_collects.py" if "_exit" in again else None)
    assert "unresolved" not in out and "test_b_collects.py was being collected" in runner.recovery_line(death), out


def test_what_the_record_says_ran_again_was_not_kept() -> None:
    """A second crash runs what had finished once more: "1 finished files
    kept; 2 of 2 files run again"."""
    runner, files = _runner(), _fake_files(5)
    names = [runner.name_of(f) for f in files]
    suite = _after(runner, files,
                   lambda idx, part: _stand_in(runner, idx, part, code=-11, done=names[:1], running=f"{names[1]}::test_x"),
                   lambda idx, part: _stand_in(runner, idx, part, code=-11, done=names[2:4], running=f"{names[4]}::test_x"))
    deaths = [d for d in suite.recoveries if "exit_code" in d]
    assert len(deaths) == 2 and all(d["kept"] + len(d["run_again"]) == d["files"] for d in deaths), deaths
    assert len(deaths[1]["run_again"]) == 3 and "finished files kept" not in runner.recovery_line(deaths[1])


def test_a_file_that_died_alone_once_and_then_passed_is_not_the_cause() -> None:
    runner, files = _runner(), _fake_files(2)
    last = runner.name_of(files[1])
    ends = [-11]

    def chunk(idx, part, timeout):
        return _stand_in(runner, idx, part, code=-11 if len(part) == 2 or (part == files[1:] and ends and ends.pop()) else 0)

    runner.run_chunk = chunk
    suite = runner.Suite(1, None, None)
    suite.carry_out([[files]])
    first, alone = suite.recoveries
    assert (first["cause"], first["alone"]) == (None, {last: "passed"}) and not ends
    assert "died alone too" not in runner.recovery_line(first) and alone["process"] == f"{last} alone"
    assert (alone["cause"], alone["alone"]) == (None, {last: "passed"}), "the lone end too says how it came out next"
    assert not suite.failed and not suite.poison


def test_a_second_crash_tells_how_every_file_came_out_alone() -> None:
    """Only the file the second process died in was told; the others ran
    alone too, and nobody could see how."""
    runner, files = _runner(), _fake_files(4)
    names = [runner.name_of(f) for f in files]
    suite = _after(runner, files,
                   lambda idx, part: _stand_in(runner, idx, part, code=-11, done=[], running=f"{names[0]}::test_x"),
                   lambda idx, part: _stand_in(runner, idx, part, code=-11, done=[], running=f"{names[2]}::test_x"))
    first, second = [d for d in suite.recoveries if d["reason"] == "died"]
    assert (first["cause"], second["cause"]) == (names[0], names[2])
    assert first["alone"] == {} and second["alone"] == {names[1]: "passed", names[3]: "passed"}


@pytest.mark.parametrize("count", [3, 2])
def test_a_crash_after_every_file_finished_accuses_none(count) -> None:
    """The last file to finish was called unreliable: of three files the
    third, of the same two the second."""
    runner, files = _runner(), _fake_files(count)
    suite = _after(runner, files, lambda idx, part: _stand_in(runner, idx, part, code=-11))
    death, = suite.recoveries
    last = runner.name_of(files[-1])
    assert (death["cause"], death["file"], death["last_file"], death["alone"]) == (None, None, last, {last: "passed"})
    assert sorted(death["run_again"]) == [runner.name_of(f) for f in files], "all of them, the last one first"
    assert death["name"] == "chunk 00" and "file=" not in runner._annotation(death)
    assert not suite.failed and suite.totals() == {"passed": count}


def test_control_a_file_that_dies_by_itself_is_the_cause() -> None:
    runner, files = _runner(), _fake_files(2)
    last = runner.name_of(files[1])
    runner.run_chunk = lambda idx, part, timeout: _stand_in(runner, idx, part, code=-11 if files[1] in part else 0)
    suite = runner.Suite(1, None, None)
    suite.carry_out([[files]])
    death = suite.recoveries[0]
    assert (death["cause"], death["alone"]) == (last, {last: "died"}) and "then died alone too" in runner.recovery_line(death)
    assert len(suite.poison) == 1 and [reason for reason, _ in _reasons(suite)] == ["died", "died", "failed again alone"]


def test_the_cause_of_a_death_stays_the_test_it_came_in() -> None:
    """The files that had finished run once more, and die in a test of one of
    them. Another then died by itself, and took the place of the cause."""
    runner, files = _runner(), _fake_files(3)
    a, b, c = (runner.name_of(f) for f in files)

    def chunk(idx, part, timeout):
        if len(part) == 3:
            return _stand_in(runner, idx, part, code=-11, done=[b, c], running=f"{a}::test_x")
        if len(part) == 2:
            return _stand_in(runner, idx, part, code=-11, done=[], running=f"{b}::test_x")
        return _stand_in(runner, idx, part, code=-11 if part == files[2:] else 0)

    runner.run_chunk = chunk
    suite = runner.Suite(1, None, None)
    suite.carry_out([[files]])
    first, second = [d for d in suite.recoveries if d.get("test") and "exit_code" in d]
    assert (first["cause"], second["cause"]) == (a, b) and second["alone"] == {c: "died"}
    assert len(suite.poison) == 1 and "test_fake_02.py" in suite.poison[0]


@pytest.mark.parametrize("last_first", [False, True])
def test_a_file_is_known_by_its_whole_path(last_first) -> None:
    runner = _runner()
    short, long = REPO / "tests" / "test_x.py", REPO / "kazma-core" / "tests" / "test_x.py"
    files = [short, long] if last_first else [long, short]
    suite = runner.Suite(1, None, None)
    for file in files:
        name = runner.name_of(file)
        r = _stand_in(runner, 0, files, code=-11, done=[], running=f"{name}::test_x")
        assert suite._describe(r)["file"] == name
    # A name that is only the end of one is that file; of two, nobody's.
    assert runner._file_named("tests/test_x.py", [long]) == long
    assert runner._file_named("test_x.py", files) is None and runner._file_named("st_x.py", [long]) is None


def test_a_crash_between_collection_and_the_first_test_is_in_no_file(tmp_path) -> None:
    results = _runner().fast_test_results
    path = tmp_path / "results.jsonl"
    path.write_text('{"collecting": "a.py"}\n', encoding="ascii")
    assert results.read_results(path).busy_with() == "a.py"
    path.write_text('{"collecting": "a.py"}\n{"gathered": 3}\n', encoding="ascii")
    assert results.read_results(path).busy_with() is None


def test_what_github_is_told_cannot_end_or_split_the_command() -> None:
    line = _runner()._annotation({"name": "a.py::t[50%\n::error::x]", "file": "a,b:c.py", "test": None, "runs": 2,
                                  "reason": "passed only alone", "after": "died", "process": "chunk 00"})
    assert "\n" not in line and "50%25%0A::error" in line
    assert line.startswith("::warning file=a%2Cb%3Ac.py,title=")


# ── Tests chosen by name (2026-12-23) ────────────────────────────────────
# The handoff runs 827 source-reading tests out of 6,695 in 509 files: whole,
# those files cost 6,900 s. ``--files-from`` takes pytest ids beside files.

_CHOSEN_FILES = {
    "test_many": """
@pytest.fixture(scope="module", autouse=True)
def module(): _ran("many_module")
def test_a(): _ran("a")
def test_ab(): _ran("ab")
@pytest.mark.parametrize("case", ["one two", "::", "x"])
def test_cases(case): _ran("case_" + {"one two": "1", "::": "2", "x": "3"}[case])
@pytest.mark.slow
def test_marked_slow(): _ran("marked_slow")
class TestGroup:
    def test_in(self): _ran("in")
    def test_other(self): _ran("other")
class TestChild(TestGroup):
    pass
""",
    "test_whole": "def test_w1(): _ran('w1')\ndef test_w2(): _ran('w2')\n",
    "test_skipped_whole": "pytest.importorskip('no_such_module_kz')\ndef test_s(): pass\n",
    "test_broken": "import no_such_module_kz\ndef test_x(): pass\n",
    "test_slow_part": ("def test_unchosen(): _ran('unchosen')\ndef test_first(): _ran('first')\n"
                       + _HANGS_ONCE),
    "test_crash_part": "def test_unchosen(): _ran('unchosen2')\ndef test_dies():\n    _ran('dies')\n    os._exit(139)\n",
}


def _run_chosen(tmp_path: Path, monkeypatch, runner, lines: list[str], *options: str) -> int:
    """``main`` over *lines* as ``--files-from`` reads them, real processes."""
    _piece_suite(tmp_path, monkeypatch, runner, list(_CHOSEN_FILES))
    suite = tmp_path / "suite"
    (suite / "pytest.ini").write_text("[pytest]\ntimeout_method = thread\nmarkers =\n    slow: slow\n",
                                      encoding="utf-8")
    for name, body in _CHOSEN_FILES.items():
        (suite / f"{name}.py").write_text(_STREAM_HEAD + body, encoding="utf-8")
    listing = tmp_path / "chosen.txt"
    listing.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    monkeypatch.setattr(runner.sys, "argv", ["fast_test.py", "--files-from", str(listing), "--chunks", "1",
                                             "--durations-json", str(tmp_path / "test-durations.json"), *options])
    return runner.main()


def test_only_the_chosen_tests_of_a_file_run_and_in_one_process(tmp_path, monkeypatch, capsys) -> None:
    import json

    runner = _runner()
    lines = ["test_many.py::test_a", "test_whole.py::test_w1", "test_many.py::test_cases[one two]",
             "test_many.py::test_cases[::]", "test_many.py::TestChild::test_in", "test_many.py::TestGroup",
             "test_whole.py", "test_many.py::test_a", "", "test_skipped_whole.py::test_s"]
    assert _run_chosen(tmp_path, monkeypatch, runner, lines) == 0
    out = capsys.readouterr().out
    assert "3 test files (2 of them only the 6 tests chosen)" in out
    assert "TOTALS" in out and ": 8 passed, 1 skipped\n" in out, out
    # test_ab is not test_a; the file named whole ran whole; one module fixture.
    assert _times(tmp_path) == {"many_module": 1, "a": 1, "case_1": 1, "case_2": 1, "in": 2, "other": 1,
                                "w1": 1, "w2": 1}
    # Part of a file is not what the file takes.
    measured = json.loads((tmp_path / "test-durations.json").read_text(encoding="utf-8"))["unit"]
    assert set(measured) == {"test_whole.py"}


def test_a_chosen_test_that_does_not_exist_fails_by_name_and_costs_no_other(tmp_path, monkeypatch, capsys) -> None:
    runner = _runner()
    gone = ["test_many.py::test_renamed", "test_many.py::TestGroup::test_gone", "test_whole.py::test_cases[x]"]
    assert _run_chosen(tmp_path, monkeypatch, runner, ["test_many.py::test_a", *gone]) == 1
    out = capsys.readouterr().out
    assert re.findall(r"^  FAILED (.*)$", out, re.M) == sorted(gone)
    assert "3 error, 1 passed\n" in out and "pytest collects no such test" in out and "POISON" not in out
    assert _times(tmp_path)["a"] == 1
    # Control: given the ids themselves, pytest runs none of the others.
    _no_budget_decides(monkeypatch)
    code, log = runner.run_pytest(["test_many.py::test_a", gone[0]], None)
    assert code == 4 and "no tests ran" in log and _times(tmp_path)["a"] == 1


def test_when_nothing_chosen_exists_the_run_fails(tmp_path, monkeypatch, capsys) -> None:
    """pytest ends with 5, no tests collected, which is a pass for a file."""
    assert _run_chosen(tmp_path, monkeypatch, _runner(), ["test_many.py::test_gone"]) == 1
    assert "  FAILED test_many.py::test_gone\n" in capsys.readouterr().out


@pytest.mark.parametrize(("line", "skipped", "deselected"), [
    ("test_skipped_whole.py", 1, 0), ("test_many.py::test_marked_slow", 0, 1), ("test_no_tests.py", 0, 0)])
def test_a_named_run_that_passed_nothing_is_not_green(tmp_path, monkeypatch, capsys, line, skipped, deselected) -> None:
    """One skipped or deselected test was "some test", and the run passed."""
    import json

    runner = _runner()
    monkeypatch.setitem(_CHOSEN_FILES, "test_no_tests", "WORDS = ('nothing', 'here')\n")
    code, out = _run_chosen(tmp_path, monkeypatch, runner, [line]), capsys.readouterr().out
    file = line.partition("::")[0]
    assert code == 2 and "suite ran no tests (passed=0 < MIN_EXPECTED=1): no test passed or failed, so nothing was checked" in out, out
    assert f"\n  ran nothing: {file} ({skipped} skipped, {deselected} deselected)\n" in out.partition("suite ran no tests")[2]
    written = json.loads((tmp_path / "test-durations.json").read_text(encoding="utf-8"))
    assert written["ran_nothing"] == {file: {"skipped": skipped, "deselected": deselected}}


def test_a_file_that_ran_nothing_is_named_beside_files_that_passed(tmp_path, monkeypatch, capsys) -> None:
    import json

    runner = _runner()
    lines = ["test_whole.py", "test_skipped_whole.py", "test_many.py::test_marked_slow"]
    asked = _run_chosen(tmp_path, monkeypatch, runner, lines)
    out = capsys.readouterr().out
    assert asked == 0 and "[fast-test] RAN NOTHING: 2 of 3 file(s)" in out and "::warning" not in out, out
    nothing = {"test_many.py": {"skipped": 0, "deselected": 1}, "test_skipped_whole.py": {"skipped": 1, "deselected": 0}}
    written = json.loads((tmp_path / "test-durations.json").read_text(encoding="utf-8"))
    assert written["ran_nothing"] == nothing and "test_whole.py" in written["unit"]
    assert not (tmp_path / "test-recoveries.json").exists(), "nothing ran again"
    # On GitHub one warning names them all: ten is the most it shows of a step.
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    runner.report_ran_nothing(nothing, 3, named=True)
    assert ("::warning title=Test files that ran nothing::2 of 3 file(s) are not checked by this run: test_many.py "
            "(0 skipped, 1 deselected), test_skipped_whole.py (1 skipped, 0 deselected)\n") in capsys.readouterr().out
    # A whole run has the same files every time: named, and no warning.
    runner.report_ran_nothing(nothing, 3, named=False)
    assert "ran nothing: test_many.py" in (whole := capsys.readouterr().out) and "::warning" not in whole
    runner.report_ran_nothing({}, 3, named=True)
    assert capsys.readouterr().out == ""


def test_a_file_nobody_could_run_is_poison_and_not_empty() -> None:
    runner, files = _runner(), _fake_files(2)
    suite = runner.Suite(1, None, None)
    suite.settled = {files[0]: runner.collections.Counter(skipped=2, deselected=1)}
    suite._poisoned(files[1], "hang", None, "")
    assert suite.ran_nothing() == {runner.name_of(files[0]): {"skipped": 2, "deselected": 1}}


def test_a_file_that_ran_once_and_then_skipped_did_not_run_nothing(tmp_path, monkeypatch) -> None:
    """Its call failed in the process that died; the retry skipped it."""
    import json

    runner = _runner()
    monkeypatch.setitem(_STREAM_FILES, "test_ran_once", _TWO_RUNS + (
        "@pytest.fixture\ndef dies():\n    yield\n    os._exit(137)\n@pytest.mark.skipif(not FIRST, reason='x')\n"
        "def test_two(dies): assert False\n"))
    _stream_suite(tmp_path, monkeypatch, runner, ["test_ran_once"])
    assert runner.main() == 1
    assert json.loads((tmp_path / "test-durations.json").read_text(encoding="utf-8"))["ran_nothing"] == {}


def test_a_run_that_is_ended_leaves_no_earlier_runs_answer(tmp_path, monkeypatch) -> None:
    """The caller reads these files: an old one would speak for this run."""
    runner = _runner()
    _stream_suite(tmp_path, monkeypatch, runner, ["test_a_done"])
    for name in ("test-durations.json", "test-recoveries.json"):
        (tmp_path / name).write_text("{}", encoding="utf-8")

    def ended(self, plan):
        raise KeyboardInterrupt

    monkeypatch.setattr(runner.Suite, "carry_out", ended)
    with pytest.raises(KeyboardInterrupt):
        runner.main()
    assert not (tmp_path / "test-durations.json").exists() and not (tmp_path / "test-recoveries.json").exists()


def test_a_broken_file_and_a_slow_mark_are_told_as_what_they_are(tmp_path, monkeypatch, capsys) -> None:
    runner = _runner()
    lines = ["test_broken.py::test_x", "test_many.py::test_marked_slow", "test_many.py::test_a"]
    assert _run_chosen(tmp_path, monkeypatch, runner, lines) == 1
    out = capsys.readouterr().out
    assert re.findall(r"^  FAILED (.*)$", out, re.M) == ["test_broken.py"]
    assert "1 deselected, 1 error, 1 passed\n" in out and "marked_slow" not in _times(tmp_path)


def test_chosen_tests_are_recovered_as_chosen(tmp_path, monkeypatch, capsys) -> None:
    """A slow one and a crashing one: neither run again brings in the tests
    of its file that nobody chose."""
    runner = _runner()
    lines = ["test_whole.py::test_w1", "test_slow_part.py::test_first", "test_slow_part.py::test_slow",
             "test_crash_part.py::test_dies"]
    assert _run_chosen(tmp_path, monkeypatch, runner, lines) == 1
    out = capsys.readouterr().out
    assert "POISON test_crash_part.py (exit=139, twice alone; last test line: test_crash_part.py::test_dies)" in out
    assert "test_slow_part.py::test_slow passed only when run again alone" in out
    assert _calls(tmp_path) == {"test_w1": 1, "test_first": 2, "test_slow": 2, "test_dies": 3}


def test_chosen_tests_without_a_record_of_what_ran_are_no_pass(monkeypatch) -> None:
    runner, files = _runner(), _fake_files(1)
    r = {"code": 0, "counts": {"passed": 1}, "files": files, "results": None}
    assert not runner.needs_recovery(r)  # a whole file: pytest's own tally says it ran
    monkeypatch.setattr(runner, "CHOSEN", {files[0]: ["tests/test_fake_00.py::test_x"]})
    assert runner.needs_recovery(r) and runner.needs_recovery({**r, "code": 5, "counts": {}})


def test_thousands_of_chosen_tests_fit_the_command_line(tmp_path, monkeypatch, capsys) -> None:
    """Windows stops at 32,767 characters: the ids never reach it."""
    runner = _runner()
    count, long = 1500, "x" * 60
    _CHOSEN = [f"test_long.py::test_{long}_{n}" for n in range(0, count, 2)]
    _piece_suite(tmp_path, monkeypatch, runner, ["test_long"])
    (tmp_path / "suite" / "test_long.py").write_text(
        "".join(f"def test_{long}_{n}(): pass\n" for n in range(count)), encoding="utf-8")
    listing = tmp_path / "chosen.txt"
    listing.write_text("\n".join(_CHOSEN), encoding="utf-8")
    lengths = []
    start = runner._start
    monkeypatch.setattr(runner, "_start", lambda cmd, env: lengths.append(
        len(subprocess.list2cmdline(cmd))) or start(cmd, env))
    monkeypatch.setattr(runner.sys, "argv", ["fast_test.py", "--files-from", str(listing)])
    assert runner.main() == 0
    assert "TOTALS" in (out := capsys.readouterr().out) and f": {count // 2} passed\n" in out
    assert len(lengths) == 1 and lengths[0] < 24_000 < sum(map(len, _CHOSEN))


@pytest.mark.parametrize("line", ["test_whole.py::", "test_whole.py::TestA::", "test_whole.py::::test_a",
                                  "test_gone.py::test_a"])
def test_a_line_that_is_no_test_is_refused(tmp_path, monkeypatch, line) -> None:
    with pytest.raises(SystemExit, match="not a test's id|no such test file"):
        _run_chosen(tmp_path, monkeypatch, _runner(), ["test_many.py", line])
    assert _times(tmp_path) == {}, "nothing ran"


def test_a_chosen_part_is_budgeted_whole_and_balanced_by_its_share(tmp_path, monkeypatch) -> None:
    runner = _runner()
    monkeypatch.setattr(runner, "REPO", tmp_path)
    files = [tmp_path / f"test_{n}.py" for n in "abc"]
    for file in files:
        file.write_text("".join(f"def test_{i}(): pass\n" for i in range(10)), encoding="utf-8")
    monkeypatch.setattr(runner, "measured_seconds", lambda: {"test_a.py": 600.0, "test_b.py": 100.0,
                                                              "test_c.py": 90.0})
    whole = runner.chunk_timeout_for(files[:1], None)
    assert runner.chunk_by_duration(files, 2) == [[files[0]], [files[1], files[2]]]
    monkeypatch.setattr(runner, "CHOSEN", {files[0]: ["test_a.py::test_1"]})
    # Which of its ten tests takes the 600 s nobody knows: the budget allows all of them.
    assert runner.chunk_timeout_for(files[:1], None) == whole == 1800
    assert runner.chunk_by_duration(files, 2) == [[files[1]], [files[0], files[2]]]


# ── The durations table is never stale in silence (2026-12-23) ───────────
# It is what the shards, the processes and their budgets are balanced by. On
# 2026-12-23 it lacked 283 of 2,557 unit files (11%), test_document_failure_matrix
# (406 s) among them; each goes to a shard by its name's hash.

#: The share of the unit files that may be unmeasured: the suite grew by 4 to
#: 11% a week in December 2026, and the table is refreshed weekly.
_MOST_UNMEASURED = 0.10


def table_problems(unit: list[str], e2e: list[str], table: dict) -> list[str]:
    problems = []
    new = sorted(set(unit) - set(table["unit"]))
    if len(new) > _MOST_UNMEASURED * len(unit):
        problems.append(f"{len(new)} of {len(unit)} unit test files are not in scripts/ci_test_durations.json (at most "
                        f"{_MOST_UNMEASURED:.0%} may be missing). Run: python scripts/refresh_repository.py --durations")
    gone = sorted((set(table["unit"]) - set(unit)) | (set(table["e2e"]) - set(e2e)))
    if gone:
        problems.append(f"scripts/ci_test_durations.json names files that no longer exist: {', '.join(gone[:5])}"
                        f"{' ...' if len(gone) > 5 else ''}. Run: python scripts/refresh_repository.py --drop-gone-durations")
    return problems


def test_the_durations_table_knows_the_suite() -> None:
    import json

    ci_shards = _runner().ci_shards
    table = json.loads(ci_shards.TABLE.read_text(encoding="utf-8"))
    assert table_problems(ci_shards.unit_files(), ci_shards.e2e_files(), table) == []


def test_control_a_stale_table_is_found_and_the_command_named() -> None:
    unit = [f"tests/test_{i}.py" for i in range(100)]
    full = {"unit": dict.fromkeys(unit, 1.0), "e2e": {}}
    assert table_problems(unit, [], full) == []
    ten = {"unit": dict.fromkeys(unit[10:], 1.0), "e2e": {}}
    assert table_problems(unit, [], ten) == []
    # The share the table lacked on 2026-12-23.
    stale, = table_problems(unit, [], {"unit": dict.fromkeys(unit[11:], 1.0), "e2e": {}})
    assert "11 of 100" in stale and "python scripts/refresh_repository.py --durations" in stale
    for kind in ("unit", "e2e"):
        gone, = table_problems(unit, [], {**full, kind: {**full[kind], "tests/test_gone.py": 1.0}})
        assert "tests/test_gone.py" in gone and "--drop-gone-durations" in gone
