"""A missing helper is named before the next backup, and on a failed copy."""

from __future__ import annotations

import asyncio
from unittest.mock import Mock

import pytest
from kazma_core import config_store, host_programs
from kazma_core.backup import encrypted_cloud, restic_repo, restore_drill, universal, wal_archive
from kazma_core.db import backend, pg_backup
from kazma_core.memory import worker_bootstrap as worker
from kazma_core.migration import pg_bridge
from kazma_core.observability import alert_catalog, open_problems, ops_alerts, program_watch as watch
from kazma_ui import i18n, problems_api


def answers(monkeypatch, owner, **values):
    for name, value in values.items():
        monkeypatch.setattr(owner, name, lambda *a, value=value, **kw: value)


@pytest.fixture
def cards(monkeypatch):
    sent = []
    def send(key, title, detail="", **options):
        sent.append((key, title, detail))
        options.get("on_delivery", bool)(not getattr(send, "refuse", False))
        return True
    monkeypatch.setattr(ops_alerts, "alert", send)
    return sent


@pytest.mark.parametrize(("lang", "missing"), [("en", "missing"), ("ar", "غير موجود")])
def test_failed_copy_names_the_program_first(cards, monkeypatch, lang, missing):
    monkeypatch.setattr(i18n, "install_language", lambda: lang)
    unsafe = " /private/backup --password=private-value"
    universal._alert_cloud_copy_failed("restic is not installed" + unsafe, "skipped")
    universal._alert_on_backup_gaps({"error": "token expired" + unsafe, "note": "rclone not on PATH"}, 0)
    for failed in (universal._alert_snapshot_failed, worker._alert_repo_unhealthy):
        failed("remote", "The write probe would not run: rclone is not installed" + unsafe)
    drill = restore_drill.DrillResult("test")
    drill.add("restic:data", None, "restic is not installed" + unsafe)
    restore_drill._alert_failure(drill)
    for (_, title, detail), name in zip(cards, ["restic", "rclone", "rclone", "rclone", "restic"], strict=True):
        assert name in title and missing in title and "private" not in title + detail
    drill.add("database", False, "damaged")
    restore_drill._alert_failure(drill)
    universal._alert_snapshot_failed("remote", "rclone did not answer" + unsafe)
    assert all(missing not in title and "private" not in detail for _, title, detail in cards[-2:])
    assert "token expired" in cards[1][2] and "damaged" in cards[-2][2]
    reason = "'pg_dump' not found on PATH and not reachable via docker exec db. Set KAZMA_DB_CONTAINER."
    answers(monkeypatch, pg_backup, pg_backup_enabled=True, perform_pg_backup=None, last_pg_backup_failure=reason)
    asyncio.run(worker._handle_native_pg_backup({}))
    assert "pg_dump" in cards[-1][1] and "KAZMA_DB_CONTAINER" in cards[-1][2]


def test_skipped_copies_are_not_successes(cards, monkeypatch, tmp_path):
    skipped = restic_repo.ResticResult(ok=True, skipped="restic is not installed")
    answers(monkeypatch, restic_repo, configured_repos={"remote": "s3:x"}, repo_paths={"remote": "s3:x"},
            restic_available=True, ensure_password=("fake", False), backup=skipped)
    assert (failed := worker._snapshot_pg_to_restic(tmp_path)) == ["remote"]
    worker._alert_pg_offsite(failed)
    assert not universal._snapshot_to_restic(tmp_path)["remote"]["ok"]
    answers(monkeypatch, encrypted_cloud, repo_for_backup="fake", record_copy=None)
    answers(monkeypatch, restic_repo, restic_available=False)
    assert not wal_archive._push_encrypted(tmp_path)["ok"]
    assert len(cards) == 3 and all("restic" in title for _, title, _ in cards)


