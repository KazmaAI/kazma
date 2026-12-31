"""A loop clock that stands still until the work under test has started.

A short time limit around code that first opens a store or gets a thread runs
out on a busy computer before the work begins. With this clock the limit counts
from the moment the work starts.
"""

from __future__ import annotations

import asyncio


class WorkClock:
    """The running loop's time, standing still until :meth:`run`, or until
    *patience* real seconds are over: a test whose work never starts still ends.
    Every limit counts from there with its whole length."""

    def __init__(self, monkeypatch, *, patience: float = 8.0) -> None:
        loop = asyncio.get_running_loop()
        self._real, self._patience = loop.time, patience
        self._shown = self._since = self._real()
        self._running = False
        monkeypatch.setattr(loop, "time", self.now)

    def now(self) -> float:
        if self._running:  # read first: run() may come from another thread, and sets the time before it
            return self._shown + self._real() - self._since
        if self._real() - self._since > self._patience:
            self.run()
        return self._shown

    def run(self) -> None:
        """The work has started (may be called from its thread)."""
        if not self._running:
            self._since, self._running = self._real(), True
