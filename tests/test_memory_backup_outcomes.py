"""What a memory backup covers, and which recovery points stay."""

from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from kazma_core import paths
from kazma_core.backup import universal
from kazma_core.documents import backup as documents
from kazma_core.memory import backup, task_queue as tq, v2_health, worker_bootstrap
from kazma_ui import i18n
from tests.test_memory_backups_page import _client
from tests.test_memory_queue_retries import mem  # noqa: F401
from tests.test_native_backup_parts import _queue
from tests.test_offsite_retention import _Provider, _Rclone, _native, _rclone

STATE, OPS = "memory_state", "memory_ops"


@pytest.mark.parametrize("button", [True, False], ids=["button", "job"])
@pytest.mark.parametrize(("failed", "absent", "status", "en", "ar"), [
    ([OPS], [], "partial", "Memory saved. The task queue", "حُفظت الذاكرة. تعذّر نسخ قائمة المهام"),
    ([STATE], [], "failed", "Only the task queue", "نُسخت قائمة المهام فقط"),
    ([STATE, OPS], [], "failed", "memory or the task queue", "الذاكرة وقائمة المهام"),
    ([], [STATE, OPS], "skipped", "No memory to back up yet", "لا توجد ذاكرة لنسخها بعد"),
    ([], [STATE], "skipped", "No memory to back up yet", "لا توجد ذاكرة لنسخها بعد"),
    ([], [OPS], "success", "Backed up", "نُسخت احتياطيًا"),
    ([], [], "success", "Backed up", "نُسخت احتياطيًا"),
], ids=["state", "queue", "neither", "new", "no-state", "no-queue", "both"])
def test_backup_coverage(mem, tmp_path, button, failed, absent, status, en, ar):
    copy = backup._backup_one
    calls = []

    def attempt(src, dest):
        calls.append(src.stem)
        return src.stem not in failed and copy(src, dest)

    mem.mp.setattr(backup, "_backup_one", attempt)
    mem.mp.setattr(documents, "perform_document_backup", lambda **kw: {"ok": True})
    alarm = Mock()
    mem.mp.setattr("kazma_core.observability.ops_alerts.alert", alarm)
    # Keep the worker's own queue available while simulating first use.
    save = backup.perform_native_backups

    def run(**kw):
        with mem.mp.context() as patch:
            for name, attr in ((STATE, "primary_memory_db"), (OPS, "memory_ops_db")):
                if name in absent:
                    patch.setattr(paths, attr, lambda: tmp_path / "unused.db")
            return save(**kw)

    mem.mp.setattr(backup, "perform_native_backups", run)
    if button:
        for lang, words in (("en", en), ("ar", ar)):
            mem.mp.setattr(i18n, "current_language", lambda: lang)
            answer = _client().post("/api/system/memory/backup").json()
            assert answer["status"] == status
            assert answer["failed"] == failed and answer["absent"] == absent
            assert words in answer["message"]
        return

    job = _queue(mem)
    assert tq.enqueue_task("native_backup", {})
    row = job()
    expected = "pending" if failed else "skipped" if STATE in absent else "completed"
    assert row["status"] == expected
    assert ("native_backup" in v2_health._queue_ages(mem.ops)["last_success"]) == (expected == "completed")
    alarm.assert_not_called()
    if failed:
        assert en in row["error_log"] and ar in row["error_log"]
        assert json.loads(row["payload_json"])["pending_databases"] == failed
        calls.clear()
        mem.mp.setattr(backup, "_backup_one", lambda s, d: calls.append(s.stem) or copy(s, d))
        assert job()["status"] == "completed"
        assert calls == failed


@pytest.mark.parametrize("part", ["queue", "documents"])
def test_retry_requires_memory(mem, part):
    mem.mp.setattr(documents, "perform_document_backup", Mock(side_effect=[{"ok": part == "queue"}, {"ok": True}]))
    copy = backup._backup_one
    if part == "queue":
        mem.mp.setattr(backup, "_backup_one", lambda s, d: s.stem == STATE and copy(s, d))
    job = _queue(mem)
    assert tq.enqueue_task("native_backup", {})
    assert job()["status"] == "pending"
    state, = paths.backups_dir().glob("memory_state_*.db")
    state.unlink()
    mem.mp.setattr(backup, "_backup_one", lambda s, d: s.stem == OPS and copy(s, d))
    assert job()["status"] == "pending"


def test_documents_retry_without_a_recorded_restore_point(mem):
    mem.mp.setattr(documents, "perform_document_backup", lambda **kw: {"ok": True})
    job = _queue(mem)
    assert tq.enqueue_task("native_backup", {"pending_parts": ["documents"]})
    assert job()["status"] == "incomplete"
    assert "native_backup" not in v2_health._queue_ages(mem.ops)["last_success"]


@pytest.mark.parametrize("saved", [STATE, OPS, "neither", "new"])
def test_control_forced_complete(mem, tmp_path, saved):
    copy = backup._backup_one
    mem.mp.setattr(backup, "_backup_one", lambda s, d: s.stem == saved and copy(s, d))
    if saved == "new":
        mem.mp.setattr(paths, "primary_memory_db", lambda: tmp_path / "unused.db")
        mem.mp.setattr(backup, "_backup_one", copy)
    mem.mp.setattr(documents, "perform_document_backup", lambda **kw: {"ok": True})
    mem.mp.setattr(backup._BackupResult, "outcome", "complete")
    assert _client().post("/api/system/memory/backup").json()["status"] == "success"
    job = _queue(mem)
    assert tq.enqueue_task("native_backup", {})
    assert job()["status"] == "completed"
    assert "native_backup" in v2_health._queue_ages(mem.ops)["last_success"]


