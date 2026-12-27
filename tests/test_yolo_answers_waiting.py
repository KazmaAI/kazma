"""Only the worker requests this YOLO window covers may move."""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, Mock

import pytest


@pytest.mark.parametrize("entry", ["slash", "card", "blocked", "off", "status"])
def test_waiting(monkeypatch, entry, caplog):
    from kazma_core.safety import hitl_gates, outside_text_fetch, yolo
    from kazma_core.spaces import scope
    from kazma_core.swarm import shared_approvals as bus, single_operator
    from kazma_ui.routes_direct import misc
    from kazma_ui.sse_chat import _capacity as cap

    monkeypatch.setattr(scope, "spaces_enforced", lambda: False)
    monkeypatch.setattr(scope, "bound_asker", lambda: "sam")
    monkeypatch.setattr(single_operator, "swarm_refusal", lambda: None)
    monkeypatch.setattr(yolo, "yolo_allowed", lambda: entry != "blocked")
    rows = []
    monkeypatch.setattr(hitl_gates, "live_gates", lambda tid: rows)
    for name in ("once", "other", "always", "git", "broken", "expired", "tainted", "denied", "error", "race", "ok", "also"):
        tool = {"always": "request_path_access", "git": "exec"}.get(name, "write_file")
        args = {"broken": "{", "git": '{"command": "git push"}'}.get(name, "{}")
        monkeypatch.setattr(outside_text_fetch, "registry_memory_taint", Mock(return_value=name == "tainted"))
        bus.open_request(name, tool=tool, args=args, deadline=time.time() + (-1 if name == "expired" else 60),
                         asker="pat" if name == "once" else "sam")
        rows.append(hitl_gates.GateRow(gate_id=name, thread_id="else" if name == "other" else "here",
                                      mechanism="swarm_bus", tool=tool, args_json=args))
    assert bus.resolve("denied", False, actor="sam")
    resolve = bus.resolve

    def decide(gate, approved, **kwargs):
        if gate == "error":
            raise OSError("private card")
        if gate == "race":
            assert resolve(gate, False, actor="sam")
        return resolve(gate, approved, **kwargs)

    monkeypatch.setattr(bus, "resolve", decide)
    if entry == "card":
        misc._apply_scope_grants("here", True, "yolo", "sam", [], "write_file", "")
    else:
        reply = cap._yolo_confirmation("here", "web", "/yolo" + (" " + entry if entry in ("off", "status") else ""))
    enabled = entry in ("slash", "card")
    assert yolo.is_yolo_active("here") == enabled
    assert "private card" not in caplog.text
    if enabled:
        assert "OSError" in caplog.text
        assert misc.answer_yolo_workers("here") == []
    assert caplog.text.count("ran without asking:") == (2 if enabled else 0)
    for row in rows:
        result = bus.get(row.gate_id)
        if enabled and row.gate_id in ("ok", "also"):
            assert result["status"] == "approved"
            assert "YOLO" in result["actor"] and "sam" in result["actor"]
        else:
            denied = row.gate_id == "denied" or (enabled and row.gate_id == "race")
            assert result["status"] == ("denied" if denied else "pending")
    if entry == "slash":
        assert reply.endswith("2 waiting requests were approved.")


def test_spaces(monkeypatch, tmp_path):
    from kazma_core.safety import hitl_gates as gates, yolo
    from kazma_core.spaces import approvals, scope
    from kazma_core.swarm import shared_approvals as bus
    from kazma_ui import i18n
    from kazma_ui.sse_chat import _capacity as cap

    monkeypatch.setattr(gates, "_db_path_override", str(tmp_path / "gates.db"))
    monkeypatch.setattr(yolo, "yolo_allowed", lambda: True)
    monkeypatch.setattr(approvals, "standing_grant_refusal", lambda *_: None)
    monkeypatch.setattr(approvals, "approvers_now", lambda *_: None)
    monkeypatch.setattr(approvals, "answer_refusal", lambda *a, **kw: None)
    monkeypatch.setattr(approvals, "resume_refusal", lambda space, asker: None)
    monkeypatch.setattr(i18n, "current_language", lambda: "ar")
    with scope.as_if_enforced(), scope.bind_scope("team", "sam"):
        for name, space, person in (("mine", "team", "sam"), ("theirs", "team", "pat"),
                                    ("unknown", "team", ""), ("away", "away", "sam")):
            raw = '{"path":"note"}'
            gates.register_gate(gates.GateRow(gate_id=name, thread_id="same", tool="file_write",
                                              mechanism="swarm_bus", args_json=raw, tenant_id=space, asker=person))
            bus.open_request(name, tool="file_write", args=raw, deadline=time.time() + 60,
                             space=space, asker=person)
        reply = cap._yolo_confirmation("same", "web", "/yolo on")
        assert reply.endswith("تمت الموافقة على طلب واحد كان ينتظر.")
        assert bus.get("mine")["status"] == "approved"
        for name in ("theirs", "unknown", "away"):
            assert bus.get(name)["status"] == "pending"


