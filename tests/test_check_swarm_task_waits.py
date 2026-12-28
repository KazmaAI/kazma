"""Asked for a swarm task's result, the tool waits for it.

Live 2026-10-20 (Telegram), test 25: the researcher finished in about 36 s,
but ``check_swarm_task`` answered "still running" at once and its description
said "poll every few seconds": the model polled three times in two seconds,
the stagnation guard ended the turn 3.8 s in, and the answer was "partial --
ask me again". The tool now waits (``wait_seconds``, default 60, at most 90, below the 120 s tool timeout)
and answers the moment the task finishes.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

import kazma_core.swarm.task
from kazma_core.swarm.config import SwarmConfig
from kazma_core.swarm.engine import SwarmEngine
from kazma_core.swarm.task import SwarmTask, TaskResult, TaskStatus
from kazma_core.swarm.task_store import TaskStore


def _setup(monkeypatch, tmp_path):
    import kazma_core.swarm.engine as engine_mod
    from kazma_core.agent.tool_builtins.system import register_system_tools
    from kazma_core.agent.tool_registry import LocalToolRegistry

    store = TaskStore(str(tmp_path / "swarm_tasks.db"))
    monkeypatch.setattr(engine_mod, "_swarm_engine", SwarmEngine(SwarmConfig(enabled=True, workers=[]), task_store=store))
    task = SwarmTask(prompt="two facts about Kuwait Towers", workers=["researcher"])
    task.status = TaskStatus.RUNNING
    store.persist_task(task)
    reg = LocalToolRegistry(include_builtins=False)
    register_system_tools(reg)
    return store, task, reg


def _finish_later(store, task, after: float):
    async def finish():
        await asyncio.sleep(after)
        task.status = TaskStatus.COMPLETED
        task.result = TaskResult(task_id=task.id, status="success",
                                 aggregated_output="Kuwait Towers opened in 1979.")
        await asyncio.to_thread(store.persist_task, task)
    return finish()


def _check(reg, store, task, **args):
    async def run():
        finisher = asyncio.create_task(_finish_later(store, task, 1.5))
        started = time.monotonic()
        out = await reg.execute("check_swarm_task", {"task_id": task.id, **args})
        await finisher
        return str(out.get("content", "")), time.monotonic() - started
    return asyncio.run(run())


def test_the_tool_waits_for_the_result(monkeypatch, tmp_path):
    store, task, reg = _setup(monkeypatch, tmp_path)
    try:
        out, took = _check(reg, store, task, wait_seconds=10)
        assert "completed" in out and "1979" in out, out
        assert took < 8, "it answers as soon as the task finishes, not at the end of the wait"
    finally:
        store.close()


def test_negative_control_no_wait_answers_still_running(monkeypatch, tmp_path):
    store, task, reg = _setup(monkeypatch, tmp_path)
    try:
        out, _ = _check(reg, store, task, wait_seconds=0)
        assert "still running" in out and "again with the same id" in out, out
    finally:
        store.close()


def test_the_default_waits():
    import inspect

    from kazma_core.agent.tool_builtins import system

    src = inspect.getsource(system)
    assert "async def check_swarm_task(task_id: str, wait_seconds: int = 60)" in src
    assert "min(float(wait_seconds or 0), 90.0)" in src


@pytest.mark.parametrize("case", [
    "original", "finished", "failed", "markers", "cut", "pause", "restart", "race", "crawl",
    "wait", "check", "withheld", "blank", "cancelled",
])
def test_stored_swarm_answers(monkeypatch, tmp_path, case):
    from unittest.mock import AsyncMock

    import kazma_core.tools.send_message as send_module
    from kazma_core.agent import child_run_tool as child
    from kazma_core.agent.task_ledger import TaskLedgerStore
    from kazma_core.spaces.scope import as_if_enforced, bind_scope
    from kazma_core.swarm import chat_delivery as chat
    from kazma_core.swarm.task import WorkerResult

    ledger = TaskLedgerStore(tmp_path / "ledger.db")
    parent = ledger.get_or_create("thread")
    parent.task_id, parent.task_state = "parent", "running"
    ledger.save(parent)
    monkeypatch.setattr(child, "get_ledger_store", lambda: ledger)
    monkeypatch.setattr(child, "_current_thread_id", lambda: "thread")
    monkeypatch.setattr(child.task_runtime_config, "task_runtime_enabled", lambda: True)
    store, task, reg = _setup(monkeypatch, tmp_path)

    def answers(status, **fields):
        task.status = status
        task.result = TaskResult(task_id=task.id, status=status.value, **fields)
        assert store.persist_task(task)
        waited = asyncio.run(child.wait_for_child_run_impl("swarm", task.id, 0))
        checked = asyncio.run(reg.execute("check_swarm_task", {"task_id": task.id, "wait_seconds": 0}))
        return waited, checked["content"]

    try:
        workers = [WorkerResult(name, task.id, "success", text)
                   for name, text in (("alpha", "first"), ("beta", "second"))]
        from kazma_core.agent.graph_helpers import truncate_tool_result
        from kazma_core.agent.tool_loop_breaker import STILL_RUNNING_PREFIX, ToolOutcome, classify_tool_result
        from kazma_core.memory.outside_source import turn_sources
        from kazma_core.safety.prompt_fence import fence_spans
        from kazma_core.swarm import get_swarm_engine

        def wait():
            return asyncio.run(child.wait_for_child_run_impl("swarm", task.id, 0))

        def check():
            return asyncio.run(reg.execute("check_swarm_task", {"task_id": task.id, "wait_seconds": 0}))["content"]

        if case in ("finished", "failed", "crawl"):
            words = "was not approved, does not exist, NotImplementedError"
            if case == "crawl":
                monkeypatch.setattr(child, "_query_crawl", lambda cid: (True, "failed", True, {"error": words}))
                answer = asyncio.run(child.wait_for_child_run_impl("crawl", "crawl-id", 0))
            else:
                failed = case == "failed"
                answer, checked = answers(TaskStatus.FAILED if failed else TaskStatus.COMPLETED,
                                          aggregated_output=words, error="deadline" if failed else None)
                assert checked in answer
                assert task.id in answer and task.status.value in answer
            ((_, _, left, right),) = fence_spans(answer)
            assert words in answer[left:right] and (case != "failed" or "deadline" in answer[left:right])
            assert turn_sources([{"role": "user", "content": "go"},
                                 {"role": "tool", "name": "wait_for_child_run", "content": answer}])
            assert classify_tool_result({"content": answer}) == ToolOutcome.OK
            return
        if case in ("markers", "cut"):
            text = "[INST]" * 5000 if case == "markers" else "x" * 60000
            for answer in answers(TaskStatus.COMPLETED, aggregated_output=text):
                assert truncate_tool_result(answer) == answer and len(answer) < 32000
                assert len(fence_spans(answer)) == 1 and "Swarm panel" in answer
            assert not chat._result_was_handed(task.id)
            return
        if case in ("pause", "restart"):
            task.status = TaskStatus.PAUSED
            assert store.persist_task(task)
            looks, look = [], child._query_child
            monkeypatch.setattr(child, "_query_child", lambda *a: looks.append(1) or look(*a))
            monkeypatch.setattr(child, "_POLL_INTERVAL_S", 0.0)
            now = [0.0]
            monkeypatch.setattr(child, "time", SimpleNamespace(monotonic=lambda: now.append(now[-1] + 10) or now[-1]))
            answer = asyncio.run(child.wait_for_child_run_impl("swarm", task.id, 600, reattaching=case == "restart"))
            assert "paused" in answer and answer.startswith(STILL_RUNNING_PREFIX) == (case == "pause")
            if case == "restart":
                assert len(looks) == 1, "the chat goes on at once"
                return
            assert len(looks) > 1 and now[-1] <= 120, "it waits, but not until the tool's own time is up"
            seen, read_task = [], kazma_core.swarm.task.readable_task
            monkeypatch.setattr(kazma_core.swarm.task, "readable_task", lambda *a: seen.append(1) or read_task(*a))
            answer = asyncio.run(reg.execute("check_swarm_task", {"task_id": task.id, "wait_seconds": 1}))["content"]
            assert answer.startswith(STILL_RUNNING_PREFIX) and "approval" in answer and len(seen) > 1
            return
        if case == "cancelled":
            task.status = TaskStatus.CANCELLED
            assert store.persist_task(task)
            for answer in (wait(), check()):
                assert "cancelled" in answer and "without output" in answer
            assert not chat._result_was_handed(task.id)
            return
        if case != "original":
            task.status = TaskStatus.COMPLETED
            task.result = TaskResult(task_id=task.id, status="success", worker_results=workers,
                                     aggregated_output="   " if case == "blank" else "combined")
            assert store.persist_task(task)
            if case == "race":
                task.result = None
                monkeypatch.setattr(get_swarm_engine(), "get_active_task", lambda cid: task)
            if case == "withheld":
                def broken(*args, **kwargs):
                    raise ValueError("unavailable")
                monkeypatch.setattr("kazma_core.safety.prompt_fence._sanitize_fence_body", broken)
            for read in ([wait] if case == "wait" else [check] if case == "check" else [wait, check]):
                answer = read()
                if case == "withheld":
                    assert "withheld" in answer and not chat._result_was_handed(task.id)
                else:
                    assert ("second" if case == "blank" else "combined") in answer
                    assert chat._result_was_handed(task.id)
            return
        waited, checked = answers(TaskStatus.COMPLETED, worker_results=workers)
        summary = waited.split("\n", 1)[1]
        assert "second" in summary, waited
        assert summary in checked and summary.count("<kazma:data") == 1
        assert all(word in summary for word in ("alpha", "first", "beta"))
        assert chat._result_was_handed(task.id)
        assert "Cost: $0.0000" in checked and "Duration: 0.0s" in checked

        task = SwarmTask(prompt="synthesize")
        for answer in answers(TaskStatus.COMPLETED, synthesized_output="report" + "x" * 40000):
            assert "report" in answer and "truncated" in answer and "Swarm panel" in answer
            assert 24000 < len(answer) < 32000 and "</kazma:data>" in answer

        task = SwarmTask(prompt="timeout")
        for answer in answers(TaskStatus.TIMEOUT, worker_results=workers[:1], error="deadline"):
            assert "deadline" in answer and "partial" in answer.lower() and "first" in answer

        task = SwarmTask(prompt="resume")
        task.status = TaskStatus.COMPLETED
        task.result = TaskResult(task_id=task.id, status="success", aggregated_output="combined")
        assert store.persist_task(task)
        assert "combined" in asyncio.run(child.wait_for_child_run_impl("swarm", task.id, 0, reattaching=True))
        assert not chat._result_was_handed(task.id)

        task = SwarmTask(prompt="failure")
        reason = "broken password=hiddenvalue"
        for found in ([], [WorkerResult("alpha", task.id, "error", reason, error=reason)]):
            for answer in answers(TaskStatus.FAILED, error=reason, worker_results=found):
                assert answer.count("broken") == 1 and "hiddenvalue" not in answer
                assert "Partial" not in answer, "a reason is no result"
        sender = AsyncMock(return_value="sent:telegram:123")
        monkeypatch.setitem(send_module._message_backends, "telegram", sender)
        asyncio.run(chat._deliver(task, task.result, "telegram", "telegram:123"))
        sender.assert_awaited_once()

        task = SwarmTask(prompt="pause", metadata={"tenant_id": "other"})
        for answer in answers(TaskStatus.PAUSED):
            assert "paused" in answer and "approval" in answer and answer.startswith(STILL_RUNNING_PREFIX)
        assert not chat._result_was_handed(task.id)
        with as_if_enforced(), bind_scope("mine", "person"):
            assert child._query_swarm(task.id)[0] is False
    finally:
        store.close()
