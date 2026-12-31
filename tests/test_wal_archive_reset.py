"""A crash-reset WAL archive is judged from the folder, and a failure still pages.

28 Nov 2026, live: after a Windows blue screen, PostgreSQL 18 reset
``pg_stat_archiver`` during crash recovery, so there was no last archived
time. The sweep paged ``backup.wal_archive_stale`` ("nothing has been
archived yet") while finished segments kept arriving in the archive folder.
That page was a false alarm.

The judge now reads the newest finished segment's modification time when
the statistics are empty or were reset. A failing archiver (its last
failure newer than its last success) still pages. The words name which
source decided. The folder is listed off the event loop.

No Postgres server and no install folder: a ``tmp_path`` archive and a
status dict. The rule from before this change is the negative control of
the 28 Nov case: it still pages that case, and the judge does not.
"""

from __future__ import annotations

import ast
import asyncio
import os
import subprocess
import threading
import time
from functools import partial
from pathlib import Path
from unittest.mock import Mock

import pytest
from kazma_core.backup import wal_archive
from kazma_core.data_folder import Layout
from kazma_core.observability import alerts, ops_alerts, outage_pages
from kazma_core.postgres_service import PG_MAJOR

REPO = Path(__file__).resolve().parents[1]
NOW = 1_700_000_000.0
SEGMENT = "0000000100000000000000AB"
LATER = "0000000100000000000000AD"
STATS = "judged from the server's archive statistics (pg_stat_archiver)"
FOLDER = "judged from the newest segment in the archive folder"
_DECISIONS = (
    "nothing has been archived",
    "the last copy failed",
    "no segment archived for",
    "archive_mode is off",
)
_FOLDER_READS = frozenset({"archive_problem", "_newest_segment_mtime"})


def _emptied() -> dict:
    """``pg_stat_archiver`` after crash recovery: nothing counted since the reset."""
    return {
        "mode": "on",
        "archived_count": 0,
        "last_archived_wal": None,
        "last_archived_at": None,
        "failed_count": 0,
        "last_failed_wal": None,
        "last_failed_at": None,
        "stats_reset_at": NOW - 120.0,
    }


def _failing() -> dict:
    """A real failure on top of a reset: the last copy is newer than the last success."""
    status = _emptied()
    status["last_archived_at"] = NOW - 600.0
    status["failed_count"] = 3
    status["last_failed_at"] = NOW - 20.0
    status["last_failed_wal"] = "0000000100000000000000FF"
    return status


def _plant(folder: Path, mtime: float, name: str = SEGMENT) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(b"wal")
    os.utime(path, (mtime, mtime))
    return path


def _stale_at() -> float:
    return NOW - wal_archive.STALE_AFTER_S - 120.0


def _rule_before_the_folder(status: dict, now: float) -> str | None:
    """The judge as it stood on 28 Nov: the statistics alone.

    A segment sitting in the folder did not change this answer. The fresh
    case below still makes this rule speak, which is what paged that night.
    """
    if status.get("mode") != "on":
        return "archive_mode is off: the server keeps no WAL"
    failed_at, done_at = status.get("last_failed_at"), status.get("last_archived_at")
    if failed_at and (not done_at or failed_at > done_at):
        return f"the last copy failed (segment {status.get('last_failed_wal')})"
    if done_at is None:
        return "nothing has been archived yet"
    if now - done_at > wal_archive.STALE_AFTER_S:
        return f"no segment archived for {int((now - done_at) // 60)} minutes"
    return None


def _record(tmp_path: Path, archive: Path | str) -> dict:
    return {
        "wal_archive_dir": str(archive),
        "base_backup_dir": str(tmp_path / "bases"),
        "major": PG_MAJOR,
        "os": "windows",
        "port": 5432,
        "offsite_tag": f"pg{PG_MAJOR}-",
    }


