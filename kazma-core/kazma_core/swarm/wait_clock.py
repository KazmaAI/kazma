"""Pause the owning worker's deadlines during approval.

The bus request includes sending the card and editing it after the answer.
The separate web-link notification happens before the web wait.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field


@dataclass
class WaitClock:
    """Count a card once across nested task, worker and tool deadlines."""

    owner: asyncio.Task
    timers: list[asyncio.Timeout] = field(default_factory=list)
    answer_reserves: dict[asyncio.Timeout, float] = field(default_factory=dict)
    total: float = 0.0
    started: float | None = None
    parent: WaitClock | None = None
    waiting: int = 0
    paused: list[tuple[asyncio.Timeout, float]] = field(default_factory=list)

    def seconds(self) -> float:
        if self.started is None:
            return self.total
        return self.total + (self.owner.get_loop().time() - self.started)


_active: ContextVar[WaitClock | None] = ContextVar("swarm_active_deadline", default=None)


def time_to_answer() -> bool:
    """Compare active deadlines after any approval pauses with their original reserve."""
    clock = current_clock()
    if clock is None:
        return False
    now = clock.owner.get_loop().time()
    return any(
        (end := timer.when()) is not None and end - now <= reserve
        for timer, reserve in clock.answer_reserves.items()
    )


def current_clock() -> WaitClock | None:
    """A child may inherit the context, but only the owner can pause deadlines."""
    clock = _active.get()
    return clock if clock is not None and clock.owner is asyncio.current_task() else None


@contextmanager
def bind_deadline(timer: asyncio.Timeout) -> Iterator[WaitClock]:
    clock = current_clock()
    if clock is None:
        owner = asyncio.current_task()
        assert owner is not None
        clock = WaitClock(owner)
    token = _active.set(clock)
    clock.timers.append(timer)
    try:
        if (end := timer.when()) is not None:
            # Leave at least four fifths of even a short budget for work.
            clock.answer_reserves[timer] = min(30.0, (end - clock.owner.get_loop().time()) / 5)
        if clock.started is not None:
            _pause_timer(clock, timer, clock.owner.get_loop().time())
        yield clock
    finally:
        clock.answer_reserves.pop(timer, None)
        clock.timers.pop()
        _active.reset(token)


@asynccontextmanager
async def step_deadline(limit: float | None, task_clock: WaitClock | None = None) -> AsyncIterator[None]:
    """Sequential steps share the caller's clock. Only parallel steps link back explicitly."""
    async with asyncio.timeout(limit) as timer:
        with bind_deadline(timer) as clock:
            linked = task_clock is not None and task_clock is not clock
            if linked:
                clock.parent = task_clock
            try:
                yield
            finally:
                if linked:
                    clock.parent = None


def _pause_timer(clock: WaitClock, timer: asyncio.Timeout, now: float) -> None:
    deadline = timer.when()
    if deadline is not None and deadline > now and not timer.expired():
        timer.reschedule(None)
        clock.paused.append((timer, deadline - now))


def _pause(clock: WaitClock, now: float) -> None:
    # Parallel steps can finish in any order. Only the first stops the task.
    clock.waiting += 1
    if clock.waiting > 1:
        return
    clock.started = now
    for timer in clock.timers:
        _pause_timer(clock, timer, now)
    if clock.parent is not None:
        _pause(clock.parent, now)


def _resume(clock: WaitClock, now: float) -> None:
    clock.waiting -= 1
    if clock.waiting:
        return
    assert clock.started is not None
    elapsed = now - clock.started
    clock.started = None
    clock.total += elapsed
    for timer, remaining in clock.paused:
        if timer in clock.timers:
            timer.reschedule(now + remaining)
    clock.paused.clear()
    if clock.parent is not None:
        _resume(clock.parent, now)


@contextmanager
def waiting_for_card() -> Iterator[None]:
    clock = current_clock()
    if clock is None:
        yield
        return
    now = asyncio.get_running_loop().time
    _pause(clock, now())
    try:
        yield
    finally:
        _resume(clock, now())
