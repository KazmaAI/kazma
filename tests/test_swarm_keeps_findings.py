"""A real dispatch deadline interrupts a scripted worker after its first reply."""

from __future__ import annotations

import asyncio
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_core.llm_provider import ToolCall
from kazma_core.swarm import SwarmConfig, SwarmTask
from kazma_core.swarm.chat_delivery import INLINE_MAX_CHARS, _delivery_message
from kazma_core.swarm.engine import SwarmEngine
from kazma_core.swarm.reliability import FallbackChain, RetryPolicy
from kazma_core.swarm.task import TaskResult, TaskStatus, TaskType, WorkerResult
from kazma_core.swarm.wait_clock import current_clock
from kazma_core.swarm.worker import DeadlineFindings, InProcessWorker, deadline_findings
from kazma_core.swarm.worker_dispatch import _timeout_with_findings


@pytest.mark.asyncio
@pytest.mark.parametrize(("content", "timer"), [
    ("   ", 1), ("private", "stop"), ("first finding", 1), ("", 1), ("worker finding", 2), ("watchdog finding", None),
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
        if timer == "stop":
            asyncio.current_task().cancel()
        elif timer is None:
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
    if timer == "stop":
        assert result.status == "cancelled" and not result.worker_results and not result.aggregated_output
        return
    assert result.status == "timeout" and task.status == TaskStatus.TIMEOUT
    if not content.strip():
        assert result.worker_results == [] and not result.aggregated_output
        assert "without a result" in _delivery_message(task, result)[0]
        return
    assert result.aggregated_output is None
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
    worker.output = content * INLINE_MAX_CHARS
    message, attachment = _delivery_message(task, result)
    assert attachment["data"].decode() == worker.output
    assert "full result" not in message and "الملف المرفق" in message


@pytest.mark.asyncio
async def test_rounds_and_scope(monkeypatch):
    engine = SwarmEngine(SwarmConfig(enabled=True, workers=[]))
    worker = InProcessWorker(name="reader", provider="fake")
    monkeypatch.setattr("kazma_core.model_registry.get_model_registry", Mock())
    monkeypatch.setattr("kazma_core.ide.env_context._build_env_context_sync", Mock(return_value=""))
    registry = SimpleNamespace(get_tool_definitions=lambda: [], execute=AsyncMock(return_value={"content": "ok"}))
    monkeypatch.setattr("kazma_core.agent.tool_registry.get_tool_registry", lambda: registry)

    def reply(text, index=0):
        calls = [ToolCall(id=str(index), name="file_read", arguments={"path": str(index)})] if index else []
        return SimpleNamespace(content=text, tool_calls=calls, cost_usd=0.01, usage={"prompt_tokens": 2})

    chat = AsyncMock(side_effect=[reply("first", 1), reply("first", 2), reply("second"), reply("nested"),
                                  reply("   "), reply("other"), reply("kept", 1), reply("  ", 2), reply("")])
    monkeypatch.setattr("kazma_core.agent.resilient_chat.resilient_chat", chat)

    async def after_reply(task, started, span):
        answer = await worker.dispatch(task.prompt)
        assert answer["output"] == task.prompt
        if task.prompt == "second":
            await asyncio.create_task(worker.dispatch("nested"))  # another task's words are not this one's
        raise TimeoutError

    monkeypatch.setattr(engine, "_dispatch_inner", after_reply)
    first = await engine._run_admitted(SwarmTask(prompt="second"), perf_counter(), None)
    assert deadline_findings.get() is None
    assert [wr.output for wr in first.worker_results] == ["first\n\nsecond"]
    assert first.total_tokens == 6 and first.total_cost == pytest.approx(0.03)
    assert first.worker_results[0].duration_seconds < 60
    for prompt, kind in [("   ", TaskType.DISPATCH), ("other", TaskType.PIPELINE)]:
        result = await engine._run_admitted(SwarmTask(prompt=prompt, type=kind), perf_counter(), None)
        assert result.status == "timeout" and not result.worker_results
    assert (await worker.dispatch("read"))["output"] == "kept"
    assert chat.await_count == 9 and registry.execute.await_count == 4


def test_only_a_found_text_ends_the_retries():
    progress = DeadlineFindings(None)
    token = deadline_findings.set(progress)
    try:
        assert not _timeout_with_findings({"status": "timeout"})
        progress.texts["found"] = None
        assert _timeout_with_findings({"status": "timeout"}) and not _timeout_with_findings({"status": "error"})
    finally:
        deadline_findings.reset(token)


@pytest.mark.asyncio
async def test_a_fallback_that_raises_leaves_the_next_one():
    asked = AsyncMock(side_effect=[TimeoutError("late"), WorkerResult("two", "id", "success", "done")])
    chain = FallbackChain(["one", "two"])
    assert (await chain.execute(WorkerResult("w", "id", "error", ""), dispatch_worker=asked)).output == "done"
    assert chain.attempted_results[0].error == "late"


@pytest.mark.parametrize(("seconds", "en", "ar"), [
    (1, "1 second ", "ثانية واحدة"), (2, "2 seconds", "ثانيتان"), (5, "5 seconds", "5 ثوانٍ"),
    (11, "11 seconds", "11 ثانية"), (90, "2 minutes", "دقيقتان"), (3725, "62 minutes", "62 دقيقة"),
    (7200, "2 hours", "ساعتان"), (7500, "2 hours and 5 minutes", "ساعتان و5 دقائق"),
])
def test_approval_words(seconds, en, ar):
    result = TaskResult("id", "timeout", worker_results=[WorkerResult("w", "id", "timeout", "finding")],
                        metadata={"approval_wait_seconds": seconds})
    for prompt, words in [("read", en), ("اقرأ", ar)]:
        assert words in _delivery_message(SwarmTask(prompt=prompt), result)[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["discord", "slack", "telegram"])
async def test_command_partial(monkeypatch, platform):
    from kazma_gateway.agent_handler import swarm_dispatch as chat

    send = AsyncMock(return_value=True)
    monkeypatch.setattr(chat, "_send_swarm_reply", send)
    monkeypatch.setattr(chat, "_maybe_send_to_output_target", AsyncMock())
    monkeypatch.setattr("kazma_core.swarm.single_operator.swarm_refusal", lambda: None)
    msg = SimpleNamespace(platform=platform, context_metadata={"chat_id": "42"})
    result = TaskResult("id", "timeout", worker_results=[WorkerResult("w", "id", "timeout", "finding")],
                        metadata={"approval_wait_seconds": 5, "invoked_tools": ["write"]})
    engine = SimpleNamespace(dispatch=AsyncMock(return_value=result))
    for prompt, warning in [("Read this", "may already have changed"), ("اقرأ هذا", "غيّرت")]:
        await chat._dispatch_swarm_from_chat(msg, None, None, "t", engine, ["w"], prompt, "dispatch")
        expected = _delivery_message(engine.dispatch.await_args.args[0], result)[0]
        assert send.await_args.args[4] == expected
        assert warning in expected and "Final Aggregated Output" not in expected
    for rows in ([("a", "success", "step one"), ("b", "success", "step two"), ("c", "timeout", "")],
                 [("a", "timeout", "")]):
        engine.dispatch.return_value = TaskResult(
            "id", "timeout", error="Worker 'c' timed out", aggregated_output="step two" * (len(rows) > 1),
            worker_results=[WorkerResult(name, "id", status, text) for name, status, text in rows])
        await chat._dispatch_swarm_from_chat(msg, None, None, "t", engine, ["a", "c"], "Read this", "pipeline")
        said = send.await_args.args[4]
        assert ("Partial result" in said) == (len(rows) > 1)
        assert all(text in said for *_, text in rows)
        if len(rows) > 1:
            assert said.count("Worker 'c' timed out") == 1


@pytest.mark.parametrize("prompt,limit,changed", [("read", "time limit", "changed"), ("اقرأ", "المهلة", "غيّرت")])
def test_partial_without_a_limit(prompt, limit, changed):
    result = TaskResult("id", "partial", worker_results=[WorkerResult("w", "id", "success", "finding")])
    task = SwarmTask(prompt=prompt)
    said = _delivery_message(task, result)[0]
    assert "finding" in said and limit not in said and changed not in said
    result.metadata["execution_outcome"] = "unknown"
    assert changed in _delivery_message(task, result)[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "heading"), [
    ("timeout", "Partial result"), ("partial", "Partial result"), ("success", "Research Summary"),
])
async def test_partial_export(monkeypatch, status, heading):
    from kazma_ui.research_panel import routes

    task = SwarmTask(prompt="read")
    task.result = TaskResult(task.id, status, worker_results=[WorkerResult("w", "id", status, "finding")])
    monkeypatch.setattr(routes, "_find_task", lambda _: (None, task))
    generate = AsyncMock(return_value="Saved to: report.md")
    monkeypatch.setattr(routes, "_generate", generate)
    export = next(r.endpoint for r in routes.create_research_router().routes if r.name == "export_research")
    await export(task.id, {})
    assert generate.await_args.args[2][0] == {"heading": heading, "body": "finding"}
