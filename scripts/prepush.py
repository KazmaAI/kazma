#!/usr/bin/env python
"""The check before a push: two minutes at most. CI judges the rest.

No options: Ruff, the changelog entry CI asks for, and the tests part. That
part takes, while they fit its budget (``--near-minutes``, measured minutes of
one process): the changed tests, the tests a path rule adds and the tests near
the change, whole; then the functions that read a changed file, and of the
files measured short those that read the checkout or a register
(``gate_scan.py``). What does not fit is left to CI, and said. The part is
stopped after :data:`CHECK_SECONDS`: a test that failed by then fails the
check, and what had not run is CI's. Bandit and the README checks are CI's
too (``--only bandit,readme``). The plan of CI's jobs is :func:`pr_plan`.

Use --only to select tests, linux, browser, ruff, bandit or readme.
Linux runs the PR unit plan on Docker Desktop. --whole runs the entire Linux suite.
Browser runs nearby files unless --all-browsers is explicit.
Each part logs under .pytest-tmp/prepush/.
Quiet (2026-12-02, the owner: "any pre-push and tests should be performed
with less pc resources"). The machine's one setting -- the MAIN checkout's
``.kazma/fast_test.json``, read through ``fast_test``'s own functions, so a
worktree obeys it too -- or ``--cores N`` holds the whole run to C cores
(``--cores 0``: every core, whatever the setting says). This process, and so
every pytest, server and browser it starts, is held to ``max(2, C // 2)``
of them (its CPU affinity); the Linux container gets the rest as its
``--cpus`` (at least one). A part runs no more processes than its cores, and
the budgets that assume the whole machine grow as ``fast_test``'s do
(``fast_test.budget_factor``). With no setting, or outside its hours,
nothing changes. See :class:`Quiet`.

Examples::

    python scripts/prepush.py
    python scripts/prepush.py --list
    python scripts/prepush.py --only tests,browser --near
    python scripts/prepush.py --only linux
    python scripts/prepush.py --whole
"""
from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import functools
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple
from urllib.parse import urlsplit, urlunsplit

REPO = Path(__file__).resolve().parent.parent
if str(REPO / "scripts") not in sys.path:
    sys.path.append(str(REPO / "scripts"))

import gate_scan  # noqa: E402
import wt_pytest  # noqa: E402

if TYPE_CHECKING:
    from fast_test_results import Results

PACKAGES = wt_pytest.PACKAGES
PARTS = ("tests", "linux", "browser", "ruff", "bandit", "readme")
LOG_DIR = REPO / ".pytest-tmp" / "prepush"

#: The check's parts; the changelog entry is checked beside them. The others run by name (``--only``).
DEFAULT_PARTS = ("tests", "ruff")
#: The tests part is ended after this many seconds: the whole check takes two minutes (the owner, 25 Dec 2026).
CHECK_SECONDS = 90.0
#: What starting one test file costs beside its tests, in the budget's seconds.
FILE_SECONDS = 1.0
#: A file measured longer than this (CI seconds) is CI's: one process runs it, and it alone would reach the limit.
LONG_FILE_SECONDS = 45.0

#: How many at a time, measured on this machine (32 logical cores, 31 GB):
#: docs/agents/testing-2-full-suite.md has the numbers. ``sized`` takes them
#: down when less memory is free: a run must not push the live install, or
#: whatever else is open, into the page file.
TEST_PROCESSES = 8
BROWSER_PROCESSES = 8
LINUX_PROCESSES = 8
LINUX_WHOLE_PROCESSES = 14
#: The Linux container's ``--cpus`` when nothing holds the run (:class:`Quiet`).
LINUX_CPUS = 18

#: Budgets, in seconds, that assume the whole machine: one browser test, one
#: browser process, the tests part, preparing the container, the Linux run
#: and the container's own life (a little longer), one of CI's quick
#: commands. A run held to fewer cores grows each by ``fast_test.budget_factor``.
E2E_TEST_TIMEOUT = 600
E2E_PROCESS_TIMEOUT = 1800


LINUX_PREPARE_TIMEOUT = 600
LINUX_RUN_TIMEOUT = 5000
LINUX_LIFETIME = 5400
COMMAND_TIMEOUT = 1200

#: A browser file longer than this (measured seconds) runs as several pytest
#: processes, its tests dealt among them: one file of nine minutes decided how
#: long the whole part took.
SPLIT_BROWSER_SECONDS, SPLIT_BROWSER_WAYS = 200.0, 4

#: Memory, in GB: what one pytest process takes here, one browser file (its
#: server and its Chromium), one pytest process in the container (and the
#: container's files, which are in memory too), and what is left free.
TEST_GB, BROWSER_GB, LINUX_GB, LINUX_FILES_GB, LEFT_FREE_GB = 0.9, 0.8, 0.8, 2.0, 2.0

#: What the tests part chooses: this many measured minutes of one process (CI's, so a held run chooses the same).
NEAR_MINUTES = 4.0

#: Rule checks run of the files measured no longer than this (CI seconds).
QUICK_GATE_SECONDS = 3.0

IMAGE = "kazma-prepush"
DESKTOP_CONTEXT = "desktop-linux"

#: The run's source and temporary files are in memory: every SQLite commit
#: waits for the disk, and on Docker's overlay that held a container to one
#: of its twelve CPUs (27 files took 423-583 s; with these, 35-275 s).
LINUX_TMPFS = ("/tmp:exec,size=4g,mode=1777", "/work:exec,size=1g,mode=1777")
#: The open-file limit of GitHub's Linux runners (soft 65,536), so a test process meets the limit CI gives it, not
#: the engine's default: Kazma's own engine hands a container a soft limit of 1,024, and on 29 Nov whole Linux chunks
#: died with "Too many open files" while CI's shards passed.
LINUX_NOFILE = "nofile=65536:1048576"


class Quiet(NamedTuple):
    """The cores a run may use, and where they go.

    ``cap`` is what the machine's setting or ``--cores`` allows (``cpus``
    when nothing holds the run). ``host`` is this process and everything it
    starts, held by its CPU affinity; ``container`` is the Linux container's
    ``--cpus`` (``LINUX_CPUS`` when nothing holds the run, 0 when a held run
    has no Linux part). ``source`` is where the cap comes from; ``note`` what
    to say when the setting could not be read.

    A NamedTuple, not a dataclass: the tests load this script by path without
    registering it, and a dataclass looks its module up in ``sys.modules``."""

    cpus: int
    cap: int
    host: int
    container: int
    source: str = ""
    note: str = ""

    @classmethod
    def unheld(cls, cpus: int, note: str = "") -> Quiet:
        return cls(cpus, cpus, cpus, LINUX_CPUS, "", note)

    @property
    def held(self) -> bool:
        return self.cap < self.cpus

    def host_factor(self) -> float:
        """How much longer than at full speed work here may take."""
        import fast_test

        return fast_test.budget_factor(self.host, self.cpus) if self.held else 1.0

    def container_factor(self) -> float:
        """How much longer than at ``LINUX_CPUS`` the Linux run may take."""
        import fast_test

        return fast_test.budget_factor(self.container, LINUX_CPUS) if self.held else 1.0

    def line(self) -> str:
        split = f"host {self.host}, container {self.container}" if self.container else f"host {self.host}"
        return f"[prepush] quiet: {self.cap} of {self.cpus} cores ({split}) -- {self.source}; --cores 0 for every core"


