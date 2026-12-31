from __future__ import annotations
import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import httpx
import pytest
from fastapi import FastAPI
from kazma_core.safety import hitl_gates
from kazma_core.spaces import scope
from kazma_core.swarm import shared_approvals, single_operator
from kazma_ui import active_turns, auth, gate_view, hitl_answerers, hitl_gate_bridge
from kazma_ui.routes_direct import misc
from tests.test_approvals_reach_the_asker import team  # noqa: F401
from tests.test_bridge_approval_actor import gate_db  # noqa: F401
from tests.test_chat_session_routes_off_loop import client_and_store  # noqa: F401
from tests.test_swarm_bus_approvals import _Card, _id_of, _middleware, _until

@pytest.fixture
def web(monkeypatch, gate_db):
    monkeypatch.setattr(auth, "aget_kazma_secret", AsyncMock(return_value=""))
    monkeypatch.setattr(auth, "admin_decision", lambda request: "ok")
    monkeypatch.setattr(auth, "get_request_principal", lambda request: {"username": "layla"})
    monkeypatch.setattr(single_operator, "swarm_refusal", lambda: None)
    monkeypatch.setattr("kazma_ui.thread_ownership.owned_threads_async", AsyncMock(return_value=[]))
    app = FastAPI()
    misc.register_misc_routes(SimpleNamespace(
        app=app, session_store=None, _graph_holder={}, _hitl_state={"graph": object(), "checkpointer": object()}))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost")

@pytest.mark.parametrize("space_only", [False, True])
@pytest.mark.parametrize("stop", ["task", "every run", "worker"])
async def test_a_stopped_task_takes_its_card_along(web, monkeypatch, stop, space_only):
    """Controls: another task's card stays, and so does the card of a worker
    switched off, whose running task goes on."""
    from kazma_core.safety import bus_bridge
    from kazma_core.swarm import SwarmConfig, SwarmEngine, SwarmTask
    from kazma_core.swarm.bus import NullBusAdapter
    from kazma_core.swarm.config import WorkerConfig

    monkeypatch.setenv("KAZMA_SHARED_BREAKERS", "0")
    monkeypatch.setenv("KAZMA_TEMPORAL", "0")
    monkeypatch.setattr(bus_bridge, "live_watcher", lambda: SimpleNamespace(kind="ui"))
    monkeypatch.setattr("kazma_core.swarm.safety._kept_in_its_space", lambda: space_only)
    middleware = _middleware(monkeypatch, NullBusAdapter())
    engine = SwarmEngine(SwarmConfig(enabled=True, workers=[]))
    engine.add_worker(WorkerConfig(name="w", type="in_process"))

    async def ask(prompt, context=None):
        await middleware.check("file_write", "{}", task_id=context.task_id, worker_name="w")
        raise AssertionError("the stopped task went on")

    async def listed(count):
        while len(rows := (await web.get("/api/pending-approvals")).json()["pending"]) != count:
            await asyncio.sleep(.02)
        return {row["gate_id"] for row in rows}

    engine.get_worker("w").dispatch = ask
    task = SwarmTask(prompt="work", workers=["w"])
    async with web, asyncio.timeout(30):
        other = asyncio.create_task(middleware.check("file_write", "{}", task_id="other", worker_name="w"))
        before = await listed(1)
        run = asyncio.create_task(engine.dispatch(task))
        both = await listed(2)
        if stop == "worker":
            assert await engine.stop_worker("w") and await listed(2) == both
        assert await engine.stop_all_runs() if stop == "every run" else await engine.cancel_task(task.id)
        assert await listed(1) == before
        await run
        gate, = both - before
        with pytest.raises(hitl_gates.TransitionConflict):  # an answer that comes later runs nothing
            await hitl_gates.claim_gate_async(gate, "approve", "late")
        other.cancel()
        await asyncio.gather(other, return_exceptions=True)


