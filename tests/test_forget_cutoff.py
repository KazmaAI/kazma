"""Restoring a forget twice must leave the rest of the conversation intact."""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from kazma_core import time_travel as tt
from kazma_core.agent import effect_journal, task_ledger
from kazma_core.memory import backup, forget, forget_journal
from kazma_core.paths import tool_effects_db
from kazma_core.skills import self_improvement as si

from tests._memory_plant import open_mem

CHAT = "continuing"
WORDS = [("old plan", "new plan"), ("الخطة السابقة", "الخطة الجديدة")]


@pytest.fixture
def mem(tmp_path, monkeypatch):
    for world in open_mem(tmp_path, monkeypatch):
        world.steps = tt.SnapshotStore(tmp_path / "steps.db")
        monkeypatch.setattr(tt, "process_recorder", lambda: tt.SnapshotRecorder(store=world.steps))
        world.tasks = task_ledger.TaskLedgerStore(tmp_path / "tasks.db")
        monkeypatch.setattr(task_ledger, "get_ledger_store", lambda: world.tasks)
        world.soul = {"agents": {"supervisor": {"history": [], "soul": ""}}}
        monkeypatch.setattr(si, "_update_soul", lambda space, change: change(world.soul))
        with closing(effect_journal._EffectJournal(tool_effects_db())._connect()) as world.receipts:
            try:
                yield world
            finally:
                world.steps.close()


def _iso(at):
    return datetime.fromtimestamp(at, UTC).isoformat()


def _queue(mem, key, word, at=None):
    payload = dict(session_id=CHAT, turn=1, user_text=word, assistant_text=word)
    if at is not None:
        payload["at"] = at
    mem.ops.execute("INSERT INTO memory_task_queue(id,task_type,payload_json,created_at,updated_at) "
                    "VALUES (?,'post_turn_memory',?,?,?)", (key, json.dumps(payload), time.time(), time.time()))
    mem.ops.commit()


def _outside(mem, key, word, at):
    _queue(mem, key, word, at)
    agent = mem.soul["agents"]["supervisor"]
    agent["history"].append(dict(ts=datetime.fromtimestamp(at, UTC).isoformat(timespec="seconds"),
                                 delta=word, source=dict(chat=CHAT, turn=1)))
    agent["soul"] = si._render("", [h["delta"] for h in agent["history"]])
    mem.steps.save(tt.SnapshotRecord(id=key, thread_id=CHAT, iteration=1, timestamp=_iso(at),
                                     state_json=json.dumps({"text": word})))
    with mem.receipts:
        mem.receipts.execute("INSERT INTO tool_effects(effect_id,request_hash,thread_id,tool,state,result_json,"
                             "started_at) VALUES (?,'hash',?,'save','completed',?,?)",
                             (key, CHAT, json.dumps({"text": word}), at))


def _memory(mem, key, word, at, uid=""):
    db, named = mem.db, dict(turn_uid=uid) if uid else {}
    for session in (CHAT, "memory_store", "swarm:job"):
        meta = dict(named, chat=CHAT, chat_turn=1, source="swarm_result") if session != CHAT else named
        db.execute("INSERT INTO episodes(id,session_id,turn_number,user_text,assistant_text,created_at,metadata_json)"
                   " VALUES (?,?,1,?,?,?,?)", (session + key, session, word, word, at, json.dumps(meta)))
    source = dict(named, session=CHAT, turn=1, at=at)
    for prefix, session, meta in [("fact", CHAT, named), ("other", "elsewhere", dict(
            started="2025-01-01", day_source=source, closed_by=source))]:
        db.execute("INSERT INTO beliefs(id,subject,predicate,predicate_type,object,valid_from,ingested_at,"
                   "source_session,source_turn,metadata_json,valid_until) VALUES (?,'user',?,'set',?,?,?,?,1,?,?)",
                   (prefix + key, key, word, at, at, session, json.dumps(meta), at))
    original = dict(source_session=CHAT, source_turn=1, object=word, ingested_at=at, valid_from=at,
                    metadata_json=json.dumps(named))
    db.execute("INSERT INTO beliefs_archive VALUES (?,'default',?,?)", (key, json.dumps(original), time.time()))
    db.execute("INSERT INTO memory_changes(id,kind,subject,predicate,new_value,source_session,source_turn,created_at,"
               "source_turn_uid) VALUES (?,'pending','user','plan',?,?,1,?,?)", (key, word, CHAT, at, uid))
    db.commit()
    mem.vectors.held.update([key, "fact" + key])
    with mem.ops:
        mem.ops.execute("INSERT INTO memory_audit_log(id,timestamp,event_type,target_table,target_id,actor,reason)"
                        " VALUES (?,?,'update','beliefs',?,'user',?)", (key, at, "fact" + key, word))


