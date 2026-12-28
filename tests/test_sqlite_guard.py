"""A plain close can drop every POSIX lock SQLite holds on that file."""
from __future__ import annotations

import builtins
import io
import os
import sqlite3
import subprocess
import sys
import threading
from contextlib import closing, suppress
from pathlib import Path
from types import SimpleNamespace

import pytest

from kazma_core.backup import data_files
from kazma_core.backup.data_files import copy_asset
from kazma_core.db import sqlite_snapshot as snap
from kazma_core.migration import exporter
from kazma_core.security.child_env import tool_child_env
from kazma_core.store_registry import _has_sqlite_header


def _fails(error):
    def run(*args, **kwargs):
        raise error
    return run


@pytest.mark.parametrize("name", ["store.db", "مخزن #1 %20&x"])
def test_a_linked_database_is_copied_with_its_log(tmp_path, monkeypatch, name):
    (tmp_path / "disk").mkdir()
    link, target = tmp_path / name, tmp_path / "disk" / "other name"
    sqlite3.connect(target).close()
    link.symlink_to(target)
    with closing(sqlite3.connect(link)) as conn:  # on Windows the log lies beside the link
        conn.executescript("PRAGMA journal_mode=WAL; CREATE TABLE t(x); INSERT INTO t VALUES (7)")
        assert copy_asset(link, tmp_path / "copy")
        snap.snapshot_copy(link, tmp_path / "ro", read_only=True)
        snap.snapshot_copy(link, tmp_path / "rw")
        monkeypatch.chdir(tmp_path / "disk")
        snap.snapshot_copy(Path("..") / name, tmp_path / "relative")
        snap.snapshot_copy(("\\\\?\\" if os.name == "nt" else "") + str(link), tmp_path / "long", read_only=True)
    for copy in ("copy", "ro", "rw", "relative", "long"):
        with closing(sqlite3.connect(tmp_path / copy)) as conn:
            assert conn.execute("SELECT x FROM t").fetchall() == [(7,)]


def test_raw_copy_is_another_programs_and_names_its_failure(tmp_path, monkeypatch):
    ran = []

    def cut(args, **kw):
        ran.append(args[0])
        Path(args[-1]).touch()  # a cut part
        raise FileNotFoundError("no cp")

    monkeypatch.setattr(data_files, "os", SimpleNamespace(name="posix", path=os.path))
    monkeypatch.setattr(subprocess, "run", cut)
    for there, kind in ((True, OSError), (False, FileNotFoundError)):  # the callers skip a file that is gone, unsaid
        (tmp_path / "db").touch() if there else (tmp_path / "db").unlink()
        with pytest.raises(OSError, match="recovery copy") as said:
            data_files._raw(tmp_path / "db-journal", tmp_path / "out", tmp_path / "db")
        assert type(said.value) is kind and not (tmp_path / "out").exists()
    assert ran == ["/bin/cp"] * 2


@pytest.mark.parametrize("why", ["locked", "linked", "full", "rename"])
def test_a_copy_that_fails_leaves_nothing(tmp_path, monkeypatch, why):
    db, out = tmp_path / "db", tmp_path / "out"
    out.mkdir()
    with closing(sqlite3.connect(db)) as conn:
        conn.executescript("PRAGMA journal_mode=WAL; CREATE TABLE t(x)")
        monkeypatch.setattr(snap, "snapshot_copy", _fails(sqlite3.OperationalError("database is locked" if why == "locked" else "disk I/O error")))
        if why == "linked":
            monkeypatch.setattr(os.path, "islink", lambda path: str(path).endswith("-wal"))
        if why == "full":
            monkeypatch.setattr(data_files, "_raw", lambda src, dest, main: dest.touch() if src != db else _fails(OSError("no space left"))())
        if why == "rename":  # the database comes last, so it never lies there without its log
            monkeypatch.setattr(os, "replace", lambda a, b: Path(a).rename(b) if b != out / "db" else _fails(OSError(why))())
        with pytest.raises(OSError, match={"full": "space"}.get(why, why)):
            copy_asset(db, out / "db")
    assert [p.name for p in out.iterdir()] == (["db-wal"] if why == "rename" else [])


def test_busy(tmp_path):
    db, out = tmp_path / "db", tmp_path / "out"
    with closing(sqlite3.connect(db, check_same_thread=False)) as lock:
        lock.executescript("CREATE TABLE t(x); BEGIN EXCLUSIVE")
        release = threading.Timer(4, lock.rollback)
        release.start()
        try:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                snap.snapshot_copy(db, out, timeout_s=1)
            assert not out.exists()
            with closing(sqlite3.connect(":memory:")) as dest:
                with pytest.raises(sqlite3.OperationalError, match="locked"):
                    snap.snapshot_into(db, dest, timeout_s=0.1)
        finally:
            release.cancel()
            release.join()


