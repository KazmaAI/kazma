"""A chat app's card, answered on the web by the signed-in owner alone; the model, the tool and Telegram are stubs."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from kazma_core.config_store import ConfigStore
from kazma_core.security.web_sessions import SESSION_COOKIE, create_session
from kazma_core.sessions.directory import ThreadOwnerUnavailable, record_thread_owner
from kazma_ui.i18n import t

from tests.test_answered_card_decides_its_calls import _config, _graph, _Script, world  # noqa: F401
from tests.test_approvals_reach_the_asker import _approve, _state, chat_paused, team  # noqa: F401

CODE = "\n".join(f"copy({i})" for i in range(600)) + "\nremove_everything()"
RAN, SECRET = [f"wipe_probe:{CODE}"], "test-install-secret"
OWNER = {"role": "admin", "actor": "login", "username": "owner", "user_id": "shared-secret"}


@asynccontextmanager
async def _cut_card(monkeypatch, world, lang: str = "en"):  # noqa: F811
    """The owner's Telegram chat, paused at a card whose code Telegram cut."""
    from kazma_core.agent.state import initial_supervisor_state
    from kazma_core.safety.hitl_gates import gate_for
    from kazma_gateway.adapters import markup, telegram
    from kazma_gateway.agent_handler import hitl
    from kazma_gateway.gateway import GatewayManager, IncomingMessage
    from kazma_ui import auth, csrf, hitl_gate_bridge, hitl_timeout, session_manager, thread_locks, turn_runtime
    from kazma_ui.routes_direct import misc
    from kazma_ui.sse_chat import create_sse_chat_router

    for name, value in (("SECRET", SECRET), ("GATEWAY_ADMINS", "telegram:4242")):
        monkeypatch.setenv(f"KAZMA_{name}", value)
    told: list[tuple[str, dict[str, Any]]] = []

    def server(request: httpx.Request) -> httpx.Response:
        told.append((request.url.path.rsplit("/", 1)[-1], json.loads(request.content or b"{}")))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 100 + len(told)}})

    monkeypatch.setattr(hitl, "EXEC_TOOLS", hitl.EXEC_TOOLS | {"wipe_probe"})
    graph = _graph(_Script([[("wipe_probe", {"path": CODE})]]), world.ran)
    thread = world.thread(f"gw-telegram-{uuid4().hex}")
    record_thread_owner(thread, "telegram:4242")
    session_manager.get_session_manager().put(
        session_manager.ChatSession(f"s-{thread}", thread_id=thread, title="Telegram · owner"))
    config = _config(thread)
    await turn_runtime.invoke_turn(graph, {
        **initial_supervisor_state(thread_id=thread, max_iterations=15),
        "messages": [{"role": "user", "content": "tidy the folder" if lang == "en" else "رتب المجلد"}],
        "_gateway": {"platform": "telegram", "delivery_target": "telegram:4242"}}, config, thread_id=thread)
    manager, adapter = GatewayManager(), telegram.TelegramAdapter(token="123:fake", allow_all=True)
    adapter._http = httpx.AsyncClient(base_url="https://api.telegram.org/bot123:fake",
                                      transport=httpx.MockTransport(server))
    manager.adapters.append(adapter)
    card = await hitl._check_graph_interrupt(graph, config)
    await hitl_gate_bridge.gate_pending_from_payload({**card, "thread_id": thread})
    prompt = await asyncio.to_thread(hitl._build_approval_prompt, card, thread, platform="telegram")
    assert await manager.send(markup.card_message("telegram", "telegram:4242", prompt, {}))
    lock = AsyncMock(side_effect=thread_locks.thread_mutation)
    monkeypatch.setattr(hitl_timeout, "_chat_app_resumer", (
        hitl.CHAT_APP_PLATFORMS, hitl.make_timeout_resumer(graph, manager, lock)))
    monkeypatch.setattr(hitl_timeout, "_offline", hitl.offline_in(manager))
    rows = SimpleNamespace(get=AsyncMock(return_value={"sender_id": "telegram:4242"}))
    builder = SimpleNamespace(app=FastAPI(), _hitl_state={"graph": graph, "checkpointer": object()},
                              _graph_holder={"graph": graph}, session_store=rows)
    builder.app.middleware("http")(auth.create_auth_middleware())
    builder.app.middleware("http")(csrf.create_csrf_middleware())
    misc.register_misc_routes(builder)
    builder.app.include_router(create_sse_chat_router(graph=graph))
    web = httpx.AsyncClient(transport=httpx.ASGITransport(app=builder.app), base_url="http://kazma.test")

    async def ask(method: str, path: str, session: Any = OWNER, headers: Any = None, **body: Any) -> Any:
        cookie = {"cookie": f"{SESSION_COOKIE}={create_session(**session)}"} if session else {}
        return await web.request(method, path, headers={**cookie, **(headers or {})}, json=body)

    async def answer(action: str = "approve", **how: Any) -> Any:
        got = await ask("POST", f"/api/approve/{thread}", action=action,
                        **{"interrupt_id": card["interrupt_id"], "scope": "once", **how})
        while got.status_code == 200 and thread in misc._resume_inflight:
            await asyncio.sleep(0.02)
        return got

    async def pressed(action: str) -> None:
        await hitl._handle_hitl_resume(
            IncomingMessage("telegram", "telegram:4242", f"hitl {action} {thread}~{card['interrupt_id']}",
                            context_metadata={"chat_id": 4242}),
            graph, config, thread, rows, manager, lock)

    async with web:
        yield SimpleNamespace(ask=ask, answer=answer, pressed=pressed, told=told, rows=rows, phone=(manager, adapter),
                              thread=thread, graph=graph, config=config, gate=card["interrupt_id"],
                              row=lambda: gate_for(card["interrupt_id"]))


