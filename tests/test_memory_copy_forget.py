"""Shared memory follows the asking space's forget decisions."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from unittest.mock import Mock

import pytest
from kazma_core.memory import forget, forget_journal, recall
from kazma_core.memory import state_backend as sb
from kazma_core.memory.memory_list import list_memories

from tests._memory_plant import open_mem

LANG = [("List all Dubai trips", "Ahmed visited Dubai", "Ahmed"),
        ("كل رحلاتنا إلى دبي", "زار أحمد دبي", "أحمد")]


@pytest.fixture()
def mem(tmp_path, monkeypatch):
    monkeypatch.setattr(sb, "_this_install_id", lambda: "here")
    yield from open_mem(tmp_path, monkeypatch)


def _copy(mem, monkeypatch, primary, said):
    mirror = Mock(available=True)
    monkeypatch.setattr(sb, "get_state_backend", lambda: mirror)
    monkeypatch.setattr(sb, "is_state_primary", lambda: primary)
    mirror.episodes_between.return_value = []
    mem.db.executemany(
        "INSERT INTO memory_forgotten (tenant_id, session_key, turn_uid, turn_number, question_sha, "
        "episode_id, forgotten_at) VALUES (?, ?, ?, ?, '', '', 100)",
        [("default", "chat", "one", 2), ("default", "closed", "", 0), ("other", "chat", "two", 2)])
    mem.db.commit()
    forget_journal.append("mentions", tenant_id="default", detail=json.dumps({"facts": ["b3"]}))
    episodes, facts = [], []
    for i, (chat, uid) in enumerate([("fork", "one"), ("closed", "new"), ("chat", "two"), ("open", "three")]):
        meta = sb._stamp_region_meta({"source_session": chat, "source_turn": 3, "metadata_json": {"turn_uid": uid}})
        meta = json.dumps({**json.loads(meta), "install": "away"})
        text = f"{said} trip trips رحلة رحلاتنا tag{i}"
        episodes.append(dict(id=f"e{i}", session_id=chat, turn_number=3, user_text=text,
                             tier="episodic", metadata_json=meta))
        facts.append(dict(id=f"b{i}", subject="user", predicate=f"trip_{i}", object=text + f" fact{i}",
                          confidence=0.9, metadata_json=meta))
    mirror.search_episodes.return_value = episodes
    mirror.search_beliefs.return_value = facts


@pytest.mark.parametrize("primary", [False, True])
@pytest.mark.parametrize(("query", "said", "name"), LANG)
def test_shared_list(mem, monkeypatch, primary, query, said, name):
    _copy(mem, monkeypatch, primary, said)

    def check():
        result = recall.recall(query, conn=mem.db)
        assert result.listing and not result.failed
        assert {h.id for h in result.episodes} == {"e2", "e3"}
        assert {h.id for h in result.beliefs} == {"b2"}
        block = recall.format_recall_block(result)
        assert "tag2" in block and "fact2" in block
        assert all(word not in block for word in ("tag0", "tag1", "fact3"))
        assert "tag0" not in str(list_memories(tenant_id="default", conn=mem.db))

    check()
    monkeypatch.setattr(forget, "forgotten_in_copy", lambda *a, **kw: set())
    with pytest.raises(AssertionError):
        check()


@pytest.mark.parametrize("primary", [False, True])
@pytest.mark.parametrize(("query", "said", "name"), LANG)
def test_one_incomplete_note(mem, monkeypatch, primary, query, said, name, caplog):
    _copy(mem, monkeypatch, primary, said)
    mem.db.execute("INSERT INTO episodes(id, tenant_id, session_id, turn_number, user_text, tier, created_at) "
                   "VALUES ('own', 'default', 'mine', 1, ?, 'episodic', 1)", (said + " trips رحلاتنا",))
    mem.db.execute("DROP TABLE memory_forgotten")
    mem.db.commit()
    result = recall.recall(query, conn=mem.db)
    assert result.failed is primary and result.mirror_unread is not primary
    assert [h.id for h in result.episodes] == ([] if primary else ["own"]) and not result.beliefs
    assert recall.recall_incomplete_note(result).count("## Memory search was incomplete") == int(primary)
    assert len([r for r in caplog.records if r.name == recall.__name__ and r.levelno >= 30]) == 1


@pytest.mark.parametrize(("query", "said", "name"), LANG)
def test_same_words_in_a_later_turn(mem, query, said, name):
    from kazma_core.memory.forget_by_text import fact_marks

    key = next(iter(fact_marks([name], sizes=[], salt="default")))
    assert forget._keep_facts_out(mem.db, "default", [["chat", 1, "", key, "first"]], now=100)
    rows = {uid: dict(subject=name, predicate="said", object=said, source_session="chat",
                      source_turn=2, metadata_json={"turn_uid": uid}) for uid in ("first", "later")}
    assert recall._facts_forgotten_here(rows, tenant_id="default", local_conn=mem.db) == {"first"}
    assert not recall._facts_forgotten_here(rows, tenant_id="other", local_conn=mem.db)


def test_one_unreadable_row_stays_out_alone(mem):
    rows = {"good": {"metadata_json": "{}"}, "cut": {"metadata_json": "{"}, "null": {"metadata_json": "null"}}
    for facts in (False, True):
        assert recall._locally_forgotten(rows, tenant_id="default", local_conn=mem.db, facts=facts) == {"cut", "null"}


@pytest.mark.parametrize("local", [{"tenant_id": ""}, {"tenant_id": " default "}, {"predicate_type": ""}])
def test_a_copied_fact_compares_equal(local):
    copied = {"id": "b", "tenant_id": "default", "predicate_type": "functional", "structural_importance": 1}
    assert sb._belief_digest({**copied, **local}) == sb._belief_digest(copied, hashed=True)


def test_local_reader_distinguishes_a_fresh_store(mem):
    with closing(sqlite3.connect(":memory:")) as fresh:
        assert forget.forgotten_turns(fresh, tenant_id="default", keys=["chat"]) == (False, set())
    mem.db.execute("DROP TABLE memory_forgotten")
    with pytest.raises(sqlite3.OperationalError):
        forget.forgotten_turns(mem.db, tenant_id="default", keys=["chat"])


def test_local_queries(mem, monkeypatch):
    monkeypatch.setattr(sb, "get_state_backend", sb._NullStateBackend)
    monkeypatch.setattr(sb, "is_state_primary", lambda: False)
    monkeypatch.setattr(sb, "mirrors_to_postgres", lambda: False)
    mem.db.execute("INSERT INTO episodes(id, tenant_id, session_id, turn_number, user_text, tier, created_at) "
                   "VALUES ('here', 'default', 'chat', 1, 'Ahmed visited Dubai زار أحمد دبي', 'episodic', 1)")
    mem.db.commit()
    for query in ("Remember Dubai?", "أتذكر دبي؟"):
        for private in (True, False):
            seen = []
            mem.db.set_trace_callback(seen.append)
            result = recall.recall(query, conn=mem.db, local_only=private)
            mem.db.set_trace_callback(None)
            assert [h.id for h in result.episodes] == ["here"]
            count = sum(s.startswith("SELECT") for s in map(str.lstrip, seen))
            assert count == 17


class _Cursor(sqlite3.Cursor):
    def execute(self, sql, args=()):
        return super().execute(sql.replace("%s", "?"), args)


@pytest.mark.parametrize("away", [False, True])
@pytest.mark.parametrize(("query", "said", "name"), LANG)
def test_copy_finishes_fact_forget(mem, monkeypatch, away, query, said, name):
    server = sqlite3.connect(":memory:")
    server.create_function("md5", 1, lambda s: None if s is None else
                           hashlib.md5(s.encode(), usedforsecurity=False).hexdigest())
    server.create_function("chr", 1, chr)
    pg = sb.PostgresStateBackend("stand-in")
    pg._make_tables(lambda cur, ddl: [cur.execute(q) for q in ddl], server.cursor())
    pg._ensure = lambda: None
    pg._connect = lambda: Mock(cursor=lambda: server.cursor(_Cursor), commit=server.commit)
    monkeypatch.setattr(sb, "get_state_backend", lambda: pg)
    monkeypatch.setattr(sb, "state_conflict_policy", lambda: "last_write_wins")
    mem.db.execute("INSERT INTO beliefs(id,tenant_id,subject,predicate,object,predicate_type,valid_from,"
                   "ingested_at,confidence,metadata_json) VALUES ('b','default',?,?,?,'functional',1,1,1,?)",
                   (name, name, said, json.dumps({"previous": said}, ensure_ascii=False)))
    mem.db.commit()
    assert sb._drain_outbox(mem.db, 10, pg)["beliefs"] == 1
    assert name in str(server.execute("SELECT * FROM kazma_beliefs").fetchone())
    with monkeypatch.context() as patch:
        if away:
            patch.setattr(pg, "_connect", Mock(side_effect=ConnectionError))
        assert forget.forget_fact("b", tenant_id="default")["ok"]
    assert pg.mirror_belief(dict(id="later", tenant_id="default", subject=name + "a", object=said))
    if away:
        with closing(sqlite3.connect(mem.dir / "memory_state.db")) as reopened:
            assert sb._drain_outbox(reopened, 10, pg)["beliefs"] == 1
    row = server.execute("SELECT * FROM kazma_beliefs WHERE id = 'b'").fetchone()
    assert row and name not in str(row)
    assert sb._compare_in_full(mem.db, pg, limit=0)["beliefs_behind"] == 0
    server.execute("UPDATE kazma_beliefs SET subject = ? WHERE id = 'b'", (name,))
    assert sb._compare_in_full(mem.db, pg, limit=0)["beliefs_behind"] == 1
    assert sb._compare_in_full(mem.db, pg, limit=1)["beliefs_pushed"] == 1
    assert name not in str(server.execute("SELECT * FROM kazma_beliefs WHERE id = 'b'").fetchone())
    assert server.execute("SELECT object FROM kazma_beliefs WHERE id = 'later'").fetchone() == (said,)
    server.execute("UPDATE kazma_beliefs SET metadata_json = ? WHERE id = 'b'", (json.dumps({"history": said}),))
    assert sb._compare_in_full(mem.db, pg, limit=0)["beliefs_behind"] == 1
    assert sb._compare_in_full(mem.db, pg, limit=1)["beliefs_pushed"] == 1
    assert "history" not in server.execute("SELECT metadata_json FROM kazma_beliefs WHERE id = 'b'").fetchone()[0]
    server.close()
