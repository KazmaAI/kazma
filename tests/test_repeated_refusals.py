"""A successful edit gives the same test a fresh chance."""

from __future__ import annotations

import pytest

from kazma_core.agent.tool_loop_breaker import (
    REFUSAL_ALLOWANCE,
    BreakerState,
    detect_stagnation,
    stagnation_signatures,
    tool_signature,
    update_breaker,
)
from kazma_core.agent.tool_refusal import KnownEffectError, RefusedBeforeEffect
from kazma_core.agent.tool_registry import LocalToolRegistry

_TEST = {"id": "t", "name": "run_unit_tests", "arguments": {"test_path": "test_a.py"}}
_EDIT = {"id": "e", "name": "file_write", "arguments": {"path": "a.py", "content": "pass"}}
_OK = {"content": "saved", "is_error": False}


def _failure(module):
    return {"content": f"Error: ImportError: {module}", "is_error": True, "refused": True, "known_effect_error": True}


def _step(state, call, result):
    return update_breaker(
        state.consecutive_hard_rounds,
        [{"name": call["name"], "tool_call_id": call["id"], **result}],
        previous_refusals=state.consecutive_refusal_rounds,
        previous_refused_signatures=state.refused_signatures,
        signatures_by_id={call["id"]: tool_signature(call["name"], call["arguments"])},
    )


def test_retry_after_edit_then_immediate_repeat():
    state, _ = _step(BreakerState(), _TEST, _failure("a"))
    state, _ = _step(state, _EDIT, _OK)
    state, results = _step(state, _TEST, _failure("b"))
    assert not state.tripped, results[0]["content"]
    assert state.consecutive_refusal_rounds == 1
    state, _ = _step(state, _TEST, _failure("b"))
    assert state.tripped_by == "repeated_refusal"
    assert state.consecutive_refusal_rounds == 2


@pytest.mark.parametrize("middle", [
    {"name": "file_read"}, {"name": "memory_store"}, {"name": "task_plan"}, {"name": "update_scratchpad"},
    {"is_error": True, "outcome": "ok"}, {"effect_uncertain": True}, {"not_run": True}, {"refused": True, "outcome": "ok"},
])
def test_only_successful_changes_allow_a_retry(middle):
    state, _ = _step(BreakerState(), _TEST, _failure("a"))
    state, _ = _step(state, _EDIT, {**_OK, **middle})
    state, _ = _step(state, _TEST, _failure("a"))
    assert state.tripped_by == "repeated_refusal"


def test_fifth_known_failure_ends_the_turn():
    state = BreakerState()
    for i in range(5):
        state, _ = _step(state, _TEST, _failure(str(i)))
        assert state.tripped == (i == 4)
        if i < 4:
            for j in range(3):
                edit = {**_EDIT, "arguments": {"path": f"{i}-{j}.py"}}
                state, _ = _step(state, edit, {**_OK, "name": "generate_markdown_doc"})


@pytest.mark.anyio
@pytest.mark.parametrize("forbidden", [True, False])
async def test_chat_worker_retry(monkeypatch, forbidden):
    from unittest.mock import Mock

    from kazma_core.agent import tool_registry
    from kazma_core.agent.graph_tool_worker import tool_worker_node
    from kazma_core.agent.state import initial_supervisor_state

    monkeypatch.setenv("KAZMA_COMMITMENT_ENABLED", "0")
    monkeypatch.setattr(tool_registry, "_PERMISSION_MANAGER_RESOLVED", True)
    permissions = Mock()
    permissions.is_allowed.side_effect = lambda name, user: name != "git_push"
    monkeypatch.setattr(tool_registry, "_PERMISSION_MANAGER", permissions)
    approve = Mock(return_value={"approved": True})
    monkeypatch.setattr("langgraph.types.interrupt", approve)
    registry = LocalToolRegistry(include_builtins=False)
    ran = []

    async def run(test_path: str):
        ran.append("test")
        raise KnownEffectError("ImportError: missing dependency")

    async def edit(path: str, content: str):
        ran.append("edit")
        return "Applied patch. Nearby tests: No such file"

    async def save(text: str):
        ran.append("memory")
        return "saved"

    async def push():
        pytest.fail("forbidden")

    for name, func in zip(("run_unit_tests", "file_write", "memory_store", "git_push"),
                          (run, edit, save, push), strict=True):
        registry.register_function(name, func, description="stub")
    execute = registry.execute

    async def checked(name, args):
        result = await execute(name, args)
        assert "tool_name" not in result
        assert bool(result.get("known_effect_error")) == (name == "run_unit_tests")
        return result

    monkeypatch.setattr(registry, "execute", checked)
    state = initial_supervisor_state()
    call = {"name": "git_push", "arguments": {}} if forbidden else _TEST
    plan = [call, *([{"name": "memory_store", "arguments": {"text": "x"}}] if forbidden else []), _EDIT, call]
    for i, item in enumerate(plan):
        state["tool_calls_pending"] = [{**item, "id": str(i)}]
        state.update(await tool_worker_node(state, tool_executor=registry, tracer=Mock(),
                                            hitl_config={"enabled": True, "require_approval_for": ["danger"]}))
        result = state["tool_calls_done"][0]
        if item is call:
            assert ("permissions allowlist" if forbidden else "ImportError") in result["content"]
        assert state["circuit_breaker_tripped"] == (forbidden and i == 3)
    if forbidden:
        state["tool_calls_pending"] = [{**call, "id": "third"}]
        await tool_worker_node(state, tool_executor=registry, tracer=Mock(), hitl_config={"enabled": True})
    assert ran == (["memory", "edit"] if forbidden else ["test", "edit", "test"])
    assert sum(c.args[0]["tool"] == call["name"] for c in approve.call_args_list) == 2


