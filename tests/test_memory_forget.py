"""Forgetting holds (plan U1, ``kazma_core/memory/forget.py``).

"Nothing lost" protects memories from accidents. A user who takes one back has
decided otherwise, and the paths that rebuild memory must not bring it back:
turn reconcile writes an episode for every stored turn without one, the
recovery pass refills an episode whose text is gone, the legacy restore puts
stranded copies back, and the past-chats search reads the chat store itself.
Each is run here after a forget, and each check has a negative control that
shows the path WOULD have brought the memory back without the ledger.

The last test holds the source: every product site that inserts an episode is
declared, and the ones that write live memory consult the ledger.
"""

from __future__ import annotations

import ast
import json
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from kazma_core.memory import forget, turn_reconcile
from kazma_core.memory.schema_v2 import ensure_primary_schema

REPO = Path(__file__).resolve().parents[1]

WORK_Q = "where do I work these days"
COLOUR_Q = "what is my favourite colour"
OFFICE_Q = "which city is the office in"


@pytest.fixture()
def mem(tmp_path, monkeypatch):
    from kazma_core.memory import dual_write

    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("KAZMA_MEMORY_STATE_DB", str(tmp_path / "memory_state.db"))
    monkeypatch.setenv("KAZMA_MEMORY_OPS_DB", str(tmp_path / "memory_ops.db"))
    monkeypatch.setattr("kazma_core.memory.embedder.get_embedder", lambda: None)
    monkeypatch.setattr("kazma_core.memory.embedder.encode_text_to_blob", lambda text: None)
    db = sqlite3.connect(str(tmp_path / "memory_state.db"))
    db.row_factory = sqlite3.Row
    ensure_primary_schema(db)
    dual_write._reset_mirror()
    yield SimpleNamespace(dir=tmp_path, db=db)
    dual_write._reset_mirror()
    db.close()


def _iso(days_ago: float) -> str:
    return datetime.fromtimestamp(time.time() - days_ago * 86400, UTC).isoformat()


def _u(text, ts=None):
    return {"role": "user", "content": text, **({"ts": ts} if ts else {})}


def _a(text):
    return {"role": "assistant", "content": text}


def _chat(mem, *, session="s1", thread="th1"):
    """One web chat (two keys), three settled turns, a title that says nothing."""
    from kazma_ui.session_manager import ChatSession, SessionManager

    store = SessionManager(db_path=str(mem.dir / "chat_sessions.db"))
    try:
        store.put(ChatSession(
            session_id=session, tenant_id="default", thread_id=thread, title="Notes",
            messages=[
                _u(WORK_Q, _iso(40)), _a("At Acme, in Lisbon."),
                _u(COLOUR_Q, _iso(40)), _a("Teal."),
                _u(OFFICE_Q, _iso(39)), _a("Lisbon."),
            ],
        ))
    finally:
        store.close()


def _live_turn(turn=1, question=WORK_Q, answer="At Acme, in Lisbon.", key="th1"):
    """What the live path writes when the turn closes: the thread key."""
    from kazma_core.memory.dual_write import mirror_episode

    return mirror_episode(session_id=key, turn_number=turn, user_text=question,
                          assistant_text=answer, created_at=time.time() - 40 * 86400)


def _texts(mem, question):
    return [r[0] for r in mem.db.execute(
        "SELECT tier FROM episodes WHERE user_text = ?", (question,))]


def _reconcile(mem):
    return turn_reconcile._reconcile(mem.db, ("", ""), time.monotonic() + 60, time.time())


# ── The memory itself ──────────────────────────────────────────────────────


