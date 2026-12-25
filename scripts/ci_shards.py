#!/usr/bin/env python
"""Which CI shard runs which test file.

CI's ``Tests`` job ran the whole suite on one 4-core runner (52 to 82 minutes)
and ``Playwright smoke`` every browser file one after another (34 minutes);
every other job takes 8 minutes or less. Both are now matrix shards
(``.github/workflows/ci.yml``), with an aggregate job that keeps the name
branch protection requires.

A file's shard depends only on its own path, the number of shards and the
committed table of measured durations (``scripts/ci_test_durations.json``):

* a file in the table goes where the greedy balance of the whole table puts it
  (longest first, each to the least loaded shard);
* a file that is not (a new one) goes to the shard its path's SHA-256 names.

So a shard can be computed for any file on any machine, adding or removing a
file moves no other file, and no file can be in two shards or in none. One
exception: every shard of a pull request also runs :data:`ALWAYS_RUNS`. The
gate is ``tests/test_ci_shards.py``.

The table is refreshed from a CI run, whose shards upload what they measured::

    python scripts/ci_shards.py update <run id>      # needs gh
    python scripts/ci_shards.py show 12              # the balance it gives
    python scripts/ci_shards.py show 8 --kind e2e

and the browser shards are run through this file (one pytest process)::

    python scripts/ci_shards.py e2e --shard 2/8

A new file in tests/e2e joins them by being there (``browser_files``).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TABLE = Path(__file__).resolve().parent / "ci_test_durations.json"

#: The two kinds of shard, and what one browser test may take. The browser
#: steps had 180 to 900 s each; the longest browser test takes about 50 s.
KINDS = ("unit", "e2e")
E2E_TEST_TIMEOUT = 600

#: The files ci.yml's unified-turn-lifecycle job runs, each as a step with its
#: own time limit. The browser shards run every other file of tests/e2e.
LIFECYCLE = frozenset(f"tests/e2e/test_{name}.py" for name in (
    "chunked_stream_browser", "first_token_latency", "plan_fence_reload", "turn_notes_route", "turn_time_limit",
    "unified_turn_app_graph", "unified_turn_browser", "unified_turn_concurrency", "unified_turn_many_gates",
    "unified_turn_recovery", "unified_turn_restart",
))

#: Most shards of each kind, for a full run and a pull request's. Where the
#: table stops giving: a unit shard runs four processes, and at 12 shards the
#: longest takes 358 s while the longest file alone takes 354 (717 s at six);
#: a browser shard takes 586 s at eight, its longest file 528 (1,169 at four).
#: A full run starts about 50 jobs; GitHub's Team plan runs 60 at once.
MOST_SHARDS = {"unit": 12, "e2e": 8}

#: What each shard uploads for the table: ``test-durations-unit-3``.
DURATIONS = "test-durations-"

#: The share of the table's files a run may leave out and still be the whole
#: suite's: one that measured less (a pull request's selection) is not.
_MOST_LEFT_OUT = 0.10


def load_table(kind: str, path: Path = TABLE) -> dict[str, float]:
    """The measured seconds of each file of *kind* (``unit`` or ``e2e``)."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return {str(name): float(seconds) for name, seconds in (data.get(kind) or {}).items()}


def balance(weights: dict[str, float], count: int) -> dict[str, int]:
    """Greedy balance: longest first, each to the least loaded of *count*
    bins; ties by path and by the lower bin, so the answer is one answer."""
    loads = [0.0] * count
    bins: dict[str, int] = {}
    for name in sorted(weights, key=lambda n: (-weights[n], n)):
        target = min(range(count), key=lambda i: (loads[i], i))
        bins[name] = target
        loads[target] += weights[name]
    return bins


def fallback_bin(name: str, count: int) -> int:
    """The bin of a file nobody has measured: a stable hash of its path."""
    return int.from_bytes(hashlib.sha256(name.encode("utf-8")).digest()[:8], "big") % count


def assign(files: Iterable[str], count: int, kind: str, table: dict[str, float] | None = None) -> list[list[str]]:
    """*files* (repository paths with ``/``) dealt to *count* shards, each in
    the order given."""
    if count < 1:
        raise ValueError("at least one shard")
    table = load_table(kind) if table is None else table
    bins = balance(table, count)
    shards: list[list[str]] = [[] for _ in range(count)]
    for name in files:
        shards[bins[name] if name in bins else fallback_bin(name, count)].append(name)
    return shards