@pytest.mark.parametrize("case", ["journal", "readonly", "alias", "corrupt", "damaged", "idle", "root", "asset"])
def test_assets(tmp_path, monkeypatch, case):
    from kazma_core.backup import universal as u

    folder, out = tmp_path / "data", tmp_path / "copy"
    folder.mkdir()
    out.mkdir()
    db, dest = folder / "custom", out / "custom"
    with closing(sqlite3.connect(db)) as c:
        c.executescript("CREATE TABLE t(x); INSERT INTO t VALUES (zeroblob(20000));")
        if case != "journal":
            c.execute("PRAGMA journal_mode=WAL")
    if case == "journal":
        code = """import sqlite3, sys, os
c = sqlite3.connect(sys.argv[1])
c.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(499)])
c.commit()
c.executescript("PRAGMA cache_size=2; BEGIN; UPDATE t SET x=zeroblob(10000);")
os._exit(0)"""
        subprocess.run([sys.executable, "-I", "-c", code, db], check=True, timeout=15, env=tool_child_env())
        journal = folder / "custom-journal"
        before = (db.read_bytes(), journal.read_bytes())
        assert not copy_asset(journal, out / journal.name)
        failures = []
        exporter._copy_carried(folder, out, "data", failures, tmp_path, [])
        assert not failures
        assert (db.read_bytes(), journal.read_bytes()) == before
        with closing(sqlite3.connect(dest)) as restored:
            assert restored.execute("SELECT count(*), sum(x) FROM t").fetchone() == (500, 124251)
    elif case == "idle":
        os.utime(db, (1000000000, 1000000000))
        db.chmod(0o600)
        assert copy_asset(db, dest)
        assert list(folder.iterdir()) == [db]
        assert (db.stat().st_mode, db.stat().st_mtime) == (dest.stat().st_mode, dest.stat().st_mtime)
    elif case == "damaged":
        db.write_bytes(db.read_bytes()[:9000])
        shm = folder / "custom-shm"
        shm.write_bytes(b"coordination")
        assert not copy_asset(shm, out / shm.name)
        db.write_bytes(b"damaged" * 99)  # no header: byte for byte, by the way that keeps the locks
        monkeypatch.setattr(data_files, "_raw", lambda src, dest: dest.write_bytes(b"raw"))
        assert copy_asset(db, dest) and dest.read_bytes() == b"raw"
    else:
        with closing(sqlite3.connect(db)) as c:
            c.execute("PRAGMA application_id=987")
            if case == "alias":
                (alias := folder / "alias").hardlink_to(db)
                assert copy_asset(alias, dest) and dest.stat().st_size
                monkeypatch.setattr(snap, "snapshot_copy", _fails(sqlite3.OperationalError("disk I/O error")))
                assert copy_asset(alias, out / "again") and (out / "again").stat().st_size == db.stat().st_size
                return
            if case in ("root", "asset"):
                monkeypatch.setattr(u, "_data_dir", lambda: folder / "data")
                monkeypatch.setattr(u, "_ALWAYS_ROOT", ("custom",))
                u._copy_root_artifacts(out) if case == "root" else u._copy_assets(folder, out)
            else:
                if case == "readonly":
                    monkeypatch.setattr(snap, "snapshot_copy", _fails(sqlite3.OperationalError("attempt to write a readonly database")))
                else:
                    monkeypatch.setattr(snap, "is_database", lambda p, *, damaged=False: damaged)
                assert copy_asset(db, dest)
            with closing(sqlite3.connect(dest)) as restored:
                assert restored.execute("PRAGMA application_id").fetchone() == (987,)


@pytest.mark.parametrize("filename", ["live.db", "custom"])
def test_no_plain_open(tmp_path, monkeypatch, filename):
    from kazma_core import paths, store_registry
    from kazma_core.backup import universal
    from kazma_core.spaces import space_move

    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setattr(paths, "data_dir", lambda **kw: root)
    monkeypatch.setattr(paths, "user_home", lambda: root)
    db, alias = root / filename, root / "alias"
    seen, original = [], builtins.open

    def watch(file, *args, **kwargs):
        if isinstance(file, (str, Path)) and Path(file).parent == root:
            seen.append(Path(file).name)
        return original(file, *args, **kwargs)

    with closing(sqlite3.connect(db)) as conn:
        conn.executescript("PRAGMA journal_mode=WAL; PRAGMA application_id=123")
        alias.hardlink_to(db)
        monkeypatch.setattr(io, "open", watch)
        monkeypatch.setattr(builtins, "open", watch)
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("per-file child"))
        assert space_move._mark_of(db) == 123 and store_registry._has_sqlite_header(alias)
        alias.unlink()
        failures = []
        exporter._copy_carried(root, tmp_path / "export", "data", failures, tmp_path, [])
        assert not failures
        assert universal._robust_copytree(root, tmp_path / "backup") >= 1
        assert not seen
        for folder in ("export", "backup"):
            assert {p.name for p in (tmp_path / folder).iterdir()} == {filename}
            with closing(sqlite3.connect(tmp_path / folder / db.name)) as copy:
                assert copy.execute("PRAGMA application_id").fetchone() == (123,)


