"""Published dumps and relocated backup folders."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from kazma_core import store_registry
from kazma_core.backup import copy_window, folder_copy, restore_drill
from kazma_core.db import pg_backup

GOOD = b"PGDMP" + bytes(2048)


@pytest.fixture
def dumps(tmp_path, monkeypatch):
    monkeypatch.setattr(pg_backup, "pg_backup_dir", lambda: tmp_path)
    monkeypatch.setattr(pg_backup, "pg_backup_enabled", lambda: True)
    monkeypatch.setattr(copy_window, "_open_tasks", lambda *a, **kw: [])

    def make(epoch, content):
        path = tmp_path / f"pg_shared_{epoch}.dump"
        path.write_bytes(content)
        os.utime(path, (epoch, epoch))
        return path

    return make


@pytest.mark.parametrize("fallback", [True, False])
def test_drill_reports_damage(tmp_path, monkeypatch, dumps, fallback):
    good = dumps(100, GOOD) if fallback else None
    bad = dumps(200, b"PGDMP")
    seen = []

    def verify(folder, pg_dump):
        seen.append(pg_dump)
        return restore_drill.DrillResult(str(folder))

    monkeypatch.setattr(restore_drill, "verify_backup", verify)
    result = restore_drill.run_drill(tmp_path)
    assert seen == [good]
    assert not result.ok
    assert any(bad.name in c["detail"] and "damaged" in c["detail"] for c in result.failures)


def test_an_old_damaged_dump_is_no_news(tmp_path, monkeypatch, dumps):
    dumps(100, b"PGDMP")
    good = dumps(200, GOOD)
    monkeypatch.setattr(restore_drill, "verify_backup", lambda f, pg_dump: restore_drill.DrillResult(str(f)))
    assert restore_drill._latest_pg_dump(damaged := []) == good and not damaged
    assert not [c for c in restore_drill.run_drill(tmp_path).checks if c["check"] == "postgres:damaged"]


@pytest.mark.parametrize("fallback", [True, False])
@pytest.mark.parametrize(("owner", "look"), [(pg_backup, "_is_valid_dump"), (Path, "lstat")])
def test_a_dump_that_cannot_be_read_is_said_and_kept(tmp_path, monkeypatch, dumps, fallback, owner, look):
    if fallback:
        dumps(100, GOOD)
    older, locked = dumps(50, GOOD), dumps(200, GOOD)
    real = getattr(owner, look)

    def opened(path):
        if path in (older, locked):
            raise PermissionError("in use")
        return real(path)

    monkeypatch.setattr(owner, look, opened)
    monkeypatch.setattr(pg_backup, "get_pg_backup_config", lambda: {"retention": 1})
    monkeypatch.setattr(restore_drill, "verify_backup", lambda f, pg_dump: restore_drill.DrillResult(str(f)))
    failures = restore_drill.run_drill(tmp_path).failures
    assert any(locked.name in c["detail"] and "can't be read" in c["detail"] for c in failures)
    assert not any("no dump" in c["detail"] for c in failures)
    pg_backup.prune_pg_backups()
    assert older.exists() and locked.exists()


@pytest.mark.parametrize("fallback", [True, False])
def test_the_weekly_drill_reports_damage_too(monkeypatch, dumps, fallback):
    good = dumps(100, GOOD) if fallback else None
    bad = dumps(200, b"PGDMP")
    read = []
    monkeypatch.setattr(restore_drill, "_check_pg_data_section", lambda dump, res: read.append(dump))
    monkeypatch.setattr(restore_drill, "_check_restic_data", lambda res: None)
    result = restore_drill.run_deep_drill()
    assert [good] == (read or [None])
    said = [c["detail"] for c in result.failures if c["check"] == "postgres:damaged"]
    assert len(said) == 1 and bad.name in said[0] and ("All dumps" in said[0]) != fallback


def test_copy_window_ignores_damage(dumps):
    dumps(100, GOOD)
    dumps(200, b"bad")
    assert not copy_window.pg_dump_copying(100, now=210)
    assert copy_window.pg_dump_copying(0, now=210)
    os.utime(dumps(150, GOOD), (50, 50))  # copied with another file time: the name counts
    assert copy_window.pg_dump_copying(100, now=210)


def test_active_writer(tmp_path, monkeypatch, dumps):
    (tmp_path / ".pg_shared_200.dump.tmp").write_bytes(GOOD)
    assert restore_drill._latest_pg_dump() is None
    assert not copy_window.pg_dump_copying(now=210)
    task = dict(task_type="native_pg_backup", status="processing", created_at=200)
    monkeypatch.setattr(copy_window, "_open_tasks", lambda *a, **kw: [task])
    assert "running" in copy_window.pg_dump_copying(now=210)


@pytest.mark.parametrize("fallback", [True, False])
def test_latest_names_damaged_dumps(monkeypatch, capsys, dumps, fallback):
    from kazma_core.db import availability
    from scripts import pg_backup as cli

    if fallback:
        dumps(50, GOOD)
    monkeypatch.setattr(availability, "kazma_database", lambda *a, **kw: False)
    bad = [dumps(100, b"bad"), dumps(200, b"PGDMP")]
    monkeypatch.setattr("dotenv.load_dotenv", lambda: None)
    monkeypatch.setattr("kazma_core.db.backend.get_database_url", lambda: "fake")
    monkeypatch.setattr(sys, "argv", ["pg_backup.py", "restore", "--latest"])
    monkeypatch.setattr(sys, "path", sys.path.copy())
    assert cli.main() == 1
    error = capsys.readouterr().err
    assert ("WARNING" if fallback else "ERROR: All") in error and all(p.name in error for p in bad)


@pytest.mark.parametrize(("key", "name"), [
    ("KAZMA_BACKUPS_DIR", "pg/pg_shared_100.dump"),
    ("KAZMA_BACKUPS_DIR", "universal/today/manifest.json"),
    ("KAZMA_EXPORTS_DIR", "copy.db"),
    ("KAZMA_VECTOR_PATH", "index.bin"),
    ("KAZMA_DATA_DIR", "state.bin"),
    ("KAZMA_USER_HOME", "state.bin"),
])
def test_moved_folder(tmp_path, monkeypatch, key, name):
    folder = tmp_path / "mine"
    monkeypatch.setenv(key, str(folder))
    path = folder / name
    path.parent.mkdir(parents=True)
    path.touch()
    assert store_registry.is_kazma_store(path)
    sibling = tmp_path / "mine-too" / path.name
    sibling.parent.mkdir()
    sibling.touch()
    assert not store_registry.is_kazma_store(sibling)


@pytest.mark.parametrize("moved", [True, False])
def test_an_export_is_the_persons_wherever_it_lies(tmp_path, monkeypatch, moved):
    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path / "data"))
    folder = tmp_path / ("Documents" if moved else "data/exports")
    if moved:
        monkeypatch.setenv("KAZMA_EXPORTS_DIR", str(folder))
    folder.mkdir(parents=True)
    export, database = folder / "memory.jsonl", folder / "copy.bin"
    export.write_text("{}", encoding="utf-8")
    database.write_bytes(b"SQLite format 3\x00" + bytes(100))
    assert not store_registry.is_kazma_store(export)
    assert store_registry.is_kazma_store(database)
    assert store_registry.kazma_paths_among(folder, ["memory.jsonl", "copy.bin"]) == ["copy.bin"]
    assert folder.resolve() in store_registry.kazma_owned_paths() or not moved


def test_relocated_dump_in_workspace(tmp_path, monkeypatch):
    folder = tmp_path / "save"
    folder.mkdir()
    monkeypatch.setenv("KAZMA_BACKUPS_DIR", str(folder))
    rel = "save/pg_shared_100.dump"
    (tmp_path / rel).touch()
    assert folder in store_registry.kazma_paths_inside(tmp_path)[0]
    assert store_registry.kazma_paths_among(tmp_path, [rel]) == [rel]
    assert store_registry.kazma_excluded_among(tmp_path, [rel]) == {rel}


def test_only_the_repository_of_the_chosen_folder_is_kazmas(tmp_path, monkeypatch):
    from kazma_core import config_store

    monkeypatch.setattr(config_store, "get_config_store", lambda: pytest.fail("a file check read the settings"))
    assert store_registry.is_kazma_store(tmp_path / folder_copy.REPO_FOLDER.upper() / "config")
    repository = tmp_path / folder_copy.REPO_FOLDER
    (repository / "data").mkdir(parents=True)
    pack, mine = repository / "data" / "pack", tmp_path / "holiday.jpg"
    pack.touch()
    mine.touch()
    assert store_registry.is_kazma_store(pack)
    assert not store_registry.is_kazma_store(mine)
    assert store_registry.kazma_file_under(tmp_path) == repository
    assert store_registry.kazma_file_under(repository / "data", recursive=False) == repository / "data"
    assert store_registry.kazma_paths_among(tmp_path, ["kazma-restic/data/pack", "holiday.jpg"]) == ["kazma-restic/data/pack"]