def _sweep(monkeypatch, record, status, pages, *, data_folder=None, seen=None) -> None:
    """The sweep's readers, with no server and no offsite upload.

    The fakes are set on the modules the sweep imports inside the call.
    A string path would count as a patched value import wherever a product
    file binds that name at import time (``postgres_upgrade`` binds
    ``read_record``).
    """
    import importlib.util
    import sys
    import types

    from kazma_core import data_folder as data_folder_mod
    from kazma_core import postgres_service
    from kazma_core.db import backend
    from kazma_core.observability import ops_alerts

    if importlib.util.find_spec("psycopg") is None:
        # The sweep imports psycopg for its error class only; the reader that
        # would use it is stood in for. CI's Linux image has no psycopg
        # (prepush, 1 Dec): a stand-in keeps these tests running there
        # instead of skipping the regression they lock.
        monkeypatch.setitem(sys.modules, "psycopg", types.SimpleNamespace(Error=type("Error", (Exception,), {})))
    monkeypatch.setattr(postgres_service, "read_record", lambda path=None: {"postgres": record})
    monkeypatch.setattr(backend, "get_database_url", lambda: "postgresql://kazma@127.0.0.1/kazma")
    monkeypatch.setattr(wal_archive, "archiver_status", lambda dsn: status)
    monkeypatch.setattr(wal_archive, "_waiting_after", None)
    monkeypatch.setattr(outage_pages, "_file", lambda: Path(record["base_backup_dir"]).parent / "outage_pages.json")
    monkeypatch.setattr(wal_archive, "_superuser_password", lambda: "")
    monkeypatch.setattr(data_folder_mod, "chosen", lambda path=None: data_folder)

    def push(archive_dir, **kwargs):
        if seen is not None:
            seen["pushed"] = Path(archive_dir)
        return {"ok": True, "sent": 0, "failed": []}

    def prune(archive_dir, root=None):
        if seen is not None:
            seen["pruned"] = Path(archive_dir)
        return 0

    monkeypatch.setattr(wal_archive, "_push_offsite", push)
    monkeypatch.setattr(wal_archive, "prune", prune)

    def fake_alert(key, title, detail="", **kw):
        pages.append({"key": key, "title": title, "detail": detail, "kw": kw})
        return True

    monkeypatch.setattr(ops_alerts, "alert", fake_alert)
    monkeypatch.setattr(ops_alerts, "_has_any_sink", lambda: True)


def _assert_page(pages: list[dict], last_at: float | None, cause: str = "") -> None:
    assert len(pages) == 1, pages
    page = pages[0]
    assert page["key"] == "backup.wal_archive_stale"
    assert page["title"] == "The database archive is behind" and page["detail"].startswith(cause)
    assert page["kw"]["severity"] == "warn"
    assert not any(words in page["detail"] for words in (STATS, FOLDER, "pg_stat_archiver"))
    when = time.strftime("%H:%M on %Y-%m-%d", time.localtime(last_at))
    until = "latest restore time is unknown" if last_at is None else f"restore the database only up to {when}"
    assert until in page["detail"]


# -- the 28 Nov case and its control --------------------------------------------------------------


def test_emptied_statistics_and_a_fresh_segment_are_not_stale(tmp_path):
    folder = tmp_path / "wal"
    _plant(folder, NOW - 60.0)
    status = _emptied()
    old = _rule_before_the_folder(status, NOW)
    assert old is not None and "nothing has been archived" in old
    assert wal_archive.archive_problem(status, now=NOW, archive_dir=folder) is None


def test_the_sweep_does_not_page_a_fresh_segment_after_a_reset(tmp_path, monkeypatch):
    folder = tmp_path / "wal"
    _plant(folder, NOW - 60.0)
    pages: list[dict] = []
    _sweep(monkeypatch, _record(tmp_path, folder), _emptied(), pages)
    assert wal_archive.wal_sweep(now=NOW) == "current"
    assert pages == []


@pytest.mark.parametrize("lang", ["en", "ar"])
@pytest.mark.parametrize("diagnostic", [
    'connection to server at "db.internal", port 6543 failed: refused\n\tIs it running for user "backup_role"?',
    'FATAL: password authentication failed\nHINT: no entry for host "db.internal", user "backup_role"',
    'could not translate host name "db.internal"', "No space left on device", "",
])
def test_weekly_backup_keeps_diagnostics_in_the_log(tmp_path, monkeypatch, caplog, diagnostic, lang):
    from kazma_ui.i18n import set_install_language

    set_install_language(lang)  # the root conftest puts it back
    folder = tmp_path / "wal"
    _plant(folder, NOW - 60)
    _sweep(monkeypatch, {**_record(tmp_path, folder), "bin_dir": str(tmp_path)}, _emptied(), pages := [])
    monkeypatch.setattr(wal_archive, "_superuser_password", lambda: "stand-in")
    ran = {"return_value": subprocess.CompletedProcess([], 1, "", diagnostic)} if diagnostic else {
        "side_effect": subprocess.TimeoutExpired(["pg_basebackup", "-h", "db.internal"], 3600)}
    monkeypatch.setattr(wal_archive, "_base_backup", partial(wal_archive._base_backup, run=Mock(**ran)))
    assert wal_archive.wal_sweep(now=NOW) == "current"
    page, = pages
    assert all(line in caplog.text for line in diagnostic.split("\n")) and page["key"] == "backup.pg_base_backup"
    assert "db.internal" not in str(page) and "backup_role" not in str(page)
    refused = "could not connect to Postgres (see kazma.log)" if lang == "en" else "الاتصال بقاعدة بيانات Postgres. راجع سجل kazma.log"
    assert ("within an hour" if not diagnostic else diagnostic if "space" in diagnostic else refused) in page["detail"]


