"""A ten-hour gap is not ten hours of observations. Only fake clocks and local stand-ins."""
from __future__ import annotations

import asyncio
import itertools
import json
from types import SimpleNamespace

import pytest
from kazma_core.observability import ops_alerts, outage_pages, supervisor_watch as guard
from kazma_core.runs import incidents, registry, supervisor
from kazma_core.runs.adapters import memory_queue
from kazma_core.web_acquire import monitor

START = 1_800_000_000.0
GAP = 10 * 3600


@pytest.fixture
def sent(monkeypatch):
    messages = []
    monkeypatch.setattr(ops_alerts, "alert", lambda key, *a, **kw: messages.append(key) or True)
    return messages


@pytest.mark.parametrize("case", ["restart", "sleep", "stuck", "late looks", "steady"])
def test_guard(monkeypatch, case, sent, caplog):
    now = beat = START - GAP
    monkeypatch.setattr(guard, "time", SimpleNamespace(time=lambda: now))
    monkeypatch.setenv(guard.STATE_ENV, "fake-guard")
    monkeypatch.setattr(guard, "read_shared_text", lambda path: json.dumps({"heartbeat": beat}))
    monkeypatch.setattr(guard, "_state", guard._state.copy())
    guard._reset_for_tests()
    if case == "sleep":
        guard.check_supervisor()
    if case == "steady":  # it dies while Kazma looks every 15 minutes: said at once
        now = beat = START - 900
        guard.check_supervisor()
        beat += 100
    now = START
    guard.check_supervisor()
    assert sent == (["guard.gone"] if case == "steady" else []), sent
    now += 7200 if case == "late looks" else 900
    if case in ("restart", "sleep"):
        beat = now
    guard.check_supervisor()
    assert set(sent) == (set() if case in ("restart", "sleep") else {"guard.gone"}), sent
    if case == "stuck":
        now = beat = now + GAP
        guard.check_supervisor()
        guard.check_supervisor()
        assert caplog.text.count("the guard is back") == 1


@pytest.mark.parametrize(("case", "step"), [("restart", 15), ("sleep", 15), ("stuck", 15), ("stuck", 90)])
def test_crawl(monkeypatch, case, step, sent):
    ledger = {}
    monkeypatch.setattr(monitor, "_job_samples", {})
    job = dict(key="job:one", status="running", progress=[1], sources=1, updated=START - GAP,
               result_available=False, link="/knowledge")
    monkeypatch.setattr(monitor, "_collect", lambda: ([job], [], {}, set(), None))
    monkeypatch.setattr(monitor, "_observe_providers", lambda *args: None)
    monkeypatch.setattr(monitor, "settings", lambda: monitor._DEFAULTS)
    monkeypatch.setattr(monitor, "mutate", lambda name, change, **kw: change(ledger))
    monkeypatch.setattr(monitor, "_LAUNCHED_AT", START - GAP)
    monitor.tick(now=START - GAP)
    if case != "sleep":  # a new process has looked at nothing yet
        monkeypatch.setattr(monitor, "_job_samples", {})
    looks = range(0, max(180, step), step)
    for at in looks:
        monitor.tick(now=START + at)
    early = sent.copy()
    now = START + looks[-1] + step
    if case != "stuck":
        job.update(progress=[2], updated=now)
    monitor.tick(now=now)
    assert not early, early
    assert sent == (["acquisition.stalled"] if case == "stuck" else []), sent
    if case == "stuck":
        job.update(progress=[2], updated=START + GAP)
        monitor.tick(now=START + GAP)
        assert sent == ["acquisition.stalled", "acquisition.resumed"]
        assert ledger["events"][0]["resolved"]


@pytest.mark.parametrize("steps", [(400,), (15, 181), (181, 15), (60, 700)])
def test_late_looks_never_lose_a_stalled_crawl(monkeypatch, steps):
    monkeypatch.setattr(monitor, "_job_samples", {})
    now, waits = START, itertools.cycle(steps)
    for _ in range(20):
        samples = {}
        watched = monitor._watched_since(samples, "job", START, now, 180)
        monkeypatch.setattr(monitor, "_job_samples", samples)
        if now - watched >= 180:
            return
        now += next(waits)
    pytest.fail("never told")


@pytest.mark.parametrize("case", ["restart", "stuck", "late looks", "open before"])
def test_memory(monkeypatch, tmp_path, case, sent):
    from kazma_core.memory.task_queue import _STUCK_THRESHOLD_SEC

    row = dict(id="one", status="processing", task_type="example", created_at=START - GAP,
               updated_at=START - GAP, attempts=1, max_attempts=3, next_attempt_at=None)
    adapter = memory_queue._MemoryQueueAdapter()
    monkeypatch.setattr(adapter, "_read", lambda now, window: [adapter._run(row, now, _STUCK_THRESHOLD_SEC)])
    monkeypatch.setattr(registry, "KINDS", {"memory_task": registry.KINDS["memory_task"]})
    monkeypatch.setitem(registry._ADAPTERS, "memory_task", adapter)
    monkeypatch.setattr(supervisor, "_watch_started", None)
    monkeypatch.setattr(supervisor, "_dead_before", frozenset(), raising=False)
    store = incidents.IncidentStore(tmp_path / "incidents.db")
    monkeypatch.setattr(incidents, "_store", store)

    def look(now):
        asyncio.run(supervisor.tick(now=now))

    if case == "open before":  # the last process opened it and could not send any more
        old = adapter._run(row, START - 900, _STUCK_THRESHOLD_SEC)
        store.open_incident(old, "dead", origin={}, now=START - 900)
    look(START)
    assert not sent and len(store.live()) == (case == "open before")
    later = START + (3600 if case == "late looks" else 30)
    if case == "restart":
        row.update(updated_at=later)
    look(later)
    if case == "restart":
        assert not sent and not store.live()
        return
    assert len(sent) == 1 and sent[0].startswith("runs.dead.")
    ident = store.live()[0]["id"]
    store.finish_notification(ident, outcome="delivered", detail="fake")
    look(later + 30)
    assert len(sent) == 1 and store.live()
    row.update(updated_at=later + 60)
    look(later + 60)
    assert sent[1:] == ["runs.recovered." + ident] and not store.live()


@pytest.mark.parametrize(("after", "shown"), [(0, False), (59, False), (61, True)])
def test_monitor_bell_after_restart(monkeypatch, after, shown):
    """One page may ask once: the bell needs no second look, only a minute since the start."""
    monkeypatch.setattr(monitor, "_read", lambda: {"checked_at": START - GAP})
    monkeypatch.setattr(monitor, "_LAUNCHED_AT", START)
    monkeypatch.setattr(monitor, "time", SimpleNamespace(time=lambda: START + after))
    monkeypatch.setattr(monitor, "settings", lambda: monitor._DEFAULTS)
    assert bool(monitor.recent_alerts()) == shown
