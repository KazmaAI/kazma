"""A task check can finish the answer without talking over it."""
from __future__ import annotations

import asyncio
import json
from copy import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from kazma_core.llm_provider import LLMError
from langgraph.checkpoint.memory import MemorySaver

from kazma_core.agent.turn import extract_assistant_text
from tests.test_a_reply_has_one_writer import _asks, _says, chat_of as chat_of
from tests.test_long_runs_stage2d_safety_and_acceptance import _build_real_graph, _FakeResp, _NoopControls, _setup_env

EN = "1. Name the nearest planet.\n2. Give its distance."
AR = "1. اذكر أقرب كوكب للشمس.\n2. اذكر المسافة."
def config(limit):
    return {"configurable": {"thread_id": "check"}, "recursion_limit": limit}
def question(prompt):
    return {"thread_id": "check", "messages": [{"role": "user", "content": prompt}]}
@pytest.fixture
def runtime(tmp_path, monkeypatch):
    cs, tl = _setup_env(tmp_path, monkeypatch)
    cs.get_config_store().set("agent.show_thinking", True, "agent")
    monkeypatch.setattr("kazma_core.retry.load_retry_config", lambda: dict(max_attempts=1, min_wait=0, max_wait=0))
    try:
        yield
    finally:
        tl.reset_ledger_store()
        cs.reset_config_store()

BESIDE = {"tool": "58 km", "yes": "Yes.", "ice": "Yes. Ice.", "نعم": "نعم.", "جليد": "نعم. جليد."}
class Model:
    def __init__(self, prompt, second, *, complete=True):
        self.first = "عطارد." if prompt.startswith(AR) else "Mercury."
        if complete:
            self.first += " ٥٨ مليون كم." if prompt.startswith(AR) else " 58 million km."
        self.second, self.calls = second, []

    async def chat(self, messages, **kwargs):
        self.calls.append(messages)
        i = len(self.calls)
        search = SimpleNamespace(id=str(i), name="web_search", arguments={"query": str(i)})
        if self.second in ("later", "prior"):
            prior = self.second == "prior"
            words = ["Looking.", self.first, "", "58 km."] if prior else [self.first, "58 km", "No moons.", "DONE"]
            return _FakeResp(words[i-1], [search] if i in (1 if prior else 2, 3) else [])
        if isinstance(self.second, tuple):
            ordinary, final = self.second
            step = i + ordinary - (i >= 3 and getattr(self, "twice", False))
            errors = dict(error=ValueError("failed"), cut=ConnectionError(), failure=ConnectionError(),
                          overflow=LLMError("long", transient=False, kind="context_overflow"))
            if step == 3 and final in errors:
                raise errors[final]
            if step == 4 and final in ("", "Let me check that.", "overflow"):
                return _FakeResp(content="58 km.")
            return [_FakeResp(self.first), _FakeResp("Let me check." if ordinary else getattr(self, "beside", "") * (i >= 3), [search]), _FakeResp(final)][step-1]
        recovering = self.second in ("retry", "backup", "other", "overflow")
        assert len(self.calls) <= 2 + (recovering or self.second in BESIDE)
        if len(self.calls) == 2:
            self.tools = kwargs.get("tools")
            refused, long = (LLMError("no", transient=False, kind=kind) for kind in ("content_refused", "context_overflow"))
            failures = {"timeout": TimeoutError(), "error": ValueError("check failed"), "refusal": refused, "other": refused,
                        "overflow": long, "retry": ConnectionError(), "backup": ConnectionError()}
            if self.second in failures:
                raise failures[self.second]
            if self.second == "cut":
                return _FakeResp(content="partial")
            if self.second in BESIDE:
                return _FakeResp(BESIDE[self.second], [search])
        if recovering and len(self.calls) == 3:
            assert (kwargs.get("model") == "fake-backup") == (self.second in ("backup", "other"))
            reply = ("تم ✅", "DONE") if self.second in ("other", "overflow") else ("٥٨", "58")
            return _FakeResp(content=reply[not self.first.startswith("ع")])
        return _FakeResp(content=[self.first, self.second, "Saved."][len(self.calls) - 1])

    async def chat_stream(self, messages, **kwargs):
        reply = await self.chat(messages, **kwargs)
        ordinary = isinstance(self.second, tuple) and self.second[0]
        if len(self.calls) == (3 if self.second == "prior" else 2) and not ordinary:
            yield SimpleNamespace(thinking="private-check")
            if self.second == "cut":
                yield SimpleNamespace(content="partial")
                return
        for char in reply.content:
            yield SimpleNamespace(content=char)
        if self.second == "STOP" and len(self.calls) == 2:
            self.stop()
            await asyncio.sleep(0)
        yield SimpleNamespace(response=reply)

