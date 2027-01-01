"""A worker's card that a chat app's chat asked is answered on the web by Kazma's owner, whoever's chat it is, or the
person chosen to approve it: in the chat and on the Dashboard, on the Swarm page, and with no chat app to show it."""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from kazma_core.safety import bus_bridge, hitl, hitl_gates
from kazma_core.security.web_sessions import SESSION_COOKIE, create_session
from kazma_core.sessions.directory import ThreadOwnerUnavailable, record_thread_owner
from kazma_core.spaces.chat_links import PLATFORM_LABELS
from kazma_core.swarm import shared_approvals
from kazma_ui.i18n import t

from tests.test_approvals_reach_the_asker import _as, chat_paused, team  # noqa: F401
from tests.test_chat_app_card_answered_on_the_web import _FACTOR, _OWNER_OF, OWNER, SECRET, _with
from tests.test_outside_text_delegation import _worker

ADMIN = {"session": None, "headers": {"x-api-token": "a-token"}}
ARGS = json.dumps({"path": "notes.txt", "content": "hello"})
#: The page's route that answers, and how the card waits: shown by a chat app, or in its gate record alone.
ROADS = (("chat", "swarm_bus"), ("swarm", "swarm_bus"), ("chat", "bus_bridge"))
on_each_road = pytest.mark.parametrize(("road", "mechanism"), ROADS)


def _card(thread: str, mechanism: str = "swarm_bus", **whose: Any) -> str:
    """A worker's open question on *thread*, as the swarm registers one."""
    gate = f"swarm-gate-{uuid4().hex}"
    hitl_gates.register_gate(hitl_gates.GateRow(
        gate_id=gate, thread_id=thread, tool="file_write", mechanism=mechanism, args_json=ARGS,
        tenant_id=whose.get("space", ""), asker=whose.get("asker", "")), ttl_seconds=60)
    if mechanism == "swarm_bus":
        shared_approvals.open_request(gate, tool="file_write", args=ARGS, deadline=time.time() + 60, **whose)
    return gate


def _fate(gate: str) -> str:
    """What was decided, or "pending"."""
    asked, row = shared_approvals.get(gate), hitl_gates.gate_for(gate)
    return {"approved": "approve", "denied": "deny"}.get(asked["status"], "pending") if asked else row.decision or row.state


def _ask(client: Any, road: str, thread: str, gate: str, action: str, headers: dict[str, str]) -> Any:
    if road == "chat":
        return client.post(f"/api/approve/{thread}", headers=headers,
                           json={"action": action, "interrupt_id": gate, "scope": "once"})
    return client.post(f"/api/swarm/approvals/{gate}/decide", headers=headers, json={"decision": action})


@pytest.fixture
def web(monkeypatch, tmp_path):
    """The two roads behind the real sign-in; the owner's Telegram account is 4242."""
    from kazma_ui import auth
    from kazma_ui.routes_direct import misc
    from kazma_ui.swarm_panel import create_swarm_router

    for name, value in (("SECRET", SECRET), ("GATEWAY_ADMINS", "telegram:4242"), ("RATE_LIMIT_ENABLED", "0")):
        monkeypatch.setenv(f"KAZMA_{name}", value)
    monkeypatch.setattr(hitl_gates, "_db_path_override", str(tmp_path / "gates.db"))
    token = {"id": "t1", "role": "admin"}
    monkeypatch.setattr(auth, "_api_token_entry", lambda given: token if given == "a-token" else None)
    builder = SimpleNamespace(app=FastAPI(), _hitl_state={"graph": None, "checkpointer": None}, _graph_holder={},
                              session_store=None)
    builder.app.middleware("http")(auth.create_auth_middleware())
    misc.register_misc_routes(builder)
    builder.app.include_router(create_swarm_router(None))
    client = TestClient(builder.app, raise_server_exceptions=False)

    def answer(road: str, thread: str, gate: str, action: str = "approve", *, session: Any = OWNER,
               headers: Any = None) -> Any:
        cookie = {"cookie": f"{SESSION_COOKIE}={create_session(**session)}"} if session else {}
        return _ask(client, road, thread, gate, action, {**cookie, **(headers or {})})

    return answer


def _telegram_chat(owner: str = "telegram:4242") -> str:
    thread = f"gw-telegram-{uuid4().hex}"
    record_thread_owner(thread, owner)
    return thread


