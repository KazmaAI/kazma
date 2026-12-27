"""A task check can finish the answer without talking over it."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from langgraph.checkpoint.memory import MemorySaver

from tests.test_long_runs_stage2d_safety_and_acceptance import _build_real_graph, _FakeResp, _setup_env

EN = "1. Name the nearest planet.\n2. Give its distance."
AR = "1. اذكر أقرب كوكب للشمس.\n2. اذكر المسافة."


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    cs, tl = _setup_env(tmp_path, monkeypatch)
    cs.get_config_store().set("agent.show_thinking", True, "agent")
    try:
        yield
    finally:
        tl.reset_ledger_store()
        cs.reset_config_store()


class Model:
    def __init__(self, prompt, second, *, complete=True):
        self.first = "عطارد." if prompt.startswith(AR) else "Mercury."
        if complete:
            self.first += " ٥٨ مليون كم." if prompt.startswith(AR) else " 58 million km."
        self.second = second
        self.calls = []

    async def chat(self, messages, **kwargs):
        self.calls.append(messages)
        assert len(self.calls) <= 2
        return _FakeResp(content=self.first if len(self.calls) == 1 else self.second)

    async def chat_stream(self, messages, **kwargs):
        reply = await self.chat(messages)
        if len(self.calls) == 2:
            yield SimpleNamespace(thinking="private-check")
        for char in reply.content:
            yield SimpleNamespace(content=char)
        if self.second == "STOP" and len(self.calls) == 2:
            self.stop()
            await asyncio.sleep(0)
        yield SimpleNamespace(response=reply)


@pytest.mark.asyncio
@pytest.mark.parametrize("prompt,second,addition", [
    (EN, "DONE", ""),
    (EN, "", ""),
    (EN, '"Done."', ""),
    (EN, "**DONE**.", ""),
    (AR, "«تم».", ""),
    (AR, "**تم**", ""),
    (EN, "DONE!", ""),
    (EN, "Mercury. 58 million km.", ""),
    (EN, "DONE\n\nMercury. 58 million km.", ""),
    (EN, '<tool_call>{"name": "task_plan"}</tool_call>', ""),
    (EN, "DONE. The distance is 58 million km.", "The distance is 58 million km."),
    (AR, "تم\n\nالمسافة ٥٨ مليون كم.", "المسافة ٥٨ مليون كم."),
    (AR, "تم قياس المسافة: ٥٨ مليون كم.", "تم قياس المسافة: ٥٨ مليون كم."),
    (AR, "المسافة ٥٨ مليون كم.", "المسافة ٥٨ مليون كم."),
])
async def test_terminal_answer(runtime, prompt, second, addition, monkeypatch):
    from kazma_core.agent.turn import run_agent_turn

    from kazma_core.observability import llm_ledger

    receipts = AsyncMock()
    monkeypatch.setattr(llm_ledger, "arecord_llm_call", receipts)
    monkeypatch.setenv("KAZMA_LLM_STREAM", "0")
    model = Model(prompt, second, complete=not addition)
    turn = await run_agent_turn(
        graph=_build_real_graph(model), thread_id="check",
        state={"thread_id": "check", "messages": [{"role": "user", "content": prompt}]},
        config={"configurable": {"thread_id": "check"}, "recursion_limit": 12}, persist=False,
    )
    assert turn.text == model.first + ("\n\n" + addition if addition else "")
    assert len(model.calls) == 2
    assert turn.state["turn_tokens"] == 160
    assert turn.state["last_cost_usd"] == 0.001
    assert [call.kwargs["cost_usd"] for call in receipts.await_args_list] == [0.001, 0.001]
    assert ("تم" if prompt == AR else "DONE") in model.calls[1][-1]["content"]


@pytest.mark.parametrize("prompt,second", [(EN, "DONE"), (AR, "تم"), (EN, "58 million km."), (AR, "٥٨ مليون كم.")])
def test_stream_and_row(runtime, prompt, second):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from kazma_ui.active_turns import reset_active_turns
    from kazma_ui.delivery import reset_turn_broker
    from kazma_ui.session_manager import get_session_manager, reset_session_manager
    from kazma_ui.sse_chat import create_sse_chat_router

    model = Model(prompt, second, complete=second in ("DONE", "تم"))
    graph = _build_real_graph(model, checkpointer=MemorySaver())
    app = FastAPI()
    app.include_router(create_sse_chat_router(graph=graph, system_prompt="You are Kazma."))
    reset_session_manager()
    reset_turn_broker()
    reset_active_turns()
    try:
        with TestClient(app) as client:
            body = client.post("/api/chat/stream", json={"message": prompt, "session_id": "check"}).text
            rows = get_session_manager().get("check").messages
            expected = model.first + ("" if second in ("DONE", "تم") else "\n\n" + second)
            assert rows[-1]["content"] == expected
            assert "private-check" not in body + str(rows)
            assert len(model.calls) == 2
            tokens = "".join(json.loads(frame.split("data: ", 1)[1])["content"]
                             for frame in body.split("\n\n") if "event: token\n" in frame)
            assert tokens == expected
    finally:
        reset_active_turns()
        reset_turn_broker()
        reset_session_manager()


@pytest.mark.asyncio
@pytest.mark.parametrize("prompt,second", [(EN, "DONE"), (AR, "تم"), (EN, "58 million km."), (AR, "٥٨ مليون كم.")])
async def test_app(runtime, prompt, second):
    from kazma_gateway.agent_handler.graph import create_graph_handler
    from kazma_gateway.gateway import IncomingMessage

    model = Model(prompt, second, complete=second in ("DONE", "تم"))
    manager = AsyncMock()
    handler = create_graph_handler(graph=_build_real_graph(model, checkpointer=MemorySaver()),
                                   manager=manager, system_prompt="You are Kazma.")
    await handler(IncomingMessage(platform="telegram", sender_id="telegram:user", text=prompt,
                                  context_metadata={"chat_id": "check"}))
    assert [call.args[0].text for call in manager.send.call_args_list] == [
        model.first + ("" if second in ("DONE", "تم") else "\n\n" + second)
    ]
    assert len(model.calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("prompt", [EN, AR])
async def test_stop(runtime, prompt):
    from kazma_ui.sse_chat._helpers import _this_turn_assistant_text

    model = Model(prompt, "STOP")
    model.stop = asyncio.current_task().cancel
    graph = _build_real_graph(model, checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": "check"}, "recursion_limit": 12}
    with pytest.raises(asyncio.CancelledError):
        await graph.ainvoke({"thread_id": "check", "messages": [{"role": "user", "content": prompt}]}, config)
    saved = (await graph.aget_state(config)).values
    assert _this_turn_assistant_text(saved["messages"]) == model.first


@pytest.mark.asyncio
@pytest.mark.parametrize("prompt", [EN + " Use no tools.", AR + " لا تستخدم أدوات."])
async def test_no_tools(runtime, prompt):
    model = Model(prompt, "Unexpected second call")
    await _build_real_graph(model).ainvoke(
        {"thread_id": "check", "messages": [{"role": "user", "content": prompt}]},
        {"configurable": {"thread_id": "check"}, "recursion_limit": 12},
    )
    assert len(model.calls) == 1
    from kazma_core.agent.task_check import plan_first_note

    assert not any(plan_first_note(prompt) in m["content"] for m in model.calls[0])