@pytest.mark.parametrize("prompt,second,addition", [
    (EN, "Yes.", ""), (AR, "نعم.", ""),
    (EN, "DONE", ""), (EN, "", ""), (EN, '"Done."', ""), (EN, "**DONE**.", ""), (EN, "DONE!", ""),
    (AR, "«تم».", ""), (AR, "**تم**", ""), (EN, "Mercury. 58 million km.", ""),
    (EN, "Yes, 8.", "Yes, 8."), (AR, "تم: ٤٠", "تم: ٤٠"),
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
        state=question(prompt), config=config(12), persist=False)
    assert turn.text == model.first + ("\n\n" + addition if addition else "")
    assert len(model.calls) == 2 and model.tools
    assert not any("KAZMA:TASK-LEDGER" in m["content"][:20] for m in turn.state["messages"])
    assert (turn.state["turn_tokens"], turn.state["last_cost_usd"]) == (160, 0.001)
    assert [call.kwargs["cost_usd"] for call in receipts.await_args_list] == [0.001, 0.001]
    assert ("تم" if prompt == AR else "DONE") in model.calls[1][-1]["content"]

delivery = pytest.mark.parametrize("prompt,second", [
    *((prompt, case) for prompt in (EN, AR) for case in ("later", "tool", "prior", (False, "failure"))),
    *((EN, (False, s)) for s in ("Yes.", "Yes. Ice.", "58 million km.", "DONE", "Done ✅", "Mercury. 58 million km.")),
    *((AR, (False, s)) for s in ("نعم.", "نعم. جليد.", "٥٨ مليون كم.", "تم", "", "عطارد. ٥٨ مليون كم.")),
    (EN, "yes"), (AR, "نعم"), (EN, "ice"), (AR, "جليد"),
    ("Distance?", (True, "58 million km.")),
    (EN, "DONE"), (AR, "تم"), (EN, "58 million km."), (AR, "٥٨ مليون كم."),
    (EN, "retry"), (AR, "retry"), (EN, "backup"), (AR, "backup"),
    (EN, "timeout"), (AR, "refusal"), (EN, "error"), (AR, "cut"), (AR, "تم ✅"), (EN, "other"), (AR, "other"),
])

def delivery_model(prompt, second, monkeypatch):
    model = Model(prompt, second, complete=second in ("DONE", "تم"))
    if second == "retry":
        monkeypatch.setattr("kazma_core.retry.load_retry_config", lambda: dict(max_attempts=2, min_wait=0, max_wait=0))
    if second in ("backup", "other"):
        from kazma_core.agent import nonstop
        backup = copy(model)
        backup.provider_preset = "groq"
        monkeypatch.setattr("kazma_core.agent.graph_supervisor._failover_clients", {"fake-backup": backup})
        monkeypatch.setattr(nonstop, "get_nonstop_config", lambda: nonstop.NonStopConfig(failover=nonstop.FailoverConfig(True, ["fake-backup"])))
        monkeypatch.setattr("kazma_core.model_registry.get_model_registry", SimpleNamespace)
        monkeypatch.setattr("kazma_core.observability.model_fallback.report_failover", lambda **_: None)
    return model

def expected_reply(model, second):
    if second in (*BESIDE, "prior", "later"):
        notes = {"later": "58 km\n\nNo moons.", "prior": "58 km."}
        assert len(model.calls) == 3 + (second in notes)
        return model.first + "\n\n" + (notes[second] if second in notes else BESIDE[second] + "\n\nSaved.")
    if isinstance(second, tuple):
        ordinary, final = second
        assert len(model.calls) == 3 - ordinary + (not final) and "ok:web_search" in str(model.calls[-1])
        final = final or "58 km."
        suffix = "" if final in ("DONE", "تم", "Done ✅") else "\n\n" + final
        return final if ordinary or final.startswith(model.first) else model.first + suffix
    if second in ("retry", "backup"):
        assert len(model.calls) == 3
        return model.first + ("\n\n٥٨" if model.first.startswith("ع") else "\n\n58")
    assert len(model.calls) == 2 + (second == "other")
    extra = {"58 million km.": second, "٥٨ مليون كم.": second}.get(second)
    return model.first + ("\n\n" + extra if extra else "")

@delivery
def test_stream_and_row(runtime, prompt, second, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from kazma_ui.active_turns import reset_active_turns
    from kazma_ui.delivery import reset_turn_broker
    from kazma_ui.session_manager import get_session_manager, reset_session_manager
    from kazma_ui.sse_chat import create_sse_chat_router
    model = delivery_model(prompt, second, monkeypatch)
    from kazma_ui.sse_chat import _streaming
    ordinary = isinstance(second, tuple) and second[0]
    if not ordinary:
        monkeypatch.setattr(_streaming, "DURABLE_TEXT_INTERVAL_S", 0)
    assert not ordinary or _streaming.DURABLE_TEXT_INTERVAL_S > 0
    if second == "prior":
        commits = AsyncMock(wraps=_streaming.DurablePresentation.commit)
        monkeypatch.setattr(_streaming.DurablePresentation, "commit", lambda *a, **kw: commits(*a, **kw))
        monkeypatch.setattr("kazma_ui.sse_chat._streaming._task_plan_frame", AsyncMock(return_value=dict(steps=[], waiting=False)))
    app = FastAPI()
    app.include_router(create_sse_chat_router(graph=_build_real_graph(model, checkpointer=MemorySaver()), system_prompt="You are Kazma."))
    resets = (reset_session_manager, reset_turn_broker, reset_active_turns)
    [reset() for reset in resets]
    try:
        with TestClient(app) as client:
            body = client.post("/api/chat/stream", json={"message": prompt, "session_id": "check"}).text
            rows = get_session_manager().get("check").messages
            texts = [p["text"].strip() for p in rows[-1]["parts"] if p["type"] == "text"]
            if second == (False, "failure"):
                assert model.first not in next(json.loads(f.split("data: ", 1)[1])["notice"] for f in body.split("\n\n") if "event: done\n" in f)
                assert rows[-1]["content"].startswith(model.first + "\n\n")
                from kazma_ui.reply_sink import _number_failure
                assert texts[0] == model.first and len(texts) == 2 and rows[-1]["parts"][-1]["notice"]
                saved = [dict(type="text", stretch=0, text=model.first), dict(type="tool", name="web_search")]
                for partial in (model.first, "\n\n\n\n".join(texts)):
                    warning = dict(type="text", text="\n\n".join(texts), partial=partial, notice=True)
                    assert _number_failure(saved, [warning]) == [dict(type="text", text=texts[1], notice=True, placed=True, stretch=1)]
                assert rows[-1]["content"] == "\n\n".join(texts) and model.first not in texts[1]
                return
            assert second != "prior" or commits.await_args.args[1].startswith("Looking.")
            expected = expected_reply(model, second)
            assert rows[-1]["content"] == expected
            assert "private-check" not in body + str(rows)
            tokens = "".join(json.loads(frame.split("data: ", 1)[1])["content"]
                             for frame in body.split("\n\n") if "event: token\n" in frame)
            if second in (*BESIDE, "prior", "later"):
                assert "\n\n".join(texts) == ("Looking.\n\n" if second == "prior" else "") + expected
                assert tokens.count(model.first) == 1
            elif isinstance(second, tuple):
                assert " ".join(texts) == ("Let me check. " if second[0] else "") + expected.replace("\n\n", " ")
                assert ordinary or tokens == expected.replace(model.first, model.first + ("\n\n" if expected != model.first else ""), 1)
            else:
                assert tokens == expected
    finally:
        [reset() for reset in reversed(resets)]

@delivery
async def test_app(runtime, prompt, second, monkeypatch):
    from kazma_gateway.agent_handler.graph import create_graph_handler
    from kazma_gateway.gateway import IncomingMessage
    model = delivery_model(prompt, second, monkeypatch)
    manager = AsyncMock()
    handler = create_graph_handler(graph=_build_real_graph(model, checkpointer=MemorySaver()), manager=manager, system_prompt="You are Kazma.")
    await handler(IncomingMessage(platform="telegram", sender_id="telegram:user", text=prompt, context_metadata={"chat_id": "check"}))
    if second == (False, "failure"):
        assert manager.send.call_args.args[0].text.startswith(model.first + "\n\n")
        return
    assert [call.args[0].text for call in manager.send.call_args_list] == [expected_reply(model, second)]

@pytest.mark.parametrize("prompt", [EN, AR])
@pytest.mark.parametrize("case", ["distance", "approve", "twice", "beside", "deny"])
async def test_checked_tool_resumes(runtime, prompt, monkeypatch, case, tmp_path):
    from langgraph.types import Command
    from kazma_gateway.agent_handler.hitl import _run_resume, _deliver_resume
    gate = {"enabled": True, "require_approval_for": ["web_search"]}
    monkeypatch.setattr("kazma_core.safety.hitl.get_hitl_config", lambda *_: gate)
    from functools import partial
    from kazma_core.agent import graph_builder
    monkeypatch.setattr(graph_builder, "build_supervisor_graph", partial(graph_builder.build_supervisor_graph, hitl_config=gate))
    saver, cfg, manager = MemorySaver(), config(14), AsyncMock()
    extra = ("58 million km." if prompt == EN else "٥٨ مليون كم.") if case in ("distance", "beside") else ""
    model = Model(prompt, (False, extra if case == "distance" else "DONE" if prompt == EN else "تم"), complete=False)
    model.twice, model.beside = case in ("twice", "beside"), extra if case == "beside" else ""
    graph = _build_real_graph(model, checkpointer=saver)
    paused = await graph.ainvoke(dict(question(prompt), workspace_root=str(tmp_path)), cfg)
    assert paused["__interrupt__"][0].value["type"] == "hitl_approval" and (await graph.aget_state(cfg)).next == ("tool_worker",)
    for remaining in reversed(range(1 + model.twice)):
        result, card = await _run_resume(_build_real_graph(model, checkpointer=saver), Command(resume={"approved": case != "deny"}), cfg, "check")
        assert bool(card) == bool(remaining)
        await _deliver_resume(manager, platform="telegram", target_id="telegram:1", ctx={}, thread_id="check",
                              result_state=result, chained=card, fallback_text="Continuing.")
    expected = model.first + ("\n\n" + extra if extra else "")
    assert result["checked_answer"] == "" and extract_assistant_text(result) == expected
    said = [call.args[0].text for call in manager.send.call_args_list]
    assert (len(said), said[-1], str(said).count(model.first)) == (1 + model.twice, expected, 1)
    assert (history := str(result["messages"])).count(model.first) == 1 and "[KAZMA_TASK_CHECK]" not in history

async def test_arabic_progress_beside_checked_tool(runtime, monkeypatch):
    from kazma_core.agent.turn import run_agent_turn

    monkeypatch.setenv("KAZMA_LLM_STREAM", "0")
    search = SimpleNamespace(id="1", name="web_search", arguments={"query": "عطارد"})
    model = SimpleNamespace(chat=AsyncMock(side_effect=[
        _FakeResp("عطارد."), _FakeResp("دعني أتحقق.", [search]), _FakeResp("٥٨ مليون كم."),
    ]))
    turn = await run_agent_turn(graph=_build_real_graph(model), thread_id="check",
                                state=question(AR), config=config(12), persist=False)
    assert model.chat.await_count == 3 and "ok:web_search" in str(model.chat.await_args)
    assert turn.text == "عطارد.\n\n٥٨ مليون كم."


@pytest.mark.parametrize("prompt", [EN, AR])
async def test_missing_part_may_use_a_tool(runtime, monkeypatch, prompt):
    said = []
    monkeypatch.setattr("kazma_core.llm_stream.emit_token_delta", lambda text, **_: said.append(text))
    model = Model(prompt, "tool")
    result = await _build_real_graph(model).ainvoke(question(prompt), config(14))
    told = [(m["role"], m["content"]) for m in result["messages"] if m["role"] in ("assistant", "tool")]
    assert [text for role, text in told if role == "assistant"] == ["", model.first + "\n\n58 km\n\nSaved."]
    assert "ok:web_search" in str(told) and "\n\n58 km" in said

@pytest.mark.parametrize("prompt", [EN, AR])
async def test_stop(runtime, prompt):
    from kazma_ui.sse_chat._helpers import _this_turn_assistant_text
    model = Model(prompt, "STOP")
    model.stop = asyncio.current_task().cancel
    graph, cfg = _build_real_graph(model, checkpointer=MemorySaver()), config(12)
    with pytest.raises(asyncio.CancelledError):
        await graph.ainvoke(question(prompt), cfg)
    saved = (await graph.aget_state(cfg)).values
    assert _this_turn_assistant_text(saved["messages"]) == model.first

@pytest.mark.parametrize("prompt", [EN + " Use no tools.", AR + " لا تستخدم أدوات.",
    EN + " Don't use any tools.", EN + " Use no tools!", AR + " لا تستخدم أي أداة.", AR + " بدون أدوات."])
async def test_no_tools(runtime, prompt):
    model = Model(prompt, "Unexpected second call")
    await _build_real_graph(model).ainvoke(question(prompt), config(12))
    assert len(model.calls) == 1
    from kazma_core.agent.task_check import plan_first_note
    assert not any(plan_first_note(prompt) in m["content"] for m in model.calls[0])

def test_additions():
    from kazma_core.agent.task_check import answer_addition
    from kazma_core.agent.json_echo_format import asks_without_tools
    for first, extra in [("4", "40"), ("Mercury", "Mercury's distance is 58."), ("a 40", "40"), ("٤", "٤٠")]:
        assert answer_addition(extra, first) == extra
    assert answer_addition("a\nb\nc", "a\nb") == "c"
    assert not answer_addition("b", "a\nb\nc")
    for word in ("Done ✅", "تم ✅", "تمت.", "تَمّ\u200f", "Yes.", "نعم.", "DONE. All parts were answered above.",
                 "تم. تمت الإجابة على جميع الأجزاء أعلاه."):
        assert not answer_addition(word, "4")
    assert not asks_without_tools("Copy this sign:\nDo not use tools")

@pytest.mark.parametrize("stop", ["cost", "tokens", "error"])
async def test_preserved(runtime, monkeypatch, stop):
    from kazma_core.agent import turn_token_budget
    receipts = AsyncMock()
    monkeypatch.setattr("kazma_core.observability.llm_ledger.arecord_llm_call", receipts)
    model = Model(AR, "error")
    monkeypatch.setattr(_NoopControls, "should_halt", lambda self: stop == "cost" and bool(model.calls))
    monkeypatch.setattr(turn_token_budget, "effective_limit", lambda *_: 80 if stop == "tokens" else None)
    result = await _build_real_graph(model).ainvoke(question(AR), config(12))
    assert [m["content"] for m in result["messages"] if m["role"] == "assistant"] == [model.first]
    assert not result.get("turn_failed") and not result.get("turn_budget_stopped")
    assert len(model.calls) == (2 if stop == "error" else 1)
    assert receipts.await_args.kwargs["status"] == ("error" if stop == "error" else "ok")

async def test_only_check_a_finished_answer(runtime, monkeypatch):
    from kazma_core.agent import steer, task_check
    messages = [{"role": "user", "content": EN}, {"role": "assistant", "content": ""}]
    assert not (await task_check.task_check_node({"messages": messages, "exit_cause": "model_done"})).get("no_plan_bounce")
    model = Model(EN, "Updated.")
    monkeypatch.setattr(steer, "drain_soft_steers", lambda _: [{"text": "Change it."}] if len(model.calls) == 1 else [])
    await _build_real_graph(model).ainvoke({"thread_id": "check", "messages": messages[:1]}, config(10))
    assert "Change it." in str(model.calls[1]) and "[KAZMA_TASK_CHECK]" not in str(model.calls[1])

@pytest.mark.parametrize("stub", [
    "The server runs on localhost:9090. Let me check the logs.",
    "The error is at app.py:42. Let me look at that line.",
    "It is 10:30 now. Let me check your calendar.",
    "الساعة الآن ١٠:٣٠. Let me check your calendar.",
])
def test_stub(stub):
    from kazma_core.agent.graph_helpers import is_unusable_assistant_content
    assert is_unusable_assistant_content(stub)

async def test_overflow_in_the_check_saves_no_hidden_prompt(runtime, monkeypatch):
    shorter = AsyncMock(side_effect=lambda messages, **_: messages[-2:])
    monkeypatch.setattr("kazma_core.agent.semantic_compact.semantic_compact_messages", shorter)
    result = await _build_real_graph(Model(AR, "overflow")).ainvoke(question(AR), config(12))
    assert shorter.await_count == 1 and [m["content"] for m in result["messages"] if m["role"] != "system"] == [AR, "عطارد. ٥٨ مليون كم."]

async def test_picture_budget(runtime, monkeypatch):
    monkeypatch.setattr(_NoopControls, "should_halt", lambda self: True)
    result = await _build_real_graph(Model(AR, "")).ainvoke({
        "messages": [{"role": "user", "content": [{"type": "text", "text": AR}]}],
        "thread_id": "check", "task_check_nudge": True, "no_plan_bounce": 1})
    assert result["messages"][-1]["role"] == "assistant"
@pytest.mark.parametrize("last", ["Let me check that.", "error", "cut", "cost", "tokens", "limit", "overflow"])
async def test_after_checked_tool(runtime, monkeypatch, last):
    from kazma_core.agent import turn_token_budget
    model = Model(EN, (False, "The step limit was reached." if last == "limit" else last), complete=False)
    if last == "overflow":
        monkeypatch.setattr("kazma_core.retry.load_retry_config", lambda: dict(max_attempts=2, min_wait=0, max_wait=0))
    monkeypatch.setattr("kazma_core.agent.semantic_compact.semantic_compact_messages", AsyncMock(side_effect=lambda messages, **_: messages[-2:]))
    monkeypatch.setattr(_NoopControls, "should_halt", lambda self: last == "cost" and len(model.calls) >= 2)
    monkeypatch.setattr(turn_token_budget, "effective_limit", lambda *_: 160 if last == "tokens" else None)
    sent = []
    monkeypatch.setattr("kazma_core.llm_stream.emit_token_delta", lambda t, **_: sent.append(t))
    state = dict(question(EN), max_iterations=2) if last == "limit" else question(EN)
    result = await _build_real_graph(model).ainvoke(state, config(15))
    assert last != "limit" or "".join(sent).count("The step limit was reached.") == 1
    text = extract_assistant_text(result)
    assert text.startswith("Mercury.\n\n") and text.count("Mercury.") == 1
    assert text.endswith("58 km.") if last in ("Let me check that.", "overflow") else text.split("\n\n", 1)[1] not in ("", last)
@pytest.mark.parametrize("first,last,whole", [
    ("Mercury.", "Complete:\nMercury.\n58 km.", True),
    ('{"name":"Mercury"}', '{"name":"Mercury","km":58}', True), ('[{"p":1}]', '[{"p":1,"d":2}]', True),
    ("| P |\n|---|\n| M |", "|P|D|\n|---|---|\n|M|58|", True),
    ("|Planet|\n|---|\n|Mercury|", "|Planet|km|\n|---|---|\n|Mercury|58|", True),
    ("|Planet|\n|---|\n|Mercury|", "|Planet|km|\n|---|---|\n|Venus|108|", False),
    ('{"a":1}', '{"a":2}', False), ('{"a":{"p":1}}', '{"a":{"d":2}}', False), ('{"a":1}', '{"a":true}', False),
    ("|P|S|\n|---|---|\n|M|4|", "|P|S|D|\n|---|---|---|\n|M||58|", False),
    ('{"planet":1}', '{"km":58}', False), ("[1]", "[2]", False), ("[1]", '{"a":1}', False), ('{"كوكب":1}', '{"بعد":58}', False),
    ("|P|Mass|\n|---|---|\n|M|1|", "|P|km|\n|---|---|\n|M|58|", False), ("|ك|وزن|\n|---|---|\n|م|1|", "|ك|بعد|\n|---|---|\n|م|58|", False),
])
async def test_checked_replacement(runtime, first, last, whole):
    model = Model(EN, (False, last), complete=False)
    model.first = first
    result = await _build_real_graph(model).ainvoke(question(EN), config(14))
    assert result["messages"][-1]["content"] == (last if whole else first + "\n\n" + last)
@pytest.mark.parametrize("prompt", [EN, AR])
@pytest.mark.parametrize("change", ["plan", "steer"])
async def test_checked_answer_yields_to_new_work(runtime, monkeypatch, change, prompt):
    from kazma_core.agent import steer, task_ledger
    last = "Updated." if prompt == EN else "حُدّثت."
    model = Model(prompt, (False, last), complete=False)
    if change == "plan":
        active = task_ledger.TaskLedger(thread_id="check", task_id="live", task_state="running")
        monkeypatch.setattr(task_ledger.TaskLedgerStore, "active_for", lambda *_: active if len(model.calls) == 2 else None)
    else:
        monkeypatch.setattr(steer, "drain_soft_steers", lambda _: [{"text": "Change it."}] if len(model.calls) == 2 else [])
    result = await _build_real_graph(model).ainvoke(question(prompt), config(14))
    assert result["messages"][-1]["content"] == (model.first + "\n\n" + last if change == "plan" else last)
@pytest.mark.parametrize("first,more", [("Mercury.", "Distance."), ("عطارد.", "المسافة.")])
@pytest.mark.parametrize("separator", [" ", "\n\n", ""])
async def test_checked_resume_parts(chat_of, first, more, separator):
    async def play(model, say, messages, ran):
        assert ran <= 1
        if not ran or separator:
            await say(more if ran else first)
        return _says(first + (separator + more if separator else "")) if ran else _asks(first, "gated")
    chat, tasks = chat_of(play)
    tasks.append(chat.ask())
    tasks.append(await chat.approve())
    await asyncio.gather(*tasks)
    assert chat.texts() == ([first, more] if separator else [first])
    assert chat.row()["content"] == separator.join(chat.texts())
@pytest.mark.parametrize("prompt", [EN, AR])
async def test_new_question(runtime, prompt):
    from kazma_core.cli.ask import _still_to_say
    from kazma_core.agent.graph_respond import _finish_checked_answer
    model = Model(prompt, "DONE")
    result = await _build_real_graph(model).ainvoke(dict(question(prompt), checked_answer="Stale."), config(12))
    assert result["messages"][-1]["content"] == model.first
    msgs = [{"role":"assistant", "content":model.first}, *question(prompt)["messages"], {"role":"assistant","content":"DONE"}]
    _finish_checked_answer(msgs, model.first, "check")
    assert len(msgs) == 3
    assert not await _still_to_say(prompt, [model.first, "\n\n58 km."], 1, model.first + "\n\n58 km.")
@pytest.mark.parametrize("prompt", [EN, AR])
@pytest.mark.parametrize("fresh", [False, True])
async def test_stop_then_timeout(runtime, prompt, monkeypatch, fresh):
    from kazma_core.agent import turn_budget as tb
    monkeypatch.setattr(tb, "_report_turn_timeout", lambda *_: None)
    model, cfg, stop = Model(prompt, (False, "DONE"), complete=False), config(12), asyncio.current_task().cancel
    graph = _build_real_graph(model, checkpointer=MemorySaver(), executor=AsyncMock(execute=AsyncMock(side_effect=lambda *_: stop())))
    with pytest.raises(asyncio.CancelledError):
        await graph.ainvoke(question(prompt), cfg)
    saved = (await graph.aget_state(cfg)).values
    assert saved["checked_answer"] == model.first
    asked = ("What is the weather today?" if prompt == EN else "كيف الطقس اليوم؟") if fresh else prompt
    if fresh:
        await graph.aupdate_state(cfg, {"messages": saved["messages"] + question(asked)["messages"]}, as_node="respond")
    budget = tb.TurnBudget(1, "env")
    text, end = await tb._end_timed_out_segment(graph, cfg, thread_id="check", input_state=None, budget=budget)
    assert not end["checked_answer"]
    assert text == end["messages"][-1]["content"] == ("" if fresh else model.first + "\n\n") + tb._timed_out_text(budget, asked)
def test_unstored_draft_is_not_the_answer():
    from kazma_ui.sse_chat._streaming import DurablePresentation
    assert DurablePresentation("s", "r", "t").presented("Draft. Answer.", "Answer.", False) == "Answer."
