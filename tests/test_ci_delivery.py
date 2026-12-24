"""The sub-minute checks run first. Only their complete success starts the deep jobs."""
from __future__ import annotations

import base64
import json
import re
import sys
from itertools import permutations, product
from pathlib import Path

import pytest
import yaml

from scripts import ci_delivery as delivery
from scripts import ci_shards, prepush
from tests import test_fast_test_runner as fast_test_runner
from tests._ci_graph import trace
from tests.test_branch_protection_runbook import RUNBOOK, plan_selector, runbook_check_names

CI = Path(__file__).resolve().parents[1] / ".github/workflows/ci.yml"


def jobs():
    return yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]


AGGREGATES = {"tests-passed", "playwright-smoke-passed", "postgres-passed"}


def bypasses(graph):
    """The jobs that break the submission contract."""
    independent = {*delivery.FAST, *delivery.BESIDE}
    answers = ci_shards.deep_jobs(prepush.full_plan("contract"))
    bad = set()
    for key in graph.keys() - independent - AGGREGATES - {"plan"}:
        group = plan_selector(str(graph[key].get("if")))
        if (graph[key].get("needs") != ["plan"] or group not in answers
                or not (key == group or key.startswith(group + "-"))):
            bad.add(key)
    plan = graph["plan"]
    if set(plan.get("needs", [])) != set(delivery.FAST) or plan.get("if") != "${{ !cancelled() }}":
        bad.add("plan")
    bad.update(key for key in AGGREGATES if graph[key].get("if") != "always()" or "plan" not in graph[key]["needs"])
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


def test_a_job_without_the_whole_condition_or_an_early_job_with_one_is_found():
    whole = jobs()["tests"]["if"]
    answer = "fromJSON(needs.plan.outputs.selection).jobs['tests']"
    for wrong in (None, answer, f"${{{{ success() && {answer} }}}}", f"${{{{ always() && {answer} }}}}",
                  f"${{{{ !cancelled() && {answer} }}}}", f"${{{{ needs.plan.result == 'success' && {answer} }}}}",
                  whole.replace("&& from", "|| from"), whole.replace("'tests'", "'unknown'"),
                  whole.replace("'tests'", "'postgres'")):
        graph = jobs()
        graph["tests"]["if"] = wrong
        assert bypasses(graph) == {"tests"}, wrong
    for early in (*delivery.FAST, *delivery.BESIDE):
        graph = jobs()
        graph[early]["if"] = "github.event_name == 'pull_request' || github.event_name == 'merge_group'"
        assert bypasses(graph) == {"independence"}, early


def test_every_answer_of_the_plan_starts_a_job():
    groups = {plan_selector(str(job.get("if"))) for job in jobs().values()} - {None}
    assert groups == set(ci_shards.deep_jobs(prepush.full_plan("contract")))


# ── every event and outcome, through to the required checks ──────────────

EVENTS = ("pull_request", "merge_group", "push", "schedule")
SUMMARIES = ("tests-passed", "playwright-smoke-passed", "postgres-passed")
SHA = "a" * 40
ASK = delivery.api


@pytest.fixture
def published(monkeypatch, tmp_path):
    """The selection the real plan step publishes for an event."""
    monkeypatch.setitem(sys.modules, "prepush", prepush)
    monkeypatch.setitem(sys.modules, "ci_delivery", delivery)
    monkeypatch.setattr(delivery, "api", lambda path: {"total_count": 0, "workflow_runs": []})

    def publish(event, plan=None, attempt="1"):
        if plan is not None:
            monkeypatch.setattr(ci_shards, "event_plan", lambda *_: json.loads(json.dumps(plan)))
        payload, output = tmp_path / "event.json", tmp_path / "output"
        payload.write_text("{}", encoding="utf-8")
        output.unlink(missing_ok=True)
        for name, value in {"GITHUB_EVENT_NAME": event, "GITHUB_EVENT_PATH": str(payload), "GITHUB_SHA": SHA,
                            "GITHUB_REPOSITORY": "KazmaAI/kazma", "GITHUB_RUN_ATTEMPT": attempt,
                            "GITHUB_OUTPUT": str(output), "GITHUB_STEP_SUMMARY": str(tmp_path / "summary")}.items():
            monkeypatch.setenv(name, value)
        assert ci_shards.main(["plan"]) == 0
        return output.read_text(encoding="utf-8").removeprefix("selection=").strip()

    return publish


def selected(e2e=()):
    """A pull request's plan: some unit files, no specialist."""
    return {**prepush.full_plan("affected"), "unit": sorted(prepush.MANDATORY), "e2e": sorted(e2e),
            "jobs": dict.fromkeys(prepush.SPECIALISTS, False)}


def mergeable(graph, results):
    """What the ruleset answers: GitHub counts a skipped required check as passed."""
    required = runbook_check_names(RUNBOOK.read_text(encoding="utf-8"))
    ended = {graph[key]["name"]: result for key, result in results.items()}
    return all(ended[name] in ("success", "skipped") for name in required)


@pytest.mark.parametrize("event", EVENTS)
def test_a_full_plan_runs_every_job_and_each_red_one_blocks(event, published):
    graph, selection = jobs(), published(event)
    good = trace(graph, event, selection, gate=delivery.blockers)
    assert set(good.values()) == {"success"} and mergeable(graph, good)
    for key in graph.keys() - set(SUMMARIES):
        for ended in ("failure", "cancelled"):
            results = trace(graph, event, selection, gate=delivery.blockers, ends={key: ended})
            assert not mergeable(graph, results), (key, ended)
            if key in delivery.FAST or key == "plan":
                assert {results[name] for name in SUMMARIES} == {"failure"}
                assert results["tests"] == results["fresh-install"] == "skipped"
            else:
                assert results["postgres"] != "skipped"  # a slow red check withholds nothing


def test_a_plan_that_leaves_jobs_out_passes_and_an_unplanned_skip_does_not(published):
    graph = jobs()
    some = published("pull_request", selected(["tests/e2e/test_smoke.py"]))
    results = trace(graph, "pull_request", some, gate=delivery.blockers)
    assert results["playwright-smoke"] == results["tests"] == "success"
    assert results["postgres"] == results["fresh-install-windows"] == "skipped"
    assert mergeable(graph, results)
    # No affected browser file: the job does not start, and that is a pass.
    none = published("pull_request", selected())
    results = trace(graph, "pull_request", none, gate=delivery.blockers)
    assert results["playwright-smoke"] == "skipped" and results["playwright-smoke-passed"] == "success"
    assert mergeable(graph, results)
    # The same skip when the plan wanted the job, or said nothing, is a failure.
    for selection in (some, json.dumps({**json.loads(none), "jobs": {}})):
        broken = trace(graph, "pull_request", selection, gate=delivery.blockers, ends={"playwright-smoke": "skipped"})
        assert broken["playwright-smoke-passed"] == "failure" and not mergeable(graph, broken)


@pytest.mark.parametrize("event", EVENTS)
@pytest.mark.parametrize("during", ["compile-check", "plan", "tests"])
def test_a_cancelled_run_never_reads_as_a_pass(event, during, published):
    graph = jobs()
    results = trace(graph, event, published(event), gate=delivery.blockers, cancelled_during=during)
    assert results["compile-check"] == ("cancelled" if during == "compile-check" else "success")
    assert results["tests"] == ("cancelled" if during == "tests" else "skipped")
    # Only the summaries still take a runner: they may never end as skipped.
    assert results["plan"] == {"compile-check": "skipped", "plan": "cancelled", "tests": "success"}[during]
    assert {results[name] for name in SUMMARIES} == {"failure"}
    assert not mergeable(graph, results)


def queue_run(**changes):
    own = {"full_name": "KazmaAI/kazma"}
    return dict(id=51180076998, event="merge_group", head_sha=SHA, path=delivery.WORKFLOW, status="completed",
                conclusion="success", run_attempt=1, repository=own, head_repository=own) | changes


def answers(*runs, total=None):
    return lambda path: {"total_count": len(runs) if total is None else total, "workflow_runs": list(runs)}


def test_main_does_not_repeat_the_queues_run_of_the_same_commit(monkeypatch, published, tmp_path):
    graph, asked = jobs(), []
    monkeypatch.setattr(delivery, "api", lambda path: asked.append(path) or answers(queue_run(run_attempt=2))(path))
    selection = published("push")
    assert asked == [f"actions/workflows/ci.yml/runs?head_sha={SHA}&event=merge_group&per_page=100"]
    link = "https://github.com/KazmaAI/kazma/actions/runs/51180076998 (attempt 2)"
    said = (tmp_path / "summary").read_text(encoding="utf-8")
    assert link in said and "specialists: none" in said
    results = trace(graph, "push", selection, gate=delivery.blockers)
    deep = {key for key in graph if plan_selector(str(graph[key].get("if")))}
    assert len(deep) > 20 and {results[key] for key in deep} == {"skipped"}
    assert {results[key] for key in graph.keys() - deep} == {"success"}
    # The early jobs still run on main, and `Tests` still reads two of them.
    for early in (*delivery.FAST, "readme-metrics", "sonar-merge"):
        red = trace(graph, "push", selection, gate=delivery.blockers, ends={early: "failure"})
        assert red["tests-passed"] == "failure", early
    # Every other event, and a rerun, runs everything and does not even ask.
    asked.clear()
    for event, attempt in (("schedule", "1"), ("merge_group", "1"), ("push", "2")):
        full = json.loads(published(event, attempt=attempt))
        assert full["unit"] is None and all(full["jobs"].values()), event
    assert not asked


def _raises(error):
    def api(path):
        raise error
    return api


@pytest.mark.parametrize("api", [
    answers(), answers(queue_run(), queue_run(id=2)), answers(queue_run(), total=2),
    answers(queue_run(), queue_run(id=2, conclusion="failure")),
    *(answers(queue_run(**change)) for change in (
        {"conclusion": "failure"}, {"conclusion": "cancelled"}, {"conclusion": "skipped"}, {"conclusion": None},
        {"status": "in_progress", "conclusion": None}, {"status": "in_progress"}, {"head_sha": "b" * 40},
        {"event": "push"}, {"event": "pull_request"}, {"path": ".github/workflows/other.yml"},
        {"repository": {"full_name": "someone/kazma"}}, {"head_repository": {"full_name": "someone/kazma"}},
        {"head_repository": None}, {"id": None})),
    lambda path: {}, lambda path: [], lambda path: None, lambda path: {"total_count": 1, "workflow_runs": None},
    _raises(OSError("no gh")), _raises(ValueError("not json")), _raises(delivery.subprocess.TimeoutExpired("gh", 45)),
    _raises(delivery.subprocess.CalledProcessError(1, "gh")),
])
def test_any_doubt_about_the_queues_run_runs_the_full_plan_on_main(monkeypatch, published, tmp_path, api):
    monkeypatch.setattr(delivery, "api", api)
    selection = json.loads(published("push"))
    assert selection["unit"] is None and selection["e2e"] is None and all(selection["jobs"].values())
    assert selection["reason"].startswith("push, full plan: ") and len(selection["reason"]) > 30
    assert selection["reason"] in (tmp_path / "summary").read_text(encoding="utf-8")


def test_an_unknown_commit_or_repository_is_never_looked_up(monkeypatch):
    monkeypatch.setattr(delivery, "api", answers(queue_run()))
    assert delivery.queue_evidence("push", "1", SHA, "KazmaAI/kazma")[0] == {"id": 51180076998, "attempt": 1}
    for wrong in (("push", "", SHA, "KazmaAI/kazma"), ("push", "1", SHA[:9], "KazmaAI/kazma"),
                  ("push", "1", SHA + "\n", "KazmaAI/kazma"), ("push", "1", SHA, "")):
        run, why = delivery.queue_evidence(*wrong)
        assert run is None and why


def test_only_the_plan_may_read_runs_and_nothing_more():
    graph = jobs()
    assert graph["plan"]["permissions"] == {"contents": "read", "actions": "read"}
    assert {key for key, job in graph.items() if "actions" in (job.get("permissions") or {})} == {"plan"}
    select = next(step for step in graph["plan"]["steps"] if step.get("id") == "select")
    assert select["env"] == {"GH_TOKEN": "${{ github.token }}", "GH_REPO": "${{ github.repository }}"}


@pytest.mark.parametrize("during", ["compile-check", "tests"])
def test_control_a_summary_that_stops_for_a_cancel_would_read_as_passed(during, published):
    graph = jobs()
    for name in SUMMARIES:
        graph[name]["if"] = "${{ !cancelled() }}"
    assert bypasses(graph) == set(SUMMARIES)
    results = trace(graph, "pull_request", published("pull_request", selected()), gate=delivery.blockers,
                    cancelled_during=during)
    assert {results[name] for name in SUMMARIES} == {"skipped"}


