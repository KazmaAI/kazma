"""Pause the owning worker's deadlines during approval.

The bus request includes sending the card and editing it after the answer.
The separate web-link notification happens before the web wait.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field


@dataclass
class WaitClock:
    """Count a card once across nested task, worker and tool deadlines."""

    owner: asyncio.Task
    timers: list[asyncio.Timeout] = field(default_factory=list)
    total: float = 0.0
    started: float | None = None

    def seconds(self) -> float:
        if self.started is None:
            return self.total
        return self.total + (self.owner.get_loop().time() - self.started)


_active: ContextVar[WaitClock | None] = ContextVar("swarm_active_deadline", default=None)


@contextmanager
def bind_deadline(timer: asyncio.Timeout) -> Iterator[WaitClock]:
    clock = _active.get()
    # A child inherits context but must never move its parent's deadlines.
    owner = asyncio.current_task()
    assert owner is not None
    if clock is None or clock.owner is not owner:
        clock = WaitClock(owner)
    token = _active.set(clock)
    clock.timers.append(timer)
    try:
        yield clock
    finally:
        clock.timers.pop()
        _active.reset(token)


@contextmanager
def waiting_for_card() -> Iterator[None]:
    clock = _active.get()
    if clock is None or clock.owner is not asyncio.current_task() or clock.started is not None:
        yield
        return
    now = asyncio.get_running_loop().time
    started = now()
    paused = []
    for timer in clock.timers:
        deadline = timer.when()
        if deadline is not None and deadline > started and not timer.expired():
            timer.reschedule(None)
            paused.append((timer, deadline))
    clock.started = started
    try:
        yield
    finally:
        elapsed = now() - started
        clock.started = None
        clock.total += elapsed
        for timer, deadline in paused:
            timer.reschedule(deadline + elapsed)
