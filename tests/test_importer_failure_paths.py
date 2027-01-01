"""A migration import that stops leaves the target as it was
(audit 2026-10-26 AUD-003, AUD-004).

AUD-003: the pre-swap backup's result was ignored, and the rollback took "no
backup file" for "the file did not exist before" and deleted it -- a failed
backup followed by a failed install lost the live database both ways.

AUD-004: the bundle's vault key was written into ``.env`` and the target's
vault.db moved aside BEFORE the preflight checks that can still stop the
import. An import that stopped there ("Live SQLite files were not modified")
left every secret on the target unreadable.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import DEFAULT, Mock, patch

import pytest

from kazma_core.migration import importer
from kazma_core.migration.bundle import BUNDLE_VERSION, Manifest
from kazma_core.migration.importer import import_bundle
from kazma_core.migration.vault_pairing import sync_vault_key
from kazma_core.stores import workspaces
from tests.test_space_file_walks import OUTSIDE, _junction, _plant_links


def _sqlite_bytes(tmp: Path, name: str, marker: str) -> bytes:
    path = tmp / f"src-{name}"
    _write_sqlite(path, marker)
    return path.read_bytes()


def _write_sqlite(path: Path, marker: str) -> None:
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("CREATE TABLE t (v TEXT)")
        conn.execute("INSERT INTO t VALUES (?)", (marker,))
        conn.commit()
    finally:
        conn.close()


def _marker(path: Path) -> str:
    conn = sqlite3.connect(str(path))
    try:
        row = conn.execute("SELECT v FROM t").fetchone()
    finally:
        conn.close()
    return str(row[0]) if row else ""


def _bundle(path: Path, files: dict[str, bytes | str]) -> Path:
    hashes = {
        name: hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()
        for name, data in files.items()
    }
    manifest = Manifest(
        bundle_version=BUNDLE_VERSION, source_workspace_root="",
        source_data_dir="", file_hashes=hashes,
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("manifest.json", manifest.to_json())
        for name, content in files.items():
            zf.writestr(name, content)
    return path


@pytest.fixture
def target(tmp_path: Path, monkeypatch):
    data = tmp_path / "kazma-data"
    data.mkdir()
    monkeypatch.setattr("kazma_core.paths.data_dir", lambda **_: data)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("KAZMA_VAULT_KEY", raising=False)
    env = tmp_path / ".env"
    env.write_text("OTHER=1\n", encoding="utf-8")
    return data, env


# ── AUD-003 ────────────────────────────────────────────────────────────────


def test_a_failed_pre_swap_backup_stops_the_import(tmp_path: Path, target) -> None:
    data, _env = target
    live = data / "cron.db"
    _write_sqlite(live, "ORIGINAL-LIVE")
    bundle = _bundle(tmp_path / "b.zip", {
        "meta.env": "KAZMA_VAULT_KEY=\n", "config.yaml": "{}\n", "pathmap.json": "{}\n",
        "data/cron.db": _sqlite_bytes(tmp_path, "cron.db", "FROM-BUNDLE"),
    })

    from kazma_core.memory import backup as mem_backup

    real = mem_backup._backup_one

    def failing_live_copy(src: Path, dest: Path) -> bool:
        if Path(src) == live:  # the pre-swap copy of the live file
            return False
        return real(src, dest)

    with patch.object(mem_backup, "_backup_one", failing_live_copy):
        report = import_bundle(bundle, target_workspace_root=str(tmp_path))

    assert report.ok is False
    assert any("could not back up the live cron.db" in e for e in report.errors)
    assert _marker(live) == "ORIGINAL-LIVE"
    assert report.files_restored == []


def test_rollback_keeps_a_file_that_existed_but_has_no_copy(tmp_path: Path) -> None:
    from kazma_core import paths

    data = tmp_path / "d"
    data.mkdir()
    live = data / "cron.db"
    _write_sqlite(live, "IMPORTED")
    empty_backup = tmp_path / "bak"
    empty_backup.mkdir()
    with patch("kazma_core.paths.data_dir", lambda **_: data):
        importer._rollback_sqlite_swap(empty_backup, ["cron.db"], paths, data, {"cron.db"})
    assert live.exists()


def test_the_old_rollback_rule_deletes_it(tmp_path: Path) -> None:
    """Negative control: with no record of what existed (the old rule), a
    missing copy reads as "did not exist" and the live file is deleted."""
    from kazma_core import paths

    data = tmp_path / "d"
    data.mkdir()
    live = data / "cron.db"
    _write_sqlite(live, "IMPORTED")
    empty_backup = tmp_path / "bak"
    empty_backup.mkdir()
    with patch("kazma_core.paths.data_dir", lambda **_: data):
        importer._rollback_sqlite_swap(empty_backup, ["cron.db"], paths, data, set())
    assert not live.exists()


@pytest.mark.parametrize("fails", ["the list of workspaces", "a file"])
def test_rollback_leaves_the_files_of_the_data_folder(tmp_path: Path, target, fails: str) -> None:
    """The databases are put back. The same file, never copied for that, was
    deleted with them: its name stood in the list of installed databases."""
    data, _env = target
    (data / "notes.txt").write_text("mine", encoding="utf-8")
    (data / "photos").mkdir()
    _write_sqlite(data / "settings.db", "ORIGINAL-LIVE")
    listed = tmp_path / "workspaces.db"
    with closing(sqlite3.connect(listed)) as conn:
        workspaces.ensure_table(conn)
        conn.execute("INSERT INTO workspaces (id, name, root_path, created_at) VALUES ('w', 'New', '/new', '2026')")
        conn.commit()
    if fails == "the list of workspaces":
        with closing(sqlite3.connect(data / "settings.db")) as conn:
            workspaces.ensure_table(conn)
            conn.executescript(
                "INSERT INTO workspaces (id, name, root_path, created_at) VALUES ('old', 'Old', '/old', '2026');"
                "CREATE TRIGGER no BEFORE INSERT ON workspaces BEGIN SELECT RAISE(ABORT, 'bad workspace'); END;")
    report = import_bundle(_bundle(tmp_path / "b.zip", {
        "meta.env": "KAZMA_VAULT_KEY=\n", "config.yaml": "{}\n", "pathmap.json": "{}\n",
        "data/cron.db": _sqlite_bytes(tmp_path, "cron.db", "FROM-BUNDLE"), "data/workspaces.db": listed.read_bytes(),
        "assets/notes.txt": "mine", "assets/new.txt": "new",
        **({"assets/photos": "a file where a folder is"} if fails == "a file" else {}),
    }), target_workspace_root=str(tmp_path))
    assert not report.ok and not (data / "cron.db").exists()
    assert (data / "notes.txt").read_text(encoding="utf-8") == "mine"
    if fails == "the list of workspaces":
        assert report.errors == ["the list of workspaces could not be restored: bad workspace"]
        assert not (data / "new.txt").exists(), "nothing goes on after it"
        with closing(sqlite3.connect(data / "settings.db")) as conn:
            assert conn.execute("SELECT name FROM workspaces").fetchall() == [("Old",)]


# ── AUD-004 ────────────────────────────────────────────────────────────────


def _vault_bundle(tmp_path: Path, *, with_pg_dump: bool) -> Path:
    files: dict[str, bytes | str] = {
        "meta.env": "KAZMA_VAULT_KEY=bundle-key\n",
        "config.yaml": "{}\n",
        "pathmap.json": "{}\n",
        "data/vault.db": _sqlite_bytes(tmp_path, "vault.db", "BUNDLE-VAULT"),
    }
    if with_pg_dump:
        files["data/postgres.dump"] = b"PGDMP-not-real"
    return _bundle(tmp_path / "v.zip", files)


def test_a_stopped_import_leaves_the_key_and_the_vault(tmp_path: Path, target) -> None:
    data, env = target
    vault = data / "vault.db"
    _write_sqlite(vault, "TARGET-VAULT")
    bundle = _vault_bundle(tmp_path, with_pg_dump=True)

    with patch("kazma_core.db.backend.is_postgres", return_value=False):
        report = import_bundle(bundle, target_workspace_root=str(tmp_path))

    assert report.ok is False
    assert any("Postgres dump" in e for e in report.errors)
    assert env.read_text(encoding="utf-8") == "OTHER=1\n"
    assert _marker(vault) == "TARGET-VAULT"
    assert not list(data.glob(".migrate-vault-backup-*"))
    import os
    assert "KAZMA_VAULT_KEY" not in os.environ


def test_the_old_step_five_changed_both_before_the_check(tmp_path: Path, target) -> None:
    """Negative control: what the old step 5 did, at that point, on this target."""
    data, env = target
    vault = data / "vault.db"
    _write_sqlite(vault, "TARGET-VAULT")
    sync_vault_key(bundle_vault_key="bundle-key", env_path=env, target_data_dir=data)
    assert "KAZMA_VAULT_KEY=bundle-key" in env.read_text(encoding="utf-8")
    assert not vault.exists()


def test_a_finished_import_writes_the_key_and_keeps_the_bundle_vault(
    tmp_path: Path, target
) -> None:
    data, env = target
    vault = data / "vault.db"
    _write_sqlite(vault, "TARGET-VAULT")
    bundle = _vault_bundle(tmp_path, with_pg_dump=False)

    report = import_bundle(bundle, target_workspace_root=str(tmp_path))

    assert "KAZMA_VAULT_KEY=bundle-key" in env.read_text(encoding="utf-8")
    assert _marker(vault) == "BUNDLE-VAULT", report.errors
    assert not list(data.glob(".migrate-vault-backup-*"))


def test_a_rollback_after_the_swap_puts_the_key_back(tmp_path: Path, target) -> None:
    data, env = target
    vault = data / "vault.db"
    _write_sqlite(vault, "TARGET-VAULT")
    bundle = _vault_bundle(tmp_path, with_pg_dump=False)

    with patch.object(importer, "_guard_restored_x", return_value=False):
        report = import_bundle(bundle, target_workspace_root=str(tmp_path))

    assert report.ok is False
    assert env.read_text(encoding="utf-8") == "OTHER=1\n"
    assert _marker(vault) == "TARGET-VAULT"


def _postgres_import(tmp_path, data, monkeypatch, *, backup_ok=True, undo_ok=True, rows_ok=True, late_exception=False):
    from kazma_core.migration import pg_bridge

    live = data / "cron.db"
    _write_sqlite(live, "before")
    bundle = _bundle(tmp_path / "pg.zip", {
        "meta.env": "", "config.yaml": "{}", "pathmap.json": "{}",
        "data/cron.db": _sqlite_bytes(tmp_path, "cron", "after"),
        "data/postgres.dump": b"incoming",
    })
    old = b"PGDMP" + bytes(2048)
    events = []

    def dump(dsn, dest, **kwargs):
        events.append("backup")
        Path(dest).write_bytes(old if backup_ok else b"broken")
        return Path(dest)

    def restore(path, dsn, **kwargs):
        restoring = Path(path).read_bytes() == old
        events.append("undo" if restoring else "install")
        if restoring and not undo_ok:
            raise pg_bridge.PgBridgeError("failed rollback")
        return 0

    def drop_rows(dsn, report, log):
        events.append("rows")
        return rows_ok

    def refuse(swapped, report, *, settings_whole=False):
        assert rows_ok and _marker(live) == "after"
        if late_exception:
            raise OSError("unexpected I/O error")
        report.error("guard refused")
        return False

    monkeypatch.setattr("kazma_core.db.backend.is_postgres", lambda: True)
    monkeypatch.setattr("kazma_core.db.backend.get_database_url", lambda: "postgresql://test")
    monkeypatch.setattr(pg_bridge, "dump_database", dump)
    monkeypatch.setattr(pg_bridge, "restore_database", restore)
    monkeypatch.setattr(importer, "_drop_uncarried_rows", drop_rows)
    monkeypatch.setattr(importer, "_guard_restored_x", refuse)
    report = import_bundle(bundle, server_stopped=True)
    assert not report.ok and _marker(live) == "before"
    return events, report


@pytest.mark.parametrize("rows_ok", [True, False])
def test_late_failure_restores_the_target_postgres_and_sqlite(tmp_path, target, monkeypatch, rows_ok):
    events, report = _postgres_import(tmp_path, target[0], monkeypatch, rows_ok=rows_ok)
    assert events == ["backup", "install", "rows", "undo"]
    assert (Path(report.backup_path) / "postgres.dump").is_file()


def test_unusable_safety_dump_refuses_before_restore(tmp_path, target, monkeypatch):
    events, report = _postgres_import(tmp_path, target[0], monkeypatch, backup_ok=False)
    assert events == ["backup"]
    assert any("Postgres" in e for e in report.errors)


def test_failed_postgres_undo_names_saved_copy(tmp_path, target, monkeypatch):
    events, report = _postgres_import(tmp_path, target[0], monkeypatch, undo_ok=False)
    assert events == ["backup", "install", "rows", "undo"]
    assert any(str(Path(report.backup_path) / "postgres.dump") in e and "فشل" in e for e in report.errors)


def test_exception_after_swap_still_runs_both_undos(tmp_path, target, monkeypatch):
    events, report = _postgres_import(tmp_path, target[0], monkeypatch, late_exception=True)
    assert events == ["backup", "install", "rows", "undo"]
    assert any("Import failed" in error for error in report.errors)
    assert not report.files_restored


@pytest.mark.parametrize("stop", [
    "settings backup", "settings", "guard", "workspace", "asset backup", "asset copy",
    "folder", "documents", "undo", "db undo", "vault", "nonempty", "junction", "symlink", "logs",
])
def test_import_recovery_and_retry(tmp_path, target, monkeypatch, stop):
    from kazma_core import config_store
    from kazma_core.db import sqlite_snapshot
    from kazma_core.documents import backup
    from kazma_core.memory import backup as db_backup

    data, env = target
    env.write_bytes(b"OTHER=1\r\n")
    monkeypatch.setenv("KAZMA_DB_BACKEND", "sqlite")
    monkeypatch.setenv("KAZMA_VAULT_KEY", "")
    monkeypatch.setenv("KAZMA_DOCUMENTS_METADATA_BACKEND", "auto")
    monkeypatch.setattr(backup, "installed_document_backends", lambda: ("sqlite", "sqlite"))
    root = tmp_path / "documents"
    root.mkdir()
    monkeypatch.setattr("kazma_core.documents.config.get_document_storage_root", lambda: root)
    db, old = data / "settings.db", data / "notes.txt"
    old.write_bytes(b"mine")
    occupied = (data / "vault.db.swap-tmp", root / "documents.db.importing")
    linked = stop in ("junction", "symlink")
    photos, vault, catalog = data / "photos", data / "vault.db", root / "documents.db"
    disk, journal = tmp_path / "disk", root / ".space-files.json"
    for path in (*occupied, journal):
        path.write_bytes(b"keep")
    (disk if linked else photos).mkdir()
    if linked:
        _junction(photos, disk)
    if stop == "symlink":
        try:
            vault.symlink_to(tmp_path / "external.db")
        except OSError as exc:
            assert os.name == "nt" and exc.winerror == 1314
    original = vault.resolve()
    for path in (catalog, vault):
        _write_sqlite(path, "old")
    with closing(sqlite3.connect(tmp_path / "list.db")) as conn:
        workspaces.ensure_table(conn)
        conn.execute("INSERT INTO workspaces (id,name,root_path,created_at) VALUES ('w','new','/new','2026')")
        conn.commit()
    from kazma_core.x_api.schedule import XScheduledStore
    queue = XScheduledStore(data / "x_scheduled.db") if stop not in ("asset copy", "documents") else None
    post = queue.add(text="example", fire_at=2_000_000_000) if queue else None
    bundle = _bundle(tmp_path / "all.zip", {
        ("data/x_scheduled.db" if stop == "documents" else "data/x_publications.db"): _sqlite_bytes(tmp_path, "pub.db", "new"),
        **({"data/x_scheduled.db": (data / "x_scheduled.db").read_bytes()} if stop == "folder" else {}),
        "meta.env": "KAZMA_VAULT_KEY=made-up\n", "pathmap.json": "{}",
        "config.yaml": "agent:\n  language: ar\n", "data/workspaces.db": (tmp_path / "list.db").read_bytes(),
        "data/vault.db": _sqlite_bytes(tmp_path, "vault.db", "new"),
        "data/documents.db": _sqlite_bytes(tmp_path, "documents.db", "new"),
        "assets/notes.txt": "changed", "assets/new.txt": "new", "assets/photos/a/b.jpg": "new",
        "assets/z.txt": "last", "document-store/items/first": "1", "document-store/items/last": "2",
    })
    with closing(config_store.ConfigStore(str(db))) as store:
        monkeypatch.setattr(config_store, "_config_store", store)
        store.set("agent.language", "en")
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("CREATE TABLE workspaces(id,name,root_path,created_at,is_active)")
        seen = []

        def copy(src, dst, *args, **kw):
            if stop == "db undo" and dst == vault and src.parent.name.startswith(".migrate-backup-"):
                raise OSError("busy")
            if (stop == "asset backup" and src == old) or (stop == "undo" and "files" in src.parts):
                raise OSError("copy failed")
            if stop == "asset copy" and dst == old and "assets" in src.parts:
                dst.write_bytes(b"partial")
                raise OSError("disk full")
            return DEFAULT

        def late_error(**kwargs):
            sync_vault_key(**kwargs)
            raise OSError("key written")

        def unlink(path, **kw):
            if path == data / "vault.db-wal":
                vault.write_bytes(b"")  # simulate losing the only copy of a committed change
                seen.append("logs")
                raise OSError("log removal interrupted")
            return DEFAULT

        def progress(line):
            if linked and "document content file" in line:
                raise OSError("after journal removal")
            if stop == "nonempty" and "restored photos/" in line:
                (data / "photos/a/other").write_bytes(b"outside")
                raise OSError("unrelated file arrived")
            if "imported 1 config" in line:
                seen.append(store.get("agent.language"))
                if stop == "settings":
                    raise OSError("stopped after writing")
            if "restored documents.db" in line:
                seen.append("documents")

        faults = {
            "logs": (os, "unlink", unlink),
            "vault": (importer, "sync_vault_key", late_error),
            "settings backup": (db_backup, "_backup_one", lambda s, d: False if s == db else DEFAULT),
            "guard": (importer, "_guard_restored_x", lambda *a, **kw: False),
            "workspace": (importer, "_merge_workspaces_into_settings", sqlite3.OperationalError("busy")),
            "db undo": (sqlite_snapshot, "snapshot_copy", copy),
            "documents": (backup, "copy_object", [DEFAULT, OSError("last document")]),
        }
        if stop in ("folder", "undo", "db undo"):
            (data / "z.txt").mkdir()
        obj, name, effect = faults.get(stop, (shutil, "copy2", copy))
        with patch.object(obj, name, wraps=getattr(obj, name), side_effect=effect):
            result = import_bundle(bundle, server_stopped=True, progress=progress)
        assert not result.ok and not result.files_restored, result.errors
        assert not queue or queue.get(post).status == "pending"
        assert not any("X publishing is paused" in w for w in result.warnings)
        assert vault.is_file() and vault.samefile(original) and (not linked or photos.samefile(disk))
        with closing(sqlite3.connect(db)) as conn:
            assert len(conn.execute("PRAGMA table_info(workspaces)").fetchall()) == 5
        assert old.read_bytes() == (b"changed" if stop == "undo" else b"mine")
        if stop in ("undo", "db undo"):
            saved = vault.name if stop == "db undo" else Path("files") / old.name
            assert any(str(Path(result.backup_path) / saved) in e for e in result.errors)
        if stop in ("folder", "undo", "db undo"):
            assert any("z.txt" in e for e in result.errors)
            (data / "z.txt").rename(data / "kept")
        expected = {"logs": ["logs"], "vault": [], "settings backup": []}
        assert seen == expected.get(stop, ["ar", "documents"] if linked or stop == "documents" else ["ar"]), result.errors
        assert all(path.read_bytes() == b"keep" for path in (*occupied, journal))
        nested = photos / "a"
        assert photos.is_dir() and not (nested / "b.jpg").exists()
        assert (nested / "other").read_bytes() == b"outside" if stop == "nonempty" else not nested.exists()
        assert not (data / "new.txt").exists() and not (root / "items").exists()
        assert _marker(catalog) == "old" and _marker(vault) == ("new" if stop == "db undo" else "old")
        assert env.read_bytes() == b"OTHER=1\r\n" and os.environ["KAZMA_VAULT_KEY"] == ""
        assert store.get("agent.language") == "en"
        assert import_bundle(bundle, server_stopped=True).ok
        assert not journal.exists() and vault.samefile(original) and _marker(original) == "new"
        assert not linked or (photos.samefile(disk) and (disk / "a/b.jpg").read_bytes() == b"new")
        assert not queue or queue.get(post).status == "held"
        assert all(path.read_bytes() == b"keep" for path in occupied)
        assert store.get("agent.language") == "ar" and old.read_bytes() == b"changed"
        assert _marker(catalog) == "new" and (root / "items/last").is_file()


@pytest.mark.parametrize("backend", ["links", "documents", "sqlite", "postgres"])
def test_failed_import_on_empty_target(target, tmp_path, monkeypatch, backend):
    from kazma_core import config_store
    data, env = target
    postgres = backend == "postgres"
    before = b"OTHER=1\r\nKAZMA_DOCUMENTS_METADATA_BACKEND=auto\r\n"
    env.write_bytes(before)
    monkeypatch.setenv("KAZMA_DOCUMENTS_METADATA_BACKEND", "auto")
    monkeypatch.setattr("kazma_core.db.backend.is_postgres", lambda: postgres)
    monkeypatch.setattr(config_store, "_DEFAULT_DB", str(data / "settings.db"))
    monkeypatch.setattr(config_store, "_config_store", config_store._InMemoryStore(writable=True) if postgres else None)
    files = {"meta.env": "", "config.yaml": "{}", "pathmap.json": "{}"}
    errors = ["no space" if backend == "documents" else "notes.txt"]
    if backend == "links":
        outside, missing = tmp_path / "outside", tmp_path / "missing"
        _plant_links(data / "photos", outside)
        missing.mkdir()
        _junction(data / "away", missing)
        missing.rmdir()
        errors = ["photos/elsewhere/secret.txt", "away/new.txt"]
        if (data / "photos/linked.txt").is_symlink():
            errors.append("photos/linked.txt")
        files["data/cron.db"] = _sqlite_bytes(tmp_path, "cron", "new")
        files.update({f"assets/{n}": "new" for n in errors})
    elif backend == "documents":
        monkeypatch.setattr("kazma_core.documents.backup.installed_document_backends", lambda: ("postgres", "postgres"))
        monkeypatch.setattr(importer, "_restore_document_store", Mock(side_effect=OSError("no space")))
        files["data/documents.db"] = "dummy"
    else:
        (data / "notes.txt").mkdir()
        files.update({"settings_rows.json": '[{"key":"agent.language","value":"ar"}]', "assets/notes.txt": "file"})
    report = import_bundle(_bundle(tmp_path / "rows.zip", files), server_stopped=True)
    assert not report.ok and all(name in " ".join(report.errors) for name in errors), report.errors
    if backend == "links":
        assert not missing.exists() and (outside / "secret.txt").read_bytes() == OUTSIDE
    assert env.read_bytes() == before and os.environ["KAZMA_DOCUMENTS_METADATA_BACKEND"] == "auto"
    assert not (data / "settings.db").exists() and ("notes.txt" not in errors or (data / "notes.txt").is_dir())
    if postgres:
        assert config_store.get_config_store().get("agent.language") == "ar"
        assert any("Postgres settings" in w for w in report.warnings)
    else:
        assert config_store.peek_config_store() is None