def parse_shard(text: str) -> tuple[int, int]:
    """``K/N``, shards counted from 1."""
    try:
        which, count = (int(part) for part in text.split("/"))
    except ValueError:
        raise argparse.ArgumentTypeError(f"not K/N: {text!r}") from None
    if not 1 <= which <= count:
        raise argparse.ArgumentTypeError(f"no shard {which} of {count}")
    return which, count


def _file_that_ran(classname: str, written_in: str) -> str:
    """The test file a report's case belongs to. Its ``file`` is where the test
    is WRITTEN: for a case a browser file imports from ``_guide_browser_cases.py``
    that helper, which no shard runs. Its class name starts with the dotted
    path of the file that RAN it."""
    parts = classname.split(".")
    for count in range(1, len(parts) + 1):
        name = "/".join(parts[:count]) + ".py"
        if (REPO / name).is_file():
            return name
    return written_in.replace("\\", "/")


def durations_of(junit: Path) -> dict[str, float]:
    """Seconds per test file in a pytest ``xunit1`` report."""
    from xml.etree import ElementTree

    seconds: dict[str, float] = {}
    # The report is the one this run's own pytest wrote.
    for case in ElementTree.parse(junit).getroot().iter("testcase"):  # nosec B314 - our own pytest's report
        name = _file_that_ran(case.get("classname") or "", case.get("file") or "")
        if name:
            seconds[name] = seconds.get(name, 0.0) + float(case.get("time") or 0.0)
    return seconds


def passed_in(junit: Path) -> int:
    """How many tests of a pytest report ran and passed. A case that passed holds no outcome."""
    from xml.etree import ElementTree

    if not junit.is_file():
        return 0
    return sum(all(case.find(outcome) is None for outcome in ("skipped", "failure", "error"))
               for case in ElementTree.parse(junit).getroot().iter("testcase"))  # nosec B314 - our own pytest's report


JUNIT_OPTIONS = ("-o", "junit_family=xunit1", "-o", "junit_duration_report=total")


def contained(path: Path) -> Path:
    """*path*, inside the repository or a temporary folder: what these scripts
    read and write by a path on their command line is there, or refused."""
    roots = [REPO, Path(tempfile.gettempdir())]
    if os.environ.get("RUNNER_TEMP"):
        roots.append(Path(os.environ["RUNNER_TEMP"]))
    full = Path(path).resolve()
    if not any(full.is_relative_to(root.resolve()) for root in roots):
        raise SystemExit(f"[ci-shards] refused: {full} is not inside the repository or a temporary folder")
    return full


def write_durations(path: Path, kind: str, seconds: dict[str, float], **also: object) -> None:
    """The seconds under *kind*, and beside them what else the run says."""
    path = contained(path)
    text = json.dumps({kind: {k: round(v, 2) for k, v in sorted(seconds.items())}, **also}, indent=1)
    path.write_text(text + "\n", encoding="utf-8", newline="\n")


def plan_shards(plan: dict, kind: str) -> list[int]:
    """Never schedule a sparse selected matrix with an empty partition. A plan
    with no file of this kind has no shard: its job does not run (``deep_jobs``)."""
    files = plan[kind]
    if files == []:
        return []
    count = MOST_SHARDS[kind]
    if files is not None:
        count = min(count, len(files))
        while count > 1 and not all(assign(files, count, kind)):
            count -= 1
    return list(range(1, count + 1))


def describe(plan: dict) -> str:
    counts = [f"{kind}: {'all' if plan[kind] is None else len(plan[kind])} "
              f"({len(plan_shards(plan, kind))} shards)" for kind in KINDS]
    return "; ".join([plan["reason"], *counts, "specialists: " + (
        ", ".join(job for job, run in plan["jobs"].items() if run) or "none")])