def test_emptied_statistics_and_a_stale_segment_page_from_the_folder(tmp_path):
    folder = tmp_path / "wal"
    planted = _plant(folder, _stale_at())
    age = NOW - planted.stat().st_mtime
    assert age > wal_archive.STALE_AFTER_S
    status = _emptied()
    old = _rule_before_the_folder(status, NOW)
    assert old is not None and "nothing has been archived" in old
    got = wal_archive.archive_problem(status, now=NOW, archive_dir=folder)
    assert got is not None
    assert f"no segment archived for {int(age // 60)} minutes" in got
    assert FOLDER in got
    assert STATS not in got


def test_still_old_pages_once_then_recovers_once_across_a_restart(tmp_path, monkeypatch):
    last = NOW - 13 * 3600
    status = {"mode": "on", "last_archived_at": last, "last_archived_wal": SEGMENT, "finished_wal": LATER}
    _sweep(monkeypatch, _record(tmp_path, tmp_path / "wal"), status, pages := [])
    key = "backup.wal_archive_stale"
    wal_archive.wal_sweep(now=NOW)
    assert pages == [] and outage_pages.outage_page_owed(key) is None
    wal_archive.wal_sweep(now=NOW + 15 * 60)
    monkeypatch.setattr(wal_archive, "_waiting_after", None)  # a restart: only the marks file in tmp_path survives
    for minute in (30, 45, 60):
        wal_archive.wal_sweep(now=NOW + minute * 60)
    _assert_page(pages, last)
    for minute in (75, 90):
        status["last_archived_at"] = NOW + (minute - 1) * 60
        assert wal_archive.wal_sweep(now=NOW + minute * 60) == "current"
    assert [p["key"] for p in pages] == [key, key + ".resolved"]
    assert (pages[-1]["title"], pages[-1]["kw"]["severity"]) == ("The database archive is current again", "info")
    since = time.strftime("%H:%M on %Y-%m-%d", time.localtime(last))
    assert f"behind from {since}" in pages[-1]["detail"] and outage_pages.outage_page_owed(key) is None


def test_continuous_writes_warn_by_the_third_sweep_after_the_last_copy(tmp_path, monkeypatch):
    status = {"mode": "on", "last_archived_at": NOW, "last_archived_wal": SEGMENT, "finished_wal": LATER}
    _sweep(monkeypatch, _record(tmp_path, tmp_path / "wal"), status, pages := [])
    for minute in (15, 30, 45):
        assert pages == []
        wal_archive.wal_sweep(now=NOW + minute * 60)
    _assert_page(pages, NOW)


def test_an_old_copy_alone_never_warns(tmp_path, monkeypatch):
    """A quiet, slept or just started server: nothing it finished waits, whatever the clock or a new write says."""
    status = {"mode": "on", "last_archived_at": _stale_at(), "last_archived_wal": SEGMENT, "finished_wal": SEGMENT}
    _sweep(monkeypatch, _record(tmp_path, tmp_path / "wal"), status, pages := [])
    for minute, last in ((0, None), (15, SEGMENT), (35, SEGMENT), (800, SEGMENT)):  # at first there is no folder yet
        status["last_archived_wal"] = last
        wal_archive.wal_sweep(now=NOW + minute * 60)
    status["finished_wal"] = LATER  # finished a moment ago, its copy is under way
    wal_archive.wal_sweep(now=NOW + 815 * 60)
    status["last_archived_wal"] = SEGMENT[:-1] + "C"  # it moves, and is behind again
    wal_archive.wal_sweep(now=NOW + 830 * 60)
    assert pages == []


def test_an_open_alert_is_told_again_when_it_worsens_or_lasts(tmp_path, monkeypatch):
    clock, status = time.time(), {"mode": "on", "last_archived_at": _stale_at(), "last_archived_wal": SEGMENT, "finished_wal": LATER}
    _sweep(monkeypatch, _record(tmp_path, tmp_path / "wal"), status, pages := [])
    for minute in (0, 15, 30):
        wal_archive.wal_sweep(now=clock + minute * 60)
    assert len(pages) == 1
    status["mode"] = "off"
    wal_archive.wal_sweep(now=clock + 45 * 60)
    wal_archive.wal_sweep(now=clock + 60 * 60)
    assert len(pages) == 2 and "archiving is off" in pages[-1]["detail"]
    wal_archive.wal_sweep(now=clock + 13 * 3600)
    assert len(pages) == 3


