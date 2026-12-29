from __future__ import annotations
import asyncio
import inspect
import json
import sys
from contextlib import nullcontext
from unittest.mock import AsyncMock, Mock
import pytest
from fastapi.testclient import TestClient
from kazma_cli import postgres_upgrade, setup
from kazma_core import checkpoints_pg, paths, postgres_compose_upgrade, postgres_service, runtime_ownership, settings_snapshot
from kazma_core.backup import wal_archive
from kazma_core.db import availability as db, backend, postgres_pool as pg
from kazma_core.memory import backends, state_backend
from kazma_gateway import chat_adapters, gateway
from kazma_ui import app, read_only_mode as ro
from scripts.service import kazma_guard
KEEP = "--keep-this-database"

@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "data_dir", lambda **kw: tmp_path)
    monkeypatch.setattr(db, "_spawn_prober", Mock())
    monkeypatch.setattr(db, "_alert", Mock())
    monkeypatch.setattr(backend, "is_postgres", lambda: True)
    if db._server_of("postgresql://localhost/kazma") is None:
        monkeypatch.setattr(db, "_server_of", lambda url: ("localhost", "5432"))
        monkeypatch.setattr(db, "_database_of", lambda url: url.split("@")[-1].split("//")[-1])
    monkeypatch.setattr(db, "_probe", db._sign_in)
    row = dict(system_id="123", name="kazma", timeline="1", lsn=2**36)
    conn = Mock(spec=["transaction", "execute", "close"], transaction=nullcontext)
    conn.execute.side_effect = lambda sql: Mock(fetchone=lambda: (True, True) if sql == db.CAN_IDENTIFY else
                                                ("kazma", "folder") if "pg_settings" in sql else row)
    monkeypatch.setattr(pg, "driver_missing", lambda: None)
    for module in (backend, pg):
        monkeypatch.setattr(module, "get_database_url", lambda: "postgresql://localhost/kazma")
        monkeypatch.setattr(module, "require_postgres_driver", lambda: (Mock(connect=lambda *a, **k: conn, Error=RuntimeError), None))
    pool = object.__new__(pg.PostgresPool)
    pool._driver_errors, pool._dsn = (), backend.get_database_url()
    pool._pool = Mock(connection=lambda **kw: nullcontext(conn))
    monkeypatch.setattr(pg, "_pool", pool)
    assert pg.get_postgres_pool() is pool and db._state.watching
    return pool, row, tmp_path / "pg_witness.json"

@pytest.mark.parametrize("door,guard,n", [
    (pg.PostgresPool.connection, "check_connection(", 1), (pg.PostgresPool._space_checkout, "check_connection(", 1),
    (checkpoints_pg._reported_pool_class, "await _verify(", 2), (runtime_ownership._PostgresRuntimeLease.acquire, "check_connection(", 1),
    (state_backend.PostgresStateBackend._connect, "check_connection(", 1), (backends.PgvectorBackend._connect, "check_connection(", 1),
    (setup._record_server, "renew_witness(", 1), (postgres_upgrade.upgrade_postgres, "renew_witness(", 1),
    (postgres_compose_upgrade.upgrade_compose, "renew_witness(", 2), (app.KazmaAppBuilder._bootstrap_services, ".on_wrong =", 1)])
def test_doors(door, guard, n):
    code = "\n".join(line.split("#", 1)[0] for line in inspect.getsource(door).splitlines())
    assert code.count(guard) == n > code.replace(guard, "", 1).count(guard), door.__qualname__

