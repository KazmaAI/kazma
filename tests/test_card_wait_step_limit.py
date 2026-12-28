"""Approval time belongs to the waiting step and counts once towards its task."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack, nullcontext
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio

from kazma_core.swarm import SwarmConfig, SwarmTask, TaskType, consultation, durable, patterns
from kazma_core.swarm import engine as module
from kazma_core.swarm.task import WorkerResult
from kazma_core.swarm.wait_clock import bind_deadline, current_clock, step_deadline, waiting_for_card


@pytest_asyncio.fixture
async def time_at(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(asyncio.get_running_loop(), "time", lambda: now[0])
    monkeypatch.setattr(patterns, "_run_self_improvement", AsyncMock())
    return now


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["pipeline", "resume", "conditional"])
async def test_sequential_steps_keep_only_their_own_wait(time_at, kind):
    task = SwarmTask(prompt="test", workers=["a", "b"], timeout=10,
                     metadata={"routes": {"go": "b"}, "hitl_checkpoints": [2]})
    seen = []

    async def dispatch(name, *args, **kwargs):
        seen.append(name)
        start = time_at[0]
        time_at[0] += 4
        with waiting_for_card():
            time_at[0] += 20
            with waiting_for_card():
                time_at[0] += 10
            await asyncio.sleep(0)
            await asyncio.sleep(0)
        assert current_clock().timers[-1].when() == start + 40
        return WorkerResult(name, task.id, "success", "go")

    async with asyncio.timeout(100) as outer:
        with bind_deadline(outer) as clock:
            if kind == "conditional":
                result = await patterns.execute_conditional(task, dispatch_worker_by_name=dispatch)
            elif kind == "resume":
                result = await patterns.resume_pipeline(task, starting_step=1, worker_results=[],
                                                        blackboard_data={}, dispatch_worker_by_name=dispatch)
            else:
                result = await patterns.execute_pipeline(task, dispatch_worker_by_name=dispatch)
            assert result.status in ("paused", "success")
            assert seen == ["a", "b"]
            assert clock.seconds() == 60 and outer.when() == 1160
            assert clock.timers == [outer]
    assert current_clock() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["fan_out", "consult"])
async def test_parallel_sibling_still_times_out(time_at, kind):
    task = SwarmTask(prompt="test", workers=["card", "busy", "second"], timeout=10)
    clocks = []
    aggregator = MagicMock()
    aggregator.aggregate = AsyncMock(return_value=MagicMock(metadata={}))
    aggregator.synthesize_with_usage = AsyncMock(return_value=MagicMock(record=None))

    async def dispatch(name, *args, **kwargs):
        clocks.append(current_clock())
        with nullcontext() if name == "busy" else waiting_for_card():
            for tick in range({"card": 5, "second": 5, "busy": 3}[name]):
                await asyncio.sleep(0)
                if (name, tick) == ("card", 0):
                    time_at[0] += 30
            if name == "second":
                time_at[0] += 5
        return WorkerResult(name, task.id, "success", "ok")

    kwargs = dict(dispatch_worker_by_name=dispatch, aggregator=aggregator, max_concurrent=3)
    async with asyncio.timeout(100) as outer:
        with bind_deadline(outer) as clock:
            if kind == "fan_out":
                result = await patterns.execute_fan_out(task, **kwargs)
            else:
                result = await consultation.execute_consult(task, resolve_worker=lambda _: None, **kwargs)
            assert [r.status for r in result.worker_results] == ["success", "timeout", "success"]
            assert clock.seconds() == 35 and outer.when() == 1135
    assert clocks[0] is not clocks[1]
    assert all(not c.timers and c.started is None for c in clocks)


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
async def test_step_unwinds_during_card(time_at, error):
    task = SwarmTask(prompt="test", workers=["a"], timeout=10)
    clocks = []

    async def dispatch(*args, **kwargs):
        with waiting_for_card():
            clocks.append(current_clock())
            time_at[0] += 20
            raise error()

    with pytest.raises(error):
        await patterns.execute_pipeline(task, dispatch_worker_by_name=dispatch)
    assert current_clock() is None
    assert clocks[0] is not None
    assert clocks[0].started is None and not clocks[0].timers


@pytest.mark.asyncio
async def test_step_in_clock_owner(time_at):
    async with asyncio.timeout(20) as outer:
        with bind_deadline(outer) as clock:
            async with step_deadline(10, clock):
                timer = clock.timers[-1]
                with waiting_for_card():
                    time_at[0] += 30
                assert timer.when() == 1040
            assert outer.when() == 1050


@pytest.mark.asyncio
async def test_deadline_joining_open_wait(time_at):
    async with asyncio.timeout(20) as outer:
        async with AsyncExitStack() as stack:
            clock = stack.enter_context(bind_deadline(outer))
            with waiting_for_card():
                time_at[0] += 30
                await stack.enter_async_context(step_deadline(10))
                timer = clock.timers[-1]
                assert timer.when() is None
                time_at[0] += 5
            assert timer.when() == 1045 and outer.when() == 1055


@pytest.mark.parametrize("kind", ["pipeline", "conditional", "fan_out", "consult"])
def test_pattern_activity_preserves_work_budget(kind):
    task = SwarmTask(prompt="test", workers=["a", "b"], type=TaskType(kind), timeout=10)
    limits = durable.activity_timeouts(task)
    steps = 3 if kind == "pipeline" else 2
    assert limits["work"] == steps * 10 + module.WATCHDOG_MARGIN_S + module._STOP_GRACE_S + durable.BACKSTOP_AFTER_S
    assert limits["start_to_close"] == durable.NO_DEADLINE_LIMIT_S


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["pipeline", "conditional", "fan_out", "consult", "resume", "busy"])
async def test_engine_watchdog_counts_work(time_at, monkeypatch, kind):
    monkeypatch.setattr(module, "_steady_clock", lambda: time_at[0])
    monkeypatch.setattr(patterns, "_refine", AsyncMock(return_value=("ok", 0, 0, {})))
    monkeypatch.setattr("kazma_core.swarm.memory.pipeline_logger._pipeline_logger", MagicMock())
    engine = module.SwarmEngine(SwarmConfig(enabled=True, workers=[]))
    for name in ("first", "second"):
        engine.add_worker(module.WorkerConfig(name, "in_process"))
    engine._result_aggregator.aggregate = AsyncMock(return_value=MagicMock(metadata={}))
    engine._result_aggregator.synthesize_with_usage = AsyncMock(return_value=MagicMock(record=None))
    task_type = TaskType.PIPELINE if kind in ("resume", "busy") else TaskType(kind)
    task = SwarmTask(prompt="test", workers=["first", "second"], type=task_type, timeout=10,
                     metadata={"routes": {"go": "second"}, "hitl_checkpoints": [1] if kind == "resume" else []})
    reaped = []

    async def dispatch(name, *args, **kwargs):
        if name == "first":
            return WorkerResult(name, task.id, "success", "go")
        with nullcontext() if kind == "busy" else waiting_for_card():
            time_at[0] += 100
            reaped.append(engine.reap_stale_tasks())
            await asyncio.sleep(0)
        return WorkerResult(name, task.id, "success", "done")

    monkeypatch.setattr(engine, "_dispatch_worker_by_name", dispatch)
    result = await engine.dispatch(task)
    if kind == "resume":
        assert result.status == "paused" and not engine._card_waits
        assert result.metadata["approval_wait_seconds"] == 0
        result = await engine.approve_checkpoint(task.id)
    assert not engine._card_waits
    if kind == "busy":
        assert reaped == [1] and result.status == "timeout"
        assert result.metadata["approval_wait_seconds"] == 0
    else:
        assert reaped == [0] and result.status == "success"
        assert [r.output for r in result.worker_results] == ["go", "done"]
        assert result.metadata["approval_wait_seconds"] == 100


@pytest.mark.asyncio
async def test_task_clock_preserves_new_owner():
    engine = module.SwarmEngine(SwarmConfig(enabled=True, workers=[]))
    task = SwarmTask(prompt="test")
    async with engine._task_clock(task):
        engine._card_waits[task.id] = replacement = module.WaitClock(asyncio.current_task())
    assert engine._card_waits.get(task.id) is replacement