@pytest.mark.parametrize("action,outcome", [("approve", "approved"), ("deny", "denied")])
async def test_running_worker(web, monkeypatch, action, outcome):
    card = _Card("telegram", monkeypatch)
    worker = _middleware(monkeypatch, card.adapter)
    ran = []
    async def work():
        if await worker.check("file_write", '{"path":"one.txt"}', task_id="job"):
            ran.append("one.txt")
    async with web:
        task = asyncio.create_task(work())
        active_turns.register_turn("job", task)
        try:
            await _until(lambda: card.buttons)
            gate = _id_of(card.buttons[0])
            row = await hitl_gates.gate_for_async(gate)
            assert active_turns.is_turn_running(row.thread_id)
            url = f"/api/approve/{row.thread_id}"
            body = {"interrupt_id": gate, "action": action}
            assert (await web.post("/api/approve/other", json=body)).status_code >= 400
            assert (await web.post(url, json=dict(body, gate_id="other"))).status_code >= 400
            response = await web.post(url, json=body)
            assert (response.status_code, response.json()["view"]["state"]) == (200, outcome)
            repeat = await web.post(url, json=dict(body, action="deny" if action == "approve" else "approve"))
            assert (repeat.status_code, repeat.json()["view"]["state"]) == (409, outcome)
            await task
            assert ran == (["one.txt"] if action == "approve" else [])
            assert (await hitl_gates.gate_for_async(gate)).decision == action
        finally:
            active_turns.unregister_turn("job", task)
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

@pytest.mark.real_features
@pytest.mark.parametrize("case", ["answer", "role", "left", "unavailable"])
async def test_dashboard_and_bell(web, team, monkeypatch, case):
    from kazma_core.observability.alerts import alert_link
    gate, url = "worker-1", "/api/approve/job"
    with scope.bind_scope(team.space, team.accounts["reem"]):
        await asyncio.to_thread(hitl_gates.register_gate, hitl_gates.GateRow(
            gate_id=gate, thread_id="job", tenant_id=team.space, tool="file_write", mechanism="swarm_bus"))
        await asyncio.to_thread(shared_approvals.open_request, gate, tool="file_write", args="{}",
                                space=team.space, asker=team.accounts["reem"], deadline=time.time() + 60)
    body = {"gate_id": gate, "action": "approve"}
    async with web:
        with scope.bind_scope(team.space, team.accounts["omar"]):
            assert (await web.post(url, json=body)).status_code == 403
            assert not (await web.get("/api/pending-approvals")).json()["pending"]
            assert not await asyncio.to_thread(hitl_answerers.bell_items, request=object())
        with scope.bind_scope(team.space, team.accounts["reem"]):
            if case == "role":
                monkeypatch.setattr(auth, "admin_decision", lambda request: "forbidden")
                assert (await web.post(url, json=body)).status_code == 403
                assert not any(i.get("id") == "approval-worker-1" for i in (await web.get("/api/alerts/recent")).json())
                monkeypatch.setattr(auth, "admin_decision", Mock(side_effect=OSError))
                assert (await web.post(url, json=body)).status_code == 503
                return
            if case == "left":
                monkeypatch.setattr(shared_approvals, "departed_refusal", lambda _: "asker_left")
                reply = await web.post(url, json=body)
                assert reply.status_code == 409 and reply.json()["hitl_state"] == "settled"
                return
            if case == "unavailable":
                await asyncio.to_thread(hitl_gates.register_gate, hitl_gates.GateRow(
                    gate_id="other", thread_id="job", tenant_id=team.space, mechanism="bus_bridge",
                    asker=team.accounts["reem"], tool="file_write"))
                monkeypatch.setattr(shared_approvals, "get", Mock(side_effect=OSError))
                assert (await web.post(url, json=body)).status_code == 503
                assert [i["gate_id"] for i in (await web.get("/api/pending-approvals")).json()["pending"]] == ["other"]
                assert [i["id"] for i in await asyncio.to_thread(hitl_answerers.bell_items, request=object())] == ["approval-other"]
                return
            for lang in ("en", "ar"):
                bell = await asyncio.to_thread(hitl_answerers.bell_items, lang, request=object())
                assert alert_link(bell[0]) == "/swarm?approval=" + gate
            listed = (await web.get("/api/pending-approvals")).json()["pending"]
            assert [item["gate_id"] for item in listed] == [gate]
            assert listed[0]["always_ask"] and not listed[0]["yolo_allowed"]
            assert (await web.post(url, json=body)).status_code == 200
            assert not (await web.get("/api/pending-approvals")).json()["pending"]
            assert (await asyncio.to_thread(gate_view.status_rows, "job"))[1][0].decision == "approved"
            await asyncio.to_thread(shared_approvals.close, gate)