@pytest.fixture
def machine(monkeypatch, tmp_path):
    monkeypatch.setattr(watch, "_last_check", None)
    store = config_store._InMemoryStore(writable=True)
    answers(monkeypatch, config_store, get_config_store=store)
    answers(monkeypatch, backend, is_postgres=False)
    answers(monkeypatch, wal_archive, archive_set_up=False, _superuser_password="")
    answers(monkeypatch, restic_repo, _data_dir=tmp_path, ensure_password=("", False))
    answers(monkeypatch, pg_bridge, _installed_tool=None)
    answers(monkeypatch, host_programs, this_os="windows")
    monkeypatch.setenv("KAZMA_DB_CONTAINER", "")
    monkeypatch.delenv("KAZMA_PG_BACKUP_ENABLED", raising=False)
    monkeypatch.setattr(host_programs, "locate", Mock(return_value=None))
    return store.set


def test_only_required_programs(machine, cards, monkeypatch, tmp_path):
    machine("backups.offsite.provider", "s3")
    machine("backups.offsite.rclone_remote", "test:fallback")  # restic isn't set up here
    answers(monkeypatch, restic_repo, restic_available=False)
    watch.sweep(now=1)
    restore_drill._check_restic_data(drill := restore_drill.DrillResult("fresh"))
    assert universal._snapshot_to_restic(tmp_path) is None
    assert not cards and not drill.checks and not host_programs.locate.called
    machine("backups.restic.remote", "rclone:test:copy")
    assert not universal._snapshot_to_restic(tmp_path)["remote"]["ok"] and "restic" in cards.pop()[1]
    watch.sweep(now=86401)
    assert {c[0] for c in cards} == {"program.missing.restic", "program.missing.rclone"}
    assert "test:copy" not in str(cards) and "restic.net" in str(cards) and "rclone.org" in str(cards)
    answers(monkeypatch, backend, is_postgres=True)
    machine("backups.pg.enabled", False)
    answers(monkeypatch, wal_archive, archive_set_up=True)
    watch.sweep(now=172801)
    machine("backups.pg.enabled", True)
    monkeypatch.setattr(pg_bridge, "_installed_tool", lambda name: "/elsewhere/bin" if name == "pg_restore" else None)
    assert watch.sweep(now=259201) is None and len(cards) == 2  # Docker may supply them
    monkeypatch.setenv("KAZMA_DB_CONTAINER", pg_bridge.NO_CONTAINER)
    answers(monkeypatch, wal_archive, _superuser_password="fake")
    watch.sweep(now=345601)
    assert [c[0] for c in cards[2:]] == ["program.missing.pg_dump", "program.missing.pg_basebackup"] and "PostgreSQL" in cards[-1][2]


def test_receipts_restart_and_doubt(machine, cards, monkeypatch):
    machine("backups.restic.remote", "s3:example")
    machine(watch.STATE, {"restic": "unreadable"})
    for day in (1, 2, 3):
        ops_alerts.alert.refuse = day == 1
        monkeypatch.setattr(watch, "_last_check", None)  # restart with only the store
        watch.sweep(now=day * 86400)
    assert [c[0] for c in cards] == ["program.missing.restic"] * 2
    host_programs.locate.side_effect = OSError
    watch.sweep(now=4 * 86400)
    host_programs.locate.configure_mock(side_effect=None, return_value="/outside/path")
    with monkeypatch.context() as mp:
        mp.setattr(restic_repo, "configured_repos", Mock(side_effect=RuntimeError))
        watch.sweep(now=5 * 86400)
    row, = open_problems.open_problems("ar", sources={*open_problems._SOURCES} & {*open_problems._INSTALL_SOURCES} & {open_problems._programs})["problems"]
    problems_api.word_problem(row, "ar")
    assert "restic" in row["title"] and "المشفّرة" in row["detail"] and "restic.net" in row["todo"] and not row["fix"]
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
    machine("backups.restic.remote", "rclone:fake:copies")
    sweep = dict(worker._MAINTENANCE_SWEEPS)["backup programs"]
    def find(name):
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()
        return "/homebrew/bin/rclone"
    host_programs.locate.side_effect = find
    asyncio.run(worker._run_sweeps((("backup programs", sweep),) * 2))
    assert host_programs.locate.call_count == 2 and not cards
