"""What memory's copies say about damage. A search index can be rebuilt; damaged memories need a whole copy."""

from __future__ import annotations

import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest

from kazma_core import paths
from kazma_core.db import sqlite_session
from kazma_core.memory import backup, forget, fts_health, worker_bootstrap
from kazma_ui import i18n
from tests.test_memory_backups_page import _client
from tests.test_memory_index_rebuild import FACTS, FOUND, NEW, _copies, _count, _damage, nights  # noqa: F401
from tests.test_memory_queue_retries import mem  # noqa: F401

WAY = ("page.health_title", "page.backups_title", "page.backups_show", "console.restore")


def _restore(copy: Path):
    return _client().post("/api/system/memory/restore", json={"backup_name": copy.name})


def _names_the_way(words: str, copy: Path) -> bool:
    """Whether *words* say, in both languages, the day of *copy* and where its Restore button is."""
    day = time.strftime("%Y-%m-%d", time.gmtime(copy.stat().st_mtime))
    return words.count(day) == 2 and all(i18n.t(f"memory.{name}", lang) in words for name in WAY for lang in ("en", "ar"))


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


@pytest.mark.parametrize("what", ["index page", "version"])
def test_an_index_that_can_not_be_rebuilt_is_said_once(nights, what):
    _damage(nights.live, what)
    assert nights.run(12) == "completed" and nights.keys() == ["memory.index_damaged"]
    assert "No copy here has a whole index" in nights.told[0][1] and "فهرسها سليم" in nights.told[0][1]
    assert len(_copies()) == 10 and _restore(_copies()[0]).status_code == 200 and _count(nights.live) == FACTS


def test_the_last_copy_with_a_whole_index_stays_and_cures_it(nights):
    def save():
        with closing(sqlite3.connect(nights.live)) as conn:
            conn.execute(NEW, ("new", "someone", "one more thing"))
            conn.commit()

    nights.run(3)
    whole, look, opened = _copies()[0], sqlite_session.connect_read_only, []
    _damage(nights.live, "index page")
    with pytest.raises(sqlite3.DatabaseError):
        save()
    assert nights.run(20) == "completed" and nights.keys() == ["memory.index_damaged"]
    words = nights.told[0][1]
    assert _names_the_way(words, whole) and "new memories may not be saved" in words and "لا تُحفظ الذكريات الجديدة" in words

    def held(path, **kw):
        opened.append(Path(path))
        if opened[-1] == whole:
            raise sqlite3.OperationalError("unable to open database file")
        return look(path, **kw)

    with nights.mp.context() as patch:
        patch.setattr(sqlite_session, "connect_read_only", held)
        nights.run()  # another program holds the copy at the moment: it is no reason to remove it
    assert set(opened) & {*_copies()} == {whole, _copies()[0]}  # the others are known: not read again
    assert nights.run(7) == "completed" and len(_copies()) == 11 and _copies()[-1] == whole
    assert _restore(whole).status_code == 200 and save() is None and _count(nights.live, FOUND) == FACTS + 1
    assert nights.run() == "completed" and nights.keys()[-1] == "memory.index_rebuilt"


@pytest.mark.parametrize(("why", "kept"), [(sqlite3.NotSupportedError, 12), (sqlite3.OperationalError, 22)])
def test_copies_that_can_not_be_judged_do_not_fill_the_drive(nights, why, kept):
    """By a SQLite before 3.37, or on a drive that fails for days. The newest copy that restores and the whole one stay in both cases."""
    def judge(conn):
        if fts_health.complaints(conn, "(1)"):
            raise why("can't tell")
        return fts_health.WHOLE

    nights.run()
    _damage(nights.live, "index page")
    nights.run()
    good = _copies()
    nights.mp.setattr(backup, "condition", judge)
    assert nights.run(24) == "pending" and len(_copies()) == kept and _copies()[-2:] == good


def test_twelve_nights_with_damaged_memories(nights):
    nights.run(3)
    good = _copies()
    _damage(nights.live, "facts")
    for _ in range(12):
        assert nights.run(4) == "incomplete" and _copies() == good
    assert nights.keys() == ["memory.file_damaged"] * 12
    words = nights.told[0][1]
    assert _names_the_way(words, good[0])
    nights.clock.now += 60
    assert _client().post("/api/system/memory/backup").json()["message"] in words
    assert _client().get("/api/system/memory/backups").json()["backups"][0]["name"] == good[0].name
    assert _restore(good[0]).status_code == 200 and _count(nights.live) == FACTS
    assert nights.run() == "completed" and nights.keys()[-1] == "memory.file_whole"


def test_the_copy_it_names_has_a_whole_index_too(nights):
    """The newest that restores has the damaged index: after a return to it, nothing new could be saved."""
    nights.run(3)
    whole = _copies()[0]
    _damage(nights.live, "index page")
    nights.run(4)
    _damage(nights.live, "facts")
    assert nights.run() == "incomplete" and nights.keys()[-1] == "memory.file_damaged"
    assert _names_the_way(nights.told[-1][1], whole)


