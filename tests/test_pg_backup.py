"""Unit tests for kazma_core.db.pg_backup (no live Postgres needed).

The pg_dump side is faked by monkeypatching the pg_bridge entry point, so
these tests cover the module's own logic: SoT parity, config kill-switches,
atomic+validated dump handling, retention pruning, and schema verification.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from kazma_core.db import pg_backup

# Verified against a real Postgres; the CI Postgres job runs every test
# carrying this marker (scripts/postgres_suite.py).
pytestmark = pytest.mark.postgres


class _NoConfigStore:
    """ConfigStore stub — unit tests must never touch the real settings store
    (the dev .env points at a live Postgres, and get_config_store() would
    connect/block on it)."""

    def get(self, key: str, default=None):
        return default


@pytest.fixture(autouse=True)
def _isolated_config_store(monkeypatch: pytest.MonkeyPatch) -> None:
    import kazma_core.config_store as config_store

    monkeypatch.setattr(config_store, "get_config_store", lambda: _NoConfigStore())


# ── fakes ──────────────────────────────────────────────────────────────────


class _FakeCursor:
    def __init__(self, tables: list[str]) -> None:
        self._tables = tables

    def __enter__(self) -> "_FakeCursor":
        return self

    def __exit__(self, *a: object) -> bool:
        return False

    def execute(self, sql: str) -> None:  # noqa: ARG002
        pass

    def fetchall(self) -> list[dict[str, str]]:
        # Mirror the real PostgresPool (psycopg dict_row factory): rows are
        # dict-like keyed by column name, NOT tuple-indexed. Indexing row[0]
        # would raise KeyError: 0 — this is what verify_required_pg_tables
        # must handle.
        return [{"tablename": t} for t in self._tables]


class _FakeConn:
    def __init__(self, tables: list[str]) -> None:
        self._tables = tables

    def __enter__(self) -> "_FakeConn":
        return self

    def __exit__(self, *a: object) -> bool:
        return False

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self._tables)


class _FakePool:
    def __init__(self, tables: list[str] | None = None, *, broken: bool = False) -> None:
        self._tables = tables or []
        self._broken = broken

    def connection(self) -> _FakeConn:
        if self._broken:
            raise RuntimeError("pool down")
        return _FakeConn(self._tables)


def _fake_dump_database(dsn: str, out_path, *, progress=None, tables=None, magic: bytes = b"PGDMP") -> None:
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_bytes(magic + b"\x00" * 2048)


# ── SoT parity ─────────────────────────────────────────────────────────────


def test_kazma_pg_tables_cover_all_shared_state() -> None:
    """Every table that lives in Postgres must be in the backup SoT list."""
    expected = {
        "checkpoints",
        "checkpoint_blobs",
        "checkpoint_writes",
        "checkpoint_migrations",
        "kazma_settings",
        "kazma_chat_sessions",
        "kazma_swarm_tasks",
        "kazma_swarm_worker_metrics",
        "kazma_platform_users",
        "kazma_web_sessions",
        "document_jobs",
        "document_job_events",
        "document_intake_reservations",
        "document_intake_mutex",
        "documents",
        "document_blobs",
        "document_versions",
        "document_artifacts",
        "document_acl",
        "document_tombstones",
        "document_chunks",
        "document_audit_events",
        # The memory state mirror (Memory audit M06).
        "kazma_episodes",
        "kazma_beliefs",
    }
    assert set(pg_backup.KAZMA_PG_TABLES) == expected
    # No duplicates — a dup would produce redundant pg_dump -t flags.
    assert len(pg_backup.KAZMA_PG_TABLES) == len(set(pg_backup.KAZMA_PG_TABLES))


def test_kazma_pg_tables_covers_document_ddl() -> None:
    """H-13: every document PG table, including intake ownership, is backed up."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "kazma-core" / "kazma_core" / "documents"
    names: set[str] = set()
    for fname in ("repository_pg.py", "jobs_pg.py", "admission.py"):
        src = (root / fname).read_text(encoding="utf-8")
        names.update(re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", src))
    missing = names - set(pg_backup.KAZMA_PG_TABLES)
    assert not missing, f"document PG tables missing from KAZMA_PG_TABLES: {sorted(missing)}"


# ── config ─────────────────────────────────────────────────────────────────


def test_get_pg_backup_config_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KAZMA_PG_BACKUP_ENABLED", raising=False)
    monkeypatch.delenv("KAZMA_PG_BACKUP_RETENTION", raising=False)
    cfg = pg_backup.get_pg_backup_config()
    # 3, not 7: the local .dump files are staging at 1.67 GB apiece, and
    # restic keeps the real history deduplicated under KEEP_POLICY. Lowered
    # when the backup loop went 6-hourly (2026-08-30).
    assert cfg == {"enabled": True, "retention": 3}


def test_get_pg_backup_config_env_kill_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KAZMA_PG_BACKUP_ENABLED", "0")
    monkeypatch.setenv("KAZMA_PG_BACKUP_RETENTION", "3")
    cfg = pg_backup.get_pg_backup_config()
    assert cfg == {"enabled": False, "retention": 3}


def test_get_pg_backup_config_retention_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KAZMA_PG_BACKUP_RETENTION", "0")
    assert pg_backup.get_pg_backup_config()["retention"] == 3


def test_pg_backup_enabled_false_on_sqlite(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KAZMA_DB_BACKEND", "sqlite")
    monkeypatch.delenv("KAZMA_PG_BACKUP_ENABLED", raising=False)
    assert pg_backup.pg_backup_enabled() is False


def test_pg_backup_enabled_true_on_postgres(monkeypatch: pytest.MonkeyPatch) -> None:
    # Set ONLY the backend flag (the shield reverts it to sqlite if a real
    # DSN var is set). is_postgres() reads the flag; no DSN needed here.
    monkeypatch.setenv("KAZMA_DB_BACKEND", "postgres")
    monkeypatch.delenv("KAZMA_PG_BACKUP_ENABLED", raising=False)
    assert pg_backup.pg_backup_enabled() is True


def test_pg_backup_enabled_kill_switch_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KAZMA_DB_BACKEND", "postgres")
    monkeypatch.setenv("KAZMA_PG_BACKUP_ENABLED", "false")
    assert pg_backup.pg_backup_enabled() is False


# ── dump ───────────────────────────────────────────────────────────────────


@pytest.fixture()
def _pg_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Backend flag is shield-safe to set directly; the DSN is NOT — the root
    # shield strips KAZMA_DATABASE_URL (and reverts the backend to sqlite when
    # it's set). These tests mock dump_database, so monkeypatch the DSN getter
    # instead of putting a real-looking DSN in the environment.
    monkeypatch.setenv("KAZMA_DB_BACKEND", "postgres")
    monkeypatch.delenv("KAZMA_PG_BACKUP_ENABLED", raising=False)
    import kazma_core.db.backend as _backend_mod

    monkeypatch.setattr(
        _backend_mod, "get_database_url",
        lambda: "postgresql://u:p@127.0.0.1:5433/kazma",
    )
    monkeypatch.setattr(pg_backup.availability, "_sign_in", lambda: (True, None))
    monkeypatch.setattr(pg_backup, "pg_backup_dir", lambda: tmp_path)
    return tmp_path


def test_perform_pg_backup_writes_atomic_validated_dump(
    _pg_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out_dir = _pg_env
    from kazma_core.migration import pg_bridge

    monkeypatch.setattr(pg_bridge, "dump_database", _fake_dump_database)

    result = pg_backup.perform_pg_backup(retention=3)
    assert result is not None and result.exists()
    assert result.name.startswith("pg_shared_") and result.suffix == ".dump"
    assert result.read_bytes()[:5] == b"PGDMP"
    # No .tmp leftovers after the atomic rename.
    assert not list(out_dir.glob(".*.tmp"))
    assert len(list(out_dir.glob("pg_shared_*.dump"))) == 1

    # Lose the database only once the dump exists, before it can replace a good copy.
    monkeypatch.setattr(pg_backup.availability, "is_away", lambda: any(out_dir.glob(".*.tmp")))
    assert pg_backup.perform_pg_backup() is None and not list(out_dir.glob(".*.tmp"))


def test_perform_pg_backup_discards_corrupt_dump(
    _pg_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kazma_core.migration import pg_bridge

    def _corrupt(dsn: str, out_path, *, progress=None, tables=None) -> None:
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_bytes(b"GARBAGE" * 512)

    monkeypatch.setattr(pg_bridge, "dump_database", _corrupt)
    result = pg_backup.perform_pg_backup(retention=3)
    assert result is None
    assert not list(_pg_env.glob("pg_shared_*.dump"))


def test_perform_pg_backup_noop_when_disabled(
    _pg_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KAZMA_PG_BACKUP_ENABLED", "0")
    from kazma_core.migration import pg_bridge

    called: list[bool] = []
    monkeypatch.setattr(
        pg_bridge, "dump_database",
        lambda *a, **k: called.append(True),
    )
    assert pg_backup.perform_pg_backup() is None
    assert not called


def test_perform_pg_backup_passes_table_filter(
    _pg_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kazma_core.migration import pg_bridge

    seen: dict[str, object] = {}

    def _capture(dsn: str, out_path, *, progress=None, tables=None) -> None:
        seen["tables"] = tables
        _fake_dump_database(dsn, out_path)

    monkeypatch.setattr(pg_bridge, "dump_database", _capture)
    pg_backup.perform_pg_backup(retention=3)
    # The whole point of the incident fix: dump ONLY Kazma's tables, never
    # a foreign app's tables sharing the same database.
    assert seen["tables"] == pg_backup.KAZMA_PG_TABLES


# ── retention ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("env", "expected"), [(None, 2), (" ", 2), ("4", 4), ("0", 3), ("-2", 3), ("bad", 3)])
def test_live_retention(_pg_env, monkeypatch, caplog, env, expected):
    from kazma_core.migration import pg_bridge

    monkeypatch.setattr("kazma_core.config_store.get_config_store", lambda: {"backups.pg.retention": 2})
    monkeypatch.setattr(pg_bridge, "dump_database", _fake_dump_database)
    if env is None:
        monkeypatch.delenv("KAZMA_PG_BACKUP_RETENTION", raising=False)
    else:
        monkeypatch.setenv("KAZMA_PG_BACKUP_RETENTION", env)
    for i in range(4):
        _fake_dump_database("", _pg_env / f"pg_shared_100000000{i}.dump")
    newest = pg_backup.perform_pg_backup()
    assert newest is not None and newest.exists()
    assert len(list(_pg_env.glob("pg_shared_*.dump"))) == expected
    if expected == 3:
        assert "KAZMA_PG_BACKUP_RETENTION" in caplog.text


@pytest.mark.parametrize("override", [True, False])
def test_dump_directory(tmp_path, monkeypatch, override):
    from kazma_core.backup import restore_drill, universal

    monkeypatch.setattr("kazma_core.paths.data_dir", lambda **_: tmp_path)
    monkeypatch.setattr(universal, "_data_dir", lambda: tmp_path)
    monkeypatch.setattr(pg_backup, "pg_backup_enabled", lambda: True)
    monkeypatch.delenv("KAZMA_BACKUPS_DIR", raising=False)
    if override:
        monkeypatch.setenv("KAZMA_BACKUPS_DIR", str(tmp_path / "custom"))
    folder = tmp_path / ("custom" if override else "backups") / "pg"
    assert pg_backup.pg_backup_dir() == folder
    old = folder / "pg_shared_1000000000.dump"
    new = folder / "pg_shared_1000000001.dump"
    for path in (old, new):
        _fake_dump_database("", path)
    assert pg_backup.prune_pg_backups(retention=1) == 1
    assert not old.exists()
    assert pg_backup.latest_pg_backup() == restore_drill._latest_pg_dump() == new
    state = universal._pg_dump_state()
    assert state["ok"], state
    assert state["dump"] == new.name and state["generations"] == 1


@pytest.mark.parametrize(("keep", "expected"), [(1, 1), (0, 3), (-2, 3), ("bad", 3)])
def test_prune_protects_good_dumps(_pg_env, keep, expected):
    good = [_pg_env / f"pg_shared_{i}.dump" for i in range(4)]
    for path in good:
        _fake_dump_database("", path)
    _fake_dump_database("", _pg_env / ".pg_shared_4.dump.tmp")
    (_pg_env / "pg_shared_5.dump").write_bytes(b"PGDMP")
    _fake_dump_database("", _pg_env / "pg_shared_6.dump", magic=b"ERROR")
    pg_backup.prune_pg_backups(retention=keep)
    assert [p for p in good if p.exists()] == good[-expected:]
    assert pg_backup.latest_pg_backup() == good[-1]


def test_repair_shipped_retention():
    from types import SimpleNamespace

    from kazma_core.config_store import ConfigStore, _MISSING
    from scripts.shipped_defaults import current_defaults

    key = "backups.pg.retention"
    shipped = current_defaults()
    assert shipped[key] == 3
    for value, expected in ((7, 3), (5, 5)):
        rows = {key: value}
        store = SimpleNamespace(
            _db_get_raw=lambda name: rows.get(name, _MISSING),
            batch_set=lambda writes: rows.update({k: v for k, v, _ in writes}),
        )
        ConfigStore.apply_retired_defaults(store, shipped)
        assert rows[key] == expected
        rows[key] = 7
        assert ConfigStore.apply_retired_defaults(store, shipped) == []
        assert rows[key] == 7


@pytest.mark.parametrize(("future", "keep"), [(1, 1), (3, 1), (3, 3)])
def test_repair_future(_pg_env, monkeypatch, future, keep):
    from kazma_core.migration import pg_bridge

    monkeypatch.setattr(pg_bridge, "dump_database", _fake_dump_database)
    for i in range(future):
        path = _pg_env / f"pg_shared_{i}.dump"
        _fake_dump_database("", path)
        os.utime(path, (2100000000, 2100000000))
    new = pg_backup.perform_pg_backup(retention=keep)
    assert new and new.exists()
    assert len(list(_pg_env.glob("*.dump"))) == keep


def test_repair_vanished(_pg_env, monkeypatch):
    from kazma_core.migration import pg_bridge

    monkeypatch.setattr(pg_bridge, "dump_database", _fake_dump_database)
    gone = _pg_env / "pg_shared_0.dump"
    check = pg_backup._is_valid_dump

    def vanish(path):
        valid = check(path)
        if path == gone:
            gone.unlink()
        return valid

    monkeypatch.setattr(pg_backup, "_is_valid_dump", vanish)
    _fake_dump_database("", gone)
    new = pg_backup.perform_pg_backup()
    assert new and new.exists()
    _fake_dump_database("", gone)
    assert pg_backup.latest_pg_backup() == new


@pytest.mark.parametrize("bad", [0, -2, "bad"])
def test_repair_setting(bad, monkeypatch, caplog):
    from kazma_core.settings_validation import SettingRejected, validate_setting

    key = "backups.pg.retention"
    monkeypatch.delenv("KAZMA_PG_BACKUP_RETENTION", raising=False)
    monkeypatch.setattr("kazma_core.config_store.get_config_store", lambda: {key: bad})
    assert pg_backup.get_pg_backup_config()["retention"] == 3
    assert key in caplog.text
    with pytest.raises(SettingRejected):
        validate_setting(key, bad)


def test_repair_unavailable(_pg_env, monkeypatch, caplog):
    def unavailable():
        raise OSError("offline")

    monkeypatch.setattr("kazma_core.config_store.get_config_store", unavailable)
    for i in range(5):
        _fake_dump_database("", _pg_env / f"pg_shared_{i}.dump")
    assert pg_backup.prune_pg_backups() == 0
    assert len(list(_pg_env.glob("*.dump"))) == 5
    assert "prun" in caplog.text


def test_repair_damage(_pg_env, monkeypatch, caplog):
    from kazma_core.backup import universal

    monkeypatch.setattr(pg_backup, "pg_backup_enabled", lambda: True)
    paths = [_pg_env / f"pg_shared_{i}.dump" for i in range(5)]
    for path, age in zip(paths, (1, 2, 2, 3, 4), strict=True):
        _fake_dump_database("", path, magic=b"PGDMP" if path in paths[1:4:2] else b"ERROR")
        os.utime(path, (age, age))
    state = universal._pg_dump_state()
    assert state["generations"] == 2 and state["dump"] == paths[3].name
    assert pg_backup.prune_pg_backups(retention=2) == 1
    assert not paths[0].exists() and all(p.exists() for p in paths[1:])
    assert "3 damaged" in caplog.text


def test_prune_pg_backups_keeps_newest_n(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pg_backup, "pg_backup_dir", lambda: tmp_path)
    for i in range(5):
        f = tmp_path / f"pg_shared_{1000 + i}.dump"
        _fake_dump_database("", f)
        f.touch()  # ensure mtime ordering follows creation order

    deleted = pg_backup.prune_pg_backups(retention=2)
    assert deleted == 3
    remaining = sorted(tmp_path.glob("pg_shared_*.dump"))
    assert [f.name for f in remaining] == ["pg_shared_1003.dump", "pg_shared_1004.dump"]


def test_latest_pg_backup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pg_backup, "pg_backup_dir", lambda: tmp_path)
    assert pg_backup.latest_pg_backup() is None
    old = tmp_path / "pg_shared_1000.dump"
    _fake_dump_database("", old)
    new = tmp_path / "pg_shared_2000.dump"
    _fake_dump_database("", new)
    new.touch()
    assert pg_backup.latest_pg_backup() == new


# ── schema verification ────────────────────────────────────────────────────


def test_verify_required_pg_tables_reports_missing() -> None:
    present = ["checkpoints", "kazma_settings", "checkpoint_blobs"]
    missing = pg_backup.verify_required_pg_tables(_FakePool(present))
    assert missing is not None
    assert "checkpoints" not in missing
    assert "kazma_chat_sessions" in missing
    assert "document_jobs" in missing
    assert len(missing) == len(pg_backup._required_pg_tables()) - len(present)


def _state_backend(monkeypatch, name: str) -> None:
    cfg = {"state": {"provider": name, "url": "postgresql://x/y" if name == "postgres" else ""}}
    monkeypatch.setattr("kazma_core.memory.state_backend._cfg", lambda: cfg)


def test_the_memory_mirror_is_required_when_memory_mirrors_to_postgres(monkeypatch) -> None:
    """Memory audit M06: with memory's state backend on Postgres the mirror's
    tables are recall's store -- boot names them when they are gone."""
    _state_backend(monkeypatch, "postgres")
    present = [t for t in pg_backup.KAZMA_PG_TABLES if t not in ("kazma_episodes", "kazma_beliefs")]
    assert pg_backup.verify_required_pg_tables(_FakePool(present)) == ["kazma_episodes", "kazma_beliefs"]


def test_the_memory_mirror_is_not_required_without_it(monkeypatch) -> None:
    """Negative control: an install whose memory stays local has no mirror
    tables, and boot must not call them missing."""
    _state_backend(monkeypatch, "sqlite")
    present = [t for t in pg_backup.KAZMA_PG_TABLES if t not in ("kazma_episodes", "kazma_beliefs")]
    assert pg_backup.verify_required_pg_tables(_FakePool(present)) == []


def test_verify_required_pg_tables_all_present() -> None:
    missing = pg_backup.verify_required_pg_tables(_FakePool(pg_backup.KAZMA_PG_TABLES))
    assert missing == []


def test_verify_required_pg_tables_none_when_pool_down() -> None:
    # "None" means unknown — callers must not interpret it as all-present.
    assert pg_backup.verify_required_pg_tables(_FakePool(broken=True)) is None
