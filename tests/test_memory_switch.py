"""With memory off no chat turn is stored, nor added later: all real but the graph, the model and the embedder."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from kazma_core.agent import task_ledger, task_runtime_config, turn, turn_identity
from kazma_core.config_store import ConfigStore, get_config_store
from kazma_core.memory import config, consolidator, dual_write, memory_switch, task_queue, turn_reconcile
from kazma_core.memory.worker_bootstrap import register_v2_handlers
from kazma_gateway.agent_handler.graph import create_graph_handler
from kazma_gateway.agent_handler.store import _InMemoryStore
from kazma_gateway.gateway import IncomingMessage
from kazma_ui import session_manager, sse_chat, thread_rewind, turn_runtime, voice_turn

from tests._memory_plant import open_mem
from tests._no_models import finish_turn_memory
from tests.test_memory_every_turn import _with_the_pool_full

EN, AR = "I live in Lisbon.", "أنا أعيش في مسقط."
by_switch = pytest.mark.parametrize("key", ["memory.enabled", "memory.auto_store"])
cut = Mock(side_effect=ConnectionError("a crash, a stop: the turn has no end"))


@pytest.fixture()
def mem(tmp_path, monkeypatch):
    model = AsyncMock(return_value=SimpleNamespace(content='{"beliefs": []}', usage=None))
    registry = SimpleNamespace(get_client=lambda *a, **k: SimpleNamespace(model="stand-in", chat=model))
    monkeypatch.setattr("kazma_core.model_registry.get_model_registry", lambda: registry)
    monkeypatch.setattr("kazma_core.agent.task_driver._apply_runtime_config", lambda config, **_k: dict(config or {}))
    monkeypatch.setattr(turn_reconcile, "_SETTLE_S", -60.0)  # what was just said is old enough
    register_v2_handlers()
    for m in open_mem(tmp_path, monkeypatch):
        m.model, m.store = model, session_manager.SessionManager(db_path=str(tmp_path / "chat_sessions.db"))
        monkeypatch.setattr(session_manager, "_session_manager", m.store)
        m.db.isolation_level = m.ops.isolation_level = None
        yield m
        m.store.close()


class Chat:
    """One chat of a chat app, and its graph; *during* runs within its turn."""
    checkpointer = True

    def __init__(self, number: int = 7) -> None:
        self.values, self.number, self.thread = {}, number, f"gw-telegram-{number}"
        self.handle = create_graph_handler(graph=self, store=_InMemoryStore(), manager=SimpleNamespace(
            send=AsyncMock(return_value=True), adapters=[]))

    async def aget_state(self, _config):
        return SimpleNamespace(values=self.values, next=(), tasks=[])

    async def ainvoke(self, state, _config, **_k):
        self.values = {**self.values, **state}
        if asyncio.iscoroutine(more := self.during()):
            await more
        rows = [*state["messages"], {"role": "assistant", "content": "Noted."}]
        post = {"session_id": self.thread, "turn": consolidator.user_turn_index(rows), "turn_uid": state["turn_uid"]}
        self.values = {**self.values, "messages": rows, "_post_turn_memory": {**post, "tenant_id": "default"}}
        return self.values

    async def send(self, text):
        await self.handle(IncomingMessage("telegram", f"telegram:{self.number}", text, context_metadata={
            "chat_id": str(self.number), "message_id": 1}))

    def say(self, text, during=lambda: None) -> None:
        self.during = during
        asyncio.run(self.send(text))
        assert finish_turn_memory(settle=0) == []


def switch(on: bool, key: str = "memory.enabled") -> None:
    get_config_store().set(key, on)


async def web(graph, path, body) -> None:
    app = FastAPI()
    app.include_router(sse_chat.create_sse_chat_router(graph_getter=lambda: graph))
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        assert (await client.post(path, json=body)).status_code == 200


def waiting(mem) -> list[str]:
    left = mem.ops.execute("SELECT task_type || attempts FROM memory_task_queue WHERE status != 'completed'")
    return sorted(r[0] for r in left)


def work(mem) -> list[str]:
    """All that stores later, as after a restart: the questions memory then holds."""
    consolidator._remembered.clear()
    mem.db.execute("DELETE FROM memory_reconcile_state")
    turn_reconcile.run_turn_reconcile_pass()
    mem.ops.execute("UPDATE memory_task_queue SET next_attempt_at = NULL")
    worker = task_queue._MemoryWorker()
    for task in worker._claim_batch(50, "memory"):
        asyncio.run(worker._process("memory", task))
    return sorted(r[0] for r in mem.db.execute("SELECT user_text FROM episodes"))


@by_switch
@pytest.mark.parametrize("text", [EN, AR])
def test_no_turn_said_while_off_is_stored_then_or_later(mem, monkeypatch, key, text):
    chat = Chat()
    switch(False, key)
    chat.say(text)
    chat.say(text + " Yes.", during=cut)
    monkeypatch.setattr(consolidator, "_v2_extract_sem", full := threading.BoundedSemaphore(1))
    with full:  # no thread is free: a turn goes to the queue
        chat.say(text + " No.")
    for on in (False, True, True):
        switch(on, key)
        assert work(mem) == waiting(mem) == []
    assert not mem.model.called and not mem.db.execute("SELECT 1 FROM beliefs").fetchall()


def test_every_turn_said_while_on_is_stored_once(mem):
    one, two, said = Chat(), Chat(8), sorted([EN, EN, EN + " Now.", AR, AR + EN])
    one.say(EN)
    switch(False)
    asyncio.run(turn_runtime.close_turn(one, {"configurable": {"thread_id": one.thread}}))  # its end again
    two.say(AR)
    one.say(EN, during=cut)
    switch(True)
    for chat, text in ((one, EN), (one, EN + " Now."), (two, AR)):  # the same words again, similar ones, another chat
        chat.say(text)
    two.say(AR + EN, during=cut)
    assert [work(mem) for _ in range(3)][-1] == said
    assert mem.model.call_count == 5 and waiting(mem) == []
    mem.db.execute("DELETE FROM episodes")  # an older copy of memory, from before all of it
    assert work(mem) == said


@by_switch
def test_work_that_waited_is_done_once_it_is_on_again(mem, key):
    chat, queued = Chat(), {"session_id": "c9", "turn": 1, "tenant_id": "default", "turn_uid": "u9"}
    chat.say(EN)
    _with_the_pool_full(lambda: consolidator._schedule_post_turn_memory([{"role": "user", "content": AR}], **queued))
    chat.say("What is on?", during=cut)
    switch(False, key)
    assert [work(mem) for _ in range(4)][-1] == [EN]  # more than a task's attempts
    assert waiting(mem) == ["micro_consolidation0", "post_turn_memory0"] and not mem.model.called
    switch(True, key)
    assert [work(mem), work(mem)][-1] == sorted([EN, AR, "What is on?"])
    assert mem.model.call_count == 3 and waiting(mem) == []


def test_a_switch_that_changes_within_a_turn(mem):
    chat, other = Chat(), ConfigStore(db_path=get_config_store()._db_path)  # another process's
    chat.say("it ended while off", during=lambda: (
        turn_reconcile.run_turn_reconcile_pass(), other.set("memory.enabled", False)))  # it runs: not reconcile's yet
    chat.during = lambda: other.set("memory.enabled", True)  # a task's own turn, begun while off
    asyncio.run(turn.run_agent_turn(graph=chat, thread_id=chat.thread, config={}, state={
        "messages": [*chat.values["messages"], {"role": "user", "content": "it began while off"}]}))
    chat.say(EN)
    other.close()
    assert "not_stored" not in str(turn_identity.without_uids(chat.values["messages"]))  # a model never sees it
    fork = thread_rewind._fork_rows(chat.thread, chat.values["messages"])
    thread_rewind._save_fork_chat("fork", "A fork", fork)
    assert work(mem) == [EN] and len(fork) == 6


@pytest.mark.parametrize("text", [EN, AR])
@pytest.mark.parametrize("door", ["/steer ", "/steer! ", "soft", "hard", "task", "before"])
def test_words_added_while_off_keep_the_whole_turn_out(mem, monkeypatch, door, text):
    async def steer():
        switch(False)
        if door in ("soft", "hard"):
            await web(chat, "/api/chat/steer", {"session_id": chat.thread, "text": text, "mode": door})
        elif door == "task":
            ledger = task_ledger.TaskLedger(thread_id=chat.thread, task_id="k1", task_state="running", goal="trip")
            task_ledger.get_ledger_store().save(ledger)
            assert await asyncio.to_thread(task_ledger.steer_running_task, chat.thread, text)
        else:
            await chat.send(door.replace("before", "/steer ") + text)
        switch(True)

    chat = Chat()
    monkeypatch.setattr(task_runtime_config, "task_runtime_enabled", lambda: door == "task")
    if door == "before":  # no turn runs: the next one reads it
        asyncio.run(steer())
    chat.say("Plan my trip", during=steer if door != "before" else lambda: None)
    chat.say("Thanks")
    assert work(mem) == ["Thanks"]


def test_turn_reconcile_asks_again_before_each_write(mem, monkeypatch):
    chat, write = Chat(), dual_write.mirror_episode
    for text in (EN, AR, EN + AR):
        chat.say(text, during=cut)
    steps = [lambda: memory_switch._mark(chat.thread), lambda: switch(False)]  # the second marks the third turn
    monkeypatch.setattr(dual_write, "mirror_episode", lambda **k: (write(**k), steps and steps.pop()()))
    assert work(mem) == [EN] and waiting(mem) == []  # nor are its facts looked for
    switch(True)
    assert work(mem) == [EN, AR]


def test_a_setting_that_cannot_be_read_is_what_it_was(mem, monkeypatch):
    def stored_unread(text):
        with monkeypatch.context() as away:
            away.setattr(ConfigStore, "snapshot", lambda self, key: cut() if key == "memory" else read(self, key))
            chat.say(text)
        return mem.db.execute("SELECT 1 FROM episodes WHERE user_text = ?", (text,)).fetchall() != []

    chat, read = Chat(), ConfigStore.snapshot
    monkeypatch.setattr(config, "_last_rule", None)
    assert not stored_unread("not known yet") and work(mem) == ["not known yet"]
    assert stored_unread("it was on")
    switch(False)
    chat.say("off")
    assert not stored_unread("it was off")
    switch(True)
    assert work(mem) == ["it was on", "not known yet"]


@pytest.mark.parametrize("on", [True, False])
@pytest.mark.parametrize("surface", ["web", "voice", "chat app"])
def test_a_stored_question_whose_run_never_starts(mem, monkeypatch, surface, on):
    chat, text = Chat(), "Is the ferry on time?"
    monkeypatch.setattr("kazma_core.agent.task_driver.drive_turn", cut)
    switch(on)
    if surface == "chat app":
        chat.say(text)
    elif surface == "web":
        asyncio.run(web(chat, "/api/chat/stream", {"session_id": "s1", "message": text}))
    else:
        asyncio.run(voice_turn.run_voice_user_turn(graph=chat, session=mem.store.get_or_create("s1", thread_id="t1"),
                                                   thread_id="t1", session_id="s1", user_text=text))
    switch(True)
    assert work(mem) == [text] * on
