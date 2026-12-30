"""Losing just the ledger must never repeat the effects of an applied forget."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from unittest.mock import Mock

import pytest

from kazma_core.memory import dual_write, forget, forget_journal as journal, schema_v2
from kazma_core.memory.legacy_tables import restore_legacy_episode_archive
from kazma_core.memory.reembed import rebuild_embeddings
from kazma_core.memory.topic_summaries import forget_summary
from tests._memory_plant import _tables, open_mem
from tests.test_forget_means_gone import _summary
from tests.test_memory_forget import WORK_Q, _chat, _legacy_copy, _live_turn, _reconcile, _texts, _u


@pytest.fixture()
def mem(tmp_path, monkeypatch):
    yield from open_mem(tmp_path, monkeypatch)


def _rows(db):
    return set(map(tuple, db.execute("SELECT tenant_id, session_key, turn_number, question_sha, "
                                     "turn_uid, forgotten_at FROM memory_forgotten")))


def _rest(db):
    return {name: list(map(tuple, db.execute(f'SELECT * FROM "{name}"')))
            for name in _tables(db) if name != "memory_forgotten"}


@pytest.mark.parametrize("damage", ["DROP TABLE", "DELETE FROM"])
def test_only_the_ledger_returns(mem, damage, monkeypatch):
    db = mem.db
    _chat(mem)
    assert forget.forget_episode(_live_turn(key="s1"), tenant_id="default")["ok"]
    assert forget.keep_turn_out("single", 3, "private", tenant_id="other", turn_uid="single-id")
    assert forget.set_chat_remembered("again", False, tenant_id="default")["ok"]
    _chat(mem, session="again", thread="alias")
    assert forget.forget_chat("again", tenant_id="default")["ok"]
    assert forget.set_chat_remembered("again", True, tenant_id="default")["ok"]
    assert forget.set_chat_remembered("off", False, tenant_id="default")["ok"]
    assert forget.set_chat_remembered("pause", False, tenant_id="default")["ok"]
    assert forget.set_chat_remembered("pause", True, tenant_id="default",
                                      turns=[(1, forget.question_sha("بينهما"), "paused")])["ok"]
    assert _live_turn(key="undo", question="old")
    assert forget._forget_rewound_turns("undo", [_u("old"), {**_u("new"), "turn_uid": "u"}],
                                       from_turn=1, tenant_id="default")["ok"]
    assert _live_turn(key="mentions", question="blueheron")
    assert forget.forget_mentions("blueheron", tenant_id="default")["ok"]
    assert forget.forget_entry("member_a", tenant_id="default")["ok"]
    assert forget_summary(_summary(mem, "plan"), tenant_id="default")["ok"]
    assert {e.kind for e in journal.entries_of()} == set(journal.KINDS)
    assert _live_turn(key="again", turn=4, question="later")
    db.execute("INSERT INTO memory_tidy_proposals(id,run_id,kind,fingerprint,created_at) "
               "VALUES ('new','r','merge','fp',1)")
    db.commit()
    expected, rest = _rows(db), _rest(db)
    assert len(expected) == 14
    journal.append("keep_out", tenant_id="default", session_key="pending")
    entries = journal.entries_of()
    db.execute(damage + " memory_forgotten")
    db.commit()
    monkeypatch.setattr(journal, "_apply", Mock(side_effect=AssertionError))
    with closing(forget._open()) as reopened:
        assert _rows(reopened) == expected
        assert _rest(reopened) == rest and journal.entries_of() == entries
    assert _live_turn() is None
    _legacy_copy(mem, WORK_Q)
    assert restore_legacy_episode_archive(db)["forgotten"] == 1
    assert _reconcile(mem)["turns_written"] == 2
    assert rebuild_embeddings(model_name="test")["episodes"]
    assert _rows(db) == expected
    assert not _texts(mem, WORK_Q) and _texts(mem, "later")


def test_writer_opens_first(mem):
    assert forget.keep_turn_out("th1", 1, WORK_Q, tenant_id="default")
    mem.db.execute("DROP TABLE memory_forgotten")
    dual_write._reset_mirror()
    assert _live_turn() is None
    assert _rows(mem.db)
    mem.db.execute("DROP TABLE memory_forget_applied")
    assert forget.forgotten_turns(mem.db, tenant_id="default", keys=["th1"])[1]


def test_no_forgets_no_fill(tmp_path, monkeypatch):
    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path))
    for _ in range(2):
        with closing(sqlite3.connect(tmp_path / "memory_state.db")) as db:
            calls = []
            db.set_trace_callback(calls.append)
            schema_v2.ensure_primary_schema(db)
            assert len([s for s in calls if s.startswith("SELECT") and "memory_forget_applied" in s]) == 1
            assert not any("INTO memory_forgotten" in s for s in calls)
    assert not (tmp_path / "memory_forget_journal.db").exists()


def test_failed_fill_is_atomic(mem):
    db = mem.db
    for key in ("a", "b"):
        assert forget.keep_turn_out(key, 1, WORK_Q, tenant_id="default")
    db.executescript("""DELETE FROM memory_forgotten;
        CREATE TRIGGER stop BEFORE INSERT ON memory_forgotten WHEN NEW.session_key='b'
        BEGIN SELECT RAISE(ABORT, 'stop'); END;""")
    with pytest.raises(sqlite3.IntegrityError, match="stop"):
        schema_v2.ensure_primary_schema(db)
    assert not db.in_transaction and not _rows(db)
    with pytest.raises(sqlite3.Error):
        forget.forgotten_turns(db, tenant_id="default", keys=["a"])
    with pytest.raises(sqlite3.Error):
        forget.forgotten_in_copy(db, [("id", {"session_id": "a"})], tenant_id="default", facts=False)
    db.execute("DROP TRIGGER stop")
    schema_v2.ensure_primary_schema(db)
    assert len(_rows(db)) == 2


def test_missing_journal_warns_once(mem, caplog):
    assert forget.keep_turn_out("private", 1, WORK_Q, tenant_id="default")
    mem.db.execute("DROP TABLE memory_forgotten")
    path = mem.dir / "memory_forget_journal.db"
    path.unlink()
    caplog.clear()
    for _ in range(2):
        schema_v2.ensure_primary_schema(mem.db)
        assert forget.chat_remembered("private", tenant_id="default")
    assert not path.exists()
    assert len([r for r in caplog.records if r.levelname == "WARNING" and "journal" in r.message]) == 1
    assert "private" not in caplog.text and WORK_Q not in caplog.text


def test_an_empty_list_that_is_right_costs_one_look(mem, monkeypatch):
    # Only a fact, a summary, and a chat let back in: applied marks, and rightly no row.
    assert forget_summary(_summary(mem, "plan"), tenant_id="default")["ok"]
    for remembered in (False, True):
        assert forget.set_chat_remembered("pause", remembered, tenant_id="default", turns=[])["ok"]
    assert not _rows(mem.db) and mem.db.execute("SELECT COUNT(*) FROM memory_forget_applied").fetchone()[0] == 3
    looks = []
    real = journal._ledger_image
    monkeypatch.setattr(journal, "_ledger_image", lambda conn: looks.append(1) or real(conn))
    with closing(sqlite3.connect(mem.dir / "memory_state.db", isolation_level=None)) as writer:
        writer.execute("BEGIN IMMEDIATE")  # Opening and reading memory wait for no other writer.
        for _ in range(3):
            with closing(forget._open()) as opened:
                assert forget.chat_remembered("pause", tenant_id="default", conn=opened)
        writer.execute("ROLLBACK")
    assert len(looks) == 1
    assert forget.keep_turn_out("pause", 1, WORK_Q, tenant_id="default")
    mem.db.execute("DELETE FROM memory_forgotten")
    mem.db.commit()
    with closing(forget._open()) as opened:
        assert len(_rows(opened)) == 1


@pytest.mark.parametrize("detail", ["", "[]", "null", "not json", '{"turns": 3}', '{"since": null}'])
def test_an_unreadable_entry_keeps_memory_open(mem, caplog, detail):
    for kind in ("rewind", "chat", "turn"):
        journal.mark_applied(mem.db, journal.append(kind, tenant_id="default", session_key="old", turn_number=1,
                                                    question_sha="a", detail=detail))
    mem.db.commit()
    schema_v2.ensure_primary_schema(mem.db)
    assert [r[1:4] for r in _rows(mem.db)] == [("old", 1, "a")] and "incomplete=3" in caplog.text


def test_old_entries(mem, caplog):
    for kind in ("turn", "chat"):
        seq = journal.append(kind, tenant_id="default", session_key="old", turn_number=1,
                             question_sha=forget.question_sha(WORK_Q) if kind == "turn" else "")
        journal.mark_applied(mem.db, seq)
    mem.db.commit()
    schema_v2.ensure_primary_schema(mem.db)
    assert len(_rows(mem.db)) == 1 and "incomplete=2" in caplog.text


def test_an_old_chat_let_back_in_under_its_other_name_stays_in(mem):
    _chat(mem)  # Stored as s1 and th1. The old entries hold only the name they were asked by.
    for kind, key in (("keep_out", "s1"), ("remember", "th1")):
        journal.mark_applied(mem.db, journal.append(kind, tenant_id="default", session_key=key))
    mem.db.commit()
    schema_v2.ensure_primary_schema(mem.db)
    assert forget.chat_remembered("s1", tenant_id="default") and _live_turn()


def test_a_damaged_journal_keeps_memory_open(mem, caplog):
    assert forget_summary(_summary(mem, "plan"), tenant_id="default")["ok"]
    for name in ("-wal", "-shm"):
        (mem.dir / f"memory_forget_journal.db{name}").unlink(missing_ok=True)
    (mem.dir / "memory_forget_journal.db").write_bytes(b"x" * 8192)
    for _ in range(2):
        with closing(forget._open()):
            assert forget.chat_remembered("s1", tenant_id="default")
    assert _live_turn() and caplog.text.count("journal missing") == 1


def test_the_filled_rows_are_the_live_rows(mem):
    _chat(mem)  # Stored under two names, s1 and th1.
    for name in ("s1", "th1"):  # Kept out twice: the first time stays.
        assert forget.set_chat_remembered(name, False, tenant_id="default")["ok"]
    assert forget.keep_turn_out("s1", 4, "سؤال", tenant_id="default")
    assert forget._forget_rewound_turns("th1", [_u("old")], from_turn=1, tenant_id="default")["ok"]
    assert forget.inherit_ledger("s1", "fork")["turns"] == 2
    assert len(_rows(mem.db)) == 9
    assert {(*key, row[0]) for key, row in journal._ledger_image(mem.db)[0].items()} == _rows(mem.db)
