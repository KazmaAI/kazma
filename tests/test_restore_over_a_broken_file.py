"""Restore puts a copy of memory over a live file SQLite can't open, also while another process holds that file."""

from __future__ import annotations

import ast
import os
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing
from types import SimpleNamespace

import pytest

from kazma_core import data_folder
from kazma_core.backup import data_files
from kazma_core.db import sqlite_snapshot
from kazma_core.memory import backup, forget, rehydrate
from kazma_core.security.file_access import readable_by_others
from kazma_ui import i18n
from tests.test_memory_backups_page import _backups, _client, mem  # noqa: F401

SEEN, COPIED, SINCE = "SELECT DISTINCT object, word FROM beliefs, mark", [("copied", "copied")], [("since", "since")]
CAN = hasattr(sqlite3, "SQLITE_DBCONFIG_RESET_DATABASE")  # Python 3.11 can't: it says what to do instead
OTHER = """  # a second process with the file open
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1], isolation_level=None)
for sql in sys.stdin:
    if sql == "END\\n": os._exit(0)  # as in a power cut: its log stays
    try: print(db.execute(sql).fetchall(), flush=True)
    except sqlite3.Error: print("'error'", flush=True)
"""


@pytest.fixture()
def live(mem, monkeypatch):  # noqa: F811
    """A made-up memory of 300 facts and a copy of it. Since the copy, every fact changed."""
    path, busy, others = mem / "memory_state.db", sqlite_snapshot._busy_limit, []
    monkeypatch.setattr(sqlite_snapshot, "_busy_limit", lambda _s: busy(0.2))

    def words(word):
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.executescript(f"UPDATE beliefs SET object = '{word}'; UPDATE mark SET word = '{word}'")

    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executemany("INSERT INTO beliefs (id, tenant_id, subject, predicate, predicate_type, object, confidence,"
                         " structural_importance, valid_from, ingested_at) VALUES (?, 'default', ?, 'likes', 'set', '', 1, 1, 1, 1)",
                         [(f"c{i}", f"person{i}") for i in range(300)])
        conn.execute("CREATE TABLE mark AS SELECT '' AS word")
    words("copied")
    copy = _backups(mem)[0]
    words("since")

    def other():
        process = subprocess.Popen([sys.executable, "-c", OTHER, str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        others.append(process)

        def ask(sql):
            print(sql, file=process.stdin, flush=True)
            return process.wait(30) if sql == "END" else ast.literal_eval(process.stdout.readline())

        return ask

    def seen():
        with closing(sqlite3.connect(path)) as conn:
            return conn.execute(SEEN).fetchall() if conn.execute("PRAGMA quick_check").fetchall() == [("ok",)] else "damaged"

    yield SimpleNamespace(path=path, other=other, seen=seen, kept=copy.with_name("memory_state.db.broken"), copy=copy,
                          said=lambda key: [i18n.t(f"memory.page.{key}", lang, file=path.name) for lang in ("en", "ar")],
                          restore=lambda: _client().post("/api/system/memory/restore", json={"backup_name": copy.name}))
    for process in others:
        process.communicate(timeout=30)


def _break(path, how="header") -> bytes:
    data = path.read_bytes()
    path.write_bytes({"header": b"\xff" * 4096 + data[4096:], "page 1": data[:100] + b"\xff" * 3996 + data[4096:],
                      "few bytes": data[:10], "half": data[:len(data) // 8192 * 4096]}[how])
    return path.read_bytes()


def _refused(answer, live, broken) -> None:
    """Nothing changed, and what the answer says to do works."""
    assert answer.status_code == 409 and answer.json()["detail"] in live.said("restore_held") and live.path.read_bytes() == broken
    live.path.rename(live.path.with_name("elsewhere"))
    assert live.restore().status_code == 200 and live.seen() == COPIED


@pytest.mark.parametrize("how", ["header", "few bytes", "half"])
def test_a_broken_file_is_replaced_and_kept_once(live, how):
    for damage in ("half" if how == "header" else "header", how):
        broken = _break(live.path, damage)
        answer = live.restore()
        if not CAN:
            return _refused(answer, live, broken)
        assert answer.status_code == 200 and live.seen() == COPIED and live.kept.name in answer.json()["note"]
        assert live.kept.read_bytes() == broken and readable_by_others(live.kept) == []
    assert [p.name for p in live.copy.parent.glob("*broken*")] == [live.kept.name] and live.kept not in rehydrate._backup_copies()
    assert [b["name"] for b in _client().get("/api/system/memory/backups").json()["backups"]] == [live.copy.name]


@pytest.mark.parametrize("reader", ["open", "ended"])
def test_neither_a_reader_nor_an_old_log_mixes_with_the_copy(live, reader):
    ask = live.other()
    ask("UPDATE mark SET word = 'in the log'")  # a page the file never gets
    ask("BEGIN")
    before = ask(SEEN)
    if reader == "ended":
        ask("END")
    _break(live.path)
    with pytest.raises(sqlite3.DatabaseError, match="not a database"):
        live.seen()  # an ended process's log settles into the file here
    broken, answer = live.path.read_bytes(), live.restore()
    if not CAN:
        assert reader == "ended" or ask("END") == 0
        return _refused(answer, live, broken)
    assert before == [("since", "in the log")] and answer.status_code == 200 and live.seen() == COPIED
    if reader == "open":
        assert ask(SEEN) in (before, "error")  # its own moment, whole
        assert ask("COMMIT") == [] and ask(SEEN) == COPIED and ask("DELETE FROM beliefs WHERE id = 'c1'") == [] and live.seen() == COPIED


@pytest.mark.parametrize("why", ["held with an empty log", "Python 3.11"])
def test_a_file_that_can_not_be_replaced_now_is_left_alone(live, monkeypatch, why):
    ask = live.other()
    assert ask(SEEN) == SINCE
    if why == "Python 3.11":
        ask("UPDATE mark SET word = 'in the log'")  # stays beside the moved file
        monkeypatch.delattr(sqlite3, "SQLITE_DBCONFIG_RESET_DATABASE", raising=False)
    broken = _break(live.path)
    answer = live.restore()
    ask("END")
    _refused(answer, live, broken)


@pytest.mark.parametrize("what", ["locked", "out of reach", "a forget waits"])
def test_nothing_is_kept_or_replaced(live, monkeypatch, what):
    if what == "locked":
        live.other()("BEGIN IMMEDIATE")
    elif what == "out of reach":
        live.path.rename(live.path.with_name("elsewhere"))
        live.path.mkdir()
    else:
        broken = _break(live.path)
        monkeypatch.setattr(forget, "converge", lambda *_: {"journal": {"applied": 0, "pending": 1}})
    assert live.restore().status_code == (409 if what == "a forget waits" else 500) and not live.kept.exists()
    assert live.path.is_dir() or (live.seen() == SINCE if what == "locked" else live.path.read_bytes() == broken)


@pytest.mark.parametrize("why", ["no space", "the copy breaks off"])
def test_a_file_that_can_not_be_kept_is_left_alone(live, monkeypatch, why):
    """It may be the last thing to rescue rows from. The one kept earlier stays too."""
    broken = _break(live.path, "header" if why == "no space" else "half")
    live.kept.write_bytes(b"an earlier one")
    if why == "no space":  # enough for the restore, a byte too little for both
        room, private = 2 * live.copy.stat().st_size + len(broken) - 1, live.path.with_name(".memory_state.db.restore")
        monkeypatch.setattr(data_folder, "_free_bytes", lambda _path: room - sum(p.stat().st_size for p in private.glob("*")))
    else:
        monkeypatch.setattr(data_files, "_raw", lambda _src, dest: os.truncate(dest, 4096) or os.listdir(dest))  # an OSError
    _refused(live.restore(), live, broken)
    assert {p.name: p.read_bytes() for p in live.copy.parent.glob("*broken*")} == {live.kept.name: b"an earlier one"}


@pytest.mark.parametrize("state", ["healthy", "broken"])
def test_a_private_copy_that_fails_on_the_way_changes_nothing(live, monkeypatch, state):
    """SQLite calls the private copy malformed after 20 pages. That says nothing about the live file."""
    connect, steps = sqlite3.connect, []

    class Fails(sqlite3.Connection):
        def backup(self, target, **how):
            if ".memory_state.db.restore" not in (path := self.execute("PRAGMA database_list").fetchone()[2]):
                return super().backup(target, **how)
            reset = CAN and target.getconfig(sqlite3.SQLITE_DBCONFIG_RESET_DATABASE)
            try:
                # Only after pages have been copied. A refused first step also calls progress.
                super().backup(target, pages=20, progress=lambda status, *_: os.truncate(path, 40960) if status == sqlite3.SQLITE_OK else None)
            except sqlite3.DatabaseError as exc:
                steps.append((reset, exc.sqlite_errorname))
                raise

    before = _break(live.path) if state == "broken" else live.path.read_bytes()
    monkeypatch.setattr(sqlite3, "connect", lambda *args, **how: connect(*args, **{"factory": Fails, **how}))
    assert live.restore().status_code == (500 if CAN or state == "healthy" else 409)
    assert live.path.read_bytes() == before and live.kept.exists() == (state == "broken")  # kept before the first try
    assert steps == ([(False, "SQLITE_CORRUPT")] if state == "healthy" else [(False, "SQLITE_NOTADB"), (True, "SQLITE_CORRUPT")][:1 + CAN])


def test_a_broken_files_log_is_kept(live):
    good, ask = live.path.read_bytes()[:4096], live.other()
    ask("UPDATE mark SET word = 'kept-in-wal'")
    ask("BEGIN")
    assert ask(SEEN) == [("since", "kept-in-wal")] and b"kept-in-wal" not in live.path.read_bytes()
    broken, answer = _break(live.path), live.restore()
    ask("END")
    kept_log = live.kept.with_name(f"{live.kept.name}-wal")
    assert kept_log.exists() and b"kept-in-wal" in kept_log.read_bytes()
    if not CAN:
        return _refused(answer, live, broken)
    assert answer.status_code == 200 and live.seen() == COPIED
    rescue = live.copy.parent / "rescue.db"
    rescue.write_bytes(good + live.kept.read_bytes()[4096:])
    rescue.with_name(f"{rescue.name}-wal").write_bytes(kept_log.read_bytes())
    with closing(sqlite3.connect(rescue)) as conn:
        assert conn.execute(SEEN).fetchall() == [("since", "kept-in-wal")]


def test_page_1_after_the_header_is_kept(live):
    broken = _break(live.path, "page 1")
    answer = live.restore()
    assert answer.status_code == 200 and live.seen() == COPIED and live.kept.name in answer.json()["note"]
    assert live.kept.read_bytes() == broken


def test_a_write_protected_broken_file_is_left_alone(live):
    broken, mode = _break(live.path), live.path.stat().st_mode
    os.chmod(live.path, stat.S_IREAD)
    try:
        answer = live.restore()
    finally:
        os.chmod(live.path, mode)
    assert not live.kept.exists() or os.access(live.kept, os.W_OK)  # the next one can take its place
    assert answer.status_code == 409 and answer.json()["detail"] in live.said("restore_held") and live.path.read_bytes() == broken


def test_clear_unfinished_restore_drops_only_cut_off_copies(live):
    kept_log, part = live.kept.with_name(f"{live.kept.name}-wal"), live.kept.with_name(f"{live.kept.name}.part")
    part_log = part.with_name(f"{part.name}-wal")
    for path in (live.kept, kept_log, part, part_log):
        path.write_bytes(b"planted")
    with backup._restore_lock:
        backup.clear_unfinished_restore()
    assert part.exists() and part_log.exists()
    backup.clear_unfinished_restore()
    assert not part.exists() and not part_log.exists() and live.kept.read_bytes() == kept_log.read_bytes() == b"planted"


def test_another_reset_error_comes_out_as_it_is(live, monkeypatch):
    broken, real = _break(live.path), sqlite_snapshot.snapshot_copy
    if not CAN:
        return _refused(live.restore(), live, broken)

    def failing(src, dest, **how):
        if how.get("broken"):
            raise sqlite3.DatabaseError("reset failed")
        return real(src, dest, **how)

    monkeypatch.setattr(sqlite_snapshot, "snapshot_copy", failing)
    with pytest.raises(sqlite3.DatabaseError, match="reset failed"):
        backup._put_in_place(live.copy, live.path)
    assert live.kept.read_bytes() == broken and live.path.read_bytes() == broken
