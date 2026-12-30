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
@pytest.mark.parametrize("calls", [1, 2])
async def test_worker_survives_a_long_card_once(monkeypatch, calls):
    progress = []
    monkeypatch.setattr(worker, "_note_progress", lambda context, what: progress.append(what))
    batch = [ToolCall(id="one", name="web_search", arguments={})]
    if calls == 2:
        batch.append(ToolCall(id="two", name="web_search", arguments={"query": "another"}))
    provider = MagicMock()
    provider.chat = AsyncMock(side_effect=[
        LLMResponse(content="", tool_calls=batch,
                    finish_reason="tool_calls"),
        LLMResponse(content="done", tool_calls=[], finish_reason="stop"),
    ])
    registry = MagicMock()
    registry.get_client.return_value = provider
    monkeypatch.setattr("kazma_core.model_registry.get_model_registry", lambda: registry)
    monkeypatch.setattr("kazma_core.models.selection.select_provider_for_task", lambda *_: None)
    monkeypatch.setattr("kazma_core.agent.resilient_chat._record", AsyncMock())
    monkeypatch.setattr("kazma_core.agent.graph_helpers._configured_tool_timeout", lambda: 20.0)
    monkeypatch.setattr("kazma_core.safety.hitl_gates.gate_registry_enabled", lambda: False)
    monkeypatch.setattr(shared_approvals, "open_request", MagicMock())
    monkeypatch.setattr(shared_approvals, "close", MagicMock())
    row = {"status": "cancelled"}
    monkeypatch.setattr(shared_approvals, "get", lambda _: row)
    # The card outlasts both limits on the loop's clock, not in real seconds:
    # opening the stores for a first card takes long on a busy machine.
    loop = asyncio.get_running_loop()
    real_time, waited = loop.time, 0
    monkeypatch.setattr(loop, "time", lambda: real_time() + waited)

    async def answer(**kwargs):
        nonlocal waited
        assert progress.count("worker_tool_call") == len(finished)
        for _ in range(60):
            waited += 1
            await asyncio.sleep(0)  # a limit that still runs ends here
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
    if calls == 1:
        from kazma_core.swarm import SwarmConfig, SwarmEngine, SwarmTask

        monkeypatch.setenv("KAZMA_SHARED_BREAKERS", "0")
        monkeypatch.setattr("kazma_core.swarm.worker_dispatch._index_worker_l4_memory", AsyncMock())
        engine = SwarmEngine(SwarmConfig(enabled=True, workers=[]))
        engine._workers[instance.name] = instance
        async with asyncio.timeout(120):
            result = await engine.dispatch(SwarmTask(prompt="search", workers=[instance.name], timeout=30))
        assert result.status == "success" and result.aggregated_output == "done"
        assert result.metadata["approval_wait_seconds"] >= 60
        assert not engine._card_waits
    else:
        await instance.dispatch("search")
    assert tools.execute.await_count == calls
    assert bus.request_approval.await_count == calls
    assert finished == ["web_search"] * calls
    assert progress.count("worker_tool_call") == calls


@pytest.mark.asyncio
async def test_only_the_wait_moves_the_deadline(monkeypatch):
    from kazma_core.swarm.wait_clock import bind_deadline, waiting_for_card

    loop = asyncio.get_running_loop()
    now = 1000.0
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
    original_wait = shared_approvals.wait_for_outcome
    deadlines = []

    # A first card also opens stores, which takes long on a busy machine: look
    # at the tool's clock during the wait instead of racing it.
    async def watched_wait(key):
        deadlines.append(timer.when())
        if stop:
            loop.call_soon(owner.cancel)
        return await original_wait(key)

    monkeypatch.setattr(shared_approvals, "wait_for_outcome", watched_wait)

    async def ask():
        nonlocal timer
        async with asyncio.timeout(20) as timer:
            with bind_deadline(timer):
                return await SafetyMiddleware()._ask_the_bus(None, "web_search", "{}", None, "task", "tester",
                                                             60 if stop else 0.35)

    timer = None
    async with asyncio.timeout(30):
        if stop:
            with pytest.raises(asyncio.CancelledError):
                await ask()
            assert row["status"] == "cancelled"
        else:
            assert await ask() is False
            assert row["status"] == "timeout"
        assert deadlines == [None]  # the wait is not the tool's time
        closed.assert_called_once()


@pytest.mark.asyncio
async def test_bridge_without_chat_pauses_timer(monkeypatch):
    from kazma_core.safety import bus_bridge
    from kazma_core.swarm import bus, safety
    from kazma_core.swarm.wait_clock import bind_deadline

    middleware = SafetyMiddleware()
    monkeypatch.setattr(middleware, "_precheck", lambda *_: (False, 5))
    monkeypatch.setattr(safety, "_kept_in_its_space", lambda: False)
    monkeypatch.setattr(bus, "get_message_bus", lambda: MagicMock(adapter=bus.NullBusAdapter()))
    monkeypatch.setattr(bus_bridge, "live_watcher", lambda: "here")

    async def answer(**kwargs):
        assert timer.when() is None
        return True

    monkeypatch.setattr(bus_bridge, "request_approval_via_registry", answer)
    async with asyncio.timeout(5) as timer:
        with bind_deadline(timer):
            assert await middleware.check("web_search", "{}")
            assert timer.when() is not None


@pytest.mark.asyncio
async def test_long_post_on_web_pauses_timer(monkeypatch):
    from kazma_core.safety import hitl_gates
    from kazma_core.swarm import approval_card
    from kazma_core.swarm.wait_clock import bind_deadline

    middleware = SafetyMiddleware()
    monkeypatch.setattr(approval_card, "render_arguments", lambda *a, **kw: MagicMock(complete=False))
    monkeypatch.setattr(approval_card, "web_link", lambda _: "link")
    monkeypatch.setattr(hitl_gates, "gate_registry_enabled", lambda: True)
    monkeypatch.setattr(hitl_gates, "register_gate", MagicMock())
    monkeypatch.setattr(middleware, "_record_gate", MagicMock())
    monkeypatch.setattr(shared_approvals, "open_request", MagicMock())
    monkeypatch.setattr(shared_approvals, "close", MagicMock())
    monkeypatch.setattr(shared_approvals, "get", lambda _: {"status": "denied"})
    bus = MagicMock()
    bus.adapter.send = AsyncMock(return_value=True)

    async def answer(key):
        assert timer.when() is None

    wait = AsyncMock(side_effect=answer)
    monkeypatch.setattr(shared_approvals, "wait_for_outcome", wait)
    async with asyncio.timeout(5) as timer:
        with bind_deadline(timer):
            assert not await middleware._ask_the_bus(bus, "x_post", "{}", None, "task", "tester", 5)
            assert timer.when() is not None
    wait.assert_awaited_once()
    bus.adapter.send.assert_awaited_once()