#: Who asks, how, and what the install knows then: none is surely the owner.
SHUT: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {
    "an operator": ({"session": {**OWNER, "role": "operator", "user_id": "u-dana"}}, {}),
    "another admin": ({"session": {**OWNER, "user_id": "u-dana"}}, {}),
    "this computer with no sign-in": ({"session": {"role": "admin", "actor": "auto-cookie"}}, {}),
    "the secret alone": ({"session": None, "headers": {"x-kazma-secret": SECRET}}, {}),
    "an admin's API token": (ADMIN, {}),
    "no second factor where it is on": ({}, {_FACTOR: lambda _account: True}),
}
#: Whose chat it is, and whom the install knows as its owner there: the signed-in owner answers in each.
KNOWN: dict[str, dict[str, Any]] = {
    "their own chat": {},
    "another person's chat": {_OWNER_OF: lambda *_a, **_k: "telegram:777"},
    "no account known as the owner's": {"kazma_core.spaces.chat_links.known_owner_ids": lambda *_a, **_k: []},
    "two accounts known as the owner's": _with("guard.telegram.chat_id", "777"),
}


def _others_refused(monkeypatch: Any, web: Any, road: str, thread: str, gate: str, app: str) -> None:
    for who, (how, known) in SHUT.items():
        with monkeypatch.context() as install:
            for name, value in known.items():
                install.setattr(name, value)
            for action in ("approve", "deny"):
                got = web(road, thread, gate, action, **how)
                assert got.status_code == 403, (who, got.text)
                if (who, road) != ("an operator", "swarm"):  # the page's own role check refuses them first
                    assert got.json()["error"] == t("chat.answer_in_chat_app", "en", app=PLATFORM_LABELS[app]), who
    assert _fate(gate) == "pending"


@on_each_road
@pytest.mark.parametrize("known", KNOWN.values(), ids=KNOWN)
def test_only_the_owner_answers_a_workers_card_of_a_telegram_chat(monkeypatch, web, road, mechanism, known) -> None:
    thread = _telegram_chat()
    _others_refused(monkeypatch, web, road, thread, _card(thread, mechanism), "telegram")
    for name, value in known.items():
        monkeypatch.setattr(name, value)
    for action in ("approve", "deny"):
        gate = _card(thread, mechanism)
        assert web(road, thread, gate, action).status_code == 200
        assert _fate(gate) == action


@on_each_road
@pytest.mark.parametrize("thread", ["swarm", "task-7", "a-web-chat", "mcp:77-ab"])
def test_a_workers_card_of_no_chat_app_is_answered_by_any_admin(web, road, mechanism, thread) -> None:
    gate = _card(thread, mechanism)
    assert web(road, thread, gate, **ADMIN).status_code == 200
    assert _fate(gate) == "approve"


@on_each_road
def test_a_card_whose_chat_cannot_be_read_waits(monkeypatch, web, road, mechanism) -> None:
    thread = _telegram_chat()
    gate = _card(thread, mechanism)
    with monkeypatch.context() as install:
        install.setattr(_OWNER_OF, Mock(side_effect=ThreadOwnerUnavailable("no store")))
        got = web(road, thread, gate)
    assert (got.status_code, got.json()["error"]) == (503, t("chat.card_read_retry", "en"))
    assert _fate(gate) == "pending"


