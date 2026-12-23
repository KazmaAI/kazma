"""Gate expensive CI jobs and summarize a PR's submissions without changing it."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime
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


def failed_heads(runs: list[dict]) -> list[str]:
    """Count confirmed failures once per commit since the last clean success."""
    failed = []
    grouped: dict[str, list[dict]] = {}
    for run in runs:
        grouped.setdefault(run["head_sha"], []).append(run)
    for sha, group in grouped.items():
        if any(r["conclusion"] in ("failure", "timed_out") for r in group):
            failed.append(sha)
        elif group[0]["conclusion"] == "success" and all(r["run_attempt"] == 1 for r in group):
            break
    return failed


def decision(runs: list[dict], failed_jobs: list[str]) -> str:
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
    if current["conclusion"] in ("failure", "timed_out") or failed_jobs:
        return "repair"
    return "incomplete"


def api(path: str) -> dict | list:
    # Reads only, by the report and the plan. The workflow gate asks nothing.
    if not re.match(
        r"^(?:pulls/[1-9][0-9]*(?:/commits\?per_page=100&page=[1-3])?"
        r"|actions/runs/[1-9][0-9]*/(?:jobs\?per_page=100&page=[1-9][0-9]*|attempts/[1-9][0-9]*)"
        r"|actions/workflows/ci\.yml/runs\?(?:branch=[A-Za-z0-9_.%~-]+&event=pull_request"
        r"|head_sha=[0-9a-f]{40}&event=merge_group)&per_page=100)\Z",
        path,
    ):
        raise ValueError("unexpected GitHub report endpoint")
    return json.loads(subprocess.check_output(
        ["gh", "api", "--method", "GET", "--", "repos/{owner}/{repo}/" + path], timeout=45))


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


def with_attempts(runs: list[dict]) -> list[dict]:
    """A workflow listing only contains the latest attempt of each run."""
    evidence = []
    for run in runs:
        evidence.append(run)
        for attempt in range(run["run_attempt"] - 1, 0, -1):
            previous = api(f"actions/runs/{int(run['id'])}/attempts/{attempt}")
            if previous["head_sha"] != run["head_sha"] or previous["run_attempt"] != attempt:
                raise ValueError("inconsistent attempt history")
            evidence.append(previous)
    return evidence


def timings(run: dict, jobs: list[dict]) -> dict:
    start = datetime.fromisoformat(run["created_at"])

    def seconds(stamp):
        return int((datetime.fromisoformat(stamp) - start).total_seconds())

    failures = [seconds(j["completed_at"]) for j in jobs if j["conclusion"] in ("failure", "timed_out")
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
    jobs = []
    for page in range(1, 21):
        batch = api(f"actions/runs/{run_id}/jobs?per_page=100&page={page}")
        jobs.extend(batch["jobs"])
        if len(jobs) >= batch["total_count"]:
            break
    if (not jobs or len(jobs) != batch["total_count"]
            or len({j["id"] for j in jobs}) != len(jobs)
            or api(f"pulls/{number}")["head"]["sha"] != head["sha"]):
        raise ValueError("incomplete or stale results")
    evidence = with_attempts(runs)
    latest = history(number, pr)
    if not latest or any(latest[0][key] != runs[0][key] for key in ("id", "run_attempt", "conclusion")):
        raise ValueError("CI changed during inspection")
    runs = evidence
    if runs[0]["conclusion"] and any(j["conclusion"] is None for j in jobs):
        raise ValueError("incomplete job results")
    failed = [job["name"] for job in jobs if job["conclusion"] not in (None, "success", "skipped")]
    action = decision(runs, failed)
    print(json.dumps({"pr": number, "head": head["sha"], "run": run_id, "action": action,
                      **timings(runs[0], jobs),
                      "failed_heads": failed_heads(runs), "failures": failed,
                      "jobs": [{k: job[k] for k in ("name", "conclusion", "started_at", "completed_at", "html_url")}
                               for job in jobs]}, indent=2))
    return 0 if action == "CI passed" else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("gate")
    commands.add_parser("review").add_argument("number", type=int)
    args = parser.parse_args()
    try:
        return gate() if args.command == "gate" else review(args.number)
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f"Cannot establish CI status ({type(exc).__name__}). Check the run and retry.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
