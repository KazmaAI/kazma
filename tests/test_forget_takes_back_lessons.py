"""Forgetting a turn takes back the lessons it taught (roadmap theme 5, 2026-11).

A lesson learned from a chat turn joins every later prompt (the Soul,
``skills/self_improvement``). Since FA-212 a lesson comes only from a turn
memory would keep, and it records the chat and turn it came from -- but
nothing read that back: a turn the user forgot afterwards kept teaching.
``forget_lessons_from`` takes those lessons out of the Soul and its history;
forgetting a turn (``forget_episode``, a rewind's too) and a chat
(``forget_chat``) call it. A lesson another turn also taught stays.

The forget without the call (the code before theme 5) is the negative control.
"""

from __future__ import annotations

import sqlite3
import time

import pytest

from kazma_core.memory.schema_v2 import ensure_primary_schema
from kazma_core.skills import self_improvement as si

KEY = "self_improvement.agent_evolution"
FIRST = "Answer travel questions with the local currency next to every price."
SECOND = "When asked for a schedule, give times in the user's own time zone."


@pytest.fixture()
def soul(tmp_path, monkeypatch):
    from kazma_core.config_store import get_config_store
    from kazma_core.memory import dual_write

    monkeypatch.setenv("KAZMA_SELF_IMPROVEMENT", "1")
    monkeypatch.setattr(si, "_soul_requires_confirm", lambda: False)
    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("KAZMA_MEMORY_STATE_DB", str(tmp_path / "memory_state.db"))
    monkeypatch.setenv("KAZMA_MEMORY_OPS_DB", str(tmp_path / "memory_ops.db"))
    monkeypatch.setattr("kazma_core.memory.embedder.get_embedder", lambda: None)
    monkeypatch.setattr("kazma_core.memory.embedder.encode_text_to_blob", lambda text: None)
    db = sqlite3.connect(str(tmp_path / "memory_state.db"))
    ensure_primary_schema(db)
    db.close()
    dual_write._reset_mirror()
    store = get_config_store()
    store.delete(KEY)
    yield
    store.delete(KEY)
    dual_write._reset_mirror()


def _teach(lesson: str, chat: str, turn: int) -> None:
    assert si.apply_agent_mutation(si._DEFAULT_AGENT_ID, lesson, source={"chat": chat, "turn": turn})


def _lessons() -> list[str]:
    return si._lessons(si._agent_evolution_block())[1]


def _memory_of(chat: str, turn: int) -> str:
    from kazma_core.memory.dual_write import mirror_episode

    eid = mirror_episode(session_id=chat, turn_number=turn, user_text=f"question {turn} of {chat}",
                         assistant_text="an answer", created_at=time.time() - 3600)
    assert eid
    return eid


def test_forgetting_a_turn_takes_back_its_lesson(soul):
    _teach(FIRST, "chat-a", 2)
    _teach(SECOND, "chat-b", 1)
    assert si.forget_lessons_from(["chat-a"], 2) == 1
    assert _lessons() == [SECOND]


def test_a_lesson_another_turn_also_taught_stays(soul):
    """Taught twice, it is in the Soul once (merged, decision 12) with two
    sources: forgetting one turn leaves the lesson the other taught."""
    _teach(FIRST, "chat-a", 2)
    _teach(FIRST, "chat-b", 5)
    assert _lessons() == [FIRST]
    assert si.forget_lessons_from(["chat-a"], 2) == 0
    assert _lessons() == [FIRST]
    assert si.forget_lessons_from(["chat-b"], 5) == 1
    assert _lessons() == []


MERGED = "Answer travel questions with the local currency and the euro next to every price."


def test_a_merged_lesson_goes_with_any_turn_it_came_from(soul):
    """A lesson rewritten to include an earlier one (the refiner's REPLACE)
    names both turns: forgetting the earlier turn takes the merged lesson
    back too, its words being partly that turn's."""
    _teach(FIRST, "chat-a", 2)
    assert si.apply_agent_mutation("supervisor", MERGED, source={"chat": "chat-b", "turn": 5}, replaces=FIRST)
    assert _lessons() == [MERGED]
    history = si._load_agent_evolution()["agents"]["supervisor"]["history"]
    assert history[-1]["also_from"] == [{"chat": "chat-a", "turn": 2}]
    assert si.forget_lessons_from(["chat-a"], 2) == 1
    assert _lessons() == []


def test_control_without_also_from_the_merged_lesson_outlives_the_turn(soul, monkeypatch):
    """Negative control: a merged entry with no ``also_from`` keeps the
    forgotten turn's words in every prompt."""
    _teach(FIRST, "chat-a", 2)
    assert si.apply_agent_mutation("supervisor", MERGED, source={"chat": "chat-b", "turn": 5}, replaces=FIRST)
    from kazma_core.config_store import get_config_store

    doc = si._load_agent_evolution()
    for h in doc["agents"]["supervisor"]["history"]:
        h.pop("also_from", None)
    get_config_store().set(si._AGENT_EVO_KEY, doc)
    assert si.forget_lessons_from(["chat-a"], 2) == 0
    assert _lessons() == [MERGED]


def test_forgetting_a_chat_takes_back_every_lesson_it_taught(soul):
    _teach(FIRST, "chat-a", 1)
    _teach(SECOND, "chat-a", 4)
    assert si.forget_lessons_from(["chat-a", "thread-of-chat-a"], None) == 2
    assert _lessons() == []


def test_the_real_forget_takes_it_back(soul):
    from kazma_core.memory import forget

    eid = _memory_of("th-lesson", 1)
    _teach(FIRST, "th-lesson", 1)
    _teach(SECOND, "th-other", 1)
    out = forget.forget_episode(eid, tenant_id="default", by="user")
    assert out["ok"] and out["lessons_removed"] == 1
    assert _lessons() == [SECOND]


