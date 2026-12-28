"""While memory is off nothing of a chat is stored by itself; work left from before waits until it is on.
All is real but the models and the embedder."""

from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import yaml
from langgraph.checkpoint.memory import MemorySaver

from kazma_core import config_loader
from kazma_core.config_store import ConfigStore, get_config_store
from kazma_core.memory import config, consolidator, dual_write, task_queue, turn_reconcile
from kazma_core.memory.worker_bootstrap import register_v2_handlers
from kazma_gateway.agent_handler.graph import create_graph_handler
from kazma_gateway.agent_handler.store import _InMemoryStore
from kazma_gateway.gateway import IncomingMessage
from tests._memory_plant import open_mem
from tests._no_models import finish_turn_memory
from tests.test_long_runs_stage2d_safety_and_acceptance import _build_real_graph, _FakeResp

EN, AR, PLAN = "I live in Lisbon.", "أنا أعيش في مسقط.", "Plan my trip to the coast"
SWITCHES = ("memory.enabled", "memory.auto_store")
patched = pytest.MonkeyPatch.context


@pytest.fixture()
def chat(tmp_path, monkeypatch):
    facts = AsyncMock(return_value=SimpleNamespace(content='{"beliefs": []}', usage=None))
    registry = SimpleNamespace(get_client=lambda *a, **k: SimpleNamespace(model="stand-in", chat=facts))
    monkeypatch.setattr("kazma_core.model_registry.get_model_registry", lambda: registry)
    monkeypatch.setattr(turn_reconcile, "_SETTLE_S", -60.0)  # what was just said is old enough
    monkeypatch.setattr(config, "_last_rule", None)
    register_v2_handlers()
    for mem in open_mem(tmp_path, monkeypatch):
        mem.db.isolation_level = mem.ops.isolation_level = None
        yield Chat(db=mem.db, ops=mem.ops, facts=facts)


class Chat:  # of a chat app; also the model of its graph
    def __init__(self, **world) -> None:
        vars(self).update(world, during=None)
        graph = _build_real_graph(self, runtime_on=False, checkpointer=MemorySaver())
        self.handle = create_graph_handler(graph=graph, store=_InMemoryStore(), manager=SimpleNamespace(
            send=AsyncMock(return_value=True), adapters=[]))

    async def chat(self, messages, **_k):
        if self.during:
            self.during()
        return _FakeResp("Noted.")

    def say(self, text, during=None, chat="7") -> None:
        self.during = during
        asyncio.run(self.handle(IncomingMessage("telegram", f"telegram:{chat}", text, context_metadata={
            "chat_id": chat, "message_id": 1})))
        assert finish_turn_memory(settle=0) == []

    def switch(self, on: bool, key="memory.enabled") -> None:
        with closing(ConfigStore(db_path=get_config_store()._db_path)) as another_process:
            another_process.set(key, on)

    def queued(self, text) -> None:
        with patched() as busy:  # every thread of memory is, as the turn ends
            busy.setattr(consolidator, "_v2_extract_sem", Mock(acquire=lambda **_k: False))
            self.say(text)

    def missed(self, text, **sent) -> None:
        with patched() as patch:
            patch.setattr(consolidator, "remember_turn", lambda *_a, **_k: False)
            self.say(text, **sent)

    def held(self) -> list[str]:
        return sorted(row[0] for row in self.db.execute("SELECT user_text FROM episodes"))

    def work(self) -> list[str]:  # one round of all that stores later
        self.ops.execute("UPDATE memory_task_queue SET next_attempt_at = NULL")
        for task in (worker := task_queue._MemoryWorker())._claim_batch(50, "memory"):
            asyncio.run(worker._process("memory", task))
        turn_reconcile.run_turn_reconcile_pass()
        return self.held()

    def left(self) -> list[tuple]:
        return [tuple(row) for row in self.ops.execute(
            "SELECT task_type, status, attempts FROM memory_task_queue WHERE status != 'completed'")]


