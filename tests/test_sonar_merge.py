from __future__ import annotations

import pytest
import yaml

from tests.test_branch_protection_runbook import CI


def test_sonar_job():
    job = yaml.safe_load(CI.read_text("utf8"))["jobs"]["sonar-merge"]
    assert job["name"] == "SonarCloud has no new issues"
    assert "if" not in job
    assert job["steps"][0]["if"] == "github.event_name == 'push' || github.event_name == 'schedule'"
    assert job["steps"][1]["if"] == "github.event_name == 'merge_group'"
    checkout, check = job["steps"][2:]
    assert checkout["if"] == check["if"] == "github.event_name == 'pull_request'"
    assert checkout["uses"].startswith("actions/checkout@")
    assert check["run"] == "python3 -I scripts/sonar_merge.py"
    assert not check.get("continue-on-error")
    assert job["permissions"] == {"checks": "read"}
    assert job["steps"][-1]["env"]["HEAD_SHA"] == "${{ github.event.pull_request.head.sha }}"


def test_the_required_unit_summary_waits_for_sonar():
    """The ruleset does not require Sonar by name: `Tests` blocks the merge for it."""
    jobs = yaml.safe_load(CI.read_text("utf8"))["jobs"]
    assert "sonar-merge" in jobs["tests-passed"]["needs"]
    assert "sonar-merge" not in jobs["plan"]["needs"]  # up to 20 minutes of an outside service


@pytest.mark.parametrize("event,states,code", [
    ("merge_group", [], 0), ("pull_request", ["success"], 0),
    ("pull_request", ["failure"], 1), ("pull_request", ["running", "success"], 0),
    ("pull_request", ["missing"], 1), ("pull_request", ["other"], 1),
    ("pull_request", ["wrong_head"], 1), ("pull_request", ["neutral"], 1),
])
def test_check(event, states, code, capsys):
    from scripts.sonar_merge import wait_for_check

    elapsed = [0]
    def read():
        state = states.pop(0) if len(states) > 1 else states[0]
        if state == "missing":
            return []
        return [dict(name="SonarCloud Code Analysis", id=2,
                     app={"slug": "fake" if state == "other" else "sonarqubecloud"},
                     status="in_progress" if state == "running" else "completed",
                     head_sha="old" if state == "wrong_head" else "new",
                     conclusion="success" if state in ("other", "wrong_head") else state)]

    def advance(seconds):
        elapsed[0] += seconds

    assert wait_for_check(event, "new", 42, read, lambda: elapsed[0], advance) == code
    output = capsys.readouterr().out
    if code:
        assert "pullRequest=42" in output
    if states and states[0] in ("missing", "other", "wrong_head"):
        assert elapsed[0] == 1200 and "did not answer" in output