def test_a_forgotten_memory_is_not_recalled_and_keeps_nothing(mem):
    from kazma_core.memory.recall import recall

    _chat(mem)
    eid = _live_turn()
    found = recall(WORK_Q, conn=mem.db, tenant_id="default", local_only=True)
    assert eid in {h.id for h in found.episodes}  # negative control: recalled before

    out = forget.forget_episode(eid, tenant_id="default")
    assert out["ok"] and out["copies"] == 1

    after = recall(WORK_Q, conn=mem.db, tenant_id="default", local_only=True)
    assert eid not in {h.id for h in after.episodes}
    row = mem.db.execute(
        "SELECT user_text, assistant_text, summary_text, embedding, tier, metadata_json "
        "FROM episodes WHERE id = ?", (eid,)).fetchone()
    assert (row[0], row[1], row[2], row[3], row[4]) == ("", "", "", None, forget.FORGOTTEN_TIER)
    assert "Acme" not in row[5] and WORK_Q not in row[5]


def test_every_copy_of_the_turn_goes(mem):
    """The live write uses the thread key, turn reconcile the session's."""
    _chat(mem)
    first = _live_turn(key="th1")
    second = _live_turn(key="s1")
    assert first != second
    out = forget.forget_episode(first, tenant_id="default")
    assert out["copies"] == 2
    assert _texts(mem, WORK_Q) == []


def test_another_tenant_cannot_forget_it(mem):
    _chat(mem)
    eid = _live_turn()
    assert forget.forget_episode(eid, tenant_id="alpha") == {"ok": False, "error": "not_found"}
    assert _texts(mem, WORK_Q) == ["working"]  # the live write's tier, untouched


def test_the_facts_a_forgotten_turn_produced_lose_their_value(mem):
    from kazma_core.memory.belief_mutation import mutate_belief

    _chat(mem)
    eid = _live_turn()
    work = mutate_belief(mem.db, "user", "works_at", "acme", predicate_type="functional",
                         source_session="th1", source_turn=1, extraction_method="user_explicit")["belief_id"]
    colour = mutate_belief(mem.db, "user", "favourite_colour", "teal", predicate_type="functional",
                           source_session="th1", source_turn=2, extraction_method="user_explicit")["belief_id"]

    assert forget.forget_episode(eid, tenant_id="default")["facts_forgotten"] == 1
    facts = {r[0]: r for r in mem.db.execute(
        "SELECT id, subject, predicate, object, invalidated_at, metadata_json FROM beliefs")}
    # Nothing readable is kept: subject and predicate go with the value
    # (the memory framework audit's F5, 2026-11-21).
    assert facts[work][1:4] == ("", "", "") and facts[work][4] is not None
    assert "forgotten" in json.loads(facts[work][5])
    assert facts[colour][1:4] == ("user", "favourite_colour", "teal") and facts[colour][4] is None


def test_forgetting_again_finishes_a_forget_cut_short(mem):
    """``invalidate_belief`` commits as it goes: a forget can stop with the
    episode done and a fact not. Asking again finishes it."""
    from kazma_core.memory.belief_mutation import mutate_belief

    _chat(mem)
    eid = _live_turn()
    forget.forget_episode(eid, tenant_id="default")
    late = mutate_belief(mem.db, "user", "employer_city", "lisbon", predicate_type="functional",
                         source_session="th1", source_turn=1, extraction_method="llm_inferred")["belief_id"]

    again = forget.forget_episode(eid, tenant_id="default")
    assert again["already"] and again["facts_forgotten"] == 1
    row = mem.db.execute("SELECT subject, predicate, object FROM beliefs WHERE id = ?", (late,)).fetchone()
    assert tuple(row) == ("", "", "")


# ── The paths that rebuild memory ─────────────────────────────────────────


def test_turn_reconcile_does_not_bring_it_back(mem):
    """The live path wrote the turn under the session id; reconcile writes
    under the thread id -- a different episode id, which the tombstone cannot
    hold. The ledger, written under every key of the chat, does."""
    _chat(mem)
    forget.forget_episode(_live_turn(key="s1"), tenant_id="default")
    report = _reconcile(mem)
    assert report["turns_written"] == 2  # turns 2 and 3, never turn 1
    assert _texts(mem, WORK_Q) == []
    assert _texts(mem, COLOUR_Q) == ["episodic"]


