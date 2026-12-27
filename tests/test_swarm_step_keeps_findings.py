"""Interrupt a real pipeline step during a scripted tool call."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_core.agent.dispatch_effects import note_effect_invocation
from kazma_core.llm_provider import ToolCall
from kazma_core.swarm import SwarmConfig, SwarmTask
from kazma_core.swarm.engine import SwarmEngine
from kazma_core.swarm.task import TaskType
from kazma_core.swarm.wait_clock import current_clock
from kazma_core.swarm.worker import InProcessWorker, deadline_findings


@pytest.mark.asyncio
@pytest.mark.parametrize("handoff", [False, True, "silent"])
async def test_step_deadline(monkeypatch, handoff):
    engine = SwarmEngine(SwarmConfig(enabled=True, workers=[]))
    for name in ("reader", "next", "helper"):
        engine._workers[name] = InProcessWorker(name=name, provider="fake")
    prompt = "اقرأ التقرير" if handoff else "Read"
    task = SwarmTask(prompt=prompt, workers=["reader", "next"], type=TaskType.PIPELINE, timeout=30)
    monkeypatch.setattr("kazma_core.model_registry.get_model_registry", Mock())
    monkeypatch.setattr("kazma_core.ide.env_context._build_env_context_sync", Mock(return_value=""))
    monkeypatch.setattr("kazma_core.swarm.worker.handoff_policy_refusal", lambda _: None)

    monkeypatch.setattr("kazma_core.swarm.patterns._run_self_improvement", AsyncMock())

    def reply(text, tool, **args):
        return SimpleNamespace(content=text, usage={"prompt_tokens": 7}, cost_usd=0.03,
                               tool_calls=[ToolCall(id="one", name=tool, arguments=args)])

    replies = [reply("latest finding", "file_read")]
    if handoff:
        replies.insert(0, reply("" if handoff == "silent" else "source finding", "handoff_to_worker", worker="helper", reason="Needs help"))
    chat = AsyncMock(side_effect=replies)
    monkeypatch.setattr("kazma_core.agent.resilient_chat.resilient_chat", chat)

    async def expire(*args):
        if handoff:
            note_effect_invocation("file_write")
        # The approval clock precedes the step timer.
        current_clock().timers[1].reschedule(asyncio.get_running_loop().time())
        await asyncio.sleep(1)
        raise AssertionError("step deadline did not fire")

    tool = AsyncMock(side_effect=expire)
    registry = SimpleNamespace(get_tool_definitions=lambda: [], execute=tool)
    monkeypatch.setattr("kazma_core.agent.tool_registry.get_tool_registry", lambda: registry)
    result = await engine.dispatch(task)
    tool.assert_awaited_once()
    assert chat.await_count == len(replies)
    (step,) = result.worker_results
    assert step.status == "timeout" and step.retry_safe is (not handoff) and step.worker == "reader"
    assert "latest finding" in step.output
    assert ("[reader]" in step.output) is (handoff is True)  # the step names its own worker, alone
    assert ("نتيجة جزئية" if handoff else "Partial result") in step.output
    if handoff:
        assert "[helper]\nlatest finding" in step.output and "file_write" in step.error
        assert ("[reader]\nsource finding" in step.output) is (handoff is True)
    assert result.total_tokens == step.tokens_used == 7 * len(replies)
    assert result.total_cost == step.cost == pytest.approx(0.03 * len(replies))
    assert deadline_findings.get() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["fan_out", "consult"])
async def test_parallel_step_isolation(monkeypatch, kind):
    from kazma_core.swarm import consultation, patterns

    task = SwarmTask(prompt="Read", workers=["first", "second"], type=TaskType(kind))
    monkeypatch.setattr(patterns, "_run_self_improvement", AsyncMock())
    aggregate = SimpleNamespace(metadata={}, aggregated_output=None, synthesized_output=None)

    async def dispatch(name, *args, **kwargs):
        progress = deadline_findings.get()
        assert progress.owner is asyncio.current_task()
        if name == "first":
            progress.texts["first finding"] = None
            progress.tokens += 4
        else:
            progress.tokens += 3
        await asyncio.sleep(0)
        raise TimeoutError

    options = dict(dispatch_worker_by_name=dispatch, max_concurrent=2,
                   aggregator=SimpleNamespace(aggregate=AsyncMock(return_value=aggregate)))
    if kind == "fan_out":
        result = await patterns.execute_fan_out(task, **options)
    else:
        result = await consultation.execute_consult(task, resolve_worker=lambda _: None, **options)
    first, second = result.worker_results
    assert first.status == second.status == "timeout"
    assert "first finding" in first.output and first.tokens_used == 4
    assert second.output == "" and second.tokens_used == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,ending", [
    (k, e) for k in ("pipeline", "fan_out") for e in ("retry", "fallback", "exhausted", "silent", "blank")
] + [("broadcast", "single"), ("consult", "single"), ("pipeline", "single")])
async def test_worker_limit(monkeypatch, kind, ending):
    from kazma_core.swarm.reliability import RetryPolicy

    engine = SwarmEngine(SwarmConfig(enabled=True, workers=[]))
    for name in ("reader", "backup"):
        engine._workers[name] = InProcessWorker(name=name, provider="fake")
    if ending == "retry":
        engine.set_retry_policy("reader", RetryPolicy(max_retries=1, base_delay=0.01))
    chain = ["backup"] if ending in ("fallback", "exhausted", "silent") else []
    task = SwarmTask(prompt="Read", workers=["reader"], type=TaskType(kind), timeout=1800, fallback_chain=chain)
    monkeypatch.setattr("kazma_core.model_registry.get_model_registry", Mock())
    monkeypatch.setattr("kazma_core.ide.env_context._build_env_context_sync", Mock(return_value=""))
    monkeypatch.setattr("kazma_core.swarm.patterns._run_self_improvement", AsyncMock())
    monkeypatch.setattr("kazma_core.swarm.patterns._synthesize_refined_output", AsyncMock(return_value=None))
    monkeypatch.setattr("kazma_core.swarm.worker_dispatch._index_worker_l4_memory", AsyncMock())

    def reply(text, read=True):
        calls = [ToolCall(id="one", name="file_read", arguments={})] if read else []
        return SimpleNamespace(content=text, usage={"prompt_tokens": 7}, cost_usd=0.03, tool_calls=calls)

    replies = [reply("" if ending in ("blank", "silent") else "first")]
    if ending not in ("blank", "single"):
        replies.append(reply("second", ending in ("exhausted", "silent")))
    chat = AsyncMock(side_effect=replies)
    monkeypatch.setattr("kazma_core.agent.resilient_chat.resilient_chat", chat)

    timers = []
    if kind == "broadcast":
        original = asyncio.timeout

        def capture(delay):
            timer = original(delay)
            if delay == task.timeout:
                timers.append(timer)
            return timer

        monkeypatch.setattr(asyncio, "timeout", capture)

    async def expire(*args):
        timer = timers[-1] if timers else current_clock().timers[-2]
        timer.reschedule(asyncio.get_running_loop().time())
        await asyncio.sleep(1)
        raise AssertionError("worker deadline did not fire")

    registry = SimpleNamespace(get_tool_definitions=lambda: [], execute=AsyncMock(side_effect=expire))
    monkeypatch.setattr("kazma_core.agent.tool_registry.get_tool_registry", lambda: registry)
    result = await engine.dispatch(task)
    assert chat.await_count == len(replies)
    (step,) = result.worker_results
    if ending in ("retry", "fallback"):
        assert step.status == "success" and step.output == "second"
        assert step.worker == ("reader" if ending == "retry" else "backup")
    else:
        assert step.status == "timeout" and f"timed out after {1800 if timers else 300}s" in step.error
        if ending == "single":
            assert "first" in step.output
        elif ending == "blank":
            assert not step.output
        else:
            assert ("[reader]\nfirst" in step.output) is (ending == "exhausted")
            assert ("[backup]\nsecond" in step.output) is (ending == "exhausted") and step.worker == "backup"
            assert "second" in step.output and "exhausted" in step.error
    count = 2 if ending in ("exhausted", "silent") else 1
    assert result.total_tokens == 7 * count and result.total_cost == pytest.approx(0.03 * count)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["resume", "router", "target"])
async def test_sequential_step(monkeypatch, path):
    from kazma_core.swarm import patterns
    from kazma_core.swarm.task import WorkerResult

    monkeypatch.setattr(patterns, "_run_self_improvement", AsyncMock())
    task = SwarmTask(prompt="Read", workers=["a", "b"], metadata={"routes": {"go": "b"}})

    async def dispatch(name, *args, **kwargs):
        if path == "target" and name == "a":
            return WorkerResult(name, task.id, "success", "go")
        progress = deadline_findings.get()
        progress.texts["kept"], progress.started = None, time.monotonic() - 2
        raise TimeoutError

    if path == "resume":
        result = await patterns.resume_pipeline(task, starting_step=2, worker_results=[], blackboard_data={},
                                                dispatch_worker_by_name=dispatch)
    else:
        result = await patterns.execute_conditional(task, dispatch_worker_by_name=dispatch)
    assert deadline_findings.get() is None
    assert "kept" in result.worker_results[-1].output and result.worker_results[-1].duration_seconds >= 2
    assert result.worker_results[-1].worker == ("a" if path == "router" else "b")
