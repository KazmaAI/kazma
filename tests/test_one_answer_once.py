"""The task check shares a single answer with the stream, history and chat apps."""
from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver

from kazma_core.agent.state import initial_supervisor_state
from tests.test_read_only_switch import _Model, _TC, _build_real_graph, _setup_env


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    cs, tl = _setup_env(tmp_path, monkeypatch)
    try:
        yield tl
    finally:
        tl.reset_ledger_store()
        cs.reset_config_store()


def _plan(title, kind="read"):
    return _TC("plan", "task_plan", {"action": "create", "steps": [{"title": title, "kind": kind}]})


@pytest.fixture
def web(runtime):
    from kazma_ui.active_turns import reset_active_turns
    from kazma_ui.delivery import reset_turn_broker
    from kazma_ui.session_manager import reset_session_manager
    from kazma_ui.sse_chat import create_sse_chat_router
    from kazma_ui.turn_document import hydrate_message, text_of

    reset_active_turns()
    reset_turn_broker()
    store = reset_session_manager()
    model = _Model([], "")
    app = FastAPI()
    graph = _build_real_graph(model, checkpointer=MemorySaver())
    app.include_router(create_sse_chat_router(graph=graph, system_prompt="You are Kazma."))

    def send(prompt, *calls, answer, **body):
        model.calls, model.answer, model.answers = list(calls), answer, 0
        response = client.post("/api/chat/stream", json=dict(message=prompt, session_id="once", **body))
        frames = response.text.split("\n\n")

        def content(event):
            return "".join(json.loads(f.split("data: ", 1)[1])["content"] for f in frames if f"event: {event}\n" in f)

        session = store.get("once")
        row = hydrate_message(session.messages[-1])
        [plan] = runtime.get_ledger_store().history(session.thread_id, limit=1)
        assert not model.calls and row["role"] == "assistant"
        assert row["content"] == content("done")
        return plan, model.answers, content("token"), text_of(row["parts"]), row["content"]

    try:
        with TestClient(app) as client:
            yield send
    finally:
        reset_active_turns()
        reset_turn_broker()
        reset_session_manager()


@pytest.mark.parametrize("claim", [False, True])
def test_whole_file(web, claim):
    title = "Read notes.txt" if claim else "اقرأ الملف المرفق"
    calls = [_TC("close", "task_plan", {"action": "done", "step_id": "s1"})] if claim else []
    answer = "المجموع سبعة." if not claim else "The total is seven."
    plan, n, *texts = web("Check it." if claim else "ما المجموع؟", _plan(title), *calls, answer=answer,
                          text_attachment=dict(name="notes.txt", text="The total is seven. " * 20))
    assert plan.task_state == "done" and n == 1 and plan.counters["no_progress"] == 0
    assert plan.steps[0].evidence["tool"] == "attachment"
    assert all(t.strip() == answer for t in texts)


def test_one_whole_file_proves_only_its_read():
    from kazma_core.agent import task_check as check
    from kazma_core.agent.attached_text import AttachedText, attached_text_from, model_text
    from kazma_core.agent.task_ledger import LedgerStep, TaskLedger

    one = model_text("Read it", AttachedText("one.txt", "ملف عربي"))
    two = one + "\n" + model_text("", AttachedText("two.txt", "two"))
    cut = model_text("", attached_text_from(dict(name="one.txt", text="a" * 8001)))

    def proven(text, title="Read one.txt", kind="read"):
        step = LedgerStep(title, kind=kind, status="running", pending_claim={"call_id": "attachment"})
        state = {"messages": [dict(role="user", content=one), dict(role="user", content=text)]}
        return check._verify_pending_claims(TaskLedger(thread_id="t", steps=[step]), state)[0]

    assert proven(two) and not proven(two, "Read the file")
    assert not any(proven(text) for text in (cut, one[:-5], "Read\n[Attached file: one.txt]"))
    assert not any(proven(one, kind=kind) for kind in ("write", "external"))
    assert not any(proven(one, title) for title in ("Read a@b.com", "Read data.bin", "Run one.txt"))
    for note in (check.plan_first_note, check._no_plan_bounce_note):
        assert note(one) == note("Read it")
    assert check.answer_check_prompt(one) == check.answer_check_prompt("Read it")