def _external(mem):
    agent = mem.soul["agents"]["supervisor"]
    queued = [json.loads(r[0]) for r in mem.ops.execute("SELECT payload_json FROM memory_task_queue "
                                                       "WHERE task_type='post_turn_memory'")]
    assert all(p["user_text"] == p["assistant_text"] and bool(p["user_text"]) != bool(p.get("forgotten"))
               for p in queued)
    return {
        "queue": [p["user_text"] for p in queued if p["user_text"]],
        "lessons": si._lessons(agent["soul"])[1],
        "history": [h["delta"] for h in agent["history"]],
        "steps": [json.loads(r[0])["text"] for r in mem.steps._conn.execute("SELECT state_json FROM snapshots")],
        "receipts": [json.loads(r[0])["text"] for r in mem.receipts.execute("SELECT result_json FROM tool_effects")],
    }


@pytest.mark.parametrize("old,new", WORDS)
@pytest.mark.parametrize("kind", ["chat", "chat_uid", "turn", "now"])
def test_cutoff(mem, old, new, kind):
    forget_journal.append("turn" if kind == "turn" else "chat", tenant_id="default", session_key=CHAT,
                          turn_number=1, question_sha=forget.question_sha(old))
    entry, = forget_journal.entries_of("chat", "turn")
    for key, word, at in [("a", old, entry.at - 2), ("b", new, entry.at + 2)]:
        _memory(mem, key, word, at, uid={"a": "first", "b": "second"}[key] if kind == "chat_uid" else "")
        _outside(mem, key, word, at)
    if kind == "chat_uid":  # a pass that had read the forgotten turn wrote this after the forget
        _memory(mem, "late", old, entry.at + 1, uid="first")
    for key, stamp in [("missing", None), ("unreadable", "bad"), ("equal", entry.at)]:
        _queue(mem, key, old, stamp)
    task = mem.tasks.get_or_create(CHAT)
    task.task_id, task.task_state, task.goal, task.task_created_at = "id", "running", new, entry.at + 2
    assert mem.tasks.save(task)
    for _ in range(2):
        if kind == "now":
            assert forget.forget_chat(CHAT, tenant_id="default", conn=mem.db)["ok"]
        else:
            assert forget_journal._apply(mem.db, entry)
        db = mem.db
        actual = _external(mem)
        if kind == "turn":  # no step or receipt is selected by a legacy turn number
            del actual["steps"], actual["receipts"]
        for session in (CHAT, "memory_store", "swarm:job"):
            actual[session] = [q for q, a in db.execute(
                "SELECT user_text, assistant_text FROM episodes WHERE session_id=? AND tier!='forgotten'", (session,))
                if q == a]
        active = mem.tasks.active_for(CHAT)
        actual.update(
            tasks=[active.goal] if active else [],
            facts=[r[0] for r in db.execute("SELECT object FROM beliefs WHERE source_session=? AND object!=''", (CHAT,))],
            archives=[v for r in db.execute("SELECT original_belief_json FROM beliefs_archive")
                      if (v := json.loads(r[0])["object"])],
            changes=[r[0] for r in db.execute("SELECT new_value FROM memory_changes")],
            days=[v for v, m in db.execute("SELECT object, metadata_json FROM beliefs") if "day_source" in m],
            closures=[v for v, m in db.execute("SELECT object, metadata_json FROM beliefs WHERE valid_until IS NOT NULL")
                      if "closed_by" in m],
            audit=[r[0] for r in mem.ops.execute("SELECT reason FROM memory_audit_log WHERE reason!=?", (forget.REDACTED,))],
            vectors=sorted(mem.vectors.held),
        )
        expected = {k: ([] if kind == "now" else [new]) for k in actual}
        expected["vectors"] = [] if kind == "now" else ["b", "factb"]
        assert actual == expected, ", ".join(k for k in actual if actual[k] != expected[k])
        if kind != "now":
            assert {r[0] for r in db.execute("SELECT forgotten_at FROM memory_forgotten")} == {entry.at}