def test_missing_column(monkeypatch, caplog):
    from kazma_ui import gate_view
    from kazma_ui.sse_chat import _capacity as cap

    monkeypatch.setattr(cap.active_turns, "is_turn_running", lambda _: False)
    monkeypatch.setattr(gate_view, "status_rows", Mock(side_effect=IndexError("private card")))
    assert cap.yolo_turn_open("here")
    assert "IndexError" in caplog.text and "private card" not in caplog.text


@pytest.mark.parametrize("case", ["swarm", "refused", "ended", "masked", "gate_asker", "disabled", "unreadable", "web"])
def test_worker_rule(monkeypatch, case):
    from kazma_core.safety import hitl, hitl_gates as gates, yolo
    from kazma_core.swarm import shared_approvals as bus, single_operator
    from kazma_ui.gate_view import worker_outcome
    from kazma_ui.hitl_gate_bridge import gate_row_to_pending_item
    from kazma_ui.sse_chat import _capacity as cap

    tool = "read_url" if case == "web" else "file_write"
    raw = '{"password": "fake"}' if case == "masked" else '{"url": "https://example.invalid"}'
    row = gates.GateRow("gate", case, tool, mechanism="swarm_bus", args_json=raw,
                        asker="someone" if case == "gate_asker" else "")
    from kazma_core.safety.outside_text_fetch import outside_text_scope, record_registry_result
    from kazma_core.security.approval_args import redacted_arguments_json
    row.args_json = redacted_arguments_json(tool, raw)
    with outside_text_scope("Read"):
        record_registry_result("read_url", {"content": "page"})
        bus.open_request("gate", tool=tool, args=raw, deadline=time.time() + 60)
    monkeypatch.setattr(yolo, "yolo_allowed", lambda: True)
    monkeypatch.setattr(single_operator, "swarm_refusal", lambda: case == "refused")
    monkeypatch.setattr(gates, "gate_registry_enabled", lambda: case != "disabled")
    monkeypatch.setattr(gates, "live_gates", Mock(return_value=[row], side_effect=OSError if case == "unreadable" else None))
    if case == "ended":
        monkeypatch.setattr(hitl, "standing_approval", lambda *_: None)
    item = gate_row_to_pending_item(row)
    if case == "web":  # the chat page's card says the same
        assert worker_outcome(row).payload()["worker_tip"] == item["worker_tip"]
    assert item["always_ask"] and not item["yolo_allowed"]
    answers = []
    assert "YOLO ON" in cap._yolo_confirmation(case, "web", "/yolo", answers)
    assert bus.get("gate")["status"] == ("approved" if case == "web" else "pending")
    if case == "web":
        assert "/yolo" in item["worker_tip"]
        assert answers == [{"gate_id": "gate", "tool": tool}]
    elif case not in ("ended", "unreadable"):
        assert not item.get("worker_tip")


@pytest.mark.asyncio
@pytest.mark.parametrize("chat, always", [("here", False), ("here", True), (None, False)])
async def test_a_card_that_must_ask_never_takes_a_later_yolo(monkeypatch, chat, always):
    from kazma_core.swarm import safety, shared_approvals as bus

    asked = []
    monkeypatch.setattr(bus, "wait_for_outcome", AsyncMock(side_effect=lambda gate: asked.append(bus.get(gate))))
    monkeypatch.setattr(safety, "_kept_in_its_space", lambda: True)
    monkeypatch.setattr("kazma_core.safety.hitl.get_current_thread_id", lambda: chat)
    assert not await safety.SafetyMiddleware().check("file_write", '{"path": "a"}', "task", always_ask=always)
    assert bool(asked[0]["yolo_arguments"]) == (chat is not None and not always)


def test_http_role(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from kazma_core.safety import hitl_gates as gates, yolo
    from kazma_core.swarm import shared_approvals as bus, single_operator
    from kazma_ui.auth import create_auth_middleware, create_tenant_middleware
    from kazma_ui.sse_chat._capacity import _yolo_confirmation
    from tests.test_session_role_always_enforced import SECRET, _as

    monkeypatch.setenv("KAZMA_SECRET", SECRET)
    monkeypatch.setattr(single_operator, "swarm_refusal", lambda: None)
    monkeypatch.setattr(yolo, "yolo_allowed", lambda: True)
    row = gates.GateRow("role", "here", "file_write", mechanism="swarm_bus")
    monkeypatch.setattr(gates, "live_gates", lambda _: [row])
    bus.open_request("role", tool=row.tool, args="{}", deadline=time.time() + 60)
    app = FastAPI()
    app.middleware("http")(create_auth_middleware())

    @app.post("/api/chat/stream")
    def toggle():
        return _yolo_confirmation("here", "web", "/yolo")

    app.middleware("http")(create_tenant_middleware())
    with TestClient(app) as client:
        for role in ("operator", "admin"):
            assert "YOLO ON" in _as(client, role, "post", "/api/chat/stream").text
            assert bus.get("role")["status"] == ("approved" if role == "admin" else "pending")