@pytest.mark.parametrize("what", ["shared", "header", "names"])
def test_a_file_damaged_otherwise_is_left_alone(nights, what):
    nights.run()
    _damage(nights.live, what)  # a rebuild of an index that shares a page with the facts would empty them
    if what == "names":
        with closing(sqlite3.connect(nights.live)) as conn:
            conn.executescript("PRAGMA writable_schema = ON;"
                               "UPDATE sqlite_master SET name = CAST(X'A8A8' AS TEXT), sql = 'x' WHERE name = 'idx_beliefs_uid'")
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


def test_a_healthy_run_looks_once_and_again_when_it_cleans_up(nights):
    asked, look = [], fts_health.complaints
    nights.mp.setattr(fts_health, "complaints", lambda conn, what: asked.append(what) or look(conn, what))
    assert nights.run(11) == "completed" and nights.told == [] and len(_copies()) == 10
    assert asked == ["(1)"] * 12


@pytest.mark.parametrize("what", ["facts", "index page"])
def test_a_copy_that_can_not_be_read_now_is_not_called_damaged(nights, what):
    nights.run(3)
    good, look = _copies(), sqlite_session.connect_read_only
    _damage(nights.live, what)

    def held(path, **kw):
        if Path(path) in good:
            raise sqlite3.OperationalError("unable to open database file")
        return look(path, **kw)

    with nights.mp.context() as patch:
        patch.setattr(sqlite_session, "connect_read_only", held)
        nights.run()
    assert "not every copy could be read just now" in nights.told[0][1] and "تعذّرت الآن قراءة بعض النسخ" in nights.told[0][1]
    assert "o copy here" not in nights.told[0][1] and {*good} <= {*_copies()}
    nights.run(5)
    assert len(nights.told) == 2 and nights.keys()[0] == nights.keys()[1] and _names_the_way(nights.told[1][1], good[0])


def test_a_clean_up_keeps_the_newest_and_the_oldest_it_can_not_read(nights):
    """The whole copy can be either: the newest behind copies with a damaged index, or an old one on a drive that fails for days.
    One that was seen damaged takes no place, also when it can't be read now."""
    copies = [paths.backups_dir() / f"memory_state_{1_700_000_000 - at}.db" for at in range(40)]
    for at, path in enumerate(copies):
        path.write_bytes(b"")
        os.utime(path, (1_700_000_000 - at,) * 2)
        nights.mp.setitem(backup._found, path.name, "index" if at < 12 else backup.UNREAD if at < 33 else "damaged")
    nights.mp.setattr(backup, "_restorable", lambda path: backup._found.update({path.name: backup.UNREAD}))
    backup.prune_old_backups(retention=10)
    assert _copies() == [*copies[:10], *copies[12:17], *copies[28:33]]


def test_a_read_that_fails_for_a_moment_is_no_damage(nights):
    look, asked = fts_health.complaints, []

    def once(conn, what):
        asked.append(what)
        return ["unable to validate the inverted index: disk I/O error"] if len(asked) == 1 else look(conn, what)

    nights.mp.setattr(fts_health, "complaints", once)
    assert nights.run() == "pending" and nights.told == [] and len(_copies()) == 1
    assert nights.run() == "completed" and len(_copies()) == 2


def test_an_index_damaged_in_the_copy_alone_is_not_the_memorys(nights):
    copy = backup._backup_one
    nights.mp.setattr(backup, "_backup_one", lambda *at: copy(*at) and not (at[0] == nights.live and _damage(at[1], "index")))
    assert nights.run() == "completed" and nights.told == [] and _count(_copies()[0]) == FACTS


def test_the_live_memory_is_looked_at_while_others_write(mem, nights):  # noqa: F811
    """Nobody has it open when the look begins: read without SQLite's locks, it would seem broken halfway."""
    copy, look, seen = backup._backup_one, fts_health.complaints, []
    mem.db.close()

    def copy_and_damage(src, dest):
        done = copy(src, dest)
        if src == nights.live:
            _damage(dest, "facts")
            seen.append(Path(f"{src}-wal").exists())
        return done

    def another_writes_first(conn, what):
        if len(seen) == 1 and Path(conn.execute("PRAGMA database_list").fetchone()[2]) == nights.live:
            with closing(sqlite3.connect(nights.live)) as other:
                other.execute("DELETE FROM beliefs WHERE rowid < 200")
                other.commit()
                other.execute("VACUUM")
            seen.append(what)
        return look(conn, what)

    nights.mp.setattr(backup, "_backup_one", copy_and_damage)
    nights.mp.setattr(fts_health, "complaints", another_writes_first)
    assert nights.run() == "pending" and seen == [False, "(1)"] and nights.told == [] and _copies() == []
