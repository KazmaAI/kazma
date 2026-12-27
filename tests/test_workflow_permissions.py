"""Every workflow says what its token may do, and only declared ones may write.

A workflow with no ``permissions:`` takes the repository's default token, and
on 2026-11-09 that default was read AND write, with leave to approve pull
requests: the CI workflow, which only reads the code and runs it, held a
token that could push. Three of six workflows declared nothing. Each one now
declares its own, so the repository's default can be read-only without
breaking a workflow, and a token that can write is on a short list with its
reason. A write is granted to the job that needs it, never to the whole
workflow (2026-11-16, OpenSSF Scorecard's Token-Permissions: release.yml
granted its writes at the top, where every job added later inherits them).
Planted workflows are the negative controls.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"

# (workflow file, "workflow" or the job's id, permission) -> why it writes.
WRITES: dict[tuple[str, str, str], str] = {
    ("red-main.yml", "report", "issues"):
        "maintains the one CI failure issue for main without checking out triggering code",
    ("daily-tests.yml", "report", "issues"):
        "keeps the one issue that says the daily tests fail; it checks out no code",
    ("coverage.yml", "report", "issues"):
        "keeps the one issue that says a coverage night was cut off; it checks out no code",
    ("release.yml", "release", "contents"):
        "creates the version tag and the release, and uploads its files",
    ("release.yml", "release", "id-token"):
        "Sigstore signing and SLSA provenance mint an OIDC token for the run",
    ("release.yml", "build", "contents"):
        "the release tag is pushed",
    ("release.yml", "windows-installer", "id-token"):
        "signing the Windows installer signs in to Azure with the run's OIDC token; no secret is stored",
    ("release.yml", "release", "attestations"):
        "build provenance is written to the attestations store",
    ("release.yml", "release", "artifact-metadata"):
        "actions/attest v4 records the attested files in the artifact storage record",
    ("pypi-reserve.yml", "publish", "id-token"):
        "PyPI Trusted Publishing mints an OIDC token; no PyPI token exists",
    ("codeql.yml", "analyze", "security-events"):
        "uploads CodeQL's results to GitHub's code scanning",
    ("scorecard.yml", "analysis", "security-events"):
        "uploads the Scorecard results to GitHub's code scanning",
    **{
        ("coverage.yml", job, "id-token"):
            "the Codecov upload proves the run with an OIDC token; no Codecov token is stored"
        for job in ("coverage", "postgres", "browser", "drills", "container", "durable")
    },
    ("scorecard.yml", "analysis", "id-token"):
        "publishing to the OpenSSF Scorecard API proves the run with an OIDC token",
}


def _grants(name: str, text: str) -> tuple[list[str], set[tuple[str, str, str]]]:
    """The problems in one workflow's permissions, and every write it grants."""
    doc: dict[Any, Any] = yaml.safe_load(text) or {}
    problems: list[str] = []
    writes: set[tuple[str, str, str]] = set()

    def read(scope: str, value: Any) -> None:
        if isinstance(value, str):
            # "write-all" grants everything; "read-all" more than any job here
            # needs. Either way the workflow has not said what it uses.
            problems.append(f"{name} ({scope}): permissions is {value!r}, name each permission")
            return
        for permission, level in (value or {}).items():
            if level == "write":
                writes.add((name, scope, str(permission)))
                if scope == "workflow":
                    problems.append(
                        f"{name}: '{permission}: write' is granted to the whole workflow; "
                        "grant it to the job that needs it"
                    )

    if "permissions" not in doc:
        problems.append(f"{name}: no top-level permissions, so it takes the repository's default token")
    else:
        read("workflow", doc["permissions"])
    for job_id, job in (doc.get("jobs") or {}).items():
        if isinstance(job, dict) and "permissions" in job:
            read(str(job_id), job["permissions"])
    return problems, writes


def _all() -> tuple[list[str], set[tuple[str, str, str]]]:
    problems: list[str] = []
    writes: set[tuple[str, str, str]] = set()
    files = sorted(WORKFLOWS.glob("*.y*ml"))
    assert files, "no workflow files found"
    for workflow in files:
        found, granted = _grants(workflow.name, workflow.read_text(encoding="utf-8"))
        problems += found
        writes |= granted
    return problems, writes


def test_every_workflow_declares_its_permissions():
    problems, _ = _all()
    assert not problems, problems


def test_only_declared_permissions_write():
    _, writes = _all()
    undeclared = sorted(writes - set(WRITES))
    assert not undeclared, (
        f"these grant write without a reason in WRITES: {undeclared}"
    )
    stale = sorted(set(WRITES) - writes)
    assert not stale, f"WRITES names a grant no workflow makes: {stale}"


def test_negative_control_a_workflow_without_permissions_is_found():
    planted = "name: X\non:\n  push:\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps: []\n"
    problems, writes = _grants("planted.yml", planted)
    assert problems and "no top-level permissions" in problems[0]
    assert not writes


def test_negative_control_write_all_and_an_undeclared_write_are_found():
    blanket = "name: X\npermissions: write-all\njobs: {}\n"
    problems, _ = _grants("planted.yml", blanket)
    assert problems and "write-all" in problems[0]

    job_write = (
        "name: X\npermissions:\n  contents: read\njobs:\n  a:\n"
        "    permissions:\n      contents: write\n    steps: []\n"
    )
    problems, writes = _grants("planted.yml", job_write)
    assert not problems
    assert writes == {("planted.yml", "a", "contents")}
    assert not writes <= set(WRITES)