def test_turn_reconcile_would_have_without_the_ledger(mem):
    """Negative control: the tombstone alone does not hold the turn."""
    _chat(mem)
    forget.forget_episode(_live_turn(key="s1"), tenant_id="default")
    mem.db.execute("DELETE FROM memory_forgotten")
    mem.db.execute("DELETE FROM memory_forget_applied")  # no ledger or evidence it needs recovery
    mem.db.commit()
    _reconcile(mem)
    assert _texts(mem, WORK_Q) == ["episodic"]


def test_the_same_question_asked_again_later_is_remembered(mem):
    """The writer is told how many times the chat asked it (the live path
    counts the conversation, reconcile the stored chat): asked twice, one
    forgotten, the second is written. Told nothing, a question the ledger
    holds anywhere in the chat is refused (its number may be another list's)."""
    from kazma_core.memory.dual_write import mirror_episode

    _chat(mem)
    forget.forget_episode(_live_turn(turn=1), tenant_id="default")
    assert _live_turn(turn=4) is None
    assert mirror_episode(session_id="th1", turn_number=4, user_text=WORK_Q, assistant_text="At Acme, in Lisbon.",
                          created_at=time.time() - 40 * 86400, asked=2) is not None
    assert _texts(mem, WORK_Q) == ["working"]


def test_recovery_never_refills_a_forgotten_memory(mem):
    from kazma_core.memory.rehydrate import ERASED_SQL

    _chat(mem)
    eid = _live_turn()
    forget.forget_episode(eid, tenant_id="default")
    # Negative control: an erased row (the old archive rule's NULL pair) is picked.
    mem.db.execute(
        "INSERT INTO episodes (id, tenant_id, session_id, turn_number, user_text, assistant_text, "
        "tier, created_at) VALUES ('e_erased', 'default', 'th9', 1, NULL, NULL, 'archived', 1.0)")
    mem.db.commit()
    picked = {r[0] for r in mem.db.execute(f"SELECT id FROM episodes WHERE {ERASED_SQL}")}
    assert "e_erased" in picked and eid not in picked
    # Even if a tombstone ever held NULL text, its tier keeps it out.
    mem.db.execute("UPDATE episodes SET user_text = NULL, assistant_text = NULL WHERE id = ?", (eid,))
    assert eid not in {r[0] for r in mem.db.execute(f"SELECT id FROM episodes WHERE {ERASED_SQL}")}


def _legacy_copy(mem, question):
    """A stranded copy of the turn in the 2026-08-02 legacy table."""
    from kazma_core.memory.legacy_tables import LEGACY_EPISODE_TABLE

    cols = [r[1] for r in mem.db.execute("PRAGMA table_info(episodes)")]
    mem.db.execute(f"CREATE TABLE {LEGACY_EPISODE_TABLE} AS SELECT * FROM episodes WHERE 0")
    mem.db.execute(f"ALTER TABLE {LEGACY_EPISODE_TABLE} ADD COLUMN archived_at REAL")
    values = {c: None for c in cols}
    values.update(id="legacy-1", tenant_id="default", session_id="th1", turn_number=1,
                  user_text=question, assistant_text="At Acme, in Lisbon.", tier="archived",
                  created_at=1.0, metadata_json="{}", structural_importance=1)
    mem.db.execute(
        f"INSERT INTO {LEGACY_EPISODE_TABLE} ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
        list(values.values()))
    mem.db.commit()


def test_a_stranded_copy_of_a_forgotten_turn_stays_stranded(mem):
    from kazma_core.memory.legacy_tables import restore_legacy_episode_archive

    _chat(mem)
    forget.forget_episode(_live_turn(), tenant_id="default")
    _legacy_copy(mem, WORK_Q)
    report = restore_legacy_episode_archive(mem.db)
    assert report["forgotten"] == 1 and report["restored"] == 0
    assert _texts(mem, WORK_Q) == []


