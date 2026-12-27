"""A successful edit gives the same test a fresh chance."""

from __future__ import annotations

import pytest

from kazma_core.agent.tool_loop_breaker import (
    REFUSAL_ALLOWANCE,
    BreakerState,
    detect_stagnation,
    detect_tool_loop,
    normalized_tool_signature,
    stagnation_signatures,
    tool_signature,
    update_breaker,
)
from kazma_core.agent.tool_refusal import KnownEffectError
from kazma_core.agent.tool_registry import LocalToolRegistry

_TEST = {"id": "t", "name": "run_unit_tests", "arguments": {"test_path": "test_a.py"}}
_EDIT = {"id": "e", "name": "file_write", "arguments": {"path": "a.py", "content": "pass"}}
_OK = {"content": "saved", "is_error": False}


def _failure(module):
    return {"content": KnownEffectError(f"ImportError: {module}").content(), "is_error": True, "refused": True}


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
    {"name": "file_read"},
    {"is_error": True},
    {"effect_uncertain": True},
    {"not_run": True},
])
def test_only_successful_changes_allow_a_retry(middle):
    state, _ = _step(BreakerState(), _TEST, _failure("a"))
    state, _ = _step(state, _EDIT, {**_OK, **middle})
    state, _ = _step(state, _TEST, _failure("a"))
    assert state.tripped_by == "repeated_refusal"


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


@pytest.mark.anyio
async def test_raw_registry_write_reaches_worker_breaker(monkeypatch):
    from kazma_core.swarm import safety

    monkeypatch.setattr(safety, "get_safety", lambda: type("Safety", (), {"enabled": False})())
    registry = LocalToolRegistry()

    @registry.register(name="file_write", description="test", category="test")
    async def write(path: str, content: str) -> str:
        return "saved"

    @registry.register(name="run_unit_tests", description="test", category="test")
    async def run(test_path: str) -> str:
        raise KnownEffectError("ImportError: a")

    failed = await registry.execute("run_unit_tests", _TEST["arguments"])
    assert failed.get("refused") and not failed.get("effect_uncertain")
    assert "ImportError" in failed["content"]
    result = await registry.execute("file_write", _EDIT["arguments"])
    assert not result["is_error"]
    state, _ = update_breaker(0, [{**result, "tool_call_id": "e"}], previous_refused_signatures=["old"])
    assert not state.refused_signatures


def test_parallel_edit_expires_only_earlier_rounds_and_history_stays_bounded():
    failures = [{**_failure("a"), "tool_call_id": str(i)} for i in range(50)]
    state, _ = update_breaker(
        0, [failures[0], {**_OK, "name": "file_write"}],
        previous_refused_signatures=["old"],
        signatures_by_id={str(i): f"sig{i}" for i in range(50)},
    )
    assert state.refused_signatures == ["sig0"]
    state, _ = update_breaker(
        0, failures[1:], previous_refused_signatures=state.refused_signatures,
        signatures_by_id={str(i): f"sig{i}" for i in range(50)},
    )
    assert state.refused_signatures == [f"sig{i}" for i in range(2, 50)]
    assert not state.tripped


def test_different_edits_still_hit_the_supervisor_repeat_limit():
    state = BreakerState()
    history = []
    for i in range(3):
        edit = {**_EDIT, "arguments": {**_EDIT["arguments"], "content": f"x = {i}"}}
        for call, result in ((_TEST, _failure("a")), (edit, _OK)):
            history.append(normalized_tool_signature(call["name"], call["arguments"]))
            state, _ = _step(state, call, result)
            assert not state.tripped
    # At iteration six the supervisor includes the proposed fourth run.
    proposed = normalized_tool_signature(_TEST["name"], _TEST["arguments"])
    assert detect_tool_loop(history, window=10, max_repeats=4) is None
    assert detect_tool_loop([*history, proposed], window=10, max_repeats=4) == proposed
