"""Memory's search index is rebuilt when a copy of memory shows it damaged, and only when it alone is."""

from __future__ import annotations

import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from kazma_core import paths
from kazma_core.documents import backup as documents
from kazma_core.memory import backup, fts_health, quality_watch, task_queue as tq, worker_bootstrap
from tests.test_memory_queue_retries import mem  # noqa: F401
from tests.test_native_backup_parts import _queue

FACTS, FOUND = 300, "SELECT COUNT(*) FROM beliefs_fts WHERE beliefs_fts MATCH 'thing'"
NEW = ("INSERT INTO beliefs (id, tenant_id, subject, predicate, predicate_type, object, confidence,"
       " structural_importance, valid_from, ingested_at) VALUES (?, 'default', ?, 'likes', 'set', ?, 0.9, 1, 1, 1)")


@pytest.fixture()
def nights(mem):  # noqa: F811
    """A made-up memory, its six-hourly job on a clock that moves, and what the person was told."""
    mem.db.executemany(NEW, [(f"b{i}", f"person{i}", f"thing {i} شيء") for i in range(FACTS)])
    mem.db.commit()
    clock, told = SimpleNamespace(time=lambda: clock.now, monotonic=time.monotonic, now=1_797_962_400.0), []
    for module, name, value in ((backup, "time", clock), (quality_watch, "time", clock),
                                (documents, "perform_document_backup", lambda **_: {"ok": True}),
                                (quality_watch.ops_alerts, "alert", lambda key, title, words="", **_: told.append((key, words)))):
        mem.mp.setattr(module, name, value)
    attempt = _queue(mem)

    def run(times=1):
        for _ in range(times):
            clock.now += 6 * 3600
            assert tq.enqueue_task("native_backup", {})
            status = attempt()["status"]
            mem.ops.executescript("DELETE FROM memory_task_queue")
            for path in _copies(int(clock.now)):
                os.utime(path, (clock.now, clock.now))
        return status

    live = Path(paths.primary_memory_db())
    return SimpleNamespace(mp=mem.mp, run=run, told=told, keys=lambda: [key for key, _ in told], clock=clock, live=live)


def _copies(stamp="*") -> list[Path]:
    return sorted(paths.backups_dir().glob(f"memory_state_{stamp}.db"), reverse=True)


def _count(path, sql="SELECT COUNT(*) FROM beliefs WHERE predicate = 'likes'"):
    with closing(sqlite3.connect(path)) as conn:
        try:
            return conn.execute(sql).fetchone()[0]
        except sqlite3.DatabaseError as exc:
            if sql != FOUND or "malformed" not in str(exc):
                raise
            return 0  # older versions of SQLite say that the index is damaged, newer ones find nothing


def _damage(path, what: str, part: str = "docsize") -> None:
    with closing(sqlite3.connect(path)) as conn:
        pages = dict(conn.execute("SELECT name, rootpage FROM sqlite_master"))
        if what in ("index", "shared"):  # its own data, inside whole pages
            conn.execute("UPDATE beliefs_fts_data SET block = zeroblob(length(block)) WHERE id > 10")
        if what == "shared":  # and a table of the index begins at the facts' own page
            conn.execute("PRAGMA writable_schema = ON")
            conn.execute("UPDATE sqlite_master SET rootpage = ? WHERE name = ?", (pages["beliefs"], f"beliefs_fts_{part}"))
        if what == "version":
            conn.execute("UPDATE beliefs_fts_config SET v = 99 WHERE k = 'version'")
        conn.commit()
        assert conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
    if page := {"facts": pages["beliefs"], "index page": pages["beliefs_fts_data"], "header": 1}.get(what):
        with open(path, "r+b") as file:
            file.seek((page - 1) * 4096)
            file.write(b"\xff" * 4096)


