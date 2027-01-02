"""One warning per shortage, with reminders."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest


async def _run(monkeypatch, looks):
    """Run one watchdog look per (clock_seconds, ram_percent, recall_failed) tuple."""
    import psutil
    from kazma_core import shutdown
    from kazma_core.memory import health
    from kazma_core.observability import alerts

    clock = [0.0]
    warnings = []

    async def record(**kw):
        warnings.append((kw.get("subsystem"), kw.get("message", "")))

    monkeypatch.setattr(alerts.AlertDispatcher, "_initialized", True)
    monkeypatch.setattr(alerts.AlertDispatcher, "_channels", [])
    monkeypatch.setattr(alerts.AlertDispatcher, "_recent_alerts", [])
    monkeypatch.setattr(alerts.AlertDispatcher, "_last_dispatch", {})
    monkeypatch.setattr(alerts, "_RAM_SHORTAGE", alerts._ShortageTracker(clock=lambda: clock[0]))
    monkeypatch.setattr(alerts, "_RECALL_SHORTAGE", alerts._ShortageTracker(clock=lambda: clock[0]))
    monkeypatch.setattr(alerts, "trigger_system_alert", record)
    for at, ram, failed in looks:
        clock[0] = at
        checks = iter([False, False])
        monkeypatch.setattr(shutdown, "is_shutting_down", lambda checks=checks: next(checks, True))
        monkeypatch.setattr(psutil, "virtual_memory", lambda ram=ram: SimpleNamespace(percent=ram))
        monkeypatch.setattr(health, "recall_degraded", lambda failed=failed: {
            "fail_count": int(failed), "last_failure_epoch": time.time()})
        await alerts._health_check_loop(0)
    return warnings


@pytest.mark.asyncio
@pytest.mark.parametrize("looks,subsystem,count", [
    ([(0, 92, False), (60, 93, False), (120, 91, False)], "System", 1),
    ([(0, 92, False), (60, 84, False), (120, 92, False)], "System", 2),
    ([(0, 92, False), (60, 98, False)], "System", 2),
    ([(0, 92, False), (10800, 92, False), (21900, 92, False)], "System", 2),
    ([(0, 50, True), (60, 50, True), (120, 50, True)], "Memory", 1),
    ([(0, 50, True), (60, 50, False), (120, 50, True)], "Memory", 2),
    ([(0, 50, True), (10800, 50, True), (21900, 50, True)], "Memory", 2),
])
async def test_one_warning_per_shortage(monkeypatch, looks, subsystem, count):
    warnings = await _run(monkeypatch, looks)
    assert len([w for w in warnings if w[0] == subsystem]) == count