@pytest.mark.parametrize("then_failed", [False, True])
def test_after_archiving_was_off_the_gap_is_said_and_a_base_backup_made(tmp_path, monkeypatch, then_failed):
    status = {"mode": "off", "last_archived_at": NOW - 60, "last_archived_wal": SEGMENT, "finished_wal": LATER}
    since = time.strftime("%H:%M on %Y-%m-%d", time.localtime(NOW - 60))
    pages, base = [], Mock(side_effect=[RuntimeError("disk full"), Path("base")])
    _sweep(monkeypatch, _record(tmp_path, tmp_path / "wal"), status, pages)
    wal_archive.wal_sweep(now=NOW)
    monkeypatch.setattr(wal_archive, "_superuser_password", lambda: "made-up")
    monkeypatch.setattr(wal_archive, "_base_backups", lambda root: [Path(str(int(NOW)))])
    monkeypatch.setattr(wal_archive, "_base_backup", base)
    status.update(_failing() | {"last_archived_at": NOW + 300, "last_failed_at": NOW + 400} if then_failed else {"mode": "on"})
    wal_archive.wal_sweep(now=NOW + 900)  # nothing new while the first copy is still to come
    assert len(pages) == 1 + then_failed and f"only up to {since}" in pages[-1]["detail"]
    status.update(mode="on", last_failed_at=None, archived_count=1, last_archived_at=NOW + 1000)
    for minute in (17, 18, 19):  # the first base backup fails, the second is made, a third is not needed
        wal_archive.wal_sweep(now=NOW + minute * 60)
    assert base.call_count == 2 and (solved := [p for p in pages if p["key"].endswith(".resolved")])
    assert len(solved) == 1 and f"cannot restore to a time after {since} until a new base backup" in solved[0]["detail"]


@pytest.mark.parametrize("fixed", [False, True])
def test_an_alert_no_chat_app_took_is_sent_again(tmp_path, monkeypatch, fixed):
    """The mark is on disk, so a restart of Kazma in between changes nothing."""
    _sweep(monkeypatch, _record(tmp_path, tmp_path / "wal"), status := _failing(), pages := [])
    wal_archive.wal_sweep(now=NOW)
    pages[0]["kw"]["on_delivery"](False)
    assert outage_pages.outage_page_owed("backup.wal_archive_stale") is None
    if fixed:
        status.update(archived_count=1, last_archived_at=NOW + 900)
    wal_archive.wal_sweep(now=NOW + 900)
    assert [p["key"] for p in pages] == ["backup.wal_archive_stale"] * (1 if fixed else 2)


@pytest.mark.parametrize(("full", "added"), [(False, False), (False, True), (True, False)])
def test_no_chat_app_or_a_full_disk_does_not_repeat_it_at_every_sweep(tmp_path, monkeypatch, full, added):
    _sweep(monkeypatch, _record(tmp_path, tmp_path / "wal"), status := _failing(), pages := [])
    sink, held = [full], [] if full else [Mock(subsystem="undelivered:backup.wal_archive_stale")]
    monkeypatch.setattr(ops_alerts, "_has_any_sink", lambda: sink[0])
    monkeypatch.setattr(alerts.AlertDispatcher, "resolve_alerts_for_subsystem", bell := Mock())
    monkeypatch.setattr(alerts.AlertDispatcher, "get_recent_alerts", lambda: held)
    if full:  # there is room again when it is solved
        monkeypatch.setattr(outage_pages, "atomic_write_text", Mock(side_effect=[OSError(28, "No space left"), None]))
    for minute in (0, 15, 30):
        wal_archive.wal_sweep(now=NOW + minute * 60)
        pages[-1]["kw"]["on_delivery"](full)
    assert len(pages) == 1
    sink[0], held[:] = full or added, held if added else []  # a chat app is new, or a restart emptied the bell
    wal_archive.wal_sweep(now=NOW + 2000)
    assert len(pages) == 2 - full and pages[-1]["kw"]["cooldown_s"] == 0  # at once
    status.update(archived_count=1, last_archived_at=NOW + 2700)
    wal_archive.wal_sweep(now=NOW + 2700)
    assert len(pages) == 2 + added and outage_pages.outage_page_owed("backup.wal_archive_stale") is None
    bell.assert_called_once_with("undelivered:backup.wal_archive_stale")


def test_a_lost_reminder_is_sent_again_and_the_solved_message_still_comes(tmp_path, monkeypatch):
    _sweep(monkeypatch, _record(tmp_path, tmp_path / "wal"), status := _failing(), pages := [])
    clock = time.time()
    for hours in (0, 13):
        wal_archive.wal_sweep(now=clock + hours * 3600)
    pages[1]["kw"]["on_delivery"](False)
    wal_archive.wal_sweep(now=clock + 13.25 * 3600)
    assert len(pages) == 3
    pages[2]["kw"]["on_delivery"](False)
    status.update(archived_count=1, last_failed_at=None, last_archived_at=clock + 14 * 3600)
    wal_archive.wal_sweep(now=clock + 14 * 3600)
    assert pages[-1]["key"] == "backup.wal_archive_stale.resolved"


