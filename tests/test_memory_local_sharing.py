"""One planted phrase per path. Its open rendering is the negative control."""
from __future__ import annotations

import ast
import asyncio
import json
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from kazma_core.agent.tool_builtins.memory import register_memory_tools
from kazma_core.agent.tool_registry import LocalToolRegistry
from kazma_core.memory import changes, local_sharing, recall, state_backend, transcript_recall
from kazma_core.memory.local_sharing import local_sharing as sharing, open_reader
from kazma_core.paths import primary_memory_db
from kazma_core.skills import self_improvement as si
from kazma_core.tools import own_chats

from tests.test_about_me_suggestions import _fact, _lines
from tests.test_memory_summary_recall import mem as topics  # noqa: F401
from tests.test_memory_tools_fenced import _no_models, mem  # noqa: F401
from tests.test_transcript_recall import _add_session, sessions_db  # noqa: F401

MARK = '{"local_model":"home:test"}'
WORDS = ["Orchid harbor", "ميناء الزهور"]


@pytest.mark.parametrize("secret", WORDS)
def test_readers(mem, monkeypatch, secret, sessions_db):
    db = mem.db
    db.execute("INSERT INTO episodes(id,session_id,turn_number,user_text,created_at) VALUES('a','chat',1,'clinic',1)")
    db.execute("INSERT INTO episodes(id,session_id,turn_number,user_text,assistant_text,created_at) "
               "VALUES('b','chat',2,'And where exactly?',?,2)", (secret,))
    db.execute("INSERT INTO entities(id,name,type) VALUES('user','Public','person'),('x',?,'concept')", (secret,))
    old = _fact(db, "lives_in", secret, tenant="default", at=1)
    now = _fact(db, "lives_in", "Lisbon", tenant="default", at=2)
    other = _fact(db, "works_at", secret, tenant="default", at=3)
    db.execute("UPDATE beliefs SET valid_until=2 WHERE id=?", (old,))
    db.execute("UPDATE beliefs SET supersedes_id=? WHERE id=?", (old, now))
    db.execute("INSERT INTO memory_changes(id,kind,subject,predicate,old_belief_id,new_value,source_session,"
               "source_turn,created_at) VALUES('change','pending','user','lives_in',?,?,'chat',2,1)", (now, secret))
    db.execute("INSERT INTO memory_summaries(id,period_key,period_start,period_end,summary_text,created_at,updated_at) "
               "VALUES('week','w',0,7,?,1,1)", (secret,))
    db.execute("INSERT INTO memory_summary_sources VALUES('week','b')")
    db.commit()
    _add_session(sessions_db, "chat", secret, secret)
    from kazma_ui.session_manager import ChatSession

    chat = ChatSession(session_id="chat", thread_id="chat", title=secret, tenant_id="default",
                       messages=[{"role": "user", "content": secret}])
    manager = NS(list_all=lambda **kw: [chat], chat_deleted=lambda *a: False)
    registry = LocalToolRegistry(include_builtins=False)
    register_memory_tools(registry)
    monkeypatch.setattr("kazma_core.memory.chat_history.checkpoint_models", lambda _: {})

    def outputs():
        def tool(name, **kw):
            return asyncio.run(registry.get_tool("memory_" + name).func(**kw))

        result = recall.recall(secret, tenant_id="default")
        assert not result.failed
        with closing(open_reader(primary_memory_db())) as reader:
            lead = recall.RecallHit("a", "clinic", 1)
            recall._with_neighbours(reader, [lead], "default")
            history = recall._fact_dates(reader, [now], "default")
            weekly = reader.execute("SELECT summary_text FROM memory_summaries").fetchall()
        return [recall.format_recall_block(result), tool("search", query=secret), tool("read", id="b"),
                tool("list", about=secret), tool("list_beliefs"), tool("list_entities"), str(lead.metadata),
                str(history[now][2]), str(weekly), changes.read_changes_note(tenant_id="default", thread_id="chat")[0],
                str(transcript_recall.search_transcripts(secret, tenant_id="default", db_path=sessions_db)),
                str(own_chats.read_chat("chat", manager)), str(own_chats.list_chats(manager))]

    original = outputs()
    for i, text in enumerate(original):
        assert secret in text, (i, text)
    with sharing("closed"):
        assert outputs() == original
    assert secret in str(_lines(db, "default"))
    db.execute("UPDATE episodes SET local_model='local' WHERE id='b'")
    db.execute("UPDATE entities SET metadata_json=? WHERE id='x'", (MARK,))
    db.execute("UPDATE beliefs SET metadata_json=? WHERE id IN (?,?)", (MARK, old, other))
    db.commit()
    assert secret not in str(_lines(db, "default"))
    assert outputs() == original
    monkeypatch.setattr(state_backend, "is_state_primary", lambda: pytest.fail("mirror read"))
    with sharing("closed"):
        cut = outputs()
        assert secret not in str(cut)
        assert "Lisbon" in cut[4] and "Public" in cut[5] and '"belief_count": 1' in cut[5]
        assert secret not in recall.format_recall_block(recall.recall(secret, tenant_id="default", conn=db))
        used = "SELECT access_count FROM main.beliefs WHERE id=?"
        before = db.execute(used, (now,)).fetchone()[0] or 0
        recall.recall("Lisbon", tenant_id="default")
        assert db.execute(used, (now,)).fetchone()[0] == before + 1  # a closed search counts its uses too
    assert db.execute("SELECT count(*) FROM episodes").fetchone()[0] == 2


