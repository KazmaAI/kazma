"""With memory off no chat turn is stored, nor added later. All is real but the models and the embedder."""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import closing
from datetime import UTC, datetime
from operator import methodcaller as does
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from langgraph.checkpoint.memory import MemorySaver

from kazma_core.agent import turn
from kazma_core.config_store import ConfigStore, get_config_store
from kazma_core.llm_provider import LLMError
from kazma_core.memory import config, consolidator, task_queue, transcript_recall, turn_reconcile
from kazma_core.memory.worker_bootstrap import register_v2_handlers
from kazma_core.migration import importer
from kazma_core.settings_restore import backup_text, restore
from kazma_core.settings_validation import SettingRejected, validate_setting
from kazma_gateway.agent_handler.graph import create_graph_handler
from kazma_gateway.agent_handler.store import _InMemoryStore
from kazma_gateway.gateway import IncomingMessage
from kazma_ui import reply_sink, session_manager, sse_chat, thread_rewind, turn_runtime
from tests._memory_plant import open_mem
from tests._no_models import finish_turn_memory
from tests.test_long_runs_stage2d_safety_and_acceptance import _TC, _build_real_graph, _FakeResp

EN, AR, PLAN, BOOK = "I live in Lisbon.", "أنا أعيش في مسقط.", "Plan my trip", "Book a hotel"
CHAT, OTHER = "gw-telegram-7", "gw-telegram-8"
fails, stops = Mock(side_effect=LLMError("The model's key is refused.")), Mock(side_effect=asyncio.CancelledError)
patched = pytest.MonkeyPatch.context


@pytest.fixture()
def chat(tmp_path, monkeypatch):
    model = AsyncMock(return_value=SimpleNamespace(content='{"beliefs": []}', usage=None))
    registry = SimpleNamespace(get_client=lambda *a, **k: SimpleNamespace(model="stand-in", chat=model))
    monkeypatch.setattr("kazma_core.model_registry.get_model_registry", lambda: registry)
    monkeypatch.setattr(turn_reconcile, "_SETTLE_S", -60.0)  # what was just said is old enough
    monkeypatch.setattr(config, "_last_rule", (None, []))
    register_v2_handlers()
    for mem in open_mem(tmp_path, monkeypatch):
        mem.db.isolation_level = mem.ops.isolation_level = None
        yield Chat(db=mem.db, ops=mem.ops, facts=model, store=session_manager.get_session_manager(), path=tmp_path)