def test_chat_apps_that_refuse_are_not_asked_at_every_sweep_and_get_no_solved_message(tmp_path, monkeypatch):
    real, clock = ops_alerts.alert, time.time()
    _sweep(monkeypatch, _record(tmp_path, tmp_path / "wal"), status := {"mode": "off"}, asked := [])
    monkeypatch.setenv("KAZMA_OPS_ALERTS", "1")
    monkeypatch.setattr(ops_alerts, "alert", real)
    monkeypatch.setattr(ops_alerts, "_dispatch", lambda text, receipt: asked.append(receipt.key) or receipt(False))
    monkeypatch.setattr(alerts.AlertDispatcher, "_recent_alerts", [])
    for hour, times in ((0, 1), (0.25, 1), (0.5, 1), (0.75, 2), (1, 2), (1.25, 3), (8, 4)):
        monkeypatch.setattr(ops_alerts, "time", Mock(time=lambda now=clock + hour * 3600: now))
        if hour == 0.5:  # on again, but its copies hang: told at the second sweep, not after six hours
            status.update(mode="on", last_archived_at=clock - 3600, last_archived_wal=SEGMENT, finished_wal=LATER)
        if hour == 1.25:  # another named cause is told at once
            status.update(last_failed_at=clock)
        wal_archive.wal_sweep(now=clock + hour * 3600)
        assert asked == ["backup.wal_archive_stale"] * times
    status.update(archived_count=1, last_archived_at=clock + 8.25 * 3600)
    wal_archive.wal_sweep(now=clock + 8.25 * 3600)
    assert len(asked) == 4 and not alerts.AlertDispatcher.get_recent_alerts()


def test_a_refused_recovery_is_still_owed(tmp_path, monkeypatch, key="backup.wal_archive_stale"):
    _sweep(monkeypatch, _record(tmp_path, tmp_path / "wal"), status := _failing(), pages := [])
    wal_archive.wal_sweep(now=NOW)
    status.update(archived_count=1, last_archived_at=NOW + 900)
    with monkeypatch.context() as held:
        held.setattr(ops_alerts, "alert", lambda *a, **kw: False)
        wal_archive.wal_sweep(now=NOW + 900)
    assert outage_pages.outage_page_owed(key) is not None
    wal_archive.wal_sweep(now=NOW + 1800)
    assert [p["key"] for p in pages] == [key, key + ".resolved"]
    assert outage_pages.outage_page_owed(key) is None


def test_the_sweep_pages_a_stale_segment_from_the_folder(tmp_path, monkeypatch, caplog):
    folder = tmp_path / "wal"
    planted = _plant(folder, _stale_at())
    age = NOW + 900 - planted.stat().st_mtime
    pages: list[dict] = []
    _sweep(monkeypatch, _record(tmp_path, folder), _emptied() | {"finished_wal": LATER}, pages)
    wal_archive.wal_sweep(now=NOW)
    assert pages == []
    result = wal_archive.wal_sweep(now=NOW + 900)
    _assert_page(pages, planted.stat().st_mtime)
    assert f"no segment archived for {int(age // 60)} minutes" in result
    assert FOLDER in result and STATS not in result and result in caplog.text


@pytest.mark.parametrize("kind", ["missing", "empty", "partial"])
def test_emptied_statistics_and_no_finished_segment_say_nothing_archived(tmp_path, kind):
    folder = tmp_path / "wal"
    if kind == "empty":
        folder.mkdir()
    elif kind == "partial":
        _plant(folder, NOW - 30.0, name=SEGMENT + ".part")
        _plant(folder, NOW - 30.0, name=f"{SEGMENT}.00000028.backup")
    got = wal_archive.archive_problem(_emptied(), now=NOW, archive_dir=folder)
    assert got is not None and "nothing has been archived" in got
    assert STATS in got and FOLDER not in got
    if kind == "missing":
        assert "the archive folder is missing" in got
    else:
        assert "the archive folder has no finished segment" in got


def test_the_sweep_pages_nothing_archived_when_the_folder_is_empty(tmp_path, monkeypatch, caplog):
    folder = tmp_path / "wal"
    folder.mkdir()
    pages: list[dict] = []
    _sweep(monkeypatch, _record(tmp_path, folder), _emptied() | {"finished_wal": LATER}, pages)
    assert wal_archive.wal_sweep(now=NOW) and not pages  # a new server: its first copy is still to come
    result = wal_archive.wal_sweep(now=NOW + 900)
    _assert_page(pages, None, "No archived copy was found.")
    assert "nothing has been archived" in result and "the archive folder has no finished segment" in result
    assert STATS in result and FOLDER not in result and result in caplog.text
    for read in ("listdir", "scandir"):  # it can't be read: that is said, and the check goes on
        monkeypatch.setattr(os, read, Mock(side_effect=PermissionError))
    assert wal_archive.wal_sweep(now=NOW + 1800) and "Kazma cannot read the archive folder. The" in pages[-1]["detail"]


