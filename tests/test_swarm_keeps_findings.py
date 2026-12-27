"""A real dispatch deadline interrupts a scripted worker after its first reply."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_core.llm_provider import ToolCall
from kazma_core.swarm import SwarmConfig, SwarmTask
from kazma_core.swarm.chat_delivery import INLINE_MAX_CHARS, _delivery_message
from kazma_core.swarm.engine import SwarmEngine
from kazma_core.swarm.reliability import RetryPolicy
from kazma_core.swarm.task import TaskStatus
from kazma_core.swarm.wait_clock import current_clock
from kazma_core.swarm.worker import InProcessWorker


@pytest.mark.asyncio
@pytest.mark.parametrize(("content", "timer"), [
    ("first finding", 1), ("", 1), ("worker finding", 2), ("watchdog finding", None),
])
async def test_dispatch_deadline(monkeypatch, content, timer):
    engine = SwarmEngine(SwarmConfig(enabled=True, workers=[]))
    engine._workers["reader"] = InProcessWorker(name="reader", provider="fake")
    engine.set_retry_policy("reader", RetryPolicy(max_retries=1))
    task = SwarmTask(prompt="Read the report", workers=["reader"], timeout=30)
    monkeypatch.setattr("kazma_core.model_registry.get_model_registry", Mock())
    monkeypatch.setattr("kazma_core.ide.env_context._build_env_context_sync", Mock(return_value=""))
    reply = SimpleNamespace(content=content, usage={"prompt_tokens": 7, "completion_tokens": 2},
                            cost_usd=0.03, tool_calls=[ToolCall(id="one", name="file_read", arguments={})])
    chat = AsyncMock(return_value=reply)
    monkeypatch.setattr("kazma_core.agent.resilient_chat.resilient_chat", chat)

    async def expire(*args):
        clock = current_clock()
        clock.total = 12
        # Timer 0 tracks approval waits, 1 bounds the task and 2 bounds the worker.
        if timer is None:
            monkeypatch.setattr(engine, "_steady_start", lambda *_: -1e12)
            assert engine.reap_stale_tasks() == 1
        else:
            clock.timers[timer].reschedule(asyncio.get_running_loop().time())
        await asyncio.sleep(1)
        raise AssertionError("deadline did not fire")

    tool = AsyncMock(side_effect=expire)
    registry = SimpleNamespace(get_tool_definitions=lambda: [], execute=tool)
    monkeypatch.setattr("kazma_core.agent.tool_registry.get_tool_registry", lambda: registry)
    result = await engine.dispatch(task)
    chat.assert_awaited_once()
    tool.assert_awaited_once()
    assert result.status == "timeout" and task.status == TaskStatus.TIMEOUT
    if not content:
        assert result.worker_results == [] and not result.aggregated_output
        assert "without a result" in _delivery_message(task, result)[0]
        return
    assert result.aggregated_output == content
    (worker,) = result.worker_results
    assert worker.output == content and worker.status == "timeout"
    assert result.total_tokens == 9 and result.total_cost == 0.03
    assert result.metadata["approval_wait_seconds"] == 12
    for prompt, words in [
        ("Read the report", ("partial", "time limit", "approval", "12")),
        ("اقرأ التقرير", ("جزئية", "المهلة", "الموافقات", "12")),
    ]:
        task.prompt = prompt
        message, attachment = _delivery_message(task, result)
        assert attachment is None and content in message
        assert all(word in message.lower() for word in words)
        assert "finished" not in message
    result.metadata["approval_wait_seconds"] = 0
    assert "الموافقات" not in _delivery_message(task, result)[0]
    result.aggregated_output = content * INLINE_MAX_CHARS
    message, attachment = _delivery_message(task, result)
    assert attachment["data"].decode() == result.aggregated_output
    assert "full result" not in message and "الملف المرفق" in message
