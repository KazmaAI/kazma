"""Gate expensive CI jobs, summarize a PR's submissions without changing it,
and keep the one issue that says whether CI on main is failing."""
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


def red_jobs(jobs: list[dict]) -> list[dict]:
    """The jobs that failed themselves, not because another job did."""
    return [job for job in jobs if job["name"] not in DERIVED
            and (broke(job["conclusion"]) or job["conclusion"] == "cancelled" and failed_first(job))]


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
#: past its own time limit ends ``cancelled`` too, with another line, and one
#: whose own step had already failed ends ``cancelled`` with this one.
_STOPPED = re.compile(r'was canceled because "[^"\n]{1,200}" failed')


def passed_on(job: dict, unsuccessful: list[str]) -> bool:
    """Whether *job* is a summary that ended as one does when a job it reads
    did not succeed: ``failure``, in that step and no other. Any other end
    is its own."""
    own = [step for step in job.get("steps") or [] if broke(step["conclusion"])]
    return (job["conclusion"] == "failure"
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
                  and not any(broke(step["conclusion"]) for step in job.get("steps") or [])):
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
        r"|actions/runs/[1-9][0-9]*/(?:(?:attempts/[1-9][0-9]*/)?jobs\?per_page=100&page=[1-9][0-9]*"
        r"|attempts/[1-9][0-9]*|artifacts\?per_page=100&page=[1-9][0-9]*)"
        r"|actions/artifacts/[1-9][0-9]*/zip|check-runs/[1-9][0-9]*/annotations\?per_page=100"
        r"|actions/workflows/ci\.yml/runs\?(?:branch=[A-Za-z0-9_.%~-]+&event=pull_request"
        r"|head_sha=[0-9a-f]{40}&event=merge_group)&per_page=100"
        r"|git/ref/heads/main|issues\?state=all&creator=github-actions%5Bbot%5D&per_page=100&page=[1-9][0-9]*)\Z",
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


def brief(value):
    """A value of the runner's record, cut to what a report can hold."""
    if isinstance(value, str):
        return value[:300]
    if isinstance(value, list):
        return [brief(item) for item in value[:20]]
    if isinstance(value, dict):
        return {str(key)[:300]: brief(item) for key, item in list(value.items())[:50]}
    return value


def by_file(rows: list[dict]) -> list[dict]:
    """One row for each file that ran again, or for each process that ended
    when no file is known to have ended it: how it came out, and every
    attempt in the runner's own words, no field left out. The runner writes
    how a retry came out (it has ``after``) ahead of the ends that led to it."""
    groups: dict[str, list[dict]] = {}
    for row in sorted(rows, key=lambda row: "after" in row):
        groups.setdefault(str(row.get("file") or row.get("cause") or row.get("process") or row["name"]), []).append(row)
    return [{**{key: brief(attempts[-1].get(key)) for key in ("name", "file", "reason")},
             "attempts": [brief(row) for row in attempts]} for attempts in groups.values()]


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
            found += [{"shard": where, **row} for row in by_file(rows)]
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


#: The one issue that says whether CI on main is failing, and who writes it.
ISSUE, BOT = "CI is failing on main", "github-actions[bot]"

#: Its line for a job that failed there: when that ended, the run, the job.
_ROW = re.compile(r"^- (\S+Z) \[run\]\((\S+)\) (.+)$", re.MULTILINE)

#: The first line of a closed one: the start of the oldest job of the run that closed it.
_PASSED = re.compile(r"<!-- CI passed, every job since (\S+) -->")


def passed_since(jobs: list[dict], name: str, when: str) -> bool:
    """Whether the job called *name* started after *when* and passed. No job
    of that name (shards are renumbered): whether every job did."""
    same = [job for job in jobs if job["name"] == name] or jobs
    return bool(same) and all(job["conclusion"] == "success" and job["started_at"] > when for job in same)