def event_plan(event: str, payload: dict) -> dict:
    import ci_delivery
    import prepush

    if event != "pull_request":
        return prepush.full_plan(event)
    pr = payload.get("pull_request") or {}
    # A label starts no run of its own (that would cancel the one in
    # progress), and a rerun carries the labels of the day the event was
    # sent. So the pull request is asked for the labels it has now.
    try:
        labels = ci_delivery.api(f"pulls/{int(pr['number'])}")["labels"] if "number" in pr else pr.get("labels", [])
        full = any(label["name"].casefold() == "full-ci" for label in labels)
    except ci_delivery.UNKNOWN:
        return prepush.full_plan("the labels could not be read")
    if full:
        return prepush.full_plan("full-ci label")
    base = pr.get("base", {}).get("sha")
    if not base:
        return prepush.full_plan("no base commit")
    try:
        changed = prepush.changed_files(base)
    except (OSError, RuntimeError):
        return prepush.full_plan("base diff unavailable")
    return prepush.pr_plan(changed)


def deep_jobs(plan: dict) -> dict[str, bool]:
    """Whether each deep job of ci.yml runs. Its condition and the required
    summary over it both read this one answer."""
    if plan.get("queue_run"):
        return dict.fromkeys(("tests", "playwright-smoke", "unified-turn-lifecycle", *plan["jobs"]), False)
    return {"tests": plan["unit"] != [], "playwright-smoke": plan["e2e"] != [],
            "unified-turn-lifecycle": True, **plan["jobs"]}


def queued_plan(run: dict, repository: str) -> dict:
    """No deep job: the merge queue's run already tested this very commit."""
    plan = event_plan("push", {})
    link = f"https://github.com/{repository}/actions/runs/{run['id']}"
    return {"reason": f"tested by the merge queue in {link} (attempt {run['attempt']}), not repeated here",
            "unit": [], "e2e": [], "jobs": dict.fromkeys(plan["jobs"], False), "queue_run": run["id"]}


def publish_plan() -> int:
    """One compact JSON output, passed as data via env, never as shell source."""
    import ci_delivery

    event = os.environ["GITHUB_EVENT_NAME"]
    payload = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    sha, repository = os.environ["GITHUB_SHA"], os.environ.get("GITHUB_REPOSITORY", "")
    run, why = ci_delivery.queue_evidence(event, os.environ.get("GITHUB_RUN_ATTEMPT", ""), sha, repository)
    plan = queued_plan(run, repository) if run else event_plan(event, payload)
    if event == "push" and not run:
        plan["reason"] = f"push, full plan: {why}"
    plan["sha"] = sha
    for kind in KINDS:
        plan[kind + "_shards"] = plan_shards(plan, kind)
    summary = describe(plan)
    plan["jobs"] = deep_jobs(plan)
    print(summary)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as stream:
        print(summary, file=stream)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        print("selection=" + json.dumps(plan, separators=(",", ":")), file=stream)
    return 0


def selected_files(kind: str, shard: tuple[int, int], inventory: list[str]) -> list[str] | None:
    plan = json.loads(os.environ["CI_SELECTION"])
    files = plan[kind]
    if plan["sha"] != os.environ["GITHUB_SHA"]:
        raise ValueError("selection for another commit")
    if files is not None and (not isinstance(files, list) or files != sorted(set(files))
                              or not set(files).issubset(inventory)):
        raise ValueError("invalid selection")
    if kind == "unit" and files is not None:
        import prepush

        if not prepush.MANDATORY.issubset(files):
            raise ValueError("mandatory gates missing")
    numbers = plan_shards(plan, kind)
    if numbers != plan[kind + "_shards"] or len(numbers) != shard[1]:
        raise ValueError("wrong shard count")
    return files


#: The one file every shard of a pull request runs, whatever else it holds:
#: plain functions on the standard library, so nothing can skip or miss it
#: (2 s in CI). Named, not chosen: the quickest gate of the durations table was
#: another after a refresh, and could be one that skips itself.
#: ``test_the_gate_every_shard_is_given_runs_and_passes_here`` runs it.
ALWAYS_RUNS = "tests/test_actions_pinned_by_sha.py"


