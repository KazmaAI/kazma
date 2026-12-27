"""Only the worker requests this YOLO window covers may move."""

from __future__ import annotations

import time
from unittest.mock import Mock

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
