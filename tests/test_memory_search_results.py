"""What the model can read from a fenced memory_search result."""

from __future__ import annotations

import asyncio
import json

import pytest
from kazma_core.agent.graph_helpers import truncate_tool_result
from kazma_core.agent.tool_builtins.memory import register_memory_tools
from kazma_core.agent.tool_registry import LocalToolRegistry
from kazma_core.memory import dual_write, episode_read, limits, recall
from kazma_core.memory.recall import RecallHit, RecallResult
from kazma_core.safety.prompt_fence import fence_spans
from kazma_core.summarizer import estimate_text_tokens

from tests.test_memory_tools_fenced import _no_models, mem  # noqa: F401


def _search(monkeypatch, result, question, limit=5):
    monkeypatch.setattr(recall, "recall", lambda *a, **kw: result)
    registry = LocalToolRegistry(include_builtins=False)
    register_memory_tools(registry)
    out = asyncio.run(registry.get_tool("memory_search").func(query=question, limit=limit))
    return truncate_tool_result(out, tool_name="memory_search")


def _list(text):
    (span,) = fence_spans(text)
    body = text[slice(*span[2:])]
    start = body.index("[")
    return body[:start], json.loads(body[start:])


def _turn(session, text, at, answer="", turn=1):
    eid = dual_write.mirror_episode(session_id=session, turn_number=turn, user_text=text,
                                    assistant_text=answer, created_at=at)
    assert eid
    return RecallHit(eid, text[:400], 1 / turn, metadata=recall._shown(text, answer, ""))


@pytest.mark.parametrize("arabic", [False, True])
@pytest.mark.parametrize("n", range(16))
def test_both_appointments_reach_the_reader(mem, monkeypatch, arabic, n):
    first, last, query, pad = (
        ("موعدي الاثنين", "التصحيح الأخير موعدي الخميس", "موعدي", "ملاحظات قديمة ")
        if arabic else ("Monday appointment", "Final correction my appointment is Thursday",
                        "appointment", "old notes ")
    )
    older = _turn("calendar", f"{first} {n}. " + pad * (3500 + n), 1750000000)
    later = _turn("calendar", f"{last} {n}.", 1750086400, turn=2)
    result = RecallResult([], [older, later])
    recall._keep_sides(result, query, conn=mem.db, tenant_id="default")
    assert len(older.metadata["sides"][0]) >= 35000
    text = _search(monkeypatch, result, query)
    assert later.id in text, "the later appointment must reach the reader"
    _, hits = _list(text)
    assert [h["id"] for h in hits] == [older.id, later.id]
    assert first in hits[0]["content"] and last in hits[1]["content"]
    assert f'memory_read("{older.id}")' in hits[0]["content"]
    assert estimate_text_tokens(text) < 1200


@pytest.mark.parametrize(("query", "answer", "start", "follow", "place"), [
    ("plumber", "plumber 5550123", "Booked the clinic with Dr Ali.", "And where exactly?", "Bayan ZX782"),
    ("السباك", "السباك 5550123", "حجزت في العيادة مع د علي.", "ووين بالضبط؟", "بيان ZX782"),
])
def test_focused_answer_and_joined_turn(mem, monkeypatch, query, answer, start, follow, place):
    middle = _turn("work", "contacts", 1750000000, "xyz " * 625 + answer + " xyz" * 625)
    assert answer not in episode_read.preview_episode(middle.id, tenant_id="default")[0]
    # The turn itself keeps the room it has without a follow-up.
    lead = _turn("clinic", start, 1750000000, "plan " * 130 + "KW-7731")
    next_turn = _turn("clinic", follow, 1750000010, place, turn=2)
    result = RecallResult([], [middle, lead])
    recall._with_neighbours(mem.db, result.episodes, "default")
    recall._keep_sides(result, query, conn=mem.db, tenant_id="default")
    _, (found, joined) = _list(_search(monkeypatch, result, query))
    assert answer in found["content"] and "memory_read" in found["content"]
    assert all(s in joined["content"] for s in (start, "KW-7731", follow, place, next_turn.id))