@pytest.mark.parametrize("key", SWITCHES)
def test_nothing_is_stored_while_a_switch_is_off(chat, key):
    chat.switch(False, key)
    chat.say(EN)
    chat.queued(AR)
    chat.say(PLAN, lambda: chat.switch(False, key), chat="8")
    assert [chat.work() for _ in range(3)][-1] == [] == chat.left() and not chat.facts.called


@pytest.mark.parametrize("ends_on", [True, False])
def test_the_switch_as_the_turn_ends_decides(chat, ends_on):
    chat.switch(not ends_on)
    chat.say(AR, lambda: chat.switch(ends_on))
    assert chat.held() == [AR] * ends_on


def test_work_from_before_waits_and_is_done_when_memory_is_on(chat):
    chat.missed(EN)
    chat.queued(AR)
    chat.switch(False)
    assert [chat.work() for _ in range(8)][-1] == []  # more than a task's attempts
    assert turn_reconcile.run_turn_reconcile_pass() == {"done": False}  # no chat is read for nothing
    assert chat.left() == [("post_turn_memory", "pending", 0)] and not chat.facts.called
    chat.switch(True)
    assert [chat.work() for _ in range(3)][-1] == sorted([EN, AR])
    assert chat.left() == [] and chat.facts.call_count == 2


def test_a_deep_pass_in_the_queue_waits_too(chat):
    chat.say(EN)
    chat.switch(False)
    began = time.time()
    chat.work()
    assert chat.left() == [("micro_consolidation", "pending", 0)] and not chat.facts.called
    (again,) = chat.ops.execute("SELECT next_attempt_at FROM memory_task_queue WHERE status = 'pending'").fetchone()
    assert began + 900 <= again <= time.time() + 900
    chat.switch(True)
    assert task_queue._MemoryWorker()._claim_batch(50, "memory") == []  # not before then
    chat.work()
    assert chat.left() == [] and chat.facts.call_count == 1


@pytest.mark.parametrize("last_step", ["mirror_episode", "_v2_extract_sync"])
def test_a_pass_stops_when_memory_goes_off_within_it(chat, monkeypatch, last_step):
    """After its first memory, or after the facts of its first one."""
    chat.missed(EN)
    chat.missed(AR, chat="8")
    owner = dual_write if last_step == "mirror_episode" else consolidator
    step, facts_of = getattr(owner, last_step), Mock(wraps=consolidator._v2_extract_sync)
    with patched() as patch:
        patch.setattr(consolidator, "_v2_extract_sync", facts_of)
        patch.setattr(owner, last_step, lambda *a, **k: (step(*a, **k), facts_of(*a, **k) if owner is consolidator else 0,
                                                         chat.switch(False))[0])
        chat.work()
    assert (len(chat.held()), facts_of.call_count) == ((1, 0) if owner is dual_write else (2, 1))
    chat.switch(True)
    assert [chat.work() for _ in range(3)][-1] == sorted([EN, AR]) and chat.facts.call_count == 2


@pytest.mark.parametrize("last", [None, True, False], ids=["never read", "on", "off"])
def test_switches_that_cannot_be_read_are_as_last_read(chat, last):
    if last is not None:
        chat.switch(last)
        assert config.memory_rule() is last
    with patched() as patch:
        patch.setattr(ConfigStore, "snapshot", Mock(side_effect=OSError))
        chat.say(EN)
        assert chat.held() == [EN] * bool(last) and config.memory_rule() is last
        if not last:
            assert chat.work() == []
    chat.switch(True)
    assert chat.work() == [EN]  # nothing is lost by it


