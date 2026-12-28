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

RAW = r"denied C:\Users\Fake\vault.key https://example.invalid/?api_key=madeup42 /home/fake/private"
ENDINGS = ("failed", "partial", "timeout", "cancelled")


@pytest.mark.asyncio
@pytest.mark.parametrize("prefixed", [False, True])
@pytest.mark.parametrize("status", (*ENDINGS, "success", "partial_without_error"))
async def test_handover(monkeypatch, status, prefixed):
    reason = None if status in ("success", "partial_without_error") else "lost connection"
    status = status.removesuffix("_without_error")
    task = SwarmTask(prompt="Read this", workers=["reader"])
    task.status = "completed" if status in ("success", "partial") else status
    output = "start" + "x" * 4100 + "end"
    error = RAW if prefixed and status == "failed" else reason
    task.result = TaskResult(task.id, status, error=error, aggregated_output=(error + "\n" if error and prefixed else "") + output)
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
        if error == RAW:
            assert not any(x in text for x in ("madeup42", "Users", "/home"))
            reason = "denied"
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
    assert ("Why: offline" if label.isascii() else "السبب: offline") in text
    if status == "cancelled":
        assert ("was cancelled" if label.isascii() else "أُلغيت") in text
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
    assert ("failed" if words.isascii() else "فشل") in text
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
    if len(rows) > 1:
        assert "✅ **a**: step one done" in text and "❌ **b**: page seven" in text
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


@pytest.mark.parametrize("report", ["1200", "[alice] 12\n\n[bob_2.x] yes", "12\n\nyes"])
def test_steps(report):
    rows = [WorkerResult(name, "id", state, body) for name, state, body in
            [("alice", "success", "12"), ("bob_2.x", "success", "yes"), ("bob_2.x", "partial", "yes"),
             ("@bad*\n<" + "x" * 900, "timeout", "last"), ("d", "error", "rent")]]
    rows[0].duration_seconds, rows[0].tokens_used = 2.25, 37
    result = TaskResult("id", "partial", rows, aggregated_output=report, error="rent")
    text, _ = delivery._delivery_message(SwarmTask(prompt="Read"), result)
    assert "2.25" in text and "37" in text
    assert text.index("**alice**: 12") < text.index("**bob_2.x**: yes") < text.index("last")
    assert text.count("yes") == text.count("**bob_2.x**") == 2 and text.count("rent") == 1
    assert ("Summary" in text) == (report == "1200") and text.count("**alice**") == 1
    assert text.count("12\n") == 1 and text.count("**bad") == 1
    assert "@" not in text and "bad*" not in text and "<" not in text and len(text) < 500


@pytest.mark.parametrize("reason", [RAW, "rent", "Worker 'bob' timed out after 300s.", "Task timed out.", ""])
def test_reason(reason):
    result = TaskResult("id", "timeout", error=reason, aggregated_output="rent is high")
    text, _ = delivery._delivery_message(SwarmTask(prompt="اقرأ التقرير"), result)
    assert "rent is high" in text and not any(x in text for x in ("madeup42", "Users", "/home", "timed out"))
    if "bob" in reason:
        assert "bob" in text and "5 دقائق" in text
    elif reason in ("rent", RAW):
        assert "السبب: " + reason.split()[0] in text
    else:
        assert "السبب:" not in text


@pytest.mark.parametrize("prompt", ["Read this", "اقرأ التقرير"])
def test_only_one_worker_has_text(prompt):
    late = "Worker '{}' timed out after 120s. Tools that change things had already run (x): not retried; inspect their effects."
    rows = [WorkerResult("alice", "id", "success", "Paris: 100")] + [
        WorkerResult(name, "id", "timeout", "", error=late.format(name)) for name in ("bob", "carol")]
    result = TaskResult("id", "partial", rows, error="; ".join(r.error for r in rows if r.error))
    text, _ = delivery._delivery_message(SwarmTask(prompt=prompt), result)
    assert "✅ **alice**: Paris: 100" in text and "0.00" not in text and "Tokens" not in text
    assert text.count("bob") == text.count("carol") == 2 and "⏱️ **bob**" in text
    assert (text.count("دقيقتين") == 2 and "retried" not in text) if prompt != "Read this" else "2 minutes" in text
    rows[1].error, rows[2].error, result.error = "rate limit", RAW, None
    text, _ = delivery._delivery_message(SwarmTask(prompt=prompt), result)
    assert "**bob**: rate limit" in text and "**carol**: denied" in text and "madeup42" not in text


@pytest.mark.parametrize("n", [1, 5])
def test_long_reason(n):
    rows = [WorkerResult(str(i), "id", "error", "", error="offline") for i in range(n)]
    result = TaskResult("id", "failed", rows, error="a " * 400, aggregated_output="finding")
    text, _ = delivery._delivery_message(SwarmTask(prompt=""), result)
    assert "Why: " + ("a " * 300).rstrip() + "…" in text
    assert "Why: a" in text and "السبب: a" in text and "finding" in text
    if n > 1:
        assert "Failed workers: 5" in text


@pytest.mark.parametrize("reason,word", [("Cancelled by user", "المستخدم"), ("Stopped: Kazma shut down.", "كاظمه")])
def test_cancel_details(reason, word):
    task = SwarmTask(prompt="اقرأ التقرير")
    result = TaskResult("id", "cancelled", error=reason)
    text, _ = delivery._delivery_message(task, result)
    assert "أُلغيت" in text and word in text and reason not in text
    assert "مهلة البوابة" in delivery.gateway_timeout(task.prompt, 300, False)
