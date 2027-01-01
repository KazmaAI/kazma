"""``/yolo`` typed on the web answers the waiting cards its own chat asked, and never changes a scheduled task."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from kazma_core.agent.tool_builtins.memory import helper_memory
from kazma_core.safety import hitl, hitl_gates
from kazma_core.security.web_sessions import SESSION_COOKIE, create_session
from kazma_core.swarm import shared_approvals, single_operator
from kazma_core.swarm.safety import SafetyMiddleware
from kazma_ui.i18n import t

from tests.test_chat_app_card_answered_on_the_web import OWNER
from tests.test_worker_cards_follow_the_chat import ADMIN, ARGS, _fate, _telegram_chat, web  # noqa: F401


async def _while_a_worker_waits(chat: str, run: str, then: Any) -> tuple[Any, bool]:
    """A worker's call for *chat* in a run bound to *run* waits for its answer: what *then* saw, and if the call ran."""
    async def post(*, task_id: str, **_: Any) -> None:
        await shared_approvals.wait_for_outcome(task_id)

    bus = SimpleNamespace(adapter=object(), request_approval=post)
    with helper_memory(chat):
        call = asyncio.create_task(SafetyMiddleware()._ask_the_bus(bus, "file_write", ARGS, run, "task-1", "w", 8))
    async with asyncio.timeout(10):
        while not (rows := hitl_gates.pending_gates()) or not shared_approvals.get(rows[0].gate_id):
            await asyncio.sleep(0.02)
    seen = await asyncio.to_thread(then, rows[0])
    if _fate(rows[0].gate_id) == "pending":
        shared_approvals.resolve(rows[0].gate_id, False, actor="test", platform="web")
    return seen, await call


@pytest.fixture
def typed(monkeypatch, web):  # noqa: F811
    """A command typed on the web in the chat of a given id: the answer's text."""
    from kazma_ui import auth
    from kazma_ui.sse_chat import create_sse_chat_router

    monkeypatch.setattr(single_operator, "swarm_refusal", lambda: None)
    app = FastAPI()
    app.middleware("http")(auth.create_auth_middleware())
    app.include_router(create_sse_chat_router(graph=None))
    client = TestClient(app, raise_server_exceptions=False)
    signed_in = {"cookie": f"{SESSION_COOKIE}={create_session(**OWNER)}"}
    return lambda chat, text="/yolo", headers=signed_in: client.post(
        "/api/chat/stream", headers=headers, json={"message": text, "session_id": chat}).text


def test_the_switch_answers_a_card_its_own_chat_asked(typed) -> None:
    chat = f"web-{uuid4().hex}"
    _, ran = asyncio.run(_while_a_worker_waits(chat, chat, lambda _row: typed(chat)))
    assert ran and hitl.standing_approval(chat, "file_write") == "yolo"


@pytest.mark.parametrize("who", [ADMIN["headers"], None], ids=["an admin's API token", "the owner"])
@pytest.mark.parametrize("command", ["/yolo", "/yolo on", "/unrestricted"])
def test_a_scheduled_task_always_asks(typed, command, who) -> None:
    """Its run has a thread of its own, and a web chat can be given that id."""
    run = f"cron-{uuid4().hex[:12]}"
    how = {"headers": who} if who else {}
    said, ran = asyncio.run(_while_a_worker_waits(_telegram_chat(), run, lambda _row: typed(run, command, **how)))
    assert t("chat.command_scheduled_task", "en") in said
    assert not ran and hitl.standing_approval(run, "file_write") is None


def test_a_switch_that_is_on_leaves_another_chats_card(typed) -> None:
    """The card on this thread was asked for another chat: also a switch set before, or by a button, skips it."""
    from kazma_core.safety.yolo import enable_yolo
    from kazma_ui.routes_direct.misc import answer_yolo_workers

    run = f"web-{uuid4().hex}"

    def switched(row: Any) -> tuple[Any, str]:
        enable_yolo(run, actor="test")
        return answer_yolo_workers(run), _fate(row.gate_id)

    assert asyncio.run(_while_a_worker_waits(_telegram_chat(), run, switched)) == (([], "pending"), False)


def test_a_card_that_cannot_be_read_waits_for_a_person(typed) -> None:
    """It no longer says whose chat asked."""
    from dataclasses import replace

    from kazma_ui.routes_direct.misc import worker_may_use_yolo

    chat = f"web-{uuid4().hex}"

    def judged(row: Any) -> tuple[bool, bool]:
        return worker_may_use_yolo(row), worker_may_use_yolo(replace(row, payload_json='{"thread": "gw-tele'))

    assert asyncio.run(_while_a_worker_waits(chat, chat, judged))[0] == (True, False)


def test_a_message_with_no_words_switches_nothing(typed) -> None:
    from kazma_ui.chat_app_answer import switching_refused

    for thread in (_telegram_chat(), "cron-1"):
        assert asyncio.run(switching_refused(None, thread, None, "")) == ""


def test_a_command_typed_in_a_chat_app_names_its_chat(monkeypatch, web) -> None:  # noqa: F811
    """``/ide run`` asks as a worker does: the card is that chat's, so the install's owner answers it."""
    from kazma_core import ide
    from kazma_core.agent.tool_builtins.memory import _chat_of_call
    from kazma_gateway.agent_handler import commands

    seen = []

    async def run(_command: str) -> dict[str, Any]:
        seen.append(_chat_of_call()[0])
        return {"ok": True, "output": "", "command": "echo hi"}

    monkeypatch.setattr(ide, "get_ide_service", lambda: SimpleNamespace(run=run))
    monkeypatch.setattr(commands, "_command_claimed", AsyncMock(return_value=None))
    monkeypatch.setattr(commands, "_send_model_reply", AsyncMock())
    chat = _telegram_chat()
    message = SimpleNamespace(platform="telegram", context_metadata={"chat_id": "4242"}, sender_id="telegram:4242",
                              text="/ide run echo hi")
    assert asyncio.run(commands._try_ide_command(message, None, None, chat))
    assert seen == [chat] and not _chat_of_call()[0]
