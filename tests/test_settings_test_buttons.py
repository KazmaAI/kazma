"""Settings' tests of a connection: a model, models side by side, the scraping proxy, the daily crawl check, a tool.

What can go wrong for the owner: the answer to a test shows his key or the inside of a failure, or hides why it
failed; a test asks an address inside his network, or goes out for somebody who is not the admin; the test of a tool
writes without his yes. Nothing goes out here: every client Kazma builds is answered by the test.
"""

from __future__ import annotations

import logging
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import quote

import httpx
import pytest
from kazma_core.agent.tool_registry import LocalToolRegistry
from kazma_core.config_store import get_config_store
from kazma_core.stores import knowledge_ingest
from kazma_core.web_acquire import canary, crawl_jobs
from kazma_core.web_acquire.endpoint_transport import EndpointAsyncTransport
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

        def offline(**options):
            return real(base_url=options.get("base_url", ""), headers=options.get("headers"),
                        transport=httpx.MockTransport(reply))

        monkeypatch.setattr(httpx, "AsyncClient", offline)
        monkeypatch.setattr("kazma_core.model_registry.ModelRegistry._default_provider_entries", lambda self: [])
        monkeypatch.setattr("kazma_core.llm_provider.LLMProvider._egress_target", lambda self: None)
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
    # The chat client classifies malformed successes before returning a response.
    if path_and_body is COMPARE and isinstance(failure, httpx.Response) and failure.status_code == 200:
        why = "The provider answered, but not with a model answer."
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


async def test_the_checked_address_is_named_without_its_login_and_fragment(page, monkeypatch) -> None:
    alerts, name = [], KEY.replace("-", "")
    page_with_login = f"https://{name}@example.com/feed#{KEY}"
    monkeypatch.setattr(canary, "_render_leg", AsyncMock(return_value=("skipped", "no browser")))
    monkeypatch.setattr("kazma_core.observability.ops_alerts.alert", lambda *said, **_more: alerts.append(said))
    monkeypatch.setattr(knowledge_ingest, "_prepare_ingest_site", AsyncMock(side_effect=AcquisitionError(
        FetchErrorCode.ROBOTS, f"robots.txt of https://{name}@example.com/feed says no")))
    await page.put("/api/settings/acquisition/canary", json={"enabled": True, "url": page_with_login, "marker": "x"})
    told = (await page.post("/api/settings/acquisition/canary/run")).json()
    assert told["url"].endswith("example.com/feed") and "says no" in told["reason"], told
    assert name not in str((told, alerts)) and KEY not in str((told, alerts)), told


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


async def test_the_proxy_test_uses_the_saved_proxy_and_never_shows_its_password(page, monkeypatch) -> None:
    routes = []
    monkeypatch.setattr(EndpointAsyncTransport, "__init__", lambda _self, **options: routes.append(options["proxy"]))
    form = {"provider": "anyip", "username": "layla", "password": KEY, "host": "portal.anyip.io", "port": "1080"}
    assert (await page.put("/api/settings/proxy", json=form)).status_code == 200
    page.answer = httpx.Response(200, text="203.0.113.9")
    assert (await page.post("/api/settings/proxy/test")).json() == {"success": True, "exit_ip": "203.0.113.9"}
    assert KEY in routes[0] and str(page.asked[0].url) == "https://api.ipify.org"
    page.answer = httpx.ProxyError(f"407 Proxy Authentication Required for {routes[0]}")
    failed = await page.post("/api/settings/proxy/test")
    assert failed.json()["success"] is False and "407" in failed.text and KEY not in failed.text
    assert KEY not in (await page.get("/api/settings/proxy")).text
    monkeypatch.setenv("KAZMA_ACQUISITION_MODE", "local_only")
    page.asked.clear()
    assert (await page.post("/api/settings/proxy/test")).json()["error"] == "proxy_not_allowed" and not page.asked