def test_negative_control_a_write_granted_to_the_whole_workflow_is_found():
    """release.yml as it was until 2026-11-16."""
    top_level = (
        "name: X\npermissions:\n  contents: write\n  id-token: write\njobs:\n  a:\n"
        "    runs-on: ubuntu-latest\n    steps: []\n"
    )
    problems, _ = _grants("planted.yml", top_level)
    assert any("granted to the whole workflow" in p for p in problems)


def test_red_main_has_no_untrusted_checkout_or_pr_trigger():
    doc = yaml.safe_load((WORKFLOWS / "red-main.yml").read_text(encoding="utf-8"))
    assert doc[True] == {"workflow_run": {"workflows": ["CI"], "branches": ["main"], "types": ["completed"]}}
    job = doc["jobs"]["report"]
    assert job["permissions"] == {"issues": "write", "actions": "read", "checks": "read", "contents": "read"}
    assert "event == 'push'" in job["if"] and "event == 'schedule'" in job["if"]
    # A run in which one job ran past its time limit ends as `cancelled`: that is one to look at.
    assert "conclusion" not in job["if"]
    assert "head_repository.full_name == github.repository" in job["if"]
    # One script of main itself: no `ref`, no token kept, and no value pasted into the shell.
    checkout, step = job["steps"]
    assert checkout["uses"].startswith("actions/checkout@") and checkout["with"] == {
        "persist-credentials": False, "sparse-checkout": "scripts/ci_delivery.py", "sparse-checkout-cone-mode": False}
    report = "python3 -I scripts/ci_delivery.py report"
    assert step["run"] == f"{report} || {{ sleep 60; {report}; }}"
    assert step["env"] == {"GH_TOKEN": "${{ github.token }}", "GH_REPO": "${{ github.repository }}"}


def test_red_main_reconciles_one_bot_issue_and_ignores_stale_runs(tmp_path, monkeypatch):
    import json

    from scripts import ci_delivery

    event, own = tmp_path / "event.json", {"full_name": "test/repo"}
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setenv("GITHUB_REPOSITORY", "test/repo")
    head, old = "a" * 40, "b" * 40
    monkeypatch.setenv("GITHUB_SHA", head)
    monkeypatch.setattr(ci_delivery, "JOBS", {"Tests": [], "Lint": []})
    runs = {sha: {"id": number, "event": "push", "head_branch": "main", "head_sha": sha, "status": "completed",
                  "name": "CI", "conclusion": "failure", "run_attempt": 1, "run_started_at": "2026-12-13T09:00:00Z",
                  "html_url": f"https://example.test/run/{number}",
                  "path": ".github/workflows/ci.yml", "repository": own, "head_repository": own}
            for number, sha in ((7, head), (6, old))}
    jobs = [{"id": 1, "name": "Tests"}, {"id": 2, "name": "Lint"}]
    issues = [{"title": "CI is failing on main", "user": {"login": "other"}}]
    writes = []

    def fake(cmd, input=None, timeout=0, cwd=None):
        assert cmd[:3] == ["gh", "api", "--method"]
        path = cmd[-1].removeprefix("repos/{owner}/{repo}/")
        if cmd[3] != "GET":
            data = json.loads(input)
            writes.append((cmd[3], path))
            if cmd[3] == "POST":
                issues.append({"number": 42, "user": {"login": "github-actions[bot]"}, "state": "open"})
            issues[-1].update(data)
            return "{}"
        if path == "git/ref/heads/main":
            return json.dumps({"object": {"sha": head}})
        if path.startswith("issues?"):
            return json.dumps(issues)
        if path.startswith("actions/workflows/ci.yml/runs?"):
            return json.dumps({"total_count": 1, "workflow_runs": [run for sha, run in runs.items() if sha in path]})
        assert path.startswith("actions/runs/7/jobs?")
        return json.dumps({"total_count": len(jobs), "jobs": jobs})

    monkeypatch.setattr(ci_delivery.subprocess, "check_output", fake)

    def report(hour, tests, sha=head):
        for job in jobs:
            job.update(conclusion=tests if job["name"] == "Tests" else "success", run_attempt=1,
                       html_url=f"https://example.test/{hour}", started_at=f"2026-12-13T{hour:02}:00:00Z")
        event.write_text(json.dumps({"workflow_run": runs[sha]}), encoding="utf-8")
        assert ci_delivery.report() == 0

    report(9, "failure")
    report(9, "failure")
    assert writes == [("POST", "issues")]  # told twice, written once
    report(10, "failure")
    assert writes == [("POST", "issues"), ("PATCH", "issues/42")]
    body = issues[-1]["body"]
    assert "Tests" in body and "Lint" not in body and head in body and "https://example.test/10" in body
    report(11, "success")
    assert issues[-1]["state"] == "closed"
    report(11, "success")
    assert len(writes) == 3
    report(12, "failure")
    assert issues[-1]["state"] == "open" and writes[-1] == ("PATCH", "issues/42")
    report(12, "failure", old)  # a run of an older commit ends late
    assert len(writes) == 4
