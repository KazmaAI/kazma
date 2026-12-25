"""Gate expensive CI jobs, summarize a PR's submissions without changing it,
and keep the one issue that says whether CI on main is failing."""
from __future__ import annotations

import argparse
import ast
import base64
import json
import os
import re
import subprocess
import sys
import zipfile
from collections.abc import Callable
from datetime import datetime
from functools import cache
from io import BytesIO
from pathlib import Path
from urllib.parse import urlencode

#: The checks the deep stage waits for. Each ends within a minute.
FAST = ("compile-check", "lint", "js-check", "shipped-install")

#: Early checks that run beside the deep stage, and the required check that
#: blocks a merge when one is red or missing: its own name in the ruleset, or
#: the summary that reads its result (tests/test_ci_delivery.py holds both).
BESIDE = {"fresh-imports": "Every module imports on its own", "security": "Security Scan",
          "readme-metrics": "Tests", "sonar-merge": "Tests"}


def blockers(event: str, checks: dict) -> list[str]:
    """The sub-minute checks that are red or missing. Any one withholds the deep stage."""
    if event not in ("pull_request", "merge_group", "push", "schedule"):
        raise ValueError("unsupported CI event")
    return [key for key in FAST if checks.get(key, {}).get("result") != "success"]


def gate() -> int:
    checks = json.loads(os.environ["CHECKS"])
    blocked = blockers(os.environ["GITHUB_EVENT_NAME"], checks)
    lines = ["## Submission checks", ""]
    for key in FAST:
        status = checks.get(key, {}).get("result", "missing")
        lines.append(f"- {key} — {status}")
    lines.append("Deep checks blocked." if blocked else "Deep checks can start.")
    lines += ["", "Running beside them, each able to block the merge:"]
    lines += [f"- {key} — through `{check}`" for key, check in BESIDE.items()]
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as stream:
        print(*lines, sep="\n", file=stream)
    if blocked:
        print("::error::Deep checks blocked by " + ", ".join(blocked))
    return int(bool(blocked))


REPO = Path(__file__).resolve().parent.parent
WORKFLOW = ".github/workflows/ci.yml"

#: What a lookup that went wrong raises. Each means "not known", never "no".
UNKNOWN = (LookupError, TypeError, ValueError, AttributeError, OSError, subprocess.SubprocessError)


def queue_evidence(event: str, attempt: str, sha: str, repository: str) -> tuple[dict | None, str]:
    """The merge queue's own successful run of this workflow on exactly this
    commit, or None and why the full plan runs.

    The queue tests the commit it then pushes to main, so main's run would
    repeat every deep job on the same SHA. Anything short of one certain
    match is None. A run that passed on a later attempt counts: the queue
    merged on it. A rerun of the push never looks: it is a request to test.
    """
    if event != "push":
        return None, "only a push to main can follow the queue"
    if attempt != "1":
        return None, "a rerun tests the commit again"
    if not re.fullmatch(r"[0-9a-f]{40}", sha) or not repository:
        return None, "the commit or the repository is not known"
    try:
        found = api(f"actions/workflows/ci.yml/runs?head_sha={sha}&event=merge_group&per_page=100")
        runs = found["workflow_runs"]
        if found["total_count"] != len(runs):
            return None, "the list of queue runs is incomplete"
        if not runs:
            return None, "no merge queue run for this commit"
        if len(runs) > 1:
            return None, "more than one merge queue run for this commit"
        run = runs[0]
        seen = (run["event"], run["head_sha"], run["path"], run["repository"]["full_name"],
                run["head_repository"]["full_name"])
        if seen != ("merge_group", sha, WORKFLOW, repository, repository):
            return None, "the run found is not this commit's queue run"
        if (run["status"], run["conclusion"]) != ("completed", "success"):
            return None, "the queue run did not succeed"
        return {"id": int(run["id"]), "attempt": int(run["run_attempt"])}, ""
    except UNKNOWN as exc:
        return None, f"the queue runs could not be read ({type(exc).__name__})"


#: Jobs that only report for others, the plan and the three summaries, and
#: how the names of the jobs each one reads begin (its ``needs`` in ci.yml).
DERIVED = {
    "Select affected tests": ("Compile Check", "Lint (Ruff)", "JS Syntax Check", "Shipped wheel and locked dependencies"),
    "Tests": ("Select affected tests", "Tests, shard ", "Windows-only tests", "README metrics", "SonarCloud has no new issues"),
    "Playwright smoke": ("Select affected tests", "Playwright, shard "),
    "Tests (Postgres backend)": ("Select affected tests", "Postgres, "),
}