@pytest.mark.anyio
@pytest.mark.parametrize("error, trips", [(RefusedBeforeEffect, True), (KnownEffectError, False)])
async def test_a_refusal_inside_a_tool_is_not_retried_after_an_edit(error, trips):
    registry = LocalToolRegistry(include_builtins=False)

    async def run(test_path: str):
        raise error("test_path must name a file")

    registry.register_function("run_unit_tests", run, description="stub")
    answer = await registry.execute("run_unit_tests", _TEST["arguments"])
    state, _ = _step(BreakerState(), _TEST, answer)
    state, _ = _step(state, _EDIT, _OK)
    state, results = _step(state, _TEST, answer)
    assert (state.tripped_by == "repeated_refusal") == trips
    assert ("had failed or was already refused" in results[0]["content"]) == trips


@pytest.mark.anyio
async def test_the_chat_worker_says_that_a_call_was_held(monkeypatch):
    from unittest.mock import AsyncMock, Mock

    from kazma_core.agent.graph_tool_worker import tool_worker_node
    from kazma_core.agent.state import initial_supervisor_state

    monkeypatch.setenv("KAZMA_COMMITMENT_ENABLED", "0")
    registry = LocalToolRegistry(include_builtins=False)
    registry.register_function("memory_store", lambda text: text, description="stub")
    monkeypatch.setattr(registry, "execute", AsyncMock(return_value={**_OK, "not_run": True}))
    state = initial_supervisor_state()
    state["tool_calls_pending"] = [{"name": "memory_store", "arguments": {"text": "x"}, "id": "m"}]
    state.update(await tool_worker_node(state, tool_executor=registry, tracer=Mock(), hitl_config={"enabled": True}))
    assert state["tool_calls_done"][0]["not_run"] is True


def test_known_errors_use_the_refusal_allowance():
    state = BreakerState()
    for i in range(REFUSAL_ALLOWANCE):
        assert not state.tripped
        state, _ = _step(state, {**_TEST, "arguments": {"test_path": f"test_{i}.py"}}, _failure("a"))
    assert state.tripped_by == "refusals"
    assert state.consecutive_hard_rounds == 0


def test_identical_edits_still_stop_at_stagnation():
    state = BreakerState()
    history = []
    for attempt in range(3):
        for call, result in ((_TEST, _failure("a")), (_EDIT, _OK)):
            state, stamped = _step(state, call, result)
            assert not state.tripped
            history = stagnation_signatures(history, [call], stamped)
        if detect_stagnation(history):
            break
    assert attempt == 2
    assert detect_stagnation(history) == tool_signature(_EDIT["name"], _EDIT["arguments"])


def test_parallel_edit_expires_only_known_failures_and_history_stays_bounded():
    failed = {**_failure("No such file"), "tool_call_id": "t"}
    edit = {**_OK, "name": "file_write"}
    for batch, trips in (([failed, edit], False), ([edit, failed], True)):
        state, _ = update_breaker(0, batch, previous_refused_signatures=["old"], signatures_by_id={"t": "test"})
        assert "old" in state.refused_signatures
        state, _ = update_breaker(0, [failed], previous_refused_signatures=state.refused_signatures,
                                  signatures_by_id={"t": "test"})
        assert state.tripped == trips
    failures = [{**_failure("a"), "tool_call_id": str(i)} for i in range(50)]
    state, _ = update_breaker(0, failures, signatures_by_id={str(i): f"sig{i}" for i in range(50)})
    assert state.refused_signatures == [f"+1:sig{i}" for i in range(2, 50)]
    assert not state.tripped
