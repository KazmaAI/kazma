"""The sub-minute checks run first. Only their complete success starts the deep jobs."""
from __future__ import annotations

import json
import sys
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
    monkeypatch.setattr(delivery, "api", lambda path: {
        "actions/runs/7/attempts/1": previous,
        "actions/runs/7/attempts/1/jobs?per_page=100&page=1": listing(*ended)}[path])
    assert delivery.failed_heads(delivery.with_attempts(runs)) == []  # only summaries were red
    previous["conclusion"] = "failure"
    assert delivery.failed_heads(delivery.with_attempts(runs)) == ["c"]


def listing(*ended, **more):
    return {"total_count": len(ended), "jobs": [{"id": n, "name": name, "conclusion": conclusion, **more}
                                                for n, (name, conclusion) in enumerate(ended, 1)]}


def test_pushing_before_a_red_run_ends_does_not_reset_the_repair_count(monkeypatch):
    """17 of 43 cancelled runs in the audit's sample already had a failed job."""
    runs = [dict(id=n, head_sha=sha, conclusion="cancelled", run_attempt=1) for n, sha in ((3, "c"), (2, "b"), (1, "a"))]
    red = listing(("Compile Check", "success"), ("Tests, shard 11", "failure"), ("Tests, shard 2", "cancelled"),
                  ("Tests", "failure"))
    monkeypatch.setattr(delivery, "api", lambda path: red)
    evidence = delivery.with_attempts(runs)
    assert [run["red"] for run in evidence] == [["Tests, shard 11"]] * 3
    assert delivery.failed_heads(evidence) == ["c", "b", "a"]
    assert delivery.decision(evidence, ["Tests, shard 11"]) == "independent diagnosis required"
    # Control: cancelled before anything failed, a run says nothing about its commit.
    monkeypatch.setattr(delivery, "api", lambda path: listing(("Lint (Ruff)", "success"), ("Tests", "failure")))
    assert delivery.failed_heads(delivery.with_attempts(runs)) == []
    monkeypatch.setattr(delivery, "api", lambda path: {**red, "total_count": 5})
    with pytest.raises(ValueError, match="incomplete"):
        delivery.with_attempts(runs)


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


