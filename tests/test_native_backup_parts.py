"""Nightly backups keep independent copies across durable queue retries."""

from __future__ import annotations

import asyncio
import json
import runpy
from pathlib import Path
from unittest.mock import Mock

import pytest

from kazma_core.documents import backup as documents
from kazma_core.memory import backup, task_queue as tq, worker_bootstrap as wb
from tests.test_document_backup_digests import _ready, pg_store, svc  # noqa: F401
from tests.test_memory_queue_retries import _rows, mem  # noqa: F401


@pytest.mark.parametrize("failure", ["memory", "documents", "verification", "both", "none"])
def test_nightly_parts(mem, tmp_path, failure):
    calls = []
    save = backup.perform_native_backups
    doc = tmp_path / "document.copy"

    def memory(**kwargs):
        calls.append("memory")
        if failure in ("memory", "both"):
            raise OSError("private path")
        return save(**kwargs)

    def store(**kwargs):
        calls.append("documents")
        if failure in ("documents", "both"):
            raise OSError("private path")
        if failure == "verification":
            return {"ok": False, "verification": {"missing": ["private path"]}}
        doc.write_bytes(b"saved")
        return {"ok": True}

    mem.mp.setattr(backup, "perform_native_backups", memory)
    mem.mp.setattr(documents, "perform_document_backup", store)
    attempt = _queue(mem)
    assert tq.enqueue_task("native_backup", {"retention": 2})
    row = attempt()
    assert calls == ["memory", "documents"]
    missing = []
    if failure in ("memory", "both"):
        missing.append("memory")
    else:
        assert len(list(tmp_path.rglob("memory_*_*.db"))) == 2
    if failure in ("documents", "verification", "both"):
        missing.append("documents")
    else:
        assert doc.read_bytes() == b"saved"
    if not missing:
        assert row["status"] == "completed"
        return
    assert row["status"] == "pending"
    why = "not made" if failure == "verification" else "not made, OSError"
    parts = " and ".join(f"{part} ({why})" for part in missing)
    assert row["error_log"] == f"The nightly backup of {parts} failed; the details are in kazma.log."
    calls.clear()
    failure = "none"
    assert attempt()["status"] == "completed"
    assert calls == missing


def test_shutdown_stops_before_documents(mem):
    mem.mp.setattr(backup, "perform_native_backups", Mock(side_effect=asyncio.CancelledError))
    mem.mp.setattr(documents, "perform_document_backup", lambda **kw: pytest.fail("started documents"))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(wb._handle_native_backup({}))


def test_pg_copy_continues_after_exception(mem, tmp_path):
    from kazma_core.backup import restic_repo as repo

    copy = Mock(side_effect=OSError)
    mem.mp.setattr(repo, "configured_repos", lambda: {"local": "a", "folder": "b"})
    mem.mp.setattr(repo, "restic_available", lambda: True)
    mem.mp.setattr(repo, "ensure_password", lambda **_: ("fake", None))
    mem.mp.setattr(repo, "backup", copy)
    assert wb._snapshot_pg_to_restic(tmp_path / "fake") == ["local", "folder"]
    assert [c.args[0] for c in copy.call_args_list] == ["a", "b"]


@pytest.mark.parametrize(("handler", "first", "second", "result"), [
    (wb._handle_nightly_export, "memory.export.export_nightly_snapshots", "memory.state_backend.mirror_drift_summary", False),
    (wb._handle_restic_maintenance, "backup.restore_drill.sweep_drill_leftovers", "backup.restic_repo.restic_available", True),
])
def test_independent_checks(mem, handler, first, second, result):
    check = Mock(return_value=False if result else {})
    mem.mp.setattr("kazma_core." + first, Mock(side_effect=OSError))
    mem.mp.setattr("kazma_core." + second, check)
    assert asyncio.run(handler({})) is result
    check.assert_called_once()


def _queue(mem):
    mem.mp.setattr(tq, "_retry_delay", lambda attempts: 0)
    mem.mp.setattr(tq, "_database_away", lambda *args: False)
    mem.mp.setitem(tq._HANDLERS, "native_backup", wb._handle_native_backup)

    def attempt():
        worker = tq._MemoryWorker()
        task, = worker._claim_batch()
        asyncio.run(worker._process("maintenance", task))
        return _rows(mem)[0]

    return attempt


