"""What memory's copies say about damage. A search index can be rebuilt; damaged memories need a whole copy."""

from __future__ import annotations

import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from kazma_core import paths
from kazma_core.db import sqlite_session
from kazma_core.documents import backup as documents
from kazma_core.memory import backup, forget, fts_health, quality_watch, task_queue as tq, worker_bootstrap
from kazma_ui import i18n
from tests.test_memory_backups_page import _client
from tests.test_memory_queue_retries import mem  # noqa: F401
from tests.test_native_backup_parts import _queue

FACTS, FOUND = 300, "SELECT COUNT(*) FROM beliefs_fts WHERE beliefs_fts MATCH 'thing'"


@pytest.fixture()
def nights(mem):  # noqa: F811
    """A made-up memory, its six-hourly job on a clock that moves, and what the person was told."""
    mem.db.executemany(
        "INSERT INTO beliefs (id, tenant_id, subject, predicate, predicate_type, object, confidence,"
        " structural_importance, valid_from, ingested_at) VALUES (?, 'default', ?, 'likes', 'set', ?, 0.9, 1, 1, 1)",
        [(f"b{i}", f"person{i}", f"thing {i} شيء") for i in range(FACTS)])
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
        return conn.execute(sql).fetchone()[0]


def _restore(copy: Path):
    return _client().post("/api/system/memory/restore", json={"backup_name": copy.name})


def _damage(path, what: str) -> None:
    with closing(sqlite3.connect(path)) as conn:
        pages = dict(conn.execute("SELECT name, rootpage FROM sqlite_master"))
        if what in ("index", "shared"):  # its own data, inside whole pages
            conn.execute("UPDATE beliefs_fts_data SET block = zeroblob(length(block)) WHERE id > 10")
        if what == "shared":  # and a table of the index begins at the facts' own page
            conn.execute("PRAGMA writable_schema = ON")
            conn.execute("UPDATE sqlite_master SET rootpage = ? WHERE name = 'beliefs_fts_docsize'", (pages["beliefs"],))
        conn.commit()
        assert conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
    if page := {"facts": pages["beliefs"], "index page": pages["beliefs_fts_data"], "header": 1}.get(what):
        with open(path, "r+b") as file:
            file.seek((page - 1) * 4096)
            file.write(b"\xff" * 4096)


def test_a_damaged_index_is_rebuilt_and_its_copies_are_good_ones(nights):
    _damage(nights.live, "index")
    assert _count(nights.live, FOUND) == 0  # search finds nothing, and no error says so
    with nights.mp.context() as patch:
        patch.setattr(fts_health, "fts_drift_check", lambda conn: None)
        assert nights.run(2) == "completed" and nights.keys() == ["memory.index_damaged"]
    assert worker_bootstrap._handle_macro_sleep_sync({}) is True  # the six-hourly repair knows of it
    assert _count(nights.live, FOUND) == FACTS and nights.run() == "completed"
    _damage(nights.live, "index")
    assert nights.run() == "completed" and _count(nights.live, FOUND) == FACTS == min(map(_count, _copies()))
    assert nights.keys()[1:] == ["memory.index_rebuilt"] * 2
    assert "has rebuilt it" in nights.told[-1][1] and "أعادت كاظمه بناءه" in nights.told[-1][1]
    forget.forget_fact("b3", tenant_id="default")  # since then: written into the copy, damaged index and all
    assert _restore(_copies()[0]).json()["forgets_applied"] == 1 and _count(nights.live) == FACTS - 1


def test_an_index_that_can_not_be_rebuilt_is_said_once(nights):
    _damage(nights.live, "index page")
    assert nights.run(12) == "completed" and nights.keys() == ["memory.index_damaged"]
    assert len(_copies()) == 10 and _restore(_copies()[0]).status_code == 200 and _count(nights.live) == FACTS


def test_twelve_nights_with_damaged_memories(nights):
    nights.run(3)
    good = _copies()
    _damage(nights.live, "facts")
    for _ in range(12):
        assert nights.run(4) == "incomplete" and _copies() == good
    assert nights.keys() == ["memory.file_damaged"] * 12
    words, names = nights.told[0][1], ("page.health_title", "page.backups_title", "page.backups_show", "console.restore")
    assert all(i18n.t(f"memory.{name}", lang) in words for name in names for lang in ("en", "ar"))
    assert time.strftime("%Y-%m-%d", time.gmtime(good[0].stat().st_mtime)) in words
    nights.clock.now += 60
    assert _client().post("/api/system/memory/backup").json()["message"] in words
    assert _client().get("/api/system/memory/backups").json()["backups"][0]["name"] == good[0].name
    assert _restore(good[0]).status_code == 200 and _count(nights.live) == FACTS
    assert nights.run() == "completed" and nights.keys()[-1] == "memory.file_whole"


@pytest.mark.parametrize("what", ["shared", "header"])
def test_a_file_damaged_otherwise_is_left_alone(nights, what):
    nights.run()
    _damage(nights.live, what)  # a rebuild of an index that shares a page with the facts would empty them
    before = nights.live.read_bytes()
    assert nights.run() == "incomplete" and nights.keys() == ["memory.file_damaged"]
    assert nights.live.read_bytes() == before and len(_copies()) == 1


def test_without_a_whole_copy_the_older_ones_stay_marked(nights):
    nights.run()
    for path in (_copies()[0], nights.live):
        _damage(path, "facts")
    assert nights.run() == "incomplete" and "no copy here is whole" in nights.told[0][1]
    assert [copy["damaged"] for copy in _client().get("/api/system/memory/backups").json()["backups"]] == [True]


@pytest.mark.parametrize("held", ["", "copy", "live"])
def test_a_copy_damaged_alone_goes_unless_something_can_not_be_read(nights, held):
    copy, look = backup._backup_one, sqlite_session.connect_read_only

    def open_(path, **kw):
        if held and (Path(path) == nights.live) == (held == "live"):
            raise sqlite3.OperationalError("unable to open database file")
        return look(path, **kw)

    nights.mp.setattr(backup, "_backup_one", lambda *at: copy(*at) and not (at[0] == nights.live and _damage(at[1], "facts")))
    nights.mp.setattr(sqlite_session, "connect_read_only", open_)
    assert nights.run() == "pending" and nights.told == [] and len(_copies()) == bool(held)


def test_what_sqlite_can_not_tell_is_no_damage():
    def look(said, *tables):
        return backup._condition(SimpleNamespace(execute=lambda sql: tables if "table_list" in sql else [(said,)]))

    pytest.raises(sqlite3.OperationalError, look, "Tree 5 page 9: unable to get the page. error code=266")
    pytest.raises(sqlite3.NotSupportedError, look, "malformed inverted index")  # before SQLite 3.37
    assert look("unable to validate the inverted index", ("main", "beliefs_fts", "virtual")) == backup.WHOLE


def test_a_healthy_run_looks_once_and_again_when_it_cleans_up(nights):
    asked, look = [], fts_health.complaints
    nights.mp.setattr(fts_health, "complaints", lambda conn, what: asked.append(what) or look(conn, what))
    assert nights.run(11) == "completed" and nights.told == [] and len(_copies()) == 10
    assert asked == ["(1)"] * 12