#: Every job of ci.yml by its name in the file, and the jobs a matrix makes of
#: it when the plan runs everything, as each run on main and in the queue does.
#: GitHub's answer does not say what is missing in it: this does. The names are
#: written out, so that a commit's own list can be read from the file without
#: running it (:func:`jobs_at`), and tests/test_ci_delivery.py holds them to
#: that commit's ci.yml and ``ci_shards.MOST_SHARDS``.
JOBS = {
    "SonarCloud has no new issues": [],
    "Select affected tests": [],
    "Compile Check": [],
    "Every module imports on its own": [],
    "Lint (Ruff)": [],
    "Shipped wheel and locked dependencies": [],
    "Tests, shard ${{ matrix.shard }}": ["Tests, shard 1", "Tests, shard 2", "Tests, shard 3", "Tests, shard 4",
        "Tests, shard 5", "Tests, shard 6", "Tests, shard 7", "Tests, shard 8", "Tests, shard 9", "Tests, shard 10",
        "Tests, shard 11", "Tests, shard 12"],
    "README metrics": [],
    "Tests": [],
    "Document worker container profile (real Docker)": [],
    "Postgres, ${{ matrix.lock }}, ${{ matrix.lane }}": ["Postgres, unarmed, stores", "Postgres, unarmed, documents",
        "Postgres, armed, stores", "Postgres, armed, documents"],
    "Tests (Postgres backend)": [],
    "Tests (second lock on pgvector)": [],
    "Tests (pgvector)": [],
    "Recovery drills (real restic, a real Postgres stopped)": [],
    "Unified turn lifecycle (GATE)": [],
    "Playwright, shard ${{ matrix.shard }}": ["Playwright, shard 1", "Playwright, shard 2", "Playwright, shard 3",
        "Playwright, shard 4", "Playwright, shard 5", "Playwright, shard 6", "Playwright, shard 7",
        "Playwright, shard 8"],
    "Playwright smoke": [],
    "Fresh install (ubuntu-latest)": [],
    "Fresh install (windows-latest)": [],
    "Upgrade from the last release (ubuntu-latest)": [],
    "Upgrade from the last release (windows-latest)": [],
    "Windows selector-loop subset": [],
    "Windows-only tests": [],
    "Temporal recovery drill": [],
    "Runtime hardening (ubuntu-latest, Python 3.11)": [],
    "Runtime hardening (ubuntu-latest, Python 3.12)": [],
    "Runtime hardening (ubuntu-latest, Python 3.13)": [],
    "Runtime hardening (ubuntu-latest, Python 3.14)": [],
    "Runtime hardening (windows-latest, Python 3.11)": [],
    "Runtime hardening (windows-latest, Python 3.12)": [],
    "Runtime hardening (windows-latest, Python 3.13)": [],
    "Runtime hardening (windows-latest, Python 3.14)": [],
    "JS Syntax Check": [],
    "Security Scan": [],
}

#: The step of each of them that fails because a job it reads did.
PASSES_ON = re.compile(r"\(GATE\)$|^Require the sub-minute checks$")

RED = ("failure", "timed_out")

#: The ends that say nothing against the change by themselves.
SILENT = (None, "success", "skipped", "neutral", "cancelled", "action_required")


def broke(conclusion: str | None) -> bool:
    """Whether a run or a job that ended so failed. An end not known here did."""
    return conclusion not in SILENT


def failed_first(job: dict) -> bool:
    """Whether a step of *job* had failed before anything stopped the job.
    What fails after that may fail because of it."""
    return broke(next((step["conclusion"] for step in job.get("steps") or []
                       if step["conclusion"] not in (None, "success", "skipped")), None))


#: What GitHub writes on a job past its ``timeout-minutes``, which it ends as
#: ``cancelled`` too: "The job has exceeded the maximum execution time of
#: 15m0s". Older reports quote it as "The job running on runner X has exceeded ...".
_PAST_LIMIT = ("The job ", " has exceeded the maximum execution time of ")


def reader() -> Callable[[dict], list[str]]:
    """What GitHub itself wrote on a job, each job asked about once. A job's
    id is that of its check run. An answer that may not be whole is an error."""
    @cache
    def read(job_id: int) -> list[str]:
        notes = api(f"check-runs/{job_id}/annotations?per_page=100")
        if len(notes) >= 100:
            raise ValueError("incomplete annotations")
        return [str(note.get("message") or "") for note in notes]

    return lambda job: read(int(job["id"]))


def cancelled_for_cause(job: dict, messages: Callable[[dict], list[str]]) -> str:
    """Why a job that ended ``cancelled`` failed all the same, or nothing:
    somebody, a newer push or a red sibling stopped it, or it had no runner.
    Neither its steps nor its run's conclusion show a time limit; only what
    GitHub wrote on the job does. This is the one place that decides it."""
    if failed_first(job):
        return "cancelled after a step had failed"
    start, limit = _PAST_LIMIT
    if any(line.startswith(start) and limit in line for line in messages(job)):
        return "ran past its time limit"
    return ""


def red_jobs(jobs: list[dict], messages: Callable[[dict], list[str]]) -> list[dict]:
    """The jobs that failed themselves, not because another job did. GitHub is
    asked why the others were cancelled only when none is red without that."""
    own = [job for job in jobs if job["name"] not in DERIVED]
    return ([job for job in own if broke(job["conclusion"]) or job["conclusion"] == "cancelled" and failed_first(job)]
            or [job for job in own if job["conclusion"] == "cancelled" and cancelled_for_cause(job, messages)])


