"""Small changes only the owner makes: shortcuts, the crawl check, a model server, a tenant, a problem put off,
the reports of a weak point, a fault injected on purpose.

What can go wrong for the owner: somebody else changes them; the page says done and nothing was kept; a report is
taken for handled; an injected fault goes on after "stopped". No network, and nothing calls through the injector.
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections import namedtuple
from unittest.mock import AsyncMock

import httpx
import pytest
from kazma_core import chaos
from kazma_core.config_store import get_config_store
from kazma_core.observability import open_problems
from kazma_core.paths import data_dir

from tests._secured_app import secured_app, two_people

FULL = "BEGIN SELECT RAISE(ABORT, 'database or disk is full'); END"
PROBLEM = "0123456789abcdef"
SERVER = "192.168.1.20:8000"


@pytest.fixture
async def page(monkeypatch):
    """The owner's page; ``as_member`` sends the same as somebody who is not the admin."""
    monkeypatch.setenv("KAZMA_CHAOS_ENABLED", "true")
    monkeypatch.setattr(chaos, "_injector", chaos.FailureInjector())
    real = httpx.Client

    def reply(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "192.168.1.20", f"Kazma asked {request.url}"
        return httpx.Response(200, json={"data": [{"id": "qwen"}]}) if request.url.path == "/v1/models" else httpx.Response(404)

    monkeypatch.setattr(open_problems, "_SOURCES", (
        lambda _language: [open_problems.Problem(PROBLEM, "alert", "القرص ممتلئ", "2 GB left", None)],))
    async with two_people(secured_app(monkeypatch)) as (owner, member):
        monkeypatch.setattr(httpx, "Client", lambda **_options: real(transport=httpx.MockTransport(reply)))
        owner.as_member = member.request
        yield owner


# What the page sends, where it reads it back, and what is there afterwards.
Change = namedtuple("Change", "method path body read made")
CHANGES = {
    "shortcuts": Change("POST", "/api/settings/shortcuts/reset", None, "/api/settings/shortcuts",
                        lambda kept: kept["new_chat"] == "Ctrl+N"),
    "crawl check": Change("PUT", "/api/settings/acquisition/canary",
                          {"enabled": False, "url": "https://example.com/guide", "marker": "الدليل"},
                          "/api/settings/acquisition/canary", lambda kept: kept["settings"]["marker"] == "الدليل"),
    "model server": Change("POST", "/api/setup/local/address", {"address": SERVER}, "/api/providers",
                           lambda kept: any(row["base_url"] == f"http://{SERVER}/v1" and row["enabled"] for row in kept)),
    "tenant": Change("POST", "/api/saas/tenants", {"id": "Al Noor", "name": "مكتب النور"}, "/api/saas/tenants",
                     lambda kept: {"id": "al-noor", "name": "مكتب النور"} in kept["tenants"]),
    "problem": Change("POST", f"/api/problems/{PROBLEM}/snooze", {}, "/api/problems",
                      lambda kept: kept["problems"] == [] and kept["hidden"] == 1),
}


@pytest.mark.parametrize("name", CHANGES)
async def test_a_change_is_the_owners_and_is_kept_or_said(page, name) -> None:
    change = CHANGES[name]
    await page.put("/api/settings/shortcuts", json={"action": "new_chat", "keys": "Alt+9"})

    async def kept() -> bool:
        return change.made((await page.get(change.read)).json())

    async def send(by):
        return await by(change.method, change.path, json=change.body)

    assert (await send(page.as_member)).status_code == 403 and not await kept()
    settings = get_config_store()._get_conn()
    settings.execute(f"CREATE TRIGGER full BEFORE INSERT ON settings {FULL}")
    try:
        failed = await send(page.request)
    finally:
        settings.execute("DROP TRIGGER full")
    assert failed.status_code == 500 and not await kept(), f"not kept, and the page was told {failed.text}"
    done = await send(page.request)
    assert done.status_code == 200 and await kept(), done.text
    assert name != "tenant" or (await send(page.request)).status_code == 409, "one tenant, taken twice"
    assert name != "problem" or (await page.post("/api/problems/another/snooze")).status_code == 422


async def test_an_injected_fault_is_the_owners_and_stops_when_it_says_stopped(page, monkeypatch, caplog) -> None:
    name = (await page.get("/api/chaos/experiments")).json()[0]["name"]

    async def active() -> list[str]:
        return [row["injection_id"] for row in (await page.get("/api/chaos/injections")).json()["injections"]]

    for method, path in (("GET", "experiments"), ("POST", f"experiments/{name}/run"), ("DELETE", "injections/1")):
        assert (await page.as_member(method, f"/api/chaos/{path}")).status_code == 403
    assert (await page.post("/api/chaos/experiments/no-such/run")).status_code == 404 and await active() == []
    started = (await page.post(f"/api/chaos/experiments/{name}/run")).json()
    assert started["status"] == "started" and await active() == [started["injection_id"]]
    wrong = await page.delete("/api/chaos/injections/another")
    assert wrong.status_code == 404 and len(await active()) == 1, f"a fault that goes on was called {wrong.text}"
    with monkeypatch.context() as broken:
        broken.setattr(chaos.get_injector(), "remove_injection", AsyncMock(side_effect=OSError("the lock is gone")))
        failed = await page.delete("/api/chaos/injections/1%0AERROR forged")
    assert failed.status_code == 500 and "stopped" not in failed.text and len(await active()) == 1
    assert "the lock is gone" in caplog.text and "forged" not in caplog.text, "the address writes lines of the log"
    assert (await page.delete(f"/api/chaos/injections/{started['injection_id']}")).json()["status"] == "stopped"
    assert await active() == []


@pytest.mark.parametrize(("name", "body", "status", "why"), [
    ("crawl check", {"enabled": True, "url": "file:///etc/passwd", "marker": "x"}, 422, "url"),
    ("crawl check", {"enabled": True, "url": "https://example.com", "marker": " "}, 422, "marker"),
    ("crawl check", {"url": "https://example.com"}, 422, "Expected enabled"),
    ("model server", {"address": "https://93.184.216.34/v1"}, 200, "not_own_network"),
    ("model server", {"address": "http://169.254.169.254/latest"}, 200, "not_own_network"),
    ("model server", {"address": "http://layla:pw@192.168.1.20:8000"}, 200, "bad_address"),
    ("model server", {"address": "192.168.1.20:8000/other/v2"}, 200, "no_server"),
    ("tenant", {"id": " Default "}, 400, "non-default id"),
    ("tenant", {"name": "no id"}, 400, "id required"),
])
async def test_a_wrong_value_is_refused_in_words_and_changes_nothing(page, name, body, status, why) -> None:
    change = CHANGES[name]
    before = (await page.get(change.read)).json()
    answer = await page.request(change.method, change.path, json=body)
    assert answer.status_code == status and why in answer.text and '"ok":true' not in answer.text, answer.text
    assert (await page.get(change.read)).json() == before


async def test_a_report_of_a_weak_point_goes_step_by_step(page) -> None:
    reports = "/api/security/disclosure"
    form = {"title": "ثغرة في الدخول", "description": "Any password is taken.", "severity": "critical"}

    async def status() -> list[str]:
        return [row["status"] for row in (await page.get(reports)).json() if row["title"] == form["title"]]

    one = f"{reports}/{(await page.post(reports, json=form)).json()['id']}"
    early = (await page.post(f"{one}/status", json={"status": "patched"})).json()
    assert early["status"] == "error" and "allowed: ['acknowledged', 'closed']" in early["error"]
    assert "not found" in (await page.post(f"{reports}/VR-1/acknowledge")).json()["error"] and await status() == ["submitted"]

    with sqlite3.connect(data_dir() / "disclosure.db") as kept:
        kept.execute(f"CREATE TRIGGER full BEFORE INSERT ON status_history {FULL}")
    assert (await page.post(f"{one}/acknowledge")).status_code == 500 and await status() == ["submitted"]
    with sqlite3.connect(data_dir() / "disclosure.db") as kept:
        kept.execute("DROP TRIGGER full")
    assert (await page.post(f"{one}/acknowledge")).json()["acknowledged_at"] and await status() == ["acknowledged"]
    assert (await page.post(f"{one}/status", json={"status": "investigating"})).json() == {"status": "ok"}
    assert len((await page.get(f"{reports}?status=investigating")).json()) == 1 and await status() == ["investigating"]


async def test_a_fault_stopped_twice_at_once_is_said_to_be_stopped_once(page) -> None:
    name = (await page.get("/api/chaos/experiments")).json()[0]["name"]
    one = (await page.post(f"/api/chaos/experiments/{name}/run")).json()["injection_id"]
    both = await asyncio.gather(*(page.delete(f"/api/chaos/injections/{one}") for _ in range(2)))
    assert sorted(answer.status_code for answer in both) == [200, 404]
