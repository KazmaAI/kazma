#!/usr/bin/env python
"""Fast, crash-tolerant full-suite test runner.

Why this exists (2026-08-15):
  - The monolithic serial run takes ~20 minutes and intermittently segfaults
    (a native library), killing the whole run with no results.
  - pytest-xdist parallelizes, but worker segfaults under ``--dist loadfile``
    silently drop that worker's remaining files (observed: 48 worker crashes
    losing ~half the suite) and can crash the scheduler itself.

Strategy: chunk the test FILES into N independent serial pytest processes
(balanced round-robin). Each test's outcome is on disk the moment it ends
(``scripts/fast_test_results.py``), so a process that dies keeps what it
finished: only the files it had not finished run again, the one it died in
alone, and a file that still crashes is reported as POISON (needs a native
fix; quarantine it like tests/test_sqlite_search_backend.py). Whatever had to
run again is named at the end of the run (:func:`report_recoveries`), green or
not. A chunk runs its files as consecutive
pytest processes of at most ``--files-per-process`` files, one after
another: a long-lived test process only grows (2026-11-23, CI's runner ran
out of memory), and each one that ends gives its memory back.

Usage:
    python scripts/fast_test.py                 # default: cpu-count chunks, at most 8
    python scripts/fast_test.py --chunks 8      # explicit chunk count
    python scripts/fast_test.py --chunk-timeout 900   # seconds per pytest process
    python scripts/fast_test.py --files-per-process 60   # 0: one process per chunk
    python scripts/fast_test.py --foreground    # normal priority (default: lowered)
    python scripts/fast_test.py --cores 8       # use at most 8 CPU cores (0: all)
    python scripts/fast_test.py --shard 2/12    # CI: one of twelve shards (scripts/ci_shards.py)
    python scripts/fast_test.py --files-from F  # only what F names, one a line: a test file, or
                                                # one test of it (tests/test_a.py::TestB::test_c)

A schedule of quiet hours can be kept in the MAIN checkout's
``.kazma/fast_test.json`` (git ignores ``.kazma/``), so it applies to that
machine only, and to every worktree of the checkout and every
``scripts/prepush.py`` run alike; see :func:`scheduled_cores` and
:func:`machine_schedule_path`.

Output: per-chunk summaries, aggregated totals, all FAILED test ids, a POISON
list, and what was recovered -- also as ``test-recoveries.json`` beside the
durations file, and on GitHub as annotations and in the job's summary. A file
of which no test passed or failed is named too (:func:`report_ran_nothing`).
Exit code: 0 only if zero failures and zero poison files, and something passed.
"""
from __future__ import annotations

import argparse
import collections
import concurrent.futures
import contextlib
import functools
import json
import os
import re
import shutil
import subprocess
import sys
import time
import tempfile
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import psutil

REPO = Path(__file__).resolve().parent.parent
if str(Path(__file__).resolve().parent) not in sys.path:  # beside this file, whatever the working folder
    sys.path.append(str(Path(__file__).resolve().parent))

import wt_pytest  # noqa: E402
import ci_shards  # noqa: E402 - found by the line above
import fast_test_results  # noqa: E402

# Directories that contain test files — sourced from pyproject testpaths so
# the runner can never drift from what bare `pytest` collects.
def _test_dirs_from_pyproject() -> list[str]:
    try:
        import tomllib

        data = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
        tp = data.get("tool", {}).get("pytest", {}).get("ini_options", {}).get("testpaths")
        if tp:
            return [str(p) for p in tp]
    except Exception:
        pass
    return ["tests"]


TEST_DIRS = _test_dirs_from_pyproject()

_FAILED_RE = re.compile(r"^(FAILED|ERROR)\s+(\S+::\S+)", re.M)

# Windows segfault exit code (0xC0000005) and POSIX SIGSEGV. The NTSTATUS
# arrives signed (-1073741819) via some capture paths and unsigned
# (3221225477 = 0xC0000005) via others — BOTH must classify as a crash, or a
# natively-crashed chunk is treated as finished and its files are never
# rerun (observed 2026-08-26: chunk 01 lost 114 files silently).
_CRASH_CODES = {139, -1073741819, 3221225477}


def name_of(file: Path) -> str:
    """A test file as the durations table, pytest and git name it."""
    return file.relative_to(REPO).as_posix()


@functools.lru_cache(maxsize=1)
def measured_seconds() -> dict[str, float]:
    """What each unit test file took on CI (``scripts/ci_test_durations.json``)."""
    return ci_shards.load_table("unit")


def discover_test_files() -> list[Path]:
    files: list[Path] = []
    for d in TEST_DIRS:
        base = REPO / d
        if not base.is_dir():
            continue
        files.extend(sorted(base.rglob("test_*.py")))
        files.extend(sorted(base.rglob("*_test.py")))
    # Playwright e2e is a separate CI job (polls /health/live). Do not boot
    # uvicorn inside the chunked suite.
    return sorted(
        set(f for f in files if f.is_file() and "e2e" not in f.parts)
    )


def chunk_files(files: list[Path], chunks: int) -> list[list[Path]]:
    """Round-robin so heavy/light files spread evenly (files sorted -> mixed)."""
    out: list[list[Path]] = [[] for _ in range(chunks)]
    for i, f in enumerate(files):
        out[i % chunks].append(f)
    return [c for c in out if c]