@pytest.mark.parametrize(("lang", "action"), [("en", "approve"), ("ar", "approve"), ("ar", "deny")])
async def test_the_owners_answer_on_the_web_goes_on_in_telegram(monkeypatch, world, lang, action) -> None:  # noqa: F811
    async with _cut_card(monkeypatch, world, lang) as chat:
        assert "remove_everything" not in " ".join(body["text"] for _, body in chat.told)
        (item,) = (await chat.ask("GET", "/api/pending-approvals")).json()["pending"]
        assert item["arguments"]["path"] == CODE and item["chat_title"] == "Telegram · owner" and item["always_ask"]
        assert item["worker_tip"] == t("chat.hitl_from_chat_app", "en", app="Telegram") and not item["yolo_allowed"]
        for scope in ("tool", "yolo"):
            assert (await chat.answer(scope=scope)).json()["reason"] == "one_time_only"
        card_at = len(chat.told)
        both = await asyncio.gather(chat.answer(action), chat.answer(action))
        assert sorted(got.status_code for got in both) == [200, 409], [got.text for got in both]
        ran, said = (RAN, "approved_on_web") if action == "approve" else ([], "denied_on_web")
        (method, card), *rest = chat.told[card_at:]
        assert (method, card["message_id"]) == ("editMessageText", 100 + card_at) and world.ran == ran
        assert card["text"] == t(f"gateway.hitl.{said}", lang, tool="wipe_probe")
        assert [(body["chat_id"], body["text"]) for how, body in rest if how == "sendMessage"] == [(4242, "Done.")]
        assert chat.row().actor.startswith("web:admin:") and chat.row().decision == action
        await chat.pressed("approve")
        late = "late_approved_on_web" if action == "approve" else "late_denied"
        assert chat.told[-1][1]["text"][:20] == t(f"gateway.hitl.{late}", lang, when="", tool="")[:20]
        assert world.ran == ran, "a later press runs nothing"


def _with(name: str, reads: Any) -> dict[str, Any]:
    """The install whose setting *name* reads as *reads*, or raises it."""
    def get(store: Any, key: str, default: Any = None, _real: Any = ConfigStore.get) -> Any:
        return Mock(side_effect=[reads])() if key == name else _real(store, key, default)

    return {"kazma_core.config_store.ConfigStore.get": get}


