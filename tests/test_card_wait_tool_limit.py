"""A worker's tool budget pays for work on both sides of a card."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from kazma_core.llm_provider import LLMResponse, ToolCall
from kazma_core.swarm import shared_approvals, worker
from kazma_core.swarm.safety import SafetyMiddleware
from kazma_core.swarm.task import WorkerCapabilities


@pytest.mark.asyncio
async def test_worker_survives_a_long_card_once(monkeypatch):
    provider = MagicMock()
    provider.chat = AsyncMock(side_effect=[
        LLMResponse(content="", tool_calls=[ToolCall(id="one", name="web_search", arguments={})],
                    finish_reason="tool_calls"),
        LLMResponse(content="done", tool_calls=[], finish_reason="stop"),
    ])
    registry = MagicMock()
    registry.get_client.return_value = provider
    monkeypatch.setattr("kazma_core.model_registry.get_model_registry", lambda: registry)
    monkeypatch.setattr("kazma_core.models.selection.select_provider_for_task", lambda *_: None)
    monkeypatch.setattr("kazma_core.agent.resilient_chat._record", AsyncMock())
    monkeypatch.setattr("kazma_core.agent.graph_helpers._configured_tool_timeout", lambda: 0.25)
    monkeypatch.setattr("kazma_core.safety.hitl_gates.gate_registry_enabled", lambda: False)
    monkeypatch.setattr(shared_approvals, "open_request", MagicMock())
    monkeypatch.setattr(shared_approvals, "close", MagicMock())
    row = {"status": "cancelled"}
    monkeypatch.setattr(shared_approvals, "get", lambda _: row)

    async def answer(**kwargs):
        await asyncio.sleep(0.35)
        row.update(status="approved", tool="web_search", args_hash=shared_approvals.args_hash("web_search", "{}"))

    bus = MagicMock()
    bus.request_approval = AsyncMock(side_effect=answer)
    finished = []

    async def execute(name, args):
        if await SafetyMiddleware()._ask_the_bus(bus, name, "{}", None, "task", "tester", 5):
            finished.append(name)
        return {"content": "result", "is_error": False}

    tools = MagicMock()
    tools.get_tool_definitions.return_value = [
        {"type": "function", "function": {"name": "web_search", "parameters": {}}}
    ]
    tools.execute = AsyncMock(side_effect=execute)
    monkeypatch.setattr("kazma_core.agent.tool_registry.get_tool_registry", lambda: tools)
    instance = worker.InProcessWorker(name="test", role="tester",
                                      capabilities=WorkerCapabilities(role="tester", tools=["web_search"]))
    await instance.dispatch("search")
    tools.execute.assert_awaited_once()
    bus.request_approval.assert_awaited_once()
    assert finished == ["web_search"]


@pytest.mark.asyncio
async def test_only_the_wait_moves_the_deadline(monkeypatch):
    from kazma_core.swarm.wait_clock import bind_deadline, waiting_for_card

    loop = asyncio.get_running_loop()
    now = loop.time()
    monkeypatch.setattr(loop, "time", lambda: now)
    async with asyncio.timeout(10) as timer:
        with bind_deadline(timer):
            now += 4
            assert timer.when() == now + 6
            with waiting_for_card():
                assert timer.when() is None
                now += 50
            assert timer.when() == now + 6


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", [False, True])
async def test_card_expires_or_is_stopped(monkeypatch, stop):
    from kazma_core.swarm.wait_clock import bind_deadline

    row = {"status": "pending"}
    monkeypatch.setattr("kazma_core.safety.hitl_gates.gate_registry_enabled", lambda: False)
    monkeypatch.setattr(shared_approvals, "_waiters", {})
    monkeypatch.setattr(shared_approvals, "open_request", lambda _, **kw: row.update(deadline_at=kw["deadline"]))
    monkeypatch.setattr(shared_approvals, "get", lambda _: row)
    monkeypatch.setattr(shared_approvals, "settle", lambda _, status: row.update(status=status))
    closed = MagicMock()
    monkeypatch.setattr(shared_approvals, "close", closed)
    owner = asyncio.current_task()
    loop = asyncio.get_running_loop()

    async def ask():
        async with asyncio.timeout(0.25) as timer:
            with bind_deadline(timer):
                return await SafetyMiddleware()._ask_the_bus(None, "web_search", "{}", None, "task", "tester",
                                                             60 if stop else 0.35)

    async with asyncio.timeout(3):
        if stop:
            original_wait = shared_approvals.wait_for_outcome

            async def stop_during_wait(key):
                loop.call_soon(owner.cancel)
                return await original_wait(key)

            monkeypatch.setattr(shared_approvals, "wait_for_outcome", stop_during_wait)
            with pytest.raises(asyncio.CancelledError):
                await ask()
            assert row["status"] == "cancelled"
        else:
            assert await ask() is False
            assert row["status"] == "timeout"
        closed.assert_called_once()
