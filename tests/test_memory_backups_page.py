"""The Memory page's backups say what they did, and restore only a memory backup.

Found reviewing the Memory page (2026-11-18):

* the backup list showed the operations database's copies
  (``memory_ops_<ts>.db``) beside the memory database's, with the same
  Restore button, and the restore copied whichever was chosen over the memory
  database: restoring an operations copy replaced every memory with the task
  queue and the audit log;
* **Back up now** answered "completed successfully" when nothing was copied
  (no database yet), and its manifest listed full server paths;
* **Optimise** answered "success" when a database's VACUUM failed.

Each check runs the real routes, and each has its negative control.
"""

from __future__ import annotations

import shutil
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture()
def mem(tmp_path, monkeypatch):
    from kazma_core.memory.schema_v2 import ensure_ops_schema, ensure_primary_schema

    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("KAZMA_MEMORY_STATE_DB", str(tmp_path / "memory_state.db"))
    monkeypatch.setenv("KAZMA_MEMORY_OPS_DB", str(tmp_path / "memory_ops.db"))
    state = sqlite3.connect(str(tmp_path / "memory_state.db"))
    ensure_primary_schema(state)
    now = time.time()
    state.execute(
        "INSERT INTO beliefs (id, tenant_id, subject, predicate, predicate_type, object, confidence,"
        " structural_importance, valid_from, ingested_at)"
        " VALUES ('b1', 'default', 'user', 'lives_in', 'functional', 'Lisbon', 0.9, 1, ?, ?)",
        (now, now),
    )
    state.commit()
    state.close()
    ops = sqlite3.connect(str(tmp_path / "memory_ops.db"))
    ensure_ops_schema(ops)
    ops.close()
    return tmp_path


def _client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from kazma_ui.routes_direct.system import register_system_routes

    app = FastAPI()
    register_system_routes(SimpleNamespace(app=app))
    return TestClient(app)


def _backups(mem_dir: Path) -> tuple[Path, Path]:
    from kazma_core.memory.backup import perform_native_backups

    written = perform_native_backups(retention=10)
    state = next(p for p in written if p.name.startswith("memory_state_"))
    ops = next(p for p in written if p.name.startswith("memory_ops_"))
    return state, ops


def _beliefs(mem_dir: Path) -> int:
    conn = sqlite3.connect(str(mem_dir / "memory_state.db"))
    try:
        return conn.execute("SELECT COUNT(*) FROM beliefs").fetchone()[0]
    finally:
        conn.close()


def test_the_list_shows_only_the_memory_databases_backups(mem):
    state, ops = _backups(mem)
    names = [b["name"] for b in _client().get("/api/system/memory/backups").json()["backups"]]
    assert names == [state.name]
    # Negative control: the old list (every memory_*_*.db) held the
    # operations copy too, with the same Restore button.
    old = sorted(p.name for p in state.parent.glob("memory_*_*.db"))
    assert ops.name in old


def test_only_regular_copies_are_offered_and_restored(mem, monkeypatch):
    state, _ops = _backups(mem)
    (state.parent / "memory_state_123.db").mkdir()
    real = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda path: path == state or real(path))
    client = _client()
    assert client.get("/api/system/memory/backups").json()["backups"] == []
    assert client.post("/api/system/memory/restore", json={"backup_name": state.name}).status_code == 404
    assert _beliefs(mem) == 1


def test_restoring_the_operations_copy_is_refused_and_memory_stays(mem):
    _state, ops = _backups(mem)
    resp = _client().post("/api/system/memory/restore", json={"backup_name": ops.name})
    assert resp.status_code == 400
    assert resp.json()["detail"] == "not_a_memory_backup"
    assert _beliefs(mem) == 1


def test_a_copy_renamed_like_a_memory_backup_is_refused_by_its_tables(mem):
    from kazma_core.memory.backup import NotAMemoryBackup, _memory_backup_bytes, restore_memory_backup

    state, ops = _backups(mem)
    disguised = ops.with_name("memory_state_1.db")
    shutil.copy2(ops, disguised)
    assert _memory_backup_bytes(state) == state.stat().st_size > 0 and not _memory_backup_bytes(disguised)
    with pytest.raises(NotAMemoryBackup):
        restore_memory_backup(disguised)
    resp = _client().post("/api/system/memory/restore", json={"backup_name": disguised.name})
    assert resp.status_code == 400 and resp.json()["detail"] == "not_a_memory_backup"
    assert _beliefs(mem) == 1


