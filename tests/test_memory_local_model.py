"""The client that reads a turn later follows its answering clients."""
from __future__ import annotations

import ast
import asyncio
import dataclasses
import inspect
import re
import sqlite3
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from kazma_core.agent import graph_respond, graph_supervisor
from kazma_core.llm_provider import LLMConfig, LLMError, LLMProvider
from kazma_core.memory import consolidator, task_queue as tq, worker_bootstrap as wb

from tests.test_chat_history import _checkpoint
from tests.test_memory_event_time import _iso, _save, _user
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
    registry = NS(get_client=Mock(return_value=cloud), get_client_by_provider=Mock(return_value=cloud),
                  release_client=AsyncMock())
    monkeypatch.setattr("kazma_core.model_registry.get_model_registry", lambda: registry)
    monkeypatch.setattr(tq, "_HANDLERS", {})
    monkeypatch.setattr(wb, "_registered", False)
    wb.register_v2_handlers()
    monkeypatch.setattr("kazma_core.memory.config.memory_rule", lambda **kw: True)
    monkeypatch.setattr("kazma_core.observability.llm_ledger.arecord_llm_call", AsyncMock())
    return cloud, _client("http://192.168.1.7/v1"), registry


def _answered(monkeypatch, cloud, home):
    """The state of a turn that the home model was asked first."""
    monkeypatch.setattr("kazma_core.memory.recall.recall", _spy()[1])
    monkeypatch.setattr(graph_supervisor, "_turn_client", AsyncMock(return_value=(home, "alpha")))
    state = dict(messages=[dict(role="user", content=QUESTION)], iteration=0, max_iterations=5,
                 tenant_id="default", thread_id="local-test", turn_uid="home-turn")
    fake = _Fake()
    state.update(asyncio.run(graph_supervisor.supervisor_node(
        state, llm=cloud, system_prompt="You are Kazma.", tool_definitions=[], tool_executor=None,
        cost_breaker=fake, authority=fake, tracer=fake)))
    done = asyncio.run(graph_respond.respond_node(state, llm=cloud))
    assert done["memory_route"]["uid"] == "home-turn"
    state.update(done)
    home.chat.assert_awaited_once()
    return state


def test_a_backup_in_the_cloud_makes_the_turn_ordinary(mem, monkeypatch, models):
    cloud, home, _ = models
    home.chat.side_effect = LLMError("busy", transient=True)
    monkeypatch.setattr(graph_supervisor, "_failover_clients", {})
    monkeypatch.setattr("kazma_core.retry.load_retry_config", lambda: dict(max_attempts=1, min_wait=0, max_wait=0))
    monkeypatch.setattr("kazma_core.agent.nonstop.get_nonstop_config", lambda: NS(
        failover=NS(enabled=True, chain=["other:alpha"], cooldown_seconds=1)))
    state = _answered(monkeypatch, cloud, home)
    assert cloud.chat.await_count == 1 and "local_model" not in state["_post_turn_memory"]


@pytest.mark.parametrize("marked", [True, False])
def test_a_backup_goes_on_with_what_the_local_turn_read(mem, monkeypatch, models, marked):
    """The prompt made for the local model may hold marked memories. With none there, the turn is ordinary."""
    from kazma_core.agent import local_memory_consent

    if marked:
        mem.db.execute("INSERT INTO episodes(id, session_id, turn_number, user_text, created_at, local_model) "
                       "VALUES ('old', 'other-chat', 1, 'Orchids', 11, 'home:alpha')")
        mem.db.commit()
    monkeypatch.setattr(local_memory_consent, "_share_enabled", lambda: True)
    cloud, home, _ = models
    home.chat.side_effect = LLMError("busy", transient=True)
    monkeypatch.setattr(graph_supervisor, "_failover_clients", {})
    monkeypatch.setattr("kazma_core.retry.load_retry_config", lambda: dict(max_attempts=1, min_wait=0, max_wait=0))
    monkeypatch.setattr("kazma_core.agent.nonstop.get_nonstop_config", lambda: NS(
        failover=NS(enabled=True, chain=["other:alpha"], cooldown_seconds=1)))
    state = _answered(monkeypatch, cloud, home)
    assert cloud.chat.await_count == 1
    assert state["_post_turn_memory"].get("local_model") == ("shared" if marked else None)
    assert state["memory_route"].get("local_model") == ("shared" if marked else "")


