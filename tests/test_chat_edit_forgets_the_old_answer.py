"""``/edit`` in a chat app takes the old answer back everywhere; ``/undo`` too.

If any copy stays, it comes back: in the chat, in memory, or in a search of past chats. If the wrong turn is picked, a
good answer is lost and its memory with it. All is real but the model. Found on 2026-12-25: the next message brought the
old answer back into the stored chat; memory kept it after two look-ups, or a word the person added meanwhile."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_core.agent.graph_builder import build_supervisor_graph
from kazma_core.agent.plan_fence import AUTO_CONTINUE_PROMPT
from kazma_core.agent.steer import is_steer_row, opens_turn, push_soft_steer
from kazma_core.agent.tool_registry import LocalToolRegistry
from kazma_core.authority import create_authority
from kazma_core.cost_breaker import create_cost_breaker
from kazma_core.llm_provider import LLMResponse, ToolCall
from kazma_core.memory import consolidator, forget, turn_reconcile, worker_bootstrap
from kazma_core.memory.recall import format_recall_block, recall
from kazma_core.memory.transcript_recall import search_transcripts
from kazma_core.safety import hitl_gates
from kazma_core.tracing import KazmaTracer
from kazma_gateway.agent_handler.graph import create_graph_handler
from kazma_gateway.agent_handler.store import _InMemoryStore
from kazma_gateway.gateway import IncomingMessage
from kazma_ui.session_manager import SessionManager, set_session_manager
from kazma_ui.thread_rewind import take_back_answer
from tests import _tt_graph as tt
from tests._memory_plant import open_mem
from tests._no_models import drain_background_memory, finish_turn_memory, keep_models_out

#: What is said: turn 1 stays; turn 2's answer is edited; what each holds.
SAID = {
    "en": SimpleNamespace(first="My name is Nadia.", hello="Nice to meet you, Nadia.",
        question="I live in Lisbon. Which line goes to the office?", old="Take the quokkahaven line.",
        old_word="quokkahaven", city="Lisbon", new="Take the green line.", then="thanks, and when?"),
    "ar": SimpleNamespace(first="My name is Nadia.", hello="أهلا نادية.",
        question="أنا أسكن في مسقط. أي خط يصل إلى المكتب؟", old="اركبي خط الزمردة إلى المكتب.",
        old_word="الزمردة", city="مسقط", new="اركبي الخط الأخضر.", then="شكرا، ومتى؟"),
}
EN, AR = SAID["en"], SAID["ar"]
WAITS = {"en": "An approval is waiting", "ar": "طلب موافقة ينتظر"}


class _Model:
    """Answers each question as told, and keeps what it was sent."""

    def __init__(self, thread: str) -> None:
        self.thread = thread
        self.answers: dict[str, list[str]] = {}
        self.sent: list[list[dict]] = []
        self.steps: list[str] = []  # each: a look-up before the answer, and what the person adds meanwhile

    async def chat(self, *, messages: list[dict], **_):
        self.sent.append([dict(m) for m in messages])
        look = ToolCall(id=f"call-{len(self.sent)}", name="look", arguments={"at": len(self.sent)})
        said = {"model": "stub", "usage": {"total_tokens": 1}, "cost_usd": 0.0}
        if self.steps:
            push_soft_steer(self.thread, self.steps.pop(0))
            return LLMResponse(content="", tool_calls=[look], finish_reason="tool_calls", **said)
        left = self.answers.get(next(str(m["content"]) for m in reversed(messages) if opens_turn(m))) or ["Done."]
        now = left.pop(0) if len(left) > 1 else left[0]
        return LLMResponse(content=now, tool_calls=[], finish_reason="stop", **said)


@pytest.fixture()
def world(tmp_path, monkeypatch):
    keep_models_out(monkeypatch, llm=False)
    monkeypatch.setenv("KAZMA_COMMITMENT_ENABLED", "0")
    set_session_manager(store := SessionManager(db_path=str(tmp_path / "chat_sessions.db")))
    for mem in open_mem(tmp_path, monkeypatch):
        mem.store, mem.uid = store, str(uuid.uuid4().int % 10**8)
        mem.model = _Model(f"gw-telegram-{mem.uid}")
        mem.thread = mem.model.thread
        yield mem
        drain_background_memory()
    store.close()


@asynccontextmanager
async def _chat(world, build=None):
    """``say(text)``: one Telegram message, its answers, and its memory written."""
    async with tt.open_saver("sqlite", world.dir) as saver:
        world.graph = build(saver) if build else build_supervisor_graph(
            llm=world.model, system_prompt="You are Kazma.", tool_definitions=[],
            tool_executor=LocalToolRegistry(include_builtins=False), cost_breaker=create_cost_breaker(),
            authority=create_authority(model="test", window=128000), tracer=KazmaTracer(backend="console"),
            checkpointer=saver)
        manager = SimpleNamespace(send=AsyncMock(), adapters=[])
        handler = create_graph_handler(graph=world.graph, manager=manager, store=_InMemoryStore())

        async def say(text: str) -> str:
            manager.send.reset_mock()
            await handler(IncomingMessage("telegram", f"telegram:{world.uid}", text, context_metadata={
                "chat_id": int(world.uid), "user_id": int(world.uid), "chat_type": "private", "username": "nadia"}))
            assert await asyncio.to_thread(finish_turn_memory, settle=0) == []
            return "\n".join(c.args[0].text for c in manager.send.await_args_list)

        yield say


def _page(world) -> list[tuple[str, str]]:
    """The stored chat's questions and answers, as the web page and the search of past chats read them."""
    chat = world.store.get_by_thread_id(world.thread)
    return [(m["role"], m["content"]) for m in chat.messages if not is_steer_row(m)]


