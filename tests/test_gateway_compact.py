"""The compact command changes context without answering an earlier turn again."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from kazma_core.agent import semantic_compact
from kazma_core.agent.graph_builder import build_supervisor_graph
from kazma_core.agent.plan_fence import AUTO_CONTINUE_PROMPT
from kazma_core.agent.state import initial_supervisor_state
from kazma_core.agent.steer import hard_steer_note, soft_steer_note
from kazma_core.agent.task_check import TASK_CHECK_CONTINUE
from kazma_core.agent.turn_identity import stamp
from kazma_core.llm_provider import LLMError
from kazma_core.memory.dual_write import mirror_episode
from kazma_core.safety.prompt_fence import whole_fences
from kazma_core.sessions import directory
from kazma_core.summarizer import estimate_tokens
from kazma_core.time_travel import apply_snapshot_to_thread
from kazma_gateway.agent_handler.graph import _rebuild_turn_messages, create_graph_handler
from kazma_gateway.agent_handler.store import _InMemoryStore
from kazma_gateway.gateway import IncomingMessage
from kazma_ui import i18n
from kazma_ui.thread_locks import thread_mutation
from langgraph.checkpoint.memory import InMemorySaver

from tests import test_chat_commands_act_as_the_account as spaces, test_long_runs_stage3c_approvals_parking as quiet
from tests._no_models import keep_models_out
from tests.test_memory_rewind import mem as mem

THREAD = "gw-telegram-compact"
world = spaces.world
CONFIG = {"configurable": {"thread_id": THREAD, "checkpoint_ns": ""}}
LATEST = [{"role": "user", "content": "What time is dinner?"}, {"role": "assistant", "content": "At six."}]
SMALL = {"en": "There is no earlier context I can shorten.", "ar": "لا يوجد سياق سابق يمكنني اختصاره."}
DONE = {"en": "I shortened the earlier context and kept the latest exchange.", "ar": "اختصرتُ السياق السابق وأبقيتُ آخر سؤال وجوابه."}
FAILED = {"en": "I couldn't confirm that the saved context was shortened.", "ar": "لم أتمكن من التأكد من اختصار السياق المحفوظ."}
BUSY = {"en": "This chat has work in progress. Try again when it finishes.", "ar": "هناك عمل جارٍ في هذه المحادثة. حاول مجددًا بعد انتهائه."}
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
    model, executor = SimpleNamespace(chat=AsyncMock(side_effect=LLMError("provider refused", transient=False))), SimpleNamespace(execute=AsyncMock())
    graph = build_supervisor_graph(
        llm=model, system_prompt="sys", tool_definitions=[], tool_executor=executor,
        cost_breaker=quiet._OpenBreaker(), authority=quiet._QuietAuthority(), tracer=quiet._QuietTracer(), checkpointer=InMemorySaver(),
    )
    send = AsyncMock(return_value=True)
    handler = create_graph_handler(graph, SimpleNamespace(send=send), store=_InMemoryStore())
    async def seed(messages, node="respond"):
        state = {**initial_supervisor_state(thread_id=THREAD, max_iterations=5),
                 "workspace_root": str(tmp_path), "messages": messages}
        await graph.aupdate_state(CONFIG, state, as_node=node)
    async def say(command="/compact"):
        send.reset_mock()
        await handler(IncomingMessage("telegram", "telegram:123", command, context_metadata={"chat_id": 123}))
        send.assert_awaited_once()
        assert send.await_args.args[0].target_id == "telegram:123"
        return send.await_args.args[0].text

    yield SimpleNamespace(graph=graph, lang=request.param, seed=seed, say=say, send=send)
    model.chat.assert_not_awaited()
    executor.execute.assert_not_awaited()


@pytest.fixture
def eight(chat):
    return [m for n in range(1, 9) for m in (
        {"role": "user", "content": f"{'Hotel' if chat.lang == 'en' else 'الفندق'} {n}"}, {"role": "assistant", "content": "OK " * 500})]


@pytest.mark.parametrize("added", [False, True])
@pytest.mark.parametrize("command", ["/undo", "/stop", "/edit Seven", "restore"])
async def test_rewind_keeps_legacy_episodes(chat, mem, eight, command, added):
    for n, q in enumerate(eight[::2], 1):
        assert mirror_episode(session_id=THREAD, turn_number=n, user_text=q["content"], assistant_text="OK")
    await chat.seed(eight)
    assert await chat.say() == DONE[chat.lang]
    saved = (await chat.graph.aget_state(CONFIG)).values["messages"]
    line = [{"role": "user", "content": soft_steer_note("make it short")}, LATEST[1]] if added else []
    await chat.seed([*saved, stamp(LATEST[0].copy(), "a" * 32), LATEST[1], *line])
    if command == "restore":
        await apply_snapshot_to_thread(chat.graph, {"messages": saved}, THREAD)
    else:
        assert ("aborted" if command == "/stop" else "forgot") in await chat.say(command)
    assert mem.db.execute("SELECT count(*) FROM episodes WHERE session_id=? AND tier!='forgotten'", (THREAD,)).fetchone()[0] == 8


async def test_a_restore_spares_the_turn_before_a_command(chat, mem):
    words = [("My sister lands on Monday.", "Tell me a joke."), ("أختي توصل يوم الاثنين.", "قل لي نكتة.")][chat.lang == "ar"]
    first, second = (stamp({"role": "user", "content": w}, c * 32) for w, c in zip(words, "ab", strict=True))
    for n, (w, c) in enumerate(zip(words, "ab", strict=True), 1):
        assert mirror_episode(session_id=THREAD, turn_number=n, user_text=w, assistant_text="OK", metadata={"turn_uid": c * 32})
    await chat.seed([first, LATEST[1], {"role": "user", "content": "/long on"}, LATEST[1], second, LATEST[1]])
    await apply_snapshot_to_thread(chat.graph, {"messages": [first, LATEST[1]]}, THREAD)
    assert [r[0] for r in mem.db.execute("SELECT user_text FROM episodes WHERE tier!='forgotten'")] == [words[0]]


async def test_newest_dropped_question(chat, eight):
    await chat.seed(eight)
    assert await chat.say() == DONE[chat.lang]
    note = (await chat.graph.aget_state(CONFIG)).values["messages"][0]["content"]
    assert eight[-4]["content"] in note and all(q["content"] in note for q in eight[:-2:2])


def test_default_excerpt_order(eight):
    note = semantic_compact.heuristic_dropped_summary(eight)
    assert eight[0]["content"] not in note and note.index("older dropped") < note.index(eight[-6]["content"])
    tools = [{"role": "tool", "name": "t", "content": f"result {n}"} for n in range(9)]
    note = semantic_compact.heuristic_dropped_summary([*eight[:4], *tools])
    assert all(m["content"][:20] in note for m in eight[:4]) and "result 7" in note and "result 6" not in note


async def test_compact_after_stop(chat, mem):
    await chat.seed(LONG[:-1], "supervisor")
    await chat.say("/stop")
    state = await chat.graph.aget_state(CONFIG)
    assert state.next and state.values["task_status"] == "abandoned"
    assert await chat.say() == DONE[chat.lang]


async def test_no_replay(chat):
    await chat.seed(LATEST)
    assert await chat.say() == SMALL[chat.lang]
    assert (await chat.graph.aget_state(CONFIG)).values["messages"] == LATEST


async def test_shortens_the_checkpoint_once(chat, monkeypatch):
    await chat.seed(LONG)
    initial = (await chat.graph.aget_state(CONFIG)).values
    update = chat.graph.aupdate_state
    async def under_lock(*args, **kwargs):
        assert thread_mutation(THREAD).held_by_current_task()
        return await update(*args, **kwargs)
    save = AsyncMock(side_effect=under_lock)
    monkeypatch.setattr(chat.graph, "aupdate_state", save)
    assert await chat.say() == DONE[chat.lang]
    state = await chat.graph.aget_state(CONFIG)
    saved = state.values["messages"]
    assert not state.next and saved[-2:] == LATEST and saved[0] == LONG[0] and estimate_tokens(saved) < estimate_tokens(LONG)
    assert state.values == {**initial, "messages": saved}
    summary = next(m["content"] for m in saved if whole_fences(m["content"], source="compaction"))
    assert "Earlier question" in summary and "Earlier result" in summary
    assert await chat.say() == SMALL[chat.lang]
    save.assert_awaited_once()
    rebuilt = await _rebuild_turn_messages(chat.graph, CONFIG, [], "Another question")
    assert any(m.get("content") == summary for m in rebuilt)
    assert [m["content"] for m in rebuilt if m["role"] == "user"] == [LATEST[0]["content"], "Another question"]


async def test_tool_results_stay_with_the_latest_question(chat):
    before, ask, answer = (("The earlier meeting ", "When do we meet?", "At six.") if chat.lang == "en" else
                           ("الاجتماع السابق ", "متى نلتقي؟", "الساعة السادسة."))
    latest = [{"role": "user", "content": ask}, LONG[2], LONG[3], {"role": "assistant", "content": answer}]
    history = [{"role": "user", "content": before * 500}, LONG[4], *latest]
    await chat.seed(history)
    assert await chat.say() == DONE[chat.lang]
    saved = (await chat.graph.aget_state(CONFIG)).values["messages"]
    assert saved[1:] == latest and before in saved[0]["content"]
    assert estimate_tokens(saved) < estimate_tokens(history)


@pytest.mark.parametrize("prompt", ["continue", "check", "steer", "steer!"])
@pytest.mark.parametrize("older", [False, True])
async def test_added_prompt_keeps_the_whole_exchange(chat, monkeypatch, prompt, older):
    added = {"continue": AUTO_CONTINUE_PROMPT, "check": TASK_CHECK_CONTINUE,
             "steer": soft_steer_note("Check again"), "steer!": hard_steer_note("Check again")}
    ask, answer = ("What time?", "At six.") if chat.lang == "en" else ("في أي ساعة؟", "في السادسة.")
    latest = [{"role": "user", "content": ask}, LONG[2], LONG[3], LONG[4],
              {"role": "user", "content": added[prompt]}, {"role": "assistant", "content": answer}]
    history = [LONG[1], LONG[4], *latest] if older else latest
    await chat.seed(history)
    save = AsyncMock(wraps=chat.graph.aupdate_state)
    monkeypatch.setattr(chat.graph, "aupdate_state", save)
    assert await chat.say() == (DONE if older else SMALL)[chat.lang]
    assert save.await_count == int(older)
    saved = (await chat.graph.aget_state(CONFIG)).values["messages"]
    assert saved[-len(latest):] == latest
    rebuilt = await _rebuild_turn_messages(chat.graph, CONFIG, [], "Next")
    assert rebuilt[-len(latest) - 1:-1] == latest


@pytest.mark.parametrize("authored", [False, True])
async def test_an_identical_prompt_can_be_a_named_question(chat, monkeypatch, authored):
    question = {"role": "user", "content": AUTO_CONTINUE_PROMPT}
    history = [LONG[1], LONG[4], stamp(question, "a" * 32), LATEST[1]] if authored else [
        LONG[2], LONG[3], LONG[4], question, LATEST[1]]
    await chat.seed(history)
    save = AsyncMock(wraps=chat.graph.aupdate_state)
    monkeypatch.setattr(chat.graph, "aupdate_state", save)
    assert await chat.say() == (DONE if authored else SMALL)[chat.lang]
    assert save.await_count == int(authored)
    saved = (await chat.graph.aget_state(CONFIG)).values["messages"]
    assert saved[-2:] == history[-2:] if authored else saved == history


@pytest.mark.parametrize("fault", "empty small active paused read declined summary disabled unfenced write refused ignored cancel".split())
async def test_no_false_success(chat, fault, caplog, monkeypatch):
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
        from langgraph.types import Interrupt
        waiting = SimpleNamespace(values={"messages": initial}, next=("tool_worker",), tasks=(
            SimpleNamespace(interrupts=(Interrupt(value={"type": "hitl_approval"}, id="waiting"),)),))
        monkeypatch.setattr(chat.graph, "aget_state", AsyncMock(return_value=waiting))
    if fault == "read":
        monkeypatch.setattr(chat.graph, "aget_state", AsyncMock(side_effect=failure))
    if fault == "disabled":
        monkeypatch.setenv("KAZMA_SEMANTIC_COMPACT", "0")
    if fault in ("summary", "declined", "unfenced"):
        made = [{"role": "system", "content": "untrusted text"}] if fault == "unfenced" else None
        monkeypatch.setattr(semantic_compact, "inject_summary_of_dropped",
                            AsyncMock(side_effect=failure if fault == "summary" else None, return_value=made))
    if fault in ("write", "cancel"):
        save.side_effect = failure if fault == "write" else asyncio.CancelledError()
    if fault == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await chat.say()
        chat.send.assert_not_awaited()
    else:
        words = SMALL if fault in ("empty", "small") else BUSY if fault in ("active", "paused") else FAILED
        assert await chat.say() == words[chat.lang]
    assert "sensitive test string" not in caplog.text
    assert (await read(CONFIG)).values.get("messages", []) == initial
    assert save.await_count == int(fault in ("write", "refused", "ignored", "cancel"))


async def test_does_not_queue_behind_another_turn(chat):
    await chat.seed(LONG)
    async with thread_mutation(THREAD):
        # A bare coroutine can run on the lock owner itself with wait_for.
        assert await asyncio.wait_for(asyncio.gather(chat.say()), timeout=5) == [BUSY[chat.lang]]
    assert (await chat.graph.aget_state(CONFIG)).values["messages"] == LONG


async def test_unconfirmed_write_is_not_repeated(chat, monkeypatch, caplog):
    await chat.seed(LONG)
    read = chat.graph.aget_state
    save = AsyncMock(wraps=chat.graph.aupdate_state)
    monkeypatch.setattr(chat.graph, "aupdate_state", save)
    reads = [await read(CONFIG)] * 2 + [OSError("private failure")]
    monkeypatch.setattr(chat.graph, "aget_state", AsyncMock(side_effect=reads))
    assert await chat.say() == FAILED[chat.lang] and "private failure" not in caplog.text
    save.assert_awaited_once()
    assert (await read(CONFIG)).values["messages"][-2:] == LATEST


async def test_failed_delivery_is_reported_once(chat, caplog):
    chat.send.return_value = False
    assert await chat.say() == SMALL[chat.lang]
    assert "/compact reply not delivered" in caplog.text


def test_opener_rule_still_applies(world, monkeypatch):
    refusal = Mock(return_value=("not_your_chat", "Dana"))
    change = AsyncMock()
    monkeypatch.setattr("kazma_ui.hitl_answerers.turn_control_refusal", refusal)
    monkeypatch.setattr("kazma_gateway.agent_handler.graph._compact_checkpoint", change)
    spaces._say(world, "/compact")
    assert refusal.call_args.args[1] == "reset"
    assert len(world.sent) == 1 and "Dana" in world.sent[0][1]
    change.assert_not_awaited()
