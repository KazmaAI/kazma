"""A permitted answer is itself a source for the next chat."""
from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest
from kazma_core.agent import local_memory_consent as consent, turn_budget
from kazma_core.agent.task_driver import SurfaceProfile, drive_turn
from kazma_core.agent.turn_identity import open_turn
from kazma_core.memory import dual_write, local_model, swarm_bridge, topic_rollups, topic_summaries, turn_reconcile
from kazma_core.memory.belief_mutation import mutate_belief
from kazma_core.memory.consolidator import _mirror_turn_to_v2
from kazma_core.memory.entity_resolution import join_entities, resolve_entity
from kazma_core.memory.local_sharing import local_sharing
from kazma_core.memory.recall import format_recall_block, recall
from kazma_core.time_travel import checkpoint_payload_from_snapshot

from tests.test_chat_history import _checkpoint
from tests.test_local_memory_consent import _FakeResp, _reply, _results, _TC, case, sharing, tools  # noqa: F401
from tests.test_memory_local_sharing import _no_models, mem  # noqa: F401
from tests.test_memory_local_summaries import HOME, WEEK, _topic, clients, models  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize("switch", [False, True, "failure"])
async def test_other_chat(tools, sharing, switch, monkeypatch):
    def save(done):
        post = dict(done["_post_turn_memory"])
        post.pop("previous_local", None)
        return _mirror_turn_to_v2(done["messages"], created_at=post.pop("at"), **post)

    c = tools
    monkeypatch.setattr(consent, "_differs", compare := Mock(wraps=consent._differs))
    c.client.config.base_url = "http://127.0.0.1"
    c.client.chat.return_value = _FakeResp(c.value)
    first = await c.run(dict(c.state, thread_id="home", turn_uid="one",
                             messages=[dict(role="user", content=c.value)]), "home")
    one = save(first)
    assert first["memory_route"]["local_model"] == "test:test" and not compare.called
    c.client.config.base_url = "https://public.example"
    c.state.update(turn_uid="two", messages=[dict(role="user", content=c.text)])
    sharing.on = bool(switch)
    if switch == "failure":
        compare.side_effect = RuntimeError("unavailable")
    c.client.chat.return_value = _FakeResp(c.value + " " + c.answer)
    done = await c.run()
    if not switch:
        done = await c.run(_reply(done, "yes"))
    compare.side_effect = None
    assert done["messages"][-1]["content"] == c.value + " " + c.answer
    assert c.secret in str(c.client.chat.await_args) and compare.call_count == 1
    two = save(done)
    c.other = "Volcanoes basalt lava" if c.lang == "en" else "براكين حمم بازلت"
    c.client.chat.return_value = _FakeResp(c.other)
    plain = await c.run(dict(c.state, turn_uid="three", messages=[dict(role="user", content=c.other)]))
    assert c.secret not in str(c.client.chat.await_args) and compare.call_count == 2
    three = save(plain)
    sharing.on = False
    closed = await c.run(dict(c.state, thread_id="other", turn_uid="four", scheduled_occurrence="once"), "other")
    assert c.secret not in str(c.client.chat.await_args)

    async def tool(name, **kw):
        return await c.registry.get_tool("memory_" + name).func(**kw)

    for state in (closed, done, first):
        with local_sharing(state["local_memory_mode"]):
            for result in (format_recall_block(recall(c.value, tenant_id="default")),
                           await tool("search", query=c.value), await tool("list", about=c.value)):
                assert (c.secret in result, c.answer in result) == (state is not closed,) * 2
            for eid in (one, two):
                assert (c.secret in await tool("read", id=eid)) == (state is not closed)
            assert c.other in await tool("read", id=three)
    assert done["local_memory_used"] and done["memory_route"]["local_model"] == "shared"
    assert checkpoint_payload_from_snapshot(done, "fork")["memory_route"] == done["memory_route"]
    assert not plain["local_memory_used"] and not plain["_post_turn_memory"].get("local_model")


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["ask", "yes", "switch", "failure", "empty"])
async def test_tool_then_fact(tools, sharing, mode, monkeypatch):
    c = tools
    open_turn(c.state)
    c.state["messages"][0]["content"] = "Remember volcanoes" if c.lang == "en" else "تذكر البراكين"
    sharing.on = mode not in ("ask", "yes")
    if mode == "yes":
        c.state["local_memory_answers"] = {"": "yes"}
    if mode == "empty":
        c.mem.db.execute("UPDATE beliefs SET metadata_json='{}'")
        c.mem.db.commit()
    monkeypatch.setattr(consent, "_differs", compare := Mock(wraps=consent._differs))
    monkeypatch.setattr(consent, "_tool_differs", preview := AsyncMock(wraps=consent._tool_differs))
    if mode == "failure":
        preview.side_effect = RuntimeError("unavailable")
    c.plan([c.search], [c.again], [_TC("note", "memory_store", {"text": c.value})])
    done = await c.go()
    if mode == "ask":
        done = await c.go(_reply(done, "yes"))
    assert c.secret in _results(done)[0] and done["messages"][-1]["content"] == c.answer
    expected = None if mode == "empty" else "shared"
    assert compare.call_count == preview.await_count == int(bool(expected))
    assert done["_post_turn_memory"].get("local_model") == expected
    fact, = c.mem.db.execute("SELECT metadata_json FROM beliefs WHERE id!=?", (c.bid,))
    assert json.loads(fact[0]).get("local_model") == expected
    assert c.mem.db.execute("SELECT local_model FROM episodes WHERE session_id='memory_store'").fetchone()[0] == expected