_OWNER_OF, _FACTOR = "kazma_core.sessions.directory.thread_owner", "kazma_core.security.second_factor.factor_on"
#: Who asks, how, and what the install knows then: none of them is surely the owner answering their own card.
SHUT: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {
    "a member": ({"session": {**OWNER, "role": "operator", "user_id": "u-dana"}}, {}),
    "the owner's account in a session with no admin role": ({"session": {**OWNER, "role": "operator"}}, {}),
    "another admin": ({"session": {**OWNER, "user_id": "u-dana"}}, {}),
    "this computer with no sign-in": ({"session": {"role": "admin", "actor": "auto-cookie"}}, {}),
    "an outside sign-in": ({"session": {**OWNER, "actor": "oidc"}}, {}),
    "the secret alone": ({"session": None, "headers": {"x-kazma-secret": SECRET}}, {}),
    "an API token": ({"session": None, "headers": {"x-api-token": "a-token"}}, {}),
    "another person's chat": ({}, {_OWNER_OF: lambda *_a, **_k: "telegram:777"}),
    "the same number in another app": ({}, {_OWNER_OF: lambda *_a, **_k: "discord:4242"}),
    "a chat whose person cannot be read": ({}, {_OWNER_OF: Mock(side_effect=ThreadOwnerUnavailable("no store"))}),
    "two accounts known as the owner's": ({}, _with("guard.telegram.chat_id", "777")),
    "an owner's account that cannot be read": ({}, _with("guard.telegram.chat_id", sqlite3.OperationalError("locked"))),
    "an account Telegram's allowlist leaves out": ({}, _with("connectors.telegram.allowed_users", "999")),
    "no second factor where it is on": ({}, {_FACTOR: lambda _account: True}),
}


async def test_every_other_caller_is_refused_and_the_card_waits(monkeypatch, world) -> None:  # noqa: F811
    token = {"id": "t1", "role": "admin"}
    monkeypatch.setattr("kazma_ui.auth._api_token_entry", lambda given: token if given == "a-token" else None)
    async with _cut_card(monkeypatch, world) as chat:
        chat.rows.get.return_value, before = None, len(chat.told)  # the row lives five minutes, the card longer
        for who, (how, known) in SHUT.items():
            with monkeypatch.context() as install:
                for name, value in known.items():
                    install.setattr(name, value)
                for action in ("approve", "deny"):
                    got = await chat.answer(action, **how)
                    assert got.status_code == 403, (who, got.text)
                    assert got.json()["error"] == t("chat.answer_in_chat_app", "en", app="Telegram"), who
        assert (await chat.answer(session=None)).status_code == 401
        assert (await chat.answer(headers={"origin": "https://elsewhere.example"})).status_code == 403
        for named in ("a-gate-of-another-chat", ""):
            assert (await chat.answer(interrupt_id=named)).status_code == 409, "it names the live card"
        assert (world.ran, chat.row().state, len(chat.told)) == ([], "pending", before)
        monkeypatch.setattr(_FACTOR, lambda _account: True)
        passed = {**OWNER, "second_factor": True}
        assert [(await chat.answer(session=passed)).status_code for _ in range(2)] == [200, 409] and world.ran == RAN


async def test_a_notice_that_fails_stops_nothing(monkeypatch, world) -> None:  # noqa: F811
    async with _cut_card(monkeypatch, world) as chat:
        manager, adapter = chat.phone
        said = AsyncMock(side_effect=[ValueError("the notice"), True])
        monkeypatch.setattr(adapter, "plan_edit", AsyncMock(side_effect=ValueError("the card")))
        monkeypatch.setattr(manager, "send", said)
        assert (await chat.answer()).status_code == 200
        assert world.ran == RAN and [sent.args[0].text for sent in said.await_args_list][1:] == ["Done."]


async def test_the_web_and_telegram_at_once_leave_one_answer(monkeypatch, world) -> None:  # noqa: F811
    async with _cut_card(monkeypatch, world) as chat:
        await asyncio.gather(chat.answer(), chat.pressed("deny"))
        assert world.ran == (RAN if chat.row().decision == "approve" else [])


def test_with_spaces_a_member_answers_their_telegram_card_in_telegram(team) -> None:  # noqa: F811
    with chat_paused(team) as chat:
        chat.hitl_state["graph"].snapshot.values["_gateway"] = {"platform": "telegram"}
        for who in ("reem", "omar"):
            assert _approve(chat, team, who).json()["reason"] == "answer_in_chat_app"
        team.principals["owner"] = {**OWNER, "source": "session"}
        assert _approve(chat, team, "owner").json()["code"] == "not_yours", "an admin answers no one else's card"
        assert _state(chat.gates, chat.gate) == "pending" and chat.resumed == []
