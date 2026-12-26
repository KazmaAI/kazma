from __future__ import annotations

import sqlite3
from contextlib import closing
from unittest.mock import Mock, patch

import pytest

from kazma_core.memory import schema_v2


def test_second_connection_changes_schema_after_ledger_upgrade(tmp_path, monkeypatch):
    path = tmp_path / "state.db"
    with closing(sqlite3.connect(path)) as db, closing(sqlite3.connect(path)) as other:
        db.executescript("""
            CREATE TABLE memory_forgotten (
                tenant_id TEXT, session_key TEXT, turn_number INTEGER,
                question_sha TEXT, episode_id TEXT, forgotten_at REAL
            );
            INSERT INTO memory_forgotten VALUES ('a','chat',1,'q','one',1),
                                                ('a','chat',2,'r','two',2);
        """)
        upgrade = schema_v2._ledger_keyed_by_turn_uid
        attempts = 0
        changes = 0

        def change_during_prepare(action, table, *_):
            nonlocal changes
            # Exhaust SQLite's own automatic reprepare attempts, with a hard cap.
            if action == sqlite3.SQLITE_READ and table == "memory_forgotten" and changes < 100:
                changes += 1
                other.execute(f"CREATE TABLE concurrent_{changes}(id)")
            return sqlite3.SQLITE_OK

        def upgrade_then_race(conn):
            nonlocal attempts
            attempts += 1
            upgrade(conn)
            if attempts == 1:
                conn.set_authorizer(change_during_prepare)
                try:
                    conn.execute("SELECT turn_uid FROM memory_forgotten").fetchall()
                finally:
                    conn.set_authorizer(None)

        monkeypatch.setattr(schema_v2, "_ledger_keyed_by_turn_uid", upgrade_then_race)
        schema_v2.ensure_primary_schema(db)
        assert changes > 0
        assert attempts == 2
        assert db.execute("SELECT * FROM memory_forgotten ORDER BY turn_number").fetchall() == [
            ("a", "chat", 1, "q", "one", 1, ""),
            ("a", "chat", 2, "r", "two", 2, ""),
        ]
        assert db.execute("PRAGMA foreign_keys").fetchone() == (1,)


@pytest.mark.parametrize("ensure", [schema_v2.ensure_primary_schema, schema_v2.ensure_ops_schema])
@pytest.mark.parametrize(("error", "tries"), [
    (sqlite3.OperationalError("database schema has changed"), 4),
    (sqlite3.OperationalError("database schema has changed again"), 1),
    (sqlite3.OperationalError("database is locked"), 1),
    (ValueError("database schema has changed"), 1),
])
def test_retry_limit_and_exact_error(ensure, error, tries):
    with closing(sqlite3.connect(":memory:")) as conn, patch("time.sleep") as sleep:
        db = Mock(wraps=conn)
        db.executescript.side_effect = error
        with pytest.raises(type(error)) as caught:
            ensure(db)
    assert caught.value is error
    assert db.executescript.call_count == tries
    assert sleep.call_count == tries - 1
    assert all(0 < call.args[0] <= 0.1 for call in sleep.call_args_list)
