"""An event loop whose clock moves only when nothing is left to do.

"Bounded" and "at once" are claims about the loop's own timers, and a real
clock adds the runner to them: ``assert took < 2.0`` around a 0.6 s bound
fails when the machine is busy and passes when the bound is 1.9 s. Here a
wait costs no time and measures exactly: when no callback is ready the clock
jumps to the next timer, so a call bounded by 0.6 s takes 0.6 s of
:func:`now`, on any machine, and one that never ends jumps on for ever only
if something keeps setting timers.

For code that lives on the loop: tasks, events, ``asyncio.wait``,
``asyncio.sleep``. A thread does not live in moved time (the clock would jump
past it), so handing work to one is refused; a test with threads shows a
state instead (``tests/test_no_wall_clock_bound.py`` says how).
"""

from __future__ import annotations

import asyncio
import functools
import math
import selectors
from collections.abc import Callable
from typing import Any

#: How long a loop with no timer waits for the outside before it says so.
_NOTHING_S = 30.0


class _Selector(selectors.DefaultSelector):
    """The platform's own: ``select`` refuses a file number past 1,023, and a
    run of many files holds that many on Linux."""

    loop: _Loop

    def select(self, timeout: float | None = None) -> Any:
        # The least a clock can move. Code that waits "what is left of the
        # bound" may be left with less than a float's next step, and on a clock
        # that stood still it would wait that nothing for ever.
        self.loop.moved = math.nextafter(self.loop.moved, math.inf)
        ready = super().select(0)
        if ready or timeout == 0:
            return ready
        if timeout is None:
            ready = super().select(_NOTHING_S)
            if not ready:
                raise RuntimeError("nothing is left to run and no timer is set: the test waits for ever")
            return ready
        self.loop.moved += timeout
        return []


class _Loop(asyncio.SelectorEventLoop):
    def __init__(self) -> None:
        self.moved = 0.0
        selector = _Selector()
        selector.loop = self
        super().__init__(selector)
        self._clock_resolution = 1e-6  # a sum of floats may fall a hair short of the timer

    def time(self) -> float:
        return self.moved

    def run_in_executor(self, executor: Any, func: Any, *args: Any) -> Any:
        raise RuntimeError(f"{func!r} goes to a thread, which does not live in moved time")


def now() -> float:
    """The running loop's clock, in seconds of moved time."""
    loop = asyncio.get_running_loop()
    assert isinstance(loop, _Loop), "not in moved time"
    return loop.moved


def in_moved_time(test: Callable[..., Any]) -> Callable[..., Any]:
    """An ``async def`` test, run to its end on a loop of its own in moved time."""
    @functools.wraps(test)
    def run(*args: Any, **kwargs: Any) -> Any:
        with asyncio.Runner(loop_factory=_Loop) as runner:
            return runner.run(test(*args, **kwargs))

    return run