def test_home_answer_waits_through_restart(mem, monkeypatch, models):
    cloud, home, registry = models
    state = _answered(monkeypatch, cloud, home)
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
    monkeypatch.setenv("KAZMA_LITELLM_URL", "http://127.0.0.1:4000")
    proxied = LLMProvider(LLMConfig(base_url="https://public.example/v1", api_key="k", model="m"))
    assert "127.0.0.1" in proxied.config.base_url and not local_model._local_ref(proxied)
    assert local_model.turn_route({"turn_uid": "b", "memory_route": {"uid": "a", "local_model": ""}}) == {"uid": "b"}
    route = {}
    for client in (home, cloud, home):
        local_model.saw_turn(route, client)
    assert not route["local_model"]
    alert = Mock()
    monkeypatch.setattr("kazma_core.observability.ops_alerts.alert", alert)
    registry.get_client_by_provider.return_value = None
    now = 2e9
    monkeypatch.setattr(tq, "time", NS(time=lambda: now))
    mem.db.execute("DROP INDEX idx_episodes_local")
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
    ages = v2_health._queue_ages(mem.ops)
    assert ages["local_wait"] == 10 and ages["oldest_pending_s"] is None
    assert all(not r["attempts"] and r["status"] != "failed" for r in _rows(mem))
    alert.assert_not_called()
    assert forget.forget_episode("9", tenant_id="default", conn=mem.db)["ok"]
    registry.get_client.return_value = home
    now += 3600
    assert _process(10) == 10 and home.chat.await_count == 9 and cloud.chat.await_count == 1
    line = TRANSLATIONS["memory.console.local_wait"]
    assert "local model" in line["en"] and "محلي" in line["ar"]


@pytest.mark.parametrize("before, known", [("home:alpha", True), ("", False)])
def test_a_turn_knows_that_the_one_cut_off_before_it_was_local(mem, models, before, known):
    from kazma_core.memory.local_model import saw_turn, turn_route

    route = turn_route({"turn_uid": "now", "memory_route": {"uid": "cut", "local_model": before}})
    saw_turn(route, models[0])
    done = asyncio.run(graph_respond.respond_node(dict(
        messages=[_user("No, that is wrong.", _iso(1)), dict(role="assistant", content="Sorry.")], iteration=0,
        max_iterations=5, tenant_id="default", thread_id="local-test", turn_uid="now", memory_route=route), llm=models[0]))
    assert ("previous_local" in done["_post_turn_memory"]) == known and "local_model" not in done["_post_turn_memory"]


def test_a_stopped_turn_keeps_its_model(mem, models, tmp_path):
    """The turn never reached its end: the reconcile pass writes it, and the checkpoint names its models."""
    from kazma_core.memory import turn_reconcile

    for uid, model in (("one", "home:alpha"), ("two", "home:alpha"), ("two", ""), ("two", "home:alpha")):
        _checkpoint("cut", [], memory_route={"uid": uid, "local_model": model})
    _save(NS(dir=tmp_path), "cut", [{**_user("How large is the Gulbenkian museum?", _iso(1)), "turn_uid": "one"},
                                    {**_user("Which flowers grow well here?", _iso(1)), "turn_uid": "two"}], thread_id="cut")
    turn_reconcile.run_turn_reconcile_pass()
    assert _process(2) == 2 and models[0].chat.await_count == 1
    assert "flowers" in str(models[0].chat.await_args) and "Gulbenkian" not in str(models[0].chat.await_args)


@pytest.mark.parametrize("at_home", [True, False])
def test_a_turn_stopped_in_its_first_call_keeps_its_model(mem, models, at_home):
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
    from langgraph.graph import StateGraph

    from kazma_core.agent.state import SupervisorState
    from kazma_core.agent.task_driver import SurfaceProfile, drive_turn
    from kazma_core.checkpoint_serde import kazma_checkpoint_serde
    from kazma_core.memory.chat_history import checkpoint_models
    from kazma_core.paths import checkpoints_db

    cloud, home, registry = models
    registry.get_client.return_value = home if at_home else cloud
    question = _user("Which flowers grow well here?", _iso(1)) | {"turn_uid": "one"}

    async def stopped():
        asked = asyncio.Event()

        async def supervisor(state):
            asked.set()
            await asyncio.sleep(60)

        async with AsyncSqliteSaver.from_conn_string(str(checkpoints_db())) as saver:
            saver.serde = kazma_checkpoint_serde()
            built = StateGraph(SupervisorState).add_node(supervisor).set_entry_point("supervisor")
            turn = asyncio.create_task(drive_turn(
                graph=built.compile(checkpointer=saver), thread_id="cut", graph_input={"messages": [question]},
                config={"configurable": {"thread_id": "cut"}}, surface=SurfaceProfile(name="web"),
                enforce_budget=False, wrap_workspace=False))
            await asyncio.wait_for(asked.wait(), 30)
            turn.cancel()
            await asyncio.gather(turn, return_exceptions=True)

    asyncio.run(stopped())
    assert checkpoint_models("cut") == ({"one": "home:alpha"} if at_home else {})


