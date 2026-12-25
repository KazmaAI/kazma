"""Decisions only the owner makes: the chat apps on or off, a division's request, X after a restore.

What can go wrong for the owner: he stops the chat apps and they go on answering, or starts them twice and each
message is answered twice; he approves a request and the tool stays shut, or it opens although nothing was kept;
X publishes again with an account nobody tested after a restore. No chat app and no X is behind these tests.
"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
from kazma_core import division_runtime as divisions
from kazma_core.config_store import get_config_store
from kazma_core.service_container import get_container
from kazma_core.x_api import qualification
from kazma_core.x_api.account_binding import credential_revision
from kazma_core.x_api.config import XCredentials
from kazma_gateway import GatewayManager
from kazma_gateway.gateway import BaseAdapter, IncomingMessage

from tests._secured_app import secured_app, two_people
from tests.test_x_qualification import report

TOOL = "mcp__tourism-booking-api__book"
CREDS = XCredentials("k", "s", "t", "ts")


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


async def _status_of(page, request: str) -> str:
    return next(row["status"] for row in (await page.get("/api/divisions/requests")).json() if row["id"] == request)


async def test_an_approved_request_opens_the_tool_for_its_hours(page, asked) -> None:
    """The answer was "Access approved for 24h", and the next call was blocked and asked again."""
    assert (await page.as_member("POST", f"/api/divisions/requests/{asked}/approve")).status_code == 403
    assert await divisions.check_division_tool(TOOL) is not None

    said = (await page.post(f"/api/divisions/requests/{asked}/approve")).json()
    assert said["success"] and await _status_of(page, asked) == "approved"
    assert await divisions.check_division_tool(TOOL) is None
    assert await divisions.check_division_tool("mcp__general-inventory-api__list") is not None, "only what was asked for"

    divisions.get_authorization_flow()._requests[asked].expires_at = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    assert await divisions.check_division_tool(TOOL) is not None, "the hours are over"
    assert await _status_of(page, asked) == "expired"


async def test_a_denied_request_keeps_the_tool_shut_and_is_final(page, asked) -> None:
    assert (await page.as_member("POST", f"/api/divisions/requests/{asked}/deny")).status_code == 403
    assert await _status_of(page, asked) == "pending"
    said = (await page.post(f"/api/divisions/requests/{asked}/deny", json={"reason": "ليس الآن"})).json()
    assert said["success"] and "ليس الآن" in said["message"] and await _status_of(page, asked) == "denied"
    late = (await page.post(f"/api/divisions/requests/{asked}/approve")).json()
    assert not late["success"] and "already 'denied'" in late["message"]
    assert await divisions.check_division_tool(TOOL) is not None


@pytest.mark.parametrize("decision", ["approve", "deny"])
async def test_a_decision_that_is_not_kept_is_not_made(page, asked, decision) -> None:
    """The request read "approved" although nothing was written, and could not be decided again."""
    log = await divisions.get_authorization_flow().audit._get_db()
    await log.execute("CREATE TRIGGER full BEFORE INSERT ON audit_entries WHEN NEW.event_type = 'authorization_decision' "
                      "BEGIN SELECT RAISE(ABORT, 'database or disk is full'); END")
    failed = await page.post(f"/api/divisions/requests/{asked}/{decision}")
    assert failed.status_code == 500 and "success" not in failed.json()
    assert await _status_of(page, asked) == "pending" and await divisions.check_division_tool(TOOL) is not None
    await log.execute("DROP TRIGGER full")
    assert (await page.post(f"/api/divisions/requests/{asked}/{decision}")).json()["success"]


@pytest.fixture
def x(monkeypatch):
    """X after a restore: paused, and no way out to X; gives ``tested(seconds before the restore)``."""
    monkeypatch.setattr("kazma_core.x_api.client.XClient._request", Mock(side_effect=AssertionError("something went to X")))
    monkeypatch.setattr("kazma_core.x_api.config._load_credentials", lambda: CREDS)
    settings, now = get_config_store(), time.time()
    settings.set("system.x.restore_paused", True, category="system")
    settings.set("system.x.restore_verification_after", now, category="system")

    def tested(ago: float) -> None:
        settings.set("connectors.x.account", {"id": "101", "username": "kazma", "protected": False, "verified_at": now - ago,
                                              "credential_revision": credential_revision(CREDS)}, category="connectors")

    yield tested
    for key in ("system.x.restore_paused", "system.x.restore_verification_after", "connectors.x.account",
                "connectors.x.reply.qualification"):
        settings.delete(key)


async def test_x_goes_on_only_with_an_account_tested_after_the_restore(page, x) -> None:
    async def paused() -> bool:
        return (await page.get("/api/x/status")).json()["restore_paused"]

    x(60)
    early = await page.post("/api/x/resume", json={})
    assert early.status_code == 409 and "Test the connected account" in early.json()["error"] and await paused()
    x(-1)
    assert (await page.as_member("POST", "/api/x/resume", json={})).status_code == 403 and await paused()
    settings = get_config_store()._get_conn()
    settings.execute("CREATE TRIGGER full BEFORE INSERT ON settings BEGIN SELECT RAISE(ABORT, 'database or disk is full'); END")
    try:
        failed = await page.post("/api/x/resume", json={})
    finally:
        settings.execute("DROP TRIGGER full")
    assert failed.status_code == 500 and await paused(), "not kept, so not resumed"
    assert (await page.post("/api/x/resume", json={})).json()["restore_paused"] is False and not await paused()


async def test_only_a_whole_and_current_evaluation_is_taken(page, x) -> None:
    good = {**report(), "fingerprint": (await page.get("/api/x/reply/qualification")).json()["fingerprint"],
            "evaluated_at": time.time() - 60}
    unsafe = {**good, "cases": [{**good["cases"][0], "actual": {**good["cases"][0]["actual"], "critical_violations": 1}},
                                *good["cases"][1:]]}

    async def upload(value, send=page.request):
        return await send("PUT", "/api/x/reply/qualification", json={"report": value})

    def kept():
        return get_config_store().get("connectors.x.reply.qualification")

    for wrong, why in (({}, "does not match the current"), (unsafe, "critical violation"),
                       ({**good, "evaluated_at": 1}, "expired"), ({**good, "cases": good["cases"][:9]}, "at least 200")):
        refused = await upload(wrong)
        assert refused.status_code == 400 and why in refused.json()["error"] and not kept(), refused.text
    assert (await upload(good, page.as_member)).status_code == 403 and not kept()
    taken = await upload(good)
    assert taken.json()["metrics"]["cases"] == 200 and qualification.evaluate_report(kept(), good["fingerprint"])
