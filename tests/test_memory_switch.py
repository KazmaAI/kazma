"""With memory off no chat turn is stored, nor added later (``memory_switch``).
Real stores, capture, queue and turn reconcile; stand-ins for the model and the
embedder alone. What is said while memory is on is counted: all of it, once."""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from contextlib import closing, suppress
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_core.agent.task_driver import SurfaceProfile, drive_turn
from kazma_core.backup.newer_kept import keep_newer
from kazma_core.config_store import get_config_store
from kazma_core.memory import consolidator, dual_write, forget, forget_journal, task_queue, turn_reconcile
from kazma_core.memory.chat_history import sessions_changed_since
from kazma_core.memory.worker_bootstrap import register_v2_handlers
from kazma_ui.turn_runtime import close_turn

from tests._chat_move_space_cases import NoCardGraph
from tests._memory_plant import open_mem
from tests._no_models import finish_turn_memory
from tests.test_memory_every_turn import _Graph, _iso, _run, _save, _with_the_pool_full

EN, AR = "I live in Lisbon.", "أنا أعيش في مسقط."
SWITCHES = ("memory.enabled", "memory.auto_store")
JOURNAL = "memory_forget_journal.db"
cut = Mock(side_effect=ConnectionError("a crash, a stop: the turn has no end"))


@pytest.fixture()
def mem(tmp_path, monkeypatch):
    model = AsyncMock(return_value=SimpleNamespace(content='{"beliefs": []}', usage=None))
    client = SimpleNamespace(model="stand-in", chat=model)
    monkeypatch.setattr("kazma_core.model_registry.get_model_registry",
                        lambda: SimpleNamespace(get_client=lambda *a, **k: client))
    monkeypatch.setattr("kazma_core.agent.task_driver._apply_runtime_config", lambda config, **_k: dict(config or {}))
    monkeypatch.setattr(consolidator, "_v2_extract_sem", threading.BoundedSemaphore(4))
    register_v2_handlers()
    for m in open_mem(tmp_path, monkeypatch):
        m.model, m.chats = model, {}
        yield m


def switch(on: bool, key: str = "memory.enabled") -> None:
    get_config_store().set(key, on)


def say(mem, text, *, chat="c1", space="default", row_space="", during=lambda: None) -> None:
    """One turn of a stored chat, *during* called in its run. *row_space*: the
    tenant of the chat's row, when the turn has another."""
    rows, question = mem.chats.setdefault((space, chat), []), {"role": "user", "content": text}
    state = {"messages": [*rows, question], "tenant_id": space, "thread_id": chat}

    async def turn():
        graph = SimpleNamespace(ainvoke=AsyncMock(side_effect=lambda *_a: during()))
        await drive_turn(graph=graph, thread_id=chat, graph_input=state, config={},
                         surface=SurfaceProfile(name="turn"), wrap_workspace=False, enforce_budget=False)
        rows.append({"role": "assistant", "content": "Noted."})
        post = {"session_id": chat, "turn": consolidator.user_turn_index(rows), "turn_uid": state["turn_uid"],
                "tenant_id": space}
        await close_turn(_Graph({"messages": list(rows), "_post_turn_memory": post}), {}, thread_id=chat,
                         session_id=chat)

    rows.append(question)
    with suppress(ConnectionError):
        asyncio.run(turn())
    assert finish_turn_memory(settle=0) == []
    question["ts"] = _iso(1)
    _save(mem, chat, rows, thread_id=chat, tenant=row_space or space)


def work(mem) -> None:
    """All that stores later, as after a restart; the queue's waits are over."""
    consolidator._remembered.clear()
    forget.converge()
    turn_reconcile.run_turn_reconcile_pass()
    mem.ops.execute("UPDATE memory_task_queue SET next_attempt_at = NULL")
    mem.ops.commit()

    async def drain():
        worker = task_queue._MemoryWorker()
        for task in worker._claim_batch(50, "memory"):
            await worker._process("memory", task)

    asyncio.run(drain())


def stored(mem, sql="SELECT user_text FROM episodes") -> list[str]:
    return sorted(str(r[0]) for r in mem.db.execute(sql))


def waiting(mem) -> list[tuple]:
    return sorted(tuple(r) for r in mem.ops.execute(
        "SELECT task_type, status, attempts FROM memory_task_queue WHERE status != 'completed'"))


def notes(mem) -> list[str]:
    with closing(sqlite3.connect(str(mem.dir / JOURNAL))) as conn:
        return [r[0] for r in conn.execute("SELECT turn_uid FROM turns_not_stored")]


@pytest.mark.parametrize("key", SWITCHES)
@pytest.mark.parametrize("text", [EN, AR])
def test_no_turn_said_while_off_is_stored_then_or_later(mem, monkeypatch, key, text):
    switch(False, key)
    say(mem, text)
    say(mem, text + " Yes.", during=cut)
    say(mem, text, chat="c2", space="telegram", row_space="default")
    monkeypatch.setattr(consolidator, "_v2_extract_sem", full := threading.BoundedSemaphore(1))
    with full:  # no thread is free: a turn goes to the queue
        say(mem, text + " No.")
    for on in (False, True, True):
        switch(on, key)
        work(mem)
        assert (stored(mem), stored(mem, "SELECT object FROM beliefs"), waiting(mem)) == ([], [], [])
    assert not mem.model.called and stored(mem, "SELECT turn_uid FROM memory_forgotten") == []