@pytest.mark.parametrize(("query", "old", "now", "pending"), [
    ("home", "Bayan", "Salwa", "Hawalli"), ("السكن", "بيان", "سلوى", "حولي"),
])
def test_fact_history_and_search_fields(mem, monkeypatch, query, old, now, pending):
    meta = dict(before=f"{old} (Jan 2024 to May 2025)", since="May 2025", waiting=pending,
                stated_in="e_here", before_in="e_there", strength="weak", extra_field="private_value")
    fact = RecallHit("b1", now, 0.4, kind="belief", metadata=meta)
    summary = RecallHit("s1", "Recap", 0.7, kind="summary", metadata={"level": "month"})
    turn = RecallHit("e1", "match", 0.5, metadata={"display": "fallback", "said_on": "2026-01-01"})
    short = _turn("short", "city: Kuwait", 1750000000)
    original = episode_read.preview_episode

    def preview(eid, **kw):
        if eid == turn.id:
            raise OSError
        return original(eid, **kw)

    monkeypatch.setattr(episode_read, "preview_episode", preview)
    text = _search(monkeypatch, RecallResult([fact], [turn, short], [summary]), query)
    assert "extra_field" not in text and "private_value" not in text
    _, (value, recap, fallback, city) = _list(text)
    assert value == {"id": "b1", "kind": "belief", "score": 0.4, "weak": True,
                     "content": recall._dated_line(fact, now)}
    assert all(s in value["content"] for s in (old, "Jan 2024", "e_here", "e_there", pending, recall.WAITING_CHANGE))
    assert recap == {"id": "s1", "kind": "weekly_summary", "score": 0.7, "level": "month", "content": "Recap"}
    assert fallback == {"id": "e1", "kind": "episode", "score": 0.5, "said_on": "2026-01-01", "content": "fallback"}
    assert city["content"].endswith("city: Kuwait")


@pytest.mark.parametrize(("query", "phrase"), [("book", "Not shown"), ("كتاب", "لم يُعرض")])
@pytest.mark.parametrize("size", [0, 1000])
def test_search_keeps_whole_entries_of_each_kind(mem, monkeypatch, query, phrase, size):
    facts = [RecallHit(f"b{i}", 'a"' * size + "fact", .9, kind="belief") for i in range(100)]
    summaries = [RecallHit(f"s{i}", "week", .8, kind="summary") for i in range(100)]
    turns = [_turn(f"book{i}", "chapter " * 230, 1750000000) for i in range(100)]
    text = _search(monkeypatch, RecallResult(facts, turns, summaries), query, limit=100)
    note, hits = _list(text)
    assert len(text[text.index("["):text.rindex("]") + 1]) <= limits.MEMORY_SEARCH_CHARS < 32000
    assert f"{300 - len(hits)}" in note and phrase in note and "memory_list" in note
    assert [h["kind"] for h in hits] == sorted((h["kind"] for h in hits),
                                               key=["belief", "weekly_summary", "episode"].index)
    for group in (facts, summaries, turns):
        ids = {h.id for h in group}
        kept = [h for h in hits if h["id"] in ids]
        assert kept and [h["id"] for h in kept] == [h.id for h in group[:len(kept)]]
        if group is turns:
            assert all(f'memory_read("{h["id"]}")' in h["content"] for h in kept)
            if not size:
                assert len(kept) > 2 and len({len(h["content"]) for h in kept}) == 1
        else:
            assert all(h["content"] == group[0].content for h in kept)


def test_long_conversations_share_space_after_escaping(mem, monkeypatch):
    short = _turn("label", "city: Kuwait", 1750000000)
    turns = [_turn(f"quoted{i}", 'say "yes" ' * 300, 1750000000) for i in range(20)]
    text = _search(monkeypatch, RecallResult([], [short, *turns]), "yes", limit=21)
    note, hits = _list(text)
    assert not note and len(hits) == 21
    assert hits[0]["content"].endswith("city: Kuwait")
    widths = {len(h["content"]) for h in hits[1:]}
    assert len(widths) == 1 and limits.RECALL_OTHER_LEAST < min(widths) < limits.MEMORY_SHOW_MAX
