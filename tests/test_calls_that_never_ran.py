"""Calls stopped by the repetition breaker or budget are recorded as not run."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from kazma_core.agent.answer_receipts import check_answer_receipts
from kazma_core.agent.graph_helpers import answers_for_calls_not_run
from kazma_core.agent.graph_respond import _what_ran
from kazma_core.agent.graph_supervisor import supervisor_node
from kazma_core.agent.state import NodeName, initial_supervisor_state
from kazma_core.authority import create_authority
from kazma_core.cost_breaker import create_cost_breaker
from kazma_core.llm_provider import LLMResponse, ToolCall
from kazma_core.runtime import live_llm
from kazma_core.tracing import KazmaTracer
from tests._no_models import keep_models_out

_PENDING_ARGS = {"path": "report.md", "content": "body"}


def _call(cid: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


class _PendingWriteLLM:
    async def chat(self, *, messages=None, tools=None, model=None, **kwargs):
        return LLMResponse(
            content="", finish_reason="tool_calls", model="stub", usage={"total_tokens": 10}, cost_usd=0.0,
            tool_calls=[ToolCall(id="w_pending", name="file_write", arguments=dict(_PENDING_ARGS))],
        )


def _run_stop(monkeypatch, stop: str, *, with_notes: bool = False, user: str = "Write report.md") -> dict[str, Any]:
    keep_models_out(monkeypatch, llm=False)
    llm = _PendingWriteLLM()
    monkeypatch.setattr(live_llm, "resolve_live_client", lambda fallback, **kw: (llm, "stub"))

    messages: list[dict[str, Any]] = [{"role": "user", "content": user}]
    results: dict[str, Any] = {}
    if with_notes:
        wrote = "Wrote 1 lines, 1 bytes to notes.md"
        messages += [
            {"role": "assistant", "content": "", "tool_calls": [_call("n1", "file_write", {"path": "notes.md", "content": "n"})]},
            {"role": "tool", "tool_call_id": "n1", "content": wrote},
        ]
        results["n1"] = {"tool_call_id": "n1", "name": "file_write", "content": wrote, "is_error": False}
    if stop == "breaker":
        for i in range(3):
            cid = f"r{i}"
            messages += [
                {"role": "assistant", "content": "", "tool_calls": [_call(cid, "file_write", _PENDING_ARGS)]},
                {"role": "tool", "tool_call_id": cid, "content": "Error: blocked"},
            ]
            results[cid] = {"tool_call_id": cid, "name": "file_write", "content": "Error: blocked", "is_error": True, "outcome": "policy"}
        iteration, max_iterations = 6, 15
    else:
        iteration, max_iterations = 4, 5

    state = initial_supervisor_state()
    state.update({"messages": messages, "tool_results": results, "iteration": iteration, "max_iterations": max_iterations, "thread_id": ""})
    out = asyncio.run(supervisor_node(
        state, llm=llm, system_prompt="base", tool_definitions=[], tool_executor=None,
        cost_breaker=create_cost_breaker(), authority=create_authority(model="test", window=128000),
        tracer=KazmaTracer(backend="console"),
    ))
    assert out["next_node"] == NodeName.RESPOND
    assert "not_run" not in str(state["tool_results"])
    return out


def test_helper_copies_state_tool_results():
    state = {"tool_results": {"old": {"name": "file_read", "is_error": False}}}
    out = answers_for_calls_not_run(state, [{"id": "w1", "name": "file_write"}], lambda n: f"{n} stopped")
    assert list(state["tool_results"]) == ["old"]
    assert out["messages"] == [{"role": "tool", "tool_call_id": "w1", "content": "file_write stopped"}]
    assert out["tool_results"]["old"] == {"name": "file_read", "is_error": False}
    assert out["tool_results"]["w1"] == {
        "tool_call_id": "w1", "name": "file_write", "content": "file_write stopped",
        "is_error": True, "outcome": "policy", "refused": True, "not_run": True,
    }


@pytest.mark.parametrize("stop", ["breaker", "budget"])
def test_stopped_write_is_not_listed_as_written(monkeypatch, stop):
    out = _run_stop(monkeypatch, stop)
    entry = out["tool_results"]["w_pending"]
    assert entry["is_error"] is True and entry["outcome"] == "policy"
    assert entry["refused"] is True and entry["not_run"] is True
    messages = out["messages"] + [{"role": "assistant", "content": "Here is what I have so far."}]
    assert check_answer_receipts(messages, out)[-1]["content"] == "Here is what I have so far."
    assert "Files written" not in check_answer_receipts(messages, out)[-1]["content"]
    # Negative control: without tool_results the synthetic message reads as a write.
    assert "Files written or sent this turn: report.md." in check_answer_receipts(messages, {})[-1]["content"]


@pytest.mark.parametrize("stop", ["breaker", "budget"])
def test_earlier_write_is_listed_without_stopped_write(monkeypatch, stop):
    out = _run_stop(monkeypatch, stop, with_notes=True)
    messages = out["messages"] + [{"role": "assistant", "content": "Here is what I have so far."}]
    text = check_answer_receipts(messages, out)[-1]["content"]
    assert "Files written or sent this turn: notes.md." in text and "report.md" not in text


@pytest.mark.parametrize("stop", ["breaker", "budget"])
def test_claimed_stopped_write_is_corrected(monkeypatch, stop):
    out = _run_stop(monkeypatch, stop)
    messages = out["messages"] + [{"role": "assistant", "content": "I saved report.md."}]
    assert "Not done: no tool wrote or sent report.md in this turn." in check_answer_receipts(messages, out)[-1]["content"]


@pytest.mark.parametrize("stop", ["breaker", "budget"])
def test_what_ran_lists_stopped_write_under_not_run(monkeypatch, stop):
    out = _run_stop(monkeypatch, stop)
    summary = _what_ran(out, out["messages"])
    assert "Not run" in summary and "file_write" in summary and "This turn ran" not in summary


@pytest.mark.parametrize("stop", ["breaker", "budget"])
def test_arabic_claim_of_stopped_write_is_corrected_in_arabic(monkeypatch, stop):
    out = _run_stop(monkeypatch, stop, user="اكتب الملف report.md")
    messages = out["messages"] + [{"role": "assistant", "content": "حفظت التقرير في الملف report.md."}]
    assert "لم يتم: لم تكتب أي أداة الملف report.md ولم ترسله في هذه الدورة." in check_answer_receipts(messages, out)[-1]["content"]
