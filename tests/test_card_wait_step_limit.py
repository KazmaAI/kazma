"""Approval time belongs to the waiting step and counts once towards its task."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio

from kazma_core.swarm import SwarmTask, consultation, patterns
from kazma_core.swarm.task import WorkerResult
from kazma_core.swarm.wait_clock import bind_deadline, current_clock, waiting_for_card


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
        if name == "card":
            with waiting_for_card():
                await asyncio.sleep(0)
                time_at[0] += 30
                for _ in range(4):
                    await asyncio.sleep(0)
        elif name == "second":
            with waiting_for_card():
                for _ in range(5):
                    await asyncio.sleep(0)
                time_at[0] += 5
        else:
            for _ in range(3):
                await asyncio.sleep(0)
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
