"""Automatic shortening must survive the next web turn and its full transcript."""
from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from kazma_core.agent.semantic_compact import semantic_compact_messages
from kazma_core.agent.turn_identity import COMPACTED, KEY
from kazma_core.agent.turn_input import build_turn_messages
from kazma_core.llm_provider import LLMConfig, LLMError, LLMProvider
from kazma_core.safety.prompt_fence import whole_fences
from kazma_core.summarizer import estimate_tokens
from kazma_ui.active_turns import reset_active_turns
from kazma_ui.delivery import reset_turn_broker
from kazma_ui.session_manager import reset_session_manager
from kazma_ui.sse_chat import create_sse_chat_router
from langgraph.checkpoint.memory import MemorySaver

from tests._no_models import finish_turn_memory
from tests.test_long_runs_stage2d_safety_and_acceptance import _build_real_graph, _FakeResp, _TC
from tests.test_memory_rewind import _graph
from tests.test_task_confirmation import runtime as runtime
from tests.test_web_compact import CONFIG, THREAD, _said


class _Model:
    def __init__(self, overflow):
        self.overflow = overflow
        self.calls = []
        self.asked = False

    async def chat(self, messages, **kwargs):
        assert len(self.calls) < 6
        if messages[-1]["content"].startswith("Summarize this conversation:"):
            self.calls.append(("summary", messages))
            return _FakeResp("Earlier findings.")
        if self.overflow and estimate_tokens(messages) > 18000:
            self.calls.append(("full", messages))
            raise LLMError("context is full", transient=False, kind="context_overflow")
        if not self.asked:
            self.asked = True
            self.calls.append(("search", messages))
            return _FakeResp("", [_TC("latest", "web_search", {"query": "distance"})])
        self.calls.append(("answer", messages))
        return _FakeResp("The distance is 58 million km.")


def _latest(messages):
    return any(m.get("tool_call_id") == "latest" and "ok:web_search" in m["content"] for m in messages)