def test_a_failing_archiver_pages_while_a_segment_is_fresh(tmp_path):
    folder = tmp_path / "wal"
    _plant(folder, NOW - 30.0)
    got = wal_archive.archive_problem(_failing(), now=NOW, archive_dir=folder)
    assert got is not None
    assert "the last copy failed (segment 0000000100000000000000FF)" in got
    assert STATS in got and FOLDER not in got


def test_the_sweep_pages_a_failing_archiver_while_a_segment_is_fresh(tmp_path, monkeypatch, caplog):
    folder = tmp_path / "wal"
    _plant(folder, NOW - 30.0)
    pages: list[dict] = []
    _sweep(monkeypatch, _record(tmp_path, folder), _failing(), pages)
    result = wal_archive.wal_sweep(now=NOW)
    _assert_page(pages, _failing()["last_archived_at"], "The last copy failed.")
    assert "the last copy failed" in result and STATS in result and FOLDER not in result and result in caplog.text


def test_mode_off_pages_at_the_first_sweep(tmp_path, monkeypatch):
    _sweep(monkeypatch, _record(tmp_path, tmp_path / "wal"), {"mode": "off"}, pages := [])
    assert "archive_mode is off" in wal_archive.wal_sweep(now=NOW)
    _assert_page(pages, None, "Database archiving is off.")


# -- siblings of the same judge -----------------------------------------------------------------------


def test_a_reset_count_uses_a_fresh_segment_left_beside_an_old_timestamp(tmp_path):
    folder = tmp_path / "wal"
    _plant(folder, NOW - 45.0)
    status = _emptied()
    status["last_archived_at"] = NOW - 3600.0
    got_fresh = wal_archive.archive_problem(status, now=NOW, archive_dir=folder)
    assert got_fresh is None
    planted = _plant(folder, _stale_at(), name="000000010000000000000001")
    os.utime(folder / SEGMENT, (_stale_at(), _stale_at()))
    age = NOW - max((folder / SEGMENT).stat().st_mtime, planted.stat().st_mtime)
    got = wal_archive.archive_problem(status, now=NOW, archive_dir=folder)
    assert got is not None and f"no segment archived for {int(age // 60)} minutes" in got
    assert FOLDER in got


def test_trusted_statistics_stay_the_source_when_the_folder_looks_fresh(tmp_path):
    folder = tmp_path / "wal"
    _plant(folder, NOW - 30.0)
    for count, reset in ((0, None), (4, None), (4, NOW - 86_400.0)):
        status = {
            "mode": "on",
            "archived_count": count,
            "last_archived_at": NOW - 20 * 60,
            "stats_reset_at": reset,
            "last_failed_at": None,
        }
        got = wal_archive.archive_problem(status, now=NOW, archive_dir=folder)
        assert got is not None and "no segment archived for 20 minutes" in got, (count, reset, got)
        assert STATS in got and FOLDER not in got


def test_archive_mode_off_pages_from_the_statistics_while_a_segment_is_fresh(tmp_path):
    folder = tmp_path / "wal"
    _plant(folder, NOW - 30.0)
    got = wal_archive.archive_problem({"mode": "off"}, now=NOW, archive_dir=folder)
    assert got is not None and "archive_mode is off" in got and STATS in got


def test_a_partial_copy_does_not_hide_a_stale_finished_segment(tmp_path):
    folder = tmp_path / "wal"
    planted = _plant(folder, _stale_at(), name="000000010000000000000001")
    _plant(folder, NOW - 10.0, name="000000010000000000000002.part")
    age = NOW - planted.stat().st_mtime
    got = wal_archive.archive_problem(_emptied(), now=NOW, archive_dir=folder)
    assert got is not None and f"no segment archived for {int(age // 60)} minutes" in got
    assert FOLDER in got


def test_the_witness_is_the_newest_modification_not_the_highest_name(tmp_path):
    folder = tmp_path / "wal"
    _plant(folder, _stale_at(), name="0000000100000000000000AB")
    _plant(folder, NOW - 40.0, name="000000010000000000000001")
    assert wal_archive.archive_problem(_emptied(), now=NOW, archive_dir=folder) is None


