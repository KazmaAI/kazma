"""Approval pauses only the owning dispatch's work budget."""

from __future__ import annotations

import asyncio
from time import perf_counter
from unittest.mock import AsyncMock, MagicMock

import pytest

from kazma_core.swarm import SwarmConfig, SwarmTask, TaskType, durable
from kazma_core.swarm.engine import _STOP_GRACE_S, WATCHDOG_MARGIN_S, SwarmEngine
from kazma_core.swarm.reliability import TimeoutGuard
from kazma_core.swarm.wait_clock import bind_deadline, waiting_for_card

from tests._work_clock import WorkClock


@pytest.mark.asyncio
async def test_dispatch_outlasts_its_limit_on_a_card(monkeypatch):
    engine = SwarmEngine(SwarmConfig(enabled=True, workers=[]))
    task = SwarmTask(prompt="test", type=TaskType.DISPATCH, workers=["a"], timeout=0.15)

    async def worker():
        async with asyncio.timeout(0.1) as timer:
            with bind_deadline(timer), waiting_for_card():
                await asyncio.sleep(0.25)
        return {"status": "success", "output": "answer"}

    async def dispatch(task, started, span):
        result = await TimeoutGuard(0.12).execute(worker)
        return engine._finalize_task(task, worker_results=[], status=result["status"],
                                     aggregated_output=result.get("output"), duration_seconds=perf_counter() - started)

    monkeypatch.setattr(engine, "_dispatch_inner", dispatch)
    result = await engine._run_admitted(task, perf_counter(), None)
    assert result.status == "success"
    assert result.aggregated_output == "answer"
    assert 0.23 <= result.metadata["approval_wait_seconds"] <= result.duration_seconds + 0.05


@pytest.mark.asyncio
async def test_watchdog_charges_only_work(monkeypatch):
    from kazma_core.swarm import engine as module
    from kazma_core.swarm.task import TaskStatus

    engine = SwarmEngine(SwarmConfig(enabled=True, workers=[]))
    task = SwarmTask(prompt="test", timeout=10)
    task.status = TaskStatus.RUNNING
    task.started_at = "2026-12-26T00:00:00+00:00"
    engine._active_tasks[task.id] = task
    loop = asyncio.get_running_loop()
    now = 1000.0
    monkeypatch.setattr(loop, "time", lambda: now)
    monkeypatch.setattr(module, "_steady_clock", lambda: now)
    engine._steady_starts[task.id] = (task.started_at, now)
    reaped = []

    async def dispatch(task, started, span):
        nonlocal now
        with waiting_for_card():
            now += 100
            reaped.append(engine.reap_stale_tasks())
        now += 10 + WATCHDOG_MARGIN_S
        reaped.append(engine.reap_stale_tasks())
        now += 1
        reaped.append(engine.reap_stale_tasks())
        return task.result

    monkeypatch.setattr(engine, "_dispatch_inner", dispatch)
    result = await engine._run_admitted(task, perf_counter(), None)
    assert reaped == [0, 0, 1]
    assert result.status == "timeout"
    assert result.metadata["approval_wait_seconds"] == 100


@pytest.mark.asyncio
async def test_work_after_card_still_times_out():
    async def worker():
        with waiting_for_card():
            await asyncio.sleep(0.08)
        await asyncio.sleep(0.12)
        return {"status": "success"}

    async with asyncio.timeout(1) as timer:
        with bind_deadline(timer):
            assert (await TimeoutGuard(0.05).execute(worker))["status"] == "timeout"


