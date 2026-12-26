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
from kazma_ui import active_turns, auth, gate_view
from kazma_ui.hitl_answerers import bell_items
from kazma_ui.routes_direct import misc

from tests.test_approvals_reach_the_asker import team  # noqa: F401
from tests.test_chat_session_routes_off_loop import client_and_store  # noqa: F401
from tests.test_swarm_bus_approvals import _Card, _id_of, _middleware, _until

@pytest.fixture
def web(monkeypatch, tmp_path):
    monkeypatch.setattr(hitl_gates, "_db_path_override", str(tmp_path / "gates.db"))
    monkeypatch.setattr(hitl_gates, "_schema_ready", False)
    monkeypatch.setattr(auth, "aget_kazma_secret", AsyncMock(return_value=""))
    monkeypatch.setattr(auth, "admin_decision", lambda request: "ok")
    monkeypatch.setattr(auth, "get_request_principal", lambda request: {"username": "layla"})
    monkeypatch.setattr(single_operator, "swarm_refusal", lambda: None)
    monkeypatch.setattr("kazma_ui.thread_ownership.owned_threads_async", AsyncMock(return_value=[]))
    app = FastAPI()
    misc.register_misc_routes(SimpleNamespace(
        app=app, templates=None, agent=None, gateway=None, chat_adapters=None, _init_errors=[],
        session_store=None, _graph_holder={}, _hitl_state={"graph": object(), "checkpointer": object()}))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost")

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
    gate = "worker-1"
    with scope.bind_scope(team.space, team.accounts["reem"]):
        await asyncio.to_thread(hitl_gates.register_gate, hitl_gates.GateRow(
            gate_id=gate, thread_id="job", tenant_id=team.space, tool="file_write", mechanism="swarm_bus"))
        await asyncio.to_thread(shared_approvals.open_request, gate, tool="file_write", args="{}",
                                space=team.space, asker=team.accounts["reem"], deadline=time.time() + 60)
    url = "/api/approve/job"
    body = {"gate_id": gate, "action": "approve"}
    async with web:
        with scope.bind_scope(team.space, team.accounts["omar"]):
            assert (await web.post(url, json=body)).status_code == 403
            assert not (await web.get("/api/pending-approvals")).json()["pending"]
            assert not await asyncio.to_thread(bell_items, request=object())
        with scope.bind_scope(team.space, team.accounts["reem"]):
            if case == "role":
                monkeypatch.setattr(auth, "admin_decision", lambda request: "forbidden")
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
                assert [i["id"] for i in await asyncio.to_thread(bell_items, request=object())] == ["approval-other"]
                return
            for lang in ("en", "ar"):
                bell = await asyncio.to_thread(bell_items, lang, request=object())
                assert alert_link(bell[0]) == "/swarm?approval=" + gate
            listed = (await web.get("/api/pending-approvals")).json()["pending"]
            assert [item["gate_id"] for item in listed] == [gate]
            assert listed[0]["always_ask"] and not listed[0]["yolo_allowed"]
            with monkeypatch.context() as patch:
                patch.setattr(auth, "admin_decision", lambda request: "forbidden")
                assert (await web.post(url, json=body)).status_code == 403
            assert (await web.post(url, json=body)).status_code == 200
            assert not (await web.get("/api/pending-approvals")).json()["pending"]
            _, rows = await asyncio.to_thread(gate_view.status_rows, "job")
            assert gate_view.resolve_gate_views([], rows, authoritative=True)[0]["state"] == "approved"
            await asyncio.to_thread(shared_approvals.close, gate)

@pytest.mark.parametrize("args", ['{"path":"one.txt"}', '{"path":'])
def test_worker_view(args):
    from kazma_ui.hitl_gate_bridge import gate_row_to_pending_item
    row = hitl_gates.GateRow(gate_id="a", thread_id="job", tool="file_write", mechanism="swarm_bus", args_json=args)
    card = gate_view.resolve_gate_views([], [row], authoritative=True)[0]["payload"]
    item = gate_row_to_pending_item(row)
    assert card["args"] == item["arguments"] == row.args()
    assert card["always_ask"] and item["always_ask"] and not card["yolo_allowed"] and not item["yolo_allowed"]
    assert card["card_notes"] == ([{"code": "text_missing"}] if row.args_cut else [])

async def test_shared_answer_in_status(web, monkeypatch):
    await asyncio.to_thread(hitl_gates.register_gate, hitl_gates.GateRow(
        gate_id="a", thread_id="job", tool="file_write", mechanism="swarm_bus"))
    monkeypatch.setattr(shared_approvals, "get", lambda _: {"status": "denied"})
    rows, auth = await gate_view.live_snapshot_async("job")
    assert gate_view.resolve_gate_views([], rows, authoritative=auth)[0]["state"] == "denied"

def test_status_worker_outcomes(web, client_and_store):
    client, store = client_and_store
    thread = store.get("s-off-loop").thread_id or "s-off-loop"
    for key in ("yes", "no", "late", "other", "old", "foreign"):
        hitl_gates.register_gate(hitl_gates.GateRow(
            gate_id=key, thread_id="other" if key == "other" else thread, mechanism="swarm_bus",
            tenant_id="elsewhere" if key == "foreign" else "", tool="file_write",
            state="timeout" if key == "late" else "settled", decision="approve" if key == "yes" else "deny",
            settled_at=time.time() - (601 if key == "old" else 1)))
    status = client.get("/api/chat/sessions/s-off-loop/status").json()
    assert not status["paused"] and not status["generating"]
    assert {v["gate_id"]: v["state"] for v in status["gate_views"]} == {"yes": "approved", "no": "denied", "late": "timeout"}