#: What GitHub's own error lines say when the fault is not in the change. A
#: checkout tries three times, so a job whose checkout recovered carries the
#: network lines too: they count only when the checkout is the step that failed.
_NO_NETWORK = re.compile(r"unable to access 'https://github\.com/|The process '[^'\n]{1,200}git(?:\.exe)?' failed")
_NO_RUNNER = ("lost communication with the server", "The runner has received a shutdown signal")


def infrastructure(job: dict, messages: list[str]) -> str:
    """Why *job*'s failure is not the change's, or nothing."""
    if any(words in message for message in messages for words in _NO_RUNNER):
        return "the runner was lost (a job that uses up its memory ends the same way)"
    step = next((step["name"] for step in job.get("steps") or [] if step["conclusion"] in RED), "")
    if step.startswith("Run actions/checkout@") and any(_NO_NETWORK.search(message) for message in messages):
        return "the checkout could not reach GitHub"
    return ""


#: GitHub's line on a matrix job it stopped because a sibling failed. One
#: whose own step had already failed has it too (:func:`cancelled_for_cause`).
_STOPPED = re.compile(r'was canceled because "[^"\n]{1,200}" failed')


def passed_on(job: dict, unsuccessful: list[str]) -> bool:
    """Whether *job* is a summary that ended as one does when a job it reads
    did not succeed: ``failure``, in that step and no other. Any other end
    is its own, and so is one whose failed step GitHub does not show."""
    own = [step for step in job.get("steps") or [] if broke(step["conclusion"])]
    return (job["conclusion"] == "failure" and bool(own)
            and any(name.startswith(DERIVED.get(job["name"], ())) for name in unsuccessful)
            and all(step["conclusion"] == "failure" and PASSES_ON.search(step["name"]) for step in own))


def explain(jobs: list[dict], messages: Callable[[dict], list[str]]) -> tuple[dict[str, str], list[str]]:
    """Of the jobs that did not succeed: those GitHub's own fault ended, with
    why, and those nothing here explains. One rerun is right only when the
    second list is empty. Left out are the jobs explained by another in the
    list, which is judged for itself: a summary of it, a sibling it stopped."""
    unsuccessful = [job for job in jobs if job["conclusion"] not in (None, "success", "skipped")]
    names = [job["name"] for job in unsuccessful]
    matrices = {job["name"].partition(",")[0] for job in unsuccessful if "," in job["name"] and broke(job["conclusion"])}
    outside, unexplained = {}, []
    for job in unsuccessful:
        name = job["name"]
        if passed_on(job, names):
            continue
        said = messages(job)
        if job["conclusion"] in RED and (why := infrastructure(job, said)):
            outside[name] = why
        elif not (job["conclusion"] == "cancelled" and "," in name and name.partition(",")[0] in matrices
                  and any(_STOPPED.search(message) for message in said)
                  and not cancelled_for_cause(job, messages)):
            unexplained.append(name)
    return outside, unexplained


def failed_heads(runs: list[dict]) -> list[str]:
    """Count confirmed failures once per commit since the last clean success.
    A run cancelled by the next push failed if a job was already red
    (``red``, from :func:`with_attempts`): pushing early hides nothing."""
    failed = []
    grouped: dict[str, list[dict]] = {}
    for run in runs:
        grouped.setdefault(run["head_sha"], []).append(run)
    for sha, group in grouped.items():
        if any(broke(r["conclusion"]) or r.get("red") for r in group):
            failed.append(sha)
        elif group[0]["conclusion"] == "success" and all(r["run_attempt"] == 1 for r in group):
            break
    return failed


def decision(runs: list[dict], failed_jobs: list[str], *, only_infrastructure: bool = False) -> str:
    if not runs:
        return "missing evidence"
    if len(failed_heads(runs)) >= 3:
        return "independent diagnosis required"
    current = runs[0]
    if current["conclusion"] is None:
        return "diagnose while checks finish" if failed_jobs else "wait"
    same = [r for r in runs if r["head_sha"] == current["head_sha"]]
    if any(r["run_attempt"] > 1 for r in same) or (
        current["conclusion"] == "success" and current["head_sha"] in failed_heads(same)
    ):
        return "review earlier attempt"
    if current["conclusion"] == "success" and not failed_jobs:
        return "CI passed"
    if broke(current["conclusion"]) or failed_jobs:
        return "rerun the failed jobs once and report it" if only_infrastructure else "repair"
    return "incomplete"


