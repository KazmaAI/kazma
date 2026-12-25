"""``/edit`` in a chat app takes the old answer back everywhere.

A person corrects Kazma's last answer with ``/edit <text>`` and is told that
the old one is forgotten. If any copy stays, the wrong answer comes back:
in the chat, in what memory recalls, or in a search of past chats. If the
command picks the wrong turn, a good answer is lost and its memory with it.

Everything is real except the model: the gateway's handler, the supervisor
graph on the SQLite checkpoint, the memory database and the stored chats. The
person writes in Telegram, a finished turn becomes a memory by itself, and
memory is asked from another chat. ``/undo`` shares the path and is held to
the same.

Found on 2026-12-25: with the next message the old answer came back into the
stored chat, under the new question, and the search of past chats gave it.
"""

from __future__ import annotations

import asyncio
import sqlite3
import time
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from tests import _tt_graph as tt
from tests._no_models import drain_background_memory, finish_turn_memory, keep_models_out

#: What is said: turn 1 stays; turn 2's answer is edited; what each holds.
SAID = {
    "en": SimpleNamespace(
        first="My name is Nadia.", hello="Nice to meet you, Nadia.",
        question="I live in Lisbon. Which line goes to the office?", old="Take the quokkahaven line.",
        old_word="quokkahaven", city="Lisbon", new="Take the green line.", then="thanks, and when?"),
    "ar": SimpleNamespace(
        first="My name is Nadia.", hello="أهلا نادية.",
        question="أنا أسكن في مسقط. أي خط يصل إلى المكتب؟", old="اركبي خط الزمردة إلى المكتب.",
        old_word="الزمردة", city="مسقط", new="اركبي الخط الأخضر.", then="شكرا، ومتى؟"),
}


class _Model:
    """Answers each question as told, and keeps what it was sent."""

    def __init__(self) -> None:
        self.answers: dict[str, list[str]] = {}
        self.sent: list[list[dict]] = []

    async def chat(self, *, messages: list[dict], **_: Any) -> Any:
        from kazma_core.llm_provider import LLMResponse

        self.sent.append([dict(m) for m in messages])
        asked = next(str(m["content"]) for m in reversed(messages) if m["role"] == "user")
        left = self.answers.get(asked) or ["Done."]
        return LLMResponse(content=left.pop(0) if len(left) > 1 else left[0], tool_calls=[],
                           finish_reason="stop", model="stub", usage={"total_tokens": 1}, cost_usd=0.0)


@pytest.fixture()
def world(tmp_path, monkeypatch):
    from kazma_core.memory import dual_write
    from kazma_core.memory.schema_v2 import ensure_ops_schema, ensure_primary_schema
    from kazma_ui.session_manager import SessionManager, set_session_manager

    keep_models_out(monkeypatch, llm=False)
    monkeypatch.setenv("KAZMA_COMMITMENT_ENABLED", "0")
    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("KAZMA_MEMORY_STATE_DB", str(tmp_path / "memory_state.db"))
    monkeypatch.setenv("KAZMA_MEMORY_OPS_DB", str(tmp_path / "memory_ops.db"))
    monkeypatch.setattr("kazma_core.memory.embedder.encode_text_to_blob", lambda text: None)
    db = sqlite3.connect(str(tmp_path / "memory_state.db"), check_same_thread=False)
    db.row_factory = sqlite3.Row
    ensure_primary_schema(db)
    ops = sqlite3.connect(str(tmp_path / "memory_ops.db"))
    ensure_ops_schema(ops)
    ops.close()
    dual_write._reset_mirror()
    store = SessionManager(db_path=str(tmp_path / "chat_sessions.db"))
    set_session_manager(store)
    uid = str(uuid.uuid4().int % 10**8)
    yield SimpleNamespace(db=db, dir=tmp_path, store=store, model=_Model(), uid=uid, thread=f"gw-telegram-{uid}")
    drain_background_memory()
    dual_write._reset_mirror()
    db.close()
    store.close()


@asynccontextmanager
async def _chat(world):
    """``say(text)``: one Telegram message, its answers, and its memory written."""
    from kazma_core.agent.graph_builder import build_supervisor_graph
    from kazma_core.agent.tool_registry import LocalToolRegistry
    from kazma_core.authority import create_authority
    from kazma_core.cost_breaker import create_cost_breaker
    from kazma_core.tracing import KazmaTracer
    from kazma_gateway.agent_handler.graph import create_graph_handler
    from kazma_gateway.agent_handler.store import _InMemoryStore
    from kazma_gateway.gateway import IncomingMessage

    async with tt.open_saver("sqlite", world.dir) as saver:
        graph = build_supervisor_graph(
            llm=world.model, system_prompt="You are Kazma.", tool_definitions=[],
            tool_executor=LocalToolRegistry(include_builtins=False), cost_breaker=create_cost_breaker(),
            authority=create_authority(model="test", window=128000), tracer=KazmaTracer(backend="console"),
            checkpointer=saver)
        manager = SimpleNamespace(send=AsyncMock(), adapters=[])
        handler = create_graph_handler(graph=graph, manager=manager, store=_InMemoryStore())

        async def say(text: str) -> str:
            manager.send.reset_mock()
            await handler(IncomingMessage("telegram", f"telegram:{world.uid}", text, context_metadata={
                "chat_id": int(world.uid), "user_id": int(world.uid), "chat_type": "private", "username": "nadia"}))
            assert await asyncio.to_thread(finish_turn_memory, settle=0) == []
            return "\n".join(c.args[0].text for c in manager.send.await_args_list)

        yield say


