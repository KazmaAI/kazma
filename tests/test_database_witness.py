"""A restarted service can answer from a copy of the very same cluster."""
from __future__ import annotations

import asyncio
import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from kazma_core import paths, postgres_service
from kazma_core.db import availability as db, backend, pg_backup, postgres_pool as pg
from kazma_core.observability import ops_alerts
from kazma_ui import read_only_mode as ro


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "data_dir", lambda **kw: tmp_path)
    monkeypatch.setattr(db, "_spawn_prober", Mock())
    monkeypatch.setattr(ops_alerts, "alert", Mock())
    monkeypatch.setattr(backend, "get_database_url", lambda: "postgresql://fake/kazma")
    db._state.watching = True
    row = dict(system_id="123", name="kazma", timeline="00000001", lsn=2**36, restored=None)
    conn = SimpleNamespace(transaction=nullcontext, close=Mock(), execute=lambda sql: SimpleNamespace(
        fetchone=lambda: (True,) if sql == db.CAN_IDENTIFY else row.copy()))
    driver = SimpleNamespace(connect=lambda *a, **k: conn, Error=RuntimeError)
    monkeypatch.setattr(pg, "driver_missing", lambda: None)
    for module in (backend, pg):
        monkeypatch.setattr(module, "require_postgres_driver", lambda: (driver, None))
    pool = object.__new__(pg.PostgresPool)
    pool._driver_errors = ()
    pool._pool = SimpleNamespace(connection=lambda **kw: nullcontext(conn))
    return pool, row, tmp_path / "pg_witness.json"


@pytest.mark.parametrize("change", [{"lsn": 1}, {"system_id": "456"}, {"name": "old"}])
def test_start_refuses_before_schema(server, change):
    pool, row, path = server
    assert db._sign_in()[0]
    row.update(change)
    with pytest.raises(pg.PostgresUnreachable), pool.connection():
        pytest.fail("schema writer received an old or unrelated database")
    with pytest.raises(ro.ReadOnlyStart):
        ro.read_only_after(0, since=1)


def test_reconnect_cannot_resume(server, monkeypatch):
    pool, row, path = server
    reloads = db._state.on_wrong = Mock()
    with pool.connection():
        assert path.exists()
    row.update(lsn=2**37)
    db._state.next_sample = 0
    with pool.connection():
        assert json.loads(path.read_text())["lsn"] == 2**37
    db.note_failure("pool", reason="offline")
    row.update(lsn=2**36)
    monkeypatch.setattr(db, "_probe", db._sign_in)
    db._probe_once()
    db._probe_once()
    reloads.assert_called_once()
    db.note_success("memory mirror")
    assert db.is_away(), "mere sign-in to an old copy resumed work"
    with pytest.raises(pg.PostgresUnreachable), pool.connection():
        pytest.fail("a writer got through")
    row.update(lsn=2**37)
    db._probe_once()
    assert not db.is_away()


def test_no_background_work(server, monkeypatch):
    from kazma_core.memory import task_queue, worker_bootstrap

    monkeypatch.setattr(worker_bootstrap, "_SWEEP_STATE", {})
    monkeypatch.setattr(paths, "memory_ops_db", lambda: pytest.fail("queue opened"))
    db.note_failure("pool", reason="wrong_database")
    sweep = Mock()
    asyncio.run(worker_bootstrap._run_sweeps((("test", sweep),)))
    sweep.assert_not_called()
    assert not task_queue._MemoryWorker()._claim_batch()


def test_no_backup_or_prune(server, monkeypatch, tmp_path):
    db.note_failure("pool", reason="wrong_database")
    monkeypatch.setattr(pg_backup, "pg_backup_dir", lambda: tmp_path)
    monkeypatch.setattr(pg_backup, "get_pg_backup_config", lambda: {"retention": 1})
    monkeypatch.setattr(pg_backup, "pg_backup_enabled", lambda: True)
    monkeypatch.setattr("kazma_core.migration.pg_bridge.dump_database", lambda *a, **k: pytest.fail("dump"))
    for i in range(2):
        (tmp_path / f"pg_shared_{i}.dump").write_bytes(b"PGDMP" * 300)
    assert pg_backup.prune_pg_backups() == 0
    assert pg_backup.perform_pg_backup() is None
    assert len(list(tmp_path.glob("*.dump"))) == 2


@pytest.mark.parametrize("bad", [None, "{", '{"lsn": 99}'])
def test_unknown_then_standby(server, bad, caplog):
    pool, row, path = server
    if bad:
        path.write_text(bad)
    assert db._sign_in()[0]
    row.update(lsn=2**36 - 512, timeline="00000002")
    assert db._sign_in()[0]
    assert path.exists() and json.loads(path.read_text())["lsn"] == 2**36
    assert caplog.text.count("cannot tell") == 1


def test_only_the_prepared_restore_renews(server, tmp_path, monkeypatch):
    from kazma_cli import setup
    from kazma_core.backup import wal_archive

    pool, row, path = server
    assert db._sign_in()[0]
    monkeypatch.setattr(postgres_service, "read_record", lambda: {"postgres": {"wal_archive_dir": "fake"}})
    monkeypatch.setattr(wal_archive, "restore_to", lambda *a, **kw: [])
    conf = tmp_path / "postgresql.auto.conf"
    conf.touch()
    assert setup.run_restore(["postgres", "--to", "2026-12-01", "--into", str(tmp_path)]) == 0
    row.update(lsn=42)
    assert not db._sign_in()[0], "preparing a restore must not pardon another copy"
    row.update(restored=conf.read_text().split("'")[1])
    assert db._sign_in()[0] and json.loads(path.read_text())["lsn"] == 42


def test_wrong_copy_page_and_alert(server, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from scripts.service import kazma_guard

    missing = str(tmp_path / "gone")
    monkeypatch.setattr(postgres_service, "read_record", lambda: {"postgres": {"data_dir": missing}})
    monkeypatch.setattr("kazma_core.settings_snapshot.load_snapshot", lambda: None)
    db.note_failure("pool", reason="wrong_database")
    with TestClient(ro.create_read_only_app(ro.ReadOnlyStart(1), probe=lambda: False)) as client:
        for lang, word in (("en", "older"), ("ar", "كاظمه")):
            client.cookies.set("kazma-lang", lang)
            page = client.get("/chat").text
            assert word in page and missing in page and word in str(ops_alerts.alert.call_args)
        assert client.post("/api/chat").status_code == 503
        ready = client.get("/health/ready")
        assert ready.status_code == 503 and kazma_guard._waits_for(ready.json()) == ("wrong_database",)
        assert ops_alerts.alert.call_count == 1 and ops_alerts.alert.call_args.kwargs["severity"] == "critical"
