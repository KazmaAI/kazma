"""A command its Telegram card cut is approved on the web by the signed-in owner alone, over the real graph, gate
registry, sign-in and Telegram adapter; the model, the tool and Telegram's server are stubs."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from kazma_core.security.web_sessions import SESSION_COOKIE, create_session
from kazma_core.sessions.directory import ThreadOwnerUnavailable, record_thread_owner
from kazma_ui.i18n import t

from tests.test_answered_card_decides_its_calls import _graph, _Script, world  # noqa: F401
from tests.test_approvals_reach_the_asker import _approve, _state, chat_paused, team  # noqa: F401

CODE = "\n".join(f"copy({i})" for i in range(600)) + "\nremove_everything()"
RAN, SECRET = [f"wipe_probe:{CODE}"], "test-install-secret"
OWNER = {"role": "admin", "actor": "login", "username": "owner", "user_id": "shared-secret"}


@asynccontextmanager
async def _cut_card(monkeypatch, world, lang: str = "en"):  # noqa: F811
    """The owner's Telegram chat, paused at a card whose code Telegram cut."""
    from kazma_core.agent.state import initial_supervisor_state
    from kazma_core.safety.hitl_gates import gate_for
    from kazma_gateway.adapters.markup import card_message
    from kazma_gateway.adapters.telegram import TelegramAdapter
    from kazma_gateway.agent_handler import hitl
    from kazma_gateway.gateway import GatewayManager, IncomingMessage
    from kazma_ui import auth, csrf, hitl_gate_bridge, hitl_timeout, session_manager, thread_locks, turn_runtime
    from kazma_ui.routes_direct import misc

    for name, value in (("SECRET", SECRET), ("GATEWAY_ADMINS", "telegram:4242"), ("PUBLIC_URL", "https://k.example")):
        monkeypatch.setenv(f"KAZMA_{name}", value)
    told: list[tuple[str, dict[str, Any]]] = []

    def telegram(request: httpx.Request) -> httpx.Response:
        told.append((request.url.path.rsplit("/", 1)[-1], json.loads(request.content or b"{}")))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 100 + len(told)}})

    monkeypatch.setattr(hitl, "EXEC_TOOLS", hitl.EXEC_TOOLS | {"wipe_probe"})
    graph = _graph(_Script([[("wipe_probe", {"path": CODE})]]), world.ran)
    thread = world.thread(f"gw-telegram-{uuid4().hex}")
    record_thread_owner(thread, "telegram:4242")
    chats = session_manager.get_session_manager()
    session = chats.get_or_create(f"s-{thread}", thread_id=thread)
    session.title = "Telegram · owner"
    chats.put(session)
    config = {"configurable": {"thread_id": thread, "checkpoint_ns": ""}}
    await turn_runtime.invoke_turn(graph, {
        **initial_supervisor_state(thread_id=thread, max_iterations=15),
        "messages": [{"role": "user", "content": "tidy the folder" if lang == "en" else "رتب المجلد"}],
        "_gateway": {"platform": "telegram", "delivery_target": "telegram:4242"}}, config, thread_id=thread)
    manager, adapter = GatewayManager(), TelegramAdapter(token="123:fake", allow_all=True)
    adapter._http = httpx.AsyncClient(base_url="https://api.telegram.org/bot123:fake",
                                      transport=httpx.MockTransport(telegram))
    manager.adapters.append(adapter)
    card = await hitl._check_graph_interrupt(graph, config)
    await hitl_gate_bridge.gate_pending_from_payload({**card, "thread_id": thread})
    prompt = await asyncio.to_thread(hitl._build_approval_prompt, card, thread, platform="telegram")
    assert await manager.send(card_message("telegram", "telegram:4242", prompt, {}))
    lock = AsyncMock(side_effect=thread_locks.thread_mutation)
    monkeypatch.setattr(hitl_timeout, "_chat_app_resumer", (
        hitl.CHAT_APP_PLATFORMS, hitl.make_timeout_resumer(graph, manager, lock)))
    rows = SimpleNamespace(get=AsyncMock(return_value={"sender_id": "telegram:4242"}))
    builder = SimpleNamespace(app=FastAPI(), _hitl_state={"graph": graph, "checkpointer": object()},
                              _graph_holder={"graph": graph}, session_store=rows)
    builder.app.middleware("http")(auth.create_auth_middleware())
    builder.app.middleware("http")(csrf.create_csrf_middleware())
    misc.register_misc_routes(builder)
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
        yield SimpleNamespace(ask=ask, answer=answer, pressed=pressed, told=told, rows=rows,
                              row=lambda: gate_for(card["interrupt_id"]))


