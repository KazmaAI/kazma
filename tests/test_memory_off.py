"""While memory is off no chat is stored by itself, and work from before waits. Only models and embedder are stand-ins."""

from __future__ import annotations

import asyncio
import itertools
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import closing, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
import yaml
from langgraph.checkpoint.memory import MemorySaver

from kazma_core import config_loader
from kazma_core.config_store import ConfigStore, get_config_store
from kazma_core.memory import config, consolidator, task_queue, turn_reconcile
from kazma_core.memory.worker_bootstrap import register_v2_handlers
from kazma_gateway.agent_handler.graph import create_graph_handler
from kazma_gateway.agent_handler.store import _InMemoryStore
from kazma_gateway.gateway import IncomingMessage
from tests._memory_plant import open_mem
from tests._no_models import finish_turn_memory
from tests.test_long_runs_stage2d_safety_and_acceptance import _build_real_graph, _FakeResp

EN, AR, PLAN = "I live in Lisbon.", "أنا أعيش في مسقط.", "Plan my trip to the coast"
SWITCHES = ("memory.enabled", "memory.auto_store")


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

    def queued(self, text) -> None:  # every thread of memory is busy as the turn ends
        with patch.object(consolidator, "_v2_extract_sem", Mock(acquire=lambda **_k: False)):
            self.say(text)

    def missed(self, text, **sent) -> None:
        with patch.object(consolidator, "remember_turn", lambda *_a, **_k: False):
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
def test_the_switch_as_the_turn_ends_decides(chat, monkeypatch, ends_on):
    asked, rule = [], config.memory_rule
    monkeypatch.setattr(config, "memory_rule", lambda **how: (asked.append(threading.get_ident()), rule(**how))[1])
    chat.switch(not ends_on)
    chat.say(AR, lambda: chat.switch(ends_on))
    assert chat.held() == [AR] * ends_on
    assert asked and threading.get_ident() not in asked  # never on the thread of the event loop


def test_work_from_before_waits_and_is_done_when_memory_is_on(chat):
    """A deep pass and a turn in the queue, and a turn that memory missed."""
    chat.say(PLAN)
    chat.missed(EN)
    chat.queued(AR)
    chat.switch(False)
    began = time.time()
    assert [chat.work() for _ in range(8)][-1] == [PLAN]  # more than a task's attempts
    assert turn_reconcile.run_turn_reconcile_pass() == {"done": False}  # no chat is read for nothing
    assert chat.left() == [(task, "pending", 0) for task in ("micro_consolidation", "post_turn_memory")]
    for (again,) in chat.ops.execute("SELECT next_attempt_at FROM memory_task_queue WHERE status = 'pending'"):
        assert began + 900 <= again <= time.time() + 900
    chat.switch(True)
    assert task_queue._MemoryWorker()._claim_batch(50, "memory") == [] and not chat.facts.called  # not before then
    assert [chat.work() for _ in range(3)][-1] == sorted([PLAN, EN, AR])
    assert chat.left() == [] and chat.facts.call_count == 3


@pytest.mark.parametrize(("asked", "stored", "read"), [(2, 1, 0), (4, 2, 1)], ids=["first memory", "facts of the first"])
def test_a_pass_stops_after_the_step_in_which_memory_goes_off(chat, asked, stored, read):
    chat.missed(EN)
    chat.missed(AR, chat="8")
    with (patch.object(config, "memory_rule", lambda times=itertools.count(), **_how: next(times) < asked),
          patch.object(consolidator, "_v2_extract_sync", wraps=consolidator._v2_extract_sync) as facts):
        turn_reconcile.run_turn_reconcile_pass()
    assert (len(chat.held()), facts.call_count) == (stored, read)
    assert [chat.work() for _ in range(3)][-1] == sorted([EN, AR]) and chat.facts.call_count == 2


@pytest.mark.parametrize("last", [None, True, False], ids=["never read", "on", "off"])
@pytest.mark.parametrize("why", [patch.object(ConfigStore, "snapshot", side_effect=OSError), config._rule_lock],
                         ids=["no store", "another reading hangs"])
def test_switches_that_cannot_be_read_are_as_last_read(chat, why, last):
    with patch.object(config, "_last_rule", last), patch.object(config, "_RULE_WAIT_S", 0.01), why:
        chat.say(EN)
        assert chat.work() == [EN] * bool(last)
        assert config.memory_rule() is last
        with pytest.raises(RuntimeError):
            config.memory_rule(or_last=False)
    assert chat.work() == [EN]  # nothing is lost by it


def test_an_older_reading_never_replaces_a_newer_one(chat):
    read, begun, goes_on = ConfigStore.snapshot, threading.Event(), threading.Event()

    def slow(*asked):
        rows = read(*asked)
        if not begun.is_set():
            begun.set()
            goes_on.wait(30)
        return rows

    with patch.object(ConfigStore, "snapshot", slow), ThreadPoolExecutor(2) as pool:
        pool.submit(config.memory_rule)
        assert begun.wait(30)
        chat.switch(False)
        wait([newer := pool.submit(config.memory_rule)], timeout=0.5)
        goes_on.set()
        assert newer.result() is False
    assert config._last_rule is False