def test_an_older_reading_never_replaces_a_newer_one(chat):
    read, begun, goes_on = ConfigStore.snapshot, threading.Event(), threading.Event()

    def slow(store, prefix):
        rows = read(store, prefix)
        if not begun.is_set():
            begun.set()
            goes_on.wait(30)
        return rows

    with patched() as patch, ThreadPoolExecutor(2) as pool:
        patch.setattr(ConfigStore, "snapshot", slow)
        pool.submit(config.memory_rule)
        assert begun.wait(30)
        chat.switch(False)
        newer = pool.submit(config.memory_rule)
        wait([newer], timeout=0.5)
        goes_on.set()
        assert newer.result() is False
    with patched() as patch:
        patch.setattr(ConfigStore, "snapshot", Mock(side_effect=OSError))
        assert config.memory_rule() is False


def test_a_reading_that_takes_too_long_is_not_waited_for(chat):
    assert config.memory_rule() is True
    with patched() as patch, config._rule_lock:
        patch.setattr(config, "_RULE_WAIT_S", 0.01)
        patch.setattr(ConfigStore, "snapshot", Mock(side_effect=AssertionError))
        assert config.memory_rule() is True


@pytest.fixture()
def install(tmp_path, monkeypatch):
    """The folder of ``kazma.yaml``."""
    (folder := tmp_path / "install").mkdir()
    monkeypatch.setattr(config_loader, "_install_config_path", lambda: folder / "kazma.yaml")
    return folder


@pytest.mark.parametrize("key", SWITCHES)
@pytest.mark.parametrize(("in_file", "row", "on"), [
    (False, None, False), ("off", None, False), (None, None, False), (True, None, True),
    (False, True, True), (True, False, False), (False, "yes", True), (True, "no", False)])
def test_the_rule_is_the_stores_row_over_the_file_as_it_is_now(chat, install, monkeypatch, key, in_file, row, on):
    store, name = get_config_store(), key.removeprefix("memory.")
    monkeypatch.setattr(store, "_load_yaml", lambda: {"memory": {name: not on}})  # as it was read before
    (install / "kazma.yaml").write_text(yaml.safe_dump({"memory": {name: in_file}}), encoding="utf-8")
    if row is not None:
        store.set(key, row, "memory")
    assert config.memory_rule() is on


@pytest.mark.parametrize("last", [None, True, False], ids=["never read", "on", "off"])
@pytest.mark.parametrize("file", ["kazma.yaml", "kazma.local.yaml"])
@pytest.mark.parametrize("damage", [b"memory: [", b"\xff\xfe\x00", b"memory off", None],
                         ids=["not whole", "no text", "no settings", "held by another program"])
def test_a_file_that_cannot_be_read_leaves_the_last_answer(chat, install, file, last, damage):
    if last is not None:
        (install / file).write_text(f"memory: {{enabled: {last}}}", encoding="utf-8")
        assert config.memory_rule() is last
    (install / file).write_bytes(damage or b"memory: {auto_store: true}")
    with patched() as patch:
        if damage is None:
            patch.setattr(config_loader, "open", Mock(side_effect=PermissionError), raising=False)
        assert config.memory_enabled()  # what else reads the file reads it as before
        assert [config.memory_rule(), config.memory_rule()] == [last, last]
        chat.switch(False)  # said in Settings: the file is not asked
        assert config.memory_rule() is False
        for key in SWITCHES:
            chat.switch(True, key)
        assert config.memory_rule() is True
    get_config_store().delete("memory.enabled")
    (install / file).write_text("memory: {enabled: false, auto_store: true}" if damage else "", encoding="utf-8")
    assert config.memory_rule() is (damage is None)


@pytest.mark.parametrize("said", [None, "", "agent: {}", "memory:"], ids=["no file", "empty", "other settings", "no switch"])
def test_a_file_that_says_nothing_of_memory_leaves_it_on(chat, install, monkeypatch, said):
    monkeypatch.setattr(config, "_last_rule", False)
    if said is not None:
        (install / "kazma.yaml").write_text(said, encoding="utf-8")
    assert config.memory_rule() is True