@pytest.mark.parametrize("failure", ["check", "posix", "windows", "sqlite"])
def test_restore_explains_space(mem, monkeypatch, failure):
    import errno
    from unittest.mock import Mock

    from kazma_ui import i18n

    state, _ = _backups(mem)
    needed = 2 * state.stat().st_size
    megabytes = str(-(-needed // 1024**2))
    if failure == "check":
        monkeypatch.setattr("kazma_core.data_folder._free_bytes", lambda _: needed - 1)
    else:
        error = {"posix": OSError(errno.ENOSPC, "private path"), "windows": OSError("private path"),
                 "sqlite": sqlite3.OperationalError("private path")}[failure]
        if failure != "posix":
            setattr(error, *(("winerror", 112) if failure == "windows" else ("sqlite_errorcode", sqlite3.SQLITE_FULL)))
        monkeypatch.setattr("kazma_core.db.sqlite_snapshot.snapshot_copy", Mock(side_effect=error))
    for lang, phrase in (("en", "free space"), ("ar", "مساحة خالية")):
        monkeypatch.setattr(i18n, "current_language", lambda: lang)
        response = _client().post("/api/system/memory/restore", json={"backup_name": state.name})
        words = response.json()["detail"]
        assert phrase in words and megabytes in words and "private path" not in words
        assert response.status_code == 507 and _beliefs(mem) == 1


@pytest.mark.parametrize("failure", ["rights", "unsupported", "create", "write"])
def test_restore_warns_only_for_rights(mem, monkeypatch, caplog, failure):
    from unittest.mock import Mock

    from kazma_core.security import file_access

    state, _ = _backups(mem)
    denied = Mock(side_effect=PermissionError("private path"))
    if failure == "create":
        import os

        real = os.open
        monkeypatch.setattr(os, "open", lambda path, *args, **kwargs: (
            denied if Path(path).parent.name == ".memory_state.db.restore" else real)(path, *args, **kwargs))
    elif failure == "write":
        monkeypatch.setattr("kazma_core.db.sqlite_snapshot.snapshot_copy", denied)
    else:
        monkeypatch.setattr(file_access, "restrict_to_owner", denied if failure == "rights" else lambda _: False)
    response = _client().post("/api/system/memory/restore", json={"backup_name": state.name})
    if failure in ("create", "write"):
        assert response.status_code == 500 and "permission_denied" in response.json()["detail"]
    else:
        assert response.status_code == 200 and response.json()["status"] == "success"
        assert "could not restrict" in caplog.text
    assert _beliefs(mem) == 1 and not (mem / ".memory_state.db.restore").exists()


def test_negative_control_the_old_restore_took_every_memory(mem):
    """What the restore did before the check: the operations copy over the
    memory database, and no fact left."""
    from kazma_core.db.sqlite_snapshot import snapshot_copy

    _state, ops = _backups(mem)
    snapshot_copy(ops, mem / "memory_state.db")
    conn = sqlite3.connect(str(mem / "memory_state.db"))
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()
    assert "beliefs" not in tables


def test_back_up_now_says_when_nothing_was_copied(mem, monkeypatch):
    monkeypatch.setattr("kazma_core.memory.backup._backup_one", lambda *_args: False)
    body = _client().post("/api/system/memory/backup").json()
    assert body["status"] == "failed" and body["detail"] == "nothing_backed_up"
    assert body["failed"] == ["memory_state", "memory_ops"] and body["manifest"]["files"] == []


def test_back_up_now_names_files_not_server_paths(mem):
    body = _client().post("/api/system/memory/backup").json()
    assert body["status"] == "success"
    files = body["manifest"]["files"]
    assert files and all("/" not in f and "\\" not in f for f in files)
    assert any(f.startswith("memory_state_") for f in files)


def test_optimise_says_which_database_failed(mem, monkeypatch):
    real = sqlite3.connect

    def connect(db, *a, **k):
        if str(db).endswith("memory_ops.db"):
            raise sqlite3.OperationalError("database is locked")
        return real(db, *a, **k)

    monkeypatch.setattr(sqlite3, "connect", connect)
    body = _client().post("/api/system/memory/maintenance").json()
    assert body["status"] == "failed"
    assert body["failed"] == ["ops"]
    assert body["details"]["primary"] == "VACUUM + ANALYZE ok"


def test_optimise_succeeds_when_both_do(mem):
    body = _client().post("/api/system/memory/maintenance").json()
    assert body["status"] == "success" and body["failed"] == []


@pytest.mark.parametrize("stem", ["memory_state", "notes", "ذاكرة العمل"])
def test_restore_pending_words_and_counts(mem, monkeypatch, stem):
    from kazma_core.memory import forget_journal, graph_sync, topic_summaries
    from kazma_core.memory.backup import perform_native_backups
    from kazma_ui.i18n.catalog.memory_page import TRANSLATIONS

    if stem != "memory_state":
        shutil.copyfile(mem / "memory_state.db", mem / f"{stem}.db")
        monkeypatch.setenv("KAZMA_MEMORY_STATE_DB", str(mem / f"{stem}.db"))
    state = next(p for p in perform_native_backups() if p.name.startswith(stem + "_"))
    client = _client()
    assert [b["name"] for b in client.get("/api/system/memory/backups").json()["backups"]] == [state.name]

    request = {"backup_name": state.name}
    def unavailable(*args, **kwargs):
        raise RuntimeError("unavailable")

    forget_journal.append("summary", tenant_id="default", summary_id="first")
    with monkeypatch.context() as patch:
        patch.setattr(topic_summaries, "forget_summary", unavailable)
        response = client.post("/api/system/memory/restore", json=request)
        assert response.status_code == 409
        assert response.json() == {"detail": "forgets_pending", "forgets_pending": 1}

    def late(why):
        forget_journal.append("summary", tenant_id="default", summary_id="late")
        monkeypatch.setattr(topic_summaries, "forget_summary", unavailable)

    monkeypatch.setattr(graph_sync, "mark_full_due", late)
    result = client.post("/api/system/memory/restore", json=request).json()
    assert result["status"] == "success" and result["forgets_pending"] == 1
    js = (Path(__file__).resolve().parents[1] / "kazma-ui/kazma_ui/static/js/memory_console.js").read_text("utf-8")
    for key, words in (("restore_refused", ("Try again", "المحاولة")), ("restore_pending", ("restored", "استُعيدت"))):
        name = "memory.page." + key
        assert name in js
        for lang, word in zip(("en", "ar"), words):
            sentence = TRANSLATIONS[name][lang].format(count=7)
            assert "7" in sentence and word in sentence
