"""A missing helper is named before the next backup, and on a failed copy."""

from __future__ import annotations

import asyncio
from unittest.mock import Mock

import pytest
from kazma_core import config_store, host_programs
from kazma_core.backup import encrypted_cloud, restic_repo, restore_drill, universal, wal_archive
from kazma_core.db import backend
from kazma_core.memory import worker_bootstrap as worker
from kazma_core.migration import pg_bridge
from kazma_core.observability import alert_catalog, open_problems, ops_alerts, program_watch as watch
from kazma_ui import i18n


@pytest.fixture
def cards(monkeypatch):
    sent = []

    def send(key, title, detail="", **options):
        sent.append((key, title, detail))
        if "on_delivery" in options:
            options["on_delivery"](not getattr(send, "refuse", False))
        return True

    monkeypatch.setattr(ops_alerts, "alert", send)
    return sent


@pytest.mark.parametrize(("lang", "missing"), [("en", "missing"), ("ar", "غير موجود")])
def test_failed_copy_names_the_program_first(cards, monkeypatch, lang, missing):
    monkeypatch.setattr(i18n, "install_language", lambda: lang)
    unsafe = " /private/backup --password=private-value"
    universal._alert_cloud_copy_failed("restic is not installed" + unsafe, "skipped")
    universal._alert_on_backup_gaps({"error": unsafe, "note": "rclone not on PATH"}, 0)
    universal._alert_snapshot_failed("remote", "The write probe would not run: rclone is not installed" + unsafe)
    drill = restore_drill.DrillResult("test")
    drill.add("restic:data", None, "restic is not installed" + unsafe)
    restore_drill._alert_failure(drill)
    for (_, title, detail), name in zip(cards, ["restic", "rclone", "rclone", "restic"], strict=True):
        assert name in title and missing in title
        assert "private" not in title + detail
    universal._alert_on_backup_gaps({"error": "rclone did not answer"}, 0)
    assert missing not in cards[-1][1]


def test_skipped_copies_are_not_successes(cards, monkeypatch, tmp_path):
    repo = {"remote": "rclone:test:copy"}
    monkeypatch.setattr(restic_repo, "configured_repos", lambda: repo)
    monkeypatch.setattr(restic_repo, "repo_paths", lambda: repo or {"local": "/unused"})
    monkeypatch.setattr(restic_repo, "restic_available", lambda: True)
    monkeypatch.setattr(restic_repo, "ensure_password", lambda: ("fake", False))
    monkeypatch.setattr(restic_repo, "backup", lambda *a, **kw: restic_repo.ResticResult(
        ok=True, skipped="restic is not installed"))
    failed = worker._snapshot_pg_to_restic(tmp_path)
    assert failed == ["remote"]
    worker._alert_pg_offsite(failed)
    assert not universal._snapshot_to_restic(tmp_path)["remote"]["ok"]
    monkeypatch.setattr(encrypted_cloud, "repo_for_backup", lambda: "fake")
    monkeypatch.setattr(encrypted_cloud, "record_copy", Mock())
    monkeypatch.setattr(restic_repo, "restic_available", lambda: False)
    assert not wal_archive._push_encrypted(tmp_path)["ok"]
    assert len(cards) == 3 and all("restic" in title for _, title, _ in cards)
    repo.clear()
    drill = restore_drill.DrillResult("fresh")
    restore_drill._check_restic_data(drill)
    assert not drill.checks


@pytest.fixture
def machine(monkeypatch, tmp_path):
    monkeypatch.setattr(watch, "_last_check", None)
    store = config_store._InMemoryStore(writable=True)
    monkeypatch.setattr(config_store, "get_config_store", lambda: store)
    monkeypatch.setattr(backend, "is_postgres", lambda: False)
    monkeypatch.setattr(wal_archive, "archive_set_up", lambda: False)
    monkeypatch.setattr(restic_repo, "_data_dir", lambda: tmp_path)
    monkeypatch.setattr(restic_repo, "ensure_password", lambda: ("", False))
    monkeypatch.setattr(pg_bridge, "_installed_tool", lambda name: None)
    monkeypatch.setenv("KAZMA_DB_CONTAINER", pg_bridge.NO_CONTAINER)
    monkeypatch.delenv("KAZMA_PG_BACKUP_ENABLED", raising=False)
    monkeypatch.setattr(host_programs, "locate", Mock(return_value=None))
    return store.set


def test_only_required_programs(machine, cards, monkeypatch):
    machine("backups.offsite.provider", "s3")
    watch.sweep(now=1)
    assert not cards and not host_programs.locate.called
    machine("backups.restic.remote", "rclone:test:copy")
    watch.sweep(now=86401)
    assert {c[0] for c in cards} == {"program.missing.restic", "program.missing.rclone"}
    assert "test:copy" not in str(cards) and "restic.net" in str(cards) and "rclone.org" in str(cards)
    monkeypatch.setattr(backend, "is_postgres", lambda: True)
    machine("backups.pg.enabled", False)
    watch.sweep(now=172801)
    assert len(cards) == 2
    machine("backups.pg.enabled", True)
    monkeypatch.setattr(pg_bridge, "_installed_tool", lambda name: "/elsewhere/bin" if name == "pg_restore" else None)
    watch.sweep(now=259201)
    monkeypatch.setattr(wal_archive, "archive_set_up", lambda: True)
    watch.sweep(now=345601)
    assert [c[0] for c in cards[2:]] == ["program.missing.pg_dump", "program.missing.pg_basebackup"]
    assert all("PostgreSQL" in c[2] for c in cards[2:])


def test_receipts_restart_and_doubt(machine, cards, monkeypatch):
    machine("backups.restic.remote", "s3:example")
    for day in (1, 2, 3):
        ops_alerts.alert.refuse = day == 1
        monkeypatch.setattr(watch, "_last_check", None)  # restart with only the store
        watch.sweep(now=day * 86400)
    assert [c[0] for c in cards] == ["program.missing.restic"] * 2
    host_programs.locate.side_effect = OSError
    watch.sweep(now=4 * 86400)
    host_programs.locate.side_effect = None
    host_programs.locate.return_value = "/outside/path"
    with monkeypatch.context() as mp:
        mp.setattr(restic_repo, "configured_repos", Mock(side_effect=RuntimeError))
        watch.sweep(now=5 * 86400)
    assert len(cards) == 2
    problem = open_problems._programs("ar")[0]
    assert "restic" in problem.title and "المشفّرة" in problem.detail and "restic.net" in problem.fix
    watch.sweep(now=6 * 86400)
    assert not open_problems._programs("en")
    assert alert_catalog.entry_for(cards[0][0]).closed_by == alert_catalog.entry_for(cards[-1][0]).key
    host_programs.locate.return_value = None
    watch.sweep(now=7 * 86400)
    assert [c[0] for c in cards[2:]] == ["program.back.restic", "program.missing.restic"]
    machine("backups.restic.remote", "")
    watch.sweep(now=8 * 86400)
    assert not open_problems._programs("en") and len(cards) == 4


def test_sweep_runs_off_loop_once_a_day(machine, cards):
    machine("backups.offsite.rclone_remote", "fake:copies")
    sweep = dict(worker._MAINTENANCE_SWEEPS)["backup programs"]

    def find(name):
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()
        return "/homebrew/bin/rclone"

    host_programs.locate.side_effect = find
    asyncio.run(worker._run_sweeps((("backup programs", sweep),) * 2))
    assert host_programs.locate.call_count == 2 and not cards