@pytest.mark.parametrize(("lang", "action"), [("en", "approve"), ("ar", "approve"), ("ar", "deny")])
async def test_the_owners_answer_on_the_web_goes_on_in_telegram(monkeypatch, world, lang, action) -> None:  # noqa: F811
    async with _cut_card(monkeypatch, world, lang) as chat:
        shown = " ".join(body["text"] for _, body in chat.told)
        assert "https://k.example/dashboard" in shown and "remove_everything" not in shown
        (item,) = (await chat.ask("GET", "/api/pending-approvals")).json()["pending"]
        assert item["arguments"]["path"] == CODE and item["chat_title"] == "Telegram · owner"
        assert item["worker_tip"] == t("chat.hitl_from_chat_app", "en", app="Telegram")
        assert item["always_ask"] and not item["yolo_allowed"]
        for scope in ("tool", "yolo"):
            assert (await chat.answer(scope=scope)).json()["reason"] == "one_time_only"
        card_at = len(chat.told)
        both = await asyncio.gather(chat.answer(action), chat.answer(action))
        assert sorted(got.status_code for got in both) == [200, 409], [got.text for got in both]
        ran, said = (RAN, "approved_on_web") if action == "approve" else ([], "denied_on_web")
        (method, card), *rest = chat.told[card_at:]
        assert (method, card["message_id"]) == ("editMessageText", 100 + card_at) and world.ran == ran
        assert card["text"] == t(f"gateway.hitl.{said}", lang, tool="wipe_probe")
        assert [(body["chat_id"], body["text"]) for method, body in rest if method == "sendMessage"] == [
            (4242, "Done.")]
        assert chat.row().actor.startswith("web:admin:") and chat.row().decision == action
        await chat.pressed("approve")
        late = "late_approved_on_web" if action == "approve" else "late_denied"
        assert chat.told[-1][1]["text"][:20] == t(f"gateway.hitl.{late}", lang, when="", tool="")[:20]
        assert world.ran == ran, "a later press runs nothing"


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
    "a chat whose person cannot be read": ({}, {_OWNER_OF: Mock(side_effect=ThreadOwnerUnavailable("no store"))}),
    "two accounts known as the owner's": ({}, {"kazma_core.spaces.chat_links.known_owner_ids":
                                               lambda *_a: [("4242", "one"), ("777", "two")]}),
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
        assert (await chat.answer(session={**OWNER, "second_factor": True})).status_code == 200, "control"
        assert (await chat.answer(session={**OWNER, "second_factor": True})).status_code == 409, "answered"
        assert world.ran == RAN


async def test_the_web_and_telegram_at_once_leave_one_answer(monkeypatch, world) -> None:  # noqa: F811
    async with _cut_card(monkeypatch, world) as chat:
        await asyncio.gather(chat.answer(), chat.pressed("deny"))
        assert world.ran == (RAN if chat.row().decision == "approve" else [])


def test_with_spaces_a_member_answers_their_telegram_card_in_telegram(team) -> None:  # noqa: F811
    with chat_paused(team) as chat:
        chat.hitl_state["graph"].snapshot.values["_gateway"] = {
            "platform": "telegram", "delivery_target": "telegram:777"}
        for who in ("reem", "omar"):
            assert _approve(chat, team, who).json()["reason"] == "answer_in_chat_app"
        team.principals["owner"] = {**OWNER, "source": "session"}
        assert _approve(chat, team, "owner").json()["code"] == "not_yours", "an admin answers no one else's card"
        assert _state(chat.gates, chat.gate) == "pending" and chat.resumed == []