@pytest.mark.parametrize(("changed", "why"), [
    ({"base_url": "http://169.254.169.254/latest"}, "Blocked"),
    ({"base_url": "http://10.0.0.5:8000/v1"}, "Blocked"),
    ({"base_url": "file:///etc/passwd"}, "Blocked"),
    ({"base_url": ""}, "Invalid URL"),
    ({"model": "whisper-1"}, "speech model"),
])
async def test_a_model_is_not_tested_inside_the_network_or_as_what_it_is_not(page, changed, why) -> None:
    said = (await page.post(TEST[0], json={**TEST[1], **changed})).json()
    assert said["success"] is False and why in said["error"] and not page.asked, said


PLAIN = "/".join(("3f9a8b7c", "6d5e4f3a+2b1c", "0d9e=="))  # a key no pattern knows, and another text in an address
WHY = "The model takes no picture."


async def test_compare_logs_one_safe_traceback(page, caplog):
    get_config_store().set("llm.api_key", PLAIN, category="llm")
    page.answer = RuntimeError(f"Region unavailable\r\n{PLAIN} {quote(PLAIN, safe='')} password=hiddenword")
    await page.post(COMPARE[0], json=COMPARE[1])
    line, = [r.getMessage() for r in caplog.records if r.name == "kazma_core.llm_provider" and r.levelno == logging.ERROR]
    assert "Traceback" in line and "RuntimeError: Region unavailable" in line and len(line.splitlines()) == 1
    assert all(value not in caplog.text for value in (PLAIN, quote(PLAIN, safe=""), "hiddenword"))


def _refused_twice() -> Exception:
    """A failure whose cause holds the key in every place a client keeps it."""
    asked = httpx.Request("POST", f"{MODELS}?key={PLAIN}", headers={"authorization": f"Bearer {PLAIN}"})
    failure = RuntimeError(f"line one\nkey: {PLAIN}")
    failure.__cause__ = httpx.HTTPStatusError(f"401 for {asked.url}", request=asked, response=httpx.Response(401, text=PLAIN))
    return failure


@pytest.mark.parametrize("path_and_body", [TEST, COMPARE], ids=["test", "compare"])
@pytest.mark.parametrize(("failure", "why"), [
    (httpx.Response(400, json={"error": f"{WHY} {PLAIN}"}), f"{WHY} <redacted>"),
    (httpx.Response(400, json={"message": f"{WHY}\nkey {quote(PLAIN, safe='')}"}), f"{WHY} key <redacted>"),
    (httpx.Response(422, json={"detail": [{"msg": WHY, "input": PLAIN}]}), WHY),
    (httpx.Response(400, json=[{"error": {"message": WHY, "status": "INVALID_ARGUMENT"}}]), f"(HTTP 400): {WHY}"),
    (httpx.Response(400, text=f"{WHY} {PLAIN}"), f"{WHY} <redacted>"),
    (_refusal(400, f"{WHY} " + "كلمة " * 5000 + PLAIN), WHY),
    (httpx.Response(400, text="[" * 200_000), "refused the request (HTTP 400)"),
    (httpx.Response(302, headers={"location": f"https://login.example/?key={PLAIN}"}), "302"),
    (httpx.Response(200, json=[PLAIN]), "failed"), (httpx.Response(200, content=b"\xff" + PLAIN.encode()), "failed"),
    (UnicodeEncodeError("ascii", PLAIN, 0, 1, PLAIN), "failed"), (_refused_twice(), "HTTP 401"),
], ids=["a word", "a message", "a detail", "google", "plain text", "long", "nested", "sent on", "a list", "bytes", "arabic key", "a cause"])
async def test_no_shape_of_a_refusal_shows_the_key_or_hides_the_reason(page, caplog, path_and_body, failure, why) -> None:
    caplog.set_level(logging.DEBUG, logger="kazma_ui.settings")
    get_config_store().set("llm.api_key", PLAIN, category="llm")
    page.answer = failure
    answer = await page.post(path_and_body[0], json={**path_and_body[1], "api_key": PLAIN})
    said = (answer.json()[0] if path_and_body is COMPARE else answer.json())["error"]
    if path_and_body is COMPARE and isinstance(failure, httpx.Response) and failure.status_code == 200:
        why = "The provider answered, but not with a model answer."
    assert answer.status_code == 200 and why in said and len(said) < 400, said
    for form in (PLAIN, quote(PLAIN, safe="")):
        assert form not in said and form not in caplog.text, "the key is on the page or in the log"


