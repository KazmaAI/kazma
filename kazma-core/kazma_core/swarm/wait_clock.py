"""Suspend a worker deadline only while its own task awaits approval."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_active: ContextVar[tuple[asyncio.Task, asyncio.Timeout] | None] = ContextVar(
    "swarm_active_deadline", default=None,
)


@contextmanager
def bind_deadline(timer: asyncio.Timeout) -> Iterator[None]:
    task = asyncio.current_task()
    assert task is not None
    token = _active.set((task, timer))
    try:
        yield
    finally:
        _active.reset(token)


@contextmanager
def waiting_for_card() -> Iterator[None]:
    bound = _active.get()
    # Child tasks inherit context, but must never move their parent's deadline.
    if bound is None or bound[0] is not asyncio.current_task():
        yield
        return
    timer = bound[1]
    deadline = timer.when()
    now = asyncio.get_running_loop().time
    started = now()
    if deadline is None or deadline <= started or timer.expired():
        yield
        return
    timer.reschedule(None)
    try:
        yield
    finally:
        timer.reschedule(deadline + (now() - started))