def test_the_legacy_restore_would_have_without_the_ledger(mem):
    """Negative control: the forgotten row's text is gone, so nothing but the
    ledger tells the restore the turn is held."""
    from kazma_core.memory.legacy_tables import restore_legacy_episode_archive

    _chat(mem)
    forget.forget_episode(_live_turn(), tenant_id="default")
    mem.db.execute("DELETE FROM memory_forgotten")
    mem.db.execute("DELETE FROM memory_forget_applied")  # no ledger or evidence it needs recovery
    mem.db.commit()
    _legacy_copy(mem, WORK_Q)
    assert restore_legacy_episode_archive(mem.db)["restored"] == 1


@pytest.mark.parametrize(("first", "later"), [("sapphire", "orchard"), ("ياقوت", "بستان")])
@pytest.mark.parametrize("case", ["episode", "mentions", "copied", "empty", "damaged", "safe", "trimmed", "copy_only"])
def test_transcript_titles(mem, monkeypatch, caplog, first, later, case):
    from kazma_core.memory.transcript_recall import format_transcript_block, search_transcripts
    from kazma_ui.session_manager import ChatSession, SessionManager

    def search(word):
        return search_transcripts(word, tenant_id="default")

    path = mem.dir / "chat_sessions.db"
    store = SessionManager(db_path=str(path))
    try:
        chat = ChatSession(session_id="s1", tenant_id="default", thread_id="th1",
                           messages=[_u(first, _iso(40)), _a("ok")])
        store.put(chat)
        assert chat.title == first
        if case in ("empty", "damaged"):
            other = ChatSession(session_id="s2", tenant_id="default", thread_id="th2",
                                messages=[_u(first), _a("ok"), _u(later)])
            store.put(other)
            other.trim_messages(max_messages=1)
            store.put(other)
            assert first not in str(other.messages)
        else:
            chat.messages.extend([_u(later, _iso(1)), _a("ok")])
            if case in ("trimmed", "copy_only"):
                chat.messages = [{**chat.messages[-2], "turn_uid": "later"}, _a("ok")]
            if case == "safe":
                chat.messages.append(_u([{"type": "text", "text": later + "\n" + later * 20}]))
                chat.title = ChatSession(session_id="tmp", messages=[_u("/long on"), chat.messages[-1]]).auto_title()
            store.put(chat)
    finally:
        store.close()
    assert search(first)
    if case == "damaged":
        db = sqlite3.connect(path)
        try:
            with db:
                db.execute("UPDATE sessions SET messages = ? WHERE session_id = 's1'", ("[" + first,))
        finally:
            db.close()
        caplog.clear()
    elif case in ("copied", "copy_only"):
        monkeypatch.setattr("kazma_core.spaces.threads.copied_threads", lambda: {"th1": time.time() - 864000})
    else:
        eid = _live_turn(question=first)
        if case == "mentions":
            forget.forget_mentions(first, tenant_id="default")
        else:
            assert forget.forget_episode(eid, tenant_id="default")["ok"]
    if case in ("empty", "damaged"):
        assert [h["session_id"] for h in search(first)] == ["s2"]
        if case == "damaged":
            warnings = [r for r in caplog.records if r.name.endswith("transcript_recall")]
            assert len(warnings) == 1 and warnings[0].levelname == "WARNING"
            assert first not in caplog.text and "JSONDecodeError" in caplog.text and "s1" in caplog.text
        return
    assert not search(first)
    hits = search(later)
    assert len(hits) == 1 and later in hits[0]["snippet"]
    assert hits[0]["title"] == (chat.title if case == "safe" else "(untitled session)")
    assert first not in str(hits) + format_transcript_block(hits)