@pytest.mark.asyncio
@pytest.mark.parametrize("wait", [0, 350])
@pytest.mark.parametrize("start", [0.1, 146.4, 1000.1, 123456.789])
async def test_temporal_stops_at_work_limit(monkeypatch, wait, start):
    import sys
    from types import SimpleNamespace

    task = SwarmTask(prompt="test", timeout=10)
    limits = durable.activity_timeouts(task)

    work = 10 + WATCHDOG_MARGIN_S + _STOP_GRACE_S + durable.BACKSTOP_AFTER_S
    loop = asyncio.get_running_loop()
    now = start
    monkeypatch.setattr(loop, "time", lambda: now)
    engine = SimpleNamespace(_interrupts={}, approval_wait_seconds=lambda _: min(wait, now - start))
    entry = SimpleNamespace(task=task, engine=engine, body=MagicMock())
    entry.body.done.return_value = False
    monkeypatch.setitem(sys.modules, "temporalio", SimpleNamespace(activity=MagicMock()))
    sleeps = []

    async def advance(seconds):
        nonlocal now
        sleeps.append(seconds)
        assert len(sleeps) <= 3
        now += seconds + (wait if len(sleeps) == 1 else 0)

    monkeypatch.setattr(durable, "HEARTBEAT_EVERY_S", work * 0.75)
    monkeypatch.setattr(asyncio, "sleep", advance)
    assert limits["start_to_close"] >= work + wait
    await durable._heartbeat(entry, start)
    assert sleeps == pytest.approx([work * 0.75, work * 0.25])
    assert now - start == pytest.approx(work + wait)
    entry.body.cancel.assert_called_once()
    assert engine._interrupts[task.id][0] == "timeout"


@pytest.mark.asyncio
async def test_child_and_nested_cards_do_not_double_credit(monkeypatch):
    loop = asyncio.get_running_loop()
    now = 1000.0
    monkeypatch.setattr(loop, "time", lambda: now)

    async def child():
        nonlocal now
        with waiting_for_card():
            now += 1

    async with asyncio.timeout(10) as timer:
        with bind_deadline(timer) as clock:
            deadline = timer.when()
            await asyncio.gather(child())
            assert timer.when() == deadline
            assert clock.seconds() == 0
            with waiting_for_card():
                now += 2
                with waiting_for_card():
                    now += 3
            with waiting_for_card():
                now += 4
            assert timer.when() == deadline + 9
            assert clock.seconds() == 9


@pytest.mark.asyncio
async def test_broadcast_keeps_answer_when_card_goes_unanswered(monkeypatch):
    from kazma_core.swarm import engine as module
    from kazma_core.swarm.config import WorkerConfig

    monkeypatch.setenv("KAZMA_SHARED_BREAKERS", "0")
    monkeypatch.setattr("kazma_core.swarm.worker_dispatch._index_worker_l4_memory", AsyncMock())
    monkeypatch.setattr(module, "WATCHDOG_MARGIN_S", 0.3)
    engine = SwarmEngine(SwarmConfig(enabled=True, workers=[]))
    fast = engine.add_worker(WorkerConfig(name="fast", type="in_process"))
    slow = engine.add_worker(WorkerConfig(name="slow", type="in_process"))
    # The 0.3 s counts once both bodies run, not during the breaker-store hop.
    clock, arrived = WorkClock(monkeypatch), set()

    def note(name: str) -> None:
        arrived.add(name)
        if arrived == {"fast", "slow"}:
            clock.run()

    async def fast_dispatch(*args, **kwargs):
        note("fast")
        return {"worker": "fast", "status": "success", "output": "answer"}

    fast.dispatch = fast_dispatch
    task = SwarmTask(prompt="test", workers=["fast", "slow"], timeout=0.3)
    opened = asyncio.Event()

    async def wait(*args, **kwargs):
        note("slow")
        with waiting_for_card():
            opened.set()
            await asyncio.Event().wait()

    slow.dispatch = wait

    async def watchdog():
        await opened.wait()
        await asyncio.sleep(0.65)
        engine.reap_stale_tasks()

    async with asyncio.timeout(3):
        result, _ = await asyncio.gather(engine.broadcast(task), watchdog())
    assert result.status == "partial"
    first, second = result.worker_results
    assert first.status == "success" and first.output == "answer"
    assert second.status == "timeout"