def fetch(path: str) -> bytes:
    # Reads only, by both reports and the plan. The workflow gate asks nothing.
    if not re.match(
        r"^(?:pulls/[1-9][0-9]*(?:/commits\?per_page=100&page=[1-3])?"
        r"|actions/runs/[1-9][0-9]*/(?:(?:attempts/[1-9][0-9]*/)?jobs\?(?:filter=all&)?per_page=100&page=[1-9][0-9]*"
        r"|attempts/[1-9][0-9]*|artifacts\?per_page=100&page=[1-9][0-9]*)"
        r"|actions/artifacts/[1-9][0-9]*/zip|check-runs/[1-9][0-9]*/annotations\?per_page=100"
        r"|actions/workflows/ci\.yml/runs\?(?:branch=[A-Za-z0-9_.%~-]+&event=pull_request"
        r"|head_sha=[0-9a-f]{40}&event=merge_group)&per_page=100"
        r"|actions/workflows/ci\.yml/runs\?head_sha=[0-9a-f]{40}&per_page=100&page=[1-9][0-9]*"
        r"|git/ref/heads/main|contents/scripts/ci_delivery\.py\?ref=[0-9a-f]{40}|issues\?state=all&creator=github-actions%5Bbot%5D&per_page=100&page=[1-9][0-9]*)\Z",
        path,
    ):
        raise ValueError("unexpected GitHub report endpoint")
    return subprocess.check_output(
        ["gh", "api", "--method", "GET", "--", "repos/{owner}/{repo}/" + path], timeout=45,
        cwd=REPO)  # gh takes the owner and the name from this checkout, wherever the caller stands


def api(path: str) -> dict | list:
    return json.loads(fetch(path))


def pages(path: str, key: str) -> list[dict]:
    """Every row of a paged answer, or an error: part of it proves nothing."""
    rows: list[dict] = []
    for page in range(1, 21):
        batch = api(f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}")
        rows.extend(batch[key])
        if len(rows) >= batch["total_count"] or not batch[key]:
            break
    if len(rows) != batch["total_count"] or len({row["id"] for row in rows}) != len(rows):
        raise ValueError(f"incomplete {key}")
    return rows


def history(number: int, pr: dict) -> list[dict]:
    head = pr["head"]
    query = urlencode({"branch": head["ref"], "event": "pull_request", "per_page": 100})
    # GitHub can drop the PR link after a branch is deleted. Resolve
    # unlinked heads against the PR's commits, never by branch name alone.
    commits = {head["sha"]}
    candidates = api("actions/workflows/ci.yml/runs?" + query)["workflow_runs"]
    if any(not r["pull_requests"] for r in candidates):
        for page in range(1, 4):
            batch = api(f"pulls/{number}/commits?per_page=100&page={page}")
            commits.update(commit["sha"] for commit in batch)
            if len(batch) < 100:
                break
    return [r for r in candidates if (r.get("head_repository") or {}).get("id") == head["repo"]["id"]
            and r["created_at"] >= pr["created_at"] and (not pr["closed_at"] or r["created_at"] <= pr["closed_at"])
            and (any(p["number"] == number for p in r["pull_requests"])
                 or (not r["pull_requests"] and r["head_sha"] in commits))]


def with_attempts(runs: list[dict], messages: Callable[[dict], list[str]]) -> list[dict]:
    """A workflow listing only contains the latest attempt of each run. A
    cancelled attempt also gets the names of the jobs that were already red."""
    evidence = []
    for run in runs:
        evidence.append(run)
        for attempt in range(run["run_attempt"] - 1, 0, -1):
            previous = api(f"actions/runs/{int(run['id'])}/attempts/{attempt}")
            if previous["head_sha"] != run["head_sha"] or previous["run_attempt"] != attempt:
                raise ValueError("inconsistent attempt history")
            evidence.append({**previous, "id": run["id"]})
    return [{**run, "red": [job["name"] for job in red_jobs(
                pages(f"actions/runs/{int(run['id'])}/attempts/{int(run['run_attempt'])}/jobs", "jobs"), messages)]}
            if run["conclusion"] == "cancelled" else run for run in evidence]


def brief(value):
    """A value of the runner's record, cut to what a report can hold."""
    if isinstance(value, str):
        return value[:300]
    if isinstance(value, list):
        return [brief(item) for item in value[:20]]
    if isinstance(value, dict):
        return {str(key)[:300]: brief(item) for key, item in list(value.items())[:50]}
    return value


#: How bad what the runner says of a test is: it passed again, a process ended
#: and nothing more is told, it failed again. A process that left a damaged
#: record is no worse than the first: what the record did not hold ran again, and
#: what became of that has its own answer. ``unresolved`` and every reason
#: not known here are worse than all of these: nothing shows that they are not.
GRAVITY = {"passed only alone": 0, "record damaged": 0, "died": 1, "timed out": 1, "exceeded the per-test limit": 1, "failed again alone": 2}


def damage_named(damage: object) -> dict:
    """Which record of a process was damaged, and where: its name, the line, and
    the name of the copy in the shard's artifact. Nothing of what stands in it:
    somebody else wrote into that file, so its text is not the runner's."""
    known = damage if isinstance(damage, dict) else {}
    kept = re.split(r"[\\/]", str(known.get("kept")))[-1]
    return {"file": known.get("file"), "line": known.get("line"),
            "kept": kept if re.fullmatch(r"damaged-[\w.-]{1,200}", kept) else None}


