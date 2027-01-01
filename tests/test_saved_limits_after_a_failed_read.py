"""A missing setting is final. An unread setting is not."""
from __future__ import annotations

import asyncio
import sqlite3
from collections import defaultdict
from threading import Event, current_thread
from types import SimpleNamespace

import pytest

from kazma_core import config_store, cost_breaker as cost, time_travel as tt


@pytest.fixture
def settings(monkeypatch):
    for name in ("MAX_COST", "HARD_MAX_COST", "SILENCE_WINDOW", "DISABLE_COST_BREAKER"):
        monkeypatch.delenv("KAZMA_" + name, raising=False)
    s = SimpleNamespace(now=100, saved={}, reads=defaultdict(list))

    def read(key, default=None):
        if key == "cost.breaker_enabled":
            return True
        s.reads[key].append((s.now, asyncio._get_running_loop()))
        if s.now < 110:
            raise sqlite3.OperationalError("private details")
        return s.saved.get(key, default)

    s.get = read
    monkeypatch.setattr(config_store, "get_config_store", lambda: s)
    for module in (cost, tt):
        monkeypatch.setattr(module, "monotonic", lambda: s.now, raising=False)
    return s


def _check_reads(s, caplog, *keys):
    for key in keys:
        assert s.reads[key] == [(100, None), (105, None), (110, None)]
        assert sum(key in line and "OperationalError" in line for line in caplog.messages) == 1
    assert "private details" not in caplog.text


@pytest.mark.parametrize("limit", [2, 0, None])
def test_spending_counts_after_recovery(settings, caplog, limit):
    s = settings
    if limit is not None:
        s.saved["safety.max_cost"] = limit
    s.saved.update({"safety.silence_window": 0, "safety.hard_max_cost": 4})
    b = cost.create_cost_breaker()
    b.record_cost(3)
    for s.now in (104, 105, 109):
        assert not b.worker_should_halt()
        assert b.status()["max_cost"] == 5
    s.now = 110
    assert b.should_halt() == (limit == 2)
    assert b.status()["max_cost"] == (5 if limit is None else limit)
    assert b.status()["hard_max_cost"] == 4 and b.silence_window_seconds == 0
    s.now = 200
    s.saved.clear()
    b.record_cost(1)
    assert b.worker_should_halt() == (limit != 0)
    _check_reads(s, caplog, "safety.max_cost", "safety.silence_window", "safety.hard_max_cost")


@pytest.mark.parametrize("saved,expected", [(100, 100), (3, 3), (None, 12)])
async def test_forty_steps_survive(settings, tmp_path, caplog, monkeypatch, saved, expected):
    s = settings
    keys = ("time_travel.max_snapshots", "time_travel.max_global_snapshots")
    if saved is not None:
        s.saved = dict.fromkeys(keys, saved)
    for key in keys:
        monkeypatch.setitem(tt.SnapshotRecorder.__init__.__kwdefaults__, key.split(".")[1], 10)
    config = {"time_travel": {"max_snapshots": 12, "max_global_snapshots": 12}} if saved is None else {}
    rec = await asyncio.to_thread(tt.create_recorder, config=config, db_path=str(tmp_path / "steps.db"))

    async def capture(i):
        result = await tt.capture_after_supervisor(rec, {"thread_id": "chat", "created_at": str(i)}, {})
        assert result.get("snapshot_id")

    try:
        for i in range(40):
            s.now = 100 + i // 4
            await capture(i)
        assert (await asyncio.to_thread(rec.totals))[0] == 40
        assert rec.max_snapshots == rec.max_global_snapshots == 0
        s.now = 110
        await capture(40)
        assert rec.max_snapshots == rec.max_global_snapshots == expected
        assert rec.limits["max_snapshots"] == expected
        assert (await asyncio.to_thread(rec.totals))[0] == min(expected, 41)
        s.now = 200
        s.saved.clear()
        await capture(41)
        assert (await asyncio.to_thread(rec.totals))[0] == min(expected, 42)
        _check_reads(s, caplog, *keys)
    finally:
        await asyncio.to_thread(rec.close)


async def test_one_cost_reader_off_loop(settings, monkeypatch):
    s = settings
    monkeypatch.setenv("KAZMA_HARD_MAX_COST", "7")
    b = await asyncio.to_thread(cost.CostCircuitBreaker, silence_window_seconds=3)
    s.now = 110
    started, finish, readers = Event(), Event(), []

    def slow(key, default=None):
        readers.append(current_thread())
        started.set()
        assert finish.wait(5)
        return 2

    s.get = slow
    try:
        b.record_cost(1)
        assert await asyncio.to_thread(started.wait, 5)
        s.now = 120
        assert b.status()["max_cost"] == 5
    finally:
        finish.set()
    assert len(readers) == 1 and readers[0] is not current_thread()
    assert b._reader_thread is readers[0]
    await asyncio.to_thread(b._reader_thread.join, 5)
    assert not b._reader_thread.is_alive()
    assert b.status()["max_cost"] == 2 and b.hard_max_cost == 7
    assert b.silence_window_seconds == 3 and list(s.reads) == ["safety.max_cost"]


def test_bytes_still_prune_with_unknown_count(settings, tmp_path):
    config = {"time_travel": {"max_snapshot_bytes": 4096, "max_thread_bytes": 4096}}
    rec = tt.create_recorder(config=config, db_path=str(tmp_path / "steps.db"), max_global_snapshots=8)
    try:
        for i in range(2):
            assert rec.capture({"thread_id": "chat", "iteration": i, "text": "x" * 3000})
        assert rec.totals()[0] == 1 and rec.max_snapshots == 0
        assert rec.max_global_snapshots == 8 and "time_travel.max_global_snapshots" not in settings.reads
    finally:
        rec.close()