@pytest.mark.parametrize("args", ['{"path":"one.txt"}', '{"path":'])
def test_worker_view(args):
    row = hitl_gates.GateRow(gate_id="a", thread_id="job", tool="file_write", mechanism="swarm_bus", args_json=args)
    card = gate_view.resolve_gate_views([], [row], authoritative=True)[0]["payload"]
    item = hitl_gate_bridge.gate_row_to_pending_item(row)
    assert card["args"] == item["arguments"] == row.args()
    assert card["always_ask"] and item["always_ask"] and not card["yolo_allowed"] and not item["yolo_allowed"]
    assert card["card_notes"] == ([{"code": "text_missing"}] if row.args_cut else [])

@pytest.mark.parametrize("decision,expected", [
    ("approved", "approved"), ("denied", "denied"), ("offline", "pending"), ("cancelled", "denied"),
    ("orphaned", "error"), ("", "error"), ("unknown", "error"), ("approve", "approved")])
def test_worker_outcome(gate_db, monkeypatch, decision, expected):
    pending = decision in ("approved", "denied", "offline")
    monkeypatch.setattr(shared_approvals, "get", Mock(return_value={"status": decision}, side_effect=OSError if decision == "offline" else None))
    row = hitl_gates.GateRow(gate_id="a", thread_id="job", tool="file_write", mechanism="graph" if decision == "approve" else "swarm_bus",
                             state="pending" if pending else "settled", decision="" if pending else decision)
    gate_db.register_gate(row)
    rows, authoritative = asyncio.run(gate_view.live_snapshot_async("job")) if pending else ([row], True)
    assert gate_view.resolve_gate_views([], rows, authoritative=authoritative)[0]["state"] == expected

def test_status_worker_outcomes(web, client_and_store, monkeypatch):
    from kazma_core.tenant_context import tenant_scope
    client, store = client_and_store
    client.app.middleware("http")(auth.create_tenant_middleware())
    monkeypatch.setattr(auth, "get_request_principal", lambda _: {"tenant_id": "layla"})
    with tenant_scope("layla"):
        session = store.get_or_create("signed")
        store.put(session)
    def add(key, kind="swarm_bus", state="settled", age=1):
        hitl_gates.register_gate(hitl_gates.GateRow(gate_id=key, thread_id="other" if key == "other" else session.thread_id or "signed",
            mechanism=kind, tool="file_write", state=state, decision="approve" if key == "yes" else "deny", settled_at=time.time() - age))
    for args in [("yes",), ("no",), ("other",), ("late", "swarm_bus", "timeout"), ("graph", "graph"), ("old", "swarm_bus", "settled", 601)]:
        add(*args)
    url = "/api/chat/sessions/signed/status"
    status = client.get(url).json()
    assert status["thread_id"] == (session.thread_id or "signed") and not status["paused"] and not status["generating"]
    assert {v["gate_id"]: v["state"] for v in status["gate_views"]} == {"yes": "approved", "no": "denied", "late": "timeout"}
    add("live", "graph", "pending")
    for i in range(98):
        add(str(i))
    views = client.get(url).json()["gate_views"]
    assert len(views) == 101 and any(v["gate_id"] == "live" and v["interactive"] and v["state"] == "pending" for v in views)
