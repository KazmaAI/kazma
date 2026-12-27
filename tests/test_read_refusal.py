"""Refusal memory for model reads. All network and browser steps are fake."""
from __future__ import annotations

import asyncio
import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from kazma_core.web_acquire.result import FetchErrorCode, FetchResult

from tests.test_crawl_resume_keeps_its_budget import journal as journal, scripted as scripted

ru = importlib.import_module("kazma_core.tools.read_url")
SITE = "https://shop.example/"


def _response(status, **kwargs):
    peer = SimpleNamespace(get_extra_info=lambda name: ("93.184.216.34", 443))
    return httpx.Response(status, extensions={"network_stream": peer}, **kwargs)


@pytest.fixture
def ladder(monkeypatch):
    ru.clear_url_cache()
    monkeypatch.setattr(ru.dns_worker, "validate_public_url", AsyncMock(return_value=("93.184.216.34",)))
    monkeypatch.setattr("kazma_core.proxy.client.get_active_proxy_url", lambda: None)
    monkeypatch.setattr("kazma_core.proxy.client.get_scraping_client", MagicMock())
    monkeypatch.setattr("kazma_core.web_acquire.robots.require_robots", AsyncMock())
    monkeypatch.setattr(ru, "parse_document", AsyncMock(return_value={"login": False}))
    monkeypatch.setenv("KAZMA_ACQUISITION_MODE", "local_only")
    plain = AsyncMock(return_value=(_response(403), "<html>Just a moment...</html>", False))

    async def refuse(url):
        with ru.AttemptSpan("chromium", url) as attempt:
            attempt.response(403)
            ru.active_trace.get().browser_source = FetchResult(
                ok=False, url=url, http_status=403, error_code=FetchErrorCode.CHALLENGE)

    browser = AsyncMock(side_effect=refuse)
    monkeypatch.setattr("kazma_core.web_acquire.http.read_capped", plain)
    monkeypatch.setattr(ru, "_fetch_with_playwright", browser)
    yield plain, browser
    ru.clear_url_cache()


@pytest.mark.asyncio
async def test_one_plain_one_browser(ladder, monkeypatch):
    plain, browser = ladder
    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep)
    result = await ru.fetch_result(SITE, purpose="chat")
    assert result.error_code == FetchErrorCode.CHALLENGE, result.error
    assert plain.await_count == 1
    browser.assert_awaited_once()
    sleep.assert_not_awaited()
    assert "automated readers" in result.error and "HTTP 403" in result.error
    assert "browser was refused" in result.error and "Chromium" not in result.error
    assert "another source" in result.error
    assert [a.http_status for a in result.attempts] == [403, 403]
    assert result.notice().startswith("[Acquisition:")


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 503])
async def test_transient_retries(ladder, monkeypatch, status):
    plain, browser = ladder
    plain.return_value = _response(status), "<html>cf-browser-verification</html>", False
    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep)
    await ru.fetch_result(SITE)
    assert plain.await_count == 4
    assert sleep.await_count == 3
    assert not ru._refusals


@pytest.mark.asyncio
async def test_addresses_and_expiry(ladder, monkeypatch):
    plain, browser = ladder

    now = 100
    monkeypatch.setattr(ru, "time", SimpleNamespace(**{**vars(ru.time), "monotonic": lambda: now}))
    await ru.read_url(SITE + "a")
    hit = await ru.fetch_result(SITE + "a#top", purpose="research_save")
    assert not hit.attempts and "Earlier refusal" in hit.error and "UTC" in hit.error
    assert "Earlier refusal" in await ru.read_url_to_file(SITE + "a")
    assert plain.await_count == 1
    await ru.fetch_result(SITE + "b")
    assert plain.await_count == 2
    now += 1799
    assert "Earlier refusal" in await ru.read_url(SITE + "c")
    assert plain.await_count == 2
    now += 1
    await ru.read_url(SITE + "c")
    assert plain.await_count == 3


@pytest.mark.asyncio
async def test_read_resets_and_cached_page_still_served(ladder):
    plain, browser = ladder
    blocked = plain.return_value
    await ru.read_url(SITE + "admin")
    plain.return_value = _response(200, headers={"content-type": "application/json"}), '{"a":1}', False
    assert (await ru.fetch_result(SITE + "open")).page_ok
    plain.return_value = blocked
    await ru.read_url(SITE + "b")
    await ru.read_url(SITE + "c")
    assert plain.await_count == 4
    assert (await ru.fetch_result(SITE + "open")).cache_hit
    assert "Earlier refusal" in await ru.read_url(SITE + "d")