@pytest.mark.parametrize("cause, status, attempts", [(httpx.ConnectError("refused"), "pending", 0), (None, "failed", 6)])
def test_only_a_model_that_is_away_is_waited_for(mem, monkeypatch, models, cause, status, attempts):
    _, home, registry = models
    monkeypatch.setattr("kazma_core.observability.ops_alerts.alert", Mock())
    registry.get_client_by_provider.return_value = home
    home.chat.side_effect = failure = LLMError("HTTP 400: the text is too long")
    failure.__cause__ = cause
    mem.db.execute("INSERT INTO episodes(id, session_id, turn_number, user_text, created_at, local_model) "
                   "VALUES ('x', 'chat', 1, ?, 1, 'home:alpha')", (QUESTION,))
    mem.db.commit()
    assert tq.enqueue_task("micro_consolidation", {"episode_id": "x"})
    for step in range(6):
        monkeypatch.setattr(tq, "time", NS(time=lambda: 2e9 + 3601 * step))
        assert _process() == 1
    assert (_rows(mem)[0]["status"], _rows(mem)[0]["attempts"]) == (status, attempts)
    assert registry.release_client.await_count == 6


@pytest.mark.parametrize("cause, away", [(404, True), (502, True), (503, True), (httpx.ConnectTimeout("off"), True),
                                         (400, False), (500, False), (httpx.ReadTimeout("slow"), False)])
def test_a_second_local_model_is_asked_and_a_refusal_is_kept(models, cause, away):
    from kazma_core.memory.local_model import WaitForLocal, read_turn

    _, home, registry = models
    registry.get_client_by_provider.return_value = home
    second = registry.get_client.return_value = _client("http://192.168.1.8/v1", "second")
    home.chat.side_effect = failure = LLMError("no answer")
    failure.__cause__ = cause if isinstance(cause, Exception) else httpx.HTTPStatusError(
        "x", request=httpx.Request("POST", "http://192.168.1.7"), response=httpx.Response(cause))
    assert asyncio.run(read_turn("home:alpha", lambda client: client.chat())).content == NOOR
    second.chat.side_effect = off = LLMError("off")
    off.__cause__ = httpx.ConnectError("off")
    with pytest.raises(WaitForLocal if away else LLMError):
        asyncio.run(read_turn("home:alpha", lambda client: client.chat()))


@pytest.mark.parametrize("forgotten", [False, True])
def test_a_lesson_follows_the_episode(mem, monkeypatch, models, forgotten):
    from kazma_core.memory import forget
    from kazma_core.skills import self_improvement as si
    from kazma_core.skills.lesson_signal import LessonSignal

    cloud, home, registry = models
    monkeypatch.setattr(si, "_llm_for_delta", lambda: cloud)
    monkeypatch.setattr(si, "_held_lessons", lambda *args: [])
    monkeypatch.setattr(si, "self_improvement_enabled", lambda: True)
    monkeypatch.setattr(si, "get_self_improvement", lambda: NS(_enabled=True))
    mem.db.execute("INSERT INTO episodes(id, session_id, turn_number, user_text, created_at, local_model, metadata_json) "
                   """VALUES ('1', 'chat', 1, ?, 1, 'home:alpha', '{"turn_uid":"uid"}')""", (QUESTION,))
    mem.db.commit()
    asyncio.run(si._learn_from_turn(QUESTION, "OK", session="chat", turn=1, tenant_id="default",
                                    turn_uid="uid", local_model="home:alpha", signal=LessonSignal("feedback", QUESTION)))
    assert not cloud.chat.await_count
    assert _process(2) == 0 and QUESTION not in str(_rows(mem))  # not asked at once, and no text in the queue
    monkeypatch.setattr(tq, "time", NS(time=lambda: 2e10))
    registry.get_client_by_provider.return_value = home
    if forgotten:
        assert forget.forget_episode("1", tenant_id="default", conn=mem.db)["ok"]
    assert _process(2) == 1 and home.chat.await_count == (not forgotten) and not cloud.chat.await_count


def _respond(cloud, *said, uid="home-turn", local_model="home:alpha", **state):
    """The answer step of a turn, with a cloud client for its extra calls."""
    messages = [dict(role=("user", "assistant")[i % 2], content=text) for i, text in enumerate(said)]
    return asyncio.run(graph_respond.respond_node(dict(
        messages=messages, iteration=0, max_iterations=5, tenant_id="default", thread_id="local-test", turn_uid=uid,
        memory_route={"uid": uid, "local_model": local_model}, **state), llm=cloud))