@pytest.mark.parametrize("both", [False, True])
def test_disk_full(mem, tmp_path, both):
    from kazma_core.db import sqlite_snapshot

    attempt = _queue(mem)
    mem.mp.setattr(tq, "_database_away", lambda: True)
    mem.mp.setattr(tq, "_OUTAGE_RETRY_S", 0)
    copy = sqlite_snapshot.snapshot_to_new_file
    calls = []

    def full(src, dest):
        calls.append(src.name)
        if both or src.name == "memory_state.db":
            raise OSError("disk full")
        copy(src, dest)

    mem.mp.setattr(sqlite_snapshot, "snapshot_to_new_file", full)
    mem.mp.setattr(documents, "perform_document_backup", lambda **kw: {"ok": True})
    assert tq.enqueue_task("native_backup", {})
    row = attempt()
    assert row["status"] == "pending" and row["attempts"] == 0
    missing = "memory_state, memory_ops" if both else "memory_state"
    assert f"memory (not copied: {missing})" in row["error_log"]
    assert json.loads(row["payload_json"])["pending_parts"] == ["memory"]
    calls.clear()
    mem.mp.setattr(sqlite_snapshot, "snapshot_to_new_file", lambda s, d: calls.append(s.name) or copy(s, d))
    assert attempt()["status"] == "completed"
    assert calls == (["memory_state.db", "memory_ops.db"] if both else ["memory_state.db"])
    assert len(list(tmp_path.rglob("memory_*_*.db"))) == 2


@pytest.mark.parametrize("outage", [False, True])
def test_only_a_backup_row_can_take_backup_progress(mem, outage):
    original = {"tenant": "test", "turn_uid": "kept"}
    assert tq.enqueue_task("post_turn_memory", original)
    worker = tq._MemoryWorker()
    task, = worker._claim_batch()
    task.update(task_type="native_backup", retry_payload={"pending_parts": ["memory"]})
    worker._ack(task, success=False, error="failed", outage=outage)
    assert json.loads(_rows(mem)[0]["payload_json"]) == original


@pytest.mark.parametrize("expired", [False, True])
@pytest.mark.parametrize("outage", [False, True])
def test_stale_progress(mem, expired, outage):
    mem.mp.setattr(tq, "_report_dead_letters", Mock())
    payload = {"pending_parts": ["memory", "documents"], "documents_incomplete": True}
    assert tq.enqueue_task("native_backup", payload, max_attempts=1)
    worker = tq._MemoryWorker()
    task, = worker._claim_batch()
    if expired:
        mem.mp.setattr(tq, "_STUCK_THRESHOLD_SEC", -1)
        assert not worker._claim_batch()
    else:
        task["lease_token"] = "lost"
    before = _rows(mem)
    task["retry_payload"] = {"pending_parts": ["memory"]}
    worker._ack(task, success=False, error="failed", outage=outage)
    assert _rows(mem) == before
    if expired:
        assert tq.retry_failed_task(task["id"])
        assert json.loads(_rows(mem)[0]["payload_json"]) == {"pending_parts": ["memory", "documents"]}


def test_pg_missing_original_pages_once_without_dead_letter(mem, pg_store, tmp_path):
    from tests.test_document_backup_digests import DOC

    _, original = pg_store
    original.unlink()
    mem.mp.setattr(documents, "installed_document_backends", lambda: ("postgres", "postgres"))
    mem.mp.setattr("kazma_core.observability.outage_pages._file", lambda: tmp_path / "pages.json")
    alarm = Mock(return_value=True)
    mem.mp.setattr("kazma_core.observability.ops_alerts.alert", alarm)
    attempt = _queue(mem)
    assert tq.enqueue_task("native_backup", {})
    row = attempt()
    alarm.assert_called_once()
    assert DOC in " ".join(alarm.call_args.args)
    assert row["status"] == "incomplete"