@pytest.mark.parametrize("secret", WORDS)
def test_lesson(monkeypatch, secret):
    data = {"agents": {}}
    monkeypatch.setattr(si, "_load_agent_evolution", lambda space: data)
    monkeypatch.setattr(si, "_update_soul", lambda space, change: change(data))
    monkeypatch.setattr(si, "_migrate_legacy_evolution_if_present", lambda: None)
    monkeypatch.setattr(si, "self_improvement_enabled", lambda: True)
    monkeypatch.setattr(si, "_soul_requires_confirm", lambda: False)
    monkeypatch.setattr(si, "get_self_improvement", lambda: NS(_enabled=True))

    async def teach(*args):
        return NS(content="NEW: " + secret)

    monkeypatch.setattr(si, "read_turn", teach)
    assert si.apply_agent_mutation("supervisor", "Prefer short sentences.")
    asyncio.run(si.analyze_and_apply_chat_turn(user_message="Correct this", success=True, local_model="home:test",
                                               signal=NS(kind="feedback", evidence="Correct this")))
    assert secret in si.space_lessons_note("default")
    with sharing("closed"):
        assert secret not in si.space_lessons_note("default")
        assert si._held_lessons("supervisor", "default") == ["Prefer short sentences."]


def test_weekly_prompt(topics):
    def block():
        result = recall.recall("ShipX platform phases", conn=topics.db, tenant_id="default", local_only=True)
        return recall.format_recall_block(result)

    assert "ShipX delivery" in block()
    topics.db.execute("UPDATE memory_summaries SET metadata_json=? WHERE id='s0'", (MARK,))
    with sharing("closed"):
        assert "ShipX delivery" not in block()
    assert "ShipX delivery" in block()


def test_indirect_rows(mem):
    db = mem.db
    db.execute("INSERT INTO entities(id,name,type,metadata_json) VALUES ('x','Orchid','person',?)", (MARK,))
    db.execute("INSERT INTO entities(id,name,type,aliases_json) VALUES ('y','Y','person',?)",
               (json.dumps(["x", "Orchid", "Public"]),))
    link = _fact(db, "knows", "x", tenant="default")
    db.execute("INSERT INTO memory_changes(id,kind,subject,predicate,old_belief_id,created_at) "
               "VALUES ('c','update','user','knows',?,1)", (link,))
    db.commit()

    def read():
        with closing(open_reader(primary_memory_db())) as reader:
            aliases = reader.execute("SELECT aliases_json FROM entities WHERE id='y'").fetchone()[0]
            return json.loads(aliases), reader.execute("SELECT count(*) FROM beliefs").fetchone()[0], changes.open_changes(
                tenant_id="default")

    aliases, count, changed = read()
    assert "Orchid" in aliases and count == 1 and changed
    with sharing("closed"):
        assert read() == (["Public"], 0, [])


def _opens(text, owner=""):
    if isinstance(text, str):
        text = ast.parse(text)
    if isinstance(text, (ast.FunctionDef, ast.AsyncFunctionDef)):
        owner = text.name
    if isinstance(text, ast.Call) and ast.unparse(text.func).split(".")[-1] in {"connect", "connect_read_only", "_open"}:
        yield owner
    for node in ast.iter_child_nodes(text):
        yield from _opens(node, owner)


def test_model_readers_use_one_opener():
    root = Path(local_sharing.__file__).parents[1]
    allowed = {
        "changes": ["mark_noted", "_open", "decide_change", "decide_change"],  # schema and decision writes
        "episode_read": ["preview_episode", "read_episode"],  # _open delegates to open_reader
        "profile": ["_open", "get_about", "set_about", "_set_member_about"],  # person-authored only
        "self_improvement": ["read"],  # delayed local refinement
        "memory": ["_fact_people", "_purge_connection",  # invalidation authority and confirmed purge
                   "_mem_merge_entities", "_mem_link_entities", "_mem_link_entities", "_mem_delete_entity",
                   "_memory_store_sync", "_memory_store_sync"],  # confirmed writes and ops
    }
    assert list(_opens("def new(): return sqlite3.connect(path)")) == ["new"]
    modules = ["memory/" + n for n in ("recall", "episode_read", "memory_list", "changes", "transcript_recall",
                                       "profile", "profile_suggestions", "federated_search")]
    for name in modules + ["agent/tool_builtins/memory", "tools/own_chats", "skills/self_improvement"]:
        path = root / (name + ".py")
        assert list(_opens(path.read_text(encoding="utf-8"))) == allowed.get(path.stem, []), name
