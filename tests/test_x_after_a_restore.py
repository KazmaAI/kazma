"""X after a restore: it stays paused until the owner has tested the account, and replies need a whole evaluation.

What can go wrong for the owner: X publishes again with an account nobody tested after the restore, or answers people
on an evaluation that is old, partial or unsafe. No X is behind these tests.
"""

from __future__ import annotations

import time
from unittest.mock import Mock

import pytest
from kazma_core.config_store import get_config_store
from kazma_core.x_api import qualification
from kazma_core.x_api.account_binding import credential_revision
from kazma_core.x_api.config import XCredentials

from tests._secured_app import secured_app, two_people
from tests.test_x_qualification import report

CREDS = XCredentials("k", "s", "t", "ts")


@pytest.fixture
async def page(monkeypatch):
    """The owner's page; ``as_member`` sends the same as somebody who is not the admin."""
    async with two_people(secured_app(monkeypatch)) as (owner, member):
        owner.as_member = member.request
        yield owner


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