def advice(monkeypatch, capsys, *ended, run="failure", steps=None):
    """What ``review`` says of a run whose jobs ended so: (name, conclusion, GitHub's lines)."""
    start, end = "2026-01-01T00:00:00Z", "2026-01-01T00:01:00Z"
    rows = [dict(id=n, name=name, conclusion=conclusion, started_at=start, completed_at=end, html_url="url",
                 steps=[{"name": "Run tests", "conclusion": end} for end in (steps or {}).get(name, ())])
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
        monkeypatch.setattr(delivery, "api", lambda path, rows=rows: rows)
        assert delivery.failed_heads(delivery.with_attempts(runs)) == (["a"] if red else []), ends


GATE = "Every shard passed, or the plan needs none (GATE)"


@pytest.mark.parametrize("end,step,passed_on", [
    ("failure", (GATE, "failure"), True), ("failure", None, True),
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


def recoveries_zip(body):
    from io import BytesIO
    from zipfile import ZipFile
    packed = BytesIO()
    with ZipFile(packed, "w") as archive:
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
    assert upload["with"]["path"] == "${{ runner.temp }}/test-recoveries.json"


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
                 "actions/runs/123/jobs?per_page=100&page=2",  "actions/runs/123/attempts/1",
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


class Main:
    """The commit at the head of main, its runs and its issue."""

    def __init__(self, path, published):
        self.path, self.published, self.issue, self.runs = path, published, None, {}
        self.queue = answers()  # what GitHub says of the queue's runs of this commit

    def github(self, cmd, input=None, timeout=0, cwd=None):
        path = cmd[-1].removeprefix("repos/{owner}/{repo}/")
        if cmd[3] != "GET":
            assert (cmd[3], path) == (("PATCH", "issues/1") if self.issue else ("POST", "issues"))
            self.issue = {"number": 1, "title": delivery.ISSUE, "user": {"login": delivery.BOT}, "state": "open",
                          "updated_at": "2026-12-24T09:59:00Z", "html_url": "issue", **(self.issue or {}),
                          **json.loads(input)}
            return "{}"
        if path == "git/ref/heads/main":
            return json.dumps({"object": {"sha": SHA}})
        if path.startswith("issues?"):
            return json.dumps([self.issue] if self.issue else [])
        if path.startswith("actions/workflows/"):
            assert path == f"actions/workflows/ci.yml/runs?head_sha={SHA}&event=merge_group&per_page=100"
            return json.dumps(self.queue(path))
        rows = self.runs[path.split("/jobs")[0]]
        if rows is None:
            raise delivery.subprocess.CalledProcessError(1, "gh")
        return json.dumps({"total_count": len(rows), "jobs": rows})

    def ran(self, event, at, *failed, number=1, attempt="1", queue=False, keeps=()):
        """The jobs of one run of ci.yml as its own graph and plan give them:
        started at minute *at*, ended ten minutes later. *keeps* is an earlier
        attempt whose jobs that passed were not run again."""
        with pytest.MonkeyPatch.context() as patch:
            if queue:
                patch.setattr(delivery, "queue_evidence", lambda *_: ({"id": 9, "attempt": 1}, ""))
            selection = self.published(event, attempt=attempt)
        graph = jobs()
        ended = trace(graph, event, selection, gate=delivery.blockers, ends=dict.fromkeys(failed, "failure"))
        kept = {row["name"]: row for row in keeps if row["conclusion"] == "success"}
        rows = [kept.get(graph[key]["name"]) or dict(
                    id=n, name=graph[key]["name"], conclusion=conclusion,
                    started_at=f"2026-12-24T01:{at:02}:00Z", completed_at=f"2026-12-24T01:{at + 10:02}:00Z")
                for n, (key, conclusion) in enumerate(ended.items(), 1)]
        self.runs[f"actions/runs/{number}/attempts/{attempt}"] = rows
        green = all(row["conclusion"] in ("success", "skipped") for row in rows)
        return dict(id=number, event=event, run_attempt=int(attempt), head_sha=SHA, html_url=f"https://x.test/{number}",
                    conclusion="success" if green else "failure", updated_at="2026-12-24T09:00:00Z")

    def told(self, run):
        """The notification of *run* arrives. The issue's state after it."""
        self.path.write_text(json.dumps({"workflow_run": run}), encoding="utf-8")
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("GITHUB_EVENT_PATH", str(self.path))
            patch.setenv("GITHUB_REPOSITORY", "KazmaAI/kazma")
            patch.setattr(delivery, "api", ASK)
            patch.setattr(delivery.subprocess, "check_output", self.github)
            assert delivery.report() == 0
        return self.issue and self.issue["state"]


    def queued(self, at, *failed, **changes):
        """The merge queue ran everything on this commit, run 9, and GitHub lists it so."""
        run = self.ran("merge_group", at, *failed, number=9)
        self.queue = answers(queue_run(id=9, conclusion=run["conclusion"]) | changes)


@pytest.fixture
def on_main(tmp_path, published):
    return Main(tmp_path / "finished.json", published)


def test_a_push_that_repeats_no_deep_job_does_not_close_the_issue(on_main):
    """Queue green, nightly red, the push reusing the queue's result, a full rerun green."""
    on_main.queued(0)
    assert on_main.told(on_main.ran("schedule", 10, "postgres")) == "open"
    said = on_main.issue["body"]
    reused = on_main.ran("push", 30, number=2, queue=True)
    assert reused["conclusion"] == "success"  # what closed it: a green, newer notification
    assert on_main.told(reused) == "open" and on_main.issue["body"] == said
    assert on_main.told(on_main.ran("push", 40, number=2, attempt="2")) == "closed"
    assert "Postgres" in on_main.issue["body"] and "https://x.test/2" in on_main.issue["body"]


def test_a_fix_that_came_through_the_queue_closes_it(on_main):
    """The push repeats no deep job, and the queue ran them all on this very commit after the failure."""
    assert on_main.told(on_main.ran("schedule", 10, "postgres")) == "open"
    on_main.queued(21)
    push = on_main.ran("push", 40, number=2, queue=True)
    assert on_main.told(push) == "closed"
    assert "actions/runs/9)" in on_main.issue["body"].splitlines()[1]  # the run that shows it is the one named
    # A failure after the queue's tests is newer than they are, however often the push is told.
    assert on_main.told(on_main.ran("schedule", 45, "postgres", number=3)) == "open"
    assert on_main.told(push) == "open"


@pytest.mark.parametrize("change", [
    {"head_sha": "b" * 40}, {"repository": {"full_name": "someone/kazma"}}, {"event": "pull_request"},
    {"head_repository": {"full_name": "someone/kazma"}}, {"path": ".github/workflows/other.yml"},
    {"conclusion": "failure"}, {"status": "in_progress", "conclusion": None}])
def test_only_the_queues_own_run_of_this_commit_counts(on_main, change):
    on_main.told(on_main.ran("schedule", 10, "postgres"))
    on_main.queued(30, **change)
    push = on_main.ran("push", 45, number=2, queue=True)
    assert on_main.told(push) == "open"
    on_main.queued(30)
    good = on_main.queue
    for doubt in (answers(), answers(queue_run(id=9), queue_run(id=10)), _raises(OSError("no gh")), lambda path: {}):
        on_main.queue = doubt
        assert on_main.told(push) == "open"
    on_main.queue = good  # control: the same run, as it should be
    assert on_main.told(push) == "closed"


def test_a_queue_run_whose_jobs_cannot_be_read_or_were_not_all_run_leaves_it_open(on_main):
    on_main.told(on_main.ran("schedule", 10, "postgres"))
    on_main.queued(30)
    push = on_main.ran("push", 45, number=2, queue=True)
    rows = on_main.runs["actions/runs/9/attempts/1"]
    on_main.runs["actions/runs/9/attempts/1"] = [{**rows[0], "conclusion": "skipped"}, *rows[1:]]
    assert on_main.told(push) == "open"
    on_main.runs["actions/runs/9/attempts/1"] = None
    assert on_main.told(push) == "open"


def test_even_a_failure_outside_the_deep_jobs_waits_for_a_run_that_ran_them(on_main):
    on_main.queued(0)
    on_main.told(on_main.ran("push", 10, "security", queue=True))
    assert on_main.told(on_main.ran("push", 30, number=2, queue=True)) == "open"
    assert on_main.told(on_main.ran("schedule", 45, number=3)) == "closed"


def test_an_ordinary_full_push_run_that_passes_closes_it_whatever_its_jobs_are_called(on_main):
    assert on_main.told(on_main.ran("push", 10)) is None  # nothing to close, and none is made
    red = on_main.ran("push", 10, "tests", number=2)
    assert on_main.told(red) == "open"
    green = on_main.ran("push", 30, number=3)
    for row in on_main.runs["actions/runs/3/attempts/1"]:
        row["name"] = row["name"].replace("Tests, shard", "Tests, part")  # the shards were renumbered
    assert on_main.told(green) == "closed"
    # The failure's own notification, delivered again; one of another job, never
    # told, that also ended before the green run began; and then a new failure.
    assert on_main.told(red) == "closed"
    assert on_main.told(on_main.ran("schedule", 10, "postgres", number=5)) == "closed"
    assert on_main.told(on_main.ran("schedule", 45, "tests", number=4)) == "open"


@pytest.mark.parametrize("started,state", [(5, "open"), (20, "open"), (21, "closed")])
def test_when_its_tests_ran_decides_and_not_when_the_notification_came(on_main, started, state):
    # The nightly's jobs ended at minute 20. A run whose tests began before that shows nothing newer.
    on_main.told(on_main.ran("schedule", 10, "postgres"))
    assert on_main.told({**on_main.ran("push", started, number=2), "updated_at": "2026-12-24T23:00:00Z"}) == state


def test_a_rerun_of_only_the_failed_jobs_closes_it_and_no_other_failure(on_main):
    red = on_main.ran("schedule", 10, "postgres")
    first = on_main.runs["actions/runs/1/attempts/1"]
    assert on_main.told(red) == "open"
    again = on_main.ran("schedule", 40, attempt="2", keeps=first)
    assert {row["started_at"][14:16] for row in on_main.runs["actions/runs/1/attempts/2"]} == {"10", "40"}
    assert on_main.told(again) == "closed"
    assert on_main.told(red) == "closed"  # told twice
    # Another run failed in a job that the rerun took over from before that failure.
    on_main.issue = None
    on_main.told(red)
    on_main.told(on_main.ran("push", 15, "pgvector", number=2))
    assert on_main.told(again) == "open"


def test_a_later_failure_of_an_early_job_keeps_the_deep_failure_in_the_issue(on_main):
    on_main.told(on_main.ran("schedule", 10, "postgres"))
    assert on_main.told(on_main.ran("push", 30, "security", number=2, queue=True)) == "open"
    names = [name for _, _, name in delivery._ROW.findall(on_main.issue["body"])]
    assert "Security Scan" in names and any(name.startswith("Postgres") for name in names)
    # A full run that passed Postgres and failed elsewhere: only what has not passed since is listed.
    on_main.told(on_main.ran("push", 45, "tests", number=3))
    names = [name for _, _, name in delivery._ROW.findall(on_main.issue["body"])]
    assert "Tests" in names and "Security Scan" not in names and not any(n.startswith("Postgres") for n in names)


def test_an_issue_without_times_waits_for_a_run_that_started_after_it_was_written(on_main):
    on_main.told(on_main.ran("schedule", 10, "postgres"))
    on_main.issue |= {"body": "- Postgres, armed", "updated_at": "2026-12-24T01:35:00Z"}
    assert on_main.told(on_main.ran("push", 30, number=2)) == "open"
    assert on_main.told(on_main.ran("push", 40, number=3)) == "closed"


def test_jobs_that_cannot_be_read_never_close_it_and_never_hide_a_failure(on_main):
    red, green = on_main.ran("schedule", 10, "postgres"), on_main.ran("push", 40, number=2)
    on_main.runs = dict.fromkeys(on_main.runs)
    assert on_main.told(red) == "open" and "No failed job reported" in on_main.issue["body"]
    with pytest.raises(delivery.subprocess.CalledProcessError):
        on_main.told(green)
    for rows in ([], [{"id": 1, "name": "Tests", "conclusion": "neutral", "started_at": "2026-12-25T00:00:00Z"}]):
        on_main.runs["actions/runs/2/attempts/1"] = rows
        assert on_main.told(green) == "open"
