"""A decision and its deadline belong to one complete approval card."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kazma_core.spaces.scope import bind_scope
from kazma_ui import i18n
from tests.test_approvals_reach_the_asker import _as, chat_paused, team  # noqa: F401

pytestmark = pytest.mark.real_features


def _answer(world, group, gate, action="approve"):
    return world.client.post(f"/api/approve/{world.thread}", headers=_as(group, "reem"),
                             json={"action": action, "interrupt_id": gate})


def _sql(world, statement, *values):
    conn = world.gates._connect()
    try:
        with conn:
            conn.execute(f"{statement} WHERE gate_id = ?", (*values, world.gate))
    finally:
        conn.close()


@pytest.mark.parametrize("lang", ["en", "ar"])
@pytest.mark.parametrize("locked", [False, True])
def test_named_card_must_be_read(team, monkeypatch, locked, lang):
    monkeypatch.setattr(i18n, "current_language", lambda: lang)
    with chat_paused(team) as world:
        if locked:
            read, fails = world.gates.gate_for_async, iter([False, True])

            async def unavailable(gate):
                if next(fails, False):
                    raise sqlite3.OperationalError("database is locked")
                return await read(gate)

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
        if known_by == "no row":
            _sql(world, "DELETE FROM hitl_gates")
        else:
            _sql(world, "UPDATE hitl_gates SET gate_id = ?, alias_id = ''", name)
        assert _answer(world, team, name).status_code == 200
        assert world.resumed and world.gates.gate_for(name).decision == "approve"


def _cut(world):
    _sql(world, "UPDATE hitl_gates SET payload_json = ?",
         json.dumps({**world.card, "card_notes": [{"code": "text_missing"}]}))


@pytest.mark.parametrize("source", ["registry", "live"])
def test_missing_text_allows_only_denial(team, source):
    with chat_paused(team) as world:
        if source == "registry":
            _cut(world)
        else:
            world.card["card_notes"] = [{"code": "text_missing"}]
        response = _answer(world, team, world.gate)
        assert response.status_code == 409
        assert response.json()["reason"] == "text_missing"
        assert not world.resumed and world.gates.gate_for(world.gate).state == "pending"
        assert _answer(world, team, world.gate, "deny").status_code == 200


@pytest.mark.parametrize("mechanism", ["swarm_bus", "bus_bridge"])
def test_incomplete_worker_and_bridge_cards(team, monkeypatch, mechanism):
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
        response = _answer(world, team, gate)
        assert response.status_code == 409 and response.json()["reason"] == "text_missing"
        assert world.gates.gate_for(gate).state == "pending"
        assert not worker or shared_approvals.get(gate)["status"] == "pending"
        assert _answer(world, team, gate, "deny").status_code == 200
        assert world.gates.gate_for(world.gate).state == "pending" and not world.resumed


def test_chat_button_cannot_record_an_incomplete_card(team):
    from kazma_gateway.agent_handler.hitl import _not_recorded
    from kazma_ui.hitl_decision import record_gate_decision

    with chat_paused(team) as world, bind_scope(team.space, team.accounts["reem"]):
        _cut(world)
        for lang, decision in (("en", "approved"), ("ar", "approved"), ("en", "denied")):
            assert world.gates.gate_for(world.gate).state == "pending"
            message, gate = asyncio.run(_not_recorded(record_gate_decision(
                world.thread, decision=decision, actor="telegram:42", payload=world.card,
                interrupt_id=world.gate, require_durable=True), lang))
            assert (message is None, gate == world.gate) == ((decision == "denied"),) * 2


def test_registry_refuses_incomplete_claim_but_records_what_ran(team):
    from kazma_core.swarm.safety import SafetyMiddleware

    with chat_paused(team) as world:
        _cut(world)
        with pytest.raises(world.gates.TransitionConflict):
            world.gates.claim_gate(world.gate, "approve", "button")
        SafetyMiddleware._record_gate(world.gate, {"status": "approved", "actor": "telegram:42"})
        row = world.gates.gate_for(world.gate)
        assert (row.decision, row.actor) == ("approve", "telegram:42")


def test_a_long_card_shown_whole_is_approved(team):
    text = json.dumps({"content": "x" * 200_000})
    with chat_paused(team) as world:
        card = {**world.card, "batch": [{"name": "file_write", "arguments": text}] * 4}
        world.gates.register_gate(world.gates.GateRow(
            gate_id="long", thread_id=world.thread, tool="file_write", args_json=text, payload_json=json.dumps(card)))
        assert not world.gates.gate_for("long").text_missing()


def test_an_answer_by_another_id_marks_the_card_the_chat_holds(team, monkeypatch):
    from kazma_ui import hitl_status
    from kazma_ui.hitl_gate_bridge import _alias_for

    with chat_paused(team) as world:
        monkeypatch.setattr(hitl_status, "persisted_hitl_for_thread",
                            lambda _: {"state": "pending", "interrupt_id": world.gate})
        name = _alias_for(world.thread, world.card)
        _sql(world, "UPDATE hitl_gates SET gate_id = ?, alias_id = ''", name)
        assert _answer(world, team, name).json()["interrupt_id"] == world.gate


def test_the_time_limit_denies_only_the_card_that_waited(team, monkeypatch):
    from kazma_ui import hitl_timeout as wd

    with chat_paused(team) as world:
        world.gates.register_gate(world.gates.GateRow(gate_id="old", thread_id=world.thread, tool="other"))
        asyncio.run(wd._auto_deny(world.hitl_state["graph"], world.thread, 6, "old"))
        assert world.gates.gate_for(world.gate).state == "pending" and not world.resumed
        assert world.gates.gate_for("old").state == "settled"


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
        window = AsyncMock(return_value="parked")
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
        window.assert_not_awaited()
        tick(11)
        assert [(call.args[1]["interrupt_id"], call.kwargs["age_s"]) for call in window.await_args_list] == [("next", 6)]
        world.gates.settle_gate("next", "deny")
        tick(12)
        assert not wd._first_seen
