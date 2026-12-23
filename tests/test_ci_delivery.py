"""The sub-minute checks run first. Only their complete success starts the deep jobs."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from scripts import ci_delivery as delivery
from tests.test_branch_protection_runbook import RUNBOOK, runbook_check_names

CI = Path(__file__).resolve().parents[1] / ".github/workflows/ci.yml"


def jobs():
    return yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]


def bypasses(graph):
    independent = {*delivery.FAST, *delivery.BESIDE}
    aggregates = {"tests-passed", "playwright-smoke-passed", "postgres-passed"}
    bad = {key for key, job in graph.items() if key not in independent | aggregates | {"plan"}
           and (job.get("needs") != ["plan"] or "always(" in job.get("if", ""))}
    plan = graph["plan"]
    if set(plan.get("needs", [])) != set(delivery.FAST) or plan.get("if") != "always()":
        bad.add("plan")
    if any(graph[key].get("needs") or graph[key].get("continue-on-error")
           or "if" in graph[key] for key in independent):
        bad.add("independence")
    return bad


def test_every_deep_job_waits_for_the_gate_and_the_gate_runs_before_selection():
    graph = jobs()
    assert not bypasses(graph)
    steps = graph["plan"]["steps"]
    gate = next(step for step in steps if step.get("run") == "python scripts/ci_delivery.py gate")
    assert gate["env"]["CHECKS"] == "${{ toJSON(needs) }}"
    assert not gate.get("if") and not gate.get("continue-on-error")
    assert steps.index(gate) < next(i for i, step in enumerate(steps) if step.get("id") == "select")
    graph["postgres"].pop("needs")
    graph["plan"]["needs"].remove("lint")
    assert bypasses(graph) == {"postgres", "plan"}


def unblocking(graph, required):
    """The jobs beside the deep stage whose red result would not block a merge."""
    loose = set()
    for key, check in delivery.BESIDE.items():
        holder = next((k for k, job in graph.items() if job["name"] == check), None)
        reads = holder == key or (holder in graph and key in graph[holder].get("needs", [])
                                  and graph[holder].get("if") == "always()")
        if check not in required or not reads:
            loose.add(key)
    return loose


def test_a_slow_check_delays_no_deep_job_and_still_blocks_a_merge():
    graph = jobs()
    required = runbook_check_names(RUNBOOK.read_text(encoding="utf-8"))
    assert not set(delivery.FAST) & set(delivery.BESIDE)
    assert not set(graph["plan"]["needs"]) & set(delivery.BESIDE)
    assert unblocking(graph, required) == set()
    # Controls: a summary that stops reading Sonar, one that may be skipped, a check off the list.
    assert unblocking(graph, required - {"Security Scan"}) == {"security"}
    graph["tests-passed"]["needs"].remove("sonar-merge")
    assert unblocking(graph, required) == {"sonar-merge"}
    graph["tests-passed"]["if"] = "success()"
    assert unblocking(graph, required) == {"sonar-merge", "readme-metrics"}


def test_skipped_ancestor_cannot_silently_skip_the_full_push_or_schedule():
    graph = jobs()
    assert not bypasses(graph)
    graph["sonar-merge"]["if"] = "github.event_name == 'pull_request' || github.event_name == 'merge_group'"
    assert "independence" in bypasses(graph)


@pytest.mark.parametrize("event", ["push", "schedule", "merge_group", "pull_request"])
def test_every_failure_or_missing_result_blocks_the_plan(event):
    good = {key: {"result": "success"} for key in delivery.FAST}
    assert delivery.blockers(event, good) == []
    with pytest.raises(ValueError):
        delivery.blockers("unknown", good)
    for key in good:
        assert delivery.blockers(event, {k: v for k, v in good.items() if k != key}) == [key]
        for status in ("cancelled", "failure", "skipped", ""):
            if status != good[key]["result"]:
                assert delivery.blockers(event, {**good, key: {"result": status}}) == [key]


def test_repair_limit_counts_distinct_failed_heads_and_preserves_red_retries():
    def run(sha, conclusion="failure", attempt=1):
        return {"head_sha": sha, "conclusion": conclusion, "run_attempt": attempt}

    history = [run("c"), run("c"), run("b"), run("a")]
    assert delivery.failed_heads(history) == ["c", "b", "a"]
    assert delivery.failed_heads([run("c"), run("b", "success"), run("a")]) == ["c"]
    assert delivery.failed_heads([run("c", "success", 2), run("b")]) == ["b"]
    assert delivery.failed_heads([run("c", "cancelled", 2), run("b")]) == ["b"]
    replay = [run("c", "success"), run("c"), run("b")]
    assert delivery.failed_heads(replay) == ["c", "b"]
    assert delivery.decision(replay, []) == "review earlier attempt"
    assert delivery.failed_heads([run("c"), run("d", "cancelled"), run("b")]) == ["c", "b"]
    assert delivery.failed_heads([run("d", "success"), *history]) == []
    assert delivery.decision(history, ["Tests"]) == "independent diagnosis required"
    assert delivery.decision(history[:3], ["Tests"]) == "repair"
    assert delivery.decision([run("a", None)], []) == "wait"
    assert delivery.decision([run("a", None)], ["Lint"]) == "diagnose while checks finish"
    assert delivery.decision([run("a", "success", 2)], []) == "review earlier attempt"
    assert delivery.decision([], []) == "missing evidence"


def test_previous_attempts_supply_evidence_instead_of_guessing(monkeypatch):
    runs = [dict(id=7, head_sha="c", conclusion="success", run_attempt=2)]
    previous = dict(head_sha="c", conclusion="cancelled", run_attempt=1)
    monkeypatch.setattr(delivery, "api", {"actions/runs/7/attempts/1": previous}.__getitem__)
    assert delivery.failed_heads(delivery.with_attempts(runs)) == []
    previous["conclusion"] = "failure"
    assert delivery.failed_heads(delivery.with_attempts(runs)) == ["c"]


def test_report_only_accepts_known_read_endpoints_as_a_single_operand(monkeypatch):
    calls = []
    monkeypatch.setattr(delivery.subprocess, "check_output",
                        lambda args, timeout: calls.append(args) or b"{}")
    for invalid in ("--help", "pulls/1 --verbose", "pulls/1\n", "../other", "pulls/0",
                    "actions/runs/1/jobs?per_page=100&page=1&extra=x",
                    "actions/workflows/ci.yml/runs?branch={owner}&event=pull_request&per_page=100"):
        with pytest.raises(ValueError):
            delivery.api(invalid)
    assert not calls
    for path in ("pulls/317", "pulls/317/commits?per_page=100&page=1",
                 "actions/runs/123/jobs?per_page=100&page=2", "actions/runs/123/attempts/1",
                 "actions/workflows/ci.yml/runs?branch=codex%2Fci-gates&event=pull_request&per_page=100"):
        assert delivery.api(path) == {}
        assert calls.pop() == ["gh", "api", "--method", "GET", "--", "repos/{owner}/{repo}/" + path]


def test_deleted_branch_uses_pr_commits_and_excludes_other_prs(monkeypatch):
    pr = dict(head=dict(ref="same", sha="new", repo={"id": 1}), created_at="10", closed_at="30")

    def run(sha, number=None):
        return dict(head_sha=sha, created_at="20", head_repository={"id": 1},
                    pull_requests=[] if number is None else [{"number": number}])
    rows = [run("new"), run("old"), run("other"), run("old", 2), run("linked", 1)]
    monkeypatch.setattr(delivery, "api", lambda path: [{"sha": "old"}] if path.startswith("pulls/")
                        else {"workflow_runs": rows})
    assert [r["head_sha"] for r in delivery.history(1, pr)] == ["new", "old", "linked"]


def test_gate_writes_a_diagnostic_without_treating_skips_as_success(tmp_path, monkeypatch):
    import json
    summary = tmp_path / "summary.md"
    checks = {key: {"result": "success"} for key in delivery.FAST}
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv("CHECKS", json.dumps(checks))
    assert delivery.gate() == 0
    checks["lint"]["result"] = "skipped"
    monkeypatch.setenv("CHECKS", json.dumps(checks))
    assert delivery.gate() == 1
    text = summary.read_text(encoding="utf-8")
    assert "- lint — skipped" in text and "Deep checks blocked." in text
    assert "- sonar-merge — through `Tests`" in text  # what the gate does not wait for is named


@pytest.mark.parametrize("change", ["none", "new head", "rerun", "new run", "pending", "duplicate"])
def test_review_requires_current_complete_job_evidence(monkeypatch, capsys, change):
    start = "2026-01-01T00:00:00Z"
    end = "2026-01-01T00:01:00Z"
    run = dict(id=20, head_sha="a", conclusion="success", created_at=start, updated_at=end, run_attempt=1)
    job = dict(id=30, name="Tests", started_at=start, completed_at=end, html_url="url",
               conclusion=None if change == "pending" else "success")
    pr = dict(head={"sha": "a"})
    jobs = [job, job] if change == "duplicate" else [job]
    responses = iter([pr, dict(jobs=jobs, total_count=len(jobs)),
                      dict(head={"sha": "b"}) if change == "new head" else pr])
    repeated = {**run, "run_attempt": 2 if change == "rerun" else 1, "id": 21 if change == "new run" else 20}
    snapshots = iter([[run], [repeated]])
    monkeypatch.setattr(delivery, "history", lambda *_: next(snapshots))
    monkeypatch.setattr(delivery, "api", lambda path: next(responses))
    if change == "none":
        assert delivery.review(1) == 0
        assert '"elapsed_seconds": 60' in capsys.readouterr().out
    else:
        with pytest.raises(ValueError):
            delivery.review(1)