def test_every_turn_said_while_on_is_stored_once(mem):
    say(mem, EN)
    switch(False)
    say(mem, EN)
    say(mem, AR, chat="c2")
    switch(True)
    say(mem, EN)  # the same words again, similar ones, another chat, another space
    say(mem, EN + " Now.")
    say(mem, AR, chat="c2")
    say(mem, AR, chat="c3", space="acme")
    say(mem, AR + EN, chat="c2", during=cut)
    for _ in range(3):
        work(mem)
    assert stored(mem) == sorted([EN, EN, EN + " Now.", AR, AR, AR + EN])
    assert mem.model.call_count == 6 and waiting(mem) == []


@pytest.mark.parametrize("key", SWITCHES)
def test_work_that_waited_is_done_once_it_is_on_again(mem, key):
    say(mem, EN)
    queued = {"session_id": "c9", "turn": 1, "tenant_id": "default", "turn_uid": "u9"}
    _with_the_pool_full(lambda: consolidator._schedule_post_turn_memory([{"role": "user", "content": AR}], **queued))
    before = [("micro_consolidation", "pending", 0), ("post_turn_memory", "pending", 0)]
    assert waiting(mem) == before
    say(mem, "What is on?", during=cut)
    switch(False, key)
    for _ in range(4):  # more than a task's attempts
        work(mem)
    assert not any(turn_reconcile.reconcile_chat(row) for row in sessions_changed_since(("", ""), limit=9))
    assert not consolidator.run_deferred_turn_memory({"user_text": AR, **queued})  # it asks once more itself
    assert (waiting(mem), mem.model.call_count, stored(mem)) == (before, 0, [EN])
    switch(True, key)
    work(mem)
    work(mem)
    assert (waiting(mem), mem.model.call_count, stored(mem)) == ([], 3, sorted([EN, AR, "What is on?"]))


def test_a_switch_that_changes_within_a_turn(mem):
    say(mem, "off and on again", during=lambda: (switch(False), switch(True)))
    say(mem, "it ended while off", during=lambda: switch(False))
    say(mem, "it began while off", during=lambda: switch(True))
    work(mem)
    assert stored(mem) == ["off and on again"]


def test_what_the_person_asks_to_remember_stays_with_auto_store_off(mem):
    def remember():  # as the memory tools do: with the id of the turn that asks
        assert dual_write.mirror_episode(session_id="memory_store", turn_number=1, user_text="the code is 4417",
                                         source="memory_store_tool", metadata={"chat": "c1", "turn_uid": notes(mem)[0]})

    switch(False, "memory.auto_store")
    say(mem, "Remember that the code is 4417", during=remember)
    for on in (False, True):
        switch(on, "memory.auto_store")
        work(mem)
        assert stored(mem) == ["the code is 4417"]


def test_an_older_copy_put_in_place_does_not_bring_it_back(mem):
    say(mem, EN)
    (older := mem.dir / "older.db").write_bytes((mem.dir / JOURNAL).read_bytes())
    with closing(sqlite3.connect(":memory:")) as memory:
        mem.db.backup(memory)
        switch(False)
        say(mem, AR)
        switch(True)
        keep_newer(JOURNAL, older, mem.dir / JOURNAL)  # as every restore does
        (mem.dir / JOURNAL).write_bytes(older.read_bytes())
        memory.backup(mem.db)
    work(mem)
    assert stored(mem) == [EN] and len(notes(mem)) == 1


def test_a_note_that_cannot_be_written_holds_turn_reconcile(mem, monkeypatch, caplog):
    say(mem, EN, during=cut)
    switch(False)
    with monkeypatch.context() as away:
        away.setattr(forget_journal, "_connect", lambda: sqlite3.connect(str(mem.dir / "gone" / JOURNAL)))
        say(mem, AR)
        switch(True)
        say(mem, EN + " Now.")
        assert turn_reconcile.run_turn_reconcile_pass()["error"] and stored(mem) == []
        assert "close_turn FAILED" not in caplog.text  # the reply is saved all the same
    work(mem)
    assert stored(mem) == [EN, EN + " Now."]


@pytest.mark.parametrize("on", [True, False])
@pytest.mark.parametrize("surface", ["web", "voice", "telegram"])
def test_a_stored_question_whose_run_never_starts(mem, monkeypatch, surface, on):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from kazma_gateway.agent_handler.graph import create_graph_handler
    from kazma_gateway.agent_handler.store import _InMemoryStore
    from kazma_gateway.gateway import IncomingMessage
    from kazma_ui import session_manager, sse_chat, voice_turn

    async def ask(text):
        if surface == "web":
            app = FastAPI()
            app.include_router(sse_chat.create_sse_chat_router(graph_getter=NoCardGraph))
            async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
                await client.post("/api/chat/stream", json={"session_id": "s1", "message": text})
        elif surface == "voice":
            await voice_turn.run_voice_user_turn(graph=NoCardGraph(), session=store.get_or_create("s1", thread_id="t1"),
                                                 thread_id="t1", session_id="s1", user_text=text)
        else:
            manager = SimpleNamespace(send=AsyncMock(return_value=True), adapters=[])
            await create_graph_handler(graph=NoCardGraph(), manager=manager, store=_InMemoryStore())(IncomingMessage(
                "telegram", "telegram:7", text, context_metadata={"chat_id": "7", "message_id": 1}))

    monkeypatch.setattr("kazma_core.agent.task_driver.drive_turn", cut)
    with closing(session_manager.SessionManager(db_path=str(mem.dir / "chat_sessions.db"))) as store:
        monkeypatch.setattr(session_manager, "_session_manager", store)
        switch(on)
        asyncio.run(ask("Is the ferry on time?"))
        switch(True)
        _run(mem, now=time.time() + 3600)
    assert stored(mem) == (["Is the ferry on time?"] if on else []) and len(notes(mem)) == (not on)