class Chat:  # of a chat app; also the model of its graph
    def __init__(self, **world) -> None:
        vars(self).update(world, graph=_build_real_graph(self, runtime_on=False, checkpointer=MemorySaver()))
        self.handle = create_graph_handler(graph=self.graph, store=_InMemoryStore(), manager=SimpleNamespace(
            send=AsyncMock(return_value=True), adapters=[]))

    async def chat(self, messages, **_k):
        during, self.during = self.during, None
        if asyncio.iscoroutine(more := during and during(self)):
            await more
        return _FakeResp(tool_calls=[_TC("c1", "web_search", {})]) if during and not self.last else _FakeResp("Noted.")

    async def send(self, text, chat=CHAT, at=None) -> None:
        await self.handle(IncomingMessage("telegram", chat[3:].replace("-", ":"), text, timestamp=at or time.time(),
                                          context_metadata={"chat_id": chat[-1], "message_id": 1}))

    def say(self, text, during=None, last=False, **sent) -> None:  # during: within a step, the last or one before
        self.during, self.last = during, last
        asyncio.run(self.send(text, **sent))
        assert finish_turn_memory(settle=0) == []

    def switch(self, on: bool, key="memory.enabled") -> None:
        with closing(ConfigStore(db_path=get_config_store()._db_path)) as another_process:
            self.before = time.time()
            time.sleep(0.02), another_process.set(key, on), time.sleep(0.02)  # longer than a step of the clock

    def work(self) -> list[str]:  # all that stores later, as after a restart; the questions memory then holds
        consolidator._remembered.clear()
        self.db.execute("DELETE FROM memory_reconcile_state")
        turn_reconcile.run_turn_reconcile_pass()
        self.ops.execute("UPDATE memory_task_queue SET next_attempt_at = NULL")
        for task in (worker := task_queue._MemoryWorker())._claim_batch(50, "memory"):
            asyncio.run(worker._process("memory", task))
        return sorted(said + "…" * (answer != "Noted.") for said, answer in self.db.execute(  # "…": no answer
            "SELECT user_text, assistant_text FROM episodes"))

    def nothing_runs(self) -> None:
        held = self.db.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]
        assert {len(self.work()) for _ in range(5)} == {held}  # more than a task's attempts
        assert {*self.ops.execute("SELECT status, attempts FROM memory_task_queue")} <= {("pending", 0)}

    def older_memory(self) -> None:  # a copy from before all of it
        self.db.execute("DELETE FROM episodes")
        self.facts.reset_mock()

    async def web(self, path, **body) -> None:
        app = FastAPI()
        app.include_router(sse_chat.create_sse_chat_router(graph_getter=lambda: self.graph))
        async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
            assert (await client.post(f"/api/chat/{path}", json=body)).status_code == 200

    def queued(self) -> None:
        with patched() as busy:  # every thread of memory is, as the turn ends
            busy.setattr(consolidator, "_v2_extract_sem", Mock(acquire=lambda **_k: False))
            self.say(AR)

    def ends_again(self) -> None:  # thousands of turns later
        consolidator._remembered.clear()
        asyncio.run(turn_runtime.close_turn(self.graph, {"configurable": {"thread_id": CHAT}}))

    async def add(self, door, then=None) -> None:  # AR, while off, for the turn that runs or the next; a command
        self.switch(False)
        await (self.send(door + AR) if door[0] == "/" else self.web("steer", session_id=CHAT, text=AR, mode=door))
        await (self.send(then) if then else asyncio.sleep(0))
        self.switch(True)

    async def never_runs(self) -> None:  # memory is on again as its run would start
        with patched() as patch:
            patch.setattr("kazma_core.agent.task_driver.drive_turn", lambda *_a, **_k: self.switch(True) or fails())
            await self.web("stream", session_id="s1", message=AR)

    def cut_off(self, text, begun=True, place=slice(99, 99)) -> None:  # the process ended within this turn
        config.memory_rule()  # as the message is accepted
        row = {"role": "user", "content": text, "ts": datetime.now(UTC).isoformat()}
        with self.store.transact(CHAT) as chat:
            chat.messages[place] = [row, {**row, "role": "assistant", "content": "Noted.", "open": True}][:1 + begun]

    def own_turn(self) -> None:  # a task's; memory is on again before it ends
        self.during, self.last = lambda c: c.switch(True), True
        asyncio.run(turn.run_agent_turn(graph=self.graph, thread_id=CHAT, config={}, state={
            "messages": [{"role": "user", "content": AR}]}))

    def off_for_a_while(self) -> None:
        reply_sink.upsert_reply(CHAT, reply_sink.open_reply_turn(CHAT), "No", open_turn=True)
        self.switch(False), self.work(), self.switch(True)

    def unreadable(self) -> None:
        with patched() as patch:
            patch.setattr(ConfigStore, "snapshot", Mock(side_effect=OSError))
            self.say(AR)
        assert not self.db.execute("SELECT 1 FROM episodes").fetchall()

    def older(self, copy) -> None:  # AR is said while off; then an older copy comes back
        settings, other = backup_text(get_config_store()), session_manager.SessionManager(db_path=self.store.db_path)
        self.switch(False)
        self.say(AR, lambda c: other.get(CHAT))  # its question alone
        self.switch(True)
        {"settings": lambda: restore(settings, get_config_store()), "chat elsewhere": lambda: other.rename(CHAT, "Home"),
         "spool": lambda: self.store._spool.save("default", CHAT, {**vars(other.get(CHAT)), "updated_at": "2099"})}[copy]()
        other.close()

    def fork(self, shown=("assistant",)) -> None:
        with self.store.transact(CHAT) as chat:
            chat.messages[:] = [row for row in chat.messages if row["role"] in shown]
        state = self.graph.get_state({"configurable": {"thread_id": CHAT}}).values["messages"]
        thread_rewind._save_fork_chat("fork", "A fork", thread_rewind._fork_rows(CHAT, state))

    def move(self) -> None:  # the settings of another install arrive, where memory was off
        (self.path / "settings_rows.json").write_text(json.dumps([
            {"key": "memory.off_periods", "value": [[time.time() - 60, None]]}]))
        importer._restore_settings(self.path, SimpleNamespace(has_file=lambda _: False), importer.ImportReport(), Mock())
        with pytest.raises(SettingRejected):
            validate_setting("memory.off_periods", [])


