"""Restore checks the private copy after forgets and copies only that snapshot."""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from kazma_core.db import sqlite_snapshot
from kazma_core.memory import backup, fts_health
from kazma_core.security import file_access
from kazma_ui import i18n
from tests.test_memory_backups_page import mem  # noqa: F401
from tests.test_memory_index_rebuild import _damage
from tests.test_restore_over_a_broken_file import CAN, _break, live  # noqa: F401


def _facts(path):
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute("SELECT * FROM beliefs NOT INDEXED ORDER BY id").fetchall()


def test_one_destroyed_page_at_a_time(live, monkeypatch):
    monkeypatch.setattr(file_access, "restrict_to_owner", lambda path: True)
    before, copy, expected = live.path.read_bytes(), live.copy.read_bytes(), _facts(live.copy)
    assert _facts(live.path) != expected
    with closing(sqlite3.connect(live.copy)) as conn:
        size = conn.execute("PRAGMA page_size").fetchone()[0]
    pages = range(size, len(copy), size * 3)
    assert len(pages) >= 24
    refused = 0
    for at in pages:
        for path in (live.path, live.copy):
            for suffix in ("-wal", "-shm"):
                Path(f"{path}{suffix}").unlink(missing_ok=True)
        live.path.write_bytes(before)
        live.copy.write_bytes(copy[:at] + b"\xff" * size + copy[at + size:])
        answer = live.restore()
        if live.path.read_bytes() == before:
            assert not answer.is_success
            refused += answer.status_code == 409
        else:
            with closing(sqlite3.connect(live.path)) as conn:
                assert fts_health.condition(conn) in (fts_health.WHOLE, fts_health.INDEX), at // size + 1
            assert answer.is_success and _facts(live.path) == expected
        assert not live.kept.exists()
    assert refused


@pytest.mark.parametrize(("lang", "choose", "part"), [
    ("en", "Choose another copy", "part of this copy is damaged"),
    ("ar", "اختر نسخة أخرى", "جزء من هذه النسخة تالف"),
])
def test_the_page_explains_refusal_and_partial_recovery(live, monkeypatch, lang, choose, part):
    monkeypatch.setattr(i18n, "current_language", lambda: lang)
    with closing(sqlite3.connect(live.copy)) as conn, conn:
        conn.execute("CREATE TABLE saved_facts AS SELECT * FROM beliefs")
        page = conn.execute("SELECT rootpage FROM sqlite_master WHERE name = 'saved_facts'").fetchone()[0]
    with live.copy.open("r+b") as file:
        file.seek((page - 1) * 4096)
        file.write(b"\xff" * 4096)
    before = live.path.read_bytes()
    answer = live.restore()
    assert live.path.read_bytes() == before and not live.kept.exists()
    assert answer.status_code == 409 and answer.json()["detail"] == i18n.t("memory.page.restore_damaged", lang)
    assert answer.json()["code"] == "damaged_memory_backup" and choose in answer.json()["detail"]
    broken = _break(live.path, "page 1")
    answer = live.restore()
    assert answer.status_code == 200 and live.kept.read_bytes() == broken
    assert part in answer.json()["note"].lower() and live.kept.name in answer.json()["note"]
    with closing(sqlite3.connect(live.path)) as conn:
        assert conn.execute("SELECT word FROM mark").fetchone() == ("copied",)
        assert fts_health.condition(conn) == fts_health.DAMAGED


def test_an_index_alone_passes_the_private_check(live, monkeypatch):
    expected, checked = _facts(live.copy), []
    _damage(live.copy, "index page")

    def check(conn):
        checked.append((Path(conn.execute("PRAGMA database_list").fetchone()[2]), fts_health.condition(conn)))
        return checked[-1][1]

    monkeypatch.setattr(backup, "condition", check)
    assert live.restore().status_code == 200 and _facts(live.path) == expected
    assert (backup._private_folder() / "memory_state.db", fts_health.INDEX) in checked