def chunk_by_duration(files: list[Path], chunks: int) -> list[list[Path]]:
    """Chunks of about the same measured length (``scripts/ci_shards.py``'s
    table; a file it does not know counts as the median one), each in the
    files' own order. A shard has too few files for the round robin to even
    out: one file of several minutes decided how long the shard took."""
    table = measured_seconds()
    known = sorted(table.values())
    median = known[len(known) // 2] if known else 1.0
    names = {name_of(f): f for f in files}
    bins = ci_shards.balance({n: likely_seconds(f, median) for n, f in names.items()}, max(1, chunks))
    out: list[list[Path]] = [[] for _ in range(max(1, chunks))]
    for name, f in names.items():
        out[bins[name]].append(f)
    return [c for c in out if c]


#: The tests to run of each file that does not run whole, by their pytest ids
#: (``main`` sets it from ``--files-from``). A file stays the unit of work: its
#: chosen tests run in one process, its module fixtures once, and it is
#: recovered, isolated and settled as any file is, with the same tests.
CHOSEN: dict[Path, list[str]] = {}


def named_in(path: Path) -> tuple[list[Path], dict[Path, list[str]]]:
    """What *path* names, one a line: the test files, in order, and of those
    that do not run whole the chosen tests. A line is a repository path, or
    one with ``::`` and a function, a class, a class's method or one case of
    either (``::test_x[case]``). A file named whole runs whole, whatever else
    names a part of it."""
    path = ci_shards.contained(path)
    chosen: dict[Path, list[str]] = {}
    whole: set[Path] = set()
    malformed = []
    for line in dict.fromkeys(line.strip() for line in path.read_text(encoding="utf-8").splitlines()):
        if not line:
            continue
        name, separator, test = line.partition("::")
        file = REPO / name
        ids = chosen.setdefault(file, [])
        if not separator:
            whole.add(file)
        elif all(test.split("[", 1)[0].split("::")):
            ids.append(f"{name_of(file)}::{test}")
        else:
            malformed.append(line)
    if malformed:
        raise SystemExit(f"[fast-test] not a test's id: {', '.join(malformed)}")
    missing = [str(f) for f in chosen if not f.is_file()]
    if missing:
        raise SystemExit(f"[fast-test] no such test file: {', '.join(missing)}")
    return list(chosen), {f: ids for f, ids in chosen.items() if f not in whole}


_TEST_FUNCTION_RE = re.compile(r"^[ \t]*(?:async[ \t]+)?def test_", re.M)


def likely_seconds(file: Path, unmeasured: float) -> float:
    """What *file* is likely to take, to balance the chunks by. The table is
    per file, so chosen tests count as their share of its test functions; a
    budget must not guess and takes the whole file (``chunk_timeout_for``)."""
    seconds = measured_seconds().get(name_of(file), unmeasured)
    if file not in CHOSEN:
        return seconds
    functions = len(_TEST_FUNCTION_RE.findall(file.read_text(encoding="utf-8", errors="replace")))
    return seconds * min(1.0, len(CHOSEN[file]) / max(1, functions))


#: pytest's final tally, e.g. "==== 2526 passed, 12 skipped in 84.21s ====".
#: Anchored on the trailing "in <n>s" so it cannot match a count mentioned in
#: ordinary test output.
#: Two patterns, one after the other on a line: as one, it read the rest of a
#: line again from each count in it (a test may print "1 passed" many times).
_TALLY_COUNT_RE = re.compile(r"\b\d+ (?:passed|failed|error|errors|skipped|xfailed|xpassed)\b")
_TALLY_TIME_RE = re.compile(r"\bin \d[\d.]*s")

#: Each count of the tally. From the first digit of a number only, and a number
#: longer than any count is none: ``int`` refuses thousands of digits.
_COUNT_RES = {kind: re.compile(rf"(?<!\d)(\d{{1,18}}) {kind}")
              for kind in ("passed", "failed", "skipped", "error", "deselected", "xfailed", "xpassed")}


def _summary_line(log: str) -> str | None:
    """The last line of *log* that holds a count and, after it, a time."""
    for line in reversed(log.split("\n")):
        count = _TALLY_COUNT_RE.search(line)
        if count and _TALLY_TIME_RE.search(line, count.end()):
            return line
    return None


def _parse_summary(log: str) -> dict[str, int]:
    """Counts from pytest's summary line, wherever it is in the output.

    This used to read only ``log[-2500:]``. That is fine when the tally is the
    last thing printed and silently wrong when it is not: a long warnings
    block after it pushes the tally out of the window, nothing parses, and the
    chunk records 0 passed / 0 failed. The caller then sees empty counts,
    concludes the chunk "lost its output", and retries all ~155 of its files
    one process at a time.

    That is what chunk 00 did on every CI run up to 2026-09-16 -- reported
    "OK 0p/0f (155 files)" and then "crashed/timed out (exit=1)" on a suite
    that was entirely green, roughly doubling the job's wall clock and making
    a healthy chunk look like a crash. The existing comment blamed "heavy
    concurrency"; the cause was this 2500-character window.

    Locate the tally instead of hoping it is near the end, and read the LAST
    one (a chunk runs one pytest, but retries append).
    """
    window = _summary_line(log) or log[-4000:]
    counts: dict[str, int] = {}
    for kind, pattern in _COUNT_RES.items():
        mm = pattern.search(window)
        if mm:
            counts[kind] = int(mm.group(1))
    return counts


#: pytest with the plugin that writes each test's outcome as it ends. Loaded by
#: its path: ``scripts/`` on ``sys.path`` would let a test import what it could
#: not under plain pytest.
_RUN_PYTEST = f"""\
import importlib.util, sys
import pytest
spec = importlib.util.spec_from_file_location("kazma_fast_test_results", {fast_test_results.__file__!r})
results = sys.modules[spec.name] = importlib.util.module_from_spec(spec)
spec.loader.exec_module(results)
sys.exit(pytest.main(sys.argv[1:], plugins=[results.ResultStream()]))
"""

#: Run by each pytest process before pytest imports anything: it lowers the
#: process below a normal program -- on Windows the CPU class (below normal)
#: and the memory priority (low: its pages are reused first); ``nice``
#: elsewhere. The live Kazma install runs on the machine the suite is run on:
#: two minutes into a 4-chunk run its event loop froze for 18.5 s
#: (2026-09-29 20:03 UTC, a stall dump at an arbitrary TLS read), and a CPU
#: benchmark there caused two health-gated restarts (2026-09-26). A test run
#: must lose that contest, not the server. ``--foreground`` opts out.
#:
#: The disk priority is left alone. Measured on 476 SQLite-heavy tests, one
#: process each (2026-09-30): normal 87 s, CPU + memory lowered 78-80 s, with
#: low I/O priority as well 147-199 s -- Windows throttles low-priority I/O
#: even on an idle disk, and every chunk of a full run hit its timeout.
#: Windows' background mode (``PROCESS_MODE_BACKGROUND_BEGIN``) is worse
#: still: its very-low I/O priority made ``import torch`` take 244 s, not 4.4.
_BACKGROUND_BOOTSTRAP = """\
import os, sys
if os.name == "nt":
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.GetCurrentProcess.restype = wintypes.HANDLE
    k.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k.SetPriorityClass.restype = wintypes.BOOL
    k.SetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k.SetProcessInformation.restype = wintypes.BOOL
    me = k.GetCurrentProcess()
    memory_low = wintypes.ULONG(2)
    if not (k.SetPriorityClass(me, 0x4000)                                   # BELOW_NORMAL_PRIORITY_CLASS
            and k.SetProcessInformation(me, 0, ctypes.byref(memory_low), 4)):  # ProcessMemoryPriority
        print("fast_test: could not lower this process's priority", file=sys.stderr)
else:
    os.nice(10)
# A test that builds the app would raise this process back to normal
# (kazma_core.process_priority raises a lowered server at boot): keep it low.
os.environ["KAZMA_PROCESS_PRIORITY"] = "keep"
""" + _RUN_PYTEST

#: Whether pytest processes run at lowered priority (``main`` sets it).
BACKGROUND = True

#: Math-library threads per pytest process (``main`` sets it: the CPUs over
#: the chunks). torch, MKL and OpenBLAS start one thread per CPU in EVERY
#: process, so four chunks on a 32-thread machine ask for 128 compute
#: threads on 32 CPUs -- oversubscription, and CPUs a Kazma server on the
#: same machine needs. The last green full run had them capped by hand
#: (2026-09-29). A cap the caller set in the environment wins.
THREADS_PER_PROCESS: int | None = None
_THREAD_VARS = ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS")


# ── Quiet hours: how many CPU cores a run may use ───────────────────────────
#
# 2026-11-17, the owner: "My pc is whining because of the test suite". A run
# at lowered priority still takes every core, and the fans answer. The run
# can be held to fewer cores (``--cores``, or the machine's schedule); the
# cap is the runner's own CPU affinity, which every process it starts
# inherits (pytest, a test's subprocesses, their children). Fewer cores take
# longer, so the chunks' time budget grows with it.
#
# 2026-12-02, the owner: "any pre-push and tests should be performed with less
# pc resources". The schedule is the MACHINE's, not a checkout's: a worktree
# under ``.claude/worktrees/`` reads the main checkout's file, and
# ``scripts/prepush.py`` reads it through these functions.


def machine_schedule_path(repo: Path = REPO) -> Path:
    """The machine's one schedule: ``.kazma/fast_test.json`` in the MAIN
    checkout (the folder above ``git rev-parse --git-common-dir``), so every
    worktree of it obeys the same file; *repo*'s own when that cannot be
    told (not a checkout, a submodule, a ``.git`` that cannot be read).

    Found from the files git keeps, as git finds it, not by asking git: this
    runner starts no process but pytest (``_start``, and its gate in
    ``tests/test_fast_test_runner.py``). A checkout's ``.git`` is the common
    folder; a worktree's ``.git`` file names its own folder under the main
    checkout's ``.git/worktrees/``, whose ``commondir`` names the common one."""
    own = repo / ".kazma" / "fast_test.json"
    dot_git = repo / ".git"
    try:
        if dot_git.is_dir():
            common = dot_git
        else:
            text = dot_git.read_text(encoding="utf-8").strip()
            if not text.startswith("gitdir:"):
                return own
            gitdir = Path(text.removeprefix("gitdir:").strip())
            gitdir = gitdir if gitdir.is_absolute() else repo / gitdir
            common = Path((gitdir / "commondir").read_text(encoding="utf-8").strip())  # none: a submodule's
            common = common if common.is_absolute() else gitdir / common
        common = common.resolve()
    except (OSError, ValueError):
        return own
    return common.parent / ".kazma" / "fast_test.json" if common.name == ".git" else own


#: The machine's own schedule (git ignores ``.kazma/``), for example
#: ``{"time_zone": "Asia/Kuwait", "quiet": {"from": "01:00", "to": "13:00", "cores": 8}}``:
#: at most 8 cores from 01:00 to 13:00 Kuwait time, all cores the rest of the
#: day (``from`` equal to ``to`` is the whole day).
LOCAL_SCHEDULE = machine_schedule_path()

#: How much longer a chunk may take than its default budget (``main`` sets it
#: when the run is held to fewer cores than the machine has).
BUDGET_FACTOR = 1.0


def budget_factor(cores: int, cpus: int) -> float:
    """How much longer than its default budget work held to *cores* of
    *cpus* may take: the square root of how many times fewer cores, at most
    2; 1 when nothing holds it. ``scripts/prepush.py`` grows its own budgets
    by the same answer."""
    if cores <= 0 or cores >= cpus:
        return 1.0
    return min(4.0, cpus / cores) ** 0.5


def schedule_label() -> str:
    """The schedule's path as a run says it: from inside the checkout that
    holds it, ``.kazma/fast_test.json``; from a worktree, the whole path."""
    try:
        return LOCAL_SCHEDULE.relative_to(REPO).as_posix()
    except ValueError:
        return LOCAL_SCHEDULE.as_posix()


def _minutes(text: str) -> int:
    hours, minutes = str(text).split(":")
    value = int(hours) * 60 + int(minutes)
    if not 0 <= value <= 24 * 60:
        raise ValueError(f"not a time of day: {text!r}")
    return value % (24 * 60)


def scheduled_cores(schedule: dict | None, cpus: int, now=None) -> tuple[int, str]:
    """``(cores, why)``: how many cores a run may use now under *schedule*.

    *schedule* is ``{"time_zone": ..., "quiet": {"from": "HH:MM", "to":
    "HH:MM", "cores": N}}``; the quiet window may cross midnight (``from``
    after ``to``). No schedule, or one that cannot be read, is every core
    (the reason says why)."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    if not schedule:
        return cpus, ""
    try:
        quiet = schedule["quiet"]
        zone = ZoneInfo(str(schedule.get("time_zone") or "UTC"))
        start, end = _minutes(quiet["from"]), _minutes(quiet["to"])
        cores = int(quiet["cores"])
    except (KeyError, TypeError, ValueError) as exc:
        return cpus, f"the schedule in {LOCAL_SCHEDULE.name} cannot be read ({exc}): every core"
    local = (now or datetime.now(tz=zone)).astimezone(zone)
    minute = local.hour * 60 + local.minute
    inside = start <= minute < end if start < end else (minute >= start or minute < end)
    if not inside or cores <= 0 or cores >= cpus:
        return cpus, ""
    return cores, (f"quiet hours {quiet['from']}-{quiet['to']} {zone.key} "
                   f"({schedule_label()}; --cores 0 for every core)")


def read_schedule() -> dict | None:
    """The machine's schedule, or ``None`` when there is none."""
    try:
        data = json.loads(LOCAL_SCHEDULE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {"quiet": None}  # read as broken: every core, said
    return data if isinstance(data, dict) else {"quiet": None}


def limit_to_cores(cores: int) -> bool:
    """Hold this process -- and so every process it starts -- to its first
    *cores* CPUs. ``False`` when the system refused."""
    cpus = os.cpu_count() or 1
    if cores <= 0 or cores >= cpus:
        return True
    if hasattr(os, "sched_setaffinity"):
        try:
            os.sched_setaffinity(0, set(range(cores)))
            return True
        except OSError:
            return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.GetCurrentProcess.restype = wintypes.HANDLE
        k.SetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.c_size_t]
        k.SetProcessAffinityMask.restype = wintypes.BOOL
        return bool(k.SetProcessAffinityMask(k.GetCurrentProcess(), (1 << cores) - 1))
    return False


def pytest_command(args: list[str], *, background: bool | None = None) -> list[str]:
    """The command line of one serial pytest process."""
    tail = [*args, "-q", "-p", "no:cacheprovider"]
    lowered = BACKGROUND if background is None else background
    return [sys.executable, "-P", "-c", _BACKGROUND_BOOTSTRAP if lowered else _RUN_PYTEST, *tail]


def pytest_env() -> dict[str, str]:
    """The environment of one pytest process: this one's, plus the thread cap,
    plus in a linked worktree its own packages. The shared environment has the
    main checkout's installed, and a worktree's tests ran that code instead of
    their own (``scripts/prepush.py`` and ``wt_pytest.py`` set the same)."""
    env = dict(os.environ)
    if (REPO / ".git").is_file():
        env.setdefault("PYTHONPATH", wt_pytest.checkout_path(REPO))
    if THREADS_PER_PROCESS:
        for var in _THREAD_VARS:
            env.setdefault(var, str(THREADS_PER_PROCESS))
    return env


# ── One pytest run = one killable process tree ────────────────────────────
#
# 2026-09-30, a 4-chunk run took 1 h 22 min and was still going. A chunk hit
# its timeout and ``subprocess.run(timeout=)`` killed only its DIRECT child --
# on Windows the venv's python.exe, a launcher that starts the real
# interpreter as ITS child. The interpreter kept running tests, and CPython
# then calls ``communicate()`` with no timeout on Windows, which waits for
# every holder of the output pipe: the "15-minute" timeout ran 28 minutes.
# A test's own child (the leaked-thread negative control) was orphaned for
# over an hour. Now every run is a unit: a Job Object that kills its members
# when closed (Windows; the launcher starts suspended and joins before it
# can start anything) or its own process group (POSIX). A timeout kills the
# whole tree and the drain after it is bounded; a run that finished is
# reaped too, so nothing a test left running outlives its chunk.

_CREATE_SUSPENDED = 0x00000004
_JOB_KILL_ON_CLOSE = 0x00002000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
_JOB_EXTENDED_LIMIT_INFO = 9     # JobObjectExtendedLimitInformation

#: How long the output drain may take after the tree was killed.
_DRAIN_S = 30.0


def _win_job_for(handle: int):
    """Put a suspended process in a kill-on-close job, then resume it.

    Returns the job handle, or None when the job could not be made (the
    process is resumed either way; the caller then falls back to killing
    the direct child). Membership is inherited, so everything the process
    starts is in the job -- no parent-PID walk that a reused PID could fool.
    """
    import ctypes
    from ctypes import wintypes

    class _Basic(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _Extended(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _Basic),
            ("IoInfo", ctypes.c_uint64 * 6),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k.SetInformationJobObject.restype = wintypes.BOOL
    k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k.AssignProcessToJobObject.restype = wintypes.BOOL
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    ntdll = ctypes.WinDLL("ntdll")
    ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]

    job = k.CreateJobObjectW(None, None)
    try:
        if job:
            info = _Extended()
            info.BasicLimitInformation.LimitFlags = _JOB_KILL_ON_CLOSE
            joined = k.SetInformationJobObject(
                job, _JOB_EXTENDED_LIMIT_INFO, ctypes.byref(info), ctypes.sizeof(info)
            ) and k.AssignProcessToJobObject(job, handle)
            if not joined:
                k.CloseHandle(job)
                job = None
    finally:
        ntdll.NtResumeProcess(handle)  # never leave a run suspended
    return job or None


def _win_close_job(job) -> None:
    """Close the job: kill-on-close ends every member still running."""
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.CloseHandle(job)


class _Tree:
    """The process tree of one pytest run, killable as a unit."""

    def __init__(self, proc: subprocess.Popen) -> None:
        self.proc = proc
        self._job = _win_job_for(int(proc._handle)) if os.name == "nt" else None
        self._closed = False

    def _kill_group(self) -> None:
        import signal

        try:
            os.killpg(self.proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass  # the group is already gone

    def kill(self) -> None:
        """Kill every process of the run (a timeout; the leader is alive, so
        on POSIX its process group is certainly this run's)."""
        if os.name == "nt":
            if self._job is not None:
                self.close()
            else:
                self.proc.kill()
        else:
            self._kill_group()

    def close(self) -> None:
        """Reap whatever a finished run left behind; idempotent.

        Windows only: closing the kill-on-close job ends its members, and job
        membership cannot be confused with another process. On POSIX the
        leader is reaped by now, so its group id could in principle belong
        to a new group -- a kill there could hit an unrelated process.
        """
        if self._closed:
            return
        self._closed = True
        if os.name == "nt" and self._job is not None:
            _win_close_job(self._job)


def _start(cmd: list[str], env: dict[str, str]) -> tuple[subprocess.Popen, _Tree]:
    """Launch one pytest process whose whole tree can be killed at once.

    The ONLY process launch in this runner (a test holds it to that): every
    pytest process comes through ``run_pytest``, so the priority bootstrap
    and the thread cap apply to all of them.
    """
    extra = {"creationflags": _CREATE_SUSPENDED} if os.name == "nt" else {"start_new_session": True}
    proc = subprocess.Popen(
        cmd,
        cwd=str(REPO),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        **extra,
    )
    return proc, _Tree(proc)



class OutOfTime(int):
    """The code of a run that this runner stopped waiting for: 124, as an
    ``int``, and beside it what only the runner knows, noted as it happened. A
    test may end its process with 124 too, and that is a plain number.

    ``alive``: the pytest process was still running, so what ended it was the
    runner. If not, it had ended by itself, and something it had started held
    its output open past the time. ``waited``: the seconds it was given after
    its time for the teardown it was in."""

    alive: bool
    waited: float

    def __new__(cls, *, alive: bool = True, waited: float = 0.0) -> OutOfTime:
        code = super().__new__(cls, 124)
        code.alive, code.waited = alive, waited
        return code


#: Seconds between two looks at a process whose time is over and that is in a teardown.
_LOOK_S = 0.05
#: Seconds a process may take to stand still: a write under way ends first.
_HOLD_S = 5.0


def _hold(proc: subprocess.Popen, pid: int | None) -> psutil.Process | None:
    """Stop the process *pid* of the run *proc* where it is: from here on it
    does nothing until it is let go (``resume``) or ended. Windows suspends its
    threads, Linux and macOS stop it (SIGSTOP). ``None`` when that cannot be
    done or be seen to be done, or when *pid* is none of this run's."""
    if pid is None:
        return None
    try:
        import psutil
    except ImportError:
        return None
    held = None
    try:
        held = psutil.Process(pid)
        if proc.pid not in (pid, *(parent.pid for parent in held.parents())):
            return None
        held.suspend()
        until = time.monotonic() + _HOLD_S
        while held.status() != psutil.STATUS_STOPPED:
            if time.monotonic() > until:
                held.resume()
                return None
            time.sleep(0.001)
        return held
    except psutil.Error:
        return None


def teardown_grace(results: fast_test_results.Results) -> float:
    """The seconds a teardown gets past its process's time: as long as one
    test may take. A healthy teardown is far below that, being a part of it,
    and pytest-timeout ends the process of one that is not by the same limit."""
    return results.limit or PER_TEST_LIMIT


def _coming_to_an_end(results: fast_test_results.Results | None) -> bool:
    """Whether the process is in a teardown, or past its last test: at the end
    of the session pytest may find something too, and it is soon over. Ended
    there, every file of it would run again for nothing."""
    if not results:
        return False
    left = results.collected is None or any(not results.finished(name) for name in results.collected)
    return results.in_teardown or not left


def _end_for_time(proc: subprocess.Popen, tree: _Tree, record: Path | None) -> tuple[int, str]:
    """The time of the run *proc* is over: end it, but not inside a teardown
    that can still end. What the finalizers of one found is told when all of
    them have ended (:class:`Suite`, rule 3), so a teardown under way gets
    :func:`teardown_grace` to come to its end, and the process ends after it.
    So does the end of a session whose tests have all ended.
    The process is held while its record is read, so it cannot come into a
    teardown between the look and the end. Where it cannot be held, and at the
    end of the grace, it may end inside one: its record then says so, and the
    test is unresolved."""
    began, size, results = time.monotonic(), -1, None
    waited = 0.0
    while proc.poll() is None:
        now = record.stat().st_size if record and record.exists() else 0
        if now != size:  # reading it all again costs more than a look
            size, results = now, fast_test_results.read_results(record) if now else None
        waited = time.monotonic() - began
        over = _coming_to_an_end(results) and waited >= teardown_grace(results)
        if over or not _coming_to_an_end(results):
            held = _hold(proc, results.process if results else None)
            seen = fast_test_results.read_results(record) if held else None
            if over or not _coming_to_an_end(seen):
                if proc.poll() is None:
                    stopped = OutOfTime(waited=waited if over else 0.0)
                    break
                if held:  # the run's own process ended, not the held one
                    with contextlib.suppress(Exception):
                        held.resume()
                continue  # it ended while we checked the record
            held.resume()
        try:
            out, err = proc.communicate(timeout=_LOOK_S)
            return proc.returncode, (out or "") + (err or "")  # it came to its own end
        except subprocess.TimeoutExpired:
            pass
    else:
        # The process ended between looks. Only a pipe still held open
        # past a bounded read makes this a timeout.
        try:
            out, err = proc.communicate(timeout=_HOLD_S)
            return proc.returncode, (out or "") + (err or "")
        except subprocess.TimeoutExpired:
            held, stopped = None, OutOfTime(alive=False)
    tree.kill()
    if held:  # were it no member of the tree, it would stand still for ever
        with contextlib.suppress(Exception):
            held.kill()
    try:
        out, err = proc.communicate(timeout=_DRAIN_S)
    except subprocess.TimeoutExpired:
        out, err = "", ""
    return stopped, (out or "") + (err or "") + "\nRUNNER: chunk timed out"


def remove_ended_run_folders() -> int:
    """Remove the run folders of runners that have ended; the count.

    A run's folder is removed when the run ends, but not what a process it
    could not stop still held open (``ignore_cleanup_errors``): nine were
    left by 2026-11-14. Each folder names its runner's process id; one whose
    runner still runs (another run beside this one) is kept, and so is one
    whose id another process now has."""
    try:
        import psutil
    except ImportError:
        return 0
    named = re.compile(r"^kazma-pytest-run-(\d+)-")
    removed = 0
    try:
        entries = list(os.scandir(tempfile.gettempdir()))
    except OSError:
        return 0
    for entry in entries:
        match = named.match(entry.name)
        if not match or not entry.is_dir(follow_symlinks=False):
            continue
        pid = int(match.group(1))
        if pid == os.getpid() or psutil.pid_exists(pid):
            continue
        shutil.rmtree(entry.path, ignore_errors=True)
        removed += not os.path.exists(entry.path)  # one still held open stays, and is not counted
    return removed


def run_pytest(args: list[str], timeout: float | None) -> tuple[int, str]:
    """Run pytest serially; return (exit_code, output). Crash-tolerant.

    A timeout kills the run's whole tree, after the teardown it is in
    (:func:`_end_for_time`), and returns within ``_DRAIN_S`` of that; ``None``
    waits for the run's end. A run that finished has anything it left running
    reaped.
    """
    record = next((Path(arg.partition("=")[2]) for arg in args if arg.startswith(f"{fast_test_results.OPTION}=")), None)
    with contextlib.ExitStack() as owned_arguments:
        # Every run's temporary folders live under a folder this run owns and
        # removes when it ends (2026-11-14). One day of chunked runs left 54
        # runs (23 GB) in the temp folder: a run its budget cut off keeps
        # pytest's lock for three days, so pytest's own cleanup skipped it.
        # Deleting each passed test's folder at once instead (pytest's
        # "failed" retention) broke later tests on Linux, where a store a test
        # opened still pointed into a folder deleted under it.
        run_temp = Path(owned_arguments.enter_context(
            tempfile.TemporaryDirectory(dir=wt_pytest.temp_root(),
                                        prefix=f'kazma-pytest-run-{os.getpid()}-', ignore_cleanup_errors=True)))
        args = [*args, f'--basetemp={run_temp / "t"}']
        cmd = pytest_command(args)
        # Windows has a 32K UTF-16 command-line ceiling. One serial full-suite
        # chunk can exceed it; pytest argument files keep the exact file set.
        if len(subprocess.list2cmdline(cmd).encode('utf-16-le')) > 48000:
            if any('\n' in arg or '\r' in arg for arg in args):
                raise ValueError('Multiline pytest arguments cannot use an argument file')
            folder = Path(owned_arguments.enter_context(tempfile.TemporaryDirectory(prefix='kazma-pytest-arguments-')))
            arguments = folder / 'arguments.txt'
            arguments.write_text('\n'.join(args) + '\n', encoding='utf8', newline='\n')
            cmd = pytest_command(['@' + str(arguments)])
        try:
            proc, tree = _start(cmd, {**pytest_env(), **wt_pytest.temp_vars(run_temp)})
        except Exception as exc:  # noqa: BLE001 — report, never crash the runner
            return -1, f"RUNNER error: {exc}"
        try:
            try:
                out, err = proc.communicate(timeout=timeout)
                return proc.returncode, (out or "") + (err or "")
            except subprocess.TimeoutExpired:
                return _end_for_time(proc, tree, record)
        finally:
            tree.close()


#: Match a pytest -q progress line, e.g. "path/to/test_x.py ....   [ 12%]".
_PROGRESS_FILE_RE = re.compile(r"^(\S+?\.py)\s", re.M)


def last_file_reached(log: str) -> str | None:
    """The last test FILE pytest printed progress for before it died.

    `--timeout-method=thread` kills the process, so a hung test takes the whole
    chunk's tally with it and the runner then re-runs every one of the chunk's
    ~160 files, one process each. That is the doubling seen on CI: one hung
    test, 160 serial reruns, and the hang is usually in the FOURTH file.

    pytest -q still prints a progress line per file before it dies, so the
    culprit is already in the output. Returning it lets the caller re-run the
    chunk MINUS that file as a single process, and the file on its own — two
    runs instead of a hundred and sixty.
    """
    names = _PROGRESS_FILE_RE.findall(log or "")
    return names[-1].replace("\\", "/") if names else None


#: Seconds per test file, gathered when ``--durations-json`` is given
#: (``main`` sets it): CI's shards upload it, and scripts/ci_shards.py makes
#: the next table of shards from it. Every file a process finished is in it,
#: also when the process died after: a file whose process always died was
#: never measured, so nothing ever planned for it (test_document_failure_matrix).
DURATIONS: dict[str, float] | None = None

#: Where each process's results are written when ``--results-dir`` is given
#: (``main`` sets it), to be read while the run goes on: scripts/prepush.py
#: takes this machine's pace from them. Otherwise nobody outside sees them.
RESULTS_DIR: Path | None = None

#: Where a process's record that is damaged is copied, to outlive the run
#: (``main`` sets it): beside the recoveries, and so named that CI can upload it.
DAMAGED_DIR: Path | None = None
DAMAGED_PREFIX = "damaged-"

#: Seconds one test may take (pytest-timeout's; a test's own mark wins). Its
#: thread method ends the whole process, the only way to stop a hung test on
#: every platform.
PER_TEST_LIMIT = 120


def pytest_args(files: list[Path], folder: Path, limit: int) -> list[str]:
    """What every process of a run is asked for; *folder* is its own."""
    args = [*[str(f.relative_to(REPO)) for f in files], "-m", "not slow", f"--timeout={limit}",
            "--continue-on-collection-errors"]
    chosen = {name_of(f): CHOSEN[f] for f in files if f in CHOSEN}
    if chosen:
        listing = folder / "chosen.json"
        listing.write_text(json.dumps(chosen), encoding="utf-8")
        args += [fast_test_results.SELECT_OPTION, str(listing)]
    return args


def run_chunk(idx: int, files: list[Path], timeout: float | None) -> dict:
    """One pytest process over *files*: how it ended, and what it finished."""
    with tempfile.TemporaryDirectory(prefix="kazma-results-", ignore_cleanup_errors=True) as folder:
        written = (RESULTS_DIR or Path(folder)) / f"{Path(folder).name}.jsonl"
        code, log = run_pytest([*pytest_args(files, Path(folder), PER_TEST_LIMIT),
                                f"{fast_test_results.OPTION}={written}"], timeout)
        ended = time.time()
        results = fast_test_results.read_results(written)
        if results and results.damage:
            results.damage["kept"] = _keep(written)
    if DURATIONS is not None and results:
        # Part of a file is no measure of it: the table is per file. Nor is one
        # that could not be collected. A file that skipped cost what it cost: 0.
        done = {name_of(f): results.seconds.get(name_of(f), 0.0) for f in files
                if f not in CHOSEN and results.finished(name_of(f)) and name_of(f) not in results.failed}
        with _PRINT_LOCK:
            DURATIONS.update(done)
    counts = _parse_summary(log)
    return {
        "idx": idx,
        "code": code,
        "counts": counts,
        "failed": failures_of(code, counts, log, results),
        "log": log,
        "files": files,
        "results": results,
        "ran": ended - results.started_at if results and results.running else 0.0,
        "budget": timeout,
    }


def _keep(record: Path) -> str:
    """Copy a damaged record to where it outlives the run; where that is."""
    if DAMAGED_DIR is None:
        return "nowhere"
    try:
        return str(shutil.copyfile(record, DAMAGED_DIR / f"{DAMAGED_PREFIX}{record.name}"))
    except OSError as exc:
        return f"nowhere ({exc})"


def evidence_of(damage: dict) -> list[str]:
    """A damaged record in words. The bytes are shown as Python writes them."""
    seen = damage["seen"]
    more = f" ({damage['lines']} such lines in all)" if damage["lines"] > 1 else ""
    return [f"{damage['file']}, line {damage['line']}{more} was not written by the runner's plugin; the file is kept as {damage.get('kept', 'nowhere')}",
            *(f"  {what}: {damage[key]}" for what, key in (("line before", "before"), ("this line", "bad"), ("line after", "after"))),
            (f"  the plugin found the file {seen['length']} bytes long, not {seen['expected']}, between its lines "
             f"{seen['after']!r} and {seen['before']!r}" if seen else "  the plugin did not notice it")]


def failures_of(code: int, counts: dict[str, int], log: str, results: fast_test_results.Results | None) -> list[str]:
    """Every failure one pytest process showed, by the name to run it with.

    The process's own record names each, also when it died before pytest's
    summary; the summary adds what is no test (the root conftest's thread left
    running). A process that says it failed and names nothing is a failure
    itself: a file that could not be collected has no ``::`` in its summary
    line, and a run with one was green until 2026-12-23."""
    named = set(results.failed) if results else set()
    named |= {m.group(2) for m in _FAILED_RE.finditer(log)
              if not any(known.startswith(m.group(2)) for known in named)}
    if code == 1 and counts and not named:
        named.add("(pytest exit 1, and no failure named)")
    return sorted(named)


# ── A pytest process runs a bounded number of files (2026-11-23) ─────────
#
# CI's Tests job (a 4-vCPU, 16 GB runner, ``--chunks 4``: ~470 files per
# pytest process) was ended from outside 30-40 minutes in, run after run
# ("The runner has received a shutdown signal", exit 143). Its memory monitor
# showed why: every chunk process grew for the whole run -- 3.8, 3.6, 3.5 and
# 2.8 GB at 40 minutes, 14.6 of 16 GB in use; 5.1, 4.3 and 4.1 GB at 52
# minutes on an earlier run. ``MALLOC_ARENA_MAX=2`` did not change it: what a
# test leaves reachable (a module cache, a parked singleton, a registry entry)
# stays until its process ends. So a process ends often: a chunk runs its
# files as consecutive pytest processes of at most ``--files-per-process``
# files, one after another, and the number of pytest processes at any moment
# is still the number of chunks. Each process is a run of its own: its own
# budget, its own tally, its own recovery when it crashes or runs out of time.

#: Most test files one pytest process runs when ``--files-per-process`` is not
#: given. Measured on 2026-11-23 (Windows, chunk 00 of the 4-chunk layout,
#: 471 files, private bytes): one process 5.53 GB at its end; at most 120
#: files a process 1.43-2.34 GB; at most 60 files 0.77-1.72 GB -- and the
#: same 7,033 passed, 54 skipped either way. The worst process holds
#: tests/test_settings_scope.py (~710 MB kept, even in a fresh process) and
#: tests/test_static_gates.py (~400 MB); no smaller N parts those two much
#: further. Each extra process costs ~6 s of start-up (the root conftest's
#: pre-import); 471 files as 8 processes took 2,966 s against 2,953 s as one.
DEFAULT_FILES_PER_PROCESS = 60


def split_into_pieces(files: list[Path], per_process: int | None) -> list[list[Path]]:
    """The consecutive pytest processes a chunk of ``files`` runs as.

    At most ``per_process`` files each, as even as possible (471 files at 60
    are eight processes of 59 and 58, not seven of 60 and one of 51), in the
    chunk's own order. ``0`` or ``None``: the whole chunk in one process.
    """
    files = list(files)
    if not files:
        return []
    if not per_process or per_process <= 0 or len(files) <= per_process:
        return [files]
    count = -(-len(files) // per_process)
    size, extra = divmod(len(files), count)
    pieces: list[list[Path]] = []
    start = 0
    for n in range(count):
        end = start + size + (1 if n < extra else 0)
        pieces.append(files[start:end])
        start = end
    return pieces


_PRINT_LOCK = threading.Lock()


def _label(r: dict) -> str:
    """How a result is named in the log: its chunk, and its process when the
    chunk runs as several."""
    return r.get("label") or f"chunk {r['idx']:02d}"


def _report(r: dict) -> None:
    """The line a finished pytest process gets, printed as it finishes."""
    status = f"exit={r['code']}, no full result" if needs_recovery(r) else "OK"
    took = f", {r['seconds']:.0f} s" if "seconds" in r else ""
    with _PRINT_LOCK:
        _safe_print(f"[fast-test] {_label(r)}: {status} "
              f"{r['counts'].get('passed', 0)}p/{r['counts'].get('failed', 0)}f "
              f"({len(r['files'])} files{took})")


# pytest exit codes that are NOT failures/crashes:
#   0 = green, 1 = tests failed (reported normally), 5 = NO TESTS COLLECTED
# (module-level importorskip files, e.g. the Playwright e2e suite on a
# .[test]-only CI install). Treating 5 as poison kept CI permanently red
# for a benign skip (deep-audit 2026-08-19 CI triage).
_BENIGN_EXIT_CODES = (0, 1, 5)

_DIGEST_LIMIT = 6000

# A poisoned TEMP (WinError 5 junctions) made every chunk 0 passed / exit 1
# while this runner still returned 0 (audit H-14). Floor is a sanity check
# against "CI ran nothing and reported success."
MIN_EXPECTED_PASSED = 500


def suite_exit_code(
    totals: dict[str, int],
    *,
    failed: list[str],
    poison: list[str],
    named_files: bool = False,
    ran: bool = False,
) -> int:
    """Exit code for the aggregated run.

    0 = green and the suite actually ran. 1 = test failures or poison.
    2 = ran effectively nothing (or below the sanity floor). A run of named
    files (``--files-from``) has no floor but one: a test of it *ran*, by the
    same answer that lists the files that ran nothing (``Suite.ran_nothing``).
    A skip or a deselected test counted until 2026-12-24, and a run of nothing
    else was green. No shard of CI is made of such files alone
    (``ci_shards.with_a_gate``).
    """
    if poison or failed:
        return 1
    if named_files:
        return 0 if ran else 2
    return 0 if int(totals.get("passed", 0) or 0) >= MIN_EXPECTED_PASSED else 2


#: Lines of a hang/crash dump to keep in the CI log.
#:
#: `--timeout-method=thread` dumps EVERY thread's stack before killing the
#: process. For a hang that dump IS the diagnosis — the blocked thread is
#: rarely the last one printed. This was 25 (chunk) and 40 (per-file), which
#: kept exactly one stack, and twelve consecutive CI failures were investigated
#: against that single frame while the informative threads sat in the part
#: that had been discarded. A few hundred lines in a log nobody reads until
#: something breaks is a much better trade than a diagnosis nobody can make.
_HANG_DUMP_LINES = 400


#: What a test's name may hold (pytest can be told not to escape it) that would
#: end a line, start one, move the cursor, or cannot be written in UTF-8.
_NOT_IN_A_LINE_RE = re.compile(r"[\x00-\x08\x0a-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]")


def _one_line(text: str) -> str:
    """*text* as one line any UTF-8 file holds: each such character as its
    escape. Whatever the runner prints or writes as text goes through here; its
    JSON is ASCII, and has each name as it is."""
    return _NOT_IN_A_LINE_RE.sub(lambda found: ascii(found.group())[1:-1], text)


def _safe_print(text: str) -> None:
    """Print one line (a blank one before it when *text* starts with a line
    break) without ever killing the runner on encoding: every line it
    says goes through here (``test_every_line_goes_through_the_safe_printer``).
    What the stream cannot encode is written as its escape, so a test's name
    can still be read.

    The dump is pytest's own output, which routinely carries characters the
    Windows console codepage (cp1252) cannot encode — a replacement char from a
    mangled traceback is enough. `print` then raises UnicodeEncodeError, and
    because this runs while REPORTING a failure it took the whole run down with
    it: exit 1, no totals, no diagnosis, after the suite had already finished.

    Found immediately after widening the dump from 25 lines to 400 — more lines
    is more chances to hit one. A diagnostic that can crash the thing it is
    diagnosing is worse than no diagnostic.
    """
    before = "\n" if text.startswith("\n") else ""
    text = before + _one_line(text[len(before):])
    try:
        print(text)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "ascii"
        print(text.encode(enc, "backslashreplace").decode(enc))


def _print_tracebacks(text: str) -> None:
    """The failures' own words, as UTF-8 bytes whatever the stream encodes in:
    the logs they are read in are UTF-8."""
    sys.stdout.flush()  # or it comes before what was printed above
    sys.stdout.buffer.write(text.encode("utf-8", errors="backslashreplace") + b"\n")
    sys.stdout.buffer.flush()


def _shortened(text: str, limit: int) -> str:
    """*text* in about *limit* characters, its END kept whole: a traceback's
    last lines are the error (2026-11-25: 46 failures told only where the
    test client began)."""
    text = text.strip("\n")
    if len(text) <= limit:
        return text
    head, tail = text[: limit // 4], text[-(limit - limit // 4):]
    return f"{head.rsplit(chr(10), 1)[0]}\n  ... {len(text) - limit} characters left out ...\n{tail.split(chr(10), 1)[-1]}"


#: The line that begins a part of pytest's output. Looked for at a line's start
#: only: tried at each "=" of a long line, it read the rest of that line each time.
_BANNER_RE = {title: re.compile(rf"^=+ {title} =+$", re.M) for title in ("FAILURES", "ERRORS", "threads left running")}

#: pytest's own banners: a test may print lines of "=" itself.
_NEXT_SECTION_RE = re.compile(
    r"^=+ (?:short test summary info|warnings summary|FAILURES|ERRORS|PASSES|slowest[^=]*|threads left running"
    r"|\d+ (?:passed|failed|error|errors|skipped)[^=]*) =+", re.M)


def _section_digest(section: str, limit: int) -> str:
    """One FAILURES or ERRORS section: each different error once, told to its
    end, and how many more failed with the same one."""
    parts = re.split(r"^(?=_{2,} .* _{2,}$)", section, flags=re.M)
    blocks = [part for part in parts[1:] if part.strip()]
    if not blocks:
        return _shortened(section, limit)
    groups: dict[str, list[tuple[str, str]]] = {}
    for block in blocks:
        # What a test printed follows its traceback and is not the error.
        found = re.search(r"^-+ Captured ", block, flags=re.M)
        traceback, printed = (block[: found.start()], block[found.start():]) if found else (block, "")
        errors = re.findall(r"^E .*$", traceback, flags=re.M)
        key = "\n".join(errors) or traceback.strip().splitlines()[-1]
        groups.setdefault(key, []).append((traceback, printed))
    shown = [parts[0].strip()]
    each = max(700, limit // len(groups))
    left = limit
    for n, same in enumerate(groups.values()):
        if left <= 0:
            shown.append(f"... {len(groups) - n} more different errors")
            break
        text = _shortened(same[0][0], min(each, max(700, left)))
        if same[0][1]:
            text += "\n" + _shortened(same[0][1], 400)
        if len(same) > 1:
            text += f"\n... and {len(same) - 1} more with this error"
        shown.append(text)
        left -= len(text)
    return "\n".join(shown)


def _failure_digest(log: str, limit: int = _DIGEST_LIMIT) -> str:
    """Extract the FAILURES/ERRORS sections (tracebacks) from pytest -q output.

    The runner previously captured pytest output but never printed it, so
    CI logs showed only the failing-test ids with no assertions/tracebacks
    — Linux-only failures were undiagnosable from the logs alone
    (deep-audit 2026-08-19 CI triage). ERRORS sections matter too: fixture
    / setup errors (e.g. the session_directory family) appear there, not
    under FAILURES.
    """
    sections: list[str] = []
    for name in ("FAILURES", "ERRORS"):
        m = _BANNER_RE[name].search(log)
        if m is None:
            continue
        rest = log[m.start():]
        m2 = _NEXT_SECTION_RE.search(rest, m.end() - m.start())
        section = rest[: m2.start()] if m2 else rest
        sections.append(_section_digest(section, limit))
    # The root conftest's report of a non-daemon thread left running names the
    # test it first appeared after; the failing-test list keeps only its id
    # (2026-11-14: two leaked threads, and no way to tell from which test).
    m = _BANNER_RE["threads left running"].search(log)
    if m is not None:
        rest = log[m.end() + 1:]
        m2 = re.search(r"^=+ ", rest, flags=re.M)
        sections.append("threads left running:\n" + (rest[: m2.start()] if m2 else rest)[:limit])
    joined = "\n".join(sections).strip()
    if joined:
        return joined[: 2 * limit]  # each section is within about its limit
    # Retried-chunk logs sometimes omit the FAILURES banner (audit Part 5).
    # Still show a tail so CI is not id-only.
    if "FAILED" in log or "ERROR" in log:
        return log[-limit:]
    return ""


def is_crash(code: int) -> bool:
    # Windows subprocess returns large negative codes for access violations;
    # POSIX returns -N when the process died from signal N (e.g. -11 =
    # SIGSEGV — previously unclassified, so a segfaulted chunk was never
    # retried and its partial log counted as final, silently dropping
    # ~1000 tests (deep-audit 2026-08-19 CI triage, round 3).
    return code < 0 or code in _CRASH_CODES or code == 139


#: Most chunks the runner starts unless told otherwise. Each chunk is a full
#: pytest process that may load the local embedding model (torch): at one
#: chunk per CPU a 32-thread box started 32 of them, 12 died with an access
#: violation inside torch's embedding (2026-09-25, a 23-minute run), and an
#: earlier run hung the whole machine (2026-09-11). Seven chunks were the
#: fastest measured there (9-11 min against 12-13 at four).
DEFAULT_MAX_CHUNKS = 8


def default_chunk_count(cpus: int | None) -> int:
    """One chunk per CPU, at least two and at most ``DEFAULT_MAX_CHUNKS``."""
    return max(2, min(cpus or 4, DEFAULT_MAX_CHUNKS))


#: A process's budget when ``--chunk-timeout`` is not given: so many times what
#: its files took on CI (``measured_seconds``; a file nobody measured counts as
#: ``_SECONDS_PER_FILE``), never under the floor. A budget is a backstop: a hung
#: TEST is caught by pytest-timeout long before it, so it only has to outlast a
#: slow machine. Counting files could not: 53 files that take 500 s had the
#: 900 s floor, and a slow runner cut them off at 95% (2026-12-22, about 1.9
#: times its siblings; the same day's green run had processes at 1.9 times
#: their measured seconds). 230 light files had 2,300 s.
_MEASURED_FACTOR = 3.0
_SECONDS_PER_FILE = 10.0
_MIN_CHUNK_TIMEOUT = 900.0


def chunk_timeout_for(files: list[Path], explicit: float | None) -> float:
    """The timeout of one pytest process running *files* (a whole chunk, one
    of a chunk's consecutive processes, or part of one run again); an explicit
    value wins, and is then every process's. Chosen tests of a file get the
    whole file's: the most they can take, when nobody measured each test."""
    if explicit is not None:
        return float(explicit)
    table = measured_seconds()
    expected = sum(table.get(name_of(f), _SECONDS_PER_FILE) for f in files)
    return max(_MIN_CHUNK_TIMEOUT, _MEASURED_FACTOR * expected) * BUDGET_FACTOR


def file_timeout_for(file: Path, explicit_file: float | None, explicit_chunk: float | None) -> float:
    """The budget of ONE file run alone while a chunk is recovered.

    The backstop a one-file chunk gets: a hung TEST is pytest-timeout's to
    catch, so this only has to outlast a long file. A fixed 180 s did not:
    on a slow CI runner (2026-11-11) a chunk went to per-file recovery and
    tests/test_guard_integration.py -- 25 tests against real guard
    processes, several minutes when healthy -- was killed at its tenth test
    and reported POISON. An explicit ``--file-timeout`` wins."""
    if explicit_file is not None:
        return float(explicit_file)
    return chunk_timeout_for([file], explicit_chunk)


def needs_recovery(r: dict) -> bool:
    """A process whose tally cannot be trusted: it crashed, ran out of time,
    ended with a code that is no verdict on its tests (2 interrupted, 3
    pytest's own error, 137 killed: each was read as finished until
    2026-12-23, its files lost and the run green), printed no summary, left
    files unfinished, or has a record that is damaged."""
    if r["code"] not in _BENIGN_EXIT_CODES or (r["code"] != 5 and not r["counts"]):
        return True
    results = r.get("results")
    if results and results.damage:
        return True
    if not results:
        # Only its own record says that the tests chosen by name are what ran.
        return any(f in CHOSEN for f in r["files"])
    return not all(results.finished(name_of(f)) for f in r["files"])


def _pytest_said(r: dict) -> bool:
    """Whether pytest itself said what the process of *r* came to: its session
    came to its end, the tally is printed, and the exit code is that of the two.
    Then a failure that a damaged record no longer holds is in one of them. A
    test may print a tally, or end the process with 0; it cannot do all three.
    (The root conftest turns a 0 into a 1 for a thread left running.)"""
    over, code = r["results"].over, r["code"]
    return (code in _BENIGN_EXIT_CODES and bool(r["counts"] or code == 5)
            and (over == code or (over, code) == (0, 1)))


def split_for_retry(files: list[Path], parallelism: int) -> list[list[Path]]:
    """Pieces a timed-out chunk is re-run as, in parallel.

    A chunk that ran out of TIME had more work than its budget. Re-running
    the same work in one process under the same budget times out again, and
    one process per file, serially, is what made a 10-minute suite take over
    an hour (2026-09-30: 210 serial processes). Smaller pieces in parallel.
    """
    return chunk_by_duration(files, max(2, min(len(files), parallelism)))


#: Fewest files worth a pytest process of their own (~6 s of start-up).
_FILES_WORTH_A_PROCESS = 8

# Why something is in the recoveries (test-recoveries.json, "reason").
DIED = "died"
TIMED_OUT = "timed out"
OVER_LIMIT = "exceeded the per-test limit"
DAMAGED = "record damaged"
PASSED_ALONE = "passed only alone"
FAILED_ALONE = "failed again alone"
UNRESOLVED = "unresolved"

# What ended a process (test-recoveries.json, "ended_by"). Its budget is the
# whole process's; the per-test limit is that test's own.
BY_RUNNER = "the runner, for the process's budget"
BY_LIMIT = "the per-test limit"
BY_ITSELF = "itself"


def _file_named(name: str | None, files: list[Path]) -> Path | None:
    """The one of *files* that *name* names: by its whole path, or by the end
    of it when only one file ends so (``tests/test_x.py`` is not
    ``kazma-core/tests/test_x.py`` when both are there)."""
    if not name:
        return None
    ends = [f for f in files if name_of(f) == name] or [f for f in files if name_of(f).endswith("/" + name)]
    return ends[0] if len(ends) == 1 else None


def _call_passed(r: dict, file: Path, test: str | None = None) -> bool:
    """Whether *r* shows that the call of *test* ran and passed; without a
    test's name, that of any test of *file*. A process that kept no record
    has only its tally, which goes to its first file (``_settle``), and shows
    it of no test by name."""
    results = r.get("results")
    if results:
        return results.calls.get(test) == "passed" if test else bool(results.calls_that("passed", file=name_of(file)))
    return not test and r["files"][0] == file and any(r["counts"].get(kind) for kind in ("passed", "xpassed"))


def _came_out_alone(r: dict) -> str:
    """How the one file of *r* came out, in the words of ``death["alone"]``."""
    if r["failed"]:
        return "failed"
    file, results = r["files"][0], r.get("results")
    if _call_passed(r, file):
        return "passed"
    return "failed as expected" if results and results.calls_that("failed", file=name_of(file)) else "ran nothing"


class Job:
    """One pytest process to run."""

    def __init__(self, idx: int, files: list[Path], label: str, *, crashes: int = 0, alone: bool = False,
                 answers: list[dict] | None = None, beside: list[dict] | None = None, confirm: list[Path] | None = None,
                 attempt: int = 1, chain: collections.deque[Job] | None = None) -> None:
        self.idx, self.files, self.label = idx, files, label
        #: How many crashes nobody has explained led to this process.
        self.crashes = crashes
        self.alone = alone
        #: The ends this file has to answer for: a test of it was under way.
        self.answers = answers or []
        #: The ends this file runs alone after with no test of it to answer
        #: for: how it comes out is told there, and accuses nobody.
        self.beside = beside or []
        #: Files that had finished in the process that crashed: run once more
        #: when this file turns out not to be what crashes.
        self.confirm = confirm or []
        self.attempt = attempt
        #: The chunk's processes after this one.
        self.chain = chain


class Suite:
    """The whole run: every chunk's processes, and what has to run again.

    At most *workers* pytest processes at any moment, the first pass and the
    recoveries alike. A process that dies is recovered at once, beside the
    chunks still running (two recoveries one after the other, both after the
    last chunk, made a 500 s shard take 2,167 s on 2026-12-22). What it had
    finished stands. What it had not runs again: the file it was in alone, the
    rest as before.

    The one exception to "stands" is a crash its suspect does not repeat. A
    file that ended well can have left behind what crashed the process in a
    later one, and a file that crashes only as it ends has no test to blame;
    so those files run once more too, and are isolated one by one if that
    crashes as well. A test over its time limit, or a process out of time,
    needs none of that: it names its own cause.

    A file that ran out of time runs alone when no chunk is left running: its
    one retry should not meet the load that slowed it.

    THE RULE by which an end is behind us (``_describe`` says which kind it
    is; :meth:`_answered` holds the first, :meth:`_ended` the others):

    1. A test was under way (``death["test"]``). That test must be seen, in a
       later process, to run its call and pass. Skipped, failed as expected,
       left out by ``-m`` or not there at all is none of that: the end stays
       UNRESOLVED, and the run is not green. Each end is answered for itself.
    2. No test was under way: the process ended between tests, at collection,
       as it exited, or out of time between two files. No test is owed. What
       had not finished runs again and is settled by whatever a process that
       itself ends cleanly makes of it: a skip is a skip. The end stays in the
       recoveries, its cause unknown. It fails the run only through a rerun
       that dies again or fails.

    3. The last phase before the teardown of the test under way had been
       reported: its call, or a setup that skipped or failed, which no call
       follows. So its teardown was under way (``Results.in_teardown``), and
       takes down what had been set up, call or no call. The test is
       UNRESOLVED and the run is not green, whatever a later run of it shows
       (:meth:`_left_open`).
       pytest tells what the finalizers of a teardown found when all of them
       have ended: one may have failed before the next ended the process. A
       teardown that had found nothing looks the same, so it is red as well.
       Whoever ended the process: the runner, whose time for the whole
       process says nothing of the test it meets, lets a teardown come to its
       end first, and cuts only one that takes longer than a test may
       (:func:`_end_for_time`).
       The test still runs again, and how that came out is told (``retry``:
       None when its file had no run left, or none that came to the test).
       pytest takes down what a module's or the session's tests share in the
       teardown of the last test that used it, so an end in there is that
       test's, also when that one was skipped by its mark. That is meant: some
       test must carry it. An end inside a setup or a call is judged by the
       first rule, one after the teardown was reported by the second.

    A record may be damaged (``Results.damage``): lines of it are not the
    plugin's, and each may have been one that told of a failure. Every other
    line counts, and the rules hold as ever. What the damaged ones said only
    pytest can make up for, with its summary and its exit code
    (:func:`_pytest_said`): then what the record lacks runs again, and no test
    is owed. Without that word a failure may be hidden that nobody can name,
    and the run is not green, whatever runs again (:meth:`_unreadable`).

    A file is an end's cause (``death["cause"]``) when a test of it was under
    way, or, when none was, the first that dies by itself to the last.
    """

    def __init__(self, workers: int, chunk_timeout: float | None, file_timeout: float | None) -> None:
        self.workers = max(1, workers)
        self.chunk_timeout, self.file_timeout = chunk_timeout, file_timeout
        #: Each file's outcomes, from the last process that settled it, and
        #: with every failure an earlier one saw (:meth:`_with_failures`).
        self.settled: dict[Path, collections.Counter] = {}
        #: Per file and test that failed in any process: how often in which
        #: phase, and what else it counted as. No phase: it counts as failed
        #: though no process told of a failure (:meth:`_failed_as`).
        self._failures: dict[Path, dict[str, tuple[collections.Counter, collections.Counter]]] = {}
        #: The files a call of which passed, as the last process settled them;
        #: and those a call of which failed in any process.
        self._passed: set[Path] = set()
        self._failed_calls: set[Path] = set()
        self.failed: list[str] = []
        self.failure_logs: list[str] = []
        self.poison: list[str] = []
        # Full output per poison file, keyed by relative path.
        #
        # It holds the faulthandler stack that Python prints on a fatal signal,
        # and the code used to extract one line from it ("last test line") and
        # discard the rest. For a segfault that discarded part IS the
        # diagnosis, which made every native crash un-actionable from a CI log:
        # on 2026-09-16 tests/test_reply_sink.py was reported as `exit=-11`
        # with nothing to act on. A tail of it is printed with the POISON list.
        self.poison_diag: dict[str, str] = {}
        self.recoveries: list[dict] = []
        #: The recovery of each test whose process ended in its teardown.
        self._open: dict[str, dict] = {}
        #: And of each process whose damaged record may hide a failure.
        self._unread: dict[str, dict] = {}
        self._pool: concurrent.futures.ThreadPoolExecutor | None = None
        self._running: dict[concurrent.futures.Future, Job] = {}
        self._quiet: collections.deque[Job] = collections.deque()

    def totals(self) -> dict[str, int]:
        added: collections.Counter = collections.Counter()
        for counts in self.settled.values():
            added.update(counts)
        return {kind: n for kind, n in added.items() if n}

    # ── running ──────────────────────────────────────────────────────────

    def carry_out(self, plan: list[list[list[Path]]]) -> None:
        """Run *plan* (per chunk, the files of each of its processes) and
        whatever of it has to run again."""
        planned = [f for chunk in plan for piece in chunk for f in piece]
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.workers) as self._pool:
            for idx, pieces in enumerate(plan):
                chain = collections.deque(
                    Job(idx, piece, f"chunk {idx:02d}" + (f", process {n}/{len(pieces)}" if len(pieces) > 1 else ""))
                    for n, piece in enumerate(pieces, 1))
                self._next(chain)
            while self._running or self._quiet:
                if not self._running:
                    # Side by side when there are many, with half the slots left free.
                    for _ in range(min(len(self._quiet), max(1, self.workers // 2))):
                        self._start(self._quiet.popleft())
                done, _ = concurrent.futures.wait(self._running, return_when=concurrent.futures.FIRST_COMPLETED)
                for future in done:
                    job = self._running.pop(future)
                    # The chunk's next process first: a crash costs it nothing.
                    self._next(job.chain)
                    self._ended(job, future.result())
        # The last line against a file that vanishes, whatever the reason.
        for f in planned:
            if f not in self.settled:
                self._poisoned(f, "no result", None, "")
        self.failure_logs.extend(_as_failures({test: f"E   {_one_line(recovery_line(row))}"}) for test, row in {**self._open, **self._unread}.items())

    def _next(self, chain: collections.deque[Job] | None) -> None:
        """Start a chunk's next process; the one before it has ended."""
        if chain:
            job = chain.popleft()
            job.chain = chain
            self._start(job)

    def _start(self, job: Job) -> None:
        assert self._pool is not None
        self._running[self._pool.submit(self._execute, job)] = job

    def _execute(self, job: Job) -> dict:
        budget = (file_timeout_for(job.files[0], self.file_timeout, self.chunk_timeout) if job.alone
                  else chunk_timeout_for(job.files, self.chunk_timeout))
        started = time.monotonic()
        r = run_chunk(job.idx, job.files, budget)
        r["seconds"], r["label"] = time.monotonic() - started, job.label
        _report(r)
        return r

    # ── what a process's end means ───────────────────────────────────────

    def _ended(self, job: Job, r: dict) -> None:
        self._note_failures(r)
        if not needs_recovery(r):
            if job.alone:
                self._ended_alone(job, r)
            self._settle(r, r["files"])
            return
        death = self._describe(r)
        opened = bool(death.get("in_teardown")) and self._left_open(r, death)
        self._show(r, death)
        if "damage" in death and death["reason"] != DAMAGED:
            self._unreadable(death)
        left = self._parts(r, death)[1] if death["reason"] == DAMAGED else r["files"]
        if not left:  # the record has every test of every file: they stand
            if job.alone:
                self._ended_alone(job, r)
        elif job.alone:
            self._died_alone(job, r, death, opened=opened)
        elif death["reason"] == DAMAGED:
            self._broke_off(job, r, left, death)
        elif death["reason"] == DIED:
            self._crashed(job, r, death)
        else:
            self._out_of_time(job, r, death)

    def _note_failures(self, r: dict) -> None:
        """A failure seen once is a failure, whatever a later run of it does."""
        results = r.get("results")
        self._failed_calls.update(f for f in r["files"] if results and results.calls_that("failed", file=name_of(f)))
        if not r["failed"]:
            return
        self.failed.extend(r["failed"])
        files = {name_of(f): f for f in r["files"]}
        damaged = bool(results and results.damage)  # then the summary may have what the record lacks
        for test in {*results.failed, *(r["failed"] if damaged else ())} if results else r["failed"]:
            file = files.get(fast_test_results.file_of(test))
            if file:
                self._failed_as(file, test, results if results and test in results.failed else None)
        # What pytest did not print: all of it when the process died first, and
        # a test that does not exist always.
        unsaid = (results.failed if needs_recovery(r) else results.missing) if results else ()
        if unsaid:
            self.failure_logs.append(_as_failures({test: results.failed[test] for test in unsaid}))
        if not needs_recovery(r) or not unsaid or damaged:
            self.failure_logs.append(r["log"])

    def _failed_as(self, file: Path, test: str, results: fast_test_results.Results | None = None) -> None:
        """*test* failed as *results* say. Each phase that failed in any
        process stays failed (``|`` keeps the most). Its passed call stays
        beside a teardown that failed, as pytest counts the two, until a
        process sees its setup or its call fail. Without *results* nobody told
        of a failure (it is unresolved, or was over its limit): it counts as
        one failed test, unless a process did tell, before or after."""
        known = self._failures.setdefault(file, {})
        before = known.setdefault(test, (collections.Counter(), collections.Counter()))
        if not results:
            return
        phases = results.failed_in[test]
        others = collections.Counter(results.counted_as[test])
        for (outcome, _), number in phases.items():
            others[outcome] -= number
        others = +others
        if before[0]:
            phases = before[0] | phases
            others = (max(before[1], others, key=lambda seen: seen["passed"])
                      if {when for _, when in phases} == {"teardown"} else before[1] & others)
        known[test] = phases, others

    def _left_open(self, r: dict, death: dict) -> bool:
        """The process of *r* ended in a test's teardown (:class:`Suite`, rule
        3): the test is unresolved from here on. One entry holds it, however
        often that happens and whatever else becomes of the test. Whether this
        is the first time: only a run after it is one that ran the test again,
        and until there is one ``retry`` is None."""
        test, file = death["test"], _file_named(death["file"], r["files"])
        if test in self._open:
            return False
        failed = self._seen_to_fail(file)
        self._open[test] = {
            "name": test, "file": death["file"], "test": test, "reason": UNRESOLVED,
            "detail": "its process ended in its teardown, so what the teardown found is unknown: find what ended it there",
            "retry": None, "process": death["process"], "after": _reason(death), "runs": 1, "seconds": death["seconds"],
            **({"failed": failed} if failed else {})}
        self.recoveries.insert(-1, self._open[test])  # the end itself stays the last
        self.failed.append(test)
        if file:
            self._failed_as(file, test)
        return True

    def _unreadable(self, death: dict) -> None:
        """The record of the process that ended so is damaged, and pytest did
        not come to say what failed: a failure may be in there that nobody can
        read, of a test nobody can name."""
        name = f"(the damaged record of {death['process']})"
        self._unread[name] = {
            "name": name, "file": death["file"], "test": None, "reason": UNRESOLVED,
            "detail": "a line that nobody can read may have told of a failure, and the process ended before pytest's summary",
            "process": death["process"], "after": _reason(death), "runs": 1, "seconds": death["seconds"]}
        self.recoveries.insert(-1, self._unread[name])
        self.failed.append(name)

    def _seen_to_fail(self, file: Path | None, *, but: Iterable[str] = ()) -> list[str]:
        """The tests of *file* that failed in any process, *but* those: not the
        ones that only count as failed because their teardown was cut off."""
        assumed = {test for test, row in self._open.items() if test not in row.get("failed", ())}
        return sorted(set(self._failures.get(file, ())).difference(assumed, but))

    def _with_failures(self, file: Path, counts: collections.Counter, results: fast_test_results.Results | None = None,
                       counted: Iterable[str] = ()) -> collections.Counter:
        """*counts* of *file*, from *results*, with what failed in any process,
        phase by phase, as one run that saw all of them would say it. What a
        retry makes of such a test is not counted: one that passes there is one
        failed test, not a passed one, and one that is skipped there loses
        nothing. The failures *counted* are in *counts* already."""
        counts = collections.Counter(counts)
        for test, (phases, others) in self._failures.get(file, {}).items():
            if test in counted:
                continue
            if results:
                counts.subtract(results.counted_as.get(test, {}))
            counts.update(others)
            for (outcome, _), number in (phases or {("failed", None): 1}).items():
                counts[outcome] += number
        return counts

    def _settle(self, r: dict, files: list[Path]) -> None:
        """*files* are done, with what this process says of each. What only
        the summary counts (the thread guard's error) goes to the first."""
        results = r.get("results")
        counts = {f: collections.Counter(results.outcomes.get(name_of(f), {}) if results else {}) for f in files}
        if files and not needs_recovery(r):
            unnamed = collections.Counter(r["counts"])
            for each in counts.values():
                unnamed.subtract(each)
            counts[files[0]].update(+unnamed)
        for f in files:
            (self._passed.add if _call_passed(r, f) else self._passed.discard)(f)
        # Without a record the tally has the failures the log named, if it was taken.
        counted = r["failed"] if not results and not needs_recovery(r) else ()
        self.settled.update({f: self._with_failures(f, each, results, counted) for f, each in counts.items()})

    def _describe(self, r: dict) -> dict:
        """Why the process has to be recovered, as test-recoveries.json tells it."""
        results, code = r.get("results"), r["code"]
        damage = results.damage if results else None
        said = bool(damage) and _pytest_said(r)
        # The process that came to its end was in no test, though the line that said so may be lost.
        test = results.running if results and not said else None
        limit = results.limit if results else PER_TEST_LIMIT
        ran = r.get("ran", 0.0)
        # pytest-timeout's thread method ends the process with exit 1, no
        # summary, and a banner -- which a test may print too, so the clock
        # decides wherever there is one (it started a moment before ours).
        over = code == 1 and not r["counts"] and (
            (test is not None and limit is not None and ran >= limit - 1) if results
            else "+ Timeout +" in (r["log"] or ""))
        if isinstance(code, OutOfTime):
            reason, detail = TIMED_OUT, f"out of its {r.get('budget', 0):.0f} s"
        elif over:
            reason, detail = OVER_LIMIT, f"a test ran longer than its {limit:g} s, which ended the whole process"
        elif is_crash(code):
            reason, detail = DIED, "crashed"
        elif r["counts"]:
            reason, detail = DIED, "ended before its last test"
        else:
            reason, detail = DIED, "produced no parseable test tally"
        # The last file reached is context, not the cause: a process can die
        # as it exits, or between two files. A test over its limit was under way.
        reached = (results.last_file if results else last_file_reached(r["log"] or "")) or None
        found = _file_named(None if said else results.busy_with() if results else reached if over else None, r["files"])
        file = name_of(found) if found else None
        in_teardown = bool(results) and results.in_teardown and not said
        if in_teardown:
            detail += ", in the test's teardown"
            if getattr(code, "waited", 0.0):
                detail += f", which did not end in the {code.waited:.0f} s more it was given"
        if damage:
            where = f"its record {damage['file']} is damaged at line {damage['line']}"
            reason, detail = (DAMAGED, where) if said else (reason, f"{detail}; {where}")
        death = {"name": test or file or _label(r), "reason": reason, "detail": detail,
                 "file": file, "test": test, "cause": file if test else None, "last_file": reached,
                 "process": _label(r), "exit_code": code,
                 "ended_by": BY_RUNNER if getattr(code, "alive", False) else BY_LIMIT if over else BY_ITSELF,
                 "seconds": round(r.get("seconds", 0.0), 1), "files": len(r["files"]), "kept": 0, "run_again": [],
                 "alone": {}}
        if in_teardown:
            death["in_teardown"] = True
        if over:
            death["limit_seconds"] = limit
        if damage:
            death["damage"] = damage
        if test:
            death["test_seconds"] = round(ran, 1)
        if r["failed"]:
            death["failed"] = list(r["failed"])
        self.recoveries.append(death)
        return death

    def _show(self, r: dict, death: dict) -> None:
        # Name the actual reason. These arrive here for different causes and
        # need different first hypotheses, and calling all of them
        # "crashed/timed out" sent a 2026-09-20 audit to the wrong diagnosis:
        # it read the label and reported that ORDINARY test failures were
        # being mislabelled as crashes. They are not — an exit-1 process whose
        # tally parsed is reported as `OK` (exit 1 is a benign code) and is
        # never retried.
        why = death["detail"] if death["reason"] == DIED else death["reason"]
        why += f": {death['detail']}" if death["reason"] == DAMAGED else ""
        was_in = f", in {death['name']}" if death["file"] else ""
        with _PRINT_LOCK:
            _safe_print(f"[fast-test] {_label(r)} {why} (exit={r['code']}){was_in}")
            for line in evidence_of(death["damage"]) if "damage" in death else ():
                _safe_print(f"[fast-test]   {line}")
            # Show WHY. The chunk's own log was captured and then dropped on the
            # floor, so "crashed/timed out (exit=1)" arrived with no evidence
            # whatsoever (2026-09-16). `--timeout-method=thread` (pyproject
            # addopts) dumps EVERY thread's stack before killing the process —
            # that dump is the whole diagnosis for a hang, and 25 lines kept
            # only the last thread of it.
            tail = [ln for ln in (r["log"] or "").splitlines() if ln.strip()][-_HANG_DUMP_LINES:]
            _safe_print(f"[fast-test] --- {_label(r)}: last {_HANG_DUMP_LINES} lines ---" if tail
                  else f"[fast-test] --- {_label(r)} produced NO output at all ---")
            for line in tail:
                _safe_print(f"  | {line}")

    # ── what runs again ──────────────────────────────────────────────────

    def _parts(self, r: dict, death: dict) -> tuple[list[Path], list[Path], Path | None]:
        """What the process finished (which stands), what it did not, and the
        file it was in, with a test or collecting it."""
        results = r.get("results")
        finished = [f for f in r["files"] if results and results.finished(name_of(f))]
        self._settle(r, finished)
        left = [f for f in r["files"] if f not in finished]
        suspect = _file_named(death["file"], r["files"])
        death["kept"] = len(finished)
        return finished, left, suspect

    def _alone(self, job: Job, file: Path, death: dict, *, suspect: bool, quiet: bool = False,
               confirm: list[Path] | None = None) -> None:
        owed = suspect and death["test"]
        again = Job(job.idx, [file], f"{name_of(file)} alone", alone=True, crashes=job.crashes + 1,
                    answers=[death] if owed else [], beside=[] if owed else [death], confirm=confirm)
        self._again(death, [file])
        if quiet:
            self._quiet.append(again)
        else:
            self._start(again)

    def _again(self, death: dict, files: list[Path]) -> None:
        """*files* run again because of *death*: what it finished of them is
        not kept, but settled anew."""
        death["run_again"] = list(dict.fromkeys([*death["run_again"], *map(name_of, files)]))
        death["kept"] = death["files"] - len(death["run_again"])

    def _group(self, job: Job, files: list[Path], death: dict, pieces: int, *, crashes: int) -> None:
        """*files* again, as *pieces* processes side by side."""
        parts = chunk_by_duration(files, pieces) if files else []
        for n, part in enumerate(parts, 1):
            self._again(death, part)
            self._start(Job(job.idx, part, f"{job.label}, part {n}/{len(parts)}", crashes=crashes))

    def _idle_pieces(self, files: list[Path]) -> int:
        """As many processes as there are free slots, while each is worth one."""
        return max(1, min(self.workers - len(self._running), len(files) // _FILES_WORTH_A_PROCESS))

    def _out_of_time(self, job: Job, r: dict, death: dict) -> None:
        """A test over its limit names itself: it runs alone, the rest beside.
        A process over its budget is not a crash: the same work in one process
        under the same budget runs out again (see split_for_retry)."""
        finished, left, suspect = self._parts(r, death)
        if len(r["files"]) == 1:
            self._alone(job, r["files"][0], death, suspect=True, quiet=True)
            return
        if not left:
            # Every test ended and the process did not. Which file keeps it
            # from exiting shows only by running them apart.
            left, suspect = finished, None
            death["detail"], death["kept"] = death["detail"] + " after its last test", 0
        rest = [f for f in left if f != suspect]
        if death["reason"] == OVER_LIMIT and suspect:
            pieces = self._idle_pieces(rest)
        else:
            pieces = len(split_for_retry(rest, self.workers)) if rest else 0
            _safe_print(f"[fast-test] {_label(r)} ran out of time — {death['kept']} files stand; "
                  f"re-running {len(rest)} as {pieces} parallel pieces" + (" and one alone" if suspect else ""))
        if suspect:
            self._alone(job, suspect, death, suspect=True, quiet=True)
        self._group(job, rest, death, pieces, crashes=job.crashes)

    def _broke_off(self, job: Job, r: dict, left: list[Path], death: dict) -> None:
        """pytest came to its end and the record lacks something of the files
        *left*: those run again, and each alone when that happens again."""
        if job.crashes or len(r["files"]) == 1:
            for f in left:
                self._alone(job, f, death, suspect=False)
        else:
            self._group(job, left, death, self._idle_pieces(left), crashes=job.crashes + 1)

    def _crashed(self, job: Job, r: dict, death: dict) -> None:
        """The file it died in alone, and the rest as one process. Falling
        straight to one process per file costs ~160 of them to isolate a
        single crash; it is what is left when nothing says where to look, or
        when a second crash says it was not there. The last file reached is
        where to look first, and no more than that."""
        finished, left, suspect = self._parts(r, death)
        first = suspect or _file_named(death["last_file"], r["files"])
        if first is None or job.crashes or len(r["files"]) == 1:
            _safe_print(f"[fast-test] {_label(r)}: running its {len(r['files'])} file(s) again, each alone")
            for f in r["files"]:
                self._alone(job, f, death, suspect=f == suspect)
            return
        rest = [f for f in left if f != first]
        _safe_print(f"[fast-test] {_label(r)} died " + (f"in {name_of(first)}" if death["test"] else
              f"with no test under way, {name_of(first)} the last file reached") + " — it runs again alone, and "
              f"{len(rest)} unfinished file(s) beside it; {len(finished)} had finished")
        self._alone(job, first, death, suspect=True, confirm=[f for f in finished if f != first])
        self._group(job, rest, death, self._idle_pieces(rest), crashes=job.crashes + 1)

    def _ended_alone(self, job: Job, r: dict) -> None:
        """A file ran to its end by itself: what that shows of the ends that
        led here."""
        file = job.files[0]
        for death in job.beside:
            death["alone"][name_of(file)] = _came_out_alone(r)
        self._answered(job, r, last=True)
        if job.confirm:
            death = [*job.beside, *job.answers][0]
            _safe_print(f"[fast-test] {name_of(file)} does not crash alone — running the {len(job.confirm)} files "
                  f"{death['process']} had finished once more")
            self._group(job, job.confirm, death, self._idle_pieces(job.confirm), crashes=job.crashes)

    def _answered(self, job: Job, r: dict, *, last: bool) -> list[dict]:
        """What *r*, a process over this one file, shows of each end the file
        has to answer for (:class:`Suite`, rule 1); those still open. The
        *last* process closes them all: what it does not show stays unresolved."""
        file, results = job.files[0], r.get("results")
        open_ends: list[dict] = []
        ends: dict[str, list[dict]] = {}  # it may have come in the same test twice: one answer
        for death in job.answers:
            ends.setdefault(death["test"], []).append(death)
        for test, (death, *more) in ends.items():
            if results and results.running == test:
                continue  # it is what *r* died in: an end of its own
            if test in r["failed"]:
                reason = FAILED_ALONE
            elif _call_passed(r, file, test):
                reason = PASSED_ALONE
            elif last:
                reason = UNRESOLVED
            else:
                open_ends += [death, *more]
                continue
            shown = {"runs": job.attempt + 1, "seconds": round(r.get("seconds", 0.0), 1)}
            if test in self._open:
                if reason != UNRESOLVED or not results or test in results.counted_as:  # it came to that test
                    self._open[test].update(retry=reason, **shown)
                continue
            before = self._seen_to_fail(file, but=r["failed"])
            item = {"name": test, "file": name_of(file), "test": test, "reason": reason, "process": death["process"],
                    "after": _reason(death), **shown, **({"failed": before} if before else {})}
            self.recoveries.append(item)
            if reason == UNRESOLVED:
                self.failed.append(test)
                self.failure_logs.append(_as_failures({test: f"E   {_one_line(recovery_line(item))}"}))
                self._failed_as(file, test)
        return open_ends

    def ran_something(self) -> bool:
        """Whether a test of the run ran, as :meth:`ran_nothing` means it."""
        return bool(self._passed or self._failed_calls)

    def ran_nothing(self) -> dict[str, dict[str, int]]:
        """The files of which no test ran, with what became of their tests:
        this run says nothing about them. A test ran when its call came to a
        result, passed or failed: an expected failure ran. One that was
        skipped, also by itself, or whose setup failed did not. A file nobody
        could run to its end is poison, and told as that."""
        return {name_of(f): {kind: max(0, counts[kind]) for kind in ("skipped", "deselected")}
                for f, counts in sorted(self.settled.items())
                if f not in self._passed | self._failed_calls and str(f.relative_to(REPO)) not in self.poison_diag}

    def _died_alone(self, job: Job, r: dict, death: dict, *, opened: bool) -> None:
        file, results = job.files[0], r.get("results")
        again = death["reason"] in (DIED, DAMAGED) and job.attempt == 1
        self.recoveries.pop()  # the end just described: after the answers to those before it
        open_ends = self._answered(job, r, last=not again)
        if again:
            # One extra chance for the crash class: the native-lib
            # segfaults are INTERMITTENT — a file that crashed standalone
            # often passes an immediate rerun (observed with
            # tests/test_mcp_bridge.py). Only a second consecutive crash
            # is declared POISON (deep-audit 2026-08-19 CI triage).
            self.recoveries.append(death)
            self._again(death, [file])
            before = [d for d in job.answers if d["test"] == death["test"]]
            self._start(Job(job.idx, job.files, f"{job.label}, again", alone=True, attempt=2, crashes=job.crashes,
                            answers=[*open_ends, *before, *([death] if death["test"] else [])],
                            beside=[*job.beside, *([] if death["test"] else [death])], confirm=job.confirm))
            return
        # By itself, and to the last: told as this file's outcome, and the cause
        # of the end that led here, if nothing had said so.
        for led_here in job.beside:
            led_here["alone"][name_of(file)] = DAMAGED if death["reason"] == DAMAGED else "died"
            led_here["cause"] = led_here["cause"] or name_of(file)  # its own test's file, if it came in one
        if death["test"] in self._open:  # it has its entry, and one is enough
            if not opened:  # by this very end: then nothing ran the test again
                self._open[death["test"]].update(retry=FAILED_ALONE, runs=job.attempt + 1, seconds=death["seconds"])
            self.recoveries.append(death)
        elif death["test"] and all(death["test"] != before["test"] for before in job.answers):
            self.recoveries.append(death)  # its first end: it did not fail *again*
        else:
            self.recoveries.append({**death, "file": name_of(file), "name": death["test"] or name_of(file),
                                    "reason": FAILED_ALONE, "after": _reason(death), "runs": job.attempt + 1})
        if death["reason"] == OVER_LIMIT:
            # Its one retry is spent, and which test it is is known: a failure
            # like any other, not a file nobody can run.
            self.failed.append(death["test"] or name_of(file))
            self._failed_as(file, death["test"] or name_of(file))  # once, had it failed before its limit too
            self._settle(r, [file])
            return
        log = r["log"]
        if death["reason"] == TIMED_OUT and not (results and results.running):
            # Nothing says WHICH test hangs: rerun verbosely with a short
            # per-test timeout — the last line naming a test is the
            # best suspect (deep-audit 2026-08-19 CI triage).
            with tempfile.TemporaryDirectory(prefix="kazma-results-", ignore_cleanup_errors=True) as folder:
                _, log = run_pytest([*pytest_args([file], Path(folder), 20), "-v"],
                                    # The file's own budget: with 120 s the "last test line"
                                    # named whatever ran at 120 s, a hang or not.
                                    file_timeout_for(file, self.file_timeout, self.chunk_timeout))
        what = "hang" if death["reason"] == TIMED_OUT else f"exit={r['code']}, twice alone" + (
            ", its record damaged" if death["reason"] == DAMAGED else "")
        self._poisoned(file, what, results, log)

    def _poisoned(self, file: Path, what: str, results: fast_test_results.Results | None, log: str) -> None:
        last = (results.running if results else None) or next(
            (ln.strip() for ln in reversed(log.splitlines()) if "::" in ln), "unknown")
        self.poison.append(f"{file.relative_to(REPO)} ({what}; last test line: {last})")
        self.poison_diag[str(file.relative_to(REPO))] = log
        # No part of it counts but what failed.
        self.settled[file] = self._with_failures(file, collections.Counter())


# ── What was recovered is always said ─────────────────────────────────────
#
# "An unreliable test gets one retry, and is always reported" (the owner's
# rule). The retry was silent: 4 of 15 full runs had a shard of 27 to 38
# minutes for a test over its limit, and each looked like a clean green one.

#: The file the recoveries are written to, beside the durations file. CI
#: uploads it, and scripts/ci_delivery.py puts it in the pull request's report.
RECOVERIES_NAME = "test-recoveries.json"

#: GitHub shows ten warnings of one step.
_MOST_ANNOTATIONS = 10


def recovered_in_short(recoveries: list[dict]) -> str:
    """For the totals line, which is all ``scripts/prepush.py`` shows of a pass."""
    if not recoveries:
        return ""
    alone = sum(1 for item in recoveries if item["reason"] == PASSED_ALONE)
    unresolved = sum(1 for item in recoveries if item["reason"] == UNRESOLVED)
    deaths = [item for item in recoveries if "exit_code" in item]
    damaged = sum(1 for item in deaths if "damage" in item)
    early = [item for item in deaths if DAMAGED not in (item["reason"], item.get("after"))]
    unknown = sum(1 for item in early if not item["cause"])
    return (f"; NOT CLEAN: {len(early)} process(es) ended early, "
            + (f"{damaged} left a damaged record, " if damaged else "") + f"{alone} passed only when run again alone"
            + (f", {unknown} of unknown cause" if unknown else "") + (f", {unresolved} unresolved" if unresolved else ""))


def _reason(item: dict) -> str:
    return item["reason"] + (f" of {item['limit_seconds']:g} s" if "limit_seconds" in item else "")


#: Failed tests one line names; the file has them all.
_MOST_NAMED = 5


def _failed_before(item: dict) -> str:
    """What failed before the end, which no retry takes back."""
    tests = item.get("failed", [])
    more = f" and {len(tests) - _MOST_NAMED} more" if len(tests) > _MOST_NAMED else ""
    stays = "stay" if len(tests) > 1 else "stays"
    return f"; {', '.join(tests[:_MOST_NAMED])}{more} had failed before that, and {stays} failed" if tests else ""


def _as_failures(errors: dict[str, str]) -> str:
    """The error of each test, as pytest's summary would tell it (:func:`_failure_digest` reads it)."""
    return "\n".join(["=== FAILURES ===", *(f"_____ {_one_line(test)} _____\n{error}" for test, error in errors.items())])


def recovery_line(item: dict) -> str:
    """One recovery in words."""
    return _what_ran_again(item) + _failed_before(item)


#: Which of the words below are said of a test whose teardown was cut off.
_LEFT_OPEN = "left open"
#: And which of a process whose damaged record may hide a failure.
_UNREAD = "unread"

#: What is said of a test that ran again, by its reason. scripts/prepush.py
#: knows by these words, after a test's name, that the runner has judged it.
_AFTER_A_RETRY = {
    PASSED_ALONE: "passed only when run again alone",
    FAILED_ALONE: "failed again when run alone",
    UNRESOLVED: "was not seen to pass when run again (skipped, an expected failure, or not run), which clears nothing",
    _LEFT_OPEN: "lost its process in its teardown, and what the teardown found is unknown",
    _UNREAD: "may hold a failure that nobody can read, as the process ended before pytest's summary, and no later run clears that",
}

#: And of how the run alone of such a test came out.
_CLEARS_NOTHING = {
    PASSED_ALONE: "run again alone, it passed, which clears nothing",
    FAILED_ALONE: "run again alone, it failed again",
    UNRESOLVED: "run again, it was not seen to pass",
    None: "it did not run again",
}


def _what_ran_again(item: dict) -> str:
    if item["reason"] in _AFTER_A_RETRY:
        if item["reason"] == UNRESOLVED and item["test"] is None:
            return f"{item['name']} {_AFTER_A_RETRY[_UNREAD]} ({item['after']})"
        when = "again" if "exit_code" in item else "before"
        said, retry = _AFTER_A_RETRY[item["reason"]], ""
        if "retry" in item:
            said, retry = _AFTER_A_RETRY[_LEFT_OPEN], f"{_CLEARS_NOTHING[item['retry']]}; "
        run = f"run {item['runs']}; " if item.get("retry", "") is not None else ""
        return f"{item['name']} {said} ({retry}{run}{when}: {item['after']}, in {item['process']})"
    text = f"{item['process']} {_reason(item)} (exit={item['exit_code']}, {item['seconds']:.0f} s): {item['detail']}"
    if item["reason"] == DAMAGED:
        pass  # the process came to its end
    elif item["test"]:
        text += f"; running {item['test']} for {item['test_seconds']:.0f} s"
    else:
        text += "; no test was under way"
        text += (f" ({item['file']} was being collected)" if item["file"] else
                 f" ({item['last_file']} was the last file reached)" if item["last_file"] else "")
        text += f", and {item['cause']} then died alone too" if item["cause"] else ", so what ended it is not known"
    kept = f"; the results of {item['kept']} finished files kept" if item["kept"] else ""
    return f"{text}{kept}; {len(item['run_again'])} of {item['files']} files run again"


def _escaped(text: str) -> str:
    for char, code in (("%", "%25"), ("\r", "%0D"), ("\n", "%0A")):
        text = text.replace(char, code)
    return text


def _annotation(item: dict) -> str:
    """A GitHub warning; what a name could end or split is escaped."""
    text = _escaped(f"{item['reason']}: {recovery_line(item)}")
    file = _escaped(str(item["file"] or "")).replace(":", "%3A").replace(",", "%2C")
    return f"::warning {f'file={file},' if file else ''}title=Unreliable test run::{text}"


def report_ran_nothing(ran_nothing: dict[str, dict[str, int]], files: int, *, named: bool) -> None:
    """Name each file of which no test's call passed or failed: green or not,
    this run did not check it. One warning on GitHub holds them all, and only for
    named files: a whole run has the same ones every time (what needs a
    database, Windows or a browser), and other jobs run those."""
    if not ran_nothing:
        return
    lines = [f"{name} ({n['skipped']} skipped, {n['deselected']} deselected)" for name, n in ran_nothing.items()]
    _safe_print(f"\n[fast-test] RAN NOTHING: {len(lines)} of {files} file(s), no test passed or failed:")
    for line in lines:
        _safe_print(f"  ran nothing: {line}")
    if named and os.environ.get("GITHUB_ACTIONS") == "true":
        _safe_print("::warning title=Test files that ran nothing::"
                    + _escaped(f"{len(lines)} of {files} file(s) are not checked by this run: {', '.join(lines)}"))


def report_folder(durations_json: Path | None) -> Path | str | None:
    """Where what a run leaves behind for CI is written."""
    return durations_json.parent if durations_json else os.environ.get("RUNNER_TEMP")


def report_recoveries(recoveries: list[dict], durations_json: Path | None, shard: tuple[int, int] | None,
                      code: int) -> None:
    """Say everything that ran again: here, on GitHub, and in a file."""
    folder = report_folder(durations_json)
    path = ci_shards.contained(Path(folder) / RECOVERIES_NAME) if folder else None
    if not recoveries:
        if path:
            path.unlink(missing_ok=True)  # an earlier run's
        return
    # What a person has to act on first: GitHub shows the first ten.
    ordered = sorted(recoveries, key=lambda item: item["reason"] not in _AFTER_A_RETRY)
    lines = [recovery_line(item) for item in ordered]
    _safe_print(f"\n[fast-test] NOT CLEAN: {len(lines)} thing(s) went wrong and ran again:")
    for line in lines:
        _safe_print(f"  {line}")
    for item in ordered:
        for name in item.get("run_again", []):
            alone = item["alone"].get(name)
            _safe_print(f"  ran again: {name}  ({item['process']}{f'; alone: {alone}' if alone else ''})")
    if any(item.get("kept") and item["reason"] != DAMAGED for item in ordered):
        _safe_print("  (a process that ended early never reached its end-of-run check for threads left running)")
    if os.environ.get("GITHUB_ACTIONS") == "true":
        for item in ordered[:_MOST_ANNOTATIONS - 1]:  # one is left for report_ran_nothing
            _safe_print(_annotation(item))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        title = f"Tests, shard {shard[0]} of {shard[1]}" if shard else "Tests"
        body = "".join(f"- {_one_line(line).replace('<', '&lt;')}\n" for line in lines)
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8", newline="\n") as out:
            out.write(f"### {title}: {'passed, not clean' if code == 0 else 'failed'}\n\n{body}\n")
    if path:
        path.write_text(json.dumps({"schema_version": 1, "shard": f"{shard[0]}/{shard[1]}" if shard else None,
                                    "exit_code": code, "recoveries": ordered}, indent=1) + "\n",
                        encoding="utf-8", newline="\n")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--chunks", type=int, default=None,
                    help="independent pytest processes (default: one per core in use, at most %d)"
                         % DEFAULT_MAX_CHUNKS)
    ap.add_argument("--cores", type=int, default=None,
                    help="use at most this many CPU cores, 0 for all (default: the machine's "
                         "schedule in the main checkout's .kazma/fast_test.json, else all)")
    ap.add_argument("--chunk-timeout", type=float, default=None,
                    help="seconds per pytest process (default: %g times what its files took on CI, "
                         "at least %.0f s)" % (_MEASURED_FACTOR, _MIN_CHUNK_TIMEOUT))
    ap.add_argument("--files-per-process", type=int, default=DEFAULT_FILES_PER_PROCESS,
                    help="most test files one pytest process runs: a chunk runs its files as "
                         "consecutive processes of at most this many, one after another, so no "
                         f"process lives long enough to grow without bound (default: "
                         f"{DEFAULT_FILES_PER_PROCESS}; 0: the whole chunk in one process)")
    ap.add_argument("--file-timeout", type=float, default=None,
                    help="seconds for one file run alone during poison-file retry "
                         "(default: a one-file chunk's budget)")
    ap.add_argument("--foreground", action="store_true",
                    help="run pytest at normal priority (default: below a normal program, "
                         "so a run never starves a Kazma server on the same machine)")
    ap.add_argument("--shard", type=ci_shards.parse_shard, default=None, metavar="K/N",
                    help="run only shard K of N of the suite (scripts/ci_shards.py decides which files)")
    ap.add_argument("--files-from", type=Path, default=None, metavar="FILE",
                    help="run only what FILE names, one a line: a test file's repository path, or a "
                         "test's pytest id (tests/test_a.py::test_b, tests/test_a.py::TestC::test_d)")
    ap.add_argument("--durations-json", type=Path, default=None, metavar="FILE",
                    help=f"write the seconds each test file took to FILE, and under ran_nothing the files of "
                         f"which no test passed or failed (and {RECOVERIES_NAME} beside it)")
    ap.add_argument("--results-dir", type=Path, default=None, metavar="FOLDER",
                    help="write each process's results to FOLDER as its tests end, and leave them there")
    ap.add_argument("--list", action="store_true", help="print the test files of the run, and run nothing")
    args = ap.parse_args()
    if args.shard and args.files_from:
        ap.error("--shard and --files-from are two answers to one question")
    if args.files_per_process < 0:
        ap.error("--files-per-process must be 0 (one process per chunk) or more")
    global BACKGROUND, THREADS_PER_PROCESS, BUDGET_FACTOR, DURATIONS, CHOSEN, RESULTS_DIR, DAMAGED_DIR
    CHOSEN = {}
    if args.files_from:
        files, CHOSEN = named_in(args.files_from)
    else:
        files = discover_test_files()
    if args.shard:
        by_name = {name_of(f): f for f in files}
        which, count = args.shard
        files = [by_name[name] for name in ci_shards.assign(by_name, count, "unit")[which - 1]]
    if args.list:
        for f in files:
            for name in CHOSEN.get(f) or [name_of(f)]:
                _safe_print(name)
        return 0
    if not files:
        _safe_print("[fast-test] no test files")
        return 2
    DURATIONS = {} if args.durations_json else None
    if args.durations_json:  # an earlier run's says nothing of this one, should this one be ended
        for stale in (args.durations_json, args.durations_json.parent / RECOVERIES_NAME):
            ci_shards.contained(stale).unlink(missing_ok=True)
        for stale in ci_shards.contained(args.durations_json.parent).glob(f"{DAMAGED_PREFIX}kazma-results-*.jsonl"):
            stale.unlink(missing_ok=True)
    DAMAGED_DIR = ci_shards.contained(Path(report_folder(args.durations_json) or tempfile.gettempdir()))
    RESULTS_DIR = ci_shards.contained(args.results_dir) if args.results_dir else None
    if RESULTS_DIR:
        RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    BACKGROUND = not args.foreground
    cpus = os.cpu_count() or 4
    if args.cores is not None:
        cores, why = (args.cores if 0 < args.cores < cpus else cpus), "--cores"
    else:
        cores, why = scheduled_cores(read_schedule(), cpus)
    if cores < cpus:
        if limit_to_cores(cores):
            BUDGET_FACTOR = budget_factor(cores, cpus)
            _safe_print(f"[fast-test] using {cores} of {cpus} cores: {why}")
        else:
            _safe_print(f"[fast-test] could not hold the run to {cores} cores; using all {cpus}")
            cores = cpus
    elif why:
        _safe_print(f"[fast-test] {why}")
    if args.chunks is None:
        args.chunks = default_chunk_count(cores)
    THREADS_PER_PROCESS = max(1, cores // max(1, args.chunks))

    removed = remove_ended_run_folders()
    if removed:
        _safe_print(f"[fast-test] removed {removed} run folder(s) earlier runs left")
    balanced = args.shard or args.files_from
    chunks = chunk_by_duration(files, args.chunks) if balanced else chunk_files(files, args.chunks)
    plan = [split_into_pieces(c, args.files_per_process) for c in chunks]
    processes = sum(len(p) for p in plan)
    budgets = [chunk_timeout_for(piece, args.chunk_timeout) for p in plan for piece in p]
    each = (f"at most {args.files_per_process} files each, one after another in its chunk"
            if processes > len(chunks) else "one per chunk")
    partly = f" ({len(CHOSEN)} of them only the {sum(map(len, CHOSEN.values()))} tests chosen)" if CHOSEN else ""
    _safe_print(f"[fast-test] {len(files)} test files{partly} in {len(chunks)} chunks "
          f"({args.chunks} requested): {processes} pytest processes ({each}), "
          f"timeout {min(budgets):.0f}-{max(budgets):.0f} s/process")
    t0 = time.time()
    suite = Suite(args.chunks, args.chunk_timeout, args.file_timeout)
    suite.carry_out(plan)
    totals, all_failed, poison = suite.totals(), suite.failed, suite.poison

    wall = time.time() - t0
    _safe_print(f"\n[fast-test] TOTALS in {wall:.0f}s: " +
          ", ".join(f"{v} {k}" for k, v in sorted(totals.items())) + recovered_in_short(suite.recoveries))
    if all_failed:
        _safe_print(f"\n[fast-test] {len(set(all_failed))} failing tests:")
        for t in sorted(set(all_failed)):
            _safe_print(f"  FAILED {t}")
        # Per-log digest budget: a single verbose diff (e.g. a full manifest
        # comparison) previously ate the whole global cap and starved the
        # other chunks' tracebacks (deep-audit 2026-08-19 CI triage).
        digest = "\n\n".join(
            _failure_digest(log, limit=3000) for log in suite.failure_logs
        ).strip()
        _safe_print("\n[fast-test] failure tracebacks (per-chunk FAILURES sections):")
        payload = digest or "(no FAILURES/ERRORS section parsed — see chunk logs)"
        _print_tracebacks(payload[:24000])
    if poison:
        _safe_print(f"\n[fast-test] POISON files (crash/hang even standalone):")
        for p in poison:
            _safe_print(f"  POISON {p}")
        # Tail of each poison file's diagnostic rerun. For a segfault this is
        # the faulthandler stack — the only thing that makes `exit=-11`
        # actionable from a CI log (2026-09-16). Bounded so a chatty hang
        # cannot flood the run log.
        for rel, diag in suite.poison_diag.items():
            tail = [ln for ln in diag.splitlines() if ln.strip()][-_HANG_DUMP_LINES:]
            if not tail:
                continue
            _safe_print(f"\n[fast-test] --- {rel}: last {_HANG_DUMP_LINES} lines of its last run ---")
            for ln in tail:
                _safe_print(f"  | {ln}")
    ran_nothing = suite.ran_nothing()
    if args.durations_json:
        ci_shards.write_durations(args.durations_json, "unit", DURATIONS or {}, ran_nothing=ran_nothing)
    code = suite_exit_code(totals, failed=all_failed, poison=poison, named_files=bool(args.files_from),
                           ran=suite.ran_something())
    report_recoveries(suite.recoveries, args.durations_json, args.shard, code)
    passed = int(totals.get("passed", 0) or 0)
    if code == 2:
        _safe_print(
            f"\n[fast-test] suite ran no tests "
            f"(passed={passed} < MIN_EXPECTED={1 if args.files_from else MIN_EXPECTED_PASSED})"
            + (": no test passed or failed, so nothing was checked" if not suite.ran_something() else "")
        )
    report_ran_nothing(ran_nothing, len(files), named=bool(args.files_from))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