@pytest.mark.parametrize(("lang", "first", "later"), [("en", "sapphire", "orchard"), ("ar", "ياقوت", "بستان")])
@pytest.mark.parametrize("case", ["step", "grown", "nested", "ids", "legacy", "retained", "renamed"])
def test_fork_or_tool(mem, monkeypatch, lang, first, later, case):
    import asyncio

    from kazma_core.agent.tool_builtins.system import register_system_tools
    from kazma_core.agent.tool_registry import LocalToolRegistry
    from kazma_core.memory.dual_write import mirror_episode
    from kazma_core.memory.transcript_recall import search_transcripts
    from kazma_core.tools import own_chats
    from kazma_ui.session_manager import ChatSession, SessionManager
    from kazma_ui.thread_rewind import _fork_title

    store = SessionManager(db_path=str(mem.dir / "chat_sessions.db"))
    monkeypatch.setattr("kazma_ui.session_manager.get_session_manager", lambda: store)
    uid = {} if case in ("legacy", "nested", "retained", "renamed") else {"turn_uid": "old"}
    try:
        rows = [{**_u(first), **uid}, _a("SECRET"), {**_u(later), "turn_uid": "new"}]
        chat = ChatSession(session_id="original", thread_id="original", tenant_id="default", messages=rows)
        store.put(chat)
        if case in ("step", "grown", "nested", "retained", "renamed"):
            title = _fork_title("original", 2, lang)
            copied = rows if case in ("retained", "renamed") else rows[2:]
            if case == "renamed":
                title += " - work"
            key = "fork-test" if case == "renamed" else "fork"
            chat = ChatSession(session_id=key, thread_id=key, tenant_id="default",
                               title=title, messages=copied)
            store.put(chat)
            if case == "grown":
                chat.messages = rows + [_u(later), _a("ok")] * 100
                chat.trim_messages()
            if case == "nested":
                chat.title = _fork_title(chat.thread_id, 3, lang)
            store.put(chat)
            assert len(search_transcripts(first, tenant_id="default")) == 2
        eid = mirror_episode(session_id="original", turn_number=1, user_text=first, assistant_text="SECRET",
                             created_at=time.time() - 86400, metadata=uid)
        assert forget.forget_episode(eid, tenant_id="default")["ok"]
        assert not search_transcripts(first, tenant_id="default")
        read = own_chats.read_chat(chat.session_id, store)
        assert read["ok"] and later in read["text"]
        assert "SECRET" not in str(read)
        assert first not in str(read) + str(own_chats.list_chats(store))
        assert not own_chats.read_chat(first, store)["ok"]
        assert not own_chats.read_chat(first[:3], store)["ok"]
        registry = LocalToolRegistry()
        register_system_tools(registry)
        tool = registry._tools["read_my_chats"].func
        opened = asyncio.run(tool(chat=chat.session_id))
        missing = asyncio.run(tool(chat=first))
        assert later in opened and '"ok": false' in missing
        output = opened + missing + asyncio.run(tool())
        assert first not in output and "SECRET" not in output
        if case == "retained":
            # Same wording in an unrelated chat or a new identified turn stays readable.
            for key, question in [("other", _u(first)), ("fork-new", {**_u(first), "turn_uid": "distinct"})]:
                store.put(ChatSession(session_id=key, thread_id=key, tenant_id="default", messages=[question]))
                assert first in own_chats.read_chat(key, store)["text"]
            found = {hit["session_id"] for hit in search_transcripts(first, tenant_id="default")}
            assert found == {"other", "fork-new"}
            monkeypatch.setattr("kazma_core.memory.tenant_view.spaces_enforced", lambda: True)
            _, own, _ = forget.forgotten_uids_in_chat("default", [key])
            _, other, _ = forget.forgotten_uids_in_chat("another-space", [key])
            assert forget.question_sha(first) in own and not other
        if case == "step":
            store.put(ChatSession(session_id="safe", thread_id="safe", tenant_id="default", messages=[_u(later)]))
            safe = _fork_title("safe", 1, lang)
            store.put(ChatSession(session_id="after", thread_id="after", tenant_id="default",
                                  messages=[_u(later)], title=safe))
            assert own_chats.read_chat(safe, store)["id"] == "after"
            assert safe in [h["title"] for h in search_transcripts(later, tenant_id="default", limit=8)]
    finally:
        store.close()