@pytest.mark.parametrize("memory_fails", [True, False])
def test_missing_parse(mem, svc, tmp_path, caplog, memory_fails):
    _, manifest = _ready(svc)
    manifest.chmod(0o600)
    manifest.unlink()
    mem.mp.setattr(documents, "installed_document_backends", lambda: ("sqlite", "sqlite"))
    mem.mp.setattr("kazma_core.documents.config.get_document_storage_root", lambda: svc.storage.root)
    attempt = _queue(mem)
    alert = Mock()
    mem.mp.setattr(tq, "_report_dead_letters", alert)
    save = backup.perform_native_backups
    if memory_fails:
        mem.mp.setattr(backup, "perform_native_backups", Mock(side_effect=OSError))
    assert tq.enqueue_task("native_backup", {})
    row = attempt()
    if memory_fails:
        assert row["status"] == "pending" and "memory (" in row["error_log"] and "documents (" in row["error_log"]
        mem.mp.setattr(backup, "perform_native_backups", save)
        row = attempt()
    assert row["status"] == "failed" and "documents (incomplete)" in row["error_log"]
    assert len(list(tmp_path.rglob("document-store-*"))) == caplog.text.count("document backup not complete") == 1
    assert len(list(tmp_path.rglob("memory_*_*.db"))) == 2
    assert [c.args for c in alert.call_args_list if c.args[0]] == [(["native_backup"], row["error_log"])]
    assert tq.retry_failed_task(row["id"])
    mem.mp.setattr(documents, "perform_document_backup", Mock(return_value={"ok": True}))
    mem.mp.setattr(backup, "perform_native_backups", Mock(side_effect=AssertionError))
    assert attempt()["status"] == "completed"


@pytest.mark.parametrize("late", [False, True])
def test_sqlite_documents_that_fail(mem, svc, tmp_path, late):
    _ready(svc)
    attempt = _queue(mem)
    mem.mp.setattr(documents, "installed_document_backends", lambda: ("sqlite", "sqlite"))
    mem.mp.setattr("kazma_core.documents.config.get_document_storage_root", lambda: svc.storage.root)
    # The last step before the folder gets its name, and the first one after it.
    mem.mp.setattr(documents, "say_contradictory" if late else "finish_partial", Mock(side_effect=OSError))
    assert tq.enqueue_task("native_backup", {})
    row = attempt()
    assert row["status"] == ("failed" if late else "pending")
    assert late or "documents (not made, OSError)" in row["error_log"]
    assert len(list(tmp_path.rglob("document-store-*"))) == late


@pytest.mark.parametrize(("case", "dumps", "says", "folders"), [
    ("whole", "0", None, 1), ("no pg_dump", "0", None, 0), ("no pg_dump", "1", "PgToolNotFound", 0),
    ("no tables", "1", None, 0), ("a table gone", "1", "UndefinedTable", 0),
    ("a table gone", "0", "UndefinedTable", 0), ("late error", "1", None, 1), ("pin", "1", None, 1)])
def test_pg_documents(mem, pg_store, tmp_path, caplog, case, dumps, says, folders):
    psycopg = pytest.importorskip("psycopg")
    from kazma_core.documents import backup_pg
    from kazma_core.migration.pg_bridge import PgToolNotFound

    def broken(error):
        return Mock(side_effect=error("private path"))

    attempt = _queue(mem)
    mem.mp.setattr("kazma_core.config_store.get_config_store", dict)
    mem.mp.setenv("KAZMA_PG_BACKUP_ENABLED", dumps)
    mem.mp.setattr(documents, "installed_document_backends", lambda: ("postgres", "postgres"))
    if case == "no pg_dump":
        mem.mp.setattr("tests.test_document_backup_digests._dump", broken(PgToolNotFound))
    elif case == "pin":
        mem.mp.setattr(backup_pg, "_write_pin", Mock(return_value=Mock(unlink=broken(PermissionError))))
    elif case == "late error":
        mem.mp.setattr(backup_pg, "say_contradictory", broken(OSError))
    elif case != "whole":
        mem.mp.setattr(backup_pg, "_snapshot_references", broken(psycopg.errors.UndefinedTable))
        mem.mp.setattr(backup_pg, "_table_counts", lambda cur: {"documents": 1} if case == "a table gone" else {})
    assert tq.enqueue_task("native_backup", {})
    row = attempt()
    expected = "failed" if case == "late error" else "completed"
    assert row["status"] == ("pending" if says else expected)
    assert case != "pin" or "pin cleanup failed" in caplog.text
    assert not says or (f"documents (not made, {says})" in row["error_log"] and "private" not in row["error_log"])
    assert len(list(tmp_path.rglob("*document-pg-*"))) == folders
    if case == "no tables":  # by hand: nothing was saved
        script = Path(__file__).parents[1] / "scripts" / "document_pg_backup.py"
        mem.mp.setattr("kazma_core.env_files.load_env_files", lambda: None)
        assert runpy.run_path(str(script))["main"](["backup", "--dest", str(tmp_path / "by hand")]) == 1
