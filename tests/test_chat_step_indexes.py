"""Reopen populated stores without the new indexes and plan the actual hot queries."""

from __future__ import annotations

import sqlite3
from contextlib import closing

from kazma_core.memory import chat_history
from kazma_core.time_travel import SnapshotRecord, SnapshotStore
from kazma_ui.session_manager import SessionManager


def _plans(conn, trace, table):
    plans = []
    for sql in trace:
        if f"FROM {table}" in sql and sql.startswith(("SELECT", "DELETE")):
            plans.append([r[3] for r in conn.execute("EXPLAIN QUERY PLAN " + sql)])
    assert plans
    for plan in plans:
        reads = [p for p in plan if p.startswith((f"SCAN {table}", f"SEARCH {table}"))]
        assert reads and all("INDEX " in p for p in reads), plan
    return plans


def test_chat_lookups(tmp_path, monkeypatch):
    path = tmp_path / "chats.db"
    with closing(SessionManager(db_path=str(path), backend="sqlite")) as old:
        with old._conn as conn:
            conn.executemany("INSERT INTO sessions(tenant_id,session_id,thread_id,messages) VALUES('default',?,?,'[]')",
                             [("z", "t"), ("s", "t"), ("t", "next")])
            conn.execute("DROP INDEX IF EXISTS idx_sessions_thread_tenant")
            conn.execute("DROP INDEX IF EXISTS idx_sessions_session")
    trace = []
    original = chat_history._ro

    def traced(file):
        conn = original(file)
        if conn is not None:
            conn.set_trace_callback(trace.append)
        return conn

    monkeypatch.setattr(chat_history, "_ro", traced)
    with closing(SessionManager(db_path=str(path), backend="sqlite")) as chats:
        chats._sessions.clear()
        chats._conn.set_trace_callback(trace.append)
        assert chats.thread_is_exclusive("t")
        assert chats.get_by_thread_id("t").session_id == "s"
        assert [r["session_id"] for r in chat_history._id_rows(["t", "s"], path)] == ["z", "s", "t"]
        plans = _plans(chats._conn, trace, "sessions")
        assert len(plans) == 3
        assert "COVERING INDEX" in plans[0][0]
        assert "MULTI-INDEX OR" in plans[2]


def test_step_budgets(tmp_path):
    path = tmp_path / "steps.db"
    with closing(SnapshotStore(path)) as old:
        for i, thread in enumerate(("other", "chat", "chat")):
            old.save(SnapshotRecord(thread_id=thread, iteration=i, state_json="{}", turn_key="turn",
                                    seq=1, id=str(3 - i), timestamp="same"))
        old._conn.execute("DROP INDEX IF EXISTS idx_snapshots_budget")
        old._conn.execute("DROP INDEX IF EXISTS idx_snapshots_thread_budget")
    with closing(SnapshotStore(path)) as steps:
        assert steps.totals() == (3, 6)
        trace = []
        steps._conn.set_trace_callback(trace.append)
        record = SnapshotRecord(thread_id="chat", iteration=3, state_json="{}", turn_key="turn")
        removed = steps.enforce_bounds(record, insert=True, max_per_turn=10, max_snapshots=10,
                                       max_thread_bytes=4, max_global_snapshots=10, max_total_bytes=4)
        assert removed["thread_bytes"] == removed["total_bytes"] == 1
        plans = _plans(steps._conn, trace, "snapshots")
        covered = [p for plan in plans for p in plan if "COVERING INDEX idx_snapshots_" in p]
        assert len(covered) == 7
        assert [r.iteration for r in steps.list_for_thread("chat")] == [2, 3]


def test_of_equal_steps_the_last_written_stays(tmp_path):
    with closing(SnapshotStore(tmp_path / "steps.db")) as steps:
        for i in range(6):  # the ids run against the order of writing
            steps.save(SnapshotRecord(thread_id="chat", iteration=i, state_json="{}", seq=1 + i // 4, id=str(9 - i)))
        assert steps.evict_beyond("chat", 3) == 3
        assert [r.iteration for r in steps.list_for_thread("chat")] == [3, 4, 5]
        steps.enforce_bounds(SnapshotRecord(thread_id="other", iteration=6, state_json="{}"), insert=True, max_per_turn=9,
                             max_snapshots=9, max_thread_bytes=99, max_global_snapshots=2, max_total_bytes=99)
        assert [r.iteration for name in ("chat", "other") for r in steps.list_for_thread(name)] == [5, 6]


def test_denied_indexes_leave_stores_usable(tmp_path, monkeypatch, caplog):
    connect = sqlite3.connect

    def restricted(*args, **kwargs):
        conn = connect(*args, **kwargs)
        conn.set_authorizer(lambda op, name, *_: sqlite3.SQLITE_DENY
                            if op == sqlite3.SQLITE_CREATE_INDEX and name.startswith(("idx_sessions_", "idx_snapshots_"))
                            else sqlite3.SQLITE_OK)
        return conn

    monkeypatch.setattr(sqlite3, "connect", restricted)
    for _ in range(2):
        with closing(SessionManager(db_path=str(tmp_path / "chats.db"), backend="sqlite")) as chats:
            assert chats.thread_is_exclusive("chat")
        with closing(SnapshotStore(tmp_path / "steps.db")) as steps:
            assert steps.totals() == (0, 0)
    assert caplog.text.count("Could not build indexes") == 2
