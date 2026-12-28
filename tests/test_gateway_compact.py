"""The compact command changes context without answering an earlier turn again."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from kazma_core.agent.graph_builder import build_supervisor_graph
from kazma_core.agent.state import initial_supervisor_state
from kazma_core.llm_provider import LLMError
from kazma_core.sessions import directory
from kazma_gateway.agent_handler.graph import create_graph_handler
from kazma_gateway.agent_handler.store import _InMemoryStore
from kazma_gateway.gateway import IncomingMessage
from kazma_ui import i18n
from langgraph.checkpoint.memory import InMemorySaver

from tests import test_chat_commands_act_as_the_account as spaces
from tests import test_long_runs_stage3c_approvals_parking as quiet
from tests._no_models import keep_models_out

THREAD = "gw-telegram-compact"
CONFIG = {"configurable": {"thread_id": THREAD, "checkpoint_ns": ""}}
LATEST = [{"role": "user", "content": "What time is dinner?"}, {"role": "assistant", "content": "At six."}]
SMALL = {"en": "There is no earlier context I can shorten.", "ar": "لا يوجد سياق سابق يمكنني اختصاره."}
DONE = {"en": "I shortened the earlier context and kept the latest exchange.",
        "ar": "اختصرتُ السياق السابق وأبقيتُ آخر سؤال وجوابه."}
FAILED = {"en": "I couldn't confirm that the saved context was shortened.",
          "ar": "لم أتمكن من التأكد من اختصار السياق المحفوظ."}
BUSY = {"en": "This chat has work in progress. Try again when it finishes.",
        "ar": "هناك عمل جارٍ في هذه المحادثة. حاول مجددًا بعد انتهائه."}
LONG = [
    {"role": "system", "content": "Keep this instruction."},
    {"role": "user", "content": "Earlier question " + "word " * 2100},
    {"role": "assistant", "content": "", "tool_calls": [{"id": "a", "function": {"name": "read_file"}}]},
    {"role": "tool", "name": "read_file", "tool_call_id": "a", "content": "Earlier result " * 300},
    {"role": "assistant", "content": "Earlier answer."},
    *LATEST,
]


@pytest.fixture(params=["en", "ar"])
def chat(request, monkeypatch, tmp_path):
    keep_models_out(monkeypatch)
    i18n.set_install_language(request.param)
    monkeypatch.setattr(directory, "find_mouth_thread", lambda *a, **kw: THREAD)
    monkeypatch.setattr(directory, "remember_sender_thread", lambda *a: None)
    model = SimpleNamespace(chat=AsyncMock(side_effect=LLMError("provider refused", transient=False)))
    executor = SimpleNamespace(execute=AsyncMock())
    graph = build_supervisor_graph(
        llm=model, system_prompt="sys", tool_definitions=[], tool_executor=executor,
        cost_breaker=quiet._OpenBreaker(), authority=quiet._QuietAuthority(),
        tracer=quiet._QuietTracer(), checkpointer=InMemorySaver(),
    )
    send = AsyncMock(return_value=True)
    handler = create_graph_handler(graph, SimpleNamespace(send=send), store=_InMemoryStore())

    async def seed(messages):
        state = {**initial_supervisor_state(thread_id=THREAD, max_iterations=5),
                 "workspace_root": str(tmp_path), "messages": messages}
        await graph.aupdate_state(CONFIG, state, as_node="respond")

    async def compact():
        send.reset_mock()
        await handler(IncomingMessage("telegram", "telegram:123", "/compact", context_metadata={"chat_id": 123}))
        send.assert_awaited_once()
        assert send.await_args.args[0].target_id == "telegram:123"
        return send.await_args.args[0].text

    return SimpleNamespace(graph=graph, lang=request.param, seed=seed, compact=compact,
                           model=model, executor=executor, send=send)


async def test_no_replay(chat):
    await chat.seed(LATEST)
    reply = await chat.compact()
    saved = (await chat.graph.aget_state(CONFIG)).values["messages"]
    observed = chat.model.chat.await_count, reply, saved[-1]["content"]
    assert observed == (0, SMALL[chat.lang], "At six."), observed
    assert saved == LATEST
    chat.executor.execute.assert_not_awaited()


async def test_shortens_the_checkpoint_once(chat, monkeypatch):
    from kazma_core.safety.prompt_fence import whole_fences
    from kazma_core.summarizer import estimate_tokens
    from kazma_gateway.agent_handler.graph import _rebuild_turn_messages
    from kazma_ui.thread_locks import thread_mutation

    await chat.seed(LONG)
    initial = (await chat.graph.aget_state(CONFIG)).values
    update = chat.graph.aupdate_state

    async def under_lock(*args, **kwargs):
        assert thread_mutation(THREAD).held_by_current_task()
        return await update(*args, **kwargs)

    save = AsyncMock(side_effect=under_lock)
    monkeypatch.setattr(chat.graph, "aupdate_state", save)
    assert await chat.compact() == DONE[chat.lang]
    state = await chat.graph.aget_state(CONFIG)
    saved = state.values["messages"]
    assert not state.next and saved[-2:] == LATEST and saved[0] == LONG[0]
    assert estimate_tokens(saved) < estimate_tokens(LONG)
    assert state.values == {**initial, "messages": saved}
    summary = next(m["content"] for m in saved if whole_fences(m["content"], source="compaction"))
    assert "Earlier question" in summary and "Earlier result" in summary
    assert await chat.compact() == SMALL[chat.lang]
    save.assert_awaited_once()
    rebuilt = await _rebuild_turn_messages(chat.graph, CONFIG, [], "Another question")
    assert any(m.get("content") == summary for m in rebuilt)
    assert [m["content"] for m in rebuilt if m["role"] == "user"] == [LATEST[0]["content"], "Another question"]
    chat.model.chat.assert_not_awaited()
    chat.executor.execute.assert_not_awaited()


async def test_tool_results_stay_with_the_latest_question(chat):
    from kazma_core.summarizer import estimate_tokens

    before, ask, answer = {
        "en": ("The earlier meeting ", "When do we meet?", "At six."),
        "ar": ("الاجتماع السابق ", "متى نلتقي؟", "الساعة السادسة."),
    }[chat.lang]
    latest = [{"role": "user", "content": ask}, LONG[2], LONG[3], {"role": "assistant", "content": answer}]
    history = [{"role": "user", "content": before * 500}, LONG[4], *latest]
    await chat.seed(history)
    assert await chat.compact() == DONE[chat.lang]
    saved = (await chat.graph.aget_state(CONFIG)).values["messages"]
    assert saved[1:] == latest and before in saved[0]["content"]
    assert estimate_tokens(saved) < estimate_tokens(history)
    chat.model.chat.assert_not_awaited()
    chat.executor.execute.assert_not_awaited()


@pytest.mark.parametrize("prompt", ["continue", "check", "steer", "steer!"])
@pytest.mark.parametrize("older", [False, True])
async def test_added_prompt_keeps_the_whole_exchange(chat, monkeypatch, prompt, older):
    from kazma_core.agent.plan_fence import AUTO_CONTINUE_PROMPT
    from kazma_core.agent.steer import hard_steer_note, soft_steer_note
    from kazma_core.agent.task_check import TASK_CHECK_CONTINUE
    from kazma_gateway.agent_handler.graph import _rebuild_turn_messages

    added = {"continue": AUTO_CONTINUE_PROMPT, "check": TASK_CHECK_CONTINUE,
             "steer": soft_steer_note("Check again"), "steer!": hard_steer_note("Check again")}
    ask, answer = ("What time?", "At six.") if chat.lang == "en" else ("في أي ساعة؟", "في السادسة.")
    latest = [{"role": "user", "content": ask}, LONG[2], LONG[3], LONG[4],
              {"role": "user", "content": added[prompt]}, {"role": "assistant", "content": answer}]
    history = [LONG[1], LONG[4], *latest] if older else latest
    await chat.seed(history)
    save = AsyncMock(wraps=chat.graph.aupdate_state)
    monkeypatch.setattr(chat.graph, "aupdate_state", save)
    assert await chat.compact() == (DONE if older else SMALL)[chat.lang]
    assert save.await_count == int(older)
    saved = (await chat.graph.aget_state(CONFIG)).values["messages"]
    assert saved[-len(latest):] == latest
    rebuilt = await _rebuild_turn_messages(chat.graph, CONFIG, [], "Next")
    assert rebuilt[-len(latest) - 1:-1] == latest
    chat.model.chat.assert_not_awaited()
    chat.executor.execute.assert_not_awaited()


@pytest.mark.parametrize("authored", [False, True])
async def test_an_identical_prompt_can_be_a_named_question(chat, monkeypatch, authored):
    from kazma_core.agent.plan_fence import AUTO_CONTINUE_PROMPT
    from kazma_core.agent.turn_identity import stamp

    question = {"role": "user", "content": AUTO_CONTINUE_PROMPT}
    history = [LONG[1], LONG[4], stamp(question, "a" * 32), LATEST[1]] if authored else [
        LONG[2], LONG[3], LONG[4], question, LATEST[1]]
    await chat.seed(history)
    save = AsyncMock(wraps=chat.graph.aupdate_state)
    monkeypatch.setattr(chat.graph, "aupdate_state", save)
    assert await chat.compact() == (DONE if authored else SMALL)[chat.lang]
    assert save.await_count == int(authored)
    saved = (await chat.graph.aget_state(CONFIG)).values["messages"]
    assert saved[-2:] == history[-2:] if authored else saved == history


@pytest.mark.parametrize("fault", ["empty", "small", "active", "paused", "read", "declined", "summary", "disabled", "unfenced",
                                   "write", "refused", "ignored", "cancel"])
async def test_no_false_success(chat, fault, caplog, monkeypatch):
    from kazma_core.agent import semantic_compact

    initial = [] if fault == "empty" else LATEST * 2 if fault == "small" else LONG
    if initial:
        await chat.seed(initial)
    read = chat.graph.aget_state
    failure = OSError("sensitive test string")
    save = AsyncMock(return_value=False if fault == "refused" else CONFIG)
    monkeypatch.setattr(chat.graph, "aupdate_state", save)
    if fault == "active":
        monkeypatch.setattr("kazma_ui.active_turns.is_turn_running", lambda _: True)
    if fault == "paused":
        waiting = SimpleNamespace(values={"messages": initial}, next=("tool_worker",))
        monkeypatch.setattr(chat.graph, "aget_state", AsyncMock(return_value=waiting))
    if fault == "read":
        monkeypatch.setattr(chat.graph, "aget_state", AsyncMock(side_effect=failure))
    if fault == "disabled":
        monkeypatch.setenv("KAZMA_SEMANTIC_COMPACT", "0")
    if fault == "unfenced":
        monkeypatch.setattr(semantic_compact, "inject_summary_of_dropped",
                            AsyncMock(return_value=[{"role": "system", "content": "untrusted text"}]))
    if fault in ("summary", "declined"):
        monkeypatch.setattr(semantic_compact, "inject_summary_of_dropped",
                            AsyncMock(side_effect=failure if fault == "summary" else None, return_value=None))
    if fault in ("write", "cancel"):
        save.side_effect = failure if fault == "write" else asyncio.CancelledError()
    if fault == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await chat.compact()
        chat.send.assert_not_awaited()
    else:
        words = SMALL if fault in ("empty", "small") else BUSY if fault in ("active", "paused") else FAILED
        assert await chat.compact() == words[chat.lang]
    assert "sensitive test string" not in caplog.text
    assert (await read(CONFIG)).values.get("messages", []) == initial
    assert save.await_count == int(fault in ("write", "refused", "ignored", "cancel"))
    chat.model.chat.assert_not_awaited()
    chat.executor.execute.assert_not_awaited()


async def test_does_not_queue_behind_another_turn(chat):
    from kazma_ui.thread_locks import thread_mutation

    await chat.seed(LONG)
    async with thread_mutation(THREAD):
        # A bare coroutine can run on the lock owner itself with wait_for.
        replies = await asyncio.wait_for(asyncio.gather(chat.compact()), timeout=5)
        assert replies == [BUSY[chat.lang]]
    assert (await chat.graph.aget_state(CONFIG)).values["messages"] == LONG


async def test_unconfirmed_write_is_not_repeated(chat, monkeypatch, caplog):
    await chat.seed(LONG)
    read = chat.graph.aget_state
    save = AsyncMock(wraps=chat.graph.aupdate_state)
    monkeypatch.setattr(chat.graph, "aupdate_state", save)
    monkeypatch.setattr(chat.graph, "aget_state", AsyncMock(side_effect=[await read(CONFIG), OSError("private failure")]))
    assert await chat.compact() == FAILED[chat.lang]
    assert "private failure" not in caplog.text
    save.assert_awaited_once()
    assert (await read(CONFIG)).values["messages"][-2:] == LATEST
    chat.model.chat.assert_not_awaited()


async def test_failed_delivery_is_reported_once(chat, caplog):
    chat.send.return_value = False
    assert await chat.compact() == SMALL[chat.lang]
    assert "/compact reply not delivered" in caplog.text


world = spaces.world


def test_opener_rule_still_applies(world, monkeypatch):
    refusal = Mock(return_value=("not_your_chat", "Dana"))
    change = AsyncMock()
    monkeypatch.setattr("kazma_ui.hitl_answerers.turn_control_refusal", refusal)
    monkeypatch.setattr("kazma_gateway.agent_handler.graph._compact_checkpoint", change)
    spaces._say(world, "/compact")
    assert refusal.call_args.args[1] == "reset"
    assert len(world.sent) == 1 and "Dana" in world.sent[0][1]
    change.assert_not_awaited()