def test_a_skipped_ancestor_cannot_reach_the_deep_jobs(published):
    """The defect of 2026-12-22: a job skipped on pushes, somewhere above the
    plan, skipped every deep job on main although the plan had succeeded."""
    graph, selection = jobs(), published("push")
    graph["lint"] |= {"needs": ["optional"], "if": "${{ !cancelled() }}"}
    graph["optional"] = {"name": "Optional", "if": "github.event_name == 'pull_request'"}
    results = trace(graph, "push", selection, gate=delivery.blockers)
    assert results.pop("optional") == "skipped" and set(results.values()) == {"success"}
    # Control: the conditions as they were, leaning on GitHub's implied success().
    for job in graph.values():
        group = plan_selector(str(job.get("if")))
        if group in ("tests", "playwright-smoke", "unified-turn-lifecycle"):
            del job["if"]
        elif group:
            job["if"] = f"fromJSON(needs.plan.outputs.selection).jobs['{group}']"
    results = trace(graph, "push", selection, gate=delivery.blockers)
    assert results["plan"] == "success" and results["tests"] == results["postgres"] == "skipped"
    assert {results[name] for name in SUMMARIES} == {"failure"}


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
    outage = "rerun the failed jobs once and report it"
    assert delivery.decision([run("a")], ["Tests"], only_infrastructure=True) == outage
    assert delivery.decision([run("a", attempt=2)], ["Tests"], only_infrastructure=True) == "review earlier attempt"
    assert delivery.decision(history, ["Tests"], only_infrastructure=True) == "independent diagnosis required"


def test_previous_attempts_supply_evidence_instead_of_guessing(monkeypatch):
    runs = [dict(id=7, head_sha="c", conclusion="success", run_attempt=2)]
    previous = dict(head_sha="c", conclusion="cancelled", run_attempt=1)
    ended = [("Tests", "failure"), ("Select affected tests", "failure"), ("Tests, shard 1", "cancelled")]
    monkeypatch.setattr(delivery, "api", lambda path: [] if path.startswith("check-runs/") else {
        "actions/runs/7/attempts/1": previous,
        "actions/runs/7/attempts/1/jobs?per_page=100&page=1": listing(*ended)}[path])
    assert delivery.failed_heads(with_attempts(runs)) == []  # only summaries were red
    previous["conclusion"] = "failure"
    assert delivery.failed_heads(with_attempts(runs)) == ["c"]


def with_attempts(runs):
    return delivery.with_attempts(runs, delivery.reader())


def listing(*ended, **more):
    return {"total_count": len(ended), "jobs": [{"id": n, "name": name, "conclusion": conclusion, **more}
                                                for n, (name, conclusion) in enumerate(ended, 1)]}


def test_pushing_before_a_red_run_ends_does_not_reset_the_repair_count(monkeypatch):
    """17 of 43 cancelled runs in the audit's sample already had a failed job."""
    runs = [dict(id=n, head_sha=sha, conclusion="cancelled", run_attempt=1) for n, sha in ((3, "c"), (2, "b"), (1, "a"))]
    red = listing(("Compile Check", "success"), ("Tests, shard 11", "failure"), ("Tests, shard 2", "cancelled"),
                  ("Tests", "failure"))
    monkeypatch.setattr(delivery, "api", lambda path: red)
    evidence = with_attempts(runs)
    assert [run["red"] for run in evidence] == [["Tests, shard 11"]] * 3
    assert delivery.failed_heads(evidence) == ["c", "b", "a"]
    assert delivery.decision(evidence, ["Tests, shard 11"]) == "independent diagnosis required"
    # Control: cancelled before anything failed, a run says nothing about its commit.
    monkeypatch.setattr(delivery, "api", lambda path: listing(("Lint (Ruff)", "success"), ("Tests", "failure")))
    assert delivery.failed_heads(with_attempts(runs)) == []
    monkeypatch.setattr(delivery, "api", lambda path: {**red, "total_count": 5})
    with pytest.raises(ValueError, match="incomplete"):
        with_attempts(runs)


def test_the_jobs_that_only_report_for_others_are_named_as_ci_names_them():
    graph = jobs()
    assert {name: set(reads) for name, reads in delivery.DERIVED.items()} == {
        graph[key]["name"]: {graph[need]["name"].split("${{")[0] for need in graph[key]["needs"]}
        for key in ("plan", *SUMMARIES)}


CHECKOUT = "Run actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"
#: GitHub's own lines on run 50370129902 (2026-12-18).
NO_NETWORK = ["The process '/usr/bin/git' failed with exit code 128",
              "unable to access 'https://github.com/KazmaAI/kazma/': Recv failure: Connection reset by peer"]


@pytest.mark.parametrize("step,messages,why", [
    (CHECKOUT, NO_NETWORK, "checkout"), (CHECKOUT, NO_NETWORK[:1], "checkout"), (CHECKOUT, NO_NETWORK[1:], "checkout"),
    (CHECKOUT, [r"The process 'C:\Program Files\Git\bin\git.exe' failed with exit code 128"], "checkout"),
    ("Run tests", ["The hosted runner lost communication with the server. Anything in your workflow"], "runner"),
    ("Run tests", ["The runner has received a shutdown signal. This can happen when"], "runner"),
    # The checkout recovered on its second try and a test failed: the change's.
    ("Run tests (GATE — failures fail CI)", ["Process completed with exit code 1.", *NO_NETWORK], ""),
    (CHECKOUT, ["Process completed with exit code 1."], ""), ("Run tests", [], ""),
])
def test_only_githubs_own_fault_is_called_infrastructure(step, messages, why):
    job = {"steps": [{"name": "Set up job", "conclusion": "success"}, {"name": step, "conclusion": "failure"}]}
    found = delivery.infrastructure(job, messages)
    assert why in found and bool(found) == bool(why)


RERUN = "rerun the failed jobs once and report it"
LOST = "The hosted runner lost communication with the server. Anything in your workflow"
#: What GitHub writes on a matrix job it stopped because a sibling failed.
STOPPED = 'The strategy configuration was canceled because "tests._4" failed'
#: GitHub's own lines, as they were on 2026-12-24. On a job past its limit: signal-slot/yakogl, run
#: 51118587141. On one that a newer push replaced: this repository, run 51110488494.
LIMIT = ["The job has exceeded the maximum execution time of 5h0m0s", "The operation was canceled."]
CANCELLED = ["Canceling since a higher priority waiting request for ci-push-refs/heads/main exists",
             "The operation was canceled."]


GATE = "Every shard passed, or the plan needs none (GATE)"
#: The steps of a summary that is red because of a job it reads, as GitHub lists them.
PASSING_ON = [{"name": "Set up job", "conclusion": "success"},
              {"name": GATE, "conclusion": "failure"},
              {"name": "Complete job", "conclusion": "success"}]


def advice(monkeypatch, capsys, *ended, run="failure", steps=None):
    """What ``review`` says of a run whose jobs ended so: (name, conclusion, GitHub's lines).
    *steps* has a job's steps, or how each ended. A summary not in it failed in its gate step."""
    start, end = "2026-01-01T00:00:00Z", "2026-01-01T00:01:00Z"
    rows = [dict(id=n, name=name, conclusion=conclusion, started_at=start, completed_at=end, html_url="url",
                 steps=[step if isinstance(step, dict) else {"name": "Run tests", "conclusion": step}
                        for step in (steps or {}).get(name, PASSING_ON if name in delivery.DERIVED else ())])
            for n, (name, conclusion, *_) in enumerate(ended, 1)]
    said = {n: [{"message": line} for line in lines] for n, (_, _, *lines) in enumerate(ended, 1)}
    head = dict(id=20, head_sha="a", conclusion=run, created_at=start, updated_at=end, run_attempt=1)

    def api(path):
        if path.startswith("check-runs/"):
            return said[int(path.split("/")[1])]
        if "/artifacts" in path:
            return dict(artifacts=[], total_count=0)
        return dict(jobs=rows, total_count=len(rows)) if "/jobs" in path else dict(head={"sha": "a"})

    monkeypatch.setattr(delivery, "history", lambda *_: [head])
    monkeypatch.setattr(delivery, "api", api)
    assert delivery.review(1) == 1
    return json.loads(capsys.readouterr().out)


RUNNER_LOST = ("Tests, shard 4", "failure", LOST)


@pytest.mark.parametrize("other", ["cancelled", "startup_failure", "action_required", "stale", "neutral", "new word"])
def test_a_lost_runner_excuses_no_other_job_that_did_not_succeed(monkeypatch, capsys, other):
    said = advice(monkeypatch, capsys, RUNNER_LOST, ("Security Scan", other), ("Tests", "failure"))
    assert said["action"] == "repair" and said["unexplained"] == ["Security Scan"]
    assert list(said["infrastructure"]) == ["Tests, shard 4"]
    # Control: the lost runner alone, with the summary that is red because of it.
    said = advice(monkeypatch, capsys, RUNNER_LOST, ("Security Scan", "success"), ("Tests", "failure"))
    assert said["action"] == RERUN and said["unexplained"] == []


@pytest.mark.parametrize("lines,sibling,action", [
    ([STOPPED, "The operation was canceled."], "Tests, shard 2", RERUN),
    # Its own time limit ends a job as `cancelled` too, and that may be the change's.
    (["The job running on runner X has exceeded the maximum execution time of 30 minutes."], "Tests, shard 2", "repair"),
    (["Canceling since a higher priority waiting request exists"], "Tests, shard 2", "repair"),
    ([], "Tests, shard 2", "repair"),
    ([STOPPED], "Postgres, armed, stores", "repair"),  # no job of its own matrix failed
])
def test_a_cancelled_job_is_explained_only_by_the_red_sibling_that_stopped_it(monkeypatch, capsys, lines, sibling, action):
    said = advice(monkeypatch, capsys, RUNNER_LOST, (sibling, "cancelled", *lines), ("Tests", "failure"))
    assert said["action"] == action and said["unexplained"] == ([] if action == RERUN else [sibling])
    # The sibling that stopped it is judged for itself: a real failure is still repaired.
    said = advice(monkeypatch, capsys, ("Tests, shard 4", "failure"), (sibling, "cancelled", *lines))
    assert said["action"] == "repair" and "Tests, shard 4" in said["unexplained"]


@pytest.mark.parametrize("own,excused", [("cancelled", True), (None, True), ("failure", False),
                                         ("timed_out", False), ("new word", False)])
def test_a_cancelled_job_that_had_failed_by_itself_is_not_excused(own, excused):
    """GitHub ends a job as `cancelled` although a step of its own had failed before
    the sibling stopped it (encode/httpx, run 50753619488, Python 3.14)."""
    lost = {"name": "Tests, shard 4", "conclusion": "failure", "steps": []}
    stopped = {"name": "Tests, shard 2", "conclusion": "cancelled", "steps": [
        {"name": "Set up job", "conclusion": "success"}, {"name": "Run tests", "conclusion": own},
        {"name": "Upload", "conclusion": "skipped"}]}
    outside, unexplained = delivery.explain([lost, stopped], lambda job: [LOST] if job is lost else [STOPPED])
    assert list(outside) == ["Tests, shard 4"] and unexplained == ([] if excused else ["Tests, shard 2"])


def test_a_summary_is_explained_only_by_a_job_it_reads(monkeypatch, capsys):
    plan = "Select affected tests"
    for own in (("Playwright smoke", "failure"), ("Tests (Postgres backend)", "failure"), (plan, "failure")):
        said = advice(monkeypatch, capsys, RUNNER_LOST, ("Tests", "failure"), own)
        assert said["action"] == "repair" and said["unexplained"] == [own[0]]
    # Every summary is red because the plan is, and the plan because a check it waits for lost its runner.
    said = advice(monkeypatch, capsys, ("Lint (Ruff)", "failure", LOST), (plan, "failure"), ("Tests", "failure"),
                  ("Playwright smoke", "failure"), ("Tests (Postgres backend)", "failure"))
    assert said["action"] == RERUN and said["unexplained"] == []
    # The runner of the summary itself was lost, and everything it reads had passed.
    assert advice(monkeypatch, capsys, ("Tests", "failure", LOST))["action"] == RERUN


@pytest.mark.parametrize("lines,why", [
    (LIMIT, "ran past its time limit"), (LIMIT[:1], "ran past its time limit"), ([STOPPED, *LIMIT], "ran past its time limit"),
    # As older reports quote it.
    (["The job running on runner GitHub Actions 7 has exceeded the maximum execution time of 30 minutes."],
     "ran past its time limit"),
    (CANCELLED, ""), ([STOPPED], ""), ([], ""),
    (["The job was not acquired by Runner of type hosted even after multiple attempts"], ""),
    (["AssertionError: 'The job has exceeded the maximum execution time of 5h0m0s'"], "")])  # a test's own words