@pytest.mark.parametrize("door", ["pool", "checkpoint", "mirror", "pgvector"])
@pytest.mark.parametrize("change", [{"lsn": 1}, {"system_id": "456"}, {"name": "old"}])
async def test_start_refuses_before_schema(server, monkeypatch, door, change):
    assert not db.needs_check(server[0], "postgresql://localhost/scratch") and db._sign_in()[0]
    server[1].update(change)
    monkeypatch.setitem(sys.modules, "psycopg", driver := pg.require_postgres_driver()[0])
    mirror = state_backend.PostgresStateBackend(server[0]._dsn)
    monkeypatch.setattr(mirror, "_open_connection", driver.connect)
    cursor = Mock(fetchone=AsyncMock(side_effect=[(True, True), server[1]]))
    class Pool:
        def connection(self, timeout):
            return nullcontext(Mock(spec=["execute"], execute=AsyncMock(return_value=cursor)))
    monkeypatch.setitem(sys.modules, "psycopg_pool", Mock(AsyncConnectionPool=Pool))
    with pytest.raises(pg.PostgresUnreachable):
        if door == "pool":
            with server[0].connection():
                pytest.fail("schema writer reached")
        elif door == "checkpoint":
            async with checkpoints_pg._reported_pool_class()().connection():
                pytest.fail("checkpoint writer reached")
        else:
            (mirror if door == "mirror" else backends.PgvectorBackend(dsn=server[0]._dsn))._connect()
    assert db.cached_reason() == db.WRONG
    with pytest.raises(ro.ReadOnlyStart):
        ro.read_only_after(0, since=1)

@pytest.mark.parametrize("bad", [None, "{", '{"lsn": 99}'])
def test_unknown_then_standby(server, monkeypatch, bad, caplog):
    pool, row, path = server
    if bad:
        path.write_text(bad)
    assert db._sign_in()[0]
    row.update(lsn=2**36 - 512, timeline="2")
    assert db._sign_in()[0] and json.loads(path.read_text())["lsn"] == 2**36 and caplog.text.count("cannot tell") == 1
    assert "pg_current_wal_lsn" in db.CAN_IDENTIFY and "pg_current_wal_lsn" not in db.witness_sql((True, False))
    row.update(lsn=None, timeline=None)
    assert db._sign_in()[0] and json.loads(path.read_text())["lsn"] == 2**36
    for url, system, accepted in (("localhost", "456", False), ("remote", "456", True), ("localhost", "456", False),
                                  ("localhost", "123", True), ("u:secret@localhost", "456", False)):
        monkeypatch.setattr(backend, "get_database_url", lambda h=url: f"postgresql://{h}/kazma")
        row.update(system_id=system)
        assert db._sign_in()[0] == accepted and url not in path.read_text() and "secret" not in path.read_text()

def test_history_limit(server, monkeypatch):
    for i in range(10):
        monkeypatch.setattr(backend, "get_database_url", lambda i=i: f"postgresql://db{i}/kazma")
        server[1].update(lsn=i)
        assert db._sign_in()[0]
    assert sorted(r["lsn"] for r in json.loads(server[2].read_text())["others"].values()) == list(range(1, 9))
    db.renew_witness()
    assert json.loads(server[2].read_text())["lsn"] == 8

def test_reconnect_cannot_resume(server, monkeypatch, caplog):
    pool, row, path = server
    db._state.on_wrong = ro._restart_normally
    monkeypatch.setattr("kazma_core.observability.supervisor_watch.request_guard_reload", reloads := Mock(return_value=False))
    monkeypatch.setattr(ro.os, "_exit", lambda code: pytest.fail("no guard: exited"))
    with pool.connection() as conn:
        assert path.exists()
    row.update(lsn=2**37)
    db._state.next_sample = 0
    with pool.connection():
        assert json.loads(path.read_text())["lsn"] == 2**37
    del conn._kazma_checked
    db.check_connection(state_backend._PooledConnection(None, conn))
    assert not db.needs_check(state_backend._PooledConnection(None, conn))
    db.note_failure("pool", reason="offline")
    row.update(lsn=2**36)
    db._probe_once()
    db._probe_once()
    assert reloads.call_count == 1 and "older" in caplog.text and db._alert.call_args.args[0] == "database.wrong" and "folder" not in str(db._alert.call_args)
    db.note_success("memory mirror")
    assert db.is_away()
    with pytest.raises(pg.PostgresUnreachable), pool.connection():
        pytest.fail("a writer got through")
    row.update(lsn=2**37)
    db._probe_once()
    assert not db.is_away()

