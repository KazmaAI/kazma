"""Stopped swarm findings survive both chat handovers and direct commands."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kazma_core.agent.tool_builtins.system import register_system_tools
from kazma_core.agent.tool_registry import LocalToolRegistry
from kazma_core.safety.prompt_fence import fence_spans
from kazma_core.swarm import chat_delivery as delivery
from kazma_core.swarm.task import SwarmTask, TaskResult, WorkerResult

ENDINGS = ("failed", "partial", "timeout", "cancelled")


@pytest.mark.asyncio
@pytest.mark.parametrize("status", (*ENDINGS, "success", "partial_without_error"))
async def test_handover(monkeypatch, status):
    reason = None if status in ("success", "partial_without_error") else "lost connection"
    status = status.removesuffix("_without_error")
    task = SwarmTask(prompt="Read this", workers=["reader"])
    task.status = "completed" if status in ("success", "partial") else status
    output = "start" + "x" * 4100 + "end"
    task.result = TaskResult(task.id, status, error=reason, aggregated_output=output)
    engine = SimpleNamespace(get_active_task=lambda _: task)
    monkeypatch.setattr("kazma_core.swarm.get_swarm_engine", lambda: engine)
    monkeypatch.setattr("kazma_core.swarm.single_operator.swarm_refusal", lambda: None)
    monkeypatch.setattr("kazma_core.swarm.single_operator.task_of_this_space", lambda _: True)
    handed = []
    monkeypatch.setattr(delivery, "note_result_handed", handed.append)
    reg = LocalToolRegistry(include_builtins=False)
    register_system_tools(reg)
    answer = await reg.execute("check_swarm_task", {"task_id": task.id, "wait_seconds": 0})
    text = answer["content"]
    assert handed == [task.id]
    ((start, _, left, right),) = fence_spans(text)
    assert output in text[left:right], "missing full findings inside worker fence"
    assert "swarm_worker:reader" in text
    if reason:
        assert text.startswith(f"Task {task.id} failed:")
        assert "partial" in text[:start].lower()
        assert reason in text[left:right] and text.count(reason) == 1
    elif status == "partial":
        assert text.startswith(f"Task {task.id} completed.")
        assert "partial" in text[:start].lower()
    else:
        assert text[:start] == f"Task {task.id} completed.\nCost: $0.0000\nDuration: 0.0s\n\n"


@pytest.mark.parametrize("status", ENDINGS)
@pytest.mark.parametrize("long", [False, True])
@pytest.mark.parametrize("prompt,label", [("Read this", "Partial result"), ("اقرأ هذا", "نتيجة جزئية")])
def test_delivery(status, long, prompt, label):
    task = SwarmTask(prompt=prompt)
    finding = "page seven" + ("x" * 4000 if long else "")
    result = TaskResult(task.id, status, error="offline", aggregated_output="offline\n" + finding)
    text, file = delivery._delivery_message(task, result)
    assert label in text and "without a result" not in text
    assert text.count("offline") == text.count("page seven") == 1
    if long:
        assert finding in file["data"].decode()
        assert ("attached" if label.isascii() else "الملف المرفق") in text
    else:
        assert file is None and finding in text


@pytest.mark.parametrize("prompt,words", [("Read this", "without a result"), ("اقرأ هذا", "دون نتيجة")])
def test_no_findings(prompt, words):
    task = SwarmTask(prompt=prompt)
    result = TaskResult(task.id, "failed", error="offline")
    text, file = delivery._delivery_message(task, result)
    assert words in text and "offline" in text and file is None


def test_finished():
    task = SwarmTask(prompt="Read")
    result = TaskResult(task.id, "success", aggregated_output="report", duration_seconds=120)
    assert delivery._delivery_message(task, result) == (f"Swarm task {task.id} finished (2 min).\n\nreport", None)


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["discord", "telegram", "slack", "whatsapp"])
@pytest.mark.parametrize("pattern", ["pipeline", "consult", "fanout", "dispatch"])
async def test_command(monkeypatch, platform, pattern):
    from kazma_gateway.agent_handler import swarm_dispatch as chat

    send = AsyncMock(return_value=True)
    monkeypatch.setattr(chat, "_send_swarm_reply", send)
    monkeypatch.setattr(chat, "_maybe_send_to_output_target", AsyncMock())
    monkeypatch.setattr("kazma_core.swarm.single_operator.swarm_refusal", lambda: None)
    msg = SimpleNamespace(platform=platform, context_metadata={"chat_id": "42"})
    rows = [WorkerResult("a", "id", "success", "step one done"),
            WorkerResult("b", "id", "error", "page seven", error="offline")]
    if pattern == "dispatch":
        rows = rows[1:]
    result = TaskResult("id", "failed", worker_results=rows, error="offline",
                        aggregated_output="step one done" if pattern == "pipeline" else None)
    engine = SimpleNamespace(dispatch=AsyncMock(return_value=result))
    await chat._dispatch_swarm_from_chat(msg, None, None, "t", engine, [r.worker for r in rows], "Read", pattern)
    text = send.await_args.args[4]
    assert text.count("offline") == text.count("page seven") == 1
    assert "Partial result" in text
    assert text.count("step one done") == len(rows) - 1
    assert text == delivery._delivery_message(engine.dispatch.await_args.args[0], result)[0]


def test_error_status_with_synthesized_findings():
    task = SwarmTask(prompt="Read")
    result = TaskResult(task.id, "error", synthesized_output="page seven", error="offline")
    text, file = delivery._delivery_message(task, result)
    assert file is None and "Partial result" in text
    assert text.count("offline") == text.count("page seven") == 1


def test_pipeline_reason_in_last_step():
    task = SwarmTask(prompt="Read")
    rows = [WorkerResult("a", "id", "success", "step one"),
            WorkerResult("b", "id", "error", "offline\npage seven", error="offline")]
    result = TaskResult(task.id, "partial", worker_results=rows, aggregated_output="step one", error="offline")
    text, _ = delivery._delivery_message(task, result)
    assert text.count("offline") == text.count("page seven") == text.count("step one") == 1
