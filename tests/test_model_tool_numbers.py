"""A local tool, its card and its receipts must agree on the model's values."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Optional
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_core.agent.graph_tool_worker import tool_worker_node
from kazma_core.agent.tool_builtins.research import register_research_tools
from kazma_core.agent.tool_registry import LocalToolRegistry, _hitl_approved_ctx, call_authority
from kazma_core.mcp.manager import UnifiedToolExecutor
from kazma_core.safety.commitment.resume import build_resume_command


@pytest.fixture
def local(monkeypatch):
    monkeypatch.setenv("KAZMA_COMMITMENT_ENABLED", "0")
    return LocalToolRegistry(include_builtins=False)


async def test_builtin_receives_numbers_and_switches(local, monkeypatch):
    register_research_tools(local)
    plan = AsyncMock(return_value=SimpleNamespace(to_dict=dict))
    monkeypatch.setattr("kazma_core.tools.research_planner.plan_research_queries", plan)
    result = await local.execute("plan_research_queries", dict(topic="test", max_queries=" 500 ", is_deep="No"))
    assert not result["is_error"], result
    args = plan.await_args.kwargs
    assert type(args["max_queries"]) is int and args["max_queries"] == 500
    assert args["is_deep"] is False


async def test_exact_text_and_optional_types(local, monkeypatch):
    monkeypatch.setattr("kazma_core.swarm.safety.get_safety", lambda: SimpleNamespace(enabled=False))
    seen = []

    def probe(n: Optional[int], x: float | None, flag: bool | None, mixed: int | str, other):
        seen.append((n, x, flag, mixed, other))
        return "ok"

    props = {"n": {}, "x": {}, "flag": {}, "mixed": {"type": "integer"}, "other": {"type": "boolean"}}
    local.register_function("probe", probe, input_schema={"properties": props})
    for word in ("TRUE", "yEs", "On", "1", "false", "NO", "off", "0"):
        await local.execute("probe", dict(n="-3", x="3", flag=word, mixed="5", other="YES"))
    assert seen == [(-3, 3.0, value, "5", True) for value in (True, False) for _ in range(4)]
    assert type(seen[0][1]) is float
    await local.execute("probe", dict(n="٣", x="2.5", flag="", mixed="3", other=""))
    assert seen[-1] == (3, 2.5, "", "3", "")


async def test_invalid_text_is_unchanged(local, monkeypatch):
    monkeypatch.setattr("kazma_core.swarm.safety.get_safety", lambda: SimpleNamespace(enabled=False))
    seen = []

    def probe(n, x):
        seen.append((n, x))
        return "ok"

    probe.__annotations__ = dict(n=int, x=float)
    local.register_function("probe", probe)
    for text in ("nan", "-Inf", "1_000", "1e999", "maybe", "3x", ""):
        await local.execute("probe", dict(n=text, x=text))
        assert seen[-1] == (text, text)


@pytest.mark.parametrize("word", ["maybe", "لا", "نعم", "yes, permanently", "2"])
async def test_a_switch_takes_only_yes_or_no(local, monkeypatch, word):
    """Any other word is a true value in Python: no card asks about it, and nothing runs."""
    ran, cards = [], []
    bus = SimpleNamespace(enabled=True, is_danger_tool=lambda _: True, check=AsyncMock(return_value=True))
    monkeypatch.setattr("kazma_core.swarm.safety.get_safety", lambda: bus)
    monkeypatch.setattr("langgraph.types.interrupt", lambda card: cards.append(card) or {"approved": True})

    @local.register()
    async def memory_admin(confirm: bool, wipe: bool | None = None):
        ran.append(confirm)
        return "ok"

    call = {"id": "one", "name": "memory_admin", "arguments": {"confirm": "yes", "wipe": word}}
    out = await tool_worker_node({"messages": [], "tool_calls_pending": [call]}, tracer=Mock(),
                                 tool_executor=UnifiedToolExecutor(local=local), hitl_config={"enabled": True})
    assert (ran, cards) == ([], []), out
    assert "wipe" in str(out["messages"]) and "true or false" in str(out["messages"])
    result = await local.execute("memory_admin", {"confirm": "no", "wipe": word})
    assert result["refused"] and not ran


@pytest.mark.parametrize("stale", [False, True])
async def test_only_the_value_on_the_card_can_run(local, monkeypatch, stale):
    ran, cards = [], []
    check = AsyncMock(return_value=False)
    bus = SimpleNamespace(enabled=True, is_danger_tool=lambda _: True, check=check)
    monkeypatch.setattr("kazma_core.swarm.safety.get_safety", lambda: bus)

    @local.register()
    async def memory_admin(confirm: bool):
        ran.append(confirm)
        return "ok"

    def answer(card):
        cards.append(card["args"])
        if stale:
            card = {**card, "tools": [{**card["tools"][0], "args": {"confirm": False}}]}
        return build_resume_command(card, approved=True).resume

    monkeypatch.setattr("langgraph.types.interrupt", answer)
    call = {"id": "one", "name": "memory_admin", "arguments": {"confirm": "true"}}
    out = await tool_worker_node({"messages": [], "tool_calls_pending": [call]}, tracer=Mock(),
                           tool_executor=UnifiedToolExecutor(local=local), hitl_config={"enabled": True})
    assert cards, out
    assert ran == ([] if stale else [True])
    assert cards == [{"confirm": True}]
    if not stale:
        from kazma_core.agent.tool_loop_breaker import tool_signature

        assert out["tool_signatures"] == [tool_signature("memory_admin", {"confirm": True})]
    check.assert_not_awaited()
    with call_authority(_hitl_approved_ctx, "memory_admin", {"confirm": True}, "one"):
        result = await local.execute("memory_admin", {"confirm": "off"})
    assert result["refused"]
    assert json.loads(check.await_args.kwargs["tool_args"])["confirm"] is False