@pytest.mark.parametrize("word", ["orchard", "بستان"])
def test_odd_rows(mem, word):
    from kazma_core.memory.transcript_recall import _Reader
    from kazma_ui.session_manager import ChatSession

    assert not ChatSession(session_id="s", messages=[{**_u(word), "steer": True}]).auto_title()
    hit = _Reader([word], "default").hit({"session_id": "s", "score": 1,
        "messages": json.dumps([None, "junk", {"content": "junk"}, _u(word + " " + word)], ensure_ascii=False)})
    assert hit and hit["score"] == 1 and "junk" not in hit["snippet"]


@pytest.mark.parametrize(("first", "later"), [("sapphire", "orchard"), ("ياقوت", "بستان")])
def test_hidden_title_cannot_outrank_a_better_match(mem, first, later):
    from kazma_core.memory.transcript_recall import search_transcripts
    from kazma_ui.session_manager import ChatSession, SessionManager

    store = SessionManager(db_path=str(mem.dir / "chat_sessions.db"))
    try:
        store.put(ChatSession(session_id="s1", tenant_id="default", thread_id="th1", title=later,
                              messages=[_u(first), _u(later + " 123")]))
        store.put(ChatSession(session_id="s2", tenant_id="default", thread_id="th2", title="Notes",
                              messages=[_u(f"{later} {later}")]))
    finally:
        store.close()
    assert forget.forget_episode(_live_turn(question=first), tenant_id="default")["ok"]
    assert [h["session_id"] for h in search_transcripts(later, tenant_id="default", limit=1)] == ["s2"]


def test_past_chats_search_leaves_a_forgotten_turn_out(mem):
    from kazma_core.memory.transcript_recall import search_transcripts

    _chat(mem)
    eid = _live_turn()
    assert search_transcripts(WORK_Q, tenant_id="default")  # negative control: found before
    forget.forget_episode(eid, tenant_id="default")
    assert search_transcripts(WORK_Q, tenant_id="default") == []
    hits = search_transcripts(COLOUR_Q, tenant_id="default")
    assert hits and "Acme" not in hits[0]["snippet"]


# ── A chat kept out of memory ─────────────────────────────────────────────


def test_a_chat_kept_out_is_neither_written_nor_searched(mem):
    from kazma_core.memory.transcript_recall import search_transcripts

    _chat(mem)
    out = forget.set_chat_remembered("s1", False, tenant_id="default")
    assert out["ok"] and set(out["chat_keys"]) == {"s1", "th1"}
    assert not forget.chat_remembered("th1", tenant_id="default")

    assert _live_turn() is None  # the writer refuses, under either key
    assert _live_turn(key="s1") is None
    assert _reconcile(mem)["turns_written"] == 0
    assert search_transcripts(COLOUR_Q, tenant_id="default") == []

    # Let back in (the negative control): the next turn is remembered again.
    forget.set_chat_remembered("th1", True, tenant_id="default")
    assert forget.chat_remembered("s1", tenant_id="default")
    assert _live_turn() is not None
    assert search_transcripts(COLOUR_Q, tenant_id="default")


def test_a_chat_kept_out_before_its_first_message_stays_out(mem):
    """Kept out while the chat store holds no copy of the chat -- a web
    chat's thread id does not exist before its first message -- the ledger
    row names the session id alone, and the live path and turn reconcile
    write under the thread id. Live 2026-10-02 such a chat reached memory,
    facts and all."""
    out = forget.set_chat_remembered("s1", False, tenant_id="default")
    assert out["chat_keys"] == ["s1"]  # nothing stored yet: the session id alone
    _chat(mem)  # the first message: the chat now has its thread id too
    assert _live_turn() is None  # the thread key
    assert _reconcile(mem)["turns_written"] == 0
    assert mem.db.execute("SELECT COUNT(*) FROM episodes").fetchone()[0] == 0
    assert mem.db.execute("SELECT COUNT(*) FROM beliefs").fetchone()[0] == 0


