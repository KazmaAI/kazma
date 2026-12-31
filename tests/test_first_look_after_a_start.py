"""A ten-hour gap is not ten hours of observations. Only fake clocks and local stand-ins."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from kazma_core.observability import ops_alerts, outage_pages, supervisor_watch as guard
from kazma_core.runs import incidents, registry, supervisor
from kazma_core.runs.adapters import memory_queue
from kazma_core.web_acquire import monitor

START = 1_800_000_000.0
GAP = 10 * 3600
cases = pytest.mark.parametrize("case", ["restart", "sleep", "stuck"])


@pytest.fixture
def sent(monkeypatch):
    messages = []
    monkeypatch.setattr(ops_alerts, "alert", lambda key, *a, **kw: messages.append(key) or True)
    return messages


@cases
def test_guard(monkeypatch, case, sent, caplog):
    now = beat = START - GAP
    monkeypatch.setattr(guard, "time", SimpleNamespace(time=lambda: now))
    monkeypatch.setenv(guard.STATE_ENV, "fake-guard")
    monkeypatch.setattr(guard, "read_shared_text", lambda path: json.dumps({"heartbeat": beat}))
    monkeypatch.setattr(guard, "_state", guard._state.copy())
    guard._reset_for_tests()
    if case == "sleep":
        guard.check_supervisor()
    now = START
    guard.check_supervisor()
    now += 899
    guard.check_supervisor()
    early = sent.copy()
    now += 1
    if case != "stuck":
        beat = now
    guard.check_supervisor()
    assert sent == (["guard.gone"] if case == "stuck" else []), sent
    assert not early, early
    if case == "stuck":
        now = beat = now + GAP
        guard.check_supervisor()
        guard.check_supervisor()
        assert caplog.text.count("the guard is back") == 1


@cases
def test_crawl(monkeypatch, case, sent):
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
    if case != "sleep":
        monkeypatch.setattr(monitor, "_LAUNCHED_AT", START)
    for at in range(0, 180, 15):
        monitor.tick(now=START + at)
    early = sent.copy()
    if case != "stuck":
        job.update(progress=[2], updated=START + 180)
    monitor.tick(now=START + 180)
    assert sent == (["acquisition.stalled"] if case == "stuck" else []), sent
    assert not early, early
    if case == "stuck":
        job.update(progress=[2], updated=START + GAP)
        monitor.tick(now=START + GAP)
        assert sent == ["acquisition.stalled", "acquisition.resumed"]
        assert ledger["events"][0]["resolved"]


@pytest.mark.parametrize("case", ["restart", "sleep", "stuck", "pending", "fresh"])
def test_memory(monkeypatch, tmp_path, case, sent):
    from kazma_core.memory.task_queue import _STUCK_THRESHOLD_SEC

    row = dict(id="one", status="processing", task_type="example", created_at=START - GAP,
               updated_at=START - GAP, attempts=1, max_attempts=3, next_attempt_at=None)
    adapter = memory_queue._MemoryQueueAdapter()
    monkeypatch.setattr(adapter, "_read", lambda now, window: [adapter._run(row, now, _STUCK_THRESHOLD_SEC)])
    monkeypatch.setattr(registry, "KINDS", {"memory_task": registry.KINDS["memory_task"]})
    monkeypatch.setitem(registry._ADAPTERS, "memory_task", adapter)
    monkeypatch.setattr(supervisor, "_watch_started", None)
    store = incidents.IncidentStore(tmp_path / "incidents.db")
    monkeypatch.setattr(incidents, "_store", store)

    def look(now):
        asyncio.run(supervisor.tick(now=now))
        listing = asyncio.run(registry.list_runs(now=now, mark_handled=False))
        assert not listing.errors
        return listing.to_dict()["runs"][0]

    if case == "sleep":
        assert look(START - GAP)["owner_alive"] is True
    if case == "pending":
        old = adapter._run(row, START - 900, _STUCK_THRESHOLD_SEC)
        store.open_incident(old, "dead", origin={}, now=START - 900)
    if case == "fresh":
        row.update(updated_at=START)
        for offset in range(0, 600, 30):
            sample = look(START + offset)
            assert sample["state"] == "running" and not sent
            if offset < 300:
                assert sample["owner_alive"] is True
        assert look(START + 600)["verdict"] == "dead" and len(sent) == 1
        return
    first = look(START)
    early = sent.copy()
    if case != "stuck":
        row.update(updated_at=START + 25)
    second = look(START + 30)
    assert (first["state"], early) == ("running", [])
    assert first["owner_alive"] is None
    if case == "stuck":
        assert second["verdict"] == "dead" and second["state"] == "stalled"
        assert len(sent) == 1 and sent[0].startswith("runs.dead.")
        ident = store.live()[0]["id"]
        store.finish_notification(ident, outcome="delivered", detail="fake")
        look(START + GAP)
        assert len(sent) == 1 and store.live()
        row.update(updated_at=START + GAP + 30)
        look(START + GAP + 30)
        assert sent[1:] == ["runs.recovered." + ident]
    else:
        assert second["owner_alive"] is True and not sent and not store.live()


def test_monitor_outage_after_sleep(monkeypatch, sent):
    now = START
    monkeypatch.setattr(monitor, "time", SimpleNamespace(time=lambda: now))
    monkeypatch.setattr(monitor, "_failing_since", None)
    monkeypatch.setattr(monitor, "_paged", False)
    monkeypatch.setattr(monitor, "_failure_cause", "")
    monkeypatch.setattr(monitor, "_failure_sample", None)
    for now in (START, START + GAP, START + GAP + 14):
        monitor._monitor_failed(OSError(), alert=ops_alerts.alert, banner=lambda **kw: None)
    assert not sent
    now += 1
    monitor._monitor_failed(OSError(), alert=ops_alerts.alert, banner=lambda **kw: None)
    monitor._monitor_ran(alert=ops_alerts.alert, resolve=lambda name: None)
    assert sent == ["acquisition.monitor_unavailable", "acquisition.monitor_recovered"]


def test_monitor_bell_after_restart(monkeypatch):
    monkeypatch.setattr(monitor, "_bell_sample", None)
    monkeypatch.setattr(monitor, "_read", lambda: {"checked_at": START - GAP})
    monkeypatch.setattr(monitor, "_LAUNCHED_AT", START)
    monkeypatch.setattr(monitor, "time", SimpleNamespace(time=lambda: START))
    monkeypatch.setattr(monitor, "settings", lambda: monitor._DEFAULTS)
    assert not monitor.recent_alerts()


def test_monitor_bell_after_sleep(monkeypatch):
    now = START
    monkeypatch.setattr(monitor, "_bell_sample", None)
    monkeypatch.setattr(monitor, "_read", lambda: {"checked_at": START})
    monkeypatch.setattr(monitor, "_LAUNCHED_AT", START - 100)
    monkeypatch.setattr(monitor, "time", SimpleNamespace(time=lambda: now))
    monkeypatch.setattr(monitor, "settings", lambda: monitor._DEFAULTS)
    assert not monitor.recent_alerts()
    now += GAP
    assert not monitor.recent_alerts()
    now += 15
    assert monitor.recent_alerts()[0]["status"] == "unavailable"