def _page(world) -> list[tuple[str, str]]:
    """The stored chat, as the web page and the search of past chats read it."""
    return [(m["role"], m["content"]) for m in world.store.get_by_thread_id(world.thread).messages]


def _remembered(world, query: str) -> str:
    """What another chat of the person gets for *query*: recall, and past chats."""
    from kazma_core.memory.recall import format_recall_block, recall
    from kazma_core.memory.transcript_recall import search_transcripts

    found = format_recall_block(recall(query, tenant_id="default", local_only=True, conn=world.db))
    return " | ".join([found, *(h["snippet"] for h in search_transcripts(query, tenant_id="default"))])


def _maintenance(world) -> None:
    """What runs later: the writer of turns missing from memory, and the forgets still due."""
    from kazma_core.memory import forget, turn_reconcile

    turn_reconcile._reconcile(world.db, ("", ""), time.monotonic() + 60, time.time() + 3600)
    forget.converge()


async def _two_turns(world, say, words) -> None:
    world.model.answers = {words.first: [words.hello], words.question: [words.old]}
    assert await say(words.first) == words.hello
    assert await say(words.question) == words.old


@pytest.mark.parametrize("command", ["/edit", "/undo"])
@pytest.mark.parametrize("lang", ["en", "ar"])
def test_the_old_answer_is_gone_from_the_chat_and_from_memory(world, lang, command):
    words = SAID[lang]

    async def run() -> None:
        async with _chat(world) as say:
            await _two_turns(world, say, words)
            assert words.old_word in _remembered(world, words.old), "the test must find it first"
            assert words.city in _remembered(world, words.question)
            said = await say(f"/edit {words.new}" if command == "/edit" else "/undo")
            assert "forgot what Kazma remembered" in said, said
            corrected = [("assistant", words.new)] if command == "/edit" else []
            chat = [("user", words.first), ("assistant", words.hello), ("user", words.question), *corrected]
            assert _page(world) == chat, "the stored chat does not show what the person left there"
            assert words.old_word not in _remembered(world, words.old)

            await say(words.then)
            assert _page(world) == [*chat, ("user", words.then), ("assistant", "Done.")], (
                "the old answer came back into the stored chat")
            seen = " ".join(str(m["content"]) for m in world.model.sent[-1])
            assert words.old_word not in seen, "the model was sent the old answer again"
            assert command == "/undo" or words.new in seen, "the model was not sent the correction"

    tt.run(run())
    _maintenance(world)
    assert words.old_word not in _remembered(world, words.old), "memory gives the old answer again"
    assert words.city not in _remembered(world, words.question), "memory still states the old question's fact"
    assert "Nadia" in _remembered(world, "what is my name?"), "the turn before it was forgotten too"


def test_a_memory_written_after_the_edit_does_not_bring_the_old_answer(world):
    """Memory was busy: the turn waits in its queue, and is written only once
    the person has corrected the answer."""
    import json

    from kazma_core.memory import consolidator, worker_bootstrap
    from kazma_core.paths import memory_ops_db

    words = SAID["en"]

    async def run() -> None:
        async with _chat(world) as say:
            taken = 0
            while consolidator._v2_extract_sem.acquire(blocking=False):
                taken += 1
            try:
                await _two_turns(world, say, words)
            finally:
                for _ in range(taken):
                    consolidator._v2_extract_sem.release()
            queue = sqlite3.connect(memory_ops_db())
            waiting = [json.loads(p) for (p,) in queue.execute(
                "SELECT payload_json FROM memory_task_queue WHERE task_type = 'post_turn_memory' ORDER BY rowid")]
            queue.close()
            assert [p["assistant_text"] for p in waiting] == [words.hello, words.old]
            await say(f"/edit {words.new}")
            for payload in waiting:  # a worker that had already taken them
                await worker_bootstrap._handle_post_turn_memory(payload)

    tt.run(run())
    assert words.old_word not in _remembered(world, words.old)
    assert words.city not in _remembered(world, words.question)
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


@pytest.mark.parametrize("text", ["/edit", "/edit   ", "/edit-in-place is what I want", "/editor please"])
def test_only_the_command_with_a_text_changes_anything(world, text):
    words = SAID["en"]

    async def run() -> str:
        async with _chat(world) as say:
            await _two_turns(world, say, words)
            return await say(text)

    said = tt.run(run())
    assert "Replaced" not in said, said
    assert ("Usage" in said) == (text.strip() == "/edit"), said
    assert ("assistant", words.old) in _page(world), "the last answer was replaced"
    assert words.old_word in _remembered(world, words.old), "the last answer was forgotten"


def test_the_person_is_told_what_could_not_be_taken_back(world, monkeypatch):
    """The memory database is locked and the stored chat does not hold the
    question: neither is called done, no other row is touched, and memory is
    put right by the next maintenance pass."""
    from kazma_core.memory import forget

    words = SAID["en"]

    def locked() -> None:
        raise sqlite3.OperationalError("database is locked")

    async def run() -> str:
        async with _chat(world) as say:
            await _two_turns(world, say, words)
            with world.store.transact(world.thread) as chat:
                del chat.messages[2:]
            with monkeypatch.context() as broken:
                broken.setattr(forget, "_open", locked)
                return await say(f"/edit {words.new}")

    said = tt.run(run())
    assert "Memory could not be updated yet" in said and "web page still shows the old answer" in said, said
    assert "forgot what" not in said and "locked" not in said, said
    assert _page(world) == [("user", words.first), ("assistant", words.hello)], "another turn's answer was changed"
    assert words.old_word in _remembered(world, words.old), "the test must find it first"
    _maintenance(world)
    assert words.old_word not in _remembered(world, words.old)