def by_file(rows: list[dict]) -> list[dict]:
    """One row for each file that ran again, or for each process that ended
    when no file is known to have ended it: the test that came out worst and
    how, what had ended the process it was in, how many of its tests ran
    again, each damaged record, and every
    attempt in the runner's own words, no field left out but the text found in
    a damaged record. The runner writes
    how a retry came out (it has ``after``) ahead of the ends that led to it."""
    def gravity(row: dict) -> int:
        # An end that is still told here had no answer to the test it came in.
        return max(GRAVITY.get(row.get("reason"), 3), int("after" not in row and bool(row.get("test"))))

    rows = [{**row, "damage": damage_named(row["damage"])} if "damage" in row else row for row in rows]
    groups: dict[str, list[dict]] = {}
    for row in sorted(rows, key=lambda row: "after" in row):
        groups.setdefault(str(row.get("file") or row.get("cause") or row.get("process") or row["name"]), []).append(row)
    found = []
    for attempts in groups.values():
        answers = [row for row in attempts if "after" in row]
        answered = {row.get("test") for row in answers}
        # The end of a process is told by the answer to it, when there is one.
        told = [row for row in attempts if "after" in row or row.get("reason") not in GRAVITY or row.get("test") not in answered]
        worst = max(reversed(told), key=gravity)
        ends = [row for row in attempts if "after" not in row and row.get("process") == worst.get("process")]
        led_here = worst if "ended_by" in worst else next(
            (row for row in ends if row.get("test") == worst.get("test")), ends[0] if ends else {})
        damaged = [{"process": row.get("process"), **row["damage"]} for row in attempts if "damage" in row]
        # ``retry`` is None for a test that stayed open and did not run again.
        again = {row["test"] for row in answers if row.get("test") and row.get("retry", "") is not None}
        found.append({**{key: brief(worst.get(key)) for key in ("name", "file", "reason")},
                      **{key: brief(led_here[key]) for key in ("ended_by", "in_teardown") if key in led_here},
                      "tests_run_again": len(again), **({"damaged_records": brief(damaged)} if damaged else {}),
                      "attempts": [brief(row) for row in attempts]})
    return found


def ran_again(run_id: int) -> list[dict]:
    """What the unit shards had to run a second time (scripts/fast_test.py's
    test-recoveries.json). A clean shard uploads none, so none is no error."""
    found = []
    for artifact in pages(f"actions/runs/{run_id}/artifacts", "artifacts"):
        if not artifact["name"].startswith("test-recoveries-"):
            continue
        where = artifact["name"].removeprefix("test-recoveries-")
        try:
            if artifact["expired"]:
                raise ValueError("expired")
            with zipfile.ZipFile(BytesIO(fetch(f"actions/artifacts/{int(artifact['id'])}/zip"))) as archive:
                member = archive.getinfo("test-recoveries.json")
                if member.file_size > 4_000_000:
                    raise ValueError("too large")
                record = json.loads(archive.read(member))
            # Whether the shard passed all the same: no row says that by itself.
            shard = {"shard": where, **({"shard_exit_code": brief(record["exit_code"])} if "exit_code" in record else {})}
            found += [{**shard, **row} for row in by_file(record["recoveries"])]
        except (*UNKNOWN, zipfile.BadZipFile) as exc:
            found.append({"shard": where, "reason": f"the record could not be read ({type(exc).__name__})"})
    return found


def timings(run: dict, jobs: list[dict]) -> dict:
    start = datetime.fromisoformat(run["created_at"])

    def seconds(stamp):
        return int((datetime.fromisoformat(stamp) - start).total_seconds())

    failures = [seconds(j["completed_at"]) for j in jobs if broke(j["conclusion"])
                and j["completed_at"]]
    return {"elapsed_seconds": seconds(run["updated_at"]) if run["conclusion"] else None,
            "first_failure_seconds": min(failures, default=None)}


def review(number: int) -> int:
    pr = api(f"pulls/{number}")
    head = pr["head"]
    runs = history(number, pr)
    if not runs or runs[0]["head_sha"] != head["sha"]:
        raise ValueError("no matching CI run on the current pull request head")
    run_id = int(runs[0]["id"])
    jobs = pages(f"actions/runs/{run_id}/jobs", "jobs")
    if not jobs or api(f"pulls/{number}")["head"]["sha"] != head["sha"]:
        raise ValueError("incomplete or stale results")
    messages = reader()
    evidence = with_attempts(runs, messages)
    latest = history(number, pr)
    if not latest or any(latest[0][key] != runs[0][key] for key in ("id", "run_attempt", "conclusion")):
        raise ValueError("CI changed during inspection")
    runs = evidence
    if runs[0]["conclusion"] and any(j["conclusion"] is None for j in jobs):
        raise ValueError("incomplete job results")
    failed = [job["name"] for job in jobs if job["conclusion"] not in (None, "success", "skipped")]
    outside, unexplained = explain(jobs, messages)
    for_cause = {job["name"]: why for job in jobs
                 if job["conclusion"] == "cancelled" and (why := cancelled_for_cause(job, messages))}
    action = decision(runs, failed, only_infrastructure=bool(outside) and not unexplained)
    print(json.dumps({"pr": number, "head": head["sha"], "run": run_id, "action": action,
                      **timings(runs[0], jobs),
                      "failed_heads": failed_heads(runs), "failures": failed,
                      "infrastructure": outside, "unexplained": unexplained, "cancelled_for_cause": for_cause,
                      "ran_again": ran_again(run_id),
                      "jobs": [{k: job[k] for k in ("name", "conclusion", "started_at", "completed_at", "html_url")}
                               for job in jobs]}, indent=2))
    return 0 if action == "CI passed" else 1