@pytest.fixture()
def install(tmp_path, monkeypatch):
    (folder := tmp_path / "install").mkdir()
    monkeypatch.setattr(config_loader, "_install_config_path", lambda: folder / "kazma.yaml")
    return folder


@pytest.mark.parametrize("key", SWITCHES)
@pytest.mark.parametrize(("file", "row", "on"), [
    (None, None, True), ("", None, True), ("# KEY: off", None, True), ("agent: {}", None, True),
    ("memory:\n  # KEY: off", None, True), ("---\n# KEY: off", None, True), ("~", None, True),
    ("memory: {enabled: [on], auto_store: [on], KEY: off}", None, False), ("memory: {KEY: on}", [False], None),
    ("memory: {enabled: [], auto_store: {}, KEY: off}", None, False), ("memory: {KEY: on}", [], None),
    ("memory: {KEY: off}", None, False), ("memory: {KEY: 'off'}", None, False), ("memory: {KEY: }", None, False),
    ("memory: {KEY: on}", None, True), ("memory: {KEY: off}", True, True), ("memory: {KEY: on}", False, False),
    ("memory: {KEY: off}", "yes", True), ("memory: {KEY: on}", "no", False)])
def test_the_rule_is_the_stores_row_over_the_file_as_it_is_now(chat, install, monkeypatch, key, file, row, on):
    store, name = get_config_store(), key.removeprefix("memory.")
    monkeypatch.setattr(store, "_load_yaml", lambda: {"memory": {name: not on}})  # as it was read before
    if file is not None:
        (install / "kazma.yaml").write_text(file.replace("KEY", name), encoding="utf-8")
    if row is not None:
        store.set(key, row, "memory")
    assert config.memory_rule() is on


@pytest.mark.parametrize("last", [None, True, False], ids=["never read", "on", "off"])
@pytest.mark.parametrize("file", ["kazma.yaml", "kazma.local.yaml"])
@pytest.mark.parametrize("damage", [b"memory: [", b"\xff\xfe\x00", b"memory off", b"false", b"[]", b"0",
    b"memory: off", b'n: "\\UFFFFFFFF"', b"memory: []", b"memory: {enabled: [off]}", b"memory: {auto_store: {}}", "a folder", None])
def test_a_file_that_cannot_be_read_leaves_the_last_answer(chat, install, monkeypatch, caplog, file, last, damage):
    monkeypatch.setattr(config, "_last_rule", last)
    (install / file).mkdir() if damage == "a folder" else (install / file).write_bytes(damage or b"memory: {auto_store: true}")
    with nullcontext() if damage else patch.object(Path, "read_bytes", side_effect=PermissionError):
        assert config.memory_enabled()  # what else reads the file reads it as before
        assert [config.memory_rule(), config.memory_rule()] == [last, last] and "memory: [" not in caplog.text  # a line can hold a key
        chat.switch(False)  # said in Settings: the file is not asked
        assert config.memory_rule() is False
        for key in SWITCHES:
            chat.switch(True, key)
        assert config.memory_rule() is True


def test_only_a_file_that_is_not_there_says_nothing(chat, install, monkeypatch):
    """No right to look, a drive that is away, a file that is replaced just as it is opened: each is no answer."""
    (file := install / "kazma.yaml").write_text("memory: {enabled: off}", encoding="utf-8")
    look, read, n = config_loader.os.lstat, Path.read_bytes, itertools.count()
    # Away at the first opening of one reading, and at the second opening of the next.
    monkeypatch.setattr(Path, "read_bytes", lambda path: read(install / "away" if next(n) in (0, 4) else path))
    assert [config.memory_rule(or_last=False), config.memory_rule(or_last=False)] == [False, False]
    monkeypatch.setattr(config_loader.os, "lstat", lambda path, **how: look("\0" if path == file else path, **how))
    for folder in (install, install / "away"):
        monkeypatch.setattr(config_loader, "_install_config_path", lambda at=folder: at / "kazma.yaml")
        with pytest.raises(RuntimeError):
            config.memory_rule(or_last=False)


@pytest.mark.parametrize(("files", "rules"), [
    (("off",), [False, False]), (("on ", "off"), [False, False]), (("[x,", "off"), [False, False]),
    (("on ", "off", "yes", "no "), [True, False])], ids=["before a reading", "in it", "in one that fails", "in the second too"])
def test_a_file_that_changes_is_read_again(chat, install, monkeypatch, files, rules):
    """Once within a reading; then the last answer counts, until the next. The drive's size and times never change here."""
    file, parse, left = install / "kazma.yaml", yaml.safe_load, iter(files)
    monkeypatch.setattr(config_loader, "_stamp", lambda _path: (1, 1))

    def change() -> None:
        for said in itertools.islice(left, 1):
            file.write_text(f"memory: {{enabled: {said}}} # {install}", encoding="utf-8")

    file.write_text("memory: {enabled: on}", encoding="utf-8")
    assert config.memory_rule() is True
    change()
    monkeypatch.setattr(yaml, "safe_load", lambda *text: (change(), parse(*text))[1])
    assert [config.memory_rule(), config.memory_rule()] == rules