def _remembered(world, query: str) -> str:
    """What another chat of the person gets for *query*: recall, and past chats."""
    found = format_recall_block(recall(query, tenant_id="default", local_only=True, conn=world.db))
    return " | ".join([found, *(h["snippet"] for h in search_transcripts(query, tenant_id="default"))])


def _maintenance(world) -> None:
    """What runs later: the writer of turns missing from memory, and the forgets still due."""
    turn_reconcile._reconcile(world.db, ("", ""), time.monotonic() + 60, time.time() + 3600)
    forget.converge()


async def _two_turns(world, say, words, steps=()) -> None:
    world.model.answers = {words.first: [words.hello], words.question: [words.old]}
    assert await say(words.first) == words.hello
    world.model.steps = list(steps)
    assert await say(words.question) == words.old
    if any(steps):  # added on the web page: its own row there
        with world.store.transact(world.thread) as chat:
            chat.messages.insert(-1, {"role": "user", "content": f"/steer {steps[0]}", "steer": True})


@pytest.mark.parametrize("command", ["/edit", "/undo"])
@pytest.mark.parametrize("steps", [[], ["", ""], ["القطار فقط"]], ids=["answered", "looked-up-twice", "steered"])
@pytest.mark.parametrize("lang", ["en", "ar"])
def test_the_old_answer_is_gone_from_the_chat_and_from_memory(world, lang, steps, command):
    words = SAID[lang]

    async def run() -> None:
        async with _chat(world) as say:
            await _two_turns(world, say, words, steps)
            assert words.old_word in _remembered(world, words.old), "the test must find it first"
            assert words.city in _remembered(world, words.question)
            said = await say(f"/edit {words.new}" if command == "/edit" else "/undo")
            assert "forgot what Kazma remembered" in said, said
            corrected = [("assistant", words.new)] if command == "/edit" else []
            chat = [("user", words.first), ("assistant", words.hello), ("user", words.question), *corrected]
            assert _page(world) == chat, "the stored chat does not show what the person left there"
            assert words.old_word not in _remembered(world, words.old)

            await say(words.then)
            later = [*chat, ("user", words.then), ("assistant", "Done.")]
            assert _page(world) == later, "the old answer came back into the stored chat"
            seen = " ".join(str(m["content"]) for m in world.model.sent[-1])
            assert words.old_word not in seen, "the model was sent the old answer again"
            roles = [m["role"] for m in world.model.sent[-1]]
            assert "tool" not in roles or command == "/edit" or any(steps), "the look-ups of the old answer are left"
            assert command == "/undo" or words.new in seen, "the model was not sent the correction"

    tt.run(run())
    _maintenance(world)
    assert words.old_word not in _remembered(world, words.old), "memory gives the old answer again"
    assert words.city not in _remembered(world, words.question), "memory still states the old question's fact"
    assert "Nadia" in _remembered(world, "what is my name?"), "the turn before it was forgotten too"


def test_a_memory_written_after_the_edit_does_not_bring_the_old_answer(world, monkeypatch):
    """Memory was busy: the turns wait in its queue, and are written only after the edit."""
    async def run() -> None:
        async with _chat(world) as say:
            with monkeypatch.context() as busy:
                busy.setattr(consolidator, "_v2_extract_sem", threading.Semaphore(0))
                await _two_turns(world, say, EN)
            waiting = [json.loads(p) for (p,) in world.ops.execute(
                "SELECT payload_json FROM memory_task_queue WHERE task_type = 'post_turn_memory' ORDER BY rowid")]
            assert [p["assistant_text"] for p in waiting] == [EN.hello, EN.old]
            await say(f"/edit {EN.new}")
            for payload in waiting:  # a worker that had already taken them
                await worker_bootstrap._handle_post_turn_memory(payload)

    tt.run(run())
    assert EN.old_word not in _remembered(world, EN.old)
    assert EN.city not in _remembered(world, EN.question)
    assert "Nadia" in _remembered(world, "what is my name?"), "the queue wrote nothing at all"