@pytest.mark.parametrize("path_and_body", [TEST, COMPARE], ids=["test", "compare"])
async def test_a_key_pasted_with_a_space_or_a_line_break_is_known_again(page, path_and_body) -> None:
    pasted = f" {PLAIN}\n"
    get_config_store().set("llm.api_key", pasted, category="llm")
    page.answer = _refusal(401, f"Incorrect API key provided: {PLAIN}")
    answer = (await page.post(path_and_body[0], json={**path_and_body[1], "api_key": pasted})).json()
    said = (answer[0] if path_and_body is COMPARE else answer)["error"]
    assert said.endswith("provided: <redacted>"), said


async def test_an_address_out_of_reach_is_named_without_its_password_and_query(page) -> None:
    get_config_store().set("llm.base_url", f"https://layla:{PLAIN[:8]}@93.184.216.34/v1?sig={KEY}", category="llm")
    page.answer = httpx.ConnectError("no way")
    [said] = (await page.post(COMPARE[0], json=COMPARE[1])).json()
    assert said["error"].endswith(f"could not be reached: {MODELS}"), said


async def _asks_nothing(*_page, **_options):
    """A crawl that has ended, and asked nothing outside."""
    for update in ():
        yield update


async def test_a_failed_page_and_a_reason_kept_from_before_show_no_key(page, monkeypatch) -> None:
    """The crawl's own record of the page, and what an older Kazma kept: both go to an alert."""
    alerts = []
    monkeypatch.setattr("kazma_core.observability.ops_alerts.alert", lambda *said, **_more: alerts.append(said))
    monkeypatch.setattr(canary, "_render_leg", AsyncMock(return_value=("skipped", f"no browser: {INSIDE}")))
    record = {"acquisition": {"status": "failed"}, "pages": [{"url": "x", "outcome": "failed", "reason": f"HTTP 403 {INSIDE}"}]}
    monkeypatch.setattr(knowledge_ingest, "_prepare_ingest_site", AsyncMock(return_value=[MagicMock()]))
    monkeypatch.setattr(knowledge_ingest, "ingest_site", _asks_nothing)
    monkeypatch.setattr(crawl_jobs, "projection", lambda _job: record)
    failed = (await page.post("/api/settings/acquisition/canary/run")).json()
    assert failed["ok"] is False and "failed: HTTP 403" in failed["reason"], failed
    get_config_store().set(canary._STATE_KEY, {**failed, "reason": f"an older one: {INSIDE}"}, category="acquisition")
    monkeypatch.setattr(canary, "_judge", lambda *_seen: "")
    passed = (await page.post("/api/settings/acquisition/canary/run")).json()
    assert passed["ok"] is True and [said[0] for said in alerts] == ["acquisition.canary_failed", "acquisition.canary_recovered"]
    told = str((failed, passed, alerts))
    assert "an older one" in told and KEY not in told and "layla" not in told, told


async def test_an_address_that_is_none_fails_its_models_and_not_the_page(page) -> None:
    get_config_store().set("llm.base_url", "http://[bad/v1", category="llm")
    page.answer = httpx.ConnectError("no way")
    answer = await page.post(COMPARE[0], json=COMPARE[1])
    assert answer.status_code == 200 and "could not be reached" in answer.json()[0]["error"], answer.text