@pytest.mark.parametrize("extra", ["intent", "synthesis", "format", ""])
def test_an_extra_call_to_the_cloud_makes_the_turn_ordinary(mem, monkeypatch, models, extra):
    from kazma_core.agent.intent import classify

    cloud, home, _ = models
    if extra == "intent":
        real = classify.classify_turn

        async def asked(*args, **kwargs):
            return dataclasses.replace(await real(*args, **kwargs), source="mixed")

        monkeypatch.setattr(classify, "classify_turn", asked)
        done = _answered(monkeypatch, cloud, home)
    else:
        answer = "# Flowers\n\nRoses. Lilies." if extra == "format" else "Roses. Lilies."
        done = _respond(cloud, "Explain flowers in one paragraph.", answer, force_synthesis=extra == "synthesis")
        assert cloud.chat.await_count == bool(extra)
    assert ("local_model" in done["_post_turn_memory"]) == (not extra)


def test_every_model_call_of_a_turn_is_marked_first():
    """Also the second try after an empty answer: a call without its mark could leave a turn local."""
    found = 0
    for module in (graph_supervisor, graph_respond):
        for node in ast.walk(ast.parse(inspect.getsource(module))):
            body = node.body if isinstance(getattr(node, "body", None), list) else []
            for at, step in enumerate(body):
                if not isinstance(step, (ast.Assign, ast.Return)):
                    continue
                if call := re.search(r"await invoke_llm_chat\((\w+)", text := ast.unparse(step)):
                    found += 1
                    assert any(re.match(rf"saw_turn\(\w+, {call[1]}\b", ast.unparse(s)) for s in body[:at]), text
    assert found >= 4


def test_a_person_gets_only_a_local_model_they_may_use(monkeypatch, models):
    from kazma_core.memory.local_model import WaitForLocal, _memory_client

    _, home, registry = models
    registry.get_client_by_provider.return_value = home
    assert _memory_client("home:alpha") is home
    monkeypatch.setattr("kazma_core.spaces.person_models.model_for_work", lambda ref: "other:beta")
    with pytest.raises(WaitForLocal):
        _memory_client("home:alpha")


def test_a_mark_is_added_to_a_row_already_there(mem):
    from kazma_core.memory import dual_write

    for mark in ({}, {"local_model": "home:alpha"}, {}):
        assert dual_write.mirror_episode(session_id="chat", turn_number=1, user_text=QUESTION, assistant_text="OK",
                                         tenant_id="default", metadata=mark)
    assert [row[0] for row in mem.db.execute("SELECT local_model FROM episodes")] == ["home:alpha"]


@pytest.mark.parametrize("before, shown", [({"local_model": "home:alpha"}, False), ({}, True)])
def test_the_local_answer_before_is_not_shown_to_a_cloud_model(mem, monkeypatch, models, before, shown):
    from kazma_core.skills import self_improvement as si

    learn = AsyncMock()
    monkeypatch.setattr(si, "_learn_from_turn", learn)
    monkeypatch.setattr(si, "self_improvement_enabled", lambda: True)
    done = _respond(models[0], QUESTION, "The local answer.", "No, that is wrong. I meant the other museum.", "Sorry.",
                    uid=f"now-{shown}", local_model="", _post_turn_memory=before)

    async def close():
        assert si.learn_from_finished_turn(done, thread_id=f"chat-{shown}")

    monkeypatch.setattr(si, "_learned", type(si._learned)())
    asyncio.run(close())
    assert learn.call_args.kwargs["previous"] == ("The local answer." if shown else "")


@pytest.mark.parametrize("gone, then", [("AskerLeft", "dropped"), ("AskerDisabled", "wait")])
def test_a_lesson_is_not_learned_for_a_member_who_left(mem, monkeypatch, models, gone, then):
    from kazma_core.spaces import identity, scope

    monkeypatch.setattr(scope, "_enforced", True)
    monkeypatch.setattr(identity, "work_scope", Mock(side_effect=getattr(identity, gone)()))
    monkeypatch.setattr(identity, "acting_account", lambda space: "maker")
    assert getattr(tq._task_binding("turn_lesson", {"tenant_id": "shared", "asker": "noor"}), then)


def test_a_turn_runs_when_its_model_cannot_be_read(monkeypatch):
    from kazma_core.memory.local_model import begin_turn

    monkeypatch.setattr("kazma_core.runtime.live_llm.turn_registry_client",
                        Mock(side_effect=sqlite3.OperationalError("database is locked")))
    state = {"messages": [_user(QUESTION, _iso(1))], "turn_uid": "x"}
    begin_turn(state)
    assert "memory_route" not in state