def test_the_same_question_asked_before_keeps_its_answer_and_its_memory(world):
    asked = "Which line goes to the office?"
    world.model.answers = {asked: ["Take the walrusford line.", "Take the quokkahaven line."]}
    times: list[list[str]] = []

    async def run() -> None:
        async with _chat(world) as say:
            for text in (asked, "thanks", asked, "/edit Take the green line.", "and when?"):
                await say(text)
                rows = world.store.get_by_thread_id(world.thread).messages
                times.append([m["ts"] for m in rows if m["role"] == "user"])

    tt.run(run())
    assert _page(world)[:6] == [
        ("user", asked), ("assistant", "Take the walrusford line."), ("user", "thanks"), ("assistant", "Done."),
        ("user", asked), ("assistant", "Take the green line.")]
    assert "walrusford" in _remembered(world, "the walrusford line"), "the first answer's memory was taken"
    assert "quokkahaven" not in _remembered(world, "the quokkahaven line")
    # A stored question keeps the time it was asked, whatever is said after it.
    assert all(later[:len(now)] == now for now, later in zip(times, times[1:], strict=False)), times


@pytest.mark.parametrize(("text", "told"), [
    ("/edit", "Usage"), ("/edit   ", "Usage"), ("/edit-in-place is what I want", "Done."), ("/editor me", "Unknown"),
    (f"/edit {AR.new}", "يجري دور")])
def test_only_the_command_with_a_text_changes_anything(world, text, told):
    """And not while a "yes" is being carried out (the last row)."""
    async def run() -> str:
        async with _chat(world) as say:
            await _two_turns(world, say, EN)
            if text.endswith(AR.new):
                hitl_gates.register_gate(hitl_gates.GateRow(gate_id="g1", thread_id=world.thread, tool="rm"))
                hitl_gates.claim_gate("g1", "approve", "owner")
            return await say(text)

    said = tt.run(run())
    assert told in said and "✅" not in said, said
    assert ("assistant", EN.old) in _page(world), "the last answer was replaced"
    assert EN.old_word in _remembered(world, EN.old), "the last answer was forgotten"


@pytest.mark.parametrize(("text", "langs"), [
    ("/undo", ["en", "ar"]), (f"/edit {EN.new}", ["en"]), (f"/edit {AR.new}", ["ar"])])
def test_a_waiting_approval_keeps_its_question(world, text, langs):
    """Taken back, the card would stay on the screen, and a "yes" would answer nothing."""
    async def run() -> str:
        async with _chat(world, lambda saver: tt.build_graph(None, [], saver)) as say:
            await tt.run_turn(world.graph, world.thread, "rm:build")
            state, of_chat = world.graph.aget_state, tt.config(world.thread)
            before, said, after = await state(of_chat), await say(text), await state(of_chat)
            assert tt.live_interrupt(after)[0] == tt.live_interrupt(before)[0] != "", "the card's question is gone"
            assert after.values["messages"] == before.values["messages"]
            return said

    said = tt.run(run())
    assert [lang for lang in WAITS if WAITS[lang] in said] == langs and "(rm)" in said and "✅" not in said, said


def test_only_the_answers_of_that_turn_leave_the_stored_chat(world):
    """The same question asked again is another turn, also in a chat from before turns had names; Kazma's own "go on"
    is none; a turn stored later is not this one. It is the chat the person named, not its empty twin."""
    rows = [("user", "أي خط؟"), ("assistant", "الأول"), ("user", "أي خط؟"), ("assistant", "نصف"),
            ("user", AUTO_CONTINUE_PROMPT), ("assistant", "النصف الثاني"), ("user", "ومتى؟"), ("assistant", "الآن.")]
    stored = [{"role": r, "content": c} for r, c in rows]
    for name, title, said in (("web-1", "رحلتي", stored), (world.thread, "", [])):
        world.store.get_or_create(name)
        with world.store.transact(name) as chat:
            chat.thread_id, chat.title, chat.messages = world.thread, title, list(said)
    assert take_back_answer(world.thread, stored[:5], "الأخضر")
    left = [(m["role"], m["content"]) for m in world.store.get("web-1").messages]
    assert left == [*rows[:3], rows[4], ("assistant", "الأخضر"), *rows[6:]]
    for first, later in (({"turn_uid": "turn-1"}, {}), ({}, {"turn_uid": "turn-2"})):  # only one has a name
        with world.store.transact("web-1") as chat:
            chat.messages = [asked := {**stored[0], **first}, stored[1], {**stored[2], **later}, stored[3]]
        assert take_back_answer(world.thread, [asked])
        assert [m["content"] for m in world.store.get("web-1").messages] == ["أي خط؟", "أي خط؟", "نصف"]


def test_the_person_is_told_what_could_not_be_taken_back(world, monkeypatch):
    """Memory is locked, and the stored chat lacks the question: neither is called done; memory is put right later."""
    async def run() -> str:
        async with _chat(world) as say:
            await _two_turns(world, say, EN)
            with world.store.transact(world.thread) as chat:
                del chat.messages[2:]
            with monkeypatch.context() as broken:
                broken.setattr(forget, "_open", Mock(side_effect=sqlite3.OperationalError("database is locked")))
                return await say(f"/edit {EN.new}")

    said = tt.run(run())
    assert "Memory could not be updated yet" in said and "web page still shows the old answer" in said, said
    assert "forgot what" not in said and "locked" not in said, said
    assert _page(world) == [("user", EN.first), ("assistant", EN.hello)], "another turn's answer was changed"
    assert EN.old_word in _remembered(world, EN.old), "the test must find it first"
    _maintenance(world)
    assert EN.old_word not in _remembered(world, EN.old)
