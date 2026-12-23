"""The loop whose clock moves by itself (``tests/_moved_time.py``) measures
what a wait costs and nothing else, and refuses what it cannot measure."""

from __future__ import annotations

import asyncio
import time

import pytest

from tests._moved_time import in_moved_time, now


@in_moved_time
async def test_a_wait_costs_its_own_time_exactly() -> None:
    began = now()
    await asyncio.sleep(3600)
    assert now() - began == pytest.approx(3600)
    never = asyncio.Event()
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(never.wait(), 0.6)
    assert now() - began == pytest.approx(3600.6)


@in_moved_time
async def test_work_between_two_waits_costs_nothing() -> None:
    """Control: a runner's pause, the thing a real clock would have counted."""
    began, real = now(), time.monotonic()
    asyncio.get_running_loop().call_soon(time.sleep, 0.2)  # the loop's own thread stands still, waiting for nothing
    for _ in range(100):
        await asyncio.sleep(0)
    assert now() == pytest.approx(began, abs=1e-9)
    assert time.monotonic() - real > 0.1  # it did stand still; Windows' clock moves by 16 ms


@in_moved_time
async def test_timers_run_in_their_order() -> None:
    order: list[int] = []
    await asyncio.gather(*(_later(order, n) for n in (3, 1, 2)))
    assert order == [1, 2, 3] and now() == pytest.approx(3)


async def _later(order: list[int], n: int) -> None:
    await asyncio.sleep(n)
    order.append(n)


@in_moved_time
async def test_what_is_left_of_a_bound_always_runs_out() -> None:
    """0.05 ten times is a hair under 0.5: on a clock that stood still, the
    wait for the rest of it was asked for again and again (10 s of a
    processor, until the stand-in's own limit)."""
    deadline, rounds = now() + 0.5, 0
    while (left := deadline - now()) > 0:
        await asyncio.sleep(min(left, 0.05))
        rounds += 1
        assert rounds < 1000
    assert rounds < 20


@in_moved_time
async def test_a_thread_is_refused() -> None:
    with pytest.raises(RuntimeError, match="does not live in moved time"):
        await asyncio.to_thread(time.sleep, 0)