def test_asking_the_ledger_for_the_writers_key_alone_let_it_in(mem, monkeypatch):
    """Negative control: the ledger asked for the key the writer held (the
    code until 2026-10-02) -- the kept-out chat reaches memory."""
    forget.set_chat_remembered("s1", False, tenant_id="default")
    _chat(mem)
    monkeypatch.setattr(forget, "chat_keys", lambda key, **_: [key] if key else [])
    assert _reconcile(mem)["turns_written"] == 3


def test_a_chat_kept_out_gives_the_post_turn_worker_nothing(mem):
    from kazma_core.memory import consolidator

    _chat(mem)
    forget.set_chat_remembered("s1", False, tenant_id="default")
    messages = [_u("my name is Dana"), _a("Nice to meet you, Dana.")]
    assert consolidator._run_turn_memory(messages, session_id="th1", turn=1) is True
    assert mem.db.execute("SELECT COUNT(*) FROM episodes").fetchone()[0] == 0
    assert mem.db.execute("SELECT COUNT(*) FROM beliefs").fetchone()[0] == 0


def test_chat_apps_turn_a_chats_memory_off_and_on(mem):
    """``/memory off`` / ``/memory on`` through the gateway's slash resolver."""
    from kazma_gateway.slash_commands import resolve_slash_command

    _chat(mem)
    _live_turn()
    ctx = {"thread_id": "th1", "memory_tenant": "default", "memory_count": 1}
    # It asks first (Memory audit M36); nothing changes until confirmed.
    ask = resolve_slash_command("/memory off", context=ctx)
    assert "/memory off confirm" in ask and forget.chat_remembered("s1", tenant_id="default")
    off = resolve_slash_command("/memory off confirm", context=ctx)
    assert "won't remember" in off and "Forgot 1 memory" in off
    assert not forget.chat_remembered("s1", tenant_id="default")
    assert _live_turn(turn=2, question=COLOUR_Q, answer="Teal.") is None
    assert "not remembered" in resolve_slash_command("/memory", context=ctx)

    assert "remembers this chat again" in resolve_slash_command("/memory on", context=ctx)
    # A turn after "/memory on" is a new turn, with its own id: written. The
    # stored turn 2 it repeats was forgotten with the chat's past.
    from kazma_core.memory.dual_write import mirror_episode

    assert mirror_episode(session_id="th1", turn_number=2, user_text=COLOUR_Q, assistant_text="Teal.",
                          metadata={forget.TURN_UID: "uid-after-on"}) is not None
    assert _live_turn(turn=2, question=COLOUR_Q, answer="Teal.") is None
    assert "is remembered" in resolve_slash_command("/memory", context=ctx)


def test_forget_past_forgets_what_the_chat_left(mem):
    _chat(mem)
    _live_turn(turn=1)
    _live_turn(turn=2, question=COLOUR_Q, answer="Teal.")
    out = forget.forget_chat("s1", tenant_id="default")
    assert out["forgotten"] == 2
    assert mem.db.execute(
        "SELECT COUNT(*) FROM episodes WHERE tier != ?", (forget.FORGOTTEN_TIER,)).fetchone()[0] == 0


# ── The source: every episode insert is declared ──────────────────────────