def test_only_githubs_own_line_tells_a_time_limit_from_a_cancel(lines, why):
    job = {"name": SHARD4, "conclusion": "cancelled", "steps": stepped("success", "cancelled", "failure")}
    assert delivery.cancelled_for_cause(job, lambda _: lines) == why
    # A step that had failed before says it by itself: nothing is asked.
    failed = {**job, "steps": stepped("failure", "cancelled")}
    assert delivery.cancelled_for_cause(failed, _raises(AssertionError("asked"))) == "cancelled after a step had failed"


def test_review_and_the_issue_give_one_answer_about_a_cancelled_job(monkeypatch, capsys):
    for lines, action in (([STOPPED], RERUN), ([STOPPED, *LIMIT], "repair")):
        said = advice(monkeypatch, capsys, RUNNER_LOST, ("Tests, shard 2", "cancelled", *lines), ("Tests", "failure"))
        late = {} if action == RERUN else {"Tests, shard 2": "ran past its time limit"}
        assert said["action"] == action and said["unexplained"] == list(late) and said["cancelled_for_cause"] == late
        state, red, _ = standing([ci_run(*everything(10), ended("Tests, shard 2", "success", 10)), ci_run(
            ended("Tests, shard 2", "cancelled", 40) | {"notes": lines})])
        assert (state, {job["name"]: job["says"] for job in red}) == ("red" if late else "green", late)


def test_review_sees_a_cancelled_jobs_own_failed_step(monkeypatch, capsys):
    stopped = ("Tests, shard 2", "cancelled", STOPPED)
    for ends, action in ((("success", "cancelled"), RERUN), (("failure", "cancelled"), "repair")):
        said = advice(monkeypatch, capsys, RUNNER_LOST, stopped, ("Tests", "failure"), steps={"Tests, shard 2": ends})
        assert said["action"] == action and said["unexplained"] == ([] if action == RERUN else ["Tests, shard 2"])


def test_a_run_cancelled_after_a_step_had_failed_counts_as_a_failed_commit(monkeypatch):
    runs = [dict(id=1, head_sha="a", conclusion="cancelled", run_attempt=1)]
    for ends, red in ((("failure", "cancelled"), True), (("success", "failure", "skipped"), True),
                      # What fails once the job is being stopped may fail because of that.
                      (("cancelled", "failure"), False), (("success", "cancelled"), False), ((), False)):
        rows = listing(("Tests, shard 1", "cancelled"), steps=[{"name": "s", "conclusion": end} for end in ends])
        for lines, late in ((CANCELLED, False), (LIMIT, True)):
            monkeypatch.setattr(delivery, "api", lambda path, rows=rows, lines=lines: [
                {"message": line} for line in lines] if path.startswith("check-runs/") else rows)
            assert delivery.failed_heads(with_attempts(runs)) == (["a"] if red or late else []), (ends, lines)


@pytest.mark.parametrize("end,step,passed_on", [
    ("failure", (GATE, "failure"), True), ("failure", None, False), ("failure", (GATE, "success"), False),
    ("failure", ("Set up job", "failure"), False), ("failure", (GATE, "timed_out"), False),
    ("startup_failure", None, False), ("new word", None, False), ("timed_out", None, False),
    ("action_required", None, False), ("neutral", None, False),
    ("cancelled", None, False), ("cancelled", (GATE, "failure"), False)])
def test_a_summary_that_ended_in_a_way_of_its_own_is_not_explained_by_what_it_reads(end, step, passed_on):
    lost = {"name": "Tests, shard 4", "conclusion": "failure", "steps": []}
    summary = {"name": "Tests", "conclusion": end, "steps": [{"name": "Set up job", "conclusion": "success"}]
               + ([{"name": step[0], "conclusion": step[1]}] if step else [])}
    outside, unexplained = delivery.explain([lost, summary], lambda job: [LOST] if job is lost else [STOPPED])
    assert list(outside) == ["Tests, shard 4"]
    assert unexplained == ([] if passed_on else ["Tests"])


@pytest.mark.parametrize("steps", [
    [], PASSING_ON[:1], [{"name": "Set up job", "conclusion": "failure"}],
    [PASSING_ON[0], {**PASSING_ON[1], "conclusion": None}],
    [{"name": "Set up job", "conclusion": "failure"}, PASSING_ON[1]]],
    ids=["no steps", "no failed step", "another step failed", "the gate step has no end", "another step failed too"])
def test_a_summary_with_no_proof_that_it_passed_a_failure_on_is_not_excused(monkeypatch, capsys, steps):
    said = advice(monkeypatch, capsys, RUNNER_LOST, ("Tests", "failure"), steps={"Tests": steps})
    assert said["unexplained"] == ["Tests"] and said["action"] == "repair"
    # GitHub may also leave the steps out, and the issue about main asks the same question.
    row = ended("Tests", "failure", 21, steps=steps)
    for summary in (row, *([] if steps else [{**row, "steps": None}])):
        assert not delivery.passed_on(summary, [SHARD4])
        assert [job["name"] for job in standing([ci_run(ended(SHARD4, "failure", 12, 21), summary)])[1]] == [
            "Tests", SHARD4]
    # Control: the same job with the failed gate step. And that step proves nothing when all it reads passed.
    said = advice(monkeypatch, capsys, RUNNER_LOST, ("Tests", "failure"), steps={"Tests": PASSING_ON})
    assert said["unexplained"] == [] and said["action"] == RERUN
    said = advice(monkeypatch, capsys, ("Playwright, shard 1", "failure", LOST), ("Tests", "failure"))
    assert said["unexplained"] == ["Tests"] and said["action"] == "repair"


def test_each_summary_fails_for_others_in_one_step_and_that_step_is_known():
    graph = jobs()
    for key in ("plan", *SUMMARIES):
        said = [step["name"] for step in graph[key]["steps"] if delivery.PASSES_ON.search(step.get("name") or "")]
        assert len(said) == 1, key


def test_a_run_that_ended_in_a_way_not_known_here_is_a_failed_commit():
    def run(sha, conclusion):
        return {"head_sha": sha, "conclusion": conclusion, "run_attempt": 1}

    broken = [run("c", "startup_failure"), run("b", "new word"), run("a", "failure")]
    assert delivery.failed_heads(broken) == ["c", "b", "a"]
    assert delivery.decision(broken, []) == "independent diagnosis required"
    assert delivery.decision(broken[:1], []) == "repair"
    # These say nothing about the commit, and are never a pass either.
    for silent in ("cancelled", "action_required"):
        assert delivery.failed_heads([run("c", silent), run("b", "failure")]) == ["b"]
        assert delivery.decision([run("c", silent)], []) == "incomplete"


def recoveries_zip(body, **beside):
    """The archive of a shard: actions/upload-artifact v7 puts both kinds of file at its root."""
    from io import BytesIO
    from zipfile import ZipFile
    packed = BytesIO()
    with ZipFile(packed, "w") as archive:
        for name, text in beside.items():
            archive.writestr(f"damaged-{name}.jsonl", text)
        archive.writestr("test-recoveries.json", body)
    return packed.getvalue()


def written_by_the_runner(tmp_path, monkeypatch, body):
    """test-recoveries.json as scripts/fast_test.py writes it, from real pytest processes."""
    runner = fast_test_runner._runner()
    monkeypatch.setitem(fast_test_runner._STREAM_FILES, "test_kz_dies", body)
    fast_test_runner._stream_suite(tmp_path, monkeypatch, runner, ["test_a_done", "test_kz_dies"])
    runner.main()
    return (tmp_path / runner.RECOVERIES_NAME).read_text(encoding="utf-8")


def reported(monkeypatch, *artifacts):
    rows = [{"id": n, "name": name, "expired": packed is None} for n, (name, packed) in enumerate(artifacts, 1)]
    zips = {f"actions/artifacts/{n}/zip": packed for n, (_, packed) in enumerate(artifacts, 1)}
    monkeypatch.setattr(delivery, "fetch", zips.__getitem__)
    monkeypatch.setattr(delivery, "api", lambda path: {"total_count": len(rows), "artifacts": rows})
    return delivery.ran_again(9)


@pytest.mark.parametrize("deaths", [1, 2])
def test_what_ran_again_inside_a_job_is_reported_as_the_runner_wrote_it(tmp_path, monkeypatch, deaths):
    text = written_by_the_runner(tmp_path, monkeypatch, f"def test_b():\n    if _ran('kz') <= {deaths}:\n        os._exit(139)\n")
    written = json.loads(text)["recoveries"]
    assert written[0]["reason"] == "passed only alone" and {row["reason"] for row in written[1:]} == {"died"}
    row, = reported(monkeypatch, ("test-recoveries-unit-4", recoveries_zip(text)))
    assert (row["shard"], row["name"], row["file"], row["reason"]) == (
        "unit-4", "test_kz_dies.py::test_b", "test_kz_dies.py", "passed only alone")
    # One row, each end in it in order and how it came out last, with every field the runner has.
    assert row["attempts"] == [*written[1:], written[0]]


def test_the_row_of_a_file_is_headed_by_its_worst_test(tmp_path, monkeypatch):
    """As the runner writes it: the first test is skipped when it runs again, the second dies and then passes."""
    text = written_by_the_runner(tmp_path, monkeypatch, (
        "def test_a():\n    if _ran('one') == 1:\n        os._exit(139)\n    pytest.skip('not now')\n"
        "def test_b():\n    if _ran('two') == 1:\n        os._exit(139)\n"))
    answers = [(row["name"], row["reason"]) for row in json.loads(text)["recoveries"] if "after" in row]
    first, second = "test_kz_dies.py::test_a", "test_kz_dies.py::test_b"
    assert sorted(answers) == [(first, "unresolved"), (second, "passed only alone")]
    row, = reported(monkeypatch, ("test-recoveries-unit-4", recoveries_zip(text)))
    assert (row["name"], row["file"], row["reason"]) == (first, "test_kz_dies.py", "unresolved")
    assert row["tests_run_again"] == 2


def answer(test, reason, **more):
    return {"name": f"a.py::{test}", "file": "a.py", "test": f"a.py::{test}", "reason": reason, "after": "died", "runs": 2, **more}


def end(test, reason="died"):
    return {"name": f"a.py::{test}" if test else "a.py", "file": "a.py", "test": test and f"a.py::{test}", "reason": reason,
            "exit_code": 139}


GOOD = answer("test_2", "passed only alone")


@pytest.mark.parametrize("rows,name,reason,count", [
    ([answer("test_1", "unresolved"), GOOD], "test_1", "unresolved", 2),
    ([answer("test_1", "failed again alone"), GOOD], "test_1", "failed again alone", 2),
    ([answer("test_1", "unresolved"), answer("test_3", "failed again alone"), GOOD], "test_1", "unresolved", 3),
    # A reason of tomorrow, whatever it begins with, is never taken for a pass.
    ([answer("test_1", "its teardown was cut off"), answer("test_3", "failed again alone"), GOOD], "test_1",
     "its teardown was cut off", 3),
    ([answer("test_1", "passed only alone, and its teardown was cut off"), GOOD], "test_1",
     "passed only alone, and its teardown was cut off", 2),
    ([{**end("test_1"), "reason": "out of memory"}, GOOD], "test_1", "out of memory", 1),
    ([{key: value for key, value in answer("test_1", "").items() if key != "reason"}, GOOD], "test_1", None, 2),
    # What the later run showed clears no test that stays open, and one that did not run again is not counted.
    ([answer("test_1", "unresolved", retry="passed only alone"), GOOD], "test_1", "unresolved", 2),
    ([answer("test_1", "unresolved", retry=None), GOOD], "test_1", "unresolved", 1),
    # An end is told by the answer to it. One without an answer is not hidden by another test's pass.
    ([end("test_2"), GOOD], "test_2", "passed only alone", 1),
    ([end("test_1"), end("test_2"), GOOD], "test_1", "died", 1),
    ([end(None, "timed out")], None, "timed out", 0)])
def test_no_answer_of_a_file_hides_a_worse_one(rows, name, reason, count):
    for order in permutations(rows):
        row, = delivery.by_file(list(order))
        assert (row["name"], row["reason"]) == (f"a.py::{name}" if name else "a.py", reason)
        assert row["tests_run_again"] == count and len(row["attempts"]) == len(rows)


def test_the_runner_has_no_reason_that_the_report_takes_for_a_better_one():
    runner = fast_test_runner._runner()
    assert delivery.GRAVITY == {runner.PASSED_ALONE: 0, runner.SAME_ALONE: 0, runner.DAMAGED: 0, runner.DIED: 1,
                                runner.TIMED_OUT: 1, runner.OVER_LIMIT: 1, runner.FAILED_ALONE: 2}
    # `unresolved` ranks worst, with every reason that is not known here; and the runner has no other.
    reasons = re.search(r"# Why something is in the recoveries.*?\n((?:[A-Z_]+ = \"[^\"\n]+\"\n)+)",
                        Path(runner.__file__).read_text(encoding="utf-8"))
    named = set(re.findall(r'= "([^"\n]+)"', reasons.group(1)))
    assert named == set(delivery.GRAVITY) | {runner.UNRESOLVED}, "a reason of the runner that the report does not rank"


