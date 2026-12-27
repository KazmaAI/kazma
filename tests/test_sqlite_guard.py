"""A plain close can drop every POSIX lock SQLite holds on that file."""
from __future__ import annotations

import builtins
import io
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest


@pytest.mark.parametrize("filename", ["live.db", "custom"])
def test_no_plain_open(tmp_path, monkeypatch, filename):
    from kazma_core import paths, store_registry
    from kazma_core.backup import universal
    from kazma_core.migration import exporter
    from kazma_core.spaces import space_move

    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setattr(paths, "data_dir", lambda **kw: root)
    monkeypatch.setattr(paths, "user_home", lambda: root)
    db = root / filename
    alias = root / "alias"
    seen = []
    original = builtins.open

    def watch(file, *args, **kwargs):
        if isinstance(file, (str, Path)) and Path(file).parent == root:
            seen.append(Path(file).name)
        return original(file, *args, **kwargs)

    with closing(sqlite3.connect(db)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA application_id=123")
        alias.hardlink_to(db)
        monkeypatch.setattr(io, "open", watch)
        monkeypatch.setattr(builtins, "open", watch)
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("per-file child"))
        mark = space_move._mark_of(db)
        assert store_registry._has_sqlite_header(alias)
        alias.unlink()
        failures = []
        exporter._copy_carried(root, tmp_path / "export", "data", failures, tmp_path, [])
        assert not failures
        assert universal._robust_copytree(root, tmp_path / "backup") >= 1
        assert not seen
        assert mark == 123
        for folder in ("export", "backup"):
            assert {p.name for p in (tmp_path / folder).iterdir()} == {filename}
            with closing(sqlite3.connect(tmp_path / folder / db.name)) as copy:
                assert copy.execute("PRAGMA application_id").fetchone() == (123,)


@pytest.mark.parametrize("reader", ["registry", "copy", "mark", "plain"])
@pytest.mark.parametrize("alias", [False, True])
def test_locks(tmp_path, reader, alias):
    from kazma_core.backup.data_files import copy_asset
    from kazma_core.security.child_env import tool_child_env
    from kazma_core.spaces.space_move import _mark_of
    from kazma_core.store_registry import _has_sqlite_header

    db = tmp_path / "live.db"
    wal = tmp_path / "live.db-wal"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA application_id=123")
        conn.execute("PRAGMA wal_checkpoint(FULL)").fetchall()
        path = db
        if alias:
            path = tmp_path / "alias"
            path.hardlink_to(db)
        if reader == "registry":
            assert _has_sqlite_header(path)
        elif reader == "copy":
            assert copy_asset(path, tmp_path / "snapshot")
        elif reader == "mark":
            assert _mark_of(path) == 123
        else:
            with path.open("rb") as f:
                assert len(f.read(16)) == 16
        assert wal.exists()
        code = ("import sqlite3, sys; c = sqlite3.connect(sys.argv[1]); "
                "assert c.execute('PRAGMA application_id').fetchone() == (123,); c.close()")
        subprocess.run([sys.executable, "-I", "-c", code, db], timeout=15, check=True, env=tool_child_env())
        assert wal.exists() == (reader != "plain" or os.name == "nt")


def test_probe(tmp_path, monkeypatch):
    from kazma_core.backup.data_files import copy_asset
    from kazma_core.store_registry import _has_sqlite_header

    path = tmp_path / "file"
    assert not _has_sqlite_header(tmp_path)
    assert not _has_sqlite_header(path)
    for content in (b"", b"SQLite format 3\x00", b"text" * 50):
        path.write_bytes(content)
        assert not _has_sqlite_header(path)

    whole = tmp_path / "whole"
    with closing(sqlite3.connect(whole)) as conn:
        conn.executescript("CREATE TABLE t (x); INSERT INTO t VALUES (zeroblob(20000));")
    path.write_bytes(whole.read_bytes()[:9000])  # half a copy: still a store, and copied as it is
    assert _has_sqlite_header(path)
    assert copy_asset(path, tmp_path / "kept")
    assert (tmp_path / "kept").read_bytes() == path.read_bytes()

    def denied(*args, **kwargs):
        raise error

    for error in (sqlite3.OperationalError("cannot open"), OSError("gone")):
        with monkeypatch.context() as patch:
            patch.setattr(sqlite3, "connect", denied)
            assert not _has_sqlite_header(path)


def test_guard(tmp_path, monkeypatch):
    from tests import _sqlite_guard

    root = tmp_path / "session"
    root.mkdir()
    guard = _sqlite_guard.SQLiteGuard(root)
    names = ("live.db", "live.db-wal", "live.db-shm", "test.sqlite3")
    for name in names:
        (root / name).touch()
    monkeypatch.setattr(_sqlite_guard, "session", guard)
    with closing(sqlite3.connect(root / "other.db")) as conn:
        conn.execute("SELECT 1")
    (tmp_path / "own.db").write_bytes(b"")
    guard.check()
    for name in names:
        (root / name).read_bytes()
        with pytest.raises(pytest.fail.Exception, match=name + ".*connect_read_only"):
            guard.check()
        guard.check()
