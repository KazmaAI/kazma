"""Gate expensive CI jobs and summarize a PR's submissions without changing it."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import zipfile
from collections.abc import Callable
from datetime import datetime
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
    "Tests": ("Select affected tests", "Tests, shard ", "README metrics", "SonarCloud has no new issues"),
    "Playwright smoke": ("Select affected tests", "Playwright, shard "),
    "Tests (Postgres backend)": ("Select affected tests", "Postgres, "),
}

RED = ("failure", "timed_out")

#: The ends that say nothing against the change by themselves.
SILENT = (None, "success", "skipped", "neutral", "cancelled", "action_required")


def broke(conclusion: str | None) -> bool:
    """Whether a run or a job that ended so failed. An end not known here did."""
    return conclusion not in SILENT


def red_jobs(jobs: list[dict]) -> list[dict]:
    """The jobs that failed themselves, not because another job did."""
    return [job for job in jobs if broke(job["conclusion"]) and job["name"] not in DERIVED]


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


#: GitHub's line on a matrix job it stopped because a sibling failed. A job
#: past its own time limit ends ``cancelled`` too, with another line.
_STOPPED = re.compile(r'was canceled because "[^"\n]{1,200}" failed')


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
        if any(other.startswith(DERIVED.get(name, ())) for other in names):
            continue
        said = messages(job)
        if job["conclusion"] in RED and (why := infrastructure(job, said)):
            outside[name] = why
        elif not (job["conclusion"] == "cancelled" and name.partition(",")[0] in matrices
                  and any(_STOPPED.search(message) for message in said)):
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
    # Reads only, by the report and the plan. The workflow gate asks nothing.
    if not re.match(
        r"^(?:pulls/[1-9][0-9]*(?:/commits\?per_page=100&page=[1-3])?"
        r"|actions/runs/[1-9][0-9]*/(?:(?:attempts/[1-9][0-9]*/)?jobs\?per_page=100&page=[1-9][0-9]*"
        r"|attempts/[1-9][0-9]*|artifacts\?per_page=100&page=[1-9][0-9]*)"
        r"|actions/artifacts/[1-9][0-9]*/zip|check-runs/[1-9][0-9]*/annotations\?per_page=100"
        r"|actions/workflows/ci\.yml/runs\?(?:branch=[A-Za-z0-9_.%~-]+&event=pull_request"
        r"|head_sha=[0-9a-f]{40}&event=merge_group)&per_page=100)\Z",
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
        batch = api(f"{path}?per_page=100&page={page}")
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


def with_attempts(runs: list[dict]) -> list[dict]:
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
                pages(f"actions/runs/{int(run['id'])}/attempts/{int(run['run_attempt'])}/jobs", "jobs"))]}
            if run["conclusion"] == "cancelled" else run for run in evidence]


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
                rows = json.loads(archive.read(member))["recoveries"]
            found += [{"shard": where, **{key: str(row.get(key) or "")[:300] for key in ("name", "file", "reason")}}
                      for row in rows]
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
    evidence = with_attempts(runs)
    latest = history(number, pr)
    if not latest or any(latest[0][key] != runs[0][key] for key in ("id", "run_attempt", "conclusion")):
        raise ValueError("CI changed during inspection")
    runs = evidence
    if runs[0]["conclusion"] and any(j["conclusion"] is None for j in jobs):
        raise ValueError("incomplete job results")
    failed = [job["name"] for job in jobs if job["conclusion"] not in (None, "success", "skipped")]
    outside, unexplained = explain(jobs, lambda job: [
        str(note.get("message") or "") for note in api(f"check-runs/{int(job['id'])}/annotations?per_page=100")])
    action = decision(runs, failed, only_infrastructure=bool(outside) and not unexplained)
    print(json.dumps({"pr": number, "head": head["sha"], "run": run_id, "action": action,
                      **timings(runs[0], jobs),
                      "failed_heads": failed_heads(runs), "failures": failed,
                      "infrastructure": outside, "unexplained": unexplained,
                      "ran_again": ran_again(run_id),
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