#: Whole rows of test-recoveries.json as scripts/fast_test.py wrote them on 2026-12-24 from real pytest
#: processes; only the folder in ``kept`` is changed. In the first one a test wrote a line into the record.
RUNNER_ROWS = {
    "damaged, and passed when run again": [
        {"name": "test_b_spoils.py::test_x", "file": "test_b_spoils.py", "test": "test_b_spoils.py::test_x",
         "reason": "passed only alone", "process": "chunk 00", "after": "record damaged", "runs": 2, "seconds": 0.4},
        {"name": "test_b_spoils.py::test_x", "reason": "record damaged",
         "detail": "its record kazma-results-118e5hqh.jsonl is damaged at line 16, and counts up to there",
         "file": "test_b_spoils.py", "test": "test_b_spoils.py::test_x", "cause": "test_b_spoils.py",
         "last_file": "test_b_spoils.py", "process": "chunk 00", "exit_code": 0, "ended_by": "itself",
         "seconds": 0.5, "files": 3, "kept": 1, "run_again": ["test_b_spoils.py", "test_c_not_reached.py"],
         "alone": {},
         "damage": {"file": "kazma-results-118e5hqh.jsonl", "line": 16,
          "before": "b'{\"start\": \"test_b_spoils.py::test_x\", \"limit\": 120.0, \"at\": 1798134354.6773129}'",
          "bad": "b'@everyone <b>text</b>'", "after": "b''",
          "seen": {"after": "start test_b_spoils.py::test_x", "before": "call test_b_spoils.py::test_x", "length": 1015, "expected": 993},
          "kept": "/home/runner/work/_temp/damaged-kazma-results-118e5hqh.jsonl"}},
    ],
    "damaged after its last test": [
        {"name": "chunk 00", "reason": "record damaged",
         "detail": "its record kazma-results-ocvrdv5k.jsonl is damaged at line 18, and counts up to there",
         "file": None, "test": None, "cause": None, "last_file": "test_c_not_reached.py", "process": "chunk 00",
         "exit_code": 0, "ended_by": "itself", "seconds": 0.5, "files": 3, "kept": 3, "run_again": [], "alone": {},
         "damage": {"file": "kazma-results-ocvrdv5k.jsonl", "line": 18,
          "before": "b'{\"test\": \"test_c_not_reached.py::test_c\", \"outcomes\": [\"passed\"], \"seconds\": 0.0006867000047350302}'",
          "bad": "b'text'", "after": "b''", "seen": None,
          "kept": "/home/runner/work/_temp/damaged-kazma-results-ocvrdv5k.jsonl"}},
    ],
    "interrupted by the runner, and passed when run again": [
        {"name": "test_ends.py::test_x", "file": "test_ends.py", "test": "test_ends.py::test_x",
         "reason": "passed only alone", "process": "chunk 00", "after": "timed out", "runs": 2, "seconds": 0.4,
         "detail": "the runner ended the process in the test's teardown, for the process's budget and not for the test"},
        {"name": "test_ends.py::test_x", "reason": "timed out", "detail": "out of its 900 s, in the test's teardown",
         "file": "test_ends.py", "test": "test_ends.py::test_x", "cause": "test_ends.py",
         "last_file": "test_a_done.py", "process": "chunk 00", "exit_code": 124,
         "ended_by": "the runner, for the process's budget", "seconds": 0.5, "files": 2, "kept": 1,
         "run_again": ["test_ends.py"], "alone": {}, "in_teardown": True, "test_seconds": 0.0},
    ],
    "damaged, and not seen to pass again": [
        {"name": "test_b_spoils.py::test_x", "file": "test_b_spoils.py", "test": "test_b_spoils.py::test_x",
         "reason": "unresolved", "process": "chunk 00", "after": "record damaged", "runs": 2, "seconds": 0.5},
        {"name": "test_b_spoils.py::test_x", "reason": "record damaged",
         "detail": "its record kazma-results-ky5fjk44.jsonl is damaged at line 13, and counts up to there",
         "file": "test_b_spoils.py", "test": "test_b_spoils.py::test_x", "cause": "test_b_spoils.py",
         "last_file": "test_a_done.py", "process": "chunk 00", "exit_code": 0, "ended_by": "itself", "seconds": 0.5,
         "files": 3, "kept": 1, "run_again": ["test_b_spoils.py", "test_c_not_reached.py"], "alone": {},
         "damage": {"file": "kazma-results-ky5fjk44.jsonl", "line": 13,
          "before": "b'{\"start\": \"test_b_spoils.py::test_x\", \"limit\": 120.0, \"at\": 1798134356.8978565}'",
          "bad": "b'text'", "after": "b''",
          "seen": {"after": "start test_b_spoils.py::test_x", "before": "call test_b_spoils.py::test_x", "length": 751, "expected": 746},
          "kept": "/home/runner/work/_temp/damaged-kazma-results-ky5fjk44.jsonl"}},
    ],
}


@pytest.mark.parametrize("what,head,damaged", [
    # The end of the process is told by the test's pass, and the damage is still shown.
    ("damaged, and passed when run again",
     {"name": "test_b_spoils.py::test_x", "file": "test_b_spoils.py", "reason": "passed only alone", "ended_by": "itself"}, True),
    ("damaged after its last test", {"name": "chunk 00", "file": None, "reason": "record damaged", "ended_by": "itself"}, True),
    ("damaged, and not seen to pass again",
     {"name": "test_b_spoils.py::test_x", "file": "test_b_spoils.py", "reason": "unresolved", "ended_by": "itself"}, True),
    ("interrupted by the runner, and passed when run again",
     {"name": "test_ends.py::test_x", "file": "test_ends.py", "reason": "passed only alone",
      "ended_by": "the runner, for the process's budget", "in_teardown": True}, False)])
def test_what_ended_a_process_and_a_damaged_record_are_shown(monkeypatch, what, head, damaged):
    rows = RUNNER_ROWS[what]
    packed = recoveries_zip(json.dumps({"exit_code": 0, "recoveries": rows}), **{"kazma-results-x": '@everyone\n{"recoveries": []}'})
    row, = reported(monkeypatch, ("test-recoveries-unit-4", packed))
    attempts, records = row.pop("attempts"), row.pop("damaged_records", [])
    assert row == {"shard": "unit-4", "shard_exit_code": 0, **head, "tests_run_again": 0 if head["file"] is None else 1}
    assert len(attempts) == len(rows) and len(records) == damaged
    if damaged:
        name = rows[-1]["damage"]["file"]
        assert records == [{"process": "chunk 00", "file": name, "line": rows[-1]["damage"]["line"], "kept": f"damaged-{name}"}]
    # What stands in the record is somebody else's text: the file is named, never quoted.
    said = json.dumps([row, attempts, records])
    assert "everyone" not in said and "b'" not in said and "expected" not in said


def test_a_damaged_record_in_a_shard_that_failed_is_not_told_as_in_a_green_one(monkeypatch):
    """The damage by itself ranks as a pass, in a red shard too: what made it red is said beside it."""
    def told(*rows):
        packed = recoveries_zip(json.dumps({"exit_code": 1, "recoveries": list(rows)}))
        row, = reported(monkeypatch, ("test-recoveries-unit-4", packed))
        assert row["shard_exit_code"] == 1 and len(row["damaged_records"]) == 1
        return row["name"], row["reason"], row.get("ended_by")

    alone, = RUNNER_ROWS["damaged after its last test"]
    assert told(alone) == ("chunk 00", "record damaged", "itself")
    # pytest came to no verdict, so a failure may stand in the lines that nobody can read: nothing clears that.
    unread = {"name": "(the damaged record of chunk 00)", "file": None, "test": None, "reason": "unresolved",
              "process": "chunk 00", "after": "died", "runs": 1, "seconds": 0.5}
    for test in (None, "test_c_not_reached.py::test_c"):  # also when a test was under way at the end
        died = {**alone, "reason": "died", "test": test, "exit_code": 139}
        for rows in permutations((unread, died)):
            assert told(*rows) == ("(the damaged record of chunk 00)", "unresolved", "itself")


def test_a_damaged_record_hides_no_worse_answer_and_is_hidden_by_none():
    damage = {"file": "r.jsonl", "line": 3, "bad": "b'text'", "kept": "nowhere ([Errno 28] No space left: '/tmp/damaged-r.jsonl')"}
    whole, open_end = {**end(None, "record damaged"), "damage": damage}, {**end("test_1", "record damaged"), "damage": damage}
    for rows, reason in (([whole, GOOD], "passed only alone"), ([whole, answer("test_1", "failed again alone")], "failed again alone"),
                         ([whole, answer("test_1", "a reason of tomorrow"), GOOD], "a reason of tomorrow"),
                         ([open_end, GOOD], "record damaged"),  # nothing answered for its test
                         ([whole], "record damaged")):
        for order in permutations(rows):
            row, = delivery.by_file(list(order))
            assert row["reason"] == reason
            assert row["damaged_records"] == [{"process": None, "file": "r.jsonl", "line": 3, "kept": None}]
    # A field that is not as we know it is not repeated either.
    row, = delivery.by_file([{**whole, "damage": "b'text'"}])
    assert row["damaged_records"] == [{"process": None, "file": None, "line": None, "kept": None}] and "text" not in json.dumps(row)


def test_a_record_that_is_long_or_from_another_version_is_still_reported(monkeypatch):
    long = {"name": "x" * 900, "reason": "died", "process": "chunk 01", "cause": None, "run_again": ["f"] * 99,
            "alone": {"test_a.py": "passed"}, "a field of tomorrow": 7}
    nobody = {"name": "(chunk 01: died, and nothing that ran again passed)", "file": None, "reason": "unresolved",
              "process": "chunk 01", "after": "died"}
    row, = reported(monkeypatch, ("test-recoveries-unit-1", recoveries_zip(json.dumps({"recoveries": [nobody, long]}))))
    assert row["reason"] == "unresolved" and [item["reason"] for item in row["attempts"]] == ["died", "unresolved"]
    first = row["attempts"][0]
    assert len(first["name"]) == 300 and len(first["run_again"]) == 20 and first["a field of tomorrow"] == 7
    assert first["alone"] == {"test_a.py": "passed"}


def test_a_record_that_cannot_be_read_is_said_and_never_dropped(monkeypatch):
    found = reported(monkeypatch, ("test-durations-unit-1", b""), ("test-recoveries-unit-5", None),
                     ("test-recoveries-unit-6", b"not a zip"), ("test-recoveries-unit-7", recoveries_zip('{"recoveries": [7]}')))
    assert [item["shard"] for item in found] == ["unit-5", "unit-6", "unit-7"]
    assert all("could not be read" in item["reason"] for item in found)
    assert reported(monkeypatch, ("test-durations-unit-1", b"")) == [] == reported(monkeypatch)


def test_ci_uploads_what_the_runner_writes_and_the_report_reads():
    upload = next(step for step in jobs()["tests"]["steps"]
                  if "test-recoveries" in str((step.get("with") or {}).get("name")))
    assert upload["if"] == "always()" and upload["with"]["if-no-files-found"] == "ignore"
    assert upload["with"]["name"] == "test-recoveries-unit-${{ matrix.shard }}"
    # The second is the copy of a process's record that somebody else wrote into. The wildcard makes the folder
    # itself the root of the archive, so both come out there under their own names.
    prefix = fast_test_runner._runner().DAMAGED_PREFIX
    assert upload["with"]["path"].splitlines() == [
        "${{ runner.temp }}/test-recoveries.json", f"${{{{ runner.temp }}}}/{prefix}*.jsonl"]
    # No other job runs the runner: none has recoveries to upload.
    assert [key for key, job in jobs().items() if "fast_test.py" in str([step.get("run") for step in job["steps"]])] == ["tests"]


