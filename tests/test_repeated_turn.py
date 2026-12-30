"""Equal words at the end of a chat need not be the same turn."""

from __future__ import annotations

import asyncio
import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from kazma_core.agent.message_authors import author_of, others_as_data
from kazma_core.agent.source_grounding import with_source_grounding
from kazma_core.agent.turn_identity import open_turn, uid_of
from kazma_core.agent.turn_input import build_turn_messages
from kazma_core.spaces.scope import as_if_enforced, bind_scope

from tests.test_memory_one_sided_turn_author import KHALID, NOURA, TEAM, group  # noqa: F401


def _checkpoint(rows):
    snap = SimpleNamespace(values={"messages": rows})
    return SimpleNamespace(checkpointer=True, aget_state=AsyncMock(return_value=snap))


def test_unanswered_correction_belongs_to_each_speaker():
    text = "تصحيح، سالم مو علي"
    first = {"role": "user", "content": text, "author": "omar", "ts": "2026-12-29T12:00:00Z"}
    with as_if_enforced(), bind_scope("team", "reem"):
        rows = asyncio.run(build_turn_messages(_checkpoint([first]), {}, user_text=text, turn_uid="second"))
        assert open_turn({"messages": rows}) == "second"
        assert [(author_of(m), uid_of(m)) for m in rows] == [("omar", ""), ("reem", "second")]
        assert rows[0] == first and "ts" not in rows[1]
        sent = others_as_data(rows)
        assert 'source="member:omar"' in sent[0]["content"]
        assert sent[1]["content"] == text


# Previous and incoming IDs, speakers, expected user lines and everyday messages.
CASES = [
    ("a", "a", "omar", "omar", 1, ("When is lunch?", "وين نلتقي؟", "متى يبدأ الدرس؟", "Call me later.")),
    ("a", "b", "omar", "omar", 2, ("Any news?", "شصار؟", "هل وصل القطار؟", "Try again.")),
    ("a", "b", "omar", "reem", 2, ("I'm ready.", "أنا حاضر", "أوافق", "Count me in.")),
    ("", "", "omar", "omar", 1, ("Keep going.", "كمل", "تابع من فضلك", "One more.")),
    ("", "", "", "", 1, ("Thanks!", "مشكور", "شكرا لك", "Good morning.")),
    ("a", "a", "", "", 1, ("Is it open?", "فاتحين؟", "ما وقت الإغلاق؟", "Tomorrow?")),
    ("a", "b", "", "", 2, ("Save this.", "احفظ هالشي", "تذكر الموعد", "Next week.")),
    ("a", "a", "omar", "reem", 1, ("Yes.", "إي", "نعم", "All set.")),  # same ID keeps its original author
    ("", "b", "omar", "reem", 2, ("I'll drive.", "أنا بسوق")),
    ("a", "", "omar", "omar", 2, ("Check the time.", "كم الساعة؟")),
    ("", "", "omar", "reem", 2, ("I'm here.", "وصلت الحين")),
    ("", "", "", "reem", 2, ("أحتاج إلى مساعدة",)),
    ("", "", "omar", "", 2, ("وين الطلب؟",)),
]


@pytest.mark.parametrize("old,new,who,now,count,text", [
    (*case, text) for *case, examples in CASES for text in examples
])
def test_repeats_after_an_unanswered_message(old, new, who, now, count, text):
    first = {"role": "user", "content": text}
    if old:
        first["turn_uid"] = old
    if who:
        first["author"] = who
    with bind_scope("team", now) if now else nullcontext():
        rows = asyncio.run(build_turn_messages(None, {}, user_text=text, turn_uid=new, fallback_history=[first]))
        opened = open_turn({"messages": rows})
        if who == now:
            with as_if_enforced():
                sent = with_source_grounding(rows)
            assert [m["content"] for m in sent if m["role"] == "user"] == [text] * count
    assert [m["content"] for m in rows] == [text] * count
    assert opened and uid_of(rows[-1]) == opened
    if new:
        assert opened == new
    assert author_of(rows[0]) == who
    if count == 2:
        assert rows[0] == first and opened != old
        assert author_of(rows[1]) == now


def test_chat_app_retry_after_trim():
    from kazma_core.agent.turn_input import trim_messages_deterministic
    from kazma_gateway.agent_handler.graph import _rebuild_turn_messages

    question = {"role": "user", "content": "Coffee?"}
    trimmed = trim_messages_deterministic([{"role": "user", "content": "old " * 1000}, question], max_tokens=1)
    graph = _checkpoint(trimmed)
    named = dict(question, turn_uid="new")
    rows = asyncio.run(_rebuild_turn_messages(graph, {}, [question], "", "new"))
    assert rows == [question, named]
    assert asyncio.run(_rebuild_turn_messages(_checkpoint(rows), {}, [question], "", "new")) == rows


@pytest.mark.parametrize("legacy", [True, False])
def test_repeated_turns_are_saved_and_forgotten_independently(group, legacy):  # noqa: F811
    from kazma_core.memory import forget, turn_reconcile

    text = group.lang.unanswered
    first = {"role": "user", "content": text, "author": NOURA}
    if not legacy:
        first["turn_uid"] = "first"
    with bind_scope(TEAM, KHALID):
        rows = asyncio.run(build_turn_messages(None, {}, user_text=text, fallback_history=[first],
                                               turn_uid="second" if legacy else ""))
        second = open_turn({"messages": rows})
        assert second and second != "first"
        chat = dict(thread_id="shared", session_id="shared", tenant_id=TEAM, messages=rows,
                    updated_at="2026-12-01T12:00:00Z")
        assert turn_reconcile._reconcile_session(group.db, chat, 1_800_000_000, {}) == (2, 0)

        def held():
            return [(eid, forget.turn_uid_of(meta), json.loads(meta)["said_by"])
                    for eid, meta in group.db.execute(
                        "SELECT id, metadata_json FROM episodes WHERE user_text = ? ORDER BY turn_number", (text,))]

        earlier, later = held()
        assert earlier[1:] == (uid_of(first), NOURA) and later[1:] == (second, KHALID)
        assert forget.forget_episode(later[0], tenant_id=TEAM)["ok"]
        assert turn_reconcile._reconcile_session(group.db, chat, 1_800_000_000, {}) == (0, 0)
        assert held() == [earlier]
