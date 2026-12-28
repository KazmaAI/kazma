"""A worker saves the last part of its active time for one answer."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_core.llm_provider import LLMResponse, ToolCall
from kazma_core.swarm.dispatch_helpers import step_findings
from kazma_core.swarm.wait_clock import bind_deadline, waiting_for_card
from kazma_core.swarm.worker import InProcessWorker


def _reply(text, count=0):
    calls = [ToolCall(id=str(i), name="file_read", arguments={"path": str(i)}) for i in range(count)]
    return LLMResponse(content=text, tool_calls=calls, finish_reason="tool_calls" if calls else "stop",
                       usage={"prompt_tokens": 5})


@pytest.fixture
def worker(monkeypatch):
    monkeypatch.setattr("kazma_core.model_registry.get_model_registry", Mock())
    monkeypatch.setattr("kazma_core.ide.env_context._build_env_context_sync", Mock(return_value=""))
    monkeypatch.setattr("kazma_core.swarm.worker.worker_iteration_budget", lambda: 3)
    registry = Mock()
    registry.get_tool_definitions.return_value = [{"type": "function", "function": {"name": "file_read"}}]
    registry.execute = AsyncMock(return_value={"content": "evidence"})
    monkeypatch.setattr("kazma_core.agent.tool_registry.get_tool_registry", lambda: registry)
    chat = AsyncMock()
    monkeypatch.setattr("kazma_core.agent.resilient_chat.resilient_chat", chat)
    return InProcessWorker(name="reader", provider="fake"), chat, registry.execute


@pytest.mark.asyncio
@pytest.mark.parametrize(("prompt", "mark"), [("Read the report", "time"), ("اقرأ التقرير", "الوقت")])
@pytest.mark.parametrize("count", [1, 2])
async def test_stop_between_tools(worker, prompt, mark, count):
    reader, chat, tool = worker
    chat.side_effect = [_reply("notes", count), _reply("answer")]
    async with asyncio.timeout(60) as timer, asyncio.timeout(120) as inner:
        with bind_deadline(timer), bind_deadline(inner):
            async def first(*args, **kwargs):
                timer.reschedule(asyncio.get_running_loop().time() + 5)
                return {"content": "evidence"}

            tool.side_effect = first
            result = await reader.dispatch(prompt)
    assert tool.await_count == 1
    assert chat.await_count == 2
    final = chat.await_args.kwargs
    assert final["tools"] is None and final["label"].endswith(":final")
    assert final["iteration"] == 2 and final["max_attempts"] == 1
    assert not final["frozen_failover"].clients
    assert final["messages"][-2]["content"] == "evidence"
    assert len(final["messages"][-3]["tool_calls"]) == 1
    from kazma_core.swarm.chat_delivery import partial_message
    from kazma_core.swarm.task import SwarmTask, TaskResult, WorkerResult

    assert result["output"] == "answer" and result["stopped_early"]
    saved = WorkerResult.from_json(WorkerResult.from_dict(result).to_json())
    task = SwarmTask(prompt=prompt)
    partial = TaskResult(task_id=task.id, status="partial", worker_results=[saved])
    assert mark in partial_message(task, partial)
    assert result["tokens_used"] == 10 and result["status"] == "success"


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [None, 10])
async def test_normal_finish(worker, limit):
    reader, chat, tool = worker
    chat.side_effect = [_reply("notes", 1), _reply("ordinary")]
    async with asyncio.timeout(limit) as timer:
        with bind_deadline(timer):
            with waiting_for_card():
                assert timer.when() is None
            result = await reader.dispatch("Read the report")
    tool.assert_awaited_once()
    assert chat.await_count == 2 and chat.await_args.kwargs["tools"]
    assert result["output"] == "ordinary"


@pytest.mark.asyncio
async def test_final_call_interrupted(worker):
    reader, chat, tool = worker
    with step_findings() as findings, pytest.raises(TimeoutError):
        async with asyncio.timeout(60) as timer:
            with bind_deadline(timer):
                async def respond(*args, **kwargs):
                    now = asyncio.get_running_loop().time()
                    if chat.await_count == 1:
                        timer.reschedule(now + 5)
                        return _reply("saved", 1)
                    timer.reschedule(now)
                    await asyncio.sleep(0.1)
                    return _reply("late")

                chat.side_effect = respond
                await reader.dispatch("Read the report")
    tool.assert_not_awaited()
    assert chat.await_count == 2 and chat.await_args.kwargs["tools"] is None
    assert findings.results("reader")[0].output == "saved"


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", [RuntimeError("402"), RuntimeError("503"), _reply("  ")])
async def test_failed_final_keeps_notes(worker, ending):
    reader, chat, tool = worker
    async with asyncio.timeout(60) as timer:
        with bind_deadline(timer):
            async def respond(*args, **kwargs):
                n = chat.await_count
                if n == 4:
                    if isinstance(ending, Exception):
                        raise ending
                    return ending
                if n == 3:
                    timer.reschedule(asyncio.get_running_loop().time() + 5)
                return _reply(f"finding {n}", 1)

            chat.side_effect = respond
            result = await reader.dispatch("Read")
    assert result["status"] == "error"
    assert result["output"] == "finding 1\n\nfinding 2\n\nfinding 3"
    assert result["error"] and chat.await_count == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("notes", ["saving", "", "  "])
async def test_first_round_inside_reserve(worker, notes):
    reader, chat, tool = worker
    chat.side_effect = [_reply(notes, 1), _reply('{"price": 5}')]
    async with asyncio.timeout(60) as timer:
        with bind_deadline(timer):
            timer.reschedule(asyncio.get_running_loop().time() + 5)
            result = await reader.dispatch("Read")
    assert chat.await_args_list[0].kwargs["tools"]
    tool.assert_not_awaited()
    messages = chat.await_args.kwargs["messages"]
    assert [m for m in messages if m["role"] == "assistant"] == (
        [{"role": "assistant", "content": notes}] if notes.strip() else [])
    assert "did not run" in messages[-1]["content"] and "short" in messages[-1]["content"]
    assert result["output"] == '{"price": 5}'


@pytest.mark.asyncio
async def test_rounds_only(worker):
    reader, chat, _ = worker
    chat.side_effect = [_reply("note", 1)] * 3 + [_reply("report")]
    result = await reader.dispatch("Read")
    final = chat.await_args.kwargs
    assert final["max_attempts"] == 3 and final.get("frozen_failover") is None
    assert "full report" in final["messages"][-1]["content"]
    assert not result["stopped_early"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("limit", "reserve"), [(60, 12), (600, 30)])
async def test_reserve(limit, reserve):
    from kazma_core.swarm.wait_clock import time_to_answer

    async with asyncio.timeout(limit) as timer:
        with bind_deadline(timer):
            now = asyncio.get_running_loop().time()
            timer.reschedule(now + reserve + 1)
            assert not time_to_answer()
            timer.reschedule(now + reserve - 1)
            assert time_to_answer()


@pytest.mark.asyncio
@pytest.mark.parametrize("backup", [False, True])
async def test_engine_records_partial(worker, monkeypatch, backup):
    monkeypatch.setattr("kazma_core.swarm.worker_dispatch._index_worker_l4_memory", AsyncMock())
    from kazma_core.swarm import SwarmConfig, SwarmTask
    from kazma_core.swarm.engine import SwarmEngine
    from kazma_core.swarm.wait_clock import current_clock

    reader, chat, tool = worker
    engine = SwarmEngine(SwarmConfig(enabled=True, workers=[]))
    engine._workers["reader"] = reader

    async def first(*args, **kwargs):
        current_clock().timers[1].reschedule(asyncio.get_running_loop().time() + 5)
        return {"content": "evidence"}

    tool.side_effect = first
    answer = '{"price": 5}'
    engine._workers["backup"] = InProcessWorker(name="backup", provider="fake")
    chat.side_effect = [_reply("notes", 1), *([RuntimeError("402")] if backup else []), _reply(answer)]
    result = await engine.dispatch(SwarmTask(
        prompt="Read", workers=["reader"], timeout=60, fallback_chain=["backup"],
        validation_schema={"type": "object", "required": ["price"]},
    ))
    assert result.aggregated_output == answer
    if backup:
        assert result.status == "success" and chat.await_count == 3
        assert chat.await_args.kwargs["tools"]
    else:
        assert result.status == result.metadata["result_status"] == "partial"


@pytest.mark.asyncio
@pytest.mark.parametrize(("pattern", "expected"), [
    ("conditional", "success"), ("first_valid", "success"), ("vote", "partial"), ("collect", "partial"),
])
async def test_answer_contributors(monkeypatch, pattern, expected):
    from kazma_core.swarm import SwarmConfig, SwarmTask
    from kazma_core.swarm.chat_delivery import stopped_findings
    from kazma_core.swarm.engine import SwarmEngine
    from kazma_core.swarm.task import TaskType

    monkeypatch.setattr("kazma_core.swarm.worker_dispatch._index_worker_l4_memory", AsyncMock())
    engine = SwarmEngine(SwarmConfig(enabled=True, workers=[]))
    routing = pattern == "conditional"
    for name, answer in [("one", "yes"), ("two", "no"), ("three", "yes")]:
        reader = InProcessWorker(name=name, provider="fake")
        reader.dispatch = AsyncMock(return_value={
            "worker": name, "output": answer, "status": "success",
            "stopped_early": name == ("one" if routing else "three"),
        })
        engine._workers[name] = reader
    task = SwarmTask(
        prompt="Choose", workers=["one"] if routing else list(engine._workers),
        type=TaskType.CONDITIONAL if routing else TaskType.FAN_OUT,
        metadata={"routes": {"yes": "two"}} if routing else {},
        aggregation="collect" if routing else pattern,
    )
    result = await engine.dispatch(task)
    assert result.status == expected
    if pattern == "collect":  # no combined answer: every worker's own one is said
        said = stopped_findings(result)
        assert all(f"**{name}**: {text}" in said for name, text in [("one", "yes"), ("two", "no"), ("three", "yes")])
        return
    assert result.aggregated_output == ("no" if routing else "yes")
    # The answer alone, not a list of steps: nothing of this run is missing.
    assert stopped_findings(result) == ("yes" if expected == "partial" else "")
    if pattern == "vote":
        assert result.metadata["vote_tally"] == {"yes": 2, "no": 1}