#: The one issue that says whether CI on main is failing, and who writes it.
ISSUE, BOT = "CI is failing on main", "github-actions[bot]"

#: People write below this line of the issue. That part is kept as it is, and
#: nothing in the issue is ever read back: GitHub's runs give the answer.
NOTES = "<!-- Everything below this line is kept. The text above it is written anew after each CI run on main. -->"


def says(job: dict, together: list[dict], messages: Callable[[dict], list[str]]) -> str:
    """What this execution, one of *together* in its attempt, says of its job:
    ``success``, how it failed, or nothing, which leaves the job as it was. It
    says nothing when it was skipped, has not ended or was cancelled for no
    fault of its own; or when it is a
    summary that failed only because of a job it reads, or is green although
    jobs it reads were left out. Those jobs are judged by their own runs."""
    if job["conclusion"] in (None, "skipped"):
        return ""
    if job["conclusion"] == "cancelled":
        return cancelled_for_cause(job, messages)
    if job["conclusion"] == "success":
        return "" if any(other["conclusion"] == "skipped" and other["name"].startswith(DERIVED.get(job["name"], ()))
                         for other in together) else "success"
    stopped = [other["name"] for other in together if other["conclusion"] not in (None, "success", "skipped")]
    # A run cancelled during the first checks skips the plan, and every summary fails over that.
    stopped += [other["name"] for other in together if other["conclusion"] == "skipped" and other["name"] in DERIVED
                and any(name.startswith(DERIVED[other["name"]]) for name in stopped)]
    return "" if passed_on(job, stopped) else job["conclusion"]


#: Said of a job that a finished run should list and does not: not known.
UNSHOWN = "not in GitHub's list"


def not_listed(run: dict, expected: dict[str, list[str]]) -> list[str]:
    """The jobs that the current attempt of a finished *run* should list and
    does not. GitHub lists a job that was left out under its name in the file,
    a matrix as one, and otherwise every job of the matrix. An attempt lists
    them all again, also when only the failed ones ran."""
    shown = {job["name"] for job in run["jobs"] if job["run_attempt"] == run["run_attempt"]}
    return [name for job, names in expected.items() if job not in shown
            for name in names or [job] if name not in shown]


def counted_jobs(run: dict, expected: dict[str, list[str]]) -> list[dict]:
    """The jobs of *run* of all its attempts, as they count.

    A run that GitHub could not start ends as ``startup_failure`` and leaves
    its jobs queued for good (this repository's run 32985894008): those failed.
    When it has no such job the run itself is the one that failed, under its
    own name, and a later run answers that when it succeeded, lists every job
    and left none out. Any other end of a run says nothing here: its jobs tell it, and one
    may have failed only over a job that somebody cancelled."""
    jobs = run["jobs"]
    whole = {"name": run["name"], "html_url": run["html_url"], "run_attempt": run["run_attempt"],
             "started_at": run["run_started_at"], "steps": []}
    if (run["status"], run["conclusion"]) == ("completed", "startup_failure"):
        failed = {"conclusion": "failed: the run never started", "html_url": run["html_url"]}
        shown = any(job["conclusion"] is None and job["run_attempt"] == run["run_attempt"] for job in jobs)
        return [{**job, **failed} if job["conclusion"] is None else job for job in jobs] + (
            [] if shown else [{**whole, **failed}])
    if (run["status"], run["conclusion"]) == ("completed", "success") and not not_listed(run, expected) and all(
            job["conclusion"] != "skipped" for job in jobs if job["run_attempt"] == run["run_attempt"]):
        return [*jobs, {**whole, "conclusion": "success"}]
    return jobs