def test_forgetting_the_chat_through_memory_takes_them_back(soul):
    from kazma_core.memory import forget

    _memory_of("th-chat", 1)
    _teach(FIRST, "th-chat", 1)
    _teach(SECOND, "th-chat", 3)  # a turn with no memory of its own
    out = forget.forget_chat("th-chat", tenant_id="default")
    assert out["ok"] and out["lessons_removed"] == 2
    assert _lessons() == []


def test_negative_control_the_old_forget_kept_the_lesson(soul, monkeypatch):
    from kazma_core.memory import forget

    monkeypatch.setattr(si, "forget_lessons_from", lambda *a, **k: 0)
    eid = _memory_of("th-old", 1)
    _teach(FIRST, "th-old", 1)
    forget.forget_episode(eid, tenant_id="default", by="user")
    assert _lessons() == [FIRST]


@pytest.mark.parametrize("kind", ["episode", "chat", "mention"])
@pytest.mark.parametrize("uid", ["", "unique-turn"])
@pytest.mark.parametrize("question", ["Remember saffron please", "تذكر الزعفران من فضلك"])
@pytest.mark.parametrize("during", [True, False, "rewrite", "combined"])
def test_only_remembered_turns_teach(soul, monkeypatch, kind, uid, question, during):
    import asyncio
    from types import SimpleNamespace

    from kazma_core.memory import forget
    from kazma_core.memory.dual_write import mirror_episode
    from kazma_core.skills.lesson_signal import LessonSignal

    eid = mirror_episode(session_id="tea", turn_number=1, user_text=question,
                         assistant_text="Done", metadata={"turn_uid": uid})
    assert eid
    results = []

    def remove():
        if kind == "episode":
            result = forget.forget_episode(eid, tenant_id="default", by="user")
        elif kind == "chat":
            result = forget.forget_chat("tea", tenant_id="default")
        else:
            result = forget.forget_mentions(question.split()[1], tenant_id="default")
        results.append(result["ok"])

    combined = during == "combined"
    if combined:
        _teach("Put the date on letters.", "date", 1)
        second = f"Always include recipients, subjects and {question.split()[1]} in printed letter headers."
        assert si.apply_agent_mutation(si._DEFAULT_AGENT_ID, second, source={"chat": "tea", "turn": 1, "turn_uid": uid})
    if during == "rewrite":
        assert si.apply_agent_mutation(si._DEFAULT_AGENT_ID, SECOND, source={"chat": "tea", "turn": 1, "turn_uid": uid})

    async def chat(messages):
        if during:
            await asyncio.to_thread(remove)
        if combined:
            return SimpleNamespace(content="REPLACE 1: " + second.replace("include", "include dates,"))
        return SimpleNamespace(content=("REPLACE 1: " if during == "rewrite" else "NEW: ") + FIRST)

    monkeypatch.setattr(si, "_llm_for_delta", lambda: SimpleNamespace(chat=chat))
    outcome = asyncio.run(si._learn_from_turn(
        question, "Done", session="new" if combined or during == "rewrite" else "tea", turn=1, tenant_id="default", turn_uid=uid,
        signal=LessonSignal("feedback", question)))
    if not during:
        assert _lessons() == [FIRST]
        remove()
    assert results == [True]
    assert _lessons() == (["Put the date on letters."] if combined else [])
    assert outcome["applied"] is (not during)


def test_independent_lesson_and_old_history(soul):
    assert si.apply_agent_mutation(si._DEFAULT_AGENT_ID, FIRST)
    def old(data):
        data["agents"][si._DEFAULT_AGENT_ID]["history"].extend([None, "old", []])
        return True
    si._update_soul(si.soul_space(None), old)
    assert not si.forget_lessons_from(["other"])
    for turn in range(1, 42):
        _teach(FIRST, "later", turn)
    si.forget_lessons_from(["later"])
    assert _lessons() == [FIRST]


def test_standing_lessons_keep_their_sources(soul):
    _teach(FIRST, "first", 1)
    for turn in range(1, 61):
        _teach(SECOND, "later", turn)
    _teach(SECOND, "later", 60)
    history = si._load_agent_evolution()["agents"]["supervisor"]["history"]
    assert len(history) <= 40
    sources = [s for h in history for s in [h["source"], *h.get("also_from", [])]]
    assert len(sources) == 61
    assert si.forget_lessons_from(["first"], 1) == 1
    assert si.forget_lessons_from(["later"], 1) == 0
    assert _lessons() == [SECOND]
    assert si.forget_lessons_from(["later"]) == 1


def test_unreadable_ledger_declines_quietly(soul, tmp_path, caplog):
    db = sqlite3.connect(str(tmp_path / "memory_state.db"))
    db.execute("ALTER TABLE memory_forgotten RENAME COLUMN question_sha TO unavailable")
    db.close()
    assert not si.apply_agent_mutation("supervisor", FIRST, source={"chat": "tea", "turn": 1},
                                       question="private-question")
    assert _lessons() == []
    assert "ledger" in caplog.text and "private-question" not in caplog.text


@pytest.mark.parametrize("replay", [False, True])
def test_ledger_only_turn_takes_back_its_lesson(soul, tmp_path, replay):
    from kazma_core.memory import forget, forget_journal

    _teach(FIRST, "brief", 1)
    if replay:
        entry = forget_journal.Entry(1, time.time(), "turn", "default", "brief", 1,
                                     forget.question_sha("please"), "", "", "")
        conn = sqlite3.connect(str(tmp_path / "memory_state.db"))
        try:
            forget.replay_turn(conn, entry)
        finally:
            conn.close()
    else:
        assert forget.keep_turn_out("brief", 1, "please", tenant_id="default")
    assert _lessons() == []