@pytest.mark.parametrize("old,new", WORDS)
def test_restore(mem, monkeypatch, old, new):
    from kazma_core.memory import turn_reconcile
    from kazma_ui.session_manager import ChatSession, SessionManager

    def save(messages):
        with closing(SessionManager(db_path=str(mem.dir / "chat_sessions.db"))) as store:
            store.put(ChatSession(session_id=CHAT, tenant_id="default", thread_id="", messages=messages))

    before = time.time() - 3600
    rows = [dict(role="user", content=old, ts=_iso(before)), dict(role="assistant", content=old)]
    save(rows)
    _memory(mem, "a", old, before)
    _outside(mem, "a", old, before)
    copy = mem.dir / "before.db"
    with closing(sqlite3.connect(copy)) as dest:
        mem.db.backup(dest)
    assert forget.forget_chat(CHAT, tenant_id="default")["ok"]
    later = time.time() + 5
    save(rows + [dict(role="user", content=new, ts=_iso(later)), dict(role="assistant", content=new)])
    _outside(mem, "b", new, later)
    monkeypatch.setattr(turn_reconcile, "time", SimpleNamespace(time=lambda: later + 3600, monotonic=time.monotonic))
    for _ in range(2):
        assert backup.restore_memory_backup(copy)["forgets_applied"] >= 1
        assert [r[0] for r in mem.db.execute("SELECT user_text FROM episodes WHERE tier!='forgotten'")] == [new]
        assert all(v == [new] for v in _external(mem).values())


@pytest.mark.parametrize("old,new", WORDS)
def test_started_task_and_repeated_lesson(mem, old, new):
    at = time.time() - 60
    task = mem.tasks.get_or_create(CHAT)
    task.task_id, task.task_state, task.goal, task.task_created_at = "id", "running", old, at - 10
    assert mem.tasks.save(task)
    _outside(mem, "a", new, at - 1)
    _outside(mem, "b", new, at + 1)
    agent = mem.soul["agents"]["supervisor"]
    agent["history"][1]["source"]["turn"] = 2
    later = agent["history"][1].copy()
    for _ in range(2):
        assert forget.forget_chat(CHAT, tenant_id="default", journal=False, turns=[], at=at)["ok"]
        assert not mem.tasks.active_for(CHAT)
        assert agent["history"] == [later] and si._lessons(agent["soul"])[1] == [new]


def test_a_lessons_time_holds_when_the_clocks_zone_changes(mem):
    """A new lesson has its zone. An older one is kept only when it is later in every zone."""
    at = time.time() - 3 * 86400
    assert si.apply_agent_mutation("supervisor", "Answer in short sentences.", source=dict(chat=CHAT, turn=1))
    agent = mem.soul["agents"]["supervisor"]
    assert datetime.fromisoformat(agent["history"][0]["ts"]).tzinfo
    agent["history"] += [dict(ts=datetime.fromtimestamp(at + hours * 3600).isoformat(timespec="seconds"), delta=word,
                              source=dict(chat=CHAT, turn=1)) for hours, word in [(20, "unsure"), (60, "later")]]
    forget.forget_chat(CHAT, tenant_id="default", journal=False, turns=[], at=at)
    assert [h["delta"] for h in agent["history"]] == ["Answer in short sentences.", "later"]


@pytest.mark.parametrize("old,new", WORDS)
def test_bad_times(mem, old, new):
    at = time.time()
    _memory(mem, "a", old, at - 2)
    _outside(mem, "a", old, at - 2)
    mem.soul["agents"]["supervisor"]["history"][0]["ts"] = "unknown"
    mem.steps._conn.execute("UPDATE snapshots SET timestamp='unknown'")
    with mem.receipts:
        mem.receipts.execute("UPDATE tool_effects SET started_at='unknown'")
    with mem.db:
        mem.db.execute("UPDATE episodes SET created_at='unknown'")
        mem.db.execute("UPDATE beliefs_archive SET original_belief_json=json_remove(original_belief_json,'$.ingested_at')")
    _outside(mem, "b", new, at + 2)
    for _ in range(2):
        assert forget.forget_chat(CHAT, tenant_id="default", journal=False, turns=[], at=at)["ok"]
        assert all(v == [new] for v in _external(mem).values())
        assert not mem.db.execute("SELECT 1 FROM episodes WHERE tier!='forgotten'").fetchone()
        assert json.loads(mem.db.execute("SELECT original_belief_json FROM beliefs_archive").fetchone()[0])["object"] == ""


@pytest.mark.parametrize("old,new", WORDS)
def test_task_after_identified_turn(mem, old, new):
    at = time.time()
    _memory(mem, "a", old, at - 2)
    with mem.db:
        mem.db.execute("UPDATE episodes SET metadata_json=json_set(metadata_json,'$.turn_uid','first')")
    task = mem.tasks.get_or_create(CHAT)
    task.task_id, task.task_state, task.goal, task.task_created_at = "id", "running", new, at + 2
    assert mem.tasks.save(task)
    for _ in range(2):
        forget.replay_turn(mem.db, forget_journal.Entry(1, at, "turn", "default", CHAT, 1,
                           forget.question_sha(old), CHAT + "a", "", "", turn_uid="first"))
        assert mem.tasks.active_for(CHAT) and mem.tasks.active_for(CHAT).goal == new