def test_report_only_accepts_known_read_endpoints_as_a_single_operand(monkeypatch):
    calls, cwds = [], set()
    monkeypatch.setattr(delivery.subprocess, "check_output",
                        lambda args, timeout, cwd: calls.append(args) or cwds.add(cwd) or b"{}")
    for invalid in ("actions/artifacts/1/zip?x=1", "check-runs/0/annotations?per_page=100",
                    "actions/runs/1/attempts/0/jobs?per_page=100&page=1", "--help", "pulls/1 --verbose", "pulls/1\n", "../other", "pulls/0",
                    "actions/runs/1/jobs?per_page=100&page=1&extra=x",
                    "actions/workflows/ci.yml/runs?branch={owner}&event=pull_request&per_page=100"):
        with pytest.raises(ValueError):
            delivery.api(invalid)
    assert not calls
    for path in ("pulls/317", "pulls/317/commits?per_page=100&page=1",
                 "actions/runs/123/jobs?per_page=100&page=2", "actions/runs/123/jobs?filter=all&per_page=100&page=1",
                 f"actions/workflows/ci.yml/runs?head_sha={SHA}&per_page=100&page=1", "git/ref/heads/main",
                 f"contents/scripts/ci_delivery.py?ref={SHA}",
                 "issues?state=all&creator=github-actions%5Bbot%5D&per_page=100&page=1", "actions/runs/123/attempts/1",
                 "actions/runs/123/attempts/2/jobs?per_page=100&page=1", "actions/runs/123/artifacts?per_page=100&page=1",
                 "actions/artifacts/5/zip", "check-runs/6/annotations?per_page=100",
                 "actions/workflows/ci.yml/runs?branch=codex%2Fci-gates&event=pull_request&per_page=100",
                 f"actions/workflows/ci.yml/runs?head_sha={SHA}&event=merge_group&per_page=100"):
        assert delivery.api(path) == {}
        assert calls.pop() == ["gh", "api", "--method", "GET", "--", "repos/{owner}/{repo}/" + path]
    assert cwds == {Path(__file__).resolve().parents[1]}  # this repository's answers, from whatever folder it is run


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
                      dict(head={"sha": "b"}) if change == "new head" else pr, dict(artifacts=[], total_count=0)])
    repeated = {**run, "run_attempt": 2 if change == "rerun" else 1, "id": 21 if change == "new run" else 20}
    snapshots = iter([[run], [repeated]])
    monkeypatch.setattr(delivery, "history", lambda *_: next(snapshots))
    monkeypatch.setattr(delivery, "api", lambda path: next(responses))
    if change == "none":
        assert delivery.review(1) == 0
        said = json.loads(capsys.readouterr().out)
        assert said["elapsed_seconds"] == 60 and said["ran_again"] == [] and said["infrastructure"] == {}
    else:
        with pytest.raises(ValueError):
            delivery.review(1)


# ── the issue that says whether main is failing (red-main.yml) ───────────

# The answer is made of GitHub's runs alone. First from their lists, as GitHub
# gives them: a job's name, how it ended, its first and last minute, its attempt.


def ended(name, conclusion, start, end=None, attempt=1, steps=None):
    return dict(name=name, conclusion=conclusion, run_attempt=attempt, html_url=f"https://x.test/{name}/{start}",
                started_at=f"2026-12-24T{1 + start // 60:02}:{start % 60:02}:00Z",
                completed_at=f"2026-12-24T{1 + (end or start) // 60:02}:{(end or start) % 60:02}:00Z",
                steps=[{"name": "Run tests", "conclusion": conclusion}] if steps is None else steps)


SHARDS, LANES = "Tests, shard ${{ matrix.shard }}", "Postgres, ${{ matrix.lock }}, ${{ matrix.lane }}"


def standing(runs, count=0, expected=None):
    """With what GitHub wrote on each job, which is in ``notes`` here. The jobs of ci.yml are here those that
    *runs* name, with *count* shards if they do not name all; a finished run lists each it does not name as left
    out, as GitHub does, unless it is ``short``."""
    if expected is None:
        names = {row["name"] for run in runs for row in run["jobs"]}
        cut = {job: sorted(name for name in names if name.startswith(job.partition("${{")[0]) and name != job)
               for job in (SHARDS, LANES)}
        cut[SHARDS] = cut[SHARDS] if not count else [f"Tests, shard {n}" for n in range(1, count + 1)]
        expected = {name: [] for name in names if name not in cut[SHARDS] + cut[LANES]}
        expected |= {job: found for job, found in cut.items() if found}
        runs = [run if run["short"] or run["status"] != "completed" or run["conclusion"] == "startup_failure" else {
            **run, "jobs": run["jobs"] + [ended(job, "skipped", 0, attempt=run["run_attempt"]) for job, found in expected.items()
                                          if not {job, *found} & {row["name"] for row in run["jobs"]}]} for run in runs]
    return delivery.standing(runs, lambda job: job.get("notes", CANCELLED), expected)


def ci_run(*rows, status="completed", conclusion="success", at=0, attempt=1, short=False):
    return {"id": 1, "name": "CI", "status": status, "short": short, "conclusion": conclusion if status == "completed" else None,
            "run_attempt": max([attempt, *(row["run_attempt"] for row in rows)]), "html_url": f"https://x.test/run/{at}",
            "run_started_at": ended("CI", None, at)["started_at"], "jobs": list(rows)}


def never_started(at, *names):
    """A run that ended as ``startup_failure``: its jobs stay queued for good (this repository's run 32985894008)."""
    return ci_run(*[ended(name, None, at, steps=[]) for name in names], conclusion="startup_failure", at=at)


PG, SHARD4, SCAN = "Postgres, armed, stores", "Tests, shard 4", "Security Scan"


def passes_on(name, start, attempt=1):
    """A summary that is red because of a job it reads."""
    return ended(name, "failure", start, attempt=attempt, steps=[{"name": GATE, "conclusion": "failure"}])


def deep_left_out(at, scan="success", attempt=1):
    """A push whose commit the queue had tested, as GitHub lists it: a matrix left out is one job."""
    return [ended(SCAN, scan, at, at + 2, attempt), ended("Tests, shard ${{ matrix.shard }}", "skipped", at, attempt=attempt),
            ended("Postgres, ${{ matrix.lock }}, ${{ matrix.lane }}", "skipped", at, attempt=attempt),
            ended("Tests", "success", at + 3, attempt=attempt)]


def everything(at, minutes=10, **ends):
    return [ended(name, ends.get(key, "success"), at, at + minutes) for key, name in
            (("scan", SCAN), ("shard", SHARD4), ("pg", PG))] + [ended("Tests", "success", at + minutes)]


def stepped(*ends):
    return [{"name": f"Step {n}", "conclusion": end} for n, end in enumerate(ends)]


def shards(at, *ends):
    """Shard 1, 2, ... of a matrix, each as it ended. None has not."""
    return [ended(f"Tests, shard {n}", end, at) for n, end in enumerate(ends, 1)]


def others(at):
    """What a full run has beside its unit shards."""
    return [row for row in everything(at) if row["name"] != SHARD4]


SCENARIOS = {
    # Codex R11: a shard failed at 21, passed in a run whose first job started at 10 and the shard at 35;
    # then the failure that ended at 31 was told.
    "a late intermediate failure": ([
        ci_run(ended("Lint (Ruff)", "success", 10, 11), ended(SHARD4, "failure", 12, 21), passes_on("Tests", 21)),
        ci_run(ended("Lint (Ruff)", "success", 10, 11), ended(SHARD4, "success", 35, 45), ended("Tests", "success", 45)),
        ci_run(ended("Lint (Ruff)", "success", 22, 23), ended(SHARD4, "failure", 25, 31), passes_on("Tests", 31))],
        "green", []),
    # Gemini R11.1: a fix through the queue; the push that left the deep jobs out failed early; that job ran again.
    "an early job red on the push after a queue fix": ([
        ci_run(*everything(10, pg="failure")), ci_run(*everything(25)), ci_run(*deep_left_out(36, scan="failure"))],
        "red", [SCAN]),
    "that early job ran again and passed": ([
        ci_run(*everything(10, pg="failure")), ci_run(*everything(25)),
        ci_run(*deep_left_out(36, scan="failure"), ended(SCAN, "success", 45, 46, attempt=2),
               *[{**row, "run_attempt": 2} for row in deep_left_out(36)[1:]])], "green", []),
    # Gemini R11.2: run B started at 18 and failed at 48; run C started at 30 and had passed at 42.
    "side by side, the earlier one ended last": ([
        ci_run(ended(SCAN, "success", 18, 20), ended(PG, "failure", 18, 48), passes_on("Tests (Postgres backend)", 48)),
        ci_run(ended(SCAN, "success", 30, 32), ended(PG, "success", 30, 42), ended("Tests (Postgres backend)", "success", 42))],
        "green", []),
    "side by side, the later one failed": ([
        ci_run(ended(PG, "success", 18, 48)), ci_run(ended(PG, "failure", 30, 42))], "red", [PG]),
    # The verdict's 7.1: queue green, nightly red, a push that left the deep jobs out, then everything again.
    "a push that repeated nothing": ([
        ci_run(*everything(0)), ci_run(*everything(20, pg="failure")), ci_run(*deep_left_out(50))], "red", [PG]),
    "and then a full run": ([
        ci_run(*everything(0)), ci_run(*everything(20, pg="failure")), ci_run(*deep_left_out(50), *[
            {**row, "run_attempt": 2} for row in everything(60)])], "green", []),
    "a rerun of only the failed job": ([
        ci_run(*everything(10, pg="failure"), *[{**row, "run_attempt": 2} for row in everything(10) if row["name"] != PG],
               ended(PG, "success", 40, 50, attempt=2))], "green", []),
    # Nothing has shown the deep jobs yet.
    "only a push that left the deep jobs out": ([ci_run(*deep_left_out(10))], "untested", []),
    "no run": ([], "untested", []),
    "a run under way": ([ci_run(ended(SCAN, "success", 10), ended(PG, None, 12), status="in_progress")], "untested", []),
    "a run under way that already failed": ([ci_run(ended(SCAN, "failure", 10), ended(PG, None, 12), status="in_progress")],
                                            "red", [SCAN]),
    "a rerun under way leaves the result before it": ([ci_run(*everything(10)), ci_run(
        ended(PG, None, 40), status="in_progress")], "green", []),
    # An end that is not a pass is not one, whatever it is called.
    **{f"newest end {end}": ([ci_run(*everything(10)), ci_run(ended(PG, end, 40))], "red", [PG])
       for end in ("timed_out", "startup_failure", "neutral", "a new word")},
    # What was cancelled before a step of it failed says nothing: the execution before it stands.
    "cancelled before it had a runner": ([ci_run(*everything(10)), ci_run(ended(PG, "cancelled", 40, steps=[]))], "green", []),
    "a pass, then cancelled by hand": ([ci_run(*everything(10)), ci_run(ended(PG, "cancelled", 40))], "green", []),
    "a pass, then cancelled, and a step that ran after it failed": ([
        ci_run(*everything(10)), ci_run(ended(PG, "cancelled", 40, steps=stepped("cancelled", "failure")))], "green", []),
    "a pass, then cancelled after a step had failed": ([
        ci_run(*everything(10)), ci_run(ended(PG, "cancelled", 40, steps=stepped("failure", "cancelled")))], "red", [PG]),
    "never started": ([never_started(10, "Lint (Ruff)", SCAN, "Tests")], "red", ["Lint (Ruff)", SCAN, "Tests"]),
    "never started, beside a green queue run": ([ci_run(*everything(10)), never_started(30, SCAN, "Tests")], "red", [SCAN, "Tests"]),
    "never started, then a green run": ([never_started(10, SCAN, "Tests"), ci_run(*everything(30), at=30)], "green", []),
    "never started, then a push that left the summary's jobs out": ([
        ci_run(*everything(5)), never_started(20, SCAN, "Tests"), ci_run(*deep_left_out(30), at=30)], "red", ["Tests"]),
    "never started and lists no job": ([ci_run(*everything(10)), never_started(30)], "red", ["CI"]),
    "never started and lists no job, then a green run": ([never_started(10), ci_run(*everything(30), at=30)], "green", []),
    "never started and lists no job, then a push that left jobs out": ([
        ci_run(*everything(5)), never_started(20), ci_run(*deep_left_out(30), at=30)], "red", ["CI"]),
    "never started and lists no job, then a run that was cancelled": ([
        ci_run(*everything(5)), never_started(20), ci_run(ended(SCAN, "cancelled", 30), conclusion="cancelled", at=30)],
        "red", ["CI"]),
    # Any other end of a run is told by its jobs: here somebody cancelled one of them.
    "a run that failed only over a cancelled job": ([ci_run(*everything(10)), ci_run(
        ended(PG, "cancelled", 40), passes_on("Tests (Postgres backend)", 50), conclusion="failure", at=40),
        ci_run(ended("Tests (Postgres backend)", "success", 10))], "green", []),
    "a pass, then past its time limit": ([
        ci_run(*everything(10)), ci_run(ended(PG, "cancelled", 40) | {"notes": LIMIT})], "red", [PG]),
    "past its time limit, then a pass": ([
        ci_run(*everything(10)), ci_run(ended(PG, "cancelled", 5) | {"notes": LIMIT})], "green", []),
    "past its time limit, then cancelled by hand": ([
        ci_run(*everything(10)), ci_run(ended(PG, "cancelled", 40) | {"notes": LIMIT}), ci_run(ended(PG, "cancelled", 50))],
        "red", [PG]),
    "only ever cancelled": ([
        ci_run(*everything(10)[:2], ended(PG, "cancelled", 10)), ci_run(ended(PG, "cancelled", 40))], "untested", []),
    "a pass, a failure, then cancelled": ([
        ci_run(*everything(10)), ci_run(ended(PG, "failure", 25)), ci_run(ended(PG, "cancelled", 40))], "red", [PG]),
    "cancelled because a sibling failed": ([
        ci_run(*everything(10)), ci_run(ended(PG, "cancelled", 40) | {"notes": [STOPPED]},
                                        ended("Postgres, armed, documents", "failure", 40),
                                        passes_on("Tests (Postgres backend)", 50))], "red", ["Postgres, armed, documents"]),
    "two in the same second": ([ci_run(*everything(10, pg="failure")), ci_run(*everything(10))], "red", [PG]),
    # A summary's own failure counts, and a summary that read nothing does not answer it.
    # A summary that only ever passed something on stands for the jobs it reads.
    "a shard failed, passed when run again, and that run was cancelled": ([
        ci_run(ended(SCAN, "success", 10), *shards(10, "failure", "success"), passes_on("Tests", 20)),
        ci_run(*shards(30, "success", "cancelled"), passes_on("Tests", 40), conclusion="cancelled", at=30)], "green", []),
    "the same, and the other shard never passed": ([
        ci_run(ended(SCAN, "success", 10), *shards(10, "failure", "cancelled"), passes_on("Tests", 20)),
        ci_run(*shards(30, "success", "cancelled"), passes_on("Tests", 40), conclusion="cancelled", at=30)], "untested", []),
    "the same, and the other shard failed": ([
        ci_run(ended(SCAN, "success", 10), *shards(10, "failure", "failure"), passes_on("Tests", 20)),
        ci_run(*shards(30, "success", "cancelled"), passes_on("Tests", 40), conclusion="cancelled", at=30)],
        "red", ["Tests, shard 2"]),
    "the same, and the summary had also failed by itself": ([
        ci_run(ended(SCAN, "success", 10), *shards(10, "failure", "success"),
               ended("Tests", "failure", 20, steps=stepped("failure"))),
        ci_run(*shards(30, "success", "cancelled"), passes_on("Tests", 40), conclusion="cancelled", at=30)], "red", ["Tests"]),
    # One shard never stands for its matrix. A run under way gives only its finished jobs.
    "one shard of a run under way": ([
        ci_run(*deep_left_out(10)), ci_run(*others(20), *shards(20, "success", None, None), status="in_progress")],
        "untested", []),
    "a run under way whose other shards are not listed yet": ([
        ci_run(*deep_left_out(10)), ci_run(*others(20), *shards(20, "success"), status="in_progress")], "untested", [], 3),
    "that run, finished": ([
        ci_run(*deep_left_out(10)), ci_run(*others(20), *shards(20, *["success"] * 3))], "green", []),
    "that run, finished, one shard stopped before it had a runner": ([
        ci_run(*deep_left_out(10)), ci_run(*others(20), *shards(20, *["success"] * 2),
                                           ended("Tests, shard 3", "cancelled", 20, steps=[]))], "untested", []),
    "a run under way after a whole one": ([
        ci_run(*others(10), *shards(10, *["success"] * 3)), ci_run(*deep_left_out(20)),
        ci_run(*others(30), *shards(30, "success", None, None), status="in_progress")], "green", []),
    # No red is no green: a finished run that does not list what it should leaves that unknown.
    "a success that lists no job": ([ci_run(*everything(10)), ci_run(at=30, short=True)], "unknown", []),
    "a success that lists one shard of three": ([
        ci_run(*others(20), *shards(20, "success"), at=20, short=True)], "unknown", [], 3),
    "a success that does not list one job": ([ci_run(*everything(20)[1:], at=20, short=True), ci_run(
        ended(SCAN, None, 30), status="in_progress")], "unknown", []),
    "a success that does not list its summary": ([
        ci_run(*everything(10)), ci_run(*everything(30)[:-1], at=30, short=True)], "unknown", []),
    "a cancelled run that lists no job": ([
        ci_run(*everything(10)), ci_run(at=30, conclusion="cancelled", short=True)], "unknown", []),
    "a short list, then a whole green run": ([ci_run(at=10, short=True), ci_run(*everything(30))], "green", []),
    "a short list, then a red run": ([ci_run(at=10, short=True), ci_run(*everything(30, pg="failure"))], "red", [PG]),
    "a red run, then a short list": ([ci_run(*everything(10, pg="failure")), ci_run(at=30, short=True)], "red", [PG]),
    # A pass counts in the current attempt only, a failure until something answers it.
    "the list shows only the attempt before": ([ci_run(*everything(10), at=30, attempt=2, short=True)], "unknown", []),
    "passed, and the next attempt was cancelled": ([ci_run(*everything(10), *[
        {**row, "run_attempt": 2} for row in everything(30, pg="cancelled")], conclusion="cancelled", at=30)], "untested", []),
    "failed, and the next attempt was cancelled": ([ci_run(*everything(10, pg="failure"), *[
        {**row, "run_attempt": 2} for row in everything(30, pg="cancelled")], conclusion="cancelled", at=30)], "red", [PG]),
    "passed, and the next attempt is under way": ([ci_run(*everything(10), *[
        {**row, "run_attempt": 2, "conclusion": None} for row in everything(30)], status="in_progress")], "untested", []),
    # Two runs that cut the matrix differently: the commit has the shards that it has.
    "fewer shards, then more under way": ([
        ci_run(*others(10), *shards(10, *["success"] * 2)),
        ci_run(*others(20), *shards(20, "success", "success", "success", None), status="in_progress")], "unknown", []),
    "fewer shards, then more": ([
        ci_run(*others(10), *shards(10, *["success"] * 2)), ci_run(*others(20), *shards(20, *["success"] * 4))], "green", []),
    "more shards, one red, then fewer": ([
        ci_run(*others(10), *shards(10, "success", "success", "success", "failure")),
        ci_run(*others(20), *shards(20, *["success"] * 2))], "red", [SHARD4]),
    "a summary that failed by itself": ([
        ci_run(*everything(10)[:-1], ended("Tests", "failure", 20, steps=[{"name": "Set up job", "conclusion": "failure"}])),
        ci_run(*deep_left_out(50))], "red", ["Tests"]),
}