def main_issue(run: dict, jobs: list[dict], issue: dict | None) -> tuple[str, str] | None:
    """The state and the text the issue should have after *run*, or None to
    leave it as it is.

    A run closes it only when all its jobs ran and passed: one with a job
    skipped (the merge queue had tested the commit, ``ci_shards.deep_jobs``)
    is green and shows nothing new; the queue's run is then judged in its
    place (:func:`tested_by_queue`). And each job the issue names must have
    started after that failure ended. The jobs' own times decide, since a
    notification can arrive late or twice, and a rerun of the failed jobs
    keeps the times of those it did not run again."""
    is_open = bool(issue) and issue["state"] == "open"
    text = (issue or {}).get("body") or ""
    known = {name: (when, link) for when, link, name in _ROW.findall(text)}
    if is_open and not known:  # written by hand, or before the rows had times
        known = {"an earlier report": (issue["updated_at"], issue["html_url"])}
    where = f"[CI run]({run['html_url']}) for `{run['head_sha']}`"

    def rows(failures: dict[str, tuple[str, str]]) -> str:
        return "\n".join(f"- {when} [run]({link}) {name}" for name, (when, link) in failures.items())

    if run["conclusion"] == "success":
        if (not is_open or not jobs or any(job["conclusion"] != "success" for job in jobs)
                or not all(passed_since(jobs, name, when) for name, (when, _) in known.items())):
            return None
        oldest = min(job["started_at"] for job in jobs)
        return "closed", f"<!-- CI passed, every job since {oldest} -->\n{where} passed. Failed before it:\n\n{rows(known)}"

    failed = {job["name"]: (job["completed_at"] or run["updated_at"], run["html_url"]) for job in jobs
              if job["conclusion"] not in ("success", "skipped", "neutral")}
    failed = failed or {"No failed job reported. Check the run log.": (run["updated_at"], run["html_url"])}
    if is_open:  # what failed earlier stays until that job has passed
        still = {name: row for name, row in known.items() if not passed_since(jobs, name, row[0])}
    else:  # a late report of what has passed since does not open it again
        still, since = {}, _PASSED.match(text)
        failed = {name: row for name, row in failed.items()
                  if row[0] > known.get(name, ("",))[0] and not (since and since[1] > row[0])}
        if not failed:
            return None
    for name, row in failed.items():
        still[name] = max(row, still.get(name, row))
    return "open", f"{where} failed. Please fix main immediately.\n\n{rows(still)}"


def tested_by_queue(push: dict) -> tuple[dict, list[dict]] | None:
    """The merge queue's run of the commit *push* brought to main, and its
    jobs. Looked up again here: nothing the push run says of itself is taken.
    None when in doubt."""
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    # "1": whether the push may leave jobs out is not asked here, only what the queue ran.
    found, why = queue_evidence(push["event"], "1", push["head_sha"], repository)
    try:
        if found:
            link = f"https://github.com/{repository}/actions/runs/{found['id']}"
            return ({**push, "html_url": link},
                    pages(f"actions/runs/{found['id']}/attempts/{found['attempt']}/jobs", "jobs"))
    except UNKNOWN as exc:
        why = f"the queue run's jobs could not be read ({type(exc).__name__})"
    print(f"No merge queue run to judge instead: {why}")
    return None


def report() -> int:
    """Bring the issue in line with the finished run of main that red-main.yml was started by."""
    run = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))["workflow_run"]
    if api("git/ref/heads/main")["object"]["sha"] != run["head_sha"]:
        print("Superseded main commit")
        return 0
    issues: list[dict] = []
    for page in range(1, 1001):
        issues += (batch := api(f"issues?state=all&creator=github-actions%5Bbot%5D&per_page=100&page={page}"))
        if len(batch) < 100:
            break
    else:
        raise ValueError("incomplete issues")
    issue = next((item for item in issues if "pull_request" not in item and item["title"] == ISSUE
                  and item["user"]["login"] == BOT), None)
    try:
        jobs = pages(f"actions/runs/{int(run['id'])}/attempts/{int(run['run_attempt'])}/jobs", "jobs")
    except UNKNOWN:
        if run["conclusion"] == "success":
            raise
        jobs = []  # a failure is reported even when its jobs cannot be read
    change = main_issue(run, jobs, issue)
    if run["conclusion"] == "success" and issue and issue["state"] == "open" and change is None:
        queue = tested_by_queue(run)
        change = main_issue(*queue, issue) if queue else None
    if change is None:
        print("The issue stays as it is: this run shows nothing newer about main")
        return 0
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
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f"Cannot establish CI status ({type(exc).__name__}). Check the run and retry.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
