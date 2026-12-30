"""A worker keeps each result once, including through recovery and forgetting."""

from __future__ import annotations

import asyncio
import hashlib
from types import SimpleNamespace

import pytest
from kazma_core.memory import forget, rehydrate, swarm_bridge as bridge
from kazma_core.memory.episode_read import read_episode
from kazma_core.spaces import scope
from kazma_core.swarm import worker_dispatch
from kazma_core.swarm.blackboard import SwarmDispatchContext
from kazma_core.swarm.config import SwarmConfig, WorkerConfig
from kazma_core.swarm.engine import SwarmEngine

from tests._no_models import keep_models_out

TEXT = "The branch opens in the morning. " * 8
LANGUAGES = [TEXT, "يفتح الفرع في الصباح. " * 12]


@pytest.fixture
def memory(monkeypatch, tmp_path):
    keep_models_out(monkeypatch)
    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("KAZMA_SHARED_BREAKERS", "0")
    monkeypatch.setattr(forget, "chat_keys", lambda key, **kw: [key])
    clock = SimpleNamespace(now=12345, time=lambda: clock.now)
    monkeypatch.setattr(bridge, "time", clock)
    clock.db = bridge._open_primary()
    yield clock
    clock.db.close()


def _rows(memory):
    return memory.db.execute("SELECT * FROM episodes").fetchall()


@pytest.mark.parametrize("text", LANGUAGES, ids=["en", "ar"])
def test_two_tasks_keep_identical_results(memory, text):
    ids = {bridge.store_swarm_result("w", task, text) for task in ("one", "two")}
    assert len(_rows(memory)) == 2
    assert None not in ids and len(ids) == 2


@pytest.mark.parametrize("task", ["one", ""])
def test_replay_keeps_one_result(memory, task):
    first = bridge.store_swarm_result("w", task, TEXT)
    memory.now += 1
    assert first and bridge.store_swarm_result("w", task, TEXT) == first
    assert len(_rows(memory)) == 1


@pytest.mark.parametrize("task", ["one", ""])
def test_distinct_endings_are_kept(memory, task):
    for end in ("east", "west"):
        assert bridge.store_swarm_result("w", task, TEXT + end)
    assert {r["user_text"] for r in _rows(memory)} == {TEXT + "east", TEXT + "west"}


def test_chat_turn_identifies_results_without_a_task_id(memory):
    for uid in ("first", "second"):
        assert bridge.store_swarm_result("w", "", TEXT, {"turn_uid": uid}, chat="chat")
    assert len(_rows(memory)) == 2


@pytest.mark.parametrize("text", LANGUAGES, ids=["en", "ar"])
async def test_dispatch_keeps_tasks_steps_and_full_results(memory, text):
    engine = await asyncio.to_thread(SwarmEngine, SwarmConfig(enabled=True, workers=[]))
    worker = await asyncio.to_thread(engine.add_worker, WorkerConfig(name="w", type="in_process"))

    async def answer(prompt, context):
        return {"worker": "w", "status": "success", "output": text * 10 + str(context)}

    worker.dispatch = answer
    for task, step, end in [("a", 1, "1"), ("b", 1, "1"), ("b", 2, "1"), ("b", 2, "2")]:
        context = SwarmDispatchContext(end, task_id=task, metadata={"pipeline_step": step})
        [result] = await engine._dispatch_worker(worker, text, context)
        assert result.status == "success"
        await asyncio.gather(*worker_dispatch._MEMORY_INDEX_TASKS)
    rows = await asyncio.to_thread(_rows, memory)
    assert len(rows) == 4
    assert {r["user_text"] for r in rows} == {f"Task: {text.strip()}\nResult: {(text * 10)[:2000]}".strip()}
    for row in rows:
        assert row["id"] == rehydrate._ids_for(row, rehydrate._Candidate(row["user_text"]))[0]


def _legacy(memory, spaced, text=TEXT):
    key = ("default\x1f" if spaced else "") + f"swarm_result:swarm:w:47:{text[:200]}"
    eid = "ep_" + hashlib.sha256(key.encode()).hexdigest()[:24]
    return bridge._insert_episode(memory.db, session_id="swarm:w", source="swarm_result", turn_number=47,
                                  user_text=text, summary_text="", metadata={"task_id": "one", "chat": "chat"},
                                  chat="chat", importance=3, eid=eid)