def test_question_in_the_persons_language(web):
    plan, n, _, parts, saved = web("مراجعة فقط، لا تغيّر أي شيء", _plan("Save it", "write"), answer="وجدت ثلاثة.",
                                  text_attachment=dict(name="one.txt", text="English details. " * 50))
    assert n == 1 and plan.waiting_on["ref"] == "read_only"
    assert "هل تريد الإبقاء" in saved and "Keep read-only" not in parts


@pytest.mark.parametrize("arabic", [True, False])
@pytest.mark.parametrize("repeat", [False, True])
def test_wait_then_yes(web, arabic, repeat):
    first, ask = ("الملخص جاهز.", "أكتب الملف الآن؟") if arabic else ("Draft ready.", "Shall I write it now?")
    again = first.upper().replace(" ", "  ").rstrip(".") + "!"
    plan, n, *texts = web("جهز التقرير" if arabic else "Prepare the report", _plan("Save report.md", "write"),
                          *([first] if repeat else []), answer=(again if repeat else first) + " " + ask)
    assert n == 2 and plan.waits_for_information and plan.waiting_on["ref"] == "s1"
    assert all(" ".join(t.split()) == first + " " + ask for t in texts), texts
    resumed, n, *_ = web("نعم" if arabic else "yes", _TC("write", "file_write", {"path": "report.md"}),
                         _TC("done", "task_plan", dict(action="done", step_id="s1", call_id="write")), answer="OK.")
    assert resumed.task_id == plan.task_id and resumed.task_state == "done" and n == 1
    assert resumed.steps[0].evidence["call_id"] == "write"


@pytest.mark.parametrize("title,cut,last", [
    ("Read notes.txt", True, "العدد سبعة."), ("Read other.txt", False, 'مثال: "من هنا؟"'),
    ("Read https://example.org", False, "متى؟ الآن."), ("Run shell_exec", False, "Done."),
])
def test_standstill(web, title, cut, last):
    plan, n, tokens, parts, saved = web("اقرأ الملف", _plan(title), "العدد سبعة.", "العدد  سبعة! والباقي اثنان.",
                                        answer=last, text_attachment=dict(name="notes.txt", more=cut,
                                                                          text="An English file. " * 50))
    assert plan.stop_reason == "no_progress" and n == 3
    assert "توقّفت المهمة" in saved and "Task stopped" not in saved
    for text in (tokens, parts, saved):
        assert text.count("سبعة") == text.count("اثنان") == 1, text


async def test_a_scheduled_run_waits_for_nobody(runtime):
    model, seen = _Model([_plan("Save report.md", "write")], "Draft ready. Shall I write it now?\n"), []
    chat = model.chat
    model.chat = lambda *args, **kwargs: seen.append((args, kwargs)) or chat(*args, **kwargs)
    graph = _build_real_graph(model, checkpointer=MemorySaver())
    state = initial_supervisor_state(thread_id="cron-1")
    state.update(messages=[dict(role="user", content="Prepare the report")], scheduled_occurrence="cron-1:1")
    done = await graph.ainvoke(state, {"configurable": {"thread_id": "cron-1"}})
    assert "Open step: s1" in str(seen) and "action='block'" not in str(seen)
    assert sum("Draft ready." in str(m.get("content")) for m in done["messages"]) == 1
    [plan] = runtime.get_ledger_store().history("cron-1", limit=1)
    assert plan.stop_reason == "no_progress" and not plan.waits_for_information


