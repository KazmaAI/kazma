"""A plan step stays provable, and a decline stays known, past the 200 tool
results a turn's state keeps (``graph_tool_worker``, ``task_check.keep_proofs``).

The call that did a step left the window, its claim was refused as "not found",
and the model was told to go on with that step: the finished action was asked
for again, or the task stopped "no_progress" with its work done.
"""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_core.agent import graph_tool_worker, task_check, task_runtime_config
from kazma_core.agent.task_ledger import MAX_STEPS, LedgerStep, TaskLedger

_DENIED = "Tool 'email_send' denied by user. Operation not executed."


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("KAZMA_COMMITMENT_ENABLED", "0")
    monkeypatch.setattr(task_runtime_config, "task_runtime_enabled", lambda: True)
    monkeypatch.setattr(task_check, "_steers_that_came", AsyncMock(return_value=[]))
    monkeypatch.setattr(task_check, "_save_ledger", AsyncMock(return_value=True))


def _turn(**results: dict[str, Any]) -> dict[str, Any]:
    return {"thread_id": "t", "created_at": "one", "turn_uid": "one", "iteration": 1,
            "messages": [{"role": "user", "content": "do the plan"}], "tool_results": results}


async def _round(state: dict[str, Any], calls: list[tuple[str, str]], keep_messages: int = 300) -> dict[str, Any]:
    """One tool round, and the state the next one starts from."""
    pending = [{"id": cid, "name": name, "arguments": {"q": cid}} for cid, name in calls]
    out = await graph_tool_worker.tool_worker_node(
        {**state, "tool_calls_pending": pending},
        tool_executor=Mock(execute=AsyncMock(return_value={"content": "private words"})),
        tracer=Mock(), allow_interrupt=False)
    # The supervisor trims the conversation to its budget before each call.
    return {**state, **{k: out[k] for k in ("tool_results", "task_proofs") if k in out},
            "iteration": state["iteration"] + 1, "messages": out["messages"][-keep_messages:]}


async def _reads(state: dict[str, Any], count: int) -> dict[str, Any]:
    for start in range(0, count, 50):
        state = await _round(state, [(f"r{start + i}", "web_search") for i in range(min(50, count - start))])
    return state


def _plan(*steps: LedgerStep) -> TaskLedger:
    return TaskLedger(thread_id="t", task_id="p", task_state="running", budget={"max_steps": 600}, steps=list(steps))


@pytest.mark.parametrize("named", ["wrote", "file_write"])
async def test_a_step_done_200_results_ago_closes_and_is_not_asked_for_again(named):
    state = await _reads(await _round(_turn(), [("wrote", "file_write")]), 250)
    assert len(state["tool_results"]) == 200 and "wrote" not in state["tool_results"]
    led = _plan(LedgerStep("Save the report", id="s1", kind="write", status="running",
                           pending_claim={"call_id": named}),
                LedgerStep("Check it", id="s2", kind="read"))
    out = await task_check._check_live_task(led, state, "t", state["messages"], "claim_check")
    assert [s.status for s in led.steps] == ["done", "running"]
    assert led.steps[0].evidence["call_id"] == "wrote"
    assert "Claim verification failed" not in str(out["messages"])


async def test_a_decline_200_results_ago_still_ends_the_task_as_declined():
    """Forgotten, its step was still "running", and the model was sent back for
    the tool the person had refused."""
    no = {"tool_call_id": "no", "name": "email_send", "iteration": 1, "is_error": True, "content": _DENIED}
    state = await _reads(_turn(no=no), 250)
    assert "no" not in state["tool_results"]
    led = _plan(LedgerStep("Email the report", id="s1", kind="external", status="running", opened_at_iter=1),
                LedgerStep("Sum up", id="s2", kind="read"))
    await task_check._check_live_task(
        led, state, "t", [*state["messages"], {"role": "assistant", "content": "Here is what I found."}], "model_done")
    assert led.steps[0].settled and led.task_state == "stopped" and led.stop_reason == "declined:email_send"


@pytest.mark.parametrize("result", [
    {"is_error": True, "content": "Error: disk full"},
    {"is_error": True, "refused": True, "content": "Error: refused"},
    {"is_error": True, "outcome": "terminal", "content": "Its effects are unknown"},
])
async def test_control_a_call_that_failed_or_is_unknown_proves_nothing_later(result):
    bad = {"tool_call_id": "bad", "name": "file_write", "iteration": 1, **result}
    state = await _reads(_turn(bad=bad), 250)
    led = _plan(LedgerStep("Save the report", id="s1", kind="write", status="running",
                           pending_claim={"call_id": "bad"}))
    accepted, notes = task_check._verify_pending_claims(led, state)
    assert not accepted and "not found" in notes[0]


async def test_control_an_id_used_again_is_the_later_calls():
    failed = {"tool_call_id": "wrote", "name": "file_write", "iteration": 9, "is_error": True, "content": "Error: x"}
    state = await _reads(await _round(_turn(), [("wrote", "file_write")]), 250)
    assert "wrote" in state["task_proofs"]
    state = await _reads({**state, "tool_results": {**state["tool_results"], "wrote": failed}}, 250)
    assert "wrote" not in state["task_proofs"]


async def test_what_is_kept_is_bounded_and_holds_no_words():
    """Every checkpoint of the turn carries it."""
    tools = ("web_search", "read_url", "file_read")
    state, sizes = _turn(), []
    for batch in range(20):
        state = await _round(state, [(f"c{batch}-{i}", tools[i % 3]) for i in range(100)])
        sizes.append(len(state["task_proofs"]))
    assert sizes[-1] == sizes[8] and max(sizes) <= MAX_STEPS * len(tools) + 300
    assert "private words" not in str(state["task_proofs"])

    # Every step a plan may have still closes by naming one tool, each on a call of its own.
    led = _plan(*(LedgerStep(f"step {i}", id=f"s{i}", kind="read", status="pending",
                             pending_claim={"call_id": "web_search"}) for i in range(MAX_STEPS)))
    task_check._verify_pending_claims(led, state)
    assert len({s.evidence.get("call_id") for s in led.steps if s.status == "done"}) == MAX_STEPS


def test_a_new_turn_starts_with_none():
    from kazma_core.agent.state import initial_supervisor_state

    assert initial_supervisor_state(thread_id="t")["task_proofs"] == {}