@pytest.mark.parametrize("spaced", [False, True])
def test_recovery_and_replay_keep_the_legacy_id(memory, spaced):
    eid = _legacy(memory, spaced)
    [row] = _rows(memory)
    assert eid in rehydrate._ids_for(row, rehydrate._Candidate(TEXT))
    assert bridge.store_swarm_result("w", "one", TEXT, chat="chat") == eid
    assert len(_rows(memory)) == 1
    assert bridge.store_swarm_result("w", "two", TEXT, chat="chat") != eid
    assert bridge.store_swarm_result("w", "one", TEXT + "east", chat="chat") != eid
    assert len(_rows(memory)) == 3


@pytest.mark.parametrize("legacy", [True, False])
def test_forgotten_chat_result_stays_forgotten(memory, legacy):
    eid = _legacy(memory, True) if legacy else bridge.store_swarm_result("w", "one", TEXT, chat="chat")
    assert eid
    forget.forget_chat("chat", tenant_id="default")
    memory.now += 1
    assert not bridge.store_swarm_result("w", "one", TEXT, chat="chat")
    assert rehydrate._rehydrate_erased(memory.db)["candidates"] == 0
    assert [r["tier"] for r in _rows(memory)] == [forget.FORGOTTEN_TIER]


def test_a_legacy_forget_allows_a_distinct_result(memory):
    eid = _legacy(memory, False)
    assert forget.forget_episode(eid, tenant_id="default")["ok"]
    memory.now += 1
    assert not bridge.store_swarm_result("w", "one", TEXT, chat="chat")
    assert bridge.store_swarm_result("w", "two", TEXT + "east", chat="chat")


@pytest.mark.parametrize("text", LANGUAGES, ids=["en", "ar"])
@pytest.mark.parametrize("chat, uid, kept", [("chat", "", 0), ("chat", "later", 1), ("other", "", 1), ("", "", 1)])
def test_a_forgotten_chat_refuses_only_its_own_results(memory, text, chat, uid, kept):
    _legacy(memory, True, text)
    forget.forget_chat("chat", tenant_id="default")
    bridge.store_swarm_result("w", "two", text + "east", {"turn_uid": uid}, chat=chat)
    assert sum(r["tier"] != forget.FORGOTTEN_TIER for r in _rows(memory)) == kept


def test_a_tombstone_without_its_chat_refuses_its_beginning(memory):
    _legacy(memory, True)
    forget.forget_chat("chat", tenant_id="default")
    with memory.db:
        memory.db.execute("UPDATE episodes SET metadata_json = '{}'")
    assert not bridge.store_swarm_result("w", "one", TEXT, chat="chat")


def test_a_replay_looks_only_at_its_workers_rows(memory):
    seen = []
    memory.db.set_trace_callback(seen.append)
    bridge._existing_result(memory.db, "ep_new", "default", "swarm:w", TEXT, {"source": "swarm_result"})
    memory.db.set_trace_callback(None)
    [search] = [s for s in seen if "length(id)" in s]
    [plan] = memory.db.execute("EXPLAIN QUERY PLAN " + search)
    assert "idx_episodes_session_turn" in plan["detail"]


def test_each_space_reads_only_its_result(memory, monkeypatch):
    monkeypatch.setattr(scope, "_enforced", True)

    def write(space):
        return bridge.store_swarm_result("w", "same", TEXT, tenant_id=space)

    a, b = write("default"), write("team")
    assert a and b and a != b
    for space, own, other in [("default", a, b), ("team", b, a)]:
        assert read_episode(own, tenant_id=space)
        assert read_episode(other, tenant_id=space) is None
    memory.now += 1
    assert (write("default"), write("team")) == (a, b)
    assert len(_rows(memory)) == 2


def test_control_recovery_rejects_another_ending(memory):
    eid = bridge.store_swarm_result("w", "one", TEXT)
    [row] = _rows(memory)
    assert eid in rehydrate._ids_for(row, rehydrate._Candidate(TEXT))
    assert eid not in rehydrate._ids_for(row, rehydrate._Candidate(TEXT + "east"))


def test_evolution_keeps_each_delta_once(memory):
    def write(end):
        return bridge.log_evolution_v2("w", "one", "delta " + end, TEXT)

    first = write("east")
    assert first and write("west") != first
    memory.now += 1
    assert write("east") == first and len(_rows(memory)) == 2