@pytest.mark.parametrize("reader", ["registry", "copy", "mark", "plain"])
@pytest.mark.parametrize("alias", [False, True])
def test_locks(tmp_path, reader, alias):
    from kazma_core.spaces.space_move import _mark_of

    db, wal = tmp_path / "live.db", tmp_path / "live.db-wal"
    with closing(sqlite3.connect(db)) as conn:
        conn.executescript("PRAGMA journal_mode=WAL; PRAGMA application_id=123; PRAGMA wal_checkpoint(FULL)")
        path = db
        if alias:
            (path := tmp_path / "alias").hardlink_to(db)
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
    path = tmp_path / "file"
    assert not _has_sqlite_header(tmp_path) and not _has_sqlite_header(path)
    for content in (b"", b"SQLite format 3\x00", b"text" * 50):
        path.write_bytes(content)
        assert not _has_sqlite_header(path)

    whole = tmp_path / "whole"
    with closing(sqlite3.connect(whole)) as conn:
        conn.executescript("CREATE TABLE t (x); INSERT INTO t VALUES (zeroblob(20000));")
    with closing(sqlite3.connect(tmp_path / "new")) as conn:  # a first write larger than the cache: no header yet
        conn.executescript("BEGIN; CREATE TABLE t (x); INSERT INTO t VALUES (zeroblob(5000000));")
        assert _has_sqlite_header(tmp_path / "new")

    # A damaged first page or half a copy: still a store, and copied as it is.
    for left in (whole.read_bytes()[:16] + b"rows" * 50, whole.read_bytes()[:9000]):
        path.write_bytes(left)
        assert _has_sqlite_header(path) and copy_asset(path, tmp_path / "kept")
        assert (tmp_path / "kept").read_bytes() == left

    for error in (sqlite3.OperationalError("cannot open"), OSError("gone")):
        with monkeypatch.context() as patch:
            patch.setattr(sqlite3, "connect", _fails(error))
            assert not _has_sqlite_header(path)


@pytest.mark.parametrize("suffix", ["-journal", "-shm", "-wal"])
def test_recovery_copy(tmp_path, monkeypatch, suffix):
    from tests.test_file_moves import _junction

    disk, link = tmp_path / "disk", tmp_path / "link"
    disk.mkdir()
    _junction(link, disk)
    src = link / ("missing-wal" if suffix == "-wal" else "empty")
    src.touch()
    if suffix != "-wal":
        Path(str(src) + suffix).touch()
    seen = []
    monkeypatch.setattr(data_files, "_raw", lambda path, dest: seen.append(path))
    assert copy_asset(src, tmp_path / "out")
    assert seen == [src if os.name == "nt" else src.resolve()]


def test_failed_plain_copy(tmp_path, monkeypatch):
    src, dest = tmp_path / "broken", tmp_path / "out"
    src.write_bytes(b"broken" * 100)

    def full(source, target):
        target.write_bytes(b"cut")
        raise OSError("disk full")

    monkeypatch.setattr(data_files.shutil, "copy2", full)
    with pytest.raises(OSError, match="disk full"):
        copy_asset(src, dest)
    assert not dest.exists()
    monkeypatch.setattr(Path, "unlink", _fails(PermissionError("held")))
    with pytest.raises(OSError, match="disk full"):
        copy_asset(src, dest)


@pytest.mark.parametrize("name", ["notes.txt", "app-wal", "data", "مخزن"])
def test_a_failed_copy_removes_nothing_that_was_there(tmp_path, name):
    """`backups.extra_paths` with a full path makes the target the person's own file."""
    src = tmp_path / name
    if name == "data":
        with closing(sqlite3.connect(src)) as db:
            db.execute("CREATE TABLE t(x)")
    else:
        src.write_bytes(b"mine")
    before = src.read_bytes()
    with suppress(OSError, sqlite3.Error):
        copy_asset(src, src)
    assert src.read_bytes() == before
    with pytest.raises(OSError):
        data_files._raw(tmp_path / "gone", src)
    with pytest.raises(OSError):
        copy_asset(tmp_path / "gone", src)
    assert src.read_bytes() == before