@pytest.mark.parametrize("same_second", [False, True])
def test_last_restorable_memory(mem, same_second):
    from kazma_core.db import sqlite_snapshot

    ticks = iter(range(100, 110))
    mem.mp.setattr(backup, "time", SimpleNamespace(time=lambda: next(ticks)))
    state, queue = backup.perform_native_backups()
    if same_second:
        ticks = iter(range(100, 108))
    else:
        os.utime(state, (1, 1))
        for i in range(8):
            (state.parent / f"memory_state_{200+i}.db").write_bytes(b"unreadable")
    snapshot = sqlite_snapshot.snapshot_to_new_file

    def queue_only(src, dest):
        if src.stem == STATE:
            raise OSError("unavailable")
        snapshot(src, dest)

    mem.mp.setattr(sqlite_snapshot, "snapshot_to_new_file", queue_only)
    for _ in range(8):
        assert backup.perform_native_backups(retention=7).failed == [STATE]
    assert backup._memory_backup_bytes(state) > 0
    assert len(list(queue.parent.glob("memory_ops_*.db"))) == 7
    if not same_second:
        mem.mp.setattr(backup, "_memory_backup_bytes", lambda path, **_: 1)
        backup.prune_old_backups(retention=6)
        assert not state.exists()


def test_damaged_pages_never_push_out_the_last_good_memory(mem, tmp_path):
    mem.db.execute("CREATE TABLE more AS WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 99) "
                   "SELECT randomblob(3000) FROM n")
    mem.db.commit()
    good, _ = backup.perform_native_backups()
    os.utime(good, (1, 1))
    live = tmp_path / "live" / "memory_state.db"
    live.parent.mkdir()
    live.write_bytes(good.read_bytes()[:-40 * 4096] + b"\xff" * 40 * 4096)
    mem.mp.setattr(paths, "primary_memory_db", lambda: str(live))
    ticks = iter(range(1000, 1008))
    mem.mp.setattr(backup, "time", SimpleNamespace(time=lambda: next(ticks)))
    for _ in range(8):
        assert backup.perform_native_backups(retention=7).failed == [STATE]
    assert good.is_file()


@pytest.mark.parametrize("gap", [{"db_fail": 1}, {"db_fail": 0, "files_failed": 1}], ids=["database", "file"])
def test_the_alert_says_that_offsite_copies_add_up(monkeypatch, gap):
    alarm = Mock()
    monkeypatch.setattr("kazma_core.observability.ops_alerts.alert", alarm)
    for offsite in ({"ok": True}, {"ok": True, "prune_skipped": "incomplete backup"}):
        universal._alert_on_backup_gaps(offsite, **gap)
        assert ("every run adds one" in alarm.call_args.args[2]) == ("prune_skipped" in offsite)
    keep_all = universal._prune_offsite(None, None, pattern=universal._NATIVE_COPY, current="1.zip", keep=0, complete=False)
    assert asyncio.run(keep_all) == {}


@pytest.mark.parametrize(("result", "expected"), [
    ({"ok": True}, "completed"), ({"ok": False, "backup_dir": "1"}, "incomplete"),
    ({"ok": False, "phase": "copy"}, "skipped"), (OSError(), "incomplete"),
])
def test_universal_job_records_coverage(mem, result, expected):
    job = _queue(mem)
    mem.mp.setitem(tq._HANDLERS, "universal_backup", worker_bootstrap._handle_universal_backup)
    mem.mp.setattr(universal, "perform_universal_backup", Mock(side_effect=[result]))
    assert tq.enqueue_task("universal_backup", {})
    assert job()["status"] == expected
    assert ("universal_backup" in v2_health._queue_ages(mem.ops)["last_success"]) == (expected == "completed")
    mem.ops.execute("UPDATE memory_task_queue SET updated_at = 1")
    mem.ops.commit()
    assert tq.purge_completed_tasks() == 1


@pytest.mark.parametrize("native", [True, False], ids=["native", "rclone"])
@pytest.mark.parametrize("control", [False, True], ids=["protected", "force-complete"])
def test_offsite_generations(tmp_path, monkeypatch, native, control):
    remote = _Provider(["0.zip"]) if native else _Rclone("")
    (_native if native else _rclone)(monkeypatch, remote, keep=7)
    if control:
        monkeypatch.setattr(universal, "_manifest_complete", lambda manifest: True)
    reports = []
    for i in range(1, 10):
        dest = tmp_path / str(i)
        dest.mkdir()
        (dest / "manifest.json").write_text(json.dumps({"complete": i == 9}), encoding="utf-8")
        if not native:
            remote.folders = "".join(f"{n}/\n" for n in range(i + 1)
                                     if f"r2:kazma-backups/{n}" not in remote.purged())
        reports.append(universal._offsite_sync(dest))
        if i == 8:
            deleted = remote.deleted if native else remote.purged()
            assert bool(deleted) == control
            if not control:
                assert all(r["ok"] and "incomplete" in r["prune_skipped"] for r in reports)
    if not control:
        suffix = ".zip" if native else "/"
        assert reports[-1]["pruned"] == [f"{n}{suffix}" for n in range(3)]
