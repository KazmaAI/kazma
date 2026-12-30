"""The web command shortens the checkpoint without replaying a turn."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from kazma_core.agent.graph_builder import build_supervisor_graph
from kazma_core.agent.state import initial_supervisor_state
from kazma_core.safety.prompt_fence import whole_fences
from kazma_core.summarizer import estimate_tokens
from kazma_ui import i18n, sse_chat
from kazma_ui.session_manager import reset_session_manager
from kazma_ui.thread_locks import thread_mutation
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Interrupt

from tests import test_long_runs_stage3c_approvals_parking as quiet
from tests._no_models import NoModelClient, keep_models_out
from tests.e2e._unified_turn_harness import sse_frames
from tests.test_gateway_compact import BUSY, DONE, FAILED, LATEST, LONG, SMALL

THREAD = "web-compact"
CONFIG = {"configurable": {"thread_id": THREAD, "checkpoint_ns": ""}}


@pytest.fixture(params=["en", "ar"])
def web(request, monkeypatch, tmp_path):
    keep_models_out(monkeypatch)
    manager = reset_session_manager()
    lang = request.param
    i18n.set_install_language("ar" if lang == "en" else "en")
    model = SimpleNamespace(chat=AsyncMock(wraps=NoModelClient().chat))
    tools = SimpleNamespace(execute=AsyncMock(side_effect=AssertionError("unexpected tool call")))
    graph = build_supervisor_graph(
        llm=model, system_prompt="sys", tool_definitions=[], tool_executor=tools,
        cost_breaker=quiet._OpenBreaker(), authority=quiet._QuietAuthority(),
        tracer=quiet._QuietTracer(), checkpointer=InMemorySaver(),
    )
    holder = {"graph": graph}
    app = FastAPI()
    app.include_router(sse_chat.create_sse_chat_router(graph_holder=holder))
    manager.get_or_create(THREAD, thread_id=THREAD)

    async def seed(messages):
        state = await asyncio.to_thread(initial_supervisor_state, thread_id=THREAD, max_iterations=5)
        await graph.aupdate_state(CONFIG, {**state, "workspace_root": str(tmp_path), "messages": messages},
                                  as_node="respond")
        return await graph.aget_state(CONFIG)

    async def post(text):
        language = i18n.set_request_language(lang)
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                response = await client.post("/api/chat/stream", json={"session_id": THREAD, "message": text})
        finally:
            language.var.reset(language)
        assert response.status_code == 200
        assert model.chat.call_count == 0, "The web command called the model"
        tools.execute.assert_not_called()
        return response

    async def send():
        token, done = sse_frames(await post("/compact"))
        reply = token["data"]["content"]
        assert token == {"event": "token", "data": {"content": reply}}
        assert done == {"event": "done", "data": {"content": reply, "tokens": 0, "cost": 0.0, "duration_ms": 0}}
        return reply

    return SimpleNamespace(graph=graph, holder=holder, seed=seed, send=send, post=post, lang=lang, manager=manager)


async def test_web_shortens_once_without_replay(web, monkeypatch):
    before = await web.seed(LONG)
    update = web.graph.aupdate_state

    async def under_lock(*args, **kwargs):
        assert thread_mutation(THREAD).held_by_current_task()
        return await update(*args, **kwargs)

    save = AsyncMock(side_effect=under_lock)
    monkeypatch.setattr(web.graph, "aupdate_state", save)
    assert await web.send() == DONE[web.lang]
    after = await web.graph.aget_state(CONFIG)
    saved = after.values["messages"]
    assert not after.next and after.values == {**before.values, "messages": saved}
    assert saved[0] == LONG[0] and saved[2:] == LATEST and estimate_tokens(saved) < estimate_tokens(LONG)
    assert whole_fences(saved[1]["content"], source="compaction")
    assert await web.send() == SMALL[web.lang]
    save.assert_awaited_once()


@pytest.mark.parametrize("case,words", [
    ("one", SMALL), ("running", BUSY), ("approval", BUSY),
    ("ignored", FAILED), ("error", FAILED), ("unloaded", FAILED),
])
async def test_web_reports_outcome(web, monkeypatch, caplog, case, words):
    before = await web.seed(LATEST if case == "one" else LONG)
    read = web.graph.aget_state
    save = AsyncMock(return_value=CONFIG)
    monkeypatch.setattr(web.graph, "aupdate_state", save)
    if case == "running":
        monkeypatch.setattr("kazma_ui.active_turns.is_turn_running", lambda _: True)
    elif case == "approval":
        card = Interrupt(value={"type": "hitl_approval"}, id="waiting")
        paused = before._replace(next=("tool_worker",), tasks=(SimpleNamespace(interrupts=(card,)),))
        monkeypatch.setattr(web.graph, "aget_state", AsyncMock(return_value=paused))
    elif case == "error":
        save.side_effect = OSError("private failure")
    elif case == "unloaded":
        web.holder.clear()
    assert await web.send() == words[web.lang]
    assert (await read(CONFIG)).values == before.values
    assert save.await_count == int(case in ("ignored", "error"))
    if case == "error":
        assert "OSError" in caplog.text and "private failure" not in caplog.text


async def test_next_web_message_uses_the_shortened_context(web, monkeypatch):
    await web.seed(LONG)
    rows = [LONG[1], {**LONG[4], "parts": [{"type": "text", "text": "Earlier answer."}]}, *LATEST]

    def seed_transcript():
        with web.manager.transact(THREAD) as session:
            session.messages = list(rows)

    await asyncio.to_thread(seed_transcript)
    assert await web.send() == DONE[web.lang]
    assert (await asyncio.to_thread(web.manager.get, THREAD)).messages[:-2] == rows
    saved = (await web.graph.aget_state(CONFIG)).values["messages"]

    async def attach(*args, **kwargs):
        yield sse_chat._sse_frame("done", {"content": "OK"})

    drive = AsyncMock()
    monkeypatch.setattr(sse_chat, "_drive_graph_to_journal", drive)
    monkeypatch.setattr(sse_chat, "_sse_attach_stream", attach)
    monkeypatch.setattr("kazma_core.ide.env_context._build_env_context_sync", lambda **kw: "")
    await web.post("Next question")
    drive.assert_awaited_once()
    messages = drive.await_args.args[1]["messages"]
    assert saved[1] in messages
    assert [m["content"] for m in messages if m["role"] == "user"] == [LATEST[0]["content"], "Next question"]


def _said(n, first=0, named=True):
    return [m for i in range(first, first + n) for m in (
        {"role": "user", "content": f"question {i}", **({"turn_uid": f"{i:032x}"} if named else {})},
        {"role": "assistant", "content": f"answer {i} " + "word " * 100})]


QUICK = [{"role": "user", "content": "/compact"}, {"role": "assistant", "content": "done"}]


@pytest.mark.parametrize("named", [True, False])  # a chat from before turns had an id
@pytest.mark.parametrize("saved,after,whole", [
    (True, QUICK, False),               # shorter on purpose, for a typed and for a spoken message
    (True, QUICK * 3, False),           # quick commands are in no checkpoint
    (True, [], False),                  # typed in a chat app, or its rows went with a chat app's turn
    (True, QUICK + _said(1, 20), True),  # a turn after /compact is missing there: the transcript holds more
    (False, QUICK, True),               # the checkpoint is gone: nothing but the transcript is left
])
async def test_a_gap_is_counted_from_what_compact_kept(web, named, saved, after, whole):
    from kazma_core.agent.turn_identity import without_uids
    from kazma_core.agent.turn_input import build_turn_messages

    said = _said(10, named=named)
    if saved:
        await web.seed(said)
        assert await web.send() == DONE[web.lang]
        note = (await web.graph.aget_state(CONFIG)).values["messages"][0]
        assert without_uids([note]) == [{"role": "system", "content": note["content"]}]  # its flag goes to no model
    out = await build_turn_messages(web.graph, CONFIG, user_text="next", fallback_history=[*said, *after])
    assert any(m["content"] == "question 0" for m in out) is whole
    assert whole or [m["content"] for m in out if m["role"] == "user"] == ["question 9", "next"]
    assert out[-1]["content"] == "next"