STORIES = {  # True, False: memory on, off; a text, or a text and what happens within its turn; else a step
    "off": ([False, AR, (EN, fails), Chat.queued, Chat.nothing_runs], []),
    "one switch, then the other": ([False, does("switch", False, "memory.auto_store"), True, AR,
                                    does("switch", True, "memory.auto_store"), EN], [EN]),
    "work waits": ([EN, Chat.older_memory, Chat.queued, False, Chat.nothing_runs], [EN, AR]),
    "ends again": ([PLAN, False, Chat.ends_again, EN, True, BOOK, False, Chat.ends_again], [PLAN, BOOK]),
    "the same words": ([EN, False, does("say", AR, chat=OTHER), (EN, fails), True, EN, EN + " Now.",
                        does("say", AR, chat=OTHER)], [EN, EN, EN + " Now.", AR]),
    "within turns": ([False, Chat.own_turn, (BOOK, Chat.off_for_a_while),
                      (PLAN, lambda c: (c.work(), c.switch(False))), True, EN, does("fork", ("user", "assistant"))], [EN]),
    "it waited for its turn": ([False, PLAN, True, lambda c: c.say(AR, at=c.before)], []),
    "a run that never starts": ([False, Chat.never_runs], []),
    "fails while off": ([(AR, lambda c: (c.switch(False), fails()))], [AR + "…"]),
    "cut off": ([EN, does("cut_off", BOOK), does("cut_off", PLAN), False, does("cut_off", AR)], [EN, BOOK, PLAN + "…"]),
    "an answer left over": ([False, AR, True, does("cut_off", PLAN, False, slice(0, 1))], [PLAN + "…"]),
    "again while off": ([(AR, stops), False, AR], [AR + "…"]),
    "again while on": ([False, (AR, stops), True, AR], [AR]),
    **{f"added by {door}": ([(PLAN, does("add", door)), BOOK], [BOOK]) for door in ("/steer ", "soft")},
    "added at its end": ([(PLAN, does("add", "soft"), True), BOOK], []),
    "added before": ([does("add", "/steer "), PLAN, BOOK], [BOOK]),
    "added before it fails": ([does("add", "/steer "), (PLAN, fails), BOOK], [PLAN + "…", BOOK]),
    "added, taken back": ([does("add", "/steer ", "/abort"), PLAN], [PLAN]),
    "unreadable": ([Chat.unreadable], [AR]),
    "unreadable while off": ([False, EN, Chat.unreadable], []),
    **{f"older {of}": ([EN, does("older", of), BOOK], [EN, BOOK]) for of in ("settings", "spool", "chat elsewhere")},
    "fork after a trim": ([EN, Chat.fork], [EN]),
    "fork after a trim, once off": ([False, EN, True, Chat.fork], []),
    "moved": ([EN, Chat.older_memory, Chat.move], []),
}


@pytest.mark.parametrize(("steps", "kept"), STORIES.values(), ids=STORIES)
def test_what_is_said_while_memory_is_on_is_stored_and_nothing_else(chat, steps, kept):
    for step in [*steps, True]:
        if isinstance(step, bool):
            chat.switch(step)
        elif not callable(step):
            chat.say(*(step if isinstance(step, tuple) else [step]))
        elif asyncio.iscoroutine(more := step(chat)):
            asyncio.run(more)
    assert [chat.work() for _ in range(3)][-1] == sorted(kept) and chat.facts.call_count == len(kept)
    assert not chat.ops.execute("SELECT 1 FROM memory_task_queue WHERE status != 'completed'").fetchall()
    assert "memory" not in str(transcript_recall.search_transcripts("Lisbon"))  # a chat holds only what was said
    chat.older_memory()
    assert {*chat.work()} == {*kept}