#: (file, innermost function) -> why a forgotten memory cannot come back through it.
EPISODE_INSERTS = {
    ("kazma-core/kazma_core/memory/dual_write.py", "write_episode"):
        "the one writer: asks the ledger before it writes anything",
    ("kazma-core/kazma_core/memory/swarm_bridge.py", "_insert_episode"):
        "asks the ledger first; its embedding update skips a tombstone",
    ("kazma-core/kazma_core/memory/legacy_tables.py", "restore_legacy_episode_archive"):
        "asks the ledger for every stranded row (_forgotten)",
    ("kazma-core/kazma_core/memory/backfill_v2.py", "_backfill_memories_to_episodes"):
        "the one-off V1 migration: stable ids from the legacy row, and a forgotten "
        "memory keeps its id, so INSERT OR IGNORE leaves the tombstone as it is",
    ("kazma-core/kazma_core/memory/eval_golden.py", "_seed_episode"):
        "the golden eval's private database",
    ("kazma-core/kazma_core/memory/benchmark.py", "_seed"):
        "the benchmark's private database",
    ("kazma-core/kazma_core/memory/benchmark.py", "_seed_speakers"):
        "the speakers benchmark's private database (Spaces S1-11)",
}
#: The writers of live memory: each asks the ledger.
_LEDGER_CHECKS = {"refuses_write", "_forgotten"}
_LIVE_WRITERS = {
    ("kazma-core/kazma_core/memory/dual_write.py", "write_episode"),
    ("kazma-core/kazma_core/memory/swarm_bridge.py", "_insert_episode"),
    ("kazma-core/kazma_core/memory/legacy_tables.py", "restore_legacy_episode_archive"),
}


def _episode_inserts(sources: dict[str, str]) -> dict[tuple[str, str], ast.AST]:
    """(file, innermost function) -> that function, for every SQL string that
    inserts into ``episodes``."""
    import re

    pattern = re.compile(r"INSERT\s+(OR\s+\w+\s+)?INTO\s+episodes\b", re.IGNORECASE)
    found: dict[tuple[str, str], ast.AST] = {}
    for rel, text in sources.items():
        tree = ast.parse(text)

        def visit(node: ast.AST, fn: ast.AST | None, rel: str = rel) -> None:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    visit(child, child)
                    continue
                if (fn is not None and isinstance(child, ast.Constant)
                        and isinstance(child.value, str) and pattern.search(child.value)):
                    found[(rel, fn.name)] = fn
                visit(child, fn)

        visit(tree, None)
    return found


def _product_sources() -> dict[str, str]:
    out = {}
    for pkg in REPO.glob("kazma-*/kazma_*"):
        for path in pkg.rglob("*.py"):
            rel = path.relative_to(REPO).as_posix()
            if "/tests/" not in rel:
                out[rel] = path.read_text(encoding="utf-8", errors="replace")
    return out


def _calls(fn: ast.AST) -> set[str]:
    return {
        n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
        for n in ast.walk(fn) if isinstance(n, ast.Call)
    }


def test_every_episode_insert_is_declared_and_live_writers_ask_the_ledger():
    found = _episode_inserts(_product_sources())
    undeclared = sorted(set(found) - set(EPISODE_INSERTS))
    assert not undeclared, (
        "An episode is inserted where nothing says a forgotten memory cannot come "
        f"back through it (plan U1). Ask forget.refuses_write, or declare why not: {undeclared}"
    )
    assert set(EPISODE_INSERTS) <= set(found), "a declared insert site is gone"
    for key in _LIVE_WRITERS:
        assert _calls(found[key]) & _LEDGER_CHECKS, f"{key} writes live memory without the ledger"


def test_the_source_gate_sees_an_unchecked_writer():
    """Negative control: a new writer that inserts without asking the ledger."""
    rogue = {"kazma-core/kazma_core/memory/rogue.py": (
        "def write(conn, text):\n"
        "    conn.execute('INSERT OR IGNORE INTO episodes (id, user_text) VALUES (?, ?)', ('x', text))\n"
    )}
    found = _episode_inserts(rogue)
    assert set(found) == {("kazma-core/kazma_core/memory/rogue.py", "write")}
    assert not (_calls(found[("kazma-core/kazma_core/memory/rogue.py", "write")]) & _LEDGER_CHECKS)
