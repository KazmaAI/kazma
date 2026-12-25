"""Settings' tests of a connection: a model, models side by side, the daily crawl check, a tool.

What can go wrong for the owner: the answer to a test shows his key or the inside of a failure, or hides why it
failed; a test goes out for somebody who is not the admin; the test of a tool writes without his yes. Nothing goes out
here: every client Kazma builds is answered by the test.
"""

from __future__ import annotations

import logging
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from kazma_core.agent.tool_registry import LocalToolRegistry
from kazma_core.config_store import get_config_store
from kazma_core.stores import knowledge_ingest
from kazma_core.web_acquire import canary
from kazma_core.web_acquire.result import AcquisitionError, FetchErrorCode

from tests._secured_app import secured_app, two_people

KEY = "-".join(("the", "owners", "key", "7f3a"))
MODELS = "https://93.184.216.34/v1"


@pytest.fixture
async def page(monkeypatch):
    """The owner's page; ``answer`` answers what Kazma asks outside, ``asked`` is what it asked."""
    monkeypatch.setenv("KAZMA_ACQUISITION_MODE", "local_first_with_remote_fallback")
    monkeypatch.setenv("KAZMA_ACQUISITION_REMOTE_PROVIDERS", "proxy")
    real = httpx.AsyncClient
    async with two_people(secured_app(monkeypatch)) as (owner, member):
        owner.as_member, owner.asked, owner.answer = member.request, [], None

        def reply(request: httpx.Request) -> httpx.Response:
            owner.asked.append(request)
            if isinstance(owner.answer, Exception):
                raise owner.answer
            return owner.answer(request) if callable(owner.answer) else owner.answer

        monkeypatch.setattr(httpx, "AsyncClient", lambda **_options: real(transport=httpx.MockTransport(reply)))
        get_config_store().batch_set([("llm.base_url", MODELS, "llm"), ("llm.api_key", KEY, "llm")])
        yield owner


HELLO = httpx.Response(200, json={"choices": [{"message": {"content": "مرحبا"}}], "model": "glm-5"})
TEST = ("/api/settings/test-model", {"base_url": MODELS, "api_key": KEY, "model": "glm-5"})
COMPARE = ("/api/settings/models/compare", {"prompt": "قل مرحبا", "models": ["glm-5"], "temperature": 0.7, "max_tokens": 64})


def _refusal(status: int, words: str) -> httpx.Response:
    return httpx.Response(status, json={"error": {"message": words}})


@pytest.mark.parametrize(("failure", "why"), [
    (_refusal(401, f"Incorrect API key provided: {KEY}."), "refused the key (HTTP 401): Incorrect API key provided: <redacted>."),
    (_refusal(400, "Unsupported parameter: 'max_tokens'. Use 'max_completion_tokens' instead."), "Use 'max_completion_tokens' instead."),
    (_refusal(403, "Your organization must be verified."), "refused the request (HTTP 403): Your organization must be verified."),
    (_refusal(400, f"password={KEY[::-1]} in C:/srv/a.py"), "refused the request (HTTP 400): <redacted> in <redacted>"),
    (httpx.Response(500, text="Traceback: C:/srv/router.py"), "failed to answer (HTTP 500)."),
    (httpx.Response(404, text="<html>nginx</html>"), "the address is wrong (HTTP 404)."),
    (httpx.LocalProtocolError(f"Illegal header value b'Bearer {KEY} '"), "failed (LocalProtocolError)."),
    (httpx.ReadTimeout(f"no answer for Bearer {KEY}"), "failed (ReadTimeout)."),
    (httpx.ConnectError("[Errno 11001] getaddrinfo failed for db.internal"), f"could not be reached: {MODELS}"),
    (httpx.Response(200, text="<html>Sign in</html>"), "failed (JSONDecodeError)."),
    (httpx.Response(200, json={"choices": []}), "failed (IndexError)."),
], ids=["key", "parameter", "organisation", "another key", "trace", "web page", "header", "late", "no way", "sign-in", "empty"])
@pytest.mark.parametrize("path_and_body", [TEST, COMPARE], ids=["test", "compare"])
async def test_a_failed_model_test_says_why_without_the_key_or_the_inside(page, caplog, path_and_body, failure, why) -> None:
    caplog.set_level(logging.DEBUG, logger="kazma_ui.settings")
    page.answer = failure
    answer = await page.post(path_and_body[0], json=path_and_body[1])
    said = answer.json()[0] if path_and_body is COMPARE else answer.json()
    assert answer.status_code == 200 and said["error"].endswith(why) and not said.get("success"), said
    assert KEY not in answer.text and KEY not in caplog.text, "the key is on the page or in the log"


