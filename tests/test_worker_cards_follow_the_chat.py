"""A worker's card that a chat app's chat asked is answered on the web by the people who answer that chat's own card, on
both roads: the chat and Dashboard's, and the Swarm page's."""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from kazma_core.safety import hitl_gates
from kazma_core.security.web_sessions import SESSION_COOKIE, create_session
from kazma_core.sessions.directory import ThreadOwnerUnavailable, record_thread_owner
from kazma_core.swarm import shared_approvals
from kazma_ui.i18n import t

from tests.test_approvals_reach_the_asker import _as, chat_paused, team  # noqa: F401
from tests.test_chat_app_card_answered_on_the_web import _FACTOR, _OWNER_OF, OWNER, SECRET, _with

ADMIN = {"session": None, "headers": {"x-api-token": "a-token"}}
ROADS = ("chat", "swarm")


def _card(thread: str, **whose: Any) -> str:
    """A worker's open question on *thread*, as the swarm registers one."""
    gate, args = f"swarm-gate-{uuid4().hex}", json.dumps({"path": "notes.txt", "content": "hello"})
    hitl_gates.register_gate(hitl_gates.GateRow(
        gate_id=gate, thread_id=thread, tool="file_write", mechanism="swarm_bus", args_json=args,
        tenant_id=whose.get("space", "")), ttl_seconds=60)
    shared_approvals.open_request(gate, tool="file_write", args=args, deadline=time.time() + 60, **whose)
    return gate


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

    for name, value in (("SECRET", SECRET), ("GATEWAY_ADMINS", "telegram:4242")):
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


#: Who asks, how, and what the install knows then: none is surely the owner answering a card of their own chat.
SHUT: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {
    "an operator": ({"session": {**OWNER, "role": "operator", "user_id": "u-dana"}}, {}),
    "another admin": ({"session": {**OWNER, "user_id": "u-dana"}}, {}),
    "this computer with no sign-in": ({"session": {"role": "admin", "actor": "auto-cookie"}}, {}),
    "the secret alone": ({"session": None, "headers": {"x-kazma-secret": SECRET}}, {}),
    "an admin's API token": (ADMIN, {}),
    "another person's chat": ({}, {_OWNER_OF: lambda *_a, **_k: "telegram:777"}),
    "two accounts known as the owner's": ({}, _with("guard.telegram.chat_id", "777")),
    "no second factor where it is on": ({}, {_FACTOR: lambda _account: True}),
}


@pytest.mark.parametrize("road", ROADS)
def test_only_the_owner_answers_a_workers_card_of_their_telegram_chat(monkeypatch, web, road) -> None:
    thread = _telegram_chat()
    gate = _card(thread)
    for who, (how, known) in SHUT.items():
        with monkeypatch.context() as install:
            for name, value in known.items():
                install.setattr(name, value)
            for action in ("approve", "deny"):
                got = web(road, thread, gate, action, **how)
                assert got.status_code == 403, (who, got.text)
                if (who, road) != ("an operator", "swarm"):  # the page's own role check refuses them first
                    assert got.json()["error"] == t("chat.answer_in_chat_app", "en", app="Telegram"), who
    assert shared_approvals.get(gate)["status"] == "pending"
    for action, outcome in (("approve", "approved"), ("deny", "denied")):
        gate = _card(thread)
        assert web(road, thread, gate, action).status_code == 200
        assert shared_approvals.describe(gate)["status"] == outcome


@pytest.mark.parametrize("road", ROADS)
@pytest.mark.parametrize("thread", ["swarm", "task-7", "a-web-chat"])
def test_a_workers_card_of_no_chat_app_is_answered_by_any_admin(web, road, thread) -> None:
    gate = _card(thread)
    assert web(road, thread, gate, **ADMIN).status_code == 200
    assert shared_approvals.describe(gate)["status"] == "approved"


@pytest.mark.parametrize("road", ROADS)
def test_a_card_whose_chat_cannot_be_read_waits(monkeypatch, web, road) -> None:
    thread = _telegram_chat()
    gate = _card(thread)
    with monkeypatch.context() as install:
        install.setattr(_OWNER_OF, Mock(side_effect=ThreadOwnerUnavailable("no store")))
        got = web(road, thread, gate)
    assert (got.status_code, got.json()["error"]) == (503, t("chat.card_read_retry", "en"))
    assert shared_approvals.get(gate)["status"] == "pending"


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
    args = json.dumps({"path": "notes.txt", "content": "hello"})
    asyncio.run(SafetyMiddleware()._ask_the_bus(bus, "file_write", args, thread, "task", "worker", 30))
    assert seen == [403, 200]


def test_with_spaces_each_answers_what_is_theirs(team) -> None:  # noqa: F811
    """A member's is sent to no chat app: it waits in its space, for them alone. The owner's is another space's."""
    from kazma_core.spaces.scope import OWNER_ACCOUNT_ID, OWNER_SPACE_ID

    with chat_paused(team) as chat:
        record_thread_owner(chat.thread, "telegram:777")
        gate = _card(chat.thread, space=team.space, asker=team.accounts["reem"])
        owners = _card(chat.thread, space=OWNER_SPACE_ID, asker=OWNER_ACCOUNT_ID)
        for who, asked, status in (("omar", gate, 403), ("reem", gate, 200), ("reem", owners, 404)):
            got = _ask(chat.client, "chat", chat.thread, asked, "approve", _as(team, who))
            assert got.status_code == status, (who, got.text)