def with_a_gate(files: list[str]) -> list[str]:
    """*files* of a selected shard, and :data:`ALWAYS_RUNS`.

    ``fast_test.py`` calls a run that passed nothing an error. A pull request
    that only changes a test of Postgres, Windows or a browser gave its file a
    shard of its own, where all of it skips: of 2,566 files 29 pass nothing in
    these jobs (2026-12-24). With this file a shard that passed nothing is
    broken, and never the change's doing."""
    return files if ALWAYS_RUNS in files else [*files, ALWAYS_RUNS]


def prepare_unit(shard: tuple[int, int], path: Path) -> int:
    files = selected_files("unit", shard, unit_files())
    if files is None:
        print("full")
    else:
        mine = assign(files, shard[1], "unit")[shard[0] - 1]
        if not mine:
            raise ValueError("empty unit partition")
        mine = with_a_gate(mine)
        contained(path).write_text("".join(n + "\n" for n in mine), encoding="utf-8")
        print("affected")
    return 0


def run_e2e(shard: tuple[int, int], files: list[str], durations: Path | None, *, planned: bool = False) -> int:
    """Run this shard's browser files as one pytest process; its exit code.

    A shard that passed nothing fails, and unlike a unit shard it needs no gate
    beside its files (:func:`with_a_gate`): only here does a browser test run,
    and what a whole file asks for (Playwright, uvicorn, httpx, Pillow) this job
    installs. A whole run passed 645 tests and skipped none (2026-12-23)."""
    missing = [name for name in files if not (REPO / name).is_file()]
    repeated = sorted({name for name in files if files.count(name) > 1})
    if missing or repeated:
        print(f"[ci-shards] files that do not exist: {missing}; named twice: {repeated}")
        return 2
    if planned:
        selected = selected_files("e2e", shard, files)
        if selected is not None:
            files = [name for name in files if name in selected]
    which, count = shard
    mine = assign(files, count, "e2e")[which - 1]
    print(f"[ci-shards] shard {which} of {count}: {len(mine)} of {len(files)} browser files", flush=True)
    if not mine:
        print("[ci-shards] this shard has no file: too many shards for the list")
        return 2
    with tempfile.TemporaryDirectory(prefix="kazma-e2e-shard-") as folder:
        report = Path(folder) / "junit.xml"
        code = subprocess.call([sys.executable, "-P", "-m", "pytest", *mine, "-q", f"--timeout={E2E_TEST_TIMEOUT}",
                                f"--junitxml={report}", *JUNIT_OPTIONS], cwd=str(REPO))
        if durations is not None and report.is_file():
            write_durations(durations, "e2e", durations_of(report))
        if code == 0 and not passed_in(report):
            print("[ci-shards] no browser test passed in this shard: all skipped, so nothing was checked")
            return 2
    return code


def unit_files() -> list[str]:
    """The files the Tests shards run: exactly what ``fast_test.py`` collects."""
    if str(Path(__file__).resolve().parent) not in sys.path:
        sys.path.append(str(Path(__file__).resolve().parent))
    import fast_test

    return [f.relative_to(REPO).as_posix() for f in fast_test.discover_test_files()]


def e2e_files() -> list[str]:
    return sorted(f.relative_to(REPO).as_posix() for f in (REPO / "tests" / "e2e").glob("test_*.py"))


def browser_files() -> list[str]:
    """The files the browser shards run: what is in tests/e2e, less LIFECYCLE."""
    present = e2e_files()
    gone = sorted(LIFECYCLE.difference(present))
    if gone:
        raise ValueError(f"LIFECYCLE names files that do not exist: {gone}")
    return [name for name in present if name not in LIFECYCLE]


def durations_missing(names: Iterable[str]) -> list[str]:
    """What keeps *names*, a run's artifacts, from being every shard's
    durations: one that is not there, or one of a shard that is not."""
    held = {name for name in names if name.startswith(DURATIONS)}
    whole = dict.fromkeys(KINDS)  # a plan of every file, as a full run has
    return sorted(held ^ {f"{DURATIONS}{kind}-{n}" for kind in KINDS for n in plan_shards(whole, kind)})