@pytest.mark.parametrize("change", ["empty", "exchange", "before reset"])
def test_the_private_copy_must_still_be_the_checked_one(live, monkeypatch, change):
    before, real, changed = live.path.read_bytes(), sqlite_snapshot.snapshot_copy, []
    if change == "before reset":
        before = _break(live.path)
    other = live.copy.with_name("other.db")
    real(live.copy, other)
    with closing(sqlite3.connect(other)) as conn, conn:
        conn.execute("UPDATE mark SET word = 'other!'")

    def replace(src, dest, **how):
        if dest == live.path and (change != "before reset" or how.get("broken")):
            stage = backup._private_folder() / "memory_state.db"
            stage.write_bytes(b"" if change == "empty" else other.read_bytes())
            changed.append(stage.stat().st_size)
        return real(src, dest, **how)

    monkeypatch.setattr(sqlite_snapshot, "snapshot_copy", replace)
    answer = live.restore()
    assert bool(changed) == (change != "before reset" or CAN)
    assert answer.status_code == 409 and live.path.read_bytes() == before
    if change == "before reset":
        assert live.kept.read_bytes() == before


def test_a_private_copy_that_is_gone_is_a_changed_one(tmp_path):
    made, dest = tmp_path / "made.db", tmp_path / "new.db"
    with closing(sqlite3.connect(made)) as conn:
        conn.execute("CREATE TABLE t (x)")
        conn.execute("BEGIN IMMEDIATE")
        source = sqlite_snapshot.PinnedSource(made, conn)
        source.path = tmp_path / "gone.db"
        with pytest.raises(sqlite_snapshot.SnapshotChanged):
            source.verify()
        source.path, real, steps = made, source.verify, []

        def changed_on_the_way():
            steps.append(real())
            if len(steps) == 2:
                raise sqlite_snapshot.SnapshotChanged

        source.verify = changed_on_the_way
        with pytest.raises(sqlite_snapshot.SnapshotChanged):
            sqlite_snapshot.snapshot_copy(source, dest)
    assert len(steps) == 2 and not dest.exists()


def test_a_copy_emptied_while_opening_the_destination_is_refused(live, monkeypatch):
    before, connect, emptied = live.path.read_bytes(), sqlite3.connect, []

    def opening(path, *args, **kwargs):
        conn = connect(path, *args, **kwargs)
        if str(path) == str(live.path) and not emptied:
            emptied.append((backup._private_folder() / "memory_state.db").write_bytes(b""))
        return conn

    monkeypatch.setattr(sqlite3, "connect", opening)
    assert live.restore().status_code == 409 and emptied == [0] and live.path.read_bytes() == before


@pytest.mark.parametrize("when", ["failed copy", "retention"])
def test_the_log_and_shared_memory_go_with_a_damaged_copy(live, when):
    _damage(live.copy, "facts")
    assert not backup._restorable(live.copy) and backup.known_damaged(live.copy.name)
    sides = [Path(f"{live.copy}{end}") for end in ("-wal", "-shm")]
    for path in sides:
        path.touch()
    if when == "failed copy":
        backup._after_a_bad_copy(live.copy, backup._BackupResult())
    else:
        newer = live.copy.with_name("memory_state_9999999999.db")
        sqlite_snapshot.snapshot_copy(live.path, newer)
        backup.prune_old_backups(retention=1)
        assert newer.exists()
    assert not any(path.exists() for path in [live.copy, *sides])


def test_retention_uses_the_time_in_the_name(live):
    older = live.copy.with_name("memory_state_9.db")
    newer = live.copy.with_name("memory_state_10.db")
    for path, stamp in ((older, 300), (newer, 200)):
        sqlite_snapshot.snapshot_copy(live.path, path)
        os.utime(path, (stamp, stamp))
    os.utime(live.copy, (100, 100))
    backup.prune_old_backups(retention=2)
    assert backup._copies() == [live.copy, newer]