def test_a_damaged_index_is_rebuilt_and_the_next_copy_is_whole(nights):
    _damage(nights.live, "index")
    assert _count(nights.live, FOUND) == 0
    with nights.mp.context() as patch:
        patch.setattr(fts_health, "fts_drift_check", lambda conn: None)
        nights.run()
    assert worker_bootstrap._handle_macro_sleep_sync({}) is True  # the six-hourly pass knows of it
    assert _count(nights.live, FOUND) == FACTS and nights.run() == "completed"
    _damage(nights.live, "index")
    nights.run()
    assert _count(nights.live, FOUND) == FACTS and nights.run() == "completed"
    assert _count(_copies()[0], FOUND) == FACTS


@pytest.mark.parametrize("what", ["index page", "version"])
def test_an_index_that_can_not_be_rebuilt_is_tried_again(nights, what):
    _damage(nights.live, what)
    nights.run()
    assert fts_health._damaged == {"beliefs_fts"} and _count(nights.live) == FACTS


@pytest.mark.parametrize("part", ["docsize", "data", "idx"])
def test_an_index_that_shares_a_page_with_the_facts_is_left_alone(nights, part):
    """Its rebuild would empty them, also when the index alone was damaged at the look before."""
    nights.mp.setattr(fts_health, "_damaged", {"beliefs_fts"})
    _damage(nights.live, "shared", part)
    before = nights.live.read_bytes()
    nights.run()
    assert worker_bootstrap._handle_macro_sleep_sync({}) is True and fts_health._damaged == set()
    assert nights.live.read_bytes() == before and _count(nights.live, "SELECT COUNT(object) FROM beliefs NOT INDEXED") == FACTS


class _Busy(sqlite3.Connection):
    """Another program writes right before the rebuild has the lock, or the rebuild loses something."""

    before, inside = None, ""

    def execute(self, sql, *args):
        rebuild = "beliefs_fts(beliefs_fts) VALUES('rebuild')" in sql
        if self.before and (rebuild or sql.startswith("BEGIN")):
            first, self.before = self.before, None
            first()
        done = super().execute(sql, *args)
        if self.inside and rebuild:
            super().execute(self.inside)
        return done


@pytest.mark.parametrize("busy", ["another writes", "DELETE FROM beliefs_fts_docsize WHERE id < 9", "DELETE FROM beliefs"])
def test_a_rebuild_stands_when_it_holds_every_fact_there_is(nights, busy):
    def write():
        with closing(sqlite3.connect(nights.live)) as other:
            other.execute(NEW, ("late", "someone", "thing that came meanwhile"))
            other.commit()

    whole = busy == "another writes"
    _damage(nights.live, "index")
    nights.mp.setattr(fts_health, "_damaged", {"beliefs_fts"})
    with closing(sqlite3.connect(nights.live, factory=_Busy)) as conn:
        conn.before, conn.inside = (write, "") if whole else (None, busy)
        assert fts_health.fts_drift_check(conn)["healed"] == ["beliefs"] * whole and not conn.in_transaction
    assert _count(nights.live) == FACTS + whole and _count(nights.live, FOUND) == (FACTS + 1) * whole
    assert _count(nights.live, "SELECT COUNT(*) FROM beliefs_fts_docsize") == FACTS + whole
    assert fts_health._damaged == (set() if whole else {"beliefs_fts"})


def test_what_sqlite_can_not_tell_is_no_damage():
    def look(answer, *tables):
        said = {"PRAGMA table_list": tables}.get
        return fts_health.condition(SimpleNamespace(execute=lambda sql: said(sql, [(answer,)] if "check" in sql else [])))

    with pytest.raises(sqlite3.OperationalError):
        look("Tree 5 page 9: unable to get the page. error code=266")
    with pytest.raises(sqlite3.NotSupportedError):  # before SQLite 3.37
        look("malformed inverted index")
    assert look("unable to validate the inverted index", ("main", "beliefs_fts", "virtual")) == fts_health.WHOLE