@pytest.mark.parametrize("what", SCENARIOS)
def test_a_job_is_as_its_newest_execution_ended(what):
    runs, state, red, *count = SCENARIOS[what]
    for order in permutations(runs):  # nothing depends on which run is told or listed first
        found, failed, waiting = standing(list(order), *count)
        assert (found, [job["name"] for job in failed]) == (state, red), waiting


def test_the_jobs_the_report_expects_are_those_ci_yml_has():
    """A full run's plan gives as many shards as there can be; the other matrices are in ci.yml."""
    full, found = prepush.full_plan("contract"), {}
    for job in jobs().values():
        axes = {}
        for axis, values in ((job.get("strategy") or {}).get("matrix") or {}).items():
            kind = re.search(r"fromJSON\(needs\.plan\.outputs\.selection\)\.(\w+)_shards", str(values))
            axes[axis] = ci_shards.plan_shards(full, kind[1]) if kind else values
            assert isinstance(axes[axis], list), "a matrix made in a way that is not known here"
        found[job["name"]] = []
        for values in product(*axes.values()) if axes else ():
            name = job["name"]
            for axis, value in zip(axes, values, strict=True):
                name = name.replace("${{ matrix.%s }}" % axis, str(value))
            found[job["name"]].append(name)
    assert delivery.JOBS == found and delivery.DERIVED.keys() < delivery.JOBS.keys()
    names = [name for job, lanes in found.items() for name in lanes or [job]]
    assert len(names) == len(set(names)) == 55 and not any("${{" in name for name in names)


def test_green_needs_a_pass_of_every_job_ci_yml_has(published):
    """The plan that runs everything, and a push that leaves the deep jobs out after it."""
    graph = jobs()
    left_out = Main.as_listed({graph[key]["name"]: end for key, end in trace(
        graph, "push", json.dumps({**json.loads(published("push")), "jobs": dict.fromkeys(
            ci_shards.deep_jobs(prepush.full_plan("contract")), False)}), gate=delivery.blockers).items()}, 40)
    whole = Main.as_listed(dict.fromkeys(delivery.JOBS, "success"), 20)

    def found(*runs):
        state, red, waiting = standing(list(runs), expected=delivery.JOBS)
        assert not red
        return state, waiting

    assert found(ci_run(*whole, at=20)) == found(ci_run(*whole, at=20), ci_run(*left_out, at=40)) == ("green", [])
    deep = {graph[key]["name"] for key in graph if plan_selector(str(graph[key].get("if")))}
    assert found(ci_run(*left_out, at=40)) == ("untested", sorted(deep)) and len(deep) > 20
    for row in whole:
        rest = [other for other in whole if other is not row]
        assert found(ci_run(*rest, at=20)) == ("unknown", [row["name"]])
        # A later push that ran the job itself answers it, and one that left it out does not.
        early = row["name"] in {done["name"] for done in left_out if done["conclusion"] == "success"} - (delivery.DERIVED.keys() - {
            "Select affected tests"})
        assert found(ci_run(*rest, at=20), ci_run(*left_out, at=40))[0] == ("green" if early else "unknown"), row["name"]
        # Listed and without a result, it is untested. A summary stands for the jobs it reads.
        skipped = ci_run(*rest, {**row, "conclusion": "skipped"}, at=20)
        assert found(skipped)[0] == ("green" if row["name"] in delivery.DERIVED else "untested")
    assert found(ci_run(at=20)) == ("unknown", sorted(row["name"] for row in whole))


# ── the same, through GitHub's lists and to the issue ────────────────────


class Main:
    """main, its commits' runs as GitHub lists them, and the issue."""

    def __init__(self, path, published):
        self.path, self.published, self.issue = path, published, None
        self.head, self.runs, self.asked, self.broken = SHA, {}, [], None
        self.pushes = iter(())  # main's next commits, one after each time it is read
        self.notes = {}  # what GitHub wrote on a job, by its id
        self.script = Path(delivery.__file__).read_text(encoding="utf-8")  # as it is on a commit main moved to

    def github(self, cmd, input=None, timeout=0, cwd=None):
        path = cmd[-1].removeprefix("repos/{owner}/{repo}/")
        self.asked.append((cmd[3], path))
        if self.broken and self.broken in path:
            raise delivery.subprocess.CalledProcessError(1, "gh")
        if cmd[3] != "GET":
            assert (cmd[3], path) == (("PATCH", "issues/1") if self.issue else ("POST", "issues"))
            self.issue = {"number": 1, "title": delivery.ISSUE, "user": {"login": delivery.BOT}, "state": "open",
                          **(self.issue or {}), **json.loads(input)}
            return "{}"
        if path == "git/ref/heads/main":
            said, self.head = self.head, next(self.pushes, self.head)
            return json.dumps({"object": {"sha": said}})
        if path.startswith("contents/"):
            return json.dumps({"content": base64.encodebytes(self.script.encode()).decode()})
        if path.startswith("issues?"):
            return json.dumps([self.issue] if self.issue else [])
        if path.startswith("check-runs/"):
            return json.dumps([{"annotation_level": "failure", "path": ".github", "title": "", "message": line}
                               for line in self.notes.get(int(path.split("/")[1]), CANCELLED)])
        page = int(path.rpartition("=")[2])
        if path.startswith("actions/workflows/ci.yml/runs?head_sha="):
            key, rows = "workflow_runs", [run["listed"] for run in self.runs.values() if run["listed"]["head_sha"] in path]
        else:
            key, rows = "jobs", self.runs[int(path.split("/")[2])]["jobs"]
            assert "?filter=all&" in path  # every attempt, not the newest alone
        return json.dumps({"total_count": len(rows), key: rows[(page - 1) * 100:page * 100]})

    def ran(self, event, at, *failed, number=1, attempt=1, left_out=False, sha=SHA, keeps=False):
        """A run of ci.yml as its own graph and plan give it, each job started
        at minute *at*. *keeps*: the attempt ran only what had failed."""
        graph, selection = jobs(), self.published(event, attempt=str(attempt))
        if left_out:
            plan = json.loads(selection)
            selection = json.dumps({**plan, "jobs": dict.fromkeys(plan["jobs"], False)})
        results = trace(graph, event, selection, gate=delivery.blockers, ends=dict.fromkeys(failed, "failure"))
        before = {row["name"]: row for row in self.runs[number]["jobs"]} if keeps else {}
        rows = self.as_listed({graph[key]["name"]: end for key, end in results.items()}, at, attempt)
        rows = [{**before[row["name"]], "run_attempt": attempt}
                if before.get(row["name"], {}).get("conclusion") == "success" else row for row in rows]
        own = {"full_name": "KazmaAI/kazma"}
        run = self.runs.setdefault(number, {"jobs": []})
        run["jobs"] += [{**row, "id": number * 1000 + len(run["jobs"]) + n} for n, row in enumerate(rows)]
        run["listed"] = dict(id=number, event=event, head_sha=sha, path=delivery.WORKFLOW, status="completed", name="CI",
                             conclusion="failure" if "failure" in results.values() else "success", run_attempt=attempt,
                             html_url=f"https://x.test/run/{number}", run_started_at=rows[0]["started_at"],
                             head_branch="gh-readonly-queue/main/pr-1" if event == "merge_group" else "main",
                             repository=own, head_repository=own)
        return {"id": number, "head_sha": sha, "run_attempt": attempt}

    @staticmethod
    def as_listed(results, at, attempt=1):
        """The rows GitHub lists: a matrix that ran as each of its jobs, of which the first ends as the whole does."""
        return [ended(name, end if not n or end == "cancelled" else "success", at, at + 9, attempt, steps=[
                    {"name": GATE if job in delivery.DERIVED else "Run", "conclusion": end if not n else "success"}])
                for job, end in results.items()
                for n, name in enumerate(delivery.JOBS[job] if end != "skipped" and delivery.JOBS[job] else [job])]

    def told(self, run):
        """red-main.yml is started because *run* ended. The issue's state after it."""
        self.path.write_text(json.dumps({"workflow_run": run}), encoding="utf-8")
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("GITHUB_EVENT_PATH", str(self.path))
            patch.setenv("GITHUB_REPOSITORY", "KazmaAI/kazma")
            patch.setenv("GITHUB_SHA", self.head)  # red-main.yml checks out main as it is when the run ends
            patch.setenv("GITHUB_STEP_SUMMARY", str(self.path.with_name("told.md")))
            patch.setattr(delivery, "api", ASK)
            patch.setattr(delivery.subprocess, "check_output", self.github)
            patch.setattr(sys, "argv", ["ci_delivery.py", "report"])
            self.code = delivery.main()
        return self.issue and self.issue["state"]

    def named(self):
        return [line[3:].split("](")[0] for line in self.issue["body"].splitlines() if line.startswith("- [")]