@pytest.mark.parametrize("path", ["trim", "overflow", "trim-off", "overflow-off"])
def test_next_two_web_turns(runtime, monkeypatch, path):
    model = _Model(path.startswith("overflow"))
    notes = not path.endswith("-off")
    monkeypatch.setenv("KAZMA_SEMANTIC_COMPACT", "1" if notes else "0")
    monkeypatch.setattr("kazma_core.retry.load_retry_config", lambda: dict(max_attempts=2, min_wait=0, max_wait=0))
    monkeypatch.setattr("kazma_core.token_counter.resolve_context_window", lambda *_: 40000 if model.overflow else 8500)
    monkeypatch.setattr("kazma_core.ide.env_context._build_env_context_sync", lambda **kw: "")
    graph = _build_real_graph(model, checkpointer=MemorySaver())
    app = FastAPI()
    app.include_router(create_sse_chat_router(graph=graph, system_prompt="You are Kazma."))
    reset_active_turns()
    reset_turn_broker()
    manager = reset_session_manager()
    try:
        rows = _said(30)
        for reply in rows[1::2]:
            reply["content"] += "detail " * 360
        manager.get_or_create(THREAD, thread_id=THREAD)
        with manager.transact(THREAD) as session:
            session.messages = rows.copy()
        old = [{"role": "assistant", "content": "", "tool_calls": [
            {"id": "old", "type": "function", "function": {"name": "web_search", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "old", "content": "Old result"}]
        graph.update_state(CONFIG, {"messages": [rows[0], *old, *rows[1:]]}, as_node="respond")
        observed = []
        with TestClient(app) as client:
            for text in ("What is the distance?", "And how far?", "كم المسافة؟"):
                model.calls.clear()
                response = client.post("/api/chat/stream", json={"message": text, "session_id": THREAD})
                assert "event: done" in response.text
                saved = graph.get_state(CONFIG).values["messages"]
                observed.append(([kind for kind, _ in model.calls], _latest(model.calls[-1][1]),
                                 _latest(saved), sum(m["role"] == "user" for m in saved),
                                 sum(bool(m.get(COMPACTED)) for m in saved)))
        assert all(COMPACTED not in m for m in manager.get(THREAD).messages)
        first = (["full"] if model.overflow else []) + (["summary"] if notes else []) + ["search", "answer"]
        assert observed == [(first, True, True, 9, 1), (["answer"], True, True, 10, 1),
                            (["answer"], True, True, 11, 1)], observed
    finally:
        finish_turn_memory()
        reset_active_turns()
        reset_turn_broker()
        reset_session_manager()


@pytest.mark.parametrize("notes", [True, False])
async def test_mark_stays_private_and_real_gaps_still_win(monkeypatch, notes):
    from kazma_core.memory.consolidator import extract_turn_texts
    from kazma_core.tools.export_session import _export_json
    from kazma_gateway.agent_handler.graph import _convert_messages_to_dicts
    from kazma_ui.thread_rewind import projected_rows

    monkeypatch.setenv("KAZMA_SEMANTIC_COMPACT", "1" if notes else "0")
    rows = _said(12)
    unchanged = await semantic_compact_messages(rows)
    assert not any(COMPACTED in m for m in unchanged)
    saved = await semantic_compact_messages(rows, max_tokens=600)
    assert 0 < len(saved) < len(rows)
    assert [m["role"] for m in saved if m.get(COMPACTED)] == ["system" if notes else "user"]
    assert not any(COMPACTED in m for m in rows)
    provider = LLMProvider(LLMConfig(base_url="https://example.invalid", model="test"))
    payload = provider._chat_payload(saved, None, None, None, "test")
    for view in (payload["messages"], projected_rows(saved), _convert_messages_to_dicts(saved),
                 json.loads(_export_json(saved))["messages"]):
        assert view and all(COMPACTED not in m for m in view)
    assert extract_turn_texts(saved) == tuple(m["content"].strip() for m in rows[-2:])

    graph = _graph()
    for marked, gap in ((True, False), (True, True), (False, False)):
        checkpoint = saved if marked else [{k: v for k, v in m.items() if k != COMPACTED} for m in saved]
        await graph.ainvoke({"messages": checkpoint}, CONFIG)
        out = await build_turn_messages(graph, CONFIG, user_text="next",
                                        fallback_history=rows + (_said(1, 12) if gap else []))
        questions = [m["content"] for m in out if m["role"] == "user"]
        assert ("question 0" in questions) == (gap or not marked)
        assert ("question 12" in questions) == gap


@pytest.mark.parametrize("again", ["continue", "/etc/hosts is broken"])
async def test_a_chat_from_before_turn_ids_goes_on_and_still_shows_a_gap(again):
    rows = [{k: v for k, v in m.items() if k != KEY} for m in _said(20)]
    for n in (0, 5, 10, 11, 15):  # the oldest question kept stands on the page again, twice in a row
        rows[2 * n]["content"] = again
    note = {"role": "system", "content": "note", COMPACTED: True}
    commands = [{"role": "user", "content": "/status"}, {"role": "assistant", "content": "ready"}] * 9
    graph = _graph()
    for elsewhere, lost, whole in (([], [], False), ([], commands, False), ([], _said(1, 20), True),
                                   (_said(2, 30), [], False)):  # two turns that only a chat app showed
        await graph.ainvoke({"messages": [note, *rows[20:], *elsewhere]}, CONFIG)
        out = await build_turn_messages(graph, CONFIG, user_text="next", fallback_history=rows + lost)
        questions = [m["content"] for m in out if m["role"] == "user"]
        assert ("question 1" in questions) == whole, (len(lost), len(elsewhere), questions)
        assert ("question 20" in questions) == whole and ("question 31" in questions) == bool(elsewhere)


async def test_one_note_even_when_trim_evicts_the_old_anchor(monkeypatch):
    first = await semantic_compact_messages(_said(4), max_tokens=300)
    assert "question 1" in str(first)
    padding = [{"role": "system", "content": str(i)} for i in range(5)]
    for messages in (first, [*padding, *first, *padding]):
        again = await semantic_compact_messages([*messages, *_said(6, 4)], max_tokens=600)
        notes = [m["content"] for m in again if m["role"] == "system"
                 and whole_fences(m["content"], source="compaction")]
        assert len(notes) == 1
        assert notes[0].count("question 1") == 1 and "question 6" in notes[0]
    monkeypatch.setenv("KAZMA_SEMANTIC_COMPACT", "0")
    base = {"role": "system", "content": "You are Kazma."}
    again = await semantic_compact_messages([base, *first, *padding, *_said(6, 4)], max_tokens=600)
    assert not whole_fences(again[0]["content"], source="compaction") and base in again
    assert sum("question 1" in m["content"] for m in again) == 1


async def test_repeated_words_still_count_as_dropped_turns():
    rows = [dict(m, content="again " * 55) for m in _said(30)]
    model = _Model(False)
    saved = await semantic_compact_messages(rows, max_tokens=2000, llm=model)
    assert len(saved) < len(rows)
    assert sum(bool(m.get(COMPACTED)) for m in saved) == 1
    assert not model.calls
