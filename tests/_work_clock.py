"""A loop clock that stands still until the work under test has started.

A short time limit around code that first opens a store or gets a thread runs
out on a busy computer before the work begins. With this clock the limit counts
the work alone.
"""

from __future__ import annotations

import asyncio


class WorkClock:
    """The running loop's time, standing still until :meth:`run`.

    After *patience* real seconds it moves by itself, so a test whose work
    never starts still ends."""

    def __init__(self, monkeypatch, *, patience: float = 8.0) -> None:
        loop = asyncio.get_running_loop()
        self._real, self._patience = loop.time, patience
        self._shown = self._since = self._real()
        self._running = False
        monkeypatch.setattr(loop, "time", self.now)

    def now(self) -> float:
        past = self._real() - self._since
        return self._shown + past if self._running or past > self._patience else self._shown

    def run(self) -> None:
        """The work has started (may be called from its thread)."""
        if not self._running:
            self._shown, self._since, self._running = self.now(), self._real(), True
