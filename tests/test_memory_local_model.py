"""The client that reads a turn later follows its answering clients."""
from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_core.agent import graph_respond, graph_supervisor
from kazma_core.memory import consolidator, task_queue as tq, worker_bootstrap as wb

from tests.test_memory_every_turn import _with_the_pool_full
from tests.test_memory_queue_retries import NOOR, _rows, mem  # noqa: F401
from tests.test_memory_recall_part_f_supervisor import _Fake, _Response, _spy

QUESTION = "My sister Noor started at the Gulbenkian museum as a curator."


def _client(url, name="home"):
    return NS(provider_name=name, config=NS(base_url=url, model="alpha"),
              chat=AsyncMock(return_value=_Response(NOOR)))


def _process(limit=1):
    worker = tq._MemoryWorker()
    tasks = worker._claim_batch(limit, "memory")
    for task in tasks:
        asyncio.run(worker._process("memory", task))
    return len(tasks)


@pytest.fixture
def models(mem, monkeypatch):
    cloud = _client("https://public.example", "other")
    registry = NS(get_client=Mock(return_value=cloud), get_client_by_provider=Mock(return_value=cloud))
    monkeypatch.setattr("kazma_core.model_registry.get_model_registry", lambda: registry)
    monkeypatch.setattr(tq, "_HANDLERS", {})
    monkeypatch.setattr(wb, "_registered", False)
    wb.register_v2_handlers()
    monkeypatch.setattr("kazma_core.memory.config.memory_rule", lambda **kw: True)
    monkeypatch.setattr("kazma_core.observability.llm_ledger.arecord_llm_call", AsyncMock())
    return cloud, _client("http://192.168.1.7/v1"), registry


def test_home_answer_waits_through_restart(mem, monkeypatch, models):
    cloud, home, registry = models
    monkeypatch.setattr("kazma_core.memory.recall.recall", _spy()[1])
    monkeypatch.setattr(graph_supervisor, "_turn_client", AsyncMock(return_value=(home, "alpha")))
    state = dict(messages=[dict(role="user", content=QUESTION)], iteration=0, max_iterations=5,
                 tenant_id="default", thread_id="local-test", turn_uid="home-turn")
    fake = _Fake()
    state.update(asyncio.run(graph_supervisor.supervisor_node(
        state, llm=cloud, system_prompt="You are Kazma.", tool_definitions=[], tool_executor=None,
        cost_breaker=fake, authority=fake, tracer=fake)))
    state.update(asyncio.run(graph_respond.respond_node(state, llm=cloud)))
    home.chat.assert_awaited_once()
    _with_the_pool_full(lambda: consolidator.remember_turn(state))
    assert _process() == _process() == 1
    assert cloud.chat.await_count == 0
    assert state["_post_turn_memory"]["local_model"] == "home:alpha"
    assert _rows(mem)[-1]["attempts"] == 0
    assert _process() == 0
    registry.get_client_by_provider.return_value = home
    monkeypatch.setattr(tq, "time", NS(time=lambda: 2e10))
    assert _process() == 1
    assert home.chat.await_count == 2
    assert mem.db.execute("SELECT object FROM beliefs WHERE predicate='works_at'").fetchone()[0] == "Gulbenkian museum"
    assert _process() == cloud.chat.await_count == 0


def test_day_of_waiting_and_ordinary_control(mem, monkeypatch, models):
    from kazma_core.memory import forget, local_model, schema_v2, v2_health
    from kazma_ui.i18n.catalog.memory import TRANSLATIONS

    cloud, home, registry = models
    assert not local_model._local_ref(cloud)
    route = {}
    for client in (home, cloud, home):
        local_model.saw_turn(route, client)
    assert not route["local_model"]
    alert = Mock()
    monkeypatch.setattr("kazma_core.observability.ops_alerts.alert", alert)
    registry.get_client_by_provider.return_value = None
    now = 2e9
    monkeypatch.setattr(tq, "time", NS(time=lambda: now))
    mem.db.execute("ALTER TABLE episodes DROP COLUMN local_model")
    mem.db.execute("INSERT INTO episodes(id, session_id, turn_number, user_text, created_at) VALUES "
                   "('old','chat',11,'Which flowers grow well here?',11)")
    mem.db.commit()
    schema_v2.ensure_primary_schema(mem.db)
    for i in range(10):
        mem.db.execute("INSERT INTO episodes(id, session_id, turn_number, user_text, created_at, local_model) "
                       "VALUES (?, 'chat', ?, ?, ?, 'home:alpha')", (str(i), i, QUESTION, i))
        assert tq.enqueue_task("micro_consolidation", {"episode_id": str(i)})
    mem.db.commit()
    assert tq.enqueue_task("micro_consolidation", {"episode_id": "old"})
    assert _process(11) == 11 and cloud.chat.await_count == 1
    assert "Noor" not in str(cloud.chat.await_args)
    for _ in range(24):
        now += 3600
        assert _process(10) == 10
    assert v2_health._queue_ages(mem.ops)["local_wait"] == 10
    assert all(not r["attempts"] and r["status"] != "failed" for r in _rows(mem))
    alert.assert_not_called()
    assert forget.forget_episode("9", tenant_id="default", conn=mem.db)["ok"]
    registry.get_client.return_value = home
    now += 3600
    assert _process(10) == 10 and home.chat.await_count == 9 and cloud.chat.await_count == 1
    line = TRANSLATIONS["memory.console.local_wait"]
    assert "local model" in line["en"] and "محلي" in line["ar"]


def test_lesson_and_backfill_follow_the_episode(mem, monkeypatch, models):
    from kazma_core.memory import backfill_v2 as bf
    from kazma_core.skills import self_improvement as si
    from kazma_core.skills.lesson_signal import LessonSignal

    cloud, home, registry = models
    monkeypatch.setattr(si, "_llm_for_delta", lambda: cloud)
    monkeypatch.setattr(si, "_held_lessons", lambda *args: [])
    monkeypatch.setattr(si, "self_improvement_enabled", lambda: True)
    monkeypatch.setattr(si, "get_self_improvement", lambda: NS(_enabled=True))
    mem.db.execute("INSERT INTO episodes(id, session_id, turn_number, user_text, created_at, local_model, metadata_json) "
                   """VALUES (?, 'chat', 1, ?, 1, 'home:alpha', '{"turn_uid":"uid"}')""", (bf.memory_row_id("1"), QUESTION))
    mem.db.commit()
    with closing(sqlite3.connect(":memory:")) as old:
        old.row_factory = sqlite3.Row
        old.execute("CREATE TABLE memories(id, content)")
        old.execute("INSERT INTO memories VALUES ('1', ?)", (QUESTION,))
        assert not bf._llm_extract_beliefs_from_memories(mem.db, old, {"id", "content"})
    assert not cloud.chat.await_count
    asyncio.run(si._learn_from_turn(QUESTION, "OK", session="chat", turn=1, tenant_id="default",
                                    turn_uid="uid", local_model="home:alpha", signal=LessonSignal("feedback", QUESTION)))
    assert not cloud.chat.await_count
    monkeypatch.setattr(tq, "time", NS(time=lambda: 2e10))
    registry.get_client_by_provider.return_value = home
    assert _process(2) == home.chat.await_count == 2 and not cloud.chat.await_count
