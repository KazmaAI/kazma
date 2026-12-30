"""A tool's time limit that counts from the moment the tool itself runs.

The receipt that is written before a tool can take over a second on a busy
machine. A short limit then ends before the tool was called at all, and a test
of a tool that hangs tests nothing.
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable


def one_second_from_the_start(monkeypatch: Any, tool: str, runs: Callable[[], int]) -> None:
    """Every tool gets one second. For *tool* it counts once *runs* () grows."""
    from kazma_core import bounded_cancel
    from kazma_core.agent import graph_tool_worker

    bounded = bounded_cancel.wait_for_bounded

    async def bound(aw: Any, timeout: float, *, what: str, **kw: Any) -> Any:
        before, task = runs(), asyncio.ensure_future(aw)
        if what == f"tool {tool}":
            async with asyncio.timeout(30):
                while runs() == before and not task.done():
                    await asyncio.sleep(0.01)
        return await bounded(task, timeout, what=what, **kw)

    monkeypatch.setattr(graph_tool_worker, "_resolve_tool_timeout", lambda *a: 1)
    monkeypatch.setattr(bounded_cancel, "wait_for_bounded", bound)