def _downloaded(folder: Path) -> dict[str, dict[str, float]]:
    """The seconds of each kind's files that the shards uploaded, or a ValueError.
    ``gh`` leaves an expired artifact out and calls the download a success."""
    wrong = durations_missing(path.name for path in folder.iterdir())
    if wrong:
        raise ValueError(f"not one upload of each shard ({', '.join(wrong)})")
    measured: dict[str, dict[str, float]] = {kind: {} for kind in KINDS}
    for path in sorted(folder.iterdir()):
        kind = path.name.removeprefix(DURATIONS).partition("-")[0]
        try:
            seconds = {str(k): float(v) for k, v in
                       json.loads((path / "test-durations.json").read_text(encoding="utf-8"))[kind].items()}
        except (OSError, ValueError, LookupError, TypeError, AttributeError) as exc:
            raise ValueError(f"{path.name} cannot be read ({type(exc).__name__})") from exc
        if not seconds:
            raise ValueError(f"{path.name} measured no file")
        measured[kind].update(seconds)
    return measured


def update(run_id: int) -> int:
    """Merge the durations a CI run's shards uploaded into the table. A
    ValueError, and the table as it was, when they are not the whole suite's."""
    with tempfile.TemporaryDirectory(prefix="kazma-durations-") as folder:
        done = subprocess.run(["gh", "run", "download", str(run_id), "--pattern", "test-durations-*", "--dir", folder],
                              cwd=str(REPO))
        if done.returncode:
            return done.returncode
        data = json.loads(TABLE.read_text(encoding="utf-8"))
        current = {"unit": set(unit_files()), "e2e": set(e2e_files())}
        try:
            measured = _downloaded(Path(folder))
            for kind in KINDS:
                known = (set(data.get(kind) or {}) & current[kind]) - LIFECYCLE
                left_out = known - set(measured[kind])
                if len(left_out) > _MOST_LEFT_OUT * len(known):
                    raise ValueError(f"it measured only {len(known) - len(left_out)} of the {len(known)} {kind} files in the table")
        except ValueError as exc:
            raise ValueError(f"CI run {run_id} holds no complete test durations: {exc}. {TABLE.name} is unchanged") from exc
    for kind in KINDS:
        merged = {**(data.get(kind) or {}), **{k: max(v, 0.1) for k, v in measured[kind].items()}}
        # A file that is gone leaves the table here, and only here.
        data[kind] = {k: round(float(v), 1) for k, v in sorted(merged.items()) if k in current[kind]}
        print(f"[ci-shards] {kind}: {len(measured[kind])} measured, {len(data[kind])} in the table")
    data["measured"] = f"CI run {run_id}"
    TABLE.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    return 0


def show(count: int, kind: str) -> int:
    files = unit_files() if kind == "unit" else browser_files()
    table = load_table(kind)
    for n, names in enumerate(assign(files, count, kind, table), 1):
        seconds = sum(table.get(name, 0.0) for name in names)
        fresh = sum(1 for name in names if name not in table)
        print(f"shard {n}/{count}: {len(names)} files, {seconds:.0f} s measured, {fresh} not measured yet")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("plan", help="publish the CI plan for this event")
    unit = sub.add_parser("unit", help="prepare the selected partition for fast_test")
    unit.add_argument("--shard", type=parse_shard, required=True)
    unit.add_argument("--out", type=Path, required=True)
    run = sub.add_parser("e2e", help="run this shard of the browser files")
    run.add_argument("--shard", type=parse_shard, required=True)
    run.add_argument("--durations-json", type=Path, default=None)
    run.add_argument("--planned", action="store_true")
    up = sub.add_parser("update", help="refresh the durations table from a CI run")
    up.add_argument("run_id", type=int)
    listing = sub.add_parser("show", help="the balance the table gives")
    listing.add_argument("count", type=int)
    listing.add_argument("--kind", choices=KINDS, default="unit")
    args = ap.parse_args(argv)
    if args.command == "plan":
        return publish_plan()
    if args.command == "unit":
        return prepare_unit(args.shard, args.out)
    if args.command == "e2e":
        return run_e2e(args.shard, browser_files(), args.durations_json, planned=args.planned)
    if args.command == "update":
        try:
            return update(args.run_id)
        except ValueError as exc:
            print(f"[ci-shards] {exc}", file=sys.stderr)
            return 1
    return show(args.count, args.kind)


if __name__ == "__main__":
    raise SystemExit(main())