@pytest.mark.asyncio
async def test_crawl_resume_and_manual_kb_ignore_refusals(ladder):
    plain, browser = ladder
    await asyncio.gather(ru.read_url(SITE + "a"), ru.read_url(SITE + "b"))
    assert "Earlier refusal" in await ru.read_url(SITE + "c")
    for purpose in ("kb", "kb_discovery", "crawl", "kb", "crawl"):
        await ru.fetch_result(SITE + "a", purpose=purpose, scope_check=lambda url: True)
    assert plain.await_count == 7


@pytest.mark.asyncio
async def test_missing_browser_and_timeout(ladder):
    plain, browser = ladder

    async def fail(url):
        ru.active_trace.get().browser_source = FetchResult(ok=False, url=url, error_code=code)

    browser.side_effect = fail
    code = FetchErrorCode.TIMEOUT
    assert "install chromium" not in await ru.read_url(SITE)
    code = FetchErrorCode.UNAVAILABLE
    assert "playwright install chromium" in await ru.read_url(SITE)
    hit = await ru.read_url(SITE)
    assert "Earlier refusal" in hit and "could not run" in hit
    assert plain.await_count == 2


@pytest.mark.asyncio
async def test_hosted_once_per_address(ladder, monkeypatch):
    plain, browser = ladder
    monkeypatch.setenv("KAZMA_ACQUISITION_MODE", "local_first_with_remote_fallback")
    monkeypatch.setenv("KAZMA_ACQUISITION_REMOTE_PROVIDERS", "firecrawl")
    monkeypatch.setenv("KAZMA_FETCH_BACKEND", "firecrawl")
    hosted = AsyncMock(return_value=None)
    monkeypatch.setattr(ru, "_try_firecrawl", hosted)
    for path in "aabbcc":
        await ru.read_url(SITE + path)
    assert hosted.await_count == 3
    assert plain.await_count == browser.await_count == 2


def test_bounded_table(ladder):
    for i in range(ru._REFUSAL_LIMIT + 3):
        ru._refusal(ru._read_key(f"https://shop{i}.example/"), message="blocked")
    assert len(ru._refusals) == ru._REFUSAL_LIMIT
    assert not ru._refusal(ru._read_key("https://shop0.example/"))


@pytest.mark.parametrize("deadline, phrase", [(112.2, "13 seconds"), (None, "no scheduled end")])
def test_wait_message(monkeypatch, deadline, phrase):
    from kazma_core.web_acquire import origin_state as state

    monkeypatch.setattr(state, "mutate", lambda name, change: change({}))
    monkeypatch.setattr(state, "_row", lambda *a: {"waiting": {"token": []}, "cooldown": deadline})
    monkeypatch.setattr(state, "checked_clock", lambda row: 100)
    with pytest.raises(ru.AcquisitionError) as caught:
        state.start(("https", "shop.example", 443), "token", 0)
    assert caught.value.code == FetchErrorCode.THROTTLED
    assert "shop.example asked Kazma to wait" in str(caught.value)
    assert phrase in str(caught.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("status, body", [(403, ""), (403, "x" * 2000),
                                          (200, "<html><body>Checking your browser cloudflare</body></html>")])
async def test_refusal_shapes(ladder, status, body):
    plain, browser = ladder
    plain.return_value = _response(status), body, False
    await ru.read_url(SITE)
    assert "Earlier refusal" in await ru.read_url(SITE)
    assert plain.await_count == browser.await_count == 1


@pytest.mark.asyncio
async def test_knowledge_resume_dispatches_on_closed_origin(ladder, monkeypatch, journal, scripted):
    from kazma_core.stores import knowledge_ingest as ki
    from kazma_core.web_acquire import fetch_text
    from tests.test_crawl_resume_keeps_its_budget import _refused, _run_until, _script

    # Keep the scripted discovery and journal, but exercise the real read ladder.
    monkeypatch.setattr(ki, "_web_fetch_text", fetch_text)
    urls = _script(scripted, [_refused] * 3)
    plain, _ = ladder
    await ru.read_url(urls[0])
    await ru.read_url(urls[1])
    assert "Earlier refusal" in await ru.read_url(urls[2])
    plain.reset_mock()
    row = await _run_until("closed", stop_at=urls[1])
    assert row["status"] == "interrupted"
    assert [call.args[1] for call in plain.await_args_list] == urls[:1]
    plain.reset_mock()
    await _run_until("closed", resume=True)
    assert [call.args[1] for call in plain.await_args_list] == urls[1:]
