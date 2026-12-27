"""A decision and its deadline belong to one complete approval card."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from types import SimpleNamespace

import pytest

from kazma_ui import i18n
from tests.test_approvals_reach_the_asker import _as, chat_paused, team  # noqa: F401

pytestmark = pytest.mark.real_features


def _answer(world, group, gate, action="approve"):
    return world.client.post(f"/api/approve/{world.thread}", headers=_as(group, "reem"),
                             json={"action": action, "interrupt_id": gate})


@pytest.mark.parametrize("lang", ["en", "ar"])
@pytest.mark.parametrize("locked", [False, True])
def test_named_card_must_be_read(team, monkeypatch, locked, lang):
    monkeypatch.setattr(i18n, "current_language", lambda: lang)
    with chat_paused(team) as world:
        if locked:
            read = world.gates.gate_for_async
            calls = 0

            async def unavailable(_gate):
                nonlocal calls
                calls += 1
                if calls != 2:
                    return await read(_gate)
                raise sqlite3.OperationalError("database is locked")

            monkeypatch.setattr(world.gates, "gate_for_async", unavailable)
        response = _answer(world, team, world.gate if locked else "lost")
        assert response.status_code == (503 if locked else 409)
        key = "chat.card_read_retry" if locked else "chat.card_gone"
        assert response.json()["error"] == i18n.t(key, lang)
        assert not world.resumed and world.gates.gate_for(world.gate).state == "pending"


@pytest.mark.parametrize("known_by", ["no row", "its calls"])
def test_the_waiting_card_without_its_own_row_is_answered(team, known_by):
    from kazma_ui.hitl_gate_bridge import _alias_for

    with chat_paused(team) as world:
        name = world.gate if known_by == "no row" else _alias_for(world.thread, world.card)
        conn = world.gates._connect()
        try:
            with conn:
                if known_by == "no row":
                    conn.execute("DELETE FROM hitl_gates WHERE gate_id = ?", (world.gate,))
                else:
                    conn.execute("UPDATE hitl_gates SET gate_id = ?, alias_id = '' WHERE gate_id = ?",
                                 (name, world.gate))
        finally:
            conn.close()
        assert _answer(world, team, name).status_code == 200
        assert world.resumed and world.gates.gate_for(name).decision == "approve"


def _replace_payload(world, payload):
    conn = world.gates._connect()
    try:
        with conn:
            conn.execute("UPDATE hitl_gates SET payload_json = ? WHERE gate_id = ?",
                         (json.dumps(payload), world.gate))
    finally:
        conn.close()


@pytest.mark.parametrize("source", ["registry", "live"])
def test_missing_text_allows_only_denial(team, source):
    with chat_paused(team) as world:
        notes = [{"code": "text_missing"}]
        if source == "registry":
            _replace_payload(world, {**world.card, "card_notes": notes})
        else:
            world.card["card_notes"] = notes
        response = _answer(world, team, world.gate)
        assert response.status_code == 409
        assert response.json()["reason"] == "text_missing"
        assert not world.resumed and world.gates.gate_for(world.gate).state == "pending"
        assert _answer(world, team, world.gate, "deny").status_code == 200


@pytest.mark.parametrize("mechanism", ["swarm_bus", "bus_bridge"])
def test_incomplete_worker_and_bridge_cards(team, monkeypatch, mechanism):
    from unittest.mock import AsyncMock

    from kazma_core.swarm import shared_approvals
    from kazma_ui.routes_direct import misc

    monkeypatch.setattr(misc, "_worker_access", AsyncMock(return_value=None))
    with chat_paused(team) as world:
        gate = world.gate + "-other"
        world.gates.register_gate(world.gates.GateRow(
            gate_id=gate, thread_id=world.thread, tenant_id=team.space, asker=team.accounts["reem"],
            tool="other", mechanism=mechanism, payload_json='{"card_notes":[{"code":"text_missing"}]}'))
        worker = mechanism == "swarm_bus"
        if worker:
            shared_approvals.open_request(gate, tool="other", args="{}", space=team.space,
                                          asker=team.accounts["reem"], deadline=time.time() + 60)
        try:
            response = _answer(world, team, gate)
            assert response.status_code == 409 and response.json()["reason"] == "text_missing"
            assert world.gates.gate_for(gate).state == "pending"
            if worker:
                assert shared_approvals.get(gate)["status"] == "pending"
            assert _answer(world, team, gate, "deny").status_code == 200
            assert world.gates.gate_for(world.gate).state == "pending" and not world.resumed
        finally:
            if worker:
                shared_approvals.close(gate)


def test_chat_button_cannot_record_an_incomplete_card(team):
    from kazma_core.spaces.scope import bind_scope
    from kazma_gateway.agent_handler.hitl import _not_recorded
    from kazma_ui.hitl_decision import record_gate_decision

    with chat_paused(team) as world, bind_scope(team.space, team.accounts["reem"]):
        _replace_payload(world, {**world.card, "card_notes": [{"code": "text_missing"}]})
        for lang in ("en", "ar"):
            message, gate = asyncio.run(_not_recorded(record_gate_decision(
                world.thread, decision="approved", actor="telegram:42", payload=world.card,
                interrupt_id=world.gate, require_durable=True), lang))
            assert message and not gate
            assert world.gates.gate_for(world.gate).state == "pending"
        message, gate = asyncio.run(_not_recorded(record_gate_decision(
            world.thread, decision="denied", actor="telegram:42", payload=world.card,
            interrupt_id=world.gate, require_durable=True), "en"))
        assert message is None and gate == world.gate


def test_registry_refuses_incomplete_claim(team):
    with chat_paused(team) as world:
        _replace_payload(world, {"card_notes": [{"code": "text_missing"}]})
        with pytest.raises(world.gates.TransitionConflict):
            world.gates.claim_gate(world.gate, "approve", "button")
        assert world.gates.claim_gate(world.gate, "deny", "button").decision == "deny"


def test_nonfinite_arguments_leave_both_cards_visible(team):
    with chat_paused(team) as world:
        row = world.gates.gate_for(world.gate)
        args = {"x": float("nan"), "y": float("inf"), "z": -float("inf")}
        world.gates.register_gate(world.gates.GateRow(
            gate_id="other", thread_id=world.thread, tenant_id=row.tenant_id, asker=row.asker,
            tool="other", args_json=json.dumps(args), payload_json=json.dumps({"asker": row.asker})))
        response = world.client.get("/api/pending-approvals", headers=_as(team, "reem"))
        assert response.status_code == 200
        cards = {item["gate_id"]: item for item in response.json()["pending"]}
        assert set(cards) == {world.gate, "other"}
        json.dumps(cards, allow_nan=False)
        assert cards["other"]["arguments"] == {"x": "NaN", "y": "Infinity", "z": "-Infinity"}


def test_new_card_gets_its_own_window(team, monkeypatch):
    from kazma_core.safety import hitl
    from kazma_ui import hitl_timeout as wd

    with chat_paused(team) as world:
        monkeypatch.setattr(wd, "_first_seen", {})
        monkeypatch.setattr(wd, "_SCAN_INTERVAL_SECONDS", 0)
        monkeypatch.setattr(hitl, "get_hitl_config", lambda: {"enabled": True, "approval_timeout_seconds": 6})
        clock = SimpleNamespace(now=0)
        monkeypatch.setattr(wd, "time", SimpleNamespace(monotonic=lambda: clock.now))
        expired = []

        async def window(tid, item, age_s):
            expired.append((item["interrupt_id"], age_s))
            return "parked"

        monkeypatch.setattr(wd, "_handle_task_approval_window", window)

        def tick(now):
            clock.now = now
            stops = iter([False, False, True])
            monkeypatch.setattr(wd, "is_shutting_down", lambda: next(stops, True))
            asyncio.run(wd._watchdog_loop(lambda: world.hitl_state["graph"], object))

        tick(0)
        assert wd._first_seen
        world.gates.settle_gate(world.gate, "deny")
        world.gates.register_gate(world.gates.GateRow(
            gate_id="next", tool="other", thread_id=world.thread, tenant_id=team.space, asker=team.accounts["reem"]))
        tick(5)
        tick(7)
        assert not expired
        tick(11)
        assert expired == [("next", 6)]
        world.gates.settle_gate("next", "deny")
        tick(12)
        assert not wd._first_seen
