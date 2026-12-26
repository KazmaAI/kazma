"""Decisions only the owner makes: the chat apps on or off, and a division's request.

What can go wrong for the owner: he stops the chat apps and they go on answering, or starts them twice and each
message is answered twice; somebody else decides on a server his division blocks, or no record of it is kept.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest
from kazma_core import division_runtime as divisions
from kazma_core.security.web_sessions import SESSION_COOKIE, create_session
from kazma_core.service_container import get_container
from kazma_gateway import GatewayManager
from kazma_gateway.gateway import BaseAdapter, IncomingMessage

from tests._secured_app import secured_app, two_people

TOOL, REQUESTS = "mcp__tourism-booking-api__book", "/api/divisions/requests"


@pytest.fixture
async def page(monkeypatch):
    """The owner's page; ``as_member`` sends the same as somebody who is not the admin."""
    async with two_people(secured_app(monkeypatch)) as (owner, member):
        owner.as_member = member.request
        yield owner


class _ChatApp(BaseAdapter):
    """A chat app of the test: what is put in ``said`` is a person writing to Kazma."""

    name, listening = "telegram", 0

    async def listen(self, queue, shutdown_event) -> None:
        self.listening += 1
        try:
            while not shutdown_event.is_set():
                await queue.put(IncomingMessage(platform="telegram", sender_id="telegram:1", text=await self.said.get()))
        finally:
            self.listening -= 1

    async def send(self, outbound) -> bool:
        return True


async def test_the_chat_apps_are_on_and_off_as_the_owner_says(page, monkeypatch) -> None:
    gateway, app, answered = get_container().get(GatewayManager), _ChatApp(), []
    app.said = asyncio.Queue()
    monkeypatch.setattr(gateway, "adapters", [app])
    for kept in ("_outbox", "_session_store"):  # not this test's: files
        monkeypatch.setattr(gateway, kept, None)

    async def answer(message) -> None:
        answered.append(message.text)

    async def on() -> bool:
        return (await page.get("/api/gateway/status")).json()["adapters"][0]["status"] != "offline"

    async def write(text: str) -> list[str]:
        app.said.put_nowait(text)
        for _ in range(100):
            if text not in answered:
                await asyncio.sleep(0.01)
        return answered

    gateway.on_message(answer)
    try:
        for _press in range(2):
            assert (await page.post("/api/gateway/start")).json()["status"] == "started"
        assert await write("متى موعدنا") == ["متى موعدنا"] and await on()
        assert app.listening == 1, "a second press listens twice, and every message is answered twice"

        assert (await page.as_member("POST", "/api/gateway/stop")).status_code == 403
        assert await on() and (await page.post("/api/gateway/stop")).json()["status"] == "stopped"
        assert await write("after the stop") == ["متى موعدنا"] and app.listening == 0 and not await on()

        assert (await page.as_member("POST", "/api/gateway/start")).status_code == 403 and not await on()
        await page.post("/api/gateway/start")
        assert (await write("back"))[-1] == "back" and await on()
    finally:
        await gateway.stop()


@pytest.fixture
async def asked(monkeypatch, tmp_path):
    """A call of a division was blocked: the request it filed."""
    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("KAZMA_DIVISION", "gas_oil")
    await divisions.aclose_division_runtime()
    assert "pending" in await divisions.check_division_tool(TOOL)
    yield divisions.list_auth_requests()[0]["id"]
    await divisions.aclose_division_runtime()


async def _decisions(page, request: str) -> tuple[str, list]:
    """What the page shows for *request*, and the decisions the audit log kept, with their reasons."""
    shown = next(row["status"] for row in (await page.get(REQUESTS)).json() if row["id"] == request)
    kept = await divisions.get_authorization_flow().audit.get_audit_trail(limit=1000)
    return shown, [(e.result, e.reason) for e in kept if e.event_type == "authorization_decision"]


@pytest.mark.parametrize(("decision", "result", "reason"), [
    ("approve", "approved", "Temporary access granted for 24h"), ("deny", "denied", "ليس الآن")])
async def test_only_the_owner_decides_on_a_blocked_server_and_it_is_recorded(page, asked, decision, result, reason) -> None:
    decide, answers = f"{REQUESTS}/{asked}/{decision}", {}
    for who, role in (("nobody", None), ("viewer", "viewer"), ("member", "operator"), ("another site", "admin")):
        cookies = {SESSION_COOKIE: create_session(role=role, actor="login", username="sara")} if role else {}
        mark = {"origin": "https://evil.example"} if who == "another site" else {"x-requested-with": "XMLHttpRequest"}
        async with httpx.AsyncClient(transport=page._transport, base_url="http://127.0.0.1", headers=mark, cookies=cookies) as c:
            answers[who] = (await c.post(decide)).status_code
            if role in (None, "viewer"):
                assert (await c.get(REQUESTS)).status_code == answers[who], "who may not decide or work here reads nothing"
    assert answers == {"nobody": 401, "viewer": 403, "member": 403, "another site": 403}
    assert await _decisions(page, asked) == ("pending", []) and await divisions.check_division_tool(TOOL) is not None

    assert (await page.post(decide, json={"reason": "ليس الآن"})).json()["success"]
    assert await _decisions(page, asked) == (result, [(result, reason)])
    for other in ("approve", "deny"):
        assert (await page.post(f"{REQUESTS}/{asked}/{other}")).json()["success"] is False, "it is decided"
    assert await _decisions(page, asked) == (result, [(result, reason)])
    assert await divisions.check_division_tool("mcp__general-inventory-api__list") is not None, "nobody asked for this one"
    assert decision == "approve" or await divisions.check_division_tool(TOOL) is not None