async def test_telegram(runtime):
    from kazma_gateway.agent_handler.graph import create_graph_handler
    from kazma_gateway.gateway import IncomingMessage

    model = _Model([_plan("Save report.md", "write"), "Draft ready."], "DRAFT  READY! Shall I save it?")
    manager = AsyncMock()
    manager.adapter_named = lambda platform: None
    graph = _build_real_graph(model, checkpointer=MemorySaver())
    handler = create_graph_handler(graph=graph, manager=manager, system_prompt="You are Kazma.")
    await handler(IncomingMessage(platform="telegram", sender_id="telegram:user", text="Prepare the report",
                                  context_metadata={"chat_id": "check"}))
    sent = " ".join(" ".join(c.args[0].text.split()) for c in manager.send.call_args_list)
    assert sent.count("Draft ready. Shall I save it?") == sent.lower().count("ready") == 1


@pytest.mark.parametrize("asks", [True, False])
@pytest.mark.parametrize("second", ["", "1-"])
@pytest.mark.parametrize("arabic", [True, False])
def test_an_empty_check_shows_nothing_internal(web, arabic, second, asks):
    first = ("أكتب الملف الآن؟" if asks else "العدد سبعة.") if arabic else "Shall I write it?" if asks else "Seven."
    plan, _, tokens, parts, saved = web("جهز التقرير" if arabic else "Prepare the report", _plan("Save report.md", "write"),
                                   first, answer=second)
    for text in (tokens, parts, saved):
        assert "[KAZMA" not in text and text.count(first) == 1, text
    assert (("توقّفت المهمة" if arabic else "Task stopped") in saved) is (not asks)
    assert plan.waits_for_information is asks


def test_what_ends_with_a_question():
    from kazma_core.agent.task_check import _ends_with_question as asks

    assert all(asks(t) for t in ("Save it as PDF or Word? 😊", "**Shall I write it?**", "أكتب الملف الآن؟", "(Ready?)\n"))
    assert not any(asks(t) for t in ("", "Two plus two? Four.", "The button says 'Save it?'", "كتب «هل أرسله؟»", "تم؟ نعم.", "It says ‘Save it?’"))


@pytest.mark.parametrize("ask", ["Tell me the title.", "ما العنوان المطلوب؟"])
def test_the_model_says_that_it_waits(web, ask):
    block = _TC("block", "task_plan", dict(action="block", step_id="s1", reason="the title"))
    plan, n, *texts = web("Prepare the report", _plan("Save report.md", "write"), ask, block, answer=ask)
    assert n == 2 and plan.waits_for_information and plan.waiting_on["ref"] == "s1"
    assert all(t.count(ask) == 1 and "Task stopped" not in t for t in texts), texts


def test_a_finished_step_and_a_question_about_the_next(web):
    def steps(*titles):
        return _TC("plan", "task_plan", {"action": "create", "steps": [dict(title=t, kind=k) for t, k in titles]})

    ask = "The total is seven. Shall I save it as PDF or Word?"
    plan, n, *texts = web("Read it and save it", steps(("Read notes.txt", "read"), ("Save it", "write")),
                          _TC("close", "task_plan", {"action": "done", "step_id": "s1"}), answer=ask,
                          text_attachment=dict(name="notes.txt", text="The total is seven. " * 20))
    assert n == 2 and plan.waiting_on["ref"] == "s2" and [s.status for s in plan.steps] == ["done", "blocked"]
    assert all(t.strip() == ask for t in texts), texts


@pytest.mark.parametrize("reply", ["yes", "eu", "نعم"])
def test_the_answer_goes_on_with_the_step_that_asked(web, reply):
    steps = [dict(title=f"Save {name}.md", kind="write") for name in ("one", "two")]
    plan, n, *_ = web("Save both", _TC("plan", "task_plan", dict(action="create", steps=steps)), answer="eu or us?")
    assert n == 2 and plan.waiting_on["ref"] == "s1" and [s.status for s in plan.steps] == ["blocked", "pending"]
    calls = [c for i, name in enumerate(("one", "two"), 1) for c in (
        _TC(f"w{i}", "file_write", {"path": f"{name}.md"}),
        _TC(f"d{i}", "task_plan", dict(action="done", step_id=f"s{i}", call_id=f"w{i}")))]
    plan, n, *_ = web(reply, *calls, answer="Both saved.")
    assert n == 1 and plan.task_state == "done"