def standing(runs: list[dict], messages: Callable[[dict], list[str]],
             expected: dict[str, list[str]]) -> tuple[str, list[dict], list[str]]:
    """What the runs of one commit say of it: ``red``, ``green``, ``untested``
    or ``unknown``, with the jobs that failed (how is in ``says``) and the names
    of those with no result. Each run is as :func:`runs_of` gives it, and
    *expected* are the commit's jobs (``JOBS``).

    Green needs a finished run, and a pass of every one of those jobs and of any
    other that a run lists. No red is no evidence: the list itself may be short.

    A job is as its newest execution that says something ended
    (:func:`says`), by when the job started. Late and
    repeated notifications, runs side by side, a rerun of some jobs and a push
    that left jobs out (``ci_shards.deep_jobs``) all come to that one rule.

    A job that a finished run does not list (:func:`not_listed`) is unknown from
    then on: that run may have failed in it. So it hides an earlier pass, never
    an earlier failure, and a later result answers it.

    Of a run's attempts only the current one gives a pass. An older one was run
    again for a reason: what failed in it stands until that is answered, and
    what passed in it counts only where the current attempt lists it again.

    A summary is no evidence of its own. One that only ever passed on what
    another job did stands for the jobs it reads, and those are judged here
    themselves: it is never named as untested. One that failed by itself is red."""
    executions: dict[str, list[tuple[dict, list[dict], bool]]] = {}
    for run in runs:
        attempts: dict[int, list[dict]] = {}
        for job in counted_jobs(run, expected):
            attempts.setdefault(job["run_attempt"], []).append(job)
        for attempt, together in attempts.items():
            for job in together:
                executions.setdefault(job["name"], []).append((job, together, attempt == run["run_attempt"]))
        if run["status"] == "completed" and run["conclusion"] != "startup_failure":  # that one is red as it is
            for name in not_listed(run, expected):
                executions.setdefault(name, []).append((
                    {"name": name, "conclusion": UNSHOWN, "started_at": run["run_started_at"], "html_url": run["html_url"]},
                    [], True))
    newest: dict[str, dict] = {}
    for name, found in executions.items():
        # Newest first, and none is asked about once one has said something.
        # Of two that started in the same second the one that failed counts.
        found.sort(key=lambda one: (one[0]["started_at"] or "", one[0]["conclusion"] != "success"), reverse=True)
        for job, together, current in found:
            said = says(job, together, messages)
            if not said or said == "success" and not current:
                continue
            if name not in newest or said not in ("success", UNSHOWN):
                newest[name] = {**job, "says": said}
            if said != UNSHOWN:
                break
    red = [newest[name] for name in sorted(newest) if newest[name]["says"] not in ("success", UNSHOWN)]
    unknown = sorted(name for name in newest if newest[name]["says"] == UNSHOWN)
    waiting = set(unknown)
    lanes = {name for names in expected.values() for name in names}
    for job, names in {**{name: [] for name in executions.keys() - lanes}, **expected}.items():
        lacking = [name for name in names or [job] if name not in newest]
        if job not in DERIVED:
            waiting.update([job] if len(lacking) == len(names) and names else lacking)
    tested = expected and not waiting and any(run["status"] == "completed" for run in runs)
    return "red" if red else "unknown" if unknown else "green" if tested else "untested", red, sorted(waiting)


def main_issue(head: str, runs: list[dict], issue: dict | None, before: tuple[str, list[dict]] | None,
               messages: Callable[[dict], list[str]], expected: dict[str, list[str]]) -> tuple[str, str] | None:
    """The state and the text the issue should have, or None to leave it.

    The issue is about *head*, main's newest commit. It opens when a job is
    red there and closes when every job has passed there. While that is not
    known an open one stays open and says so, with what is red on the commit
    *before*, and a closed one stays closed. Where GitHub's lists do not show
    what they should and nothing is red, that is an error and nothing is written."""
    state, red, waiting = standing(runs, messages, expected)
    if state == "unknown":
        raise ValueError("a finished run does not list all of its jobs, and nothing newer tells of: " + ", ".join(waiting))
    is_open = bool(issue) and issue["state"] == "open"
    if state != "red" and not is_open:
        return None

    def rows(jobs: list[dict]) -> str:
        return "\n".join(f"- [{job['name']}]({job['html_url']}): {job['says']}, started {job['started_at']}"
                         for job in jobs)

    if state == "green":
        text = f"`{head}` is the head of main, and the newest run of every job passed there."
    elif state == "red":
        text = f"`{head}` is the head of main, and the newest run of these jobs did not pass there. Please fix main immediately.\n\n{rows(red)}"
    else:
        text = f"`{head}` is the head of main, and it is not fully tested yet."
    if waiting:
        text += "\n\nNot tested yet on this commit: " + ", ".join(
            name.partition("${{")[0].rstrip(", ") for name in waiting) + "."
    if state == "untested" and before and (failed := standing(before[1], messages, expected)[1]):
        text += f"\n\nOn `{before[0]}`, before it, the newest run of these jobs did not pass:\n\n{rows(failed)}"

    body = ((issue or {}).get("body") or "").replace("\r\n", "\n")
    _, line, notes = body.partition(NOTES)
    if not line and not body.startswith("<!-- CI completed "):  # that was this tool's own text, until 2026-12
        notes = f"\n{body}" if body else ""  # the line is gone: what is there may be a person's
    change = ("closed" if state == "green" else "open", f"{text}\n\n{NOTES}{notes}")
    return None if issue and change == (issue["state"], body) else change


def runs_of(sha: str, repository: str) -> list[dict]:
    """Every run of ci.yml on exactly this commit that tests main: pushes, the
    nightly runs and the merge queue's own, told apart as
    :func:`queue_evidence` does. A pull request's run is none of them."""
    runs = []
    for run in pages(f"actions/workflows/ci.yml/runs?head_sha={sha}", "workflow_runs"):
        if run["event"] not in ("push", "schedule", "merge_group") or (
                run["event"] != "merge_group" and run["head_branch"] != "main"):
            continue
        if (run["head_sha"], run["path"], run["repository"]["full_name"], run["head_repository"]["full_name"]) == (
                sha, WORKFLOW, repository, repository):
            kept = ("id", "name", "status", "conclusion", "run_attempt", "run_started_at", "html_url")
            runs.append({**{key: run[key] for key in kept},
                         "jobs": pages(f"actions/runs/{int(run['id'])}/jobs?filter=all", "jobs")})
    return runs