def test_an_unreadable_folder_keeps_nothing_archived(tmp_path, monkeypatch):
    folder = tmp_path / "wal"
    folder.mkdir()
    real = Path.iterdir

    def boom(self):
        if self == folder:
            raise OSError("denied")
        return real(self)

    monkeypatch.setattr(Path, "iterdir", boom)
    got = wal_archive.archive_problem(_emptied(), now=NOW, archive_dir=folder)
    assert got is not None
    assert "nothing has been archived" in got and "the archive folder could not be read" in got
    assert STATS in got


def test_a_relative_path_is_not_the_working_directory(tmp_path, monkeypatch):
    from kazma_core import data_folder as data_folder_mod

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(data_folder_mod, "chosen", lambda path=None: None)
    live = tmp_path / "wal_archive"
    _plant(live, NOW - 30.0)
    assert wal_archive.archive_dir_for({"wal_archive_dir": "wal_archive", "major": PG_MAJOR}) is None
    got = wal_archive.archive_problem(_emptied(), now=NOW, archive_dir=Path("wal_archive"))
    assert got is not None and "nothing has been archived" in got
    assert "no archive folder is recorded" in got
    pages: list[dict] = []
    _sweep(monkeypatch, _record(tmp_path, "wal_archive"), _emptied(), pages)
    assert wal_archive.wal_sweep(now=NOW) == "not set up"
    assert pages == []


def test_the_data_folder_wins_over_a_different_record_path(tmp_path, monkeypatch):
    data = tmp_path / "Kazma"
    live = Layout(data).wal_archive(PG_MAJOR)
    _plant(live, NOW - 50.0)
    other = tmp_path / "record-wal"
    _plant(other, _stale_at(), name="000000010000000000000001")
    pages: list[dict] = []
    seen: dict = {}
    _sweep(monkeypatch, _record(tmp_path, other), _emptied(), pages, data_folder=data, seen=seen)
    assert wal_archive.wal_sweep(now=NOW) == "current"
    assert pages == []
    assert seen["pruned"] == live
    assert seen["pushed"] == live


# -- off the event loop -------------------------------------------------------------------------------


def _spy_on(monkeypatch, folder: Path) -> list[int]:
    listed: list[int] = []
    real = Path.iterdir
    target = folder.resolve()

    def spy(self):
        if self.resolve() == target:
            listed.append(threading.get_ident())
        return real(self)

    monkeypatch.setattr(Path, "iterdir", spy)
    return listed


def test_a_running_loop_does_not_list_the_archive(tmp_path, monkeypatch):
    folder = tmp_path / "wal"
    _plant(folder, NOW - 30.0)
    listed = _spy_on(monkeypatch, folder)

    async def call():
        return wal_archive.archive_problem(_emptied(), now=NOW, archive_dir=folder)

    with pytest.raises(RuntimeError, match="asyncio.to_thread"):
        asyncio.run(call())
    assert listed == []


def test_the_folder_is_read_on_a_worker_thread(tmp_path, monkeypatch):
    folder = tmp_path / "wal"
    _plant(folder, NOW - 30.0)
    listed = _spy_on(monkeypatch, folder)

    async def call():
        caller = threading.get_ident()
        result = await asyncio.to_thread(
            wal_archive.archive_problem, _emptied(), NOW, archive_dir=folder)
        return caller, result

    caller, result = asyncio.run(call())
    assert result is None
    assert listed and listed[0] != caller


# -- one judge, named from the real source -----------------------------------------------------------


def _product_py() -> list[Path]:
    listed = subprocess.run(
        ["git", "ls-files", "kazma-*/*.py", "scripts/*.py"],
        cwd=REPO, check=True, capture_output=True, text=True,
    ).stdout.split()
    return [
        REPO / rel for rel in listed
        if "/tests/" not in rel and not rel.endswith(("_soak.py", "x_shadow.py")) and (REPO / rel).is_file()
    ]


def _call_name(node: ast.AST) -> str | None:
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _keywords(node: ast.Call) -> set[str]:
    return {kw.arg for kw in node.keywords if kw.arg}


def _calls_named(text: str, name: str) -> list[ast.Call]:
    return [node for node in ast.walk(ast.parse(text)) if _call_name(node) == name]


def _enclosing(tree: ast.AST, lineno: int) -> tuple[str, str] | None:
    best: tuple[str, str] | None = None
    best_span: int | None = None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            end = node.end_lineno or node.lineno
            if node.lineno <= lineno <= end:
                span = end - node.lineno
                if best_span is None or span < best_span:
                    kind = "async" if isinstance(node, ast.AsyncFunctionDef) else "sync"
                    best = (node.name, kind)
                    best_span = span
    return best