async def test_the_models_answer_and_one_that_fails_hides_no_other(page) -> None:
    page.answer = HELLO
    assert (await page.post(TEST[0], json=TEST[1])).json() == {"success": True, "response": "مرحبا", "model": "glm-5"}
    page.answer = lambda request: httpx.Response(404) if b"gone" in request.content else HELLO
    first, gone, last = (await page.post(COMPARE[0], json={**COMPARE[1], "models": ["glm-5", "gone", "qwen"]})).json()
    assert first["response"] == last["response"] == "مرحبا" and "no such model" in gone["error"]
    for request in page.asked:
        assert str(request.url) == f"{MODELS}/chat/completions" and request.headers["authorization"] == f"Bearer {KEY}"


INSIDE = f"GET https://layla:{KEY}@proxy/?password={KEY} for C:/Users/layla/knowledge.db"


@pytest.mark.parametrize(("failure", "why"), [
    (AcquisitionError(FetchErrorCode.ROBOTS, f"robots.txt says no: {INSIDE}"), "robots.txt says no"),
    (sqlite3.OperationalError(f"cannot open: {INSIDE}"), "OperationalError: cannot open"),
])
async def test_the_crawl_check_asks_the_saved_page_and_says_why_it_failed(page, monkeypatch, caplog, failure, why) -> None:
    crawl, alerts = AsyncMock(side_effect=failure), []
    monkeypatch.setattr(knowledge_ingest, "_prepare_ingest_site", crawl)
    monkeypatch.setattr(canary, "_render_leg", AsyncMock(return_value=("failed", f"the browser was refused: {INSIDE}")))
    monkeypatch.setattr("kazma_core.observability.ops_alerts.alert", lambda *said, **_more: alerts.append(said))
    saved = {"enabled": True, "url": f"https://example.com/دليل?sig={KEY}", "marker": "الدليل"}
    kept = (await page.put("/api/settings/acquisition/canary", json=saved)).json()
    outcome = (await page.post("/api/settings/acquisition/canary/run")).json()
    assert crawl.await_args.args[1] == kept["url"] == saved["url"] and outcome["ok"] is False
    assert why in outcome["reason"] and "the browser was refused" in outcome["reason"]
    assert [said[0] for said in alerts] == ["acquisition.canary_failed"] and "https://example.com/دليل and" in alerts[0][2]
    shown = (await page.get("/api/settings/acquisition/canary")).json()
    assert shown["state"] == outcome and shown["settings"] == kept
    told = str((outcome, alerts, [line.getMessage() for line in caplog.records]))
    assert KEY not in told and "layla" not in told, told


async def test_a_tool_is_tested_only_with_the_owners_yes_and_its_failure_shows_no_key(page, monkeypatch, tmp_path) -> None:
    (folder := tmp_path / "workspace").mkdir()
    monkeypatch.setattr("kazma_core.workspace.binding._WORKSPACE_ROOT", folder)
    monkeypatch.setenv("KAZMA_WORKSPACE", str(folder))
    safety = SimpleNamespace(enabled=True, is_danger_tool=lambda name: name == "file_write", check=AsyncMock(return_value=False))
    monkeypatch.setattr("kazma_core.swarm.safety.get_safety", lambda: safety)
    form = {"arguments": {"path": "رسالة.txt", "content": "x"}}
    refused = (await page.post("/api/settings/tools/file_write/test", json=form)).json()
    assert refused["is_error"] and not list(folder.iterdir()), refused
    safety.check.assert_awaited_once()

    failure = f"cannot sign in to C:/srv/mail.db password={KEY}"
    for broken in (AsyncMock(side_effect=RuntimeError(failure)),
                   AsyncMock(return_value={"content": f"Error: Tool 'mail' failed: {failure}", "is_error": True})):
        monkeypatch.setattr(LocalToolRegistry, "execute", broken)
        said = await page.post("/api/settings/tools/mail/test", json=form)
        assert said.json()["is_error"] is True and KEY not in said.text, said.text


@pytest.mark.parametrize(("path", "body"), [
    TEST, COMPARE, ("/api/settings/proxy/test", None), ("/api/settings/acquisition/canary/run", None),
    ("/api/settings/tools/file_read/test", {"arguments": {"path": "a.txt"}}),
])
async def test_only_the_owner_makes_kazma_ask(page, monkeypatch, path, body) -> None:
    run = AsyncMock(return_value={"content": "", "is_error": False})
    monkeypatch.setattr(LocalToolRegistry, "execute", run)
    monkeypatch.setattr(canary, "run_canary", run)
    assert (await page.as_member("POST", path, json=body)).status_code == 403
    assert not page.asked and not run.await_count