@pytest.fixture
def on_main(tmp_path, published):
    return Main(tmp_path / "finished.json", published)


POSTGRES = delivery.JOBS[LANES][0]


def test_queue_green_then_nightly_red_then_a_push_that_repeats_nothing(on_main):
    on_main.ran("merge_group", 0, number=9)
    assert on_main.told(on_main.ran("schedule", 10, "postgres")) == "open"
    assert on_main.named() == [POSTGRES] and f"https://x.test/{POSTGRES}/10" in on_main.issue["body"]
    push = on_main.ran("push", 30, number=2, left_out=True)
    assert on_main.told(push) == "open" and on_main.named() == [POSTGRES]
    assert on_main.told(on_main.ran("push", 40, number=2, attempt=2)) == "closed"


def test_a_fix_that_came_through_the_queue_closes_it(on_main):
    fixed = "b" * 40
    on_main.told(on_main.ran("schedule", 10, "postgres"))
    on_main.ran("merge_group", 21, number=9, sha=fixed)
    on_main.head = fixed
    assert on_main.told(on_main.ran("push", 40, number=2, left_out=True, sha=fixed)) == "closed"
    assert on_main.told(on_main.ran("schedule", 50, "postgres", number=3, sha=fixed)) == "open"


@pytest.mark.parametrize("change", [
    {"head_sha": "c" * 40}, {"event": "pull_request"}, {"path": ".github/workflows/other.yml"},
    {"repository": {"full_name": "someone/kazma"}}, {"head_repository": {"full_name": "someone/kazma"}},
    {"status": "in_progress"}, {"event": "push", "head_branch": "claude/fix"},
    {"event": "pull_request", "head_branch": "main"}, {"event": "workflow_dispatch", "head_branch": "main"}])
def test_a_run_that_is_not_the_queues_own_run_of_this_commit_does_not_count(on_main, change):
    on_main.told(on_main.ran("schedule", 10, "postgres"))
    on_main.ran("merge_group", 30, number=9)
    on_main.runs[9]["listed"] |= change
    if change == {"status": "in_progress"}:
        for row in on_main.runs[9]["jobs"]:
            row["conclusion"] = None
    push = on_main.ran("push", 45, number=2, left_out=True)
    assert on_main.told(push) == "open" and on_main.named() == [POSTGRES]
    del on_main.runs[9]
    on_main.ran("merge_group", 30, number=9)  # control: the same run, as it should be
    assert on_main.told(push) == "closed"


def test_an_ordinary_push_and_a_rerun_of_the_failed_jobs_close_it(on_main):
    assert on_main.told(on_main.ran("push", 10)) is None  # nothing to close, and none is made
    red = on_main.ran("push", 20, "tests", "security", number=2)
    assert on_main.told(red) == "open" and on_main.named() == [SCAN, "Tests, shard 1"]
    writes = [call for call in on_main.asked if call[0] != "GET"]
    assert on_main.told(red) == "open" and [call for call in on_main.asked if call[0] != "GET"] == writes  # told twice
    again = on_main.ran("push", 40, number=2, attempt=2, keeps=True)
    assert on_main.told(again) == "closed"
    assert on_main.told(red) == "closed"  # the first notification, late


def test_a_failure_of_an_older_commit_gives_way_when_the_new_one_has_a_finished_run(on_main):
    old = on_main.ran("schedule", 10, "postgres")
    on_main.told(old)
    on_main.head = new = "b" * 40
    # Nothing has run there yet: the issue says so, and what the older commit left.
    assert on_main.told(old) == "open"
    assert "not fully tested yet" in on_main.issue["body"] and new in on_main.issue["body"] and on_main.named() == [POSTGRES]
    push = on_main.ran("push", 30, number=2, sha=new)
    on_main.runs[2]["listed"]["status"] = "in_progress"
    assert on_main.told(old) == "open" and on_main.named() == [POSTGRES]
    on_main.runs[2]["listed"]["status"] = "completed"
    assert on_main.told(push) == "closed" and SHA not in on_main.issue["body"]
    # A closed one is not opened by an older commit, nor by a new one that is not tested.
    assert on_main.told(old) == "closed"
    on_main.head = "c" * 40
    assert on_main.told(old) == "closed"


def reads_and_writes(on_main):
    """How often main's commit was read, and what was written, since the last look."""
    asked, on_main.asked = on_main.asked, []
    return asked.count(("GET", "git/ref/heads/main")), [method for method, _ in asked if method != "GET"]


@pytest.mark.parametrize("ran_there,state,said", [
    (None, "open", "not fully tested yet"), (("postgres",), "open", "did not pass there"), ((), "closed", "passed there")])
def test_main_that_moves_while_the_answer_is_worked_out_gets_the_answer_of_its_new_commit(on_main, ran_there, state, said):
    new = "b" * 40
    on_main.told(on_main.ran("schedule", 10, "postgres"))
    green = on_main.ran("push", 40, number=2)
    if ran_there is not None:
        on_main.ran("push", 50, *ran_there, number=3, sha=new)
    reads_and_writes(on_main)
    on_main.pushes = iter([new])
    assert on_main.told(green) == state and on_main.code == 0
    assert reads_and_writes(on_main) == (4, ["PATCH"])  # one write, and it is not about the commit before
    assert on_main.issue["body"].startswith(f"`{new}` is the head of main") and said in on_main.issue["body"]
    assert SHA not in on_main.issue["body"]


def test_a_failure_main_has_left_behind_opens_no_issue(on_main):
    red = on_main.ran("schedule", 10, "postgres")
    on_main.pushes = iter(["b" * 40])
    assert on_main.told(red) is None and on_main.code == 0
    assert reads_and_writes(on_main) == (2 + 1, [])
    on_main.head = SHA  # control: main stayed
    assert on_main.told(red) == "open" and reads_and_writes(on_main) == (2, ["POST"])


def test_nothing_is_written_while_main_keeps_moving(on_main):
    on_main.told(on_main.ran("schedule", 10, "postgres"))
    before, green = dict(on_main.issue), on_main.ran("push", 40, number=2)
    reads_and_writes(on_main)
    on_main.pushes = (f"{n:040x}" for n in range(1, 1000))
    assert on_main.told(green) == "open" and on_main.issue == before and on_main.code == 2
    assert reads_and_writes(on_main) == (6, [])  # it gives up
    assert "main moved" in on_main.path.with_name("told.md").read_text(encoding="utf-8")
    on_main.pushes, on_main.head = iter(()), SHA  # control: main stands still
    assert on_main.told(green) == "closed" and on_main.code == 0 and reads_and_writes(on_main) == (2, ["PATCH"])
    assert on_main.told(green) == "closed" and reads_and_writes(on_main) == (1, [])  # nothing to write, nothing to check


def test_a_job_with_no_result_keeps_an_open_issue_open_and_opens_no_closed_one(on_main):
    push = on_main.ran("push", 30, number=2, left_out=True)
    assert on_main.told(push) is None
    on_main.issue = {"number": 1, "title": delivery.ISSUE, "user": {"login": delivery.BOT}, "state": "open", "body": None}
    assert on_main.told(push) == "open"
    assert "Not tested yet on this commit: " in on_main.issue["body"] and "Postgres, " in on_main.issue["body"]


@pytest.mark.parametrize("during", ["compile-check", "plan", "tests"])
def test_a_run_cancelled_by_hand_opens_no_issue(on_main, during):
    """Whenever a person stops it: also before the plan, when the summaries fail over jobs that were never started."""
    push = on_main.ran("push", 10, number=2)
    graph = jobs()
    results = trace(graph, "schedule", on_main.published("schedule"), gate=delivery.blockers, cancelled_during=during)
    assert "cancelled" in results.values() and {results[name] for name in SUMMARIES} == {"failure"}
    on_main.ran("schedule", 50, number=3)
    rows = [{**row, "id": 3000 + n} for n, row in enumerate(
        on_main.as_listed({graph[key]["name"]: end for key, end in results.items()}, 50))]
    on_main.runs[3]["jobs"] = rows
    assert on_main.told(push) is None and on_main.code == 0
    # Control: a step had failed before the run was stopped.
    row = next(row for row in rows if row["conclusion"] == "cancelled")
    row["steps"] = stepped("failure", "cancelled")
    assert on_main.told(push) == "open" and on_main.named() == [row["name"]]


def did_not_start(on_main, at=50, number=3, names=("Compile Check", "Lint (Ruff)", SCAN, "Tests")):
    """The push run ends as `startup_failure`: a few jobs, queued for good, or none."""
    run = on_main.ran("push", at, number=number)
    rows = [row for row in on_main.runs[number]["jobs"] if row["name"] in names]
    on_main.runs[number]["jobs"] = [{**row, "conclusion": None, "completed_at": None, "steps": []} for row in rows]
    on_main.runs[number]["listed"]["conclusion"] = "startup_failure"
    return run


@pytest.mark.parametrize("queue", [False, True])
@pytest.mark.parametrize("names", [("Compile Check", "Lint (Ruff)", SCAN, "Tests"), ()])
def test_a_run_that_never_started_opens_the_issue(on_main, queue, names):
    if queue:
        on_main.ran("merge_group", 10, number=9)
    assert on_main.told(did_not_start(on_main, names=names)) == "open" and on_main.code == 0
    assert on_main.named() == list(names or ["CI"])
    assert on_main.issue["body"].count("(https://x.test/run/3): failed: the run never started") == len(names or ["CI"])
    assert on_main.told(on_main.ran("schedule", 90, number=4)) == "closed"


@pytest.mark.parametrize("lag", ["status", "conclusion", "job", "attempt"])
def test_a_list_that_does_not_show_the_end_of_the_run_yet_is_read_again(on_main, lag):
    on_main.told(on_main.ran("schedule", 10, "postgres"))
    on_main.ran("merge_group", 20, number=9)
    before, push = dict(on_main.issue), on_main.ran("push", 40, "security", number=2)
    whole = json.dumps(on_main.runs[2])
    listed, rows = on_main.runs[2]["listed"], on_main.runs[2]["jobs"]
    if lag == "status":
        listed |= {"status": "in_progress", "conclusion": None}
    elif lag == "conclusion":
        listed["conclusion"] = None
    elif lag == "job":
        next(row for row in rows if row["name"] == SCAN)["conclusion"] = None
    else:
        push["run_attempt"] = 2
    for _ in range(2):  # red-main.yml asks a second time, and then gives up
        assert on_main.told(push) == "open" and on_main.code == 2 and on_main.issue == before
    assert "do not show its end" in on_main.path.with_name("told.md").read_text(encoding="utf-8")
    on_main.runs[2], push["run_attempt"] = json.loads(whole), 1
    assert on_main.told(push) == "open" and on_main.code == 0 and on_main.named() == [SCAN]


def test_a_rerun_under_way_is_no_unfinished_list(on_main):
    """The first attempt ended and told us. That a second one has begun since is what the list may say."""
    first = on_main.ran("push", 10, "security", number=2)
    on_main.ran("push", 40, number=2, attempt=2)
    on_main.runs[2]["listed"] |= {"status": "in_progress", "conclusion": None}
    for row in on_main.runs[2]["jobs"]:
        if row["run_attempt"] == 2:
            row["conclusion"] = None
    assert on_main.told(first) == "open" and on_main.code == 0 and on_main.named() == [SCAN]