def quiet_cores(cores: int | None, cpus: int, with_linux: bool, now: datetime | None = None) -> Quiet:
    """How many of *cpus* cores the run may use, and where: ``--cores``
    (*cores*; 0 is every core), else the machine's one setting, read by
    ``fast_test`` (one reader, §35). Under a cap C this process takes
    ``max(2, C // 2)`` and the Linux container the rest, at least one; a run
    with no Linux part keeps all C here."""
    import fast_test

    if cores is not None:
        cap, source, note = (cores if 0 < cores < cpus else cpus), f"--cores {cores}", ""
    else:
        cap, note = fast_test.scheduled_cores(fast_test.read_schedule(), cpus, now=now)
        source = fast_test.schedule_label()
    if cap >= cpus:
        return Quiet.unheld(cpus, note)
    host = max(2, cap // 2) if with_linux else cap
    container = max(1, cap - host) if with_linux else 0
    return Quiet(cpus, cap, host, container, source)


def whole_machine() -> Quiet:
    return Quiet.unheld(os.cpu_count() or 1)


def hold(quiet: Quiet) -> Quiet:
    """Hold this process -- and so every process it starts -- to *quiet*'s
    host cores; every core, said, when the system refuses."""
    import fast_test

    if not quiet.held or fast_test.limit_to_cores(quiet.host):
        return quiet
    print(f"[prepush] could not hold the run to {quiet.host} cores; using all {quiet.cpus}", flush=True)
    return Quiet.unheld(quiet.cpus)


def sized(parts: list[str], whole: bool, available_gb: float, quiet: Quiet | None = None) -> dict[str, int]:
    """How many at a time each part runs on the cores *quiet* leaves it and
    in the memory that is free: under a cap the tests and the browser files
    at most this process's cores, the Linux part at most the container's
    CPUs, never below one."""
    full = {"tests": TEST_PROCESSES, "browser": BROWSER_PROCESSES,
            "linux": LINUX_WHOLE_PROCESSES if whole else LINUX_PROCESSES}
    if quiet is not None and quiet.held:
        cores = {"tests": quiet.host, "browser": quiet.host, "linux": quiet.container}
        full = {p: max(1, min(n, cores[p])) for p, n in full.items()}
    each = {"tests": TEST_GB, "browser": BROWSER_GB, "linux": LINUX_GB}
    files = LINUX_FILES_GB if "linux" in parts else 0.0
    need = sum(full[p] * each[p] for p in full if p in parts)
    room = available_gb - LEFT_FREE_GB - files
    share = min(1.0, max(0.0, room / need)) if need else 1.0
    return {p: min(full[p], max(2, int(full[p] * share))) for p in full}


def available_gb() -> float:
    import psutil

    return psutil.virtual_memory().available / 1024**3


# ── the checkout, its interpreter and its environment ────────────────────

def git(*args: str, env: dict[str, str] | None = None, data: bytes | None = None) -> str:
    done = subprocess.run(["git", *args], cwd=REPO, capture_output=True, input=data, env=env)
    if done.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout.decode("utf-8", "replace")


_trees: dict[tuple[Path, str], str] = {}


def tree_of(commit: str) -> str:
    """The tree of a commit named by its whole id: asked of git once, for it never changes."""
    key = (REPO, commit)
    if key not in _trees:
        _trees[key] = git("rev-parse", "--verify", "--end-of-options", commit + "^{tree}").strip()
    return _trees[key]


find_python = wt_pytest.find_python


def prepare_environment(python: Path) -> None:
    os.environ["KAZMA_GATE_PYTHON"] = str(python)
    os.environ["PYTHONPATH"] = wt_pytest.checkout_path(REPO)
    os.environ["PYTHONIOENCODING"] = "utf-8"
    os.environ["PYTHONUNBUFFERED"] = "1"
    os.environ["KAZMA_DB_BACKEND"] = "sqlite"
    os.environ["KAZMA_PROCESS_PRIORITY"] = "keep"


def imports_this_checkout(python: Path) -> str:
    """Why *python* would test other code than this checkout's, or ``""``.
    The main checkout's virtualenv has it installed editable: without the
    PYTHONPATH a worktree's tests ran the main checkout's code."""
    out = subprocess.run([str(python), "-P", "-c", "import kazma_core, kazma_ui; print(kazma_core.__file__); print(kazma_ui.__file__)"],
                         cwd=REPO, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if out.returncode:
        return f"{python} cannot import Kazma: {out.stderr.strip().splitlines()[-1:]}"
    lines = out.stdout.splitlines()
    if len(lines) != 2:
        return f"{python} did not report both package paths"
    for line, package in zip(lines, ("kazma-core", "kazma-ui"), strict=True):
        expected = REPO / package / package.replace("-", "_") / "__init__.py"
        if Path(line).resolve() != expected.resolve():
            return f"{python} imports {line}, not this checkout"
    return ""


def lower_priority() -> None:
    """Below a normal program; every process started from here inherits it.
    The CPU class only, never the disk's: low I/O priority made SQLite-heavy
    tests two times slower and timed a full run out (``fast_test.py``'s
    ``_BACKGROUND_BOOTSTRAP`` has the measurements). Fewer cores is
    :func:`hold`'s."""
    with contextlib.suppress(Exception):
        import psutil

        me = psutil.Process()
        me.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 10)


# ── only one of these at a time ──────────────────────────────────────────

def is_whole_run(cmdline: list[str]) -> str:
    """What *cmdline* is, when it is a run nothing else may start over."""
    names = [part.replace(chr(92), "/").rsplit("/", 1)[-1].lower() for part in cmdline]
    if not names or not names[0].startswith(("python", "coverage", "py.")):
        return ""  # an editor, a shell or a grep that merely names one
    options = [part.split("=", 1)[0] for part in cmdline]
    if "prepush.py" in names:
        try:
            args = parser().parse_args(cmdline[names.index("prepush.py") + 1:])
            if heavy(args, selected_parts(args)):
                return "another heavy prepush"
        except SystemExit:
            pass
        return ""
    if "fast_test.py" in names and not {"--files-from", "--list", "-h", "--help"} & set(options):
        return "a full suite (fast_test.py)"
    return ""


def other_runs(*, required: bool) -> list[str]:
    """Only heavy runs inspect other processes."""
    if not required:
        return []
    import psutil

    me = psutil.Process()
    family = {me.pid, *(p.pid for p in me.parents()), *(p.pid for p in me.children(recursive=True))}
    found = []
    for proc in psutil.process_iter(["pid", "cmdline"]):
        what = is_whole_run(proc.info.get("cmdline") or [])
        if what and proc.info["pid"] not in family:
            found.append(f"{what}, process {proc.info['pid']}")
    return found


def lock_path() -> Path:
    return wt_pytest.temp_root() / "kazma-prepush" / "kazma-prepush.lock"


@contextlib.contextmanager
def only_one(*, required: bool) -> Iterator[bool]:
    """Coordinate heavy jobs even in independent clones. Fast checks never wait."""
    if not required:
        yield True
        return
    path = lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+b")  # noqa: SIM115 - held for the whole run
    try:
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True
    finally:
        handle.close()


# ── what changed, and the tests near it ──────────────────────────────────

def changed_files(base: str) -> list[str]:
    """Files that differ from the merge base of *base*: commits, the working
    tree, files git does not track yet, and files that are gone."""
    start = git("merge-base", "--end-of-options", base, "HEAD").strip()
    names = git("diff", "--name-only", "-z", "--no-renames", start).split("\0")
    names += git("ls-files", "-z", "--others", "--exclude-standard").split("\0")
    return sorted({name for name in names if name})


def untracked_files() -> list[str]:
    return [n for n in git("ls-files", "-z", "--others", "--exclude-standard").split("\0") if n]


def is_test_file(name: str, roots: Iterable[str]) -> bool:
    path = Path(name)
    return (name.startswith(tuple(f"{r.rstrip('/')}/" for r in roots)) and path.suffix == ".py"
            and (path.name.startswith("test_") or path.name.endswith("_test.py")))


def patterns_for(name: str) -> list[re.Pattern[str]]:
    """What a test that imports, names or reads *name* has in its text."""
    path = Path(name)
    stem, base = path.stem, path.name
    found: list[str] = []
    if path.suffix == ".py":
        parts = list(path.with_suffix("").parts)
        if parts[0] in PACKAGES:
            parts = parts[1:]
        if parts[-1] == "__init__":
            package = r"\.".join(map(re.escape, parts[:-1]))
            return [re.compile(rf"(?:from\s+{package}\s+import|import\s+{package})\b(?!\.)"),
                    re.compile(rf"\b{re.escape('/'.join(parts))}\.py\b")]
        dotted = r"\.".join(map(re.escape, parts))
        parent = r"\.".join(map(re.escape, parts[:-1]))
        found.append(rf"\b{dotted}\b")
        if parent:
            found.append(rf"from\s+{parent}\s+import\s+(?:\([^)]*|[^\n(]*)\b{re.escape(stem)}\b")
        if parts[0] in ("scripts", "tests", "fuzz") or stem.startswith("_"):
            found.append(rf"""["']{re.escape(stem)}["']|\bimport\s+{re.escape(stem)}\b|\bfrom\s+\S*\b{re.escape(stem)}\s+import\b""")
    found.append(rf"(?<![\w.-]){re.escape(base)}(?![\w-])")
    return [re.compile(pattern) for pattern in found]


def near_tests(changed: list[str], texts: dict[str, str], *, unmatched: list[str] | None = None) -> list[str]:
    """The test files of *texts* near *changed*, nearest first.

    A changed test file comes first. Another is as near as the changed files
    it refers to are rarely referred to: a module one test imports says more
    than a file two hundred tests name."""
    score: dict[str, float] = {name: float("inf") for name in changed if name in texts}
    for name in changed:
        if name in texts:
            continue
        patterns = patterns_for(name)
        stem = Path(name).parent.name if Path(name).stem == "__init__" else Path(name).stem
        hits = [test for test, text in texts.items()
                if stem in text and any(pattern.search(text) for pattern in patterns)]
        if not hits and unmatched is not None:
            unmatched.append(name)
        for test in hits:
            score[test] = score.get(test, 0.0) + 1.0 / len(hits)
    return sorted(score, key=lambda test: (-score[test], test))


def file_cost(name: str, seconds: dict[str, float]) -> float:
    """What a file takes of the budget: its measured seconds (unmeasured: the middle one's), and its start."""
    known = sorted(seconds.values())
    return seconds.get(name, known[len(known) // 2] if known else 1.0) + FILE_SECONDS


def cut_to_budget(files: list[str], seconds: dict[str, float], budget_s: float) -> tuple[list[str], list[str]]:
    """*files*, nearest first, while their cost fits; and the rest. A shorter one after one left is still taken."""
    kept: list[str] = []
    left: list[str] = []
    total = 0.0
    for name in files:
        cost = file_cost(name, seconds)
        if total + cost > budget_s or cost - FILE_SECONDS > LONG_FILE_SECONDS:
            left.append(name)
        else:
            kept.append(name)
            total += cost
    return kept, left


def quick_checks(checks: dict[str, list[str]], seconds: dict[str, float]) -> dict[str, list[str]]:
    """The rule checks the check runs: those of the files measured short."""
    return {name: ids for name, ids in checks.items() if seconds.get(name, float("inf")) <= QUICK_GATE_SECONDS}


def listing(whole: Iterable[str], checks: dict[str, list[str]] | None = None) -> list[str]:
    """What ``fast_test.py --files-from`` runs: files, and of the others the
    chosen tests by their pytest id. A file named whole has no part beside it."""
    whole = set(whole)
    return sorted(whole.union(f"{name}::{test}" for name, tests in (checks or {}).items() if name not in whole for test in tests))


def file_of(entry: str) -> str:
    return entry.partition("::")[0]


def whole_files(entries: Iterable[str]) -> set[str]:
    return {entry for entry in entries if "::" not in entry}


def read_texts(names: Iterable[str]) -> dict[str, str]:
    return {name: (REPO / name).read_text(encoding="utf-8", errors="replace") for name in names}


# ── the parts ────────────────────────────────────────────────────────────

class Part:
    """One part of the run: what it found, and how long it took.

    The tests part has "nothing checked" when no test ran: a change to a test
    of a database alone has no other near it. Stopped at its limit it passes
    unless a test had failed, and says so. A part with nothing near
    the change passes: it was asked for nothing."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.ok = False
        #: No test ran, and so none failed: no pass, and no failure either.
        self.nothing = False
        self.seconds = 0.0
        self.note = ""
        self.failures = ""
        #: The files of which nothing ran, with what became of their tests
        #: (:func:`what_ran_nothing`); None while nobody has said.
        self.ran_nothing: dict[str, str] | None = None
        self.log = LOG_DIR / f"{name}.log"


_processes: set[subprocess.Popen] = set()
_processes_lock = threading.Lock()
_stopping = threading.Event()


def run_logged(cmd: list[str], log: Path, *, stdin: bytes | None = None, timeout: float = 3600) -> tuple[int, str]:
    """Run *cmd* from the checkout, its output to *log*; the code and output."""
    if _stopping.is_set():
        return 130, ""
    # The README check spawns collection in a separate pytest process.
    collect = "scripts/generate_metrics.py" in cmd
    with open(log, "ab") as out, (wt_pytest.isolated_env() if collect else contextlib.nullcontext()) as env:
        proc = subprocess.Popen(cmd, cwd=REPO, stdout=out, stderr=subprocess.STDOUT, env=env,
                                stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL)
        with _processes_lock:
            _processes.add(proc)
        try:
            proc.communicate(stdin, timeout=timeout)
            code = proc.returncode
        except subprocess.TimeoutExpired:
            end_tree(proc)
            proc.wait(30)
            code = 124
        finally:
            with _processes_lock:
                _processes.discard(proc)
    return code, log.read_text(encoding="utf-8", errors="replace")


def end_tree(proc: subprocess.Popen) -> None:
    """End *proc* and every process it started: a runner ended alone leaves its pytest processes running."""
    import psutil

    children: list = []
    with contextlib.suppress(psutil.Error):
        children = psutil.Process(proc.pid).children(recursive=True)
    proc.kill()
    for child in children:
        with contextlib.suppress(psutil.Error):
            child.kill()


def failed_so_far(results: Path) -> list[str]:
    """The tests that failed in a run that was stopped, from what its processes had written."""
    import fast_test_results

    failed: set[str] = set()
    for path in sorted(results.glob("*.jsonl")):
        with contextlib.suppress(OSError, ValueError, TypeError, LookupError, AttributeError):
            failed.update(getattr(fast_test_results.read_results(path), "failed", None) or ())
    return sorted(failed)


def stop_everything() -> None:
    _stopping.set()
    with _processes_lock:
        for proc in list(_processes):
            with contextlib.suppress(OSError):
                proc.kill()


def suite_failures(output: str) -> str:
    """What ``fast_test.py`` says about what failed: its own closing words."""
    for marker in (" failing tests:", "POISON files", "suite ran no tests", "no such test file", "no test files"):
        at = output.find(marker)
        if at >= 0:
            return output[output.rfind("\n", 0, at) + 1:]
    return "\n".join(output.splitlines()[-40:])


def suite_totals(output: str) -> str:
    found = re.findall(r"TOTALS in \d+s: (.*)", output)
    return found[-1] if found else "no totals"


def foreign_line(path: Path) -> int:
    """The first line of a stream that is no line of the runner's, 0 where none
    can be named. The last may be half written, and is none."""
    with contextlib.suppress(OSError):
        for number, line in enumerate(path.read_text(encoding="ascii", errors="replace").splitlines()[:-1], 1):
            try:
                if "\ufffd" in line or not isinstance(json.loads(line), dict):
                    return number
            except ValueError:
                return number
    return 0


def read_stream(path: Path) -> Results | None:
    """What the runner's own reader says of a stream. ValueError, with the line,
    when that holds what the runner never wrote, also where the reader goes on
    past it: what failed, or how the process ended, may be in what is lost."""
    import fast_test_results

    try:
        results = fast_test_results.read_results(path)
    except (ValueError, TypeError, LookupError, AttributeError):
        line = foreign_line(path)
    else:
        line = (getattr(results, "damage", None) or {}).get("line") or foreign_line(path)
        if not line:
            return results
    raise ValueError(f"{path.name}: {f'line {line}' if line else 'a line'} of it is none of the runner's")


def finished_runs(files: Iterable[Path]) -> list[Results]:
    """What the processes that wrote *files* saw of each test; nothing of any
    when one of them cannot be read. The one place a part's result reads
    streams, so no damaged one can show a pass."""
    try:
        return [results for path in sorted(files) if (results := read_stream(path))]
    except (OSError, ValueError):
        return []


class Record(NamedTuple):
    """What a run of ``fast_test.py`` left beside its output: what its processes
    saw (:func:`finished_runs`), and the tests it has a verdict on itself, for
    it ran them again or lost a process in them. None when that is not known."""
    runs: list[Results]
    judged: set[str] | None


def recorded(results: Path, told: Path) -> Record:
    """The record in the folders of ``--results-dir`` and ``--durations-json``.
    Of the runner's list of what ran again only the fields are read, and of
    those none that gives a reason: whatever the reason, the runner has said
    it, and one that is new here is not taken for a pass."""
    import fast_test

    try:
        rows = json.loads((told / fast_test.RECOVERIES_NAME).read_text(encoding="utf-8"))["recoveries"]
        judged = {row["test"] for row in rows if row.get("test")}
    except FileNotFoundError:
        judged = set()  # nothing ran again
    except (OSError, ValueError, LookupError, TypeError, AttributeError):
        judged = None
    return Record(finished_runs(results.glob("*.jsonl")), judged)


def unpack(archive: bytes, folder: Path) -> None:
    """The files of a tar *archive* the container made, two names deep, into *folder*. Each
    process's stays a file of its own: only its last line may be half written, and what
    it was doing when it ended is not over because another one started."""
    with tarfile.open(fileobj=io.BytesIO(archive)) as packed:
        for member in packed:
            where = re.fullmatch(r"(results|told|alone)/([\w.-]{1,200})", member.name)  # the container's names are data
            if member.isfile() and where and where[2].strip("."):
                (folder / where[1]).mkdir(exist_ok=True)
                (folder / where[1] / where[2]).write_bytes(packed.extractfile(member).read())


def printed_id(test: str) -> str:
    """A test's id as ``fast_test.py`` prints it, on one line: for a person to
    read. Two ids may print alike, so tests are told apart by the ids in the
    runner's own record. The one place that asks how it prints them."""
    import fast_test

    return getattr(fast_test, "_one_line", str)(test)


def passed_alone(runs: list[Results], test: str | None, file: str = "") -> bool:
    """Whether *runs* show that *test*, by the id the record has, ran and passed;
    with no test's name, that a test of *file* did. ``fast_test.py``'s own answer
    for its retries: a skipped test ends with 0 as well, and shows nothing. Nor
    does a call that passed say what a teardown found in which its process ended."""
    import fast_test

    shown = [{"results": results, "failed": results.failed, "files": [fast_test.REPO / file]} for results in runs]
    return (any(fast_test._call_passed(r, fast_test.REPO / file, test) for r in shown)
            and not any(test and (test in results.failed or test == results.running) for results in runs))


_RAN_NOTHING = re.compile(r"^  ran nothing: ([^\n(]+) \(([^\n()]*)\)$", re.M)


def what_ran_nothing(output: str, written: Path | None = None) -> dict[str, str] | None:
    """The files ``fast_test.py`` says nothing ran of, and in its words what
    became of their tests; None when it does not say. From the durations file
    it wrote, or, where that is out of reach (the container), its closing
    lines. The one place that knows how the runner says it."""
    if written is not None:
        try:
            files = json.loads(written.read_text(encoding="utf-8"))["ran_nothing"]
            return {str(name): ", ".join(f"{count} {kind}" for kind, count in became.items()) for name, became in files.items()}
        except (OSError, ValueError, LookupError, TypeError, AttributeError):
            return None
    at = output.rfind("[fast-test] TOTALS in ")
    if at < 0:
        return None
    found = dict(_RAN_NOTHING.findall(output, at))
    # A run that came to its totals without this heading ran something of every file.
    said = re.compile(r"^\[fast-test\] RAN NOTHING: ([0-9]+) of ", re.M).search(output, at)
    return found if len(found) == int(said[1] if said else 0) else None


def failed_tests(output: str) -> list[str]:
    """The failing tests ``fast_test.py`` names, by their whole ids."""
    return sorted(set(re.findall(r"^  FAILED (\S+::[^\n]+)", output, re.M)))


def judge(part: Part, code: int, output: str, record: Callable[[], Record], alone: Callable[[list[str]], list[Results]]) -> None:
    """Whether a run of ``fast_test.py`` passed; *record* is what it left beside
    its output, *alone* runs some tests once more.

    An isolated retry is diagnostic. It cannot clear the original failure."""
    part.ok = code == 0
    part.note = suite_totals(output)
    if part.ok:
        return
    part.failures = suite_failures(output)
    # Its end with 2, and its word for it: a wrong option ends with 2 as well.
    part.nothing = part.name == "tests" and code == 2 and "[fast-test] suite ran no tests" in output
    if not failed_tests(output) or "POISON" in output:
        return
    # What the runner ran again itself has its verdict, in its own words: no second one here.
    runs, judged = record()
    if judged is None:
        return
    failed = sorted({test for results in runs for test in results.failed if "::" in test} - judged)
    again = sorted({test.split("[", 1)[0] for test in failed})
    # An id is data. Never let one become an option, an argument file or two lines of the list.
    if not failed or len(again) > 40 or any(test.startswith(("-", "@")) or test.splitlines() != [test] for test in again):
        return
    runs = alone(again)
    # By the whole id: another case of the same function answers for itself.
    raced = [printed_id(test) for test in failed if passed_alone(runs, test)]
    if raced:
        part.note += f"; failed beside the others and passed alone: {', '.join(raced)}"
        part.failures = f"passed when run alone (possible race): {', '.join(raced)}\n{part.failures}"


def write_list(name: str, files: Iterable[str]) -> Path:
    path = LOG_DIR / name
    path.write_text("".join(f"{f}\n" for f in files), encoding="utf-8", newline="\n")
    return path


_TEST_FUNCTION = re.compile(r"^[ \t]*(?:async[ \t]+)?def test_", re.M)


def expected_seconds(entries: Iterable[str], processes: int, *, parts: bool = True) -> float:
    """What CI's table says *entries* take on *processes*. The table is per
    file: a file it lacks is the median one, and chosen tests are their share of
    their file's (with *parts* false, the whole of it: a budget must not guess)."""
    import ci_shards

    seconds = ci_shards.load_table("unit")
    known = sorted(seconds.values())
    median = known[len(known) // 2] if known else 1.0
    chosen: dict[str, int] = {}
    total = 0.0
    for entry in entries:
        if "::" in entry:
            chosen[file_of(entry)] = chosen.get(file_of(entry), 0) + 1
        else:
            total += seconds.get(entry, median)
    for name, count in chosen.items():
        path = REPO / name
        tests = len(_TEST_FUNCTION.findall(path.read_text(encoding="utf-8", errors="replace"))) if path.is_file() else 0
        total += seconds.get(name, median) * (min(1.0, count / max(1, tests)) if parts else 1.0)
    return total / max(1, processes)


#: What has to be behind the run before the pace is said, in CI's seconds:
#: enough not to be start-up, a tenth of the run, and of three files.
PACE_SECONDS, PACE_SHARE, PACE_FILES = 12.0, 0.1, 3
#: Seconds between two looks at how far the run is.
PACE_LOOK = 5.0


def progress(folder: Path, said: set[str] | None = None) -> dict[str, tuple[float, float]]:
    """How far each file of the run is: the share of its tests that ended and
    their seconds, from the results the run's own processes write as their
    tests end (``fast_test.py --results-dir``). A file run twice is as far as
    its better run. A stream that cannot be read is left out, whatever it
    holds, and named once (*said*): this is only for a person to read."""
    said = set() if said is None else said
    found: dict[str, tuple[float, float]] = {}
    for path in sorted(folder.glob("*.jsonl")):
        try:
            results = read_stream(path)
            here = {name: (ended / max(ended, (results.collected or {}).get(name, 0)), results.seconds[name])
                    for name, ended in results.finished_tests.items()} if results else {}
        except OSError:
            continue  # held for a moment: the next look reads it
        except (ValueError, TypeError, LookupError, AttributeError) as exc:
            if path.name not in said:
                said.add(path.name)
                print(f"[prepush] the pace leaves out {exc if isinstance(exc, ValueError) else f'{path.name}: its counts are none'}", flush=True)
            continue
        for name, far in here.items():
            found[name] = max(found.get(name, (0.0, 0.0)), far)
    return found


def pace_of(entries: Iterable[str], so_far: dict[str, tuple[float, float]], seconds: dict[str, float]) -> float:
    """How many times CI's time the run's work took here; 0 while there is too
    little of it to say. A file under way counts by its share: the first files
    to finish are the fast ones, and alone they promise too much. Only files
    run whole count: CI's table is per file."""
    known = {name for name in whole_files(entries) if seconds.get(name)}
    begun = known.intersection(so_far)
    on_ci = sum(so_far[name][0] * seconds[name] for name in begun)
    if len(begun) < PACE_FILES or on_ci < max(PACE_SECONDS, PACE_SHARE * sum(seconds[name] for name in known)):
        return 0.0
    return sum(so_far[name][1] for name in begun) / on_ci


def say_pace(part: Part, entries: list[str], processes: int, folder: Path, ended: threading.Event) -> float:
    """How many times CI's time this machine takes now, and the minutes that
    makes with what start-up has cost so far, said once: when enough of the run
    itself is done, or never. CI's table alone said 3 minutes for a run that
    took 17 among other work. It starts nothing. Until 2026-12-24 a second
    pytest measured the pace, beside the run and on the same files, and what
    failed there was lost."""
    import ci_shards

    seconds = ci_shards.load_table("unit")
    started = time.monotonic()
    said: set[str] = set()
    while not ended.wait(PACE_LOOK):
        so_far = progress(folder, said)
        pace = pace_of(entries, so_far, seconds)
        if pace:
            passed = time.monotonic() - started
            idle = max(0.0, passed - sum(took for _, took in so_far.values()) / max(1, processes))
            whole = max(passed, idle + pace * expected_seconds(entries, processes))
            print(f"[prepush] {part.name}: this machine takes {pace:.1f} times CI's time now, so about "
                  f"{max(1, round(whole / 60))} minutes in all", flush=True)
            return pace
    return 0.0


def run_tests(part: Part, files: list[str], processes: int, quiet: Quiet | None = None) -> None:
    """The near tests here, in ``fast_test.py``. It is told the cores this
    run decided on (``--cores 0`` when nothing holds it): reading the
    schedule again, it would widen a ``--cores`` the operator gave, or this
    process's own hold, to the schedule's."""
    quiet = quiet or whole_machine()
    cores = str(quiet.host if quiet.held else 0)
    begun = time.monotonic()
    # Its own folder: beside the durations the runner lists what ran again, and a quick run goes on beside a handoff.
    told = LOG_DIR / f"{part.name}-told"
    told.mkdir(parents=True, exist_ok=True)
    for stale in told.glob("*.json"):  # an earlier run's says nothing of this one
        stale.unlink()
    durations = told / "durations.json"
    named = write_list(f"{part.name}.txt", files)
    ended = threading.Event()
    with tempfile.TemporaryDirectory(prefix=f"{part.name}-results-", dir=LOG_DIR, ignore_cleanup_errors=True) as results:
        pace = threading.Thread(target=say_pace, args=(part, files, processes, Path(results), ended), daemon=True)
        pace.start()
        try:
            code, output = run_logged([sys.executable, "-P", str(REPO / "scripts" / "fast_test.py"),
                                       "--files-from", str(named), "--chunks", str(processes), "--files-per-process", "40",
                                       "--cores", cores, "--results-dir", results,
                                       "--durations-json", str(durations)], part.log,
                                      timeout=CHECK_SECONDS)
        finally:
            ended.set()
            pace.join()
        record = recorded(Path(results), told) if code else Record([], set())
        failed = failed_so_far(Path(results)) if code == 124 else []
    if code == 124:  # stopped at the limit: what failed by then failed, the rest is CI's
        part.ok, part.failures = not failed, "failed before the stop:\n  " + "\n  ".join(failed)
        part.note = f"stopped after {CHECK_SECONDS:g} s with tests still to run: CI runs them"
        return
    part.ran_nothing = what_ran_nothing(output, durations)

    def alone(ids: list[str]) -> list[Results]:
        with tempfile.TemporaryDirectory(prefix=f"{part.name}-alone-", dir=LOG_DIR, ignore_cleanup_errors=True) as folder:
            ended, _ = run_logged([sys.executable, "-P", str(REPO / "scripts" / "fast_test.py"),
                                   "--files-from", str(write_list(f"{part.name}-alone.txt", ids)), "--chunks", "1",
                                   "--cores", cores, "--results-dir", folder], part.log.with_name(f"{part.name}-alone.log"),
                                  timeout=max(10.0, CHECK_SECONDS - (time.monotonic() - begun)))  # what the limit has left
            return finished_runs(Path(folder).glob("*.jsonl")) if ended in (0, 1) else []

    judge(part, code, output, lambda: record, alone)


def browser_units(name: str, seconds: float, python: str) -> list[list[str]]:
    """The pytest processes one browser file runs as."""
    if seconds <= SPLIT_BROWSER_SECONDS:
        return [[name]]
    with wt_pytest.isolated_env() as env:
        done = subprocess.run([python, "-P", "-m", "pytest", name, "--collect-only", "-q", "-p", "no:cacheprovider",
                               "-o", "addopts="], cwd=REPO, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, env=env)
    ids = [line.strip().replace("\\", "/") for line in done.stdout.splitlines() if "::" in line]
    if done.returncode or len(ids) < 2:
        return [[name]]  # whole: its own run says what is wrong with it
    ways = min(SPLIT_BROWSER_WAYS, len(ids))
    return [ids[n::ways] for n in range(ways)]


def run_browser(part: Part, files: list[str], processes: int, quiet: Quiet | None = None) -> None:
    """Each browser file in a pytest process of its own, several at a time.

    Rerun a failure alone for diagnosis, retaining both logs and the first
    failure. On a held run a test and a process get longer."""
    import ci_shards
    import fast_test
    import fast_test_results

    quiet = quiet or whole_machine()
    factor = quiet.host_factor()
    test_timeout, process_timeout = round(E2E_TEST_TIMEOUT * factor), E2E_PROCESS_TIMEOUT * factor
    seconds = ci_shards.load_table("e2e")
    units: list[tuple[str, list[str], float]] = []
    for name in files:
        each = browser_units(name, seconds.get(name, 30.0), sys.executable)
        units += [(name if len(each) == 1 else f"{name} ({n} of {len(each)})", ids, seconds.get(name, 30.0) / len(each))
                  for n, ids in enumerate(each, 1)]
    units.sort(key=lambda unit: (-unit[2], unit[0]))
    fast_test.THREADS_PER_PROCESS = max(1, min(2, quiet.host // max(1, processes))) if quiet.held else 2
    took: dict[str, float] = {}
    logs: dict[str, str] = {}

    records = Path(tempfile.mkdtemp(prefix="browser-results-", dir=LOG_DIR))
    seen: dict[str, list[Results]] = {}  # of each unit's last run

    def one(unit: tuple[str, list[str], float]) -> int:
        name, ids, _ = unit
        record = records / f"{os.urandom(8).hex()}.jsonl"
        if _stopping.is_set():
            return 130
        started = time.monotonic()
        code, log = fast_test.run_pytest([*ids, f"--timeout={test_timeout}", f"{fast_test_results.OPTION}={record}"], process_timeout)
        seen[name] = finished_runs([record])
        took[name], logs[name] = time.monotonic() - started, log
        with _processes_lock, open(part.log, "a", encoding="utf-8", newline="\n") as out:
            out.write(f"\n===== {name}: exit {code}, {took[name]:.0f} s =====\n{log}\n")
        return code

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, processes)) as pool:
        codes = list(pool.map(one, units))
    failed = [unit for unit, code in zip(units, codes) if code != 0]
    first = {unit[0]: logs.get(unit[0], "") for unit in failed}
    broke = {unit[0]: sorted({test for results in seen.get(unit[0], []) for test in results.failed if "::" in test}) for unit in failed}

    def passes_now(unit: tuple[str, list[str], float]) -> bool:
        """Whether every test that failed in *unit* is seen to pass when it runs by itself."""
        name, ids, _ = unit
        return one(unit) == 0 and all(passed_alone(seen[name], test, file_of(ids[0])) for test in broke[name] or [None])

    alone = [unit[0] for unit in failed if passes_now(unit)]
    shutil.rmtree(records, ignore_errors=True)
    order = [unit[0] for unit in units]
    passed = sum(fast_test._parse_summary(logs.get(n, "")).get("passed", 0) for n in order)
    skipped = sum(fast_test._parse_summary(logs.get(n, "")).get("skipped", 0) for n in order)
    part.ok = not failed and passed > 0
    part.note = f"{len(files)} files, {passed} passed, {skipped} skipped"
    if alone:
        part.note += f"; failed beside the others and passed alone: {', '.join(alone)}"
    if failed or not passed:
        part.failures = "\n".join(f"--- {n}\n{fast_test._failure_digest(log, limit=4000) or log[-2000:]}"
                                  for n, log in first.items()) or "no browser test ran"
    (LOG_DIR / "browser-durations.json").write_text(json.dumps(took, indent=1, sort_keys=True), encoding="utf-8")


# ── Linux, Python 3.11, no psycopg ───────────────────────────────────────

_DOCKER: list[str] = []
_DOCKER_CLI = None


def _kazma_module(file: str, root: Path):
    """``kazma_core/<file>`` under *root*, loaded by path as the guard loads
    it: this script never imports Kazma, and keeps no copy of what it needs of it."""
    import importlib.util

    path = root / "kazma-core" / "kazma_core" / file
    spec = importlib.util.spec_from_file_location(f"prepush_{path.stem}", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _docker_cli_module():
    """How a docker CLI is found, and what Windows' refusal looks like (the audit's F6/F7, 2026-11-26)."""
    global _DOCKER_CLI
    if _DOCKER_CLI is None:
        _DOCKER_CLI = _kazma_module("docker_cli.py", REPO)
    return _DOCKER_CLI


def docker_exe() -> str:
    """The docker CLI Kazma would pick (``KAZMA_DOCKER_BIN``, Kazma's engine,
    PATH, Docker's install folders; one Windows refuses is passed over,
    2026-11-26), else ``docker``."""
    if not _DOCKER:
        try:
            _DOCKER.append(_docker_cli_module().find_docker_cli() or "docker")
        except (OSError, ImportError, SyntaxError, AttributeError):
            _DOCKER.append("docker")
    return _DOCKER[0]


def docker_route(context: str):
    """Pin every Docker command, including builds and cleanup, to Desktop."""
    if context != DESKTOP_CONTEXT:
        raise ValueError("prepush requires Docker Desktop")

    def argv(args: list[str]) -> list[str]:
        try:
            cmd = _docker_cli_module().docker_command(args, context=context)
        except (OSError, ImportError, SyntaxError, AttributeError):
            cmd = None
        if cmd is None:
            return [docker_exe(), "--context", context, *args]
        # Every docker call here inherits this process's environment: what
        # the route adds (WSL_UTF8) goes there (review L-b, 2026-11-27).
        os.environ.update(cmd.route_entries())
        return cmd.argv

    return argv


def docker_context() -> str:
    """Only a responding Docker Desktop Linux engine can run the suite."""
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        done = subprocess.run(docker_route(DESKTOP_CONTEXT)(["info", "--format", "{{.OSType}}"]),
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
        if done.returncode == 0 and done.stdout.strip() == "linux":
            return DESKTOP_CONTEXT
    return ""


def locked_requirements() -> str:
    """The Tests job's locked set (ci.yml's install step), with hashes.

    ``--color never``: a shell that forces colour (FORCE_COLOR, an agent's
    terminal) put an ANSI code into the exported file, and the image build
    refused its line 4 (2026-11-27)."""
    done = subprocess.run(["uv", "export", "--color", "never", "--locked", "--no-emit-project", "--no-header",
                           "--format", "requirements-txt", "--extra", "test", "--group", "build",
                           "--group", "ci-light", "--python", sys.executable, "-q"], cwd=REPO, capture_output=True)
    if done.returncode:
        raise RuntimeError(f"uv export: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout.decode("utf-8").replace("\r\n", "\n")


def image_tag(dockerfile: str, requirements: str) -> str:
    return f"{IMAGE}:{hashlib.sha256((dockerfile + requirements).encode()).hexdigest()[:12]}"


def ensure_image(context: str, log: Path) -> str:
    """The image for this ``uv.lock``, built once; its tag."""
    dockerfile = (REPO / "deploy" / "prepush" / "Dockerfile").read_text(encoding="utf-8").replace("\r\n", "\n")
    requirements = locked_requirements()
    tag = image_tag(dockerfile, requirements)
    docker = docker_route(context)
    if subprocess.run(docker(["image", "inspect", tag]), capture_output=True).returncode == 0:
        return tag
    print(f"[prepush] linux: building {tag} (once per uv.lock)", flush=True)
    with tempfile.TemporaryDirectory(prefix="kazma-prepush-image-") as folder:
        (Path(folder) / "Dockerfile").write_text(dockerfile, encoding="utf-8", newline="\n")
        (Path(folder) / "requirements.txt").write_text(requirements, encoding="utf-8", newline="\n")
        code, output = run_logged(docker(["build", "-t", tag, "--label", "io.kazma.prepush=image", folder]), log,
                                  timeout=3600)
    if code:
        raise RuntimeError("the image did not build:\n" + "\n".join(output.splitlines()[-25:]))
    return tag


def snapshot_tree(folder: Path, *, include_new: bool) -> str:
    """Read working files through a private index, leaving staging alone."""
    index = folder / "index"
    env = {**os.environ, "GIT_INDEX_FILE": str(index)}
    # A copied index can trust stale stat metadata for a same-size edit on
    # Windows. Populate a new index from the tree so Git reads the content.
    git("read-tree", git("write-tree").strip(), env=env)
    git("add", "-A" if include_new else "-u", env=env)
    return git("write-tree", env=env).strip()


def snapshot_commit(tree: str, parent: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "prepush", "GIT_AUTHOR_EMAIL": "prepush@localhost",
           "GIT_COMMITTER_NAME": "prepush", "GIT_COMMITTER_EMAIL": "prepush@localhost"}
    return git("commit-tree", tree, "-p", parent, "-m", "prepush", env=env).strip()


def snapshot_bundle(folder: Path) -> tuple[Path, str]:
    """Bundle the working tree and its history under a temporary ref for Linux."""
    commit = snapshot_commit(snapshot_tree(folder, include_new=True), "HEAD")
    ref = f"refs/prepush/{os.getpid()}"
    bundle = folder / "repo.bundle"
    git("update-ref", ref, commit)
    try:
        git("bundle", "create", str(bundle), ref)
    finally:
        git("update-ref", "-d", ref)
    return bundle, ref


def send_file(docker: list[str], name: str, source: Path, target: str) -> str:
    """Copy *source* into the container as *target* (``docker cp`` reaches no
    tmpfs); what went wrong, or nothing."""
    with open(source, "rb") as data:
        sent = subprocess.run(docker(["exec", "-i", name, "sh", "-c", f"cat > {target}"]), stdin=data, capture_output=True)
    return sent.stderr.decode(errors="replace") or "the copy failed" if sent.returncode else ""


def run_linux(part: Part, files: list[str], processes: int, whole: bool = False,
              quiet: Quiet | None = None) -> None:
    """The PR unit plan or full suite in a Linux container. On a held run the
    container gets the cores the run leaves it (``--cpus``), its
    ``fast_test.py`` is held to them as well (its threads and its budgets
    follow), and the container lives, and the run may take, longer."""
    quiet = quiet or whole_machine()
    factor = quiet.container_factor()
    context = docker_context()
    if not context:
        part.failures = "desktop-linux unavailable: start Docker Desktop, or --skip linux"
        return
    try:
        tag = ensure_image(context, part.log)
    except (RuntimeError, OSError) as exc:
        part.failures = str(exc)
        return
    docker = docker_route(context)
    name = f"kazma-prepush-{os.getpid()}"
    memory = f"{int(processes * LINUX_GB + LINUX_FILES_GB + 1)}g"
    part.failures = "the container could not be prepared"
    try:
        # --rm and a bounded sleep: whatever happens here, it goes away.
        code, output = run_logged(docker(["run", "-d", "--rm", "--init", "--name", name, "--label", "io.kazma.prepush=run",
                                   "--memory", memory, "--memory-swap", memory, "--cpus", str(quiet.container),
                                   "--cpu-shares", "256", "--pids-limit", "4096", "--ulimit", LINUX_NOFILE,
                                   *(word for mount in LINUX_TMPFS for word in ("--tmpfs", mount)),
                                   tag, "sleep", str(round(LINUX_LIFETIME * factor))]), part.log)
        if code:
            part.failures = "\n".join(output.splitlines()[-10:])
            return
        with tempfile.TemporaryDirectory(prefix="kazma-prepush-") as folder:
            bundle, ref = snapshot_bundle(Path(folder))
            problem = send_file(docker, name, bundle, "/work/repo.bundle")
        if problem:
            part.failures = problem
            return
        prepare = ("set -e; cd /work; git config --global init.defaultBranch main; git init -q kazma; cd kazma; "
                   f"git fetch -q /work/repo.bundle {ref}; "
                   "git reset -q --hard FETCH_HEAD; rm /work/repo.bundle; mkdir -p .pytest-tmp/told; "
                   "pip install -q --no-deps --no-build-isolation --root-user-action=ignore -e .; "
                   "! python -c 'import psycopg' 2>/dev/null")
        code, output = run_logged(docker(["exec", name, "sh", "-c", prepare]), part.log,
                                  timeout=LINUX_PREPARE_TIMEOUT * factor)
        if code:
            part.failures = "the container could not be prepared:\n" + "\n".join(output.splitlines()[-15:])
            return
        problem = send_file(docker, name, write_list("linux.txt", files), "/work/kazma/.pytest-tmp/files.txt")
        if problem:
            part.failures = problem
            return
        inside = ["exec", "-w", "/work/kazma", name]
        cores = ["--cores", str(quiet.container)] if quiet.held else []
        code, output = run_logged(docker([*inside, "python", "scripts/fast_test.py",
                                   *([] if whole else ["--files-from", ".pytest-tmp/files.txt"]), "--chunks", str(processes),
                                   "--files-per-process", "40", "--results-dir", ".pytest-tmp/results",
                                   "--durations-json", ".pytest-tmp/told/durations.json", *cores]),
                                  part.log, timeout=LINUX_RUN_TIMEOUT * factor)

        def brought(*folders: str) -> Record:
            wrote = subprocess.run(docker([*inside, "sh", "-c", f"cd .pytest-tmp && tar -cf - {' '.join(folders)}"]), capture_output=True)
            with tempfile.TemporaryDirectory(prefix="kazma-results-", ignore_cleanup_errors=True) as folder:
                try:
                    unpack(wrote.stdout, Path(folder))
                except (OSError, tarfile.TarError):
                    return Record([], None)
                return Record([], None) if wrote.returncode else recorded(Path(folder) / folders[0], Path(folder) / "told")

        def alone(ids: list[str]) -> list[Results]:
            if send_file(docker, name, write_list("linux-alone.txt", ids), "/work/kazma/.pytest-tmp/alone.txt"):
                return []
            ended, _ = run_logged(docker([*inside, "python", "scripts/fast_test.py", "--files-from", ".pytest-tmp/alone.txt",
                                          "--chunks", "1", "--results-dir", ".pytest-tmp/alone", *cores]),
                                  part.log.with_name("linux-alone.log"))
            return brought("alone").runs if ended in (0, 1) else []

        part.failures = ""
        part.ran_nothing = what_ran_nothing(output)
        judge(part, code, output, lambda: brought("results", "told"), alone)
    finally:
        subprocess.run(docker(["rm", "-f", name]), capture_output=True)


# ── the rest of CI's quick jobs ──────────────────────────────────────────

def ci_commands(job: str, program: str, ci_text: str | None = None) -> list[list[str]]:
    """The gating *program* commands of a ci.yml job, as CI runs them."""
    import yaml

    text = ci_text if ci_text is not None else (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    found = []
    for step in yaml.safe_load(text)["jobs"][job]["steps"]:
        script = str(step.get("run") or "").replace("\\\n", " ")
        for line in script.splitlines():
            words = shlex.split(line, comments=True)
            if words[:1] == [program] and "||" not in words and "--exit-zero" not in words:
                found.append(words)
    return found


#: Tools run as ``python -m <tool>`` instead of the console script uv makes:
#: Windows' Application Control refuses a freshly made ``bandit.exe`` now and
#: then ("os error 4551", 2026-11-26), while the interpreter it runs under starts.
_AS_MODULE = frozenset({"bandit"})


def locked_tool(group: str, words: list[str]) -> list[str]:
    """*words* run from a locked dependency group, in an environment of its
    own: the checkout's virtualenv is not touched."""
    if words and words[0] in _AS_MODULE:
        words = ["python", "-P", "-m", *words]
    return ["uv", "run", "--isolated", "--frozen", "--only-group", group, "--python", sys.executable, *words]


def run_commands(part: Part, commands: list[list[str]], factor: float = 1.0) -> None:
    """*commands* at once; *factor* grows their budget on a held run."""
    problems = []

    def one(numbered: tuple[int, list[str]]) -> str:
        n, cmd = numbered
        log = part.log.with_name(f"{part.name}-{n}.log")
        log.unlink(missing_ok=True)
        code, output = run_logged(cmd, log, timeout=COMMAND_TIMEOUT * factor)
        return "" if code == 0 else f"$ {' '.join(cmd)}\n{output[-6000:]}"

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(commands))) as pool:
        problems = [p for p in pool.map(one, enumerate(commands)) if p]
    part.ok = bool(commands) and not problems
    part.note = f"{len(commands)} commands"
    part.failures = "\n".join(problems) if commands else "ci.yml has no such command any more"


# ── the run ──────────────────────────────────────────────────────────────

def _plan_key(roots: list[str], changed: list[str], gates: bool) -> str:
    """Index blob IDs cover commits and staging. Include unstaged and new inputs too."""
    paths = [*roots, *(["scripts"] if gates else [])]
    staged = git("ls-files", "-sz", "--", *paths)
    local = git("ls-files", "-z", "-mo", "--exclude-standard", "--", *paths)
    edits = []
    for name in sorted(set(local.split("\0")) - {""}):
        path = REPO / name
        if path.is_file():
            stat = path.stat()
            edits.append((name, stat.st_mtime_ns, stat.st_size, hashlib.sha256(path.read_bytes()).hexdigest()))
        else:
            edits.append((name, None))
    key = [str(REPO), roots, staged, edits, changed, gates, hashlib.sha256(Path(__file__).read_bytes() + Path(gate_scan.__file__).read_bytes()).hexdigest()]
    return hashlib.sha256(json.dumps(key).encode()).hexdigest()


_WEB = ("kazma-ui/kazma_ui/static/", "kazma-ui/kazma_ui/templates/")


def is_prose(name: str) -> bool:
    """Words about the code or its licence, which nothing loads. A ``SKILL.md``
    or a prompt is not: the product reads it."""
    return Path(name).stem.upper().startswith(("README", "LICENSE", "NOTICE", "CHANGELOG", "OFL"))


def unmatched_files(no_unit: Iterable[str], no_browser: Iterable[str], roots: list[str]) -> list[str]:
    """The changed product files no test names, so nothing near them was chosen.

    A page's own HTML, CSS and scripts need a browser test that names them;
    any other file the UI serves needs some test. Everything else in a package
    (code, a catalog, a prompt, a manifest) needs a unit test."""
    no_unit, no_browser = list(no_unit), list(no_browser)
    product = [n for n in no_unit if n.startswith(tuple(pkg + "/" for pkg in PACKAGES))
               and not n.startswith(_WEB) and not is_test_file(n, roots) and not is_prose(n)]
    pages = [n for n in no_browser if n.startswith(_WEB) and not is_prose(n)
             and (n.endswith((".css", ".html", ".js", ".mjs", ".cjs")) or n in no_unit)]
    return product + pages


def is_helper(name: str, roots: Iterable[str]) -> bool:
    """A Python file of the tests that is no test: what they share, a ``conftest.py`` too."""
    return (name.endswith(".py") and name.startswith(tuple(d.rstrip("/") + "/" for d in roots))
            and not is_test_file(name, roots))


def helpers_reached(changed: list[str], others: Iterable[str], roots: Iterable[str]) -> list[str]:
    """The changed helpers of the tests, and every helper among *others* that
    names one of them, itself or through another. A test's text names only the
    helper it imports: one behind it is found here."""
    found = [n for n in changed if is_helper(n, roots)]
    texts = read_texts(n for n in others if found and is_helper(n, roots) and (REPO / n).is_file())
    for name in found:  # grows as it is read
        patterns, stem = patterns_for(name), Path(name).stem
        found += [other for other, text in texts.items()
                  if other not in found and stem in text and any(p.search(text) for p in patterns)]
    return found


def _scan(roots: list[str], changed: list[str], gates: bool) -> dict:
    names = [n for n in git("ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *roots).split("\0")
             if n.endswith(".py") and (REPO / n).is_file()]
    texts = read_texts(n for n in names if is_test_file(n, roots))
    unit = {n: t for n, t in texts.items() if "e2e" not in Path(n).parts}
    e2e = {n: t for n, t in texts.items() if n.startswith("tests/e2e/")}
    no_unit: list[str] = []
    no_browser: list[str] = []
    shared = helpers_reached(changed, [n for n in names if n not in texts], roots)
    reach = [*changed, *(n for n in shared if n not in changed)]
    near = near_tests(reach, unit, unmatched=no_unit)
    browsers = near_tests(reach, e2e, unmatched=no_browser)
    js_suite = "tests/test_js_suites.py"
    if any(n.endswith((".js", ".mjs", ".cjs")) for n in changed) and js_suite in unit and js_suite not in near:
        near.append(js_suite)
    checks: dict[str, list[str]] = {}
    named: dict[str, dict[str, list[str]]] = {}
    if gates:
        scripts = git("ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "scripts").split("\0")
        sources = read_texts(n for n in scripts if n.endswith(".py") and (REPO / n).is_file())
        helpers = read_texts(n for n in names if n not in texts and "e2e" not in Path(n).parts)
        found = gate_scan.Scan(unit, helpers, sources, tuple(pkg + "/" for pkg in PACKAGES), changed,
                               wt_pytest.temp_root() / "kazma-prepush" / "scan-cache.json")
        checks = gate_scan.merged(found.source_tests(), found.register_tests(), {n: [] for n in found.unread})
        named = found.tests_naming()
    return {"near": near, "gates": sorted(checks), "browser": sorted(e2e), "browser near": browsers, "helpers": shared,
            "unmatched": unmatched_files(no_unit, no_browser, roots),
            "checks": checks, "named": named}


# These contracts must run even when their source reads go through helpers
# that the automatic source/register scan cannot see.
MANDATORY = {
    f"tests/test_{name}.py" for name in (
        "static_gates", "debt_ratchet", "imports", "fresh_imports", "branch_protection_runbook",
        "ci_shards", "bare_interpreter_steps", "workflow_permissions",
        "actions_pinned_by_sha", "installs_pinned_by_hash", "audit_2026_09_16_regressions", "js_suites", "changelog_sections_once",
        "metrics_receipt_current", "metrics_say_what_they_name", "generate_metrics", "repository_metrics",
        "site_metrics_sync", "agents_md_names", "agents_md_split", "script_stream_errors_gate",
        "install_edits_refused", "space_matrix", "source_segment", "store_registry", "feature_grants",
        "shipped_config_defaults", "postgres_suite",
    )
}
_GLOBAL = {"scripts/" + name for name in (
    "prepush.py", "ci_shards.py", "fast_test.py", "fast_test_results.py", "wt_pytest.py", "gate_scan.py",
    "ci_test_durations.json"
)}
_SHARED_CONFIG = {"conftest.py", "pyproject.toml", "uv.lock"}
#: A pull request that changes more paths than this runs every unit test.
#: Words are not counted: a note in changelog.d/ or a page of docs/.
MOST_CHANGED = 150
_WORDS = ("changelog.d/", "docs/")
_UI = "kazma-ui/kazma_ui/"
_SHELL = tuple(_UI + p for p in (
    "templates/base", "templates/chat.html", "templates/components/sidebar",
    "templates/components/settings_nav", "static/css/", "static/js/modules/nav",
    "static/js/modules/components.js", "static/js/chat.js", "static/js/settings_core.js",
))
_CORE = "kazma-core/kazma_core/"
_INSTALL = ("setup", "scripts/service/", "scripts/windows_installer/", "kazma-cli/kazma_cli/",
            "deploy/", "Dockerfile", "docker-compose", "kazma.yaml", _UI + "health", _UI + "app",
            *(_CORE + n for n in ("install", "system_deps", "host_programs", "container_", "engine_",
                                  "paths", "data_folder", "windows_", "config_defaults", "startup")))
_DB = ("scripts/postgres_suite", _CORE + "db/", _CORE + "postgres", _CORE + "spaces/",
       _CORE + "store_registry", _CORE + "memory/vector", _CORE + "memory/state_backend")
# Broad shared dependencies supplement the actual pytest inputs in ci.yml.
# A job also runs when any of its tests is near the change, before budgeting.
SPECIALISTS = {
    "fresh-install": (*_INSTALL, "scripts/fresh_install_ready.py", "tests/test_fresh_install", "tests/test_setup"),
    "upgrade-drill": (*_INSTALL, "scripts/upgrade_drill.py", "tests/test_upgrade", _CORE + "migration/",
                      _CORE + "db/", _CORE + "config_store", _CORE + "settings"),
    "document-worker-container": (_CORE + "documents/", _CORE + "sandbox/", _CORE + "docker_cli",
                                  "deploy/document-", "scripts/document_broker_topology.py", ".dockerignore",
                                  "tests/fixtures/documents/"),
    "postgres": (*_DB, _CORE + "memory/", _CORE + "stores/", _CORE + "documents/repository",
                 _CORE + "swarm/task_store", _CORE + "config_store", "tests/fixtures/memory_bench/"),
    "pgvector": (*_DB, _CORE + "memory/", _CORE + "stores/knowledge", "tests/fixtures/memory_bench/"),
    "second-lock-pgvector": _DB,
    "recovery-drills": (_CORE + "backup/", _CORE + "db/", _CORE + "postgres", _CORE + "memory/",
                        _CORE + "shutdown", _CORE + "config_store", _CORE + "documents/", _UI + "health",
                        "scripts/service/", "scripts/deploy_live.py", "scripts/postgres_suite", "scripts/ci_reach.py"),
    "temporal-recovery-drill": (_CORE + "swarm/", _CORE + "runtime/", _CORE + "sandbox/",
                                _CORE + "runs/", _CORE + "tools/e2b", _CORE + "agent/effect"),
    "windows-selector-loop": (_CORE + "swarm/", _CORE + "safety/", _CORE + "mcp/", _CORE + "agent/graph_",
                              _CORE + "process", _CORE + "windows", _CORE + "web_acquire/",
                              "kazma-gateway/kazma_gateway/", "kazma-tui/kazma_tui/", "deploy/nginx"),
    "windows-only": ("setup", "scripts/service/", "scripts/windows_installer/", "scripts/ci_reach.py", "scripts/fast_test",
                     _CORE + "windows_", _CORE + "process", _CORE + "sandbox/", _CORE + "container_engine",
                     _CORE + "data_folder", _CORE + "path_refresh", _CORE + "security/owner_only"),
    "runtime-compatibility": (_CORE + "runtime", _CORE + "swarm/", _CORE + "mcp/", _CORE + "safety/",
                              _CORE + "agent/effect", _CORE + "agent/approval", _CORE + "config_store",
                              _CORE + "sandbox/", _CORE + "shutdown", _CORE + "process", _CORE + "runs/",
                              _CORE + "evaluation", _UI + "hitl", _UI + "approval", "deploy/k8s/",
                              "deploy/kubernetes/", "kazma-gateway/kazma_gateway/agent_handler/hitl",
                              "kazma-cli/kazma_cli/legacy"),
}


def full_plan(reason: str) -> dict:
    """None means the original unrestricted runner. An empty list means zero files."""
    return {"reason": reason, "unit": None, "e2e": None, "jobs": dict.fromkeys(SPECIALISTS, True)}


def workflow_tests() -> dict[str, set[str]]:
    """Read the literal job inventories before installing dependencies.

    test_ci_shards compares this small reader to the parsed YAML run steps.
    The browser shards name no file there: ci_shards says what they run.
    """
    import ci_shards

    jobs = {job: {file_of(entry) for entry in entries} for job, entries in _named_in_ci().items()}
    jobs["playwright-smoke"] = set(ci_shards.browser_files())
    return jobs


_TEST_PATH = re.compile(r"\btests/(?:e2e/)?test_\w+\.py\b(?:(?:::\w+)+(?:\[[^\]\"'\s]*\])?)?")


#: What starts another program of a line.
_RUNS_ANOTHER = {"env", "exec", "time", "timeout", "uv", "xvfb-run"}


def _commands(lines: Iterable[str]) -> Iterator[list[str]]:
    """The commands in *lines* that run tests, as words without their quotes:
    ``pytest`` and what it is given, or a script and what it is given. A path in
    a message, a comment, a filter or a condition is in none."""
    joined: list[list[str]] = []
    more = False  # the line before goes on in this one
    for line in lines:
        words = line.split()
        words = words[:next((at for at, word in enumerate(words) if word.startswith("#")), len(words))]
        if not words:
            continue
        goes_on, words = words[-1] == "\\", words[:-1] if words[-1] == "\\" else words
        # Folded text has no backslash: there it goes on while a line begins with a path or an option.
        if joined and (more or words and words[0].strip("\"'").startswith(("tests/", "--", "-m", "-k", "-q", "-v", "-r", "-p", "-n"))):
            joined[-1] += words
        else:
            joined.append(words)
        more = goes_on
    for words in joined:
        command: list[str] = []
        for word in [*words, ";"]:
            if word not in ("|", "||", "&&", ";", "&", ">", ">>", "2>&1"):
                command.append(word.rstrip(";"))
            if word in ("|", "||", "&&", "&") or word.endswith(";"):
                yield from _tests_of(command)
                command = []


def _tests_of(words: list[str]) -> Iterator[list[str]]:
    while words and (words[0] in ("-", "run:", "if", "!", "then", "else", "do") or "=" in words[0] and words[0].partition("=")[0].isidentifier()):
        words = words[1:]
    words = [word.strip("\"'") for word in words]
    if words and words[0] in _RUNS_ANOTHER:
        words = words[next((at for at, word in enumerate(words) if word in ("python", "python3", "pytest")), len(words)):]
    program, given = (words[0], words[1:]) if words else ("", [])
    if program == "pytest":
        yield words
    elif program in ("python", "python3"):
        module = next((at for at, pair in enumerate(zip(given, given[1:])) if pair == ("-m", "pytest")), None)
        if module is not None:
            yield given[module + 1:]
        elif given[:1] and given[0] in ("scripts/fast_test.py", "scripts/postgres_suite.py"):
            yield given


def _named_by(command: list[str]) -> set[str]:
    """The test files a command names, single tests by their pytest ids, and the files of a set of ``postgres_suite.py``."""
    import postgres_suite

    if command[0] == "pytest":
        return {found for word in command for found in _TEST_PATH.findall(word)}
    if command[0] == "scripts/postgres_suite.py" and "--set" in command:
        return set(postgres_suite.SETS.get(command[command.index("--set") + 1], ()))
    return set()


def _named_in(lines: Iterable[str]) -> set[str]:
    """What the commands in *lines* run by name."""
    return {name for command in _commands(lines) for name in _named_by(command)}


def _ci_jobs() -> dict[str, list[str]]:
    """The lines of each job of ci.yml, by its key. Lines, not YAML: CI's plan job has no parser."""
    jobs: dict[str, list[str]] = {}
    job = ""
    path = REPO / ".github/workflows/ci.yml"
    for line in path.read_text(encoding="utf-8").splitlines() if path.is_file() else ():
        header = re.fullmatch(r"  ([\w-]+):", line)
        if header:
            job = header[1]
            jobs[job] = []
        elif job:
            jobs[job].append(line)
    return jobs


def _named_in_ci() -> dict[str, set[str]]:
    """:func:`_named_in` of each job of ci.yml, by its key."""
    return {job: _named_in(lines) for job, lines in _ci_jobs().items()}


def named_whole(job: str) -> set[str]:
    """The files a job of ci.yml runs whole by name."""
    return whole_files(_named_in(_ci_jobs().get(job, ())))


def specialists(changed: list[str], near: list[str], inputs: dict[str, set[str]]) -> dict[str, bool]:
    import ci_reach
    import postgres_suite

    inputs = {job: set(files) for job, files in inputs.items()}
    # Use the same marker reader as the database jobs. Check only the nearby
    # files, including every changed test, instead of parsing the entire tree.
    for name in near:
        source = (REPO / name).read_text(encoding="utf-8")
        for marker in postgres_suite.MARKERS:
            if marker in source and postgres_suite.carries_marker(source, marker):
                inputs[marker].add(name)
        for group, (job, *_) in ci_reach.GROUPS.items():
            if ci_reach.of_group(group, source, name):
                inputs[job].add(name)
    folders = [folder for folder in map(package_folder, changed) if folder]
    return {job: bool(inputs[job].intersection(near)) or any(n.startswith(paths) for n in changed)
            or any(folder.startswith(paths) or any(p.startswith(folder) for p in paths) for folder in folders)
            for job, paths in SPECIALISTS.items()}


def package_folder(name: str) -> str | None:
    """The folder of a changed package initializer, which every module in it imports first; else None."""
    return name[:-len("__init__.py")] if Path(name).name == "__init__.py" else None


def always_run(gates: Iterable[str]) -> set[str]:
    """The unit files every pull request's plan and every handoff hold."""
    changelog = {p.relative_to(REPO).as_posix() for p in (REPO / "tests").glob("test_changelog*.py")}
    return MANDATORY.union(changelog, gates)


def reached_units(scan: dict) -> set[str]:
    """The unit files a change reaches, trimmed to no budget: those near it, and
    those with a test that reads a changed file's text, itself or through a helper.
    One answer for the pull request's plan (the Linux list too) and the coverage plan."""
    return set(scan["near"]).union(*scan["named"].values())


def every_unit(changed: list[str], roots: Iterable[str]) -> str:
    """Why a change runs every unit test, or nothing: which tests it reaches cannot be read from their text."""
    for name in changed:
        if not name.endswith(".py"):
            continue
        if package_folder(name) is not None:
            return f"package file: {name}"
        if not (REPO / name).is_file():
            return f"deleted or renamed Python file: {name}"
        if is_helper(name, roots):
            return f"shared test helper: {name}"
    return ""


def pr_plan(changed: list[str], *, scan: dict[str, list[str]] | None = None) -> dict:
    """One PR policy for Linux, the local preview and Actions. Never trim to Tier 2 time.

    Every job only for what decides the run itself (:func:`full_plan`). A change
    whose tests cannot be read from their text (:func:`every_unit`) runs every
    unit test; its browser and specialist jobs run where their paths match."""
    import fast_test

    roots = fast_test.TEST_DIRS
    if any("\ufffd" in name or name.splitlines() != [name] for name in changed):
        return full_plan("ambiguous diff")
    for name in changed:
        if (name in _GLOBAL or Path(name).name in _SHARED_CONFIG
                or name.startswith((".github/workflows/", ".github/actions/"))):
            return full_plan(f"shared configuration or CI runner: {name}")
    inputs = workflow_tests()
    if sum(not name.startswith(_WORDS) for name in changed) > MOST_CHANGED:
        # No scan, which reads every test once for each path: every unit test and browser file, the other jobs by path.
        tests = [n for n in changed if is_test_file(n, roots) and "e2e" not in Path(n).parts and (REPO / n).is_file()]
        return {"reason": f"over {MOST_CHANGED} changed paths", "unit": None, "e2e": None,
                "jobs": specialists(changed, tests, inputs)}
    wide = every_unit(changed, roots)
    if scan is None:
        scan = _scan(roots, changed, gates=True)
    helpers = [*(n for n in changed if is_helper(n, roots)), *scan.get("helpers", ())]
    over_all = [n for n in helpers if Path(n).name == "conftest.py"]
    if over_all:
        return full_plan(f"a conftest.py uses the changed helper: {over_all[0]}")
    unnamed = [n for n in scan["unmatched"] if n.endswith(".py") or not n.startswith(_WEB)]
    if unnamed and not wide:
        wide = f"no unit test names this product file: {unnamed[0]}"
    # A page no browser test names, the shell every page has, a helper the browser tests
    # share, and a package or a removed module of the app they all start.
    all_browsers = [*(n for n in scan["unmatched"] if n not in unnamed), *(n for n in changed if n.startswith(_SHELL)),
                    *(n for n in helpers if n.startswith("tests/e2e/")),
                    *(n for n in changed if n.startswith(_UI) and n.endswith(".py")
                      and (package_folder(n) is not None or not (REPO / n).is_file()))]
    smoke = inputs["playwright-smoke"]
    lifecycle = {n for n in inputs["unified-turn-lifecycle"] if n.startswith("tests/e2e/")}
    if smoke & lifecycle or (smoke | lifecycle) != set(scan["browser"]):
        raise ValueError("browser inventory differs from ci.yml")
    reached = reached_units(scan)
    units = sorted(always_run(scan["gates"]).union(reached, *(tests for _, tests in path_rules(changed))))
    missing = [n for n in units if not (REPO / n).is_file()]
    if missing:
        raise ValueError(f"Missing selected tests: {missing}")
    plan = {"reason": wide or (f"affected units, all browsers: {all_browsers[0]}" if all_browsers else "affected"),
            "unit": None if wide else units,
            "e2e": None if all_browsers else sorted(smoke.intersection(scan["browser near"])),
            "jobs": specialists(changed, sorted(reached), inputs)}
    # Keep the single environment value below the Linux argument limit: every unit test needs no list.
    if len(json.dumps(plan)) > 90000:
        plan = {**plan, "reason": "selection too large to transmit", "unit": None}
    return plan


def plan_files(base: str, near_minutes: float, *, gates: bool = False) -> dict:
    """Cache the expensive dependency scan only. Always budget against the current timings.

    ``here`` is what the tests part runs (:func:`listing`), chosen in this
    order while it fits *near_minutes*: the changed tests, the tests a path
    rule adds, the tests near the change (nearest first), all whole; then of
    the files measured short, their rule checks. ``left`` is what did not fit:
    CI runs it."""
    import ci_shards
    import fast_test

    changed = changed_files(base)
    roots = fast_test.TEST_DIRS
    key = _plan_key(roots, changed, gates)
    cache = wt_pytest.temp_root() / "kazma-prepush" / "plan-cache.json"
    try:
        entries = json.loads(cache.read_text(encoding="utf-8"))
        if not isinstance(entries, dict):
            entries = {}
    except (OSError, ValueError):
        entries = {}
    plan = entries.get(key)
    if not isinstance(plan, dict) or not all(
        isinstance(plan.get(k), list) and all(isinstance(n, str) for n in plan[k])
        for k in ("near", "gates", "browser", "browser near", "unmatched", "helpers")
    ) or not all(isinstance(plan.get(k), dict) for k in ("checks", "named")):
        plan = _scan(roots, changed, gates)
        entries[key] = plan
        # Concurrent clones may evict an entry, but never see a partial write.
        temp = cache.with_suffix(f".{os.getpid()}.tmp")
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            temp.write_text(json.dumps(dict(list(entries.items())[-12:])), encoding="utf-8")
            temp.replace(cache)
        except OSError as exc:
            print(f"[prepush] could not cache plan: {exc}", file=sys.stderr)
            temp.unlink(missing_ok=True)
    seconds = ci_shards.load_table("unit")
    held = required_local(changed) if gates else set()
    first = sorted(n for n in held if n in changed) + sorted(n for n in held if n not in changed)
    wanted = first + [n for n in plan["near"] if n not in held]
    whole, left = cut_to_budget(wanted, seconds, near_minutes * 60)
    used = sum(file_cost(name, seconds) for name in whole)
    # Of the other files only some functions: first those that read a changed file, then the short files' rule checks.
    reads = gate_scan.merged(*plan["named"].values()) if gates else {}
    short = quick_checks(plan["checks"], seconds) if gates else {}
    checks: dict[str, list[str]] = {}
    for name in [*sorted(reads), *sorted(short, key=lambda n: (seconds[n], n))]:
        cost = min(file_cost(name, seconds), QUICK_GATE_SECONDS + FILE_SECONDS)
        if name not in whole and name not in checks and used + cost <= near_minutes * 60:
            used += cost
            checks[name] = sorted({*reads.get(name, ()), *short.get(name, ())})
    return {**plan, "changed": changed, "near": [n for n in whole if n not in held], "left": left,
            "scan near": list(plan["near"]), "checks left": len({*reads, *short}.difference(whole, checks)),
            "here": listing(whole, checks)}


def extra_test(name: str) -> bool:
    """Outside pytest roots, use pyproject's prefix. Runner and product modules end in _test.py."""
    path = Path(name)
    return path.suffix == ".py" and path.name.startswith("test_")


#: Which changed path trips which tests, wherever they are: no test near the
#: path says so. Printed with the path, so a submitter learns the rule.
PATH_RULES: tuple[tuple[Callable[[str], bool], tuple[str, ...]], ...] = (
    (lambda n: n.startswith("scripts/") or "/" not in n or Path(n).name == "conftest.py",
     ("tests/test_install_edits_refused.py", "tests/test_script_stream_errors_gate.py")),
    (lambda n: n.endswith(".py") and (not (REPO / n).is_file() or Path(n).name in _SHARED_CONFIG
                                      or package_folder(n) is not None),
     ("tests/test_imports.py",)),
    (lambda n: Path(n).name in ("uv.lock", "pyproject.toml"),
     ("tests/test_dependency_floors.py", "tests/test_document_worker_locks.py")),
    (lambda n: n.startswith(("AGENTS.md", "docs/agents/")),
     ("tests/test_agents_md_names.py", "tests/test_agents_md_split.py")),
    (lambda n: n.startswith("scripts/postgres_suite"),
     ("tests/test_postgres_suite.py", "tests/test_kazmas_own_database.py")),
    (lambda n: n.startswith(_CORE + "x_api/"),
     ("tests/test_product_knowledge.py", "tests/test_memory_prefix_rule.py")),
    # The runner's own tests: what they check is in scripts/, whichever file of it changed.
    (lambda n: n.startswith("scripts/"),
     tuple(f"tests/test_{name}.py" for name in (
         "ci_delivery", "fast_test_runner", "gate_scan", "prepush", "prepush_jobs"))),
)


def path_rules(changed: list[str]) -> list[tuple[list[str], tuple[str, ...]]]:
    """Each rule the change trips: the paths that tripped it, and its tests."""
    tripped = [([n for n in changed if rule(n)], tests) for rule, tests in PATH_RULES]
    return [(paths, tests) for paths, tests in tripped if paths]


def required_local(changed: list[str]) -> set[str]:
    """These files have a local runner. Only the additional matches are budgeted."""
    import fast_test

    names = {n for n in changed if (is_test_file(n, fast_test.TEST_DIRS) or (n.startswith("examples/") and extra_test(n)))
             and "e2e" not in Path(n).parts and (REPO / n).is_file()}
    return names.union(*(tests for _, tests in path_rules(changed)))


def why(plan: dict, selection: dict | None, *, most: int | None = 8) -> list[str]:
    """One line for each reason a path added checks here (*most*; None: all), with what the budget left to CI."""
    here = {file_of(entry) for entry in plan["here"]}
    lines = []
    for paths, tests in path_rules(plan["changed"]):
        more = f" (and {len(paths) - 1} more)" if len(paths) > 1 else ""
        rest = [n for n in tests if n not in here]
        lines.append(f"{paths[0]}{more} changed -> {', '.join(n for n in tests if n in here) or 'nothing here'}"
                     + (f"; left to CI: {', '.join(rest)}" if rest else ""))
    for name, tests in plan["named"].items():
        extra = [n for n in tests if n in here]
        if extra:
            lines.append(f"{name} changed -> the tests that read it in {len(extra)} files: "
                         + (", ".join(extra[:3]) + "..." if most and len(extra) > 3 else ", ".join(extra)))
    if most and len(lines) > most:
        lines[most:] = [f"{len(lines) - most} more rules (--list says them all)"]
    for kind, what in (("unit", "every test"), ("e2e", "every browser file")):
        if selection and selection.get(kind, []) is None:
            lines.append(f"CI runs {what} -> {selection['reason']}")
            break
    return lines


# ── the check ────────────────────────────────────────────────────────────

def candidate(base: str) -> dict[str, str]:
    """Bind a result to the commit, staging, the exact files tested and where
    the change starts.

    ``start`` is the merge base. It decides what changed, and so what ran; the
    *base* itself moves whenever any worktree of the clone fetches, and is kept
    only to be told (:func:`same_candidate`)."""
    if untracked_files():
        raise ValueError("stage new files first (git add) so git-based gates see them")
    with tempfile.TemporaryDirectory(prefix="kazma-candidate-") as folder:
        newest, head = git("rev-parse", "--end-of-options", base + "^{commit}", "HEAD^{commit}").split()[-2:]
        return {"base": newest, "start": git("merge-base", newest, head).strip(), "head": head, "index": git("write-tree").strip(),
                "tree": snapshot_tree(Path(folder), include_new=False)}


def check_changelog(source: dict[str, str]) -> None:
    """Reuse CI's validator even before committing, without moving a ref."""
    import refresh_repository

    head = source["head"]
    if source["tree"] != tree_of(head):
        head = snapshot_commit(source["tree"], head)
    refresh_repository.check_pr(source["base"], head)


_BASE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._/-]{0,199}(?:[~^][0-9]{0,4}){0,9}")


def base_ref(text: str) -> str:
    """``--base`` as given, refused where it is read: every git call after it
    takes a value of a ref's shape."""
    if not _BASE.fullmatch(text) or ".." in text:
        raise argparse.ArgumentTypeError(f"not a git ref: {text[:80]!r} (a branch, tag or commit, such as origin/main)")
    return text


def changelog_problem(base: str) -> str:
    """Why CI's changelog check would refuse this change, or nothing."""
    try:
        check_changelog(candidate(base))
    except (ValueError, RuntimeError, OSError, subprocess.CalledProcessError) as exc:
        return str(exc) or type(exc).__name__
    return ""


def choose_parts(only: str | None, skip: str | None) -> list[str]:
    def parse(text: str) -> list[str]:
        names = [n.strip() for n in text.split(",") if n.strip()]
        unknown = sorted(set(names) - set(PARTS))
        if unknown:
            raise SystemExit(f"[prepush] no such part: {', '.join(unknown)} (parts: {', '.join(PARTS)})")
        return names

    chosen = parse(only) if only else list(DEFAULT_PARTS)
    left_out = parse(skip) if skip else []
    return [p for p in PARTS if p in chosen and p not in left_out]


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    ap.add_argument("--base", type=base_ref, default="origin/main", help="what the change is measured against")
    ap.add_argument("--near", action="store_true", help="also the browser files near the change")
    ap.add_argument("--all-browsers", action="store_true", help="every browser file")
    ap.add_argument("--only", default=None, metavar="PARTS", help=f"only these parts: {','.join(PARTS)}")
    ap.add_argument("--skip", default=None, metavar="PARTS", help="every part but these")
    ap.add_argument("--whole", action="store_true", help="the whole suite in the Linux container")
    ap.add_argument("--near-minutes", type=float, default=NEAR_MINUTES,
                    help="what the tests part may choose, in measured minutes of one process (default %(default)s)")
    ap.add_argument("--processes", type=int, default=None, help="pytest processes of the tests part")
    ap.add_argument("--browsers", type=int, default=None, help="browser files at a time")
    ap.add_argument("--cores", type=int, default=None,
                    help="use at most this many CPU cores, 0 for all (default: the machine's setting in the main "
                         "checkout's .kazma/fast_test.json, else all); split between here and the Linux container")
    ap.add_argument("--list", action="store_true", help="say what would run here and in CI, and run nothing")
    # What the check was called before it was the only one, and the hook an older clone may still hold.
    ap.add_argument("--quick", "--commit", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--verify-push", nargs="*", default=None, help=argparse.SUPPRESS)
    return ap


def selected_parts(args: argparse.Namespace) -> list[str]:
    parts = choose_parts(args.only, args.skip)
    for required, active in (("linux", args.whole), ("browser", args.all_browsers or args.near)):
        if active and required not in parts:
            if args.only or required in (args.skip or "").split(","):
                raise SystemExit(f"[prepush] conflicting options exclude {required}")
            parts.append(required)
    if not parts:
        raise SystemExit("[prepush] no parts selected")
    return parts


def heavy(args: argparse.Namespace, parts: list[str]) -> bool:
    """A run of many minutes on most of the machine, which the live install and
    other agents share: one at a time. The check itself runs beside anything."""
    return not args.list and ("linux" in parts or args.whole or args.all_browsers)


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.verify_push is not None:
        print("[prepush] the push check is gone: CI judges a pull request. Delete .git/hooks/pre-push of this clone.")
        return 0
    parts = selected_parts(args)

    python = find_python()
    prepare_environment(python)
    if argv is None and Path(sys.executable).resolve() != python.resolve():
        return subprocess.call([str(python), "-P", str(Path(__file__).resolve()), *sys.argv[1:]], cwd=REPO)
    with contextlib.suppress(AttributeError, ValueError):
        sys.stdout.reconfigure(errors="replace")

    needs_lock = heavy(args, parts)
    with only_one(required=needs_lock) as alone:
        if not args.list:
            running = other_runs(required=True) if needs_lock and alone else []
            if not alone:
                running.append("another heavy prepush")
            if running:
                print(f"[prepush] refused: {'; '.join(running)} is running. One at a time (the check itself needs no turn).")
                return 2
            wrong = imports_this_checkout(python)
            if wrong:
                print(f"[prepush] refused: {wrong}")
                return 2
        return run_parts(args, parts)


def run_parts(args: argparse.Namespace, parts: list[str]) -> int:
    import ci_shards

    started = time.monotonic()
    lower_priority()
    quiet = quiet_cores(args.cores, os.cpu_count() or 1, "linux" in parts)
    if not args.list:
        quiet = hold(quiet)
    plan = plan_files(args.base, args.near_minutes, gates=args.list or args.whole or bool({"tests", "linux"} & set(parts)))
    tests = plan["here"]
    browser = plan["browser"] if args.all_browsers else plan["browser near"]
    selection = None
    if args.list or ("linux" in parts and not args.whole):
        selection = pr_plan(plan["changed"], scan={**plan, "near": plan["scan near"]})
    linux = None if args.whole or selection is None or selection["unit"] is None else selection["unit"]
    count = sized(parts, linux is None and "linux" in parts, available_gb(), quiet)
    count = {**count, "tests": args.processes or count["tests"], "browser": args.browsers or count["browser"]}
    print(f"[prepush] {len(plan['changed'])} files changed against {args.base}: {len(plan['near'])} test files near them, "
          f"{len(plan['gates'])} with rule checks, {len(browser)} browser files; parts: {', '.join(parts)}", flush=True)
    if quiet.held or quiet.note:
        print(quiet.line() if quiet.held else f"[prepush] {quiet.note}", flush=True)
    print("[prepush] at a time: " + ", ".join(f"{p} {n}" for p, n in count.items() if p in parts), flush=True)
    if "browser" in parts and not args.all_browsers:
        print(f"[prepush] browser: {len(browser)} near the change (--all-browsers for every file)", flush=True)
    if "tests" in parts:
        whole = whole_files(tests)
        print(f"[prepush] tests: {len(whole)} whole files and {len(tests) - len(whole)} rule checks, "
              f"{count['tests']} at a time, stopped after {CHECK_SECONDS:g} s", flush=True)
        for line in why(plan, selection, most=None if args.list else 8):
            print(f"[prepush] {line}")
        if plan["left"] or plan["checks left"]:
            print(f"[prepush] tests: left to CI (--near-minutes {args.near_minutes:g}): {len(plan['left'])} files"
                  f"{': ' + ', '.join(plan['left'][:5]) + ('...' if len(plan['left']) > 5 else '') if plan['left'] else ''}, "
                  f"and the rule checks of {plan['checks left']} more")
    if "linux" in parts:
        print(f"[prepush] linux: {'full suite' if linux is None else f'{len(linux)} PR unit files'} on Docker Desktop")
    for name in untracked_files():
        print(f"[prepush] git does not track {name}: the gates that read git do not see it (git add it)")
    if args.list:
        print("[prepush] PR plan: " + ci_shards.describe(selection))
        if "tests" in parts:
            print("Local units: " + ", ".join(tests))
        for kind in ("unit", "e2e"):
            if selection[kind] is not None:
                print(f"PR {kind}: " + ", ".join(selection[kind]))
        for title in ("near", "gates", "left"):
            print(f"\n{title}:\n  " + "\n  ".join(plan[title] or ["none"]))
        print("\nbrowser:\n  " + "\n  ".join(browser or ["none"]))
        return 0

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    py = sys.executable
    slower = quiet.host_factor()
    work = {
        "tests": lambda p: run_tests(p, tests, count["tests"], quiet),
        "linux": lambda p: run_linux(p, linux or [], count["linux"], linux is None, quiet),
        "browser": lambda p: run_browser(p, browser, count["browser"], quiet),
        "ruff": lambda p: run_commands(p, [locked_tool("lint", c) for c in ci_commands("lint", "ruff")], slower),
        "bandit": lambda p: run_commands(p, [locked_tool("scan", c) for c in ci_commands("security", "bandit")], slower),
        "readme": lambda p: run_commands(p, [[py, "-P", "scripts/generate_metrics.py", "--check-readme"],
                                             [py, "-P", "scripts/check_js_syntax.py"], [py, "-P", "scripts/agents_md.py", "check"]],
                                         slower),
    }
    empty = {"tests": not tests, "linux": linux == [], "browser": not browser}

    def changelog(part: Part) -> None:
        part.failures = changelog_problem(args.base)
        part.ok, part.note = not part.failures, "the entry CI asks for"

    if not args.only:  # the whole check: a part asked for by name is that part
        work["changelog"] = changelog

    def one(name: str) -> Part:
        part = Part(name)
        begun = time.monotonic()
        try:
            if empty.get(name):
                part.ok, part.note = True, "nothing near the change"
            else:
                work[name](part)
        except Exception as exc:  # noqa: BLE001 - a part that breaks is a part that failed, said
            part.ok, part.nothing, part.failures = False, False, f"{type(exc).__name__}: {exc}"
        part.seconds = time.monotonic() - begun
        print(f"[prepush] {name}: {'ok' if part.ok else 'nothing ran' if part.nothing else 'FAILED'} in {part.seconds:.0f} s ({part.note or 'see below'})",
              flush=True)
        return part

    names = [*(["changelog"] if "changelog" in work else []), *parts]
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(names)) as pool:
            done = list(pool.map(one, names))
    except KeyboardInterrupt:
        stop_everything()
        raise
    failed = [p for p in done if not p.ok and not p.nothing]
    idle = [p for p in done if p.nothing]
    for part in failed:
        print(f"\n[prepush] ===== {part.name} FAILED (all of it: {part.log}) =====\n{part.failures[:12000]}")
    for part in idle:
        print(f"\n[prepush] {part.name}: no test near the change runs here, so nothing was checked and nothing failed:\n{part.failures[:4000]}")
    ended = ("FAILED: " + ", ".join(p.name for p in failed) if failed else
             "ok, but nothing checked by " + ", ".join(p.name for p in idle) if idle else "all ok")
    print(f"\n[prepush] {ended} in {(time.monotonic() - started) / 60:.1f} minutes. CI judges the rest: push as a draft pull request.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