def shows_the_end_of(finished: dict, runs: list[dict]) -> bool:
    """Whether *runs* hold the end of the run that has just finished. GitHub's
    lists can be behind the event that told us, and no other event comes for
    that run. A higher attempt is a rerun that has begun since. A list with no
    job of the attempt shows nothing."""
    run = next((run for run in runs if run["id"] == finished["id"]), None)
    if not run or run["run_attempt"] < finished["run_attempt"]:
        return False
    if run["run_attempt"] > finished["run_attempt"]:
        return True
    return run["status"] == "completed" and run["conclusion"] is not None and (
        run["conclusion"] == "startup_failure"  # its jobs never end
        or None not in (ends := [job["conclusion"] for job in run["jobs"] if job["run_attempt"] == run["run_attempt"]]) and bool(ends))


def known_issue() -> dict | None:
    """The issue as it is now, or None when there has never been one."""
    issues: list[dict] = []
    for page in range(1, 1001):
        issues += (batch := api(f"issues?state=all&creator=github-actions%5Bbot%5D&per_page=100&page={page}"))
        if len(batch) < 100:
            break
    else:
        raise ValueError("incomplete issues")
    return next((item for item in issues if "pull_request" not in item and item["title"] == ISSUE
                 and item["user"]["login"] == BOT), None)


def main_head() -> str:
    return api("git/ref/heads/main")["object"]["sha"]


def jobs_at(head: str) -> dict[str, list[str]]:
    """The jobs that ci.yml has on commit *head*, from this file as it is there.
    red-main.yml runs the script of ``GITHUB_SHA``. When main has moved since,
    the list of the new commit is read, never run."""
    if os.environ.get("GITHUB_SHA") == head:
        return JOBS
    try:
        source = ast.parse(base64.b64decode(api(f"contents/scripts/ci_delivery.py?ref={head}")["content"]))
    except SyntaxError as exc:
        raise ValueError("the script of that commit cannot be read") from exc
    for node in source.body:
        if isinstance(node, ast.Assign) and [getattr(target, "id", "") for target in node.targets] == ["JOBS"]:
            return ast.literal_eval(node.value)
    raise LookupError(f"the script of {head} does not say which jobs ci.yml has")


def report() -> int:
    """Bring the issue in line with GitHub's runs of main's head. The run that
    red-main.yml was started by only says that it is time to look. Main can
    move meanwhile: an answer about a commit it has left is never written."""
    finished = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))["workflow_run"]
    repository = os.environ["GITHUB_REPOSITORY"]
    messages = reader()
    for _ in range(3):
        issue, head = known_issue(), main_head()
        runs, before = runs_of(head, repository), None
        if finished["head_sha"] == head:
            if not shows_the_end_of(finished, runs):
                raise ValueError(f"run {finished['id']} has just finished, and GitHub's lists do not show its end: "
                                 "the run is not there, not finished, or without the ends of its jobs")
        elif issue and issue["state"] == "open" and all(run["status"] != "completed" for run in runs):
            before = (finished["head_sha"], runs_of(finished["head_sha"], repository))
        expected = jobs_at(head)
        change = main_issue(head, runs, issue, before, messages, expected)
        if change is None:
            print(f"{ISSUE}: no change, {head} is {standing(runs, messages, expected)[0]}")
            return 0
        if main_head() == head:
            break
    else:
        raise ValueError("main moved each time the answer was worked out")
    state, body = change
    fields = {"state": state, "body": body} if issue else {"title": ISSUE, "body": body}
    method, path = ("PATCH", f"issues/{int(issue['number'])}") if issue else ("POST", "issues")
    subprocess.check_output(["gh", "api", "--method", method, "--input", "-", "--", "repos/{owner}/{repo}/" + path],
                            input=json.dumps(fields).encode(), timeout=45, cwd=REPO)
    print(f"{ISSUE}: {state}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("gate")
    commands.add_parser("report")
    commands.add_parser("review").add_argument("number", type=int)
    args = parser.parse_args()
    try:
        if args.command == "review":
            return review(args.number)
        return gate() if args.command == "gate" else report()
    except UNKNOWN as exc:
        print(f"Cannot establish CI status ({type(exc).__name__}). Check the run and retry.", file=sys.stderr)
        if args.command == "report" and (summary := os.environ.get("GITHUB_STEP_SUMMARY")):
            with Path(summary).open("a", encoding="utf-8") as stream:
                print(f"The issue about main was not changed: GitHub's answer could not be used.\n\n"
                      f"    {type(exc).__name__}: {' '.join(str(exc).split())[:500]}\n", file=stream)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