@pytest.mark.parametrize("other,state", [("success", "closed"), ("cancelled", "open")])
def test_a_summary_is_never_what_keeps_a_commit_untested(on_main, other, state):
    """A shard failed, passed when run again, and somebody cancelled that run: `Tests` was red both times over others."""
    def unit(number, at, first, second):
        run = on_main.ran("schedule", at, number=number)
        rows = {row["name"]: row for row in on_main.runs[number]["jobs"]}
        for name, end in (("Tests, shard 1", first), ("Tests, shard 2", second)):
            rows[name] |= {"conclusion": end, "steps": stepped("success", end)}
        rows["Tests"] |= {"conclusion": "failure", "steps": [{"name": GATE, "conclusion": "failure"}]}
        on_main.runs[number]["listed"]["conclusion"] = "failure"
        return run

    assert on_main.told(unit(3, 10, "failure", other)) == "open" and on_main.named() == ["Tests, shard 1"]
    assert on_main.told(unit(4, 30, "success", "cancelled")) == state and on_main.code == 0
    if state == "open":
        assert "Not tested yet on this commit: Tests, shard 2." in on_main.issue["body"]


@pytest.mark.parametrize("gone", ["every job", "three lanes", SCAN, "Tests", "the attempt"])
def test_a_green_run_whose_list_is_short_closes_nothing(on_main, gone):
    on_main.told(on_main.ran("schedule", 10, "postgres"))
    before, push = dict(on_main.issue), on_main.ran("push", 40, number=2)
    whole = on_main.runs[2]["jobs"]
    lost = {"every job": {row["name"] for row in whole}, "three lanes": set(delivery.JOBS[LANES][1:]), "the attempt": set()}.get(gone, {gone})
    on_main.runs[2]["jobs"] = [row for row in whole if row["name"] not in lost]
    if gone == "the attempt":  # the second one has ended, and the list still has the first
        push["run_attempt"] = on_main.runs[2]["listed"]["run_attempt"] = 2
    reads_and_writes(on_main)
    assert on_main.told(push) == "open" and on_main.issue == before and on_main.code == 2
    assert reads_and_writes(on_main)[1] == []
    said = on_main.path.with_name("told.md").read_text(encoding="utf-8")
    assert ("does not list all of its jobs" in said and all(name in said for name in lost)) if gone in (
        "three lanes", SCAN, "Tests") else "do not show its end" in said
    on_main.runs[2]["jobs"] = [{**row, "run_attempt": push["run_attempt"]} for row in whole]
    assert on_main.told(push) == "closed" and on_main.code == 0  # control: the same run, listed whole


def test_a_short_list_of_another_run_closes_nothing_either(on_main):
    """The run that has just ended is whole and left the deep jobs out; the queue's run, which tested them, is not."""
    on_main.told(on_main.ran("schedule", 10, "postgres"))
    on_main.ran("merge_group", 20, number=9)
    whole = on_main.runs[9]["jobs"]
    on_main.runs[9]["jobs"] = [row for row in whole if row["name"] != delivery.JOBS[LANES][3]]
    push = on_main.ran("push", 40, number=2, left_out=True)
    assert on_main.told(push) == "open" and on_main.code == 2
    on_main.runs[9]["jobs"] = whole
    assert on_main.told(push) == "closed" and on_main.code == 0


@pytest.mark.parametrize("script,state,code", [
    (None, "closed", 0), ("JOBS = {'A new job': []}\n", "open", 2), ("JOBS = make()\n", "open", 2),
    ("print('no list here')\n", "open", 2), ("def (:\n", "open", 2)])
def test_the_jobs_of_a_commit_main_moved_to_are_read_from_its_own_script(on_main, script, state, code):
    """And never run: it is another commit's code."""
    new = "b" * 40
    on_main.told(on_main.ran("schedule", 10, "postgres"))
    green = on_main.ran("push", 40, number=2)
    on_main.ran("push", 50, number=3, sha=new)
    on_main.script, on_main.pushes = script or on_main.script, iter([new])
    reads_and_writes(on_main)
    assert on_main.told(green) == state and on_main.code == code
    assert ("GET", f"contents/scripts/ci_delivery.py?ref={new}") in on_main.asked


def one_cancelled(on_main, at=50, number=3, steps=(None,)):
    """A nightly run in which only one Postgres job was cancelled, and the summary over it is red."""
    run = on_main.ran("schedule", at, number=number)
    rows = {row["name"]: row for row in on_main.runs[number]["jobs"]}
    rows[POSTGRES] |= {"conclusion": "cancelled", "steps": stepped("success", *steps) if steps else []}
    rows["Tests (Postgres backend)"] |= {"conclusion": "failure", "steps": [{"name": GATE, "conclusion": "failure"}]}
    return run, rows[POSTGRES]["id"]


def annotations_read(on_main):
    return [int(path.split("/")[1]) for _, path in on_main.asked if path.startswith("check-runs/")]


@pytest.mark.parametrize("steps", [("cancelled",), (None, None), ()], ids=["cancelled", "no end", "no steps"])
def test_a_job_that_ran_past_its_time_limit_is_red_and_the_issue_says_so(on_main, steps):
    """GitHub calls it `cancelled`, whatever it shows of its steps. Its annotation is what tells."""
    on_main.ran("push", 10, number=2)
    hung, job = one_cancelled(on_main, steps=steps)
    on_main.notes[job] = LIMIT
    assert on_main.told(hung) == "open" and on_main.named() == [POSTGRES]
    assert "ran past its time limit" in on_main.issue["body"] and annotations_read(on_main) == [job]
    # Cancelled by hand after that: the hang stands.
    stopped, later = one_cancelled(on_main, at=70, number=4)
    on_main.asked.clear()
    assert on_main.told(stopped) == "open" and on_main.named() == [POSTGRES]
    assert annotations_read(on_main) == [later, job]
    # Passed after that: nothing of it is asked again.
    on_main.asked.clear()
    assert on_main.told(on_main.ran("schedule", 90, number=5)) == "closed" and annotations_read(on_main) == []


def test_a_job_that_somebody_cancelled_says_nothing_and_is_asked_about_once(on_main):
    on_main.ran("push", 10, number=2)
    stopped, job = one_cancelled(on_main)
    assert on_main.told(stopped) is None and on_main.code == 0 and annotations_read(on_main) == [job]


@pytest.mark.parametrize("state", ["open", "closed"])
def test_nothing_is_written_when_it_cannot_be_read_why_a_job_was_cancelled(on_main, state):
    on_main.ran("push", 10, number=2)
    hung, job = one_cancelled(on_main)
    before = on_main.issue = {"number": 1, "title": delivery.ISSUE, "user": {"login": delivery.BOT}, "state": state, "body": None}
    on_main.broken = "check-runs/"
    assert on_main.told(hung) == state and on_main.issue == before and on_main.code == 2
    on_main.broken = None
    on_main.notes[job] = ["a line of the job"] * 100  # a full page may not be all of them
    assert on_main.told(hung) == state and on_main.issue == before and on_main.code == 2
    assert {method for method, _ in on_main.asked} == {"GET"}
    on_main.notes[job] = LIMIT  # control
    assert on_main.told(hung) == "open" and on_main.code == 0 and on_main.named() == [POSTGRES]


def test_a_summary_over_a_job_the_plan_wanted_and_that_never_started_still_counts(on_main):
    """A skip nobody ordered is a failure of its own, unless the run was cancelled above it."""
    on_main.ran("push", 10, number=2)
    red = on_main.ran("schedule", 50, number=3)
    for row in on_main.runs[3]["jobs"]:
        if row["name"].startswith("Postgres, "):
            row["conclusion"] = "skipped"
        if row["name"] == "Tests (Postgres backend)":
            row |= {"conclusion": "failure", "steps": [{"name": GATE, "conclusion": "failure"}]}
    assert on_main.told(red) == "open" and on_main.named() == ["Tests (Postgres backend)"]


def test_one_passed_shard_of_a_run_under_way_does_not_close_the_issue(on_main):
    push = on_main.ran("push", 10, number=2, left_out=True)
    on_main.issue = {"number": 1, "title": delivery.ISSUE, "user": {"login": delivery.BOT}, "state": "open", "body": None}
    nightly = on_main.ran("schedule", 20, number=3)
    late = [row for row in on_main.runs[3]["jobs"] if row["name"] in {
        name for names in delivery.JOBS.values() for name in names[1:]}]
    assert len(late) == 12 + 8 + 4 - 3
    for row in late:
        row["conclusion"] = None
    on_main.runs[3]["listed"]["status"] = "in_progress"
    assert on_main.told(push) == "open" and "Tests, shard 2" in on_main.issue["body"]
    for row in late:  # control: the same run, finished
        row["conclusion"] = "success"
    on_main.runs[3]["listed"]["status"] = "completed"
    assert on_main.told(nightly) == "closed"


def test_nothing_a_person_writes_changes_the_answer_and_their_notes_stay(on_main):
    red = on_main.ran("schedule", 10, "postgres", "security")
    on_main.told(red)
    written = on_main.issue["body"]
    note = "\nLooking at it.\r\n- [Tests](x): failure\n<!-- CI state --> ZZZZ"
    for edit in (written.replace("- [Postgres", "- ZZZZ [Postgres"), written.replace("- [Security Scan]", "fixed"),
                 "\n".join(written.splitlines()[:3] + [delivery.NOTES])):
        on_main.issue["body"] = edit + note
        assert on_main.told(red) == "open"
        assert on_main.issue["body"].replace("\r\n", "\n") == written + note.replace("\r\n", "\n")
    # Without the line, whose words they are is not known: all of them stay.
    on_main.issue["body"] = "I took everything out."
    on_main.told(red)
    assert on_main.issue["body"] == written + "\nI took everything out."
    on_main.issue["state"] = "closed"
    assert on_main.told(red) == "open"  # closed by hand, and still red
    assert on_main.told(on_main.ran("push", 40, number=2)) == "closed"
    assert on_main.issue["body"].endswith("\nI took everything out.")
    on_main.issue["state"] = "open"
    assert on_main.told(red) == "closed"  # opened by hand, and still green


def test_the_text_of_the_version_before_is_not_taken_for_a_note(on_main):
    on_main.issue = {"number": 1, "title": delivery.ISSUE, "user": {"login": delivery.BOT}, "state": "closed",
                     "body": "<!-- CI completed 2026-12-22T23:18:02Z -->\n[CI run](x) for `bc25eafc7` passed.\n\n- Tests"}
    assert on_main.told(on_main.ran("schedule", 10, "postgres")) == "open"
    assert on_main.issue["body"].endswith(delivery.NOTES) and "bc25eafc7" not in on_main.issue["body"]


@pytest.mark.parametrize("broken", ["git/ref", "issues?", "actions/workflows", "/jobs?", "issues/1"])
def test_an_answer_that_cannot_be_read_changes_nothing_and_says_why(on_main, broken):
    on_main.told(on_main.ran("schedule", 10, "postgres"))
    before, green = dict(on_main.issue), on_main.ran("push", 40, number=2)
    on_main.broken = broken
    assert on_main.told(green) == "open" and on_main.issue == before and on_main.code == 2
    said = on_main.path.with_name("told.md").read_text(encoding="utf-8")
    assert "was not changed" in said and "CalledProcessError" in said
    on_main.broken = None  # control
    assert on_main.told(green) == "closed" and on_main.code == 0


def test_a_list_that_is_not_whole_changes_nothing(on_main):
    on_main.told(on_main.ran("schedule", 10, "postgres"))
    green = on_main.ran("push", 40, number=2)
    twice = on_main.runs[2]["jobs"][0]
    on_main.runs[2]["jobs"].append(twice)  # the same row on two pages
    assert on_main.told(green) == "open" and on_main.code == 2
    on_main.runs[2]["jobs"].pop()
    assert on_main.told({**green, "id": 3}) == "open" and on_main.code == 2  # the run just finished is missing
    assert on_main.told(green) == "closed"


def test_what_one_report_asks_of_github(on_main):
    """Three attempts of one run are more than a page of jobs: they are read whole."""
    on_main.ran("merge_group", 0, number=9)
    on_main.ran("schedule", 10, number=3)
    for attempt in (1, 2, 3):
        push = on_main.ran("push", 20 + attempt, "postgres", number=2, attempt=attempt)
    assert len(on_main.runs[2]["jobs"]) > 100
    assert on_main.told(push) == "open" and f"{POSTGRES}/23" in on_main.issue["body"]
    # The last question before the write is whether main is still at this commit.
    assert [method for method, _ in on_main.asked] == ["GET"] * 8 + ["POST"]
    assert on_main.asked[-2] == ("GET", "git/ref/heads/main")