def _async_direct_calls(text: str, names: frozenset[str]) -> list[str]:
    tree = ast.parse(text)
    found = []
    for node in ast.walk(tree):
        called = _call_name(node)
        if called in names:
            owner = _enclosing(tree, node.lineno)
            if owner is not None and owner[1] == "async":
                found.append(f"{owner[0]}:{node.lineno}:{called}")
    return found


def _decision_homes(text: str) -> set[str]:
    tree = ast.parse(text)
    homes: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and any(
            needle in node.value for needle in _DECISIONS
        ):
            owner = _enclosing(tree, node.lineno)
            homes.add(owner[0] if owner else "<module>")
    return homes


def test_status_reads_the_last_finished_segment_on_the_archive_connection(monkeypatch):
    import sys
    from contextlib import nullcontext
    from types import SimpleNamespace

    def execute(sql):
        mode = sql == "SHOW archive_mode"
        assert mode or ("pg_stat_archiver" in sql and "pg_current_wal_insert_lsn()" in sql)
        row = ("on",) if mode else (1, SEGMENT, NOW - 300, 0, None, None, NOW - 900, LATER)
        return SimpleNamespace(fetchone=lambda: row)

    connect = Mock(return_value=nullcontext(SimpleNamespace(execute=execute)))
    monkeypatch.setitem(sys.modules, "psycopg", SimpleNamespace(connect=connect))
    status = wal_archive.archiver_status("unused")
    assert (status["finished_wal"], status["stats_reset_at"], status["last_archived_at"]) == (LATER, NOW - 900, NOW - 300)


def test_the_archiver_query_reads_the_reset_time():
    text = (REPO / "kazma-core/kazma_core/backup/wal_archive.py").read_text(encoding="utf-8")
    tree = ast.parse(text)
    fn = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "archiver_status")
    sql = " ".join(
        node.value for node in ast.walk(fn) if isinstance(node, ast.Constant) and isinstance(node.value, str)
    )
    assert "pg_stat_archiver" in sql and "stats_reset" in sql
    assert "pg_current_wal_insert_lsn()" in sql


def test_every_judge_call_passes_the_archive_folder():
    files = _product_py()
    assert len(files) > 500, "the product was not found"
    callers: dict[str, int] = {}
    for path in files:
        calls = _calls_named(path.read_text(encoding="utf-8"), "archive_problem")
        if not calls:
            continue
        rel = path.relative_to(REPO).as_posix()
        assert all("archive_dir" in _keywords(call) for call in calls), rel
        callers[rel] = len(calls)
    assert callers == {
        "kazma-cli/kazma_cli/doctor.py": 1,
        "kazma-core/kazma_core/backup/wal_archive.py": 1,
    }


def test_control_a_call_that_omits_the_folder_is_caught():
    planted = "def f(status):\n    return archive_problem(status)\n"
    calls = _calls_named(planted, "archive_problem")
    assert calls and "archive_dir" not in _keywords(calls[0])
    passed = "def f(status, folder):\n    return archive_problem(status, archive_dir=folder)\n"
    assert "archive_dir" in _keywords(_calls_named(passed, "archive_problem")[0])


def test_async_code_does_not_call_the_folder_read():
    found = [
        f"{path.relative_to(REPO).as_posix()} {hit}"
        for path in _product_py()
        for hit in _async_direct_calls(path.read_text(encoding="utf-8"), _FOLDER_READS)
    ]
    assert found == []


def test_control_an_async_call_is_caught_and_to_thread_is_not():
    planted = "async def f(status):\n    return archive_problem(status)\n"
    assert _async_direct_calls(planted, _FOLDER_READS) == ["f:2:archive_problem"]
    allowed = (
        "async def f(status, folder):\n"
        "    return await asyncio.to_thread(archive_problem, status, archive_dir=folder)\n"
    )
    assert _async_direct_calls(allowed, _FOLDER_READS) == []


def test_one_function_judges_the_archive_and_the_drill_does_not():
    files = _product_py()
    homes = {
        path.relative_to(REPO).as_posix(): _decision_homes(path.read_text(encoding="utf-8"))
        for path in files
    }
    homes = {rel: found for rel, found in homes.items() if found}
    assert homes == {"kazma-core/kazma_core/backup/wal_archive.py": {"archive_problem"}}
    readers = sorted(
        path.relative_to(REPO).as_posix()
        for path in files
        if "pg_stat_archiver" in path.read_text(encoding="utf-8")
    )
    assert readers == [
        "kazma-core/kazma_core/backup/wal_archive.py",
        "scripts/postgres_upgrade_drill.py",
    ]


def test_control_a_second_judge_is_caught():
    planted = 'def other():\n    return "nothing has been archived yet"\n'
    assert _decision_homes(planted) == {"other"}
    real = 'def archive_problem():\n    return "nothing has been archived yet"\n'
    assert _decision_homes(real) == {"archive_problem"}