@pytest.mark.parametrize("marks", ["SS", "LS", "SL"])
def test_same_day(mem, clients, marks):
    cloud, home, _, registry = clients
    _topic(mem, marks + "CC")
    mem.db.execute("UPDATE episodes SET local_model='shared' WHERE turn_number<=2 AND local_model IS NULL")
    mem.db.commit()
    assert asyncio.run(topic_summaries.summarize_period("default", *WEEK))
    assert (cloud.chat.await_count, home.chat.await_count) == (int("L" not in marks), int("L" in marks))
    if "L" not in marks:
        assert asyncio.run(local_model.read_turn("shared", lambda client: client.chat()))
        assert cloud.chat.await_count == 2 and not home.chat.called and not registry.release_client.called
        registry.get_client_by_provider.assert_not_called()
    meta, = mem.db.execute("SELECT metadata_json FROM memory_summaries").fetchone()
    assert json.loads(meta)["local_model"] == (HOME if "L" in marks else "shared")


@pytest.mark.asyncio
async def test_stop_during_first_answer(case, sharing):
    sharing.on = True

    async def stop(*args, **kw):
        driver.cancel()
        await asyncio.Event().wait()

    case.client.chat.side_effect = stop
    config = {"configurable": {"thread_id": "chat"}}
    driver = asyncio.create_task(drive_turn(graph=case.graph, thread_id="chat", graph_input=case.state, config=config,
                                            surface=SurfaceProfile("web"), enforce_budget=False, wrap_workspace=False))
    with pytest.raises(asyncio.CancelledError):
        await driver
    stored = (await case.graph.aget_state(config)).values
    assert stored["memory_route"] == {"uid": case.state["turn_uid"], "local_model": "shared"}


def test_a_cloud_backup_keeps_a_mark(monkeypatch):
    monkeypatch.setattr(local_model, "_local_ref", lambda client, *_: client)
    route, pending = dict(uid="turn", local_model=HOME), {}
    token = local_model.PENDING_ROUTE.set(pending)
    try:
        for client in ("", HOME):
            local_model.saw_turn(route, client)
            assert route == pending == dict(uid="turn", local_model="shared")
    finally:
        local_model.PENDING_ROUTE.reset(token)


def test_cut_and_recovered(mem, monkeypatch):
    route = dict(uid="turn", local_model="")
    end = turn_budget._reply_update(dict(turn_uid="turn", local_memory_used=True, memory_route=route), None, "Stopped")
    for version in (route, end["memory_route"], route):
        _checkpoint("chat", [], memory_route=version)
    monkeypatch.setattr(turn_reconcile.memory_config, "memory_rule", lambda **kw: True)
    row = dict(thread_id="chat", session_id="chat", tenant_id="default", updated_at="", created_at="",
               messages=[dict(role="user", content="Where is Orchid?", turn_uid="turn"),
                         dict(role="assistant", content="Orchid harbor")])
    assert turn_reconcile._reconcile_session(mem.db, row, 2e9, {}) == (1, 0)
    assert mem.db.execute("SELECT local_model FROM episodes").fetchone()[0] == "shared"


def test_twins_and_rollup(mem, clients, monkeypatch):
    db = mem.db
    _topic(mem, "CCCC")
    _topic(mem, "L", "z")
    db.execute("UPDATE episodes SET local_model='shared' WHERE id='defaultorchid1'")
    db.commit()
    assert asyncio.run(topic_summaries.summarize_period("default", *WEEK))
    assert clients[1].chat.await_count == 1 and not clients[0].chat.called
    part, = db.execute("SELECT id FROM memory_summaries").fetchone()
    db.execute("UPDATE memory_summaries SET metadata_json=?", (json.dumps(dict(local_model="shared")),))
    monkeypatch.setattr(topic_rollups, "_parts_of", lambda *_: [part])
    assert topic_rollups._read_parts(db, "roll", "default")[0]["local_model"] == HOME
    monkeypatch.setattr(local_model, "may_embed", lambda *_: False)
    ids = {r[0] for r in db.execute("SELECT id FROM episodes WHERE 1" + local_model.embedding_filter("episodes"))}
    assert "defaultorchid1" in ids and "defaultz1" not in ids


@pytest.mark.parametrize("marks", [("shared", HOME), (HOME, "shared")])
def test_merges(mem, marks):
    db = mem.db
    for i, mark in enumerate(marks):
        assert dual_write.mirror_episode(session_id="chat", turn_number=1, user_text="Orchid harbor",
                                         metadata=dict(local_model=mark))
        assert swarm_bridge.store_swarm_result("worker", "task", "Orchid harbor", dict(local_model=mark))
        token = local_model._FACT_MODEL.set(mark)
        try:
            resolve_entity(db, ("Flowers", "Orchid")[i])
            mutate_belief(db, "user", "lives_in", "Orchid", ops_conn=mem.ops, started="2020" if i else None)
        finally:
            local_model._FACT_MODEL.reset(token)
    src, tgt = db.execute("SELECT * FROM entities ORDER BY id DESC")
    join_entities(db, src, tgt, "default")
    assert [r[0] for r in db.execute("SELECT local_model FROM episodes")] == [HOME, HOME]
    for sql in ("beliefs", "entities WHERE id='flowers'"):
        assert json.loads(db.execute("SELECT metadata_json FROM " + sql).fetchone()[0])["local_model"] == HOME