def test_a_whole_copy_stays_when_its_date_is_refused(tmp_path, monkeypatch):
    src, dest = tmp_path / "notes", tmp_path / "out"
    src.write_bytes(b"whole")

    def dateless(source, target):
        target.write_bytes(source.read_bytes())
        raise PermissionError("chmod")

    monkeypatch.setattr(data_files.shutil, "copy2", dateless)
    with pytest.raises(PermissionError, match="chmod"):
        copy_asset(src, dest)
    assert dest.read_bytes() == b"whole"


@pytest.mark.skipif(os.name != "nt", reason="Windows allows half a character in a name")
def test_a_name_with_half_a_character_is_copied(tmp_path):
    src = tmp_path / "cut \ud83d"
    src.write_bytes(b"text" * 100)
    assert copy_asset(src, tmp_path / "out") and (tmp_path / "out").read_bytes() == b"text" * 100


@pytest.mark.skipif(os.name == "nt", reason="POSIX copies follow the link first")
def test_a_side_file_is_known_by_the_links_own_name(tmp_path):
    from tests.test_file_moves import _junction

    db, other = tmp_path / "custom", tmp_path / "disk"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE t(x)")
    other.mkdir()
    (other / "note").write_bytes(b"n")
    _junction(tmp_path / "custom-wal", other / "note")
    assert not copy_asset(tmp_path / "custom-wal", tmp_path / "out")


@pytest.mark.skipif(os.name == "nt", reason="only POSIX drops a lock when another handle closes")
def test_a_link_to_shared_memory_keeps_its_lock(tmp_path):
    db, link = tmp_path / "live.db", tmp_path / "other-shm"
    with closing(sqlite3.connect(db)) as conn:
        conn.executescript("PRAGMA journal_mode=WAL; CREATE TABLE t(x)")
        link.symlink_to(f"{db}-shm")
        assert copy_asset(link, tmp_path / "out")
        # Byte 128 is the one every open connection holds.
        code = "import fcntl, sys; fcntl.lockf(open(sys.argv[1], 'r+b'), fcntl.LOCK_EX | fcntl.LOCK_NB, 1, 128)"
        taken = subprocess.run([sys.executable, "-I", "-c", code, link], capture_output=True, timeout=15, env=tool_child_env())
        assert b"BlockingIOError" in taken.stderr


@pytest.mark.skipif(os.name != "nt", reason="Windows extended path syntax")
def test_extended_probe(tmp_path):
    path = Path("\\\\?\\" + str(tmp_path / "مخزن # %41"))
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE t(x)")
    assert snap.is_database(path)
    snap.snapshot_copy(path, tmp_path / "out")


def test_guard(tmp_path, monkeypatch, request):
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
        with pytest.raises(pytest.fail.Exception, match=name + r" \(in .*test_guard.*connect_read_only"):
            guard.check()
        guard.check()
    (root / "live.db").read_bytes()
    [root_conftest] = [plugin for plugin in request.config.pluginmanager.get_plugins()
                       if getattr(plugin, "_sqlite_guard", None) is _sqlite_guard]
    teardown = root_conftest.pytest_runtest_teardown(None, None)
    next(teardown)
    with pytest.raises(pytest.fail.Exception, match="live.db"):  # every test's end asks the guard
        teardown.send(None)


def test_snapshot_removes_failed_journal(tmp_path, monkeypatch):
    dest = tmp_path / "out"
    journal = tmp_path / "out-journal"

    class Source:
        def backup(self, target, **kwargs):
            journal.touch()
            raise sqlite3.OperationalError("full")

        def close(self):
            pass

    monkeypatch.setattr(snap, "_open_source", lambda *args: Source())
    with pytest.raises(sqlite3.OperationalError, match="full"):
        snap.snapshot_copy(tmp_path / "db", dest)
    assert not dest.exists() and not journal.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX SQLite keeps recovery files beside the link target")
def test_link_target_recovery(tmp_path, monkeypatch):
    db, link = tmp_path / "db", tmp_path / "alias"
    link.symlink_to(db)
    with closing(sqlite3.connect(db)) as conn:
        conn.executescript("PRAGMA journal_mode=WAL; CREATE TABLE t(x)")
        calls = []
        monkeypatch.setattr(snap, "snapshot_copy", lambda src, dest, read_only: calls.append((src, read_only)) or dest.touch())
        assert copy_asset(link, tmp_path / "out")
        assert calls == [(db.resolve(), True)]


@pytest.mark.skipif(os.name != "nt", reason="Windows UNC and extended names")
def test_windows_addresses():
    from urllib.parse import unquote

    for name in (r"\\server\share\a # %41", "\\\\?\\C:\\" + "abc\\" * 140 + "db"):
        uri = snap._source_uri(name)
        assert uri.startswith("file:\\") and "?" not in uri and "#" not in uri
        assert unquote(uri[5:]) == name