def test_accepting_the_database(server, monkeypatch, tmp_path, capsys):
    assert db._sign_in()[0]
    monkeypatch.setattr(postgres_service, "read_record", lambda: {"postgres": {"wal_archive_dir": "fake"}})
    monkeypatch.setattr(wal_archive, "restore_to", lambda *a, **kw: [])
    assert setup.run_restore(["postgres", "--to", "2026-12-01", "--into", str(tmp_path)]) == 0
    server[1].update(lsn=42)
    db.note_failure("pool", reason=db.WRONG)
    assert not db._sign_in()[0] and KEEP in capsys.readouterr().out.splitlines()[-1]
    with monkeypatch.context() as patch:
        patch.setattr(backend, "get_database_url", lambda: "postgresql://other/kazma")
        assert setup.run(["postgres", KEEP]) == 0
    assert not db._sign_in()[0] and "accepts" in capsys.readouterr().out
    for flag in ("--check", "--dry-run"):
        assert setup.run(["postgres", KEEP, flag]) == 0 and not db._sign_in()[0] and "Nothing was changed." in capsys.readouterr().out
    assert setup.run(["postgres", KEEP]) == 0 and "kazma" in (out := capsys.readouterr().out) and "folder" in out
    db._probe_once()
    assert not db.is_away() and json.loads(server[2].read_text())["lsn"] == 42
    monkeypatch.setattr(backend, "get_database_url", lambda: None)
    assert setup.run(["postgres", KEEP]) and "configured" in capsys.readouterr().out

def test_switches_and_wrong_copy_page_and_alert(server, monkeypatch, tmp_path):
    missing = str(tmp_path / "gone")
    fake = Mock(start=AsyncMock(), stop=AsyncMock(), send=AsyncMock(), queue=asyncio.Queue())
    monkeypatch.setattr(gateway, "GatewayManager", lambda: fake)
    monkeypatch.setattr(chat_adapters, "ChatAdapters", Mock())
    monkeypatch.setattr(postgres_service, "read_record", lambda: {"postgres": dict(data_dir=missing, os="windows", port=5432, service="pg")})
    monkeypatch.setattr(settings_snapshot, "load_snapshot", lambda: settings_snapshot.SnapshotSettings({}, written_at=1))
    db.reset()
    db.note_failure("pool", reason=db.WRONG)
    monkeypatch.setattr(app.KazmaAppBuilder, "_load_env_files", Mock())
    monkeypatch.setattr("kazma_core.runtime_ownership.RuntimeOwnership", Mock())
    monkeypatch.setattr(app.KazmaAppBuilder, "_bootstrap_services", Mock(side_effect=ro.ReadOnlyStart(1)))
    with TestClient(app.create_app()) as client:
        assert db._state.watching
        for lang, word in (("en", "older"), ("ar", "كاظمه")):
            client.cookies.set("kazma-lang", lang)
            page = client.get("/chat").text
            assert word in page and missing not in page and KEEP in page and word in str(db._alert.call_args)
        assert client.post("/api/chat").status_code == 503
        ready = client.get("/health/ready")
        assert ready.status_code == 503 and kazma_guard._waits_for(ready.json()) == ("database",) and "older" in kazma_guard._health_failure_detail(ready.text)
        assert db._alert.call_count == 1 and db._alert.call_args.kwargs["severity"] == "critical" and missing in db._alert.call_args.args[2]
        asyncio.run(fake.on_message.call_args.args[0](gateway.IncomingMessage("slack", "slack:1", "hello")))
    db.reset()
    assert "kept" in fake.send.call_args.args[0].text and asyncio.run(ro.drain_inbox(fake)) == 1 and fake.queue.get_nowait().text == "hello"