@pytest.mark.parametrize("bound", ["the chat", "", "cron-7"], ids=["a turn's worker", "typed", "scheduled"])
@pytest.mark.parametrize(("app", "channel"), [("whatsapp", ""), ("discord", ""), ("slack", ""), ("telegram", "4242")])
def test_a_workers_call_waits_for_the_owner_whatever_asked(monkeypatch, web, tmp_path, app, channel, bound) -> None:
    """Whole, from ``/swarm dispatch`` to the worker's call. *channel*: where that app shows worker cards, if it does.
    A task that isn't bound to its chat gets none of the chat's YOLO."""
    from kazma_core.safety.unasked import BY_YOLO
    from kazma_core.swarm import SwarmConfig, SwarmEngine, bus, single_operator, worker_dispatch
    from kazma_core.swarm.safety import SafetyMiddleware
    from kazma_core.swarm.task_store import TaskStore
    from kazma_gateway import chat_adapters
    from kazma_gateway.agent_handler import swarm_dispatch

    for name in ("SHARED_BREAKERS", "TEMPORAL"):
        monkeypatch.setenv(f"KAZMA_{name}", "0")
    for place, name in ((swarm_dispatch, "_send_swarm_reply"), (swarm_dispatch, "_maybe_send_to_output_target"),
                        (worker_dispatch, "_index_worker_l4_memory")):
        monkeypatch.setattr(place, name, AsyncMock())
    monkeypatch.setattr(single_operator, "swarm_refusal", lambda: None)
    monkeypatch.setattr(bus_bridge, "_POLL_INTERVAL_SECONDS", 0.02)
    bus_bridge.record_watcher("ui")
    sender = chat_adapters._build_swarm_sender(
        chat_adapters._PlatformSettings(app, True, token="fake", swarm_target=channel))

    async def shown(*, task_id: str, **_: Any) -> None:
        await shared_approvals.wait_for_outcome(task_id)

    wired = SimpleNamespace(adapter=sender or bus.NullBusAdapter(), request_approval=shown)
    monkeypatch.setattr(bus, "get_message_bus", lambda: wired)
    allowed = []

    async def call(_task: str, _context: Any) -> None:
        allowed.append(await SafetyMiddleware().check("file_write", ARGS))

    engine = SwarmEngine(SwarmConfig(enabled=True, workers=[]), task_store=TaskStore(str(tmp_path / "tasks.db")))
    engine._workers["w"] = _worker("w", call)
    thread = f"gw-{app}-{uuid4().hex}"
    record_thread_owner(thread, f"{app}:4242")
    monkeypatch.setattr(hitl, "standing_approval", lambda tid, _tool: BY_YOLO if tid == thread and not bound else None)
    message = SimpleNamespace(platform=app, context_metadata={"chat_id": "4242"})

    async def asked_and_answered() -> None:
        token = hitl.set_current_thread_id(thread if bound == "the chat" else bound or None)
        task = asyncio.create_task(swarm_dispatch._dispatch_swarm_from_chat(
            message, None, None, thread, engine, ["w"], "write", "dispatch"))
        hitl.reset_current_thread_id(token)
        async with asyncio.timeout(20):
            while not (rows := hitl_gates.pending_gates()):
                await asyncio.sleep(0.02)
        row = rows[0]
        assert row.mechanism == ("swarm_bus" if channel else "bus_bridge")
        for road in ("chat", "swarm") if channel else ("chat",):
            await asyncio.to_thread(_others_refused, monkeypatch, web, road, row.thread_id, row.gate_id, app)
        assert not allowed
        assert (await asyncio.to_thread(web, "chat", row.thread_id, row.gate_id)).status_code == 200
        await task

    asyncio.run(asked_and_answered())
    assert allowed == [True]


def test_a_card_with_no_record_still_says_whose_chat_asked(monkeypatch, web) -> None:
    """With the gate record off, the Swarm page has the open request alone."""
    from kazma_core.swarm import single_operator
    from kazma_core.swarm.safety import SafetyMiddleware

    monkeypatch.setenv("KAZMA_GATE_REGISTRY", "0")
    monkeypatch.setattr(single_operator, "swarm_refusal", lambda: None)
    thread, seen = _telegram_chat(), []

    async def post(*, task_id: str, **_: Any) -> None:
        for how in (ADMIN, {}):
            seen.append((await asyncio.to_thread(web, "swarm", thread, task_id, "deny", **how)).status_code)

    bus = SimpleNamespace(adapter=object(), request_approval=post)
    asyncio.run(SafetyMiddleware()._ask_the_bus(bus, "file_write", ARGS, thread, "task", "worker", 30))
    assert seen == [403, 200]


@pytest.mark.parametrize("mechanism", ["swarm_bus", "bus_bridge"])
def test_with_spaces_each_answers_what_is_theirs(team, mechanism) -> None:  # noqa: F811
    """A member's is sent to no chat app: it waits in its space, for them alone. The owner's is theirs, signed in."""
    from kazma_core.spaces.scope import OWNER_ACCOUNT_ID, OWNER_SPACE_ID

    with chat_paused(team) as chat:
        record_thread_owner(chat.thread, "telegram:777")
        team.principals.update(owner={**OWNER, "source": "session"},
                               page={**OWNER, "source": "session", "actor": "auto-cookie"})
        gate = _card(chat.thread, mechanism, space=team.space, asker=team.accounts["reem"])
        owners = _card(chat.thread, mechanism, space=team.space, asker=OWNER_ACCOUNT_ID)
        elsewhere = _card(chat.thread, mechanism, space=OWNER_SPACE_ID, asker=OWNER_ACCOUNT_ID)
        for who, asked, status in (("omar", gate, 403), ("reem", gate, 200), ("page", owners, 403),
                                   ("owner", owners, 200), ("reem", elsewhere, 404 if mechanism == "swarm_bus" else 403)):
            got = _ask(chat.client, "chat", chat.thread, asked, "approve", _as(team, who))
            assert got.status_code == status, (who, got.text)
