"""Refusal memory for model reads. All network and browser steps are fake."""
from __future__ import annotations

import asyncio
import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from kazma_core.spaces.scope import as_if_enforced, bind_scope
from kazma_core.web_acquire import resources, robots
from kazma_core.web_acquire.result import BrowserLaunchRefused, FetchErrorCode as Code, FetchResult

from tests.test_crawl_resume_keeps_its_budget import journal as journal, scripted as scripted

ru = importlib.import_module("kazma_core.tools.read_url")
SITE = "https://shop.example/"

def page(status=403, body="<html>Just a moment...</html>", **headers):
    peer = SimpleNamespace(get_extra_info=lambda name: ("93.184.216.34", 443))
    return httpx.Response(status, extensions={"network_stream": peer}, headers=headers), body, False

@pytest.fixture
def ladder(monkeypatch):
    ru.clear_url_cache()
    monkeypatch.setattr(ru.dns_worker, "validate_public_url", AsyncMock(return_value=("93.184.216.34",)))
    monkeypatch.setattr("kazma_core.proxy.client.get_active_proxy_url", lambda: None)
    monkeypatch.setattr("kazma_core.proxy.client.get_scraping_client", MagicMock())
    monkeypatch.setattr("kazma_core.web_acquire.robots.require_robots", AsyncMock())
    monkeypatch.setattr(ru, "parse_document", AsyncMock(return_value={"login": False}))
    monkeypatch.setenv("KAZMA_ACQUISITION_MODE", "local_only")
    plain = AsyncMock(return_value=page())

    async def refuse(url):
        with ru.AttemptSpan("chromium", url) as attempt:
            attempt.response(403)
            ru.active_trace.get().browser_source = FetchResult(
                ok=False, url=url, http_status=403, error_code=Code.CHALLENGE)

    browser = AsyncMock(side_effect=refuse)
    monkeypatch.setattr("kazma_core.web_acquire.http.read_capped", plain)
    monkeypatch.setattr(ru, "_fetch_with_playwright", browser)
    yield plain, browser
    ru.clear_url_cache()

OPEN = page(200, '{"a":1}', **{"content-type": "application/json"})
read = ru.fetch_result

@pytest.mark.parametrize("status, body", [(403, ""), (403, "x"*2000), (403, "<html>Just a moment...</html>"),
    (200, "<html><body>Checking your browser cloudflare</body></html>"), (429, "cloudflare"), (503, "cloudflare")])
async def test_ladder(ladder, monkeypatch, status, body):
    plain, browser = ladder
    plain.return_value = page(status, body)
    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep)
    result = await read(SITE, purpose="chat")
    if status in (429, 503):
        assert (plain.await_count, sleep.await_count, len(ru._refusals)) == (4, 3, 0)
        return
    assert result.error_code == Code.CHALLENGE and result.notice().startswith("[Acquisition:")
    assert all(x in result.error for x in ("shop.example", "automated readers", f"HTTP {status}", "browser was refused", "another source"))
    assert "Chromium" not in result.error and [a.http_status for a in result.attempts] == [status, 403]
    assert "Earlier refusal" in await ru.read_url(SITE)
    assert plain.await_count == browser.await_count == 1 and not sleep.called

async def test_addresses_and_expiry(ladder, monkeypatch):
    plain, _ = ladder
    now = 100
    monkeypatch.setattr(ru, "time", SimpleNamespace(**{**vars(ru.time), "monotonic": lambda: now}))
    await ru.read_url(SITE + "a")
    hit = await read(SITE + "a#top", purpose="research_save")
    assert not hit.attempts and "Earlier refusal" in hit.error and "UTC" in hit.error
    assert "Earlier refusal" in await ru.read_url_to_file(SITE + "a") and plain.await_count == 1
    now += 60
    await read(SITE + "b")
    now += 1799
    assert "Earlier refusal" in await ru.read_url(SITE + "c") and plain.await_count == 2
    now += 1
    assert (await read(SITE + "c")).attempts and plain.await_count == 3

async def test_paths_and_cache(ladder):
    plain, _ = ladder
    plain.side_effect = [page(), page(), page(), OPEN, page(), page()]
    for path in ("a", "a/", "a?x=1"):
        assert (await read(SITE + path)).attempts
    assert (await read(SITE + "open")).page_ok
    assert not (await read(SITE + "a")).attempts
    for path in "bc":
        assert (await read(SITE + path)).attempts
    assert (await read(SITE + "open")).cache_hit and "Earlier refusal" in await ru.read_url(SITE + "d")
    assert plain.await_count == 6

@pytest.mark.parametrize("target", ["a", "c"])
async def test_redirect_stop(ladder, target):
    for path in ("ab" if target == "c" else "a"):
        await read(SITE+path)
    ladder[0].return_value = page(302, location=SITE+target)
    hit = await read("https://doi.org/a")
    assert "shop.example" in hit.error and len(hit.attempts) == 1

async def test_redirects(ladder):
    plain, _ = ladder
    link = "https://doi.org/"
    plain.side_effect = [page(302, location=SITE+"a"), page(), page(302, location="https://other.example/b"),
                         page(), OPEN, page(), page(302, location=SITE+"c")]
    await read(link+"a")
    await read(link+"b")
    assert (await read(link+"c")).page_ok
    assert not (await read(link+"a")).attempts and not (await read(SITE+"a")).attempts
    await read(SITE+"b")
    assert "shop.example" in (await read(link+"d")).error and plain.await_count == 7

@pytest.mark.parametrize("count", [2, 5])
async def test_spaces_and_queue(ladder, monkeypatch, count):
    plain, _ = ladder
    monkeypatch.setattr(resources, "acquisition_capacity", MagicMock(return_value=resources._CapacityPool("test", 1, 5)))
    with as_if_enforced(), bind_scope("ann", "ann"):
        await asyncio.gather(*(read(SITE + p) for p in "abcde"[:count]))
        assert plain.await_count == 2 and "Earlier refusal" in await ru.read_url(SITE+"c")
        for url in ("http://shop.example/a", "https://shop.example:444/a"):
            assert (await read(url)).attempts
        with bind_scope("bob", "bob"):
            assert (await read(SITE+"a")).attempts
    for purpose in ("kb", "kb_discovery", "crawl", "kb", "crawl"):
        with bind_scope("ann", "ann"):
            assert (await read(SITE+"a", purpose=purpose, scope_check=lambda url: True)).attempts
    assert plain.await_count == 10

@pytest.mark.parametrize("missing", [True, False])
async def test_browser_failure(ladder, missing):
    plain, browser = ladder
    browser.side_effect = ru.AcquisitionError(Code.TIMEOUT, "timeout")
    assert "install chromium" not in await ru.read_url(SITE)
    browser.side_effect = ru.AcquisitionError(Code.UNAVAILABLE, "Executable doesn't exist") if missing else BrowserLaunchRefused("isolation")
    assert ("playwright install chromium" in await ru.read_url(SITE)) == missing
    hit = await ru.read_url(SITE)
    assert "Earlier refusal" in hit and ("could not run" if missing else "may not run here") in hit
    assert plain.await_count == 2

async def test_empty_browser_hint(ladder):
    ladder[0].return_value = page(200, "", **{"content-type": "text/plain"})
    async def missing(url):
        ru.active_trace.get().browser_source = FetchResult(ok=False, url=url, error_code=Code.UNAVAILABLE,
                                                         error="No module named 'playwright.async_api'")
    ladder[1].side_effect = missing
    assert "playwright install chromium" in await ru.read_url(SITE)

@pytest.mark.parametrize("success", [True, False])
@pytest.mark.parametrize("save", [True, False])
async def test_hosted(ladder, monkeypatch, success, save):
    plain, browser = ladder
    monkeypatch.setenv("KAZMA_ACQUISITION_MODE", "local_first_with_remote_fallback")
    monkeypatch.setenv("KAZMA_ACQUISITION_REMOTE_PROVIDERS", "firecrawl")
    calls = []
    async def hosted(url):
        if not (robots.active_robots.get() and robots.active_robots.get().enforce()):
            with ru.AttemptSpan("firecrawl", url, remote=True) as attempt:
                calls.append(url)
                attempt.response(200 if success else 500)
                return "rescued" if success else None
    monkeypatch.setattr(ru, "_try_firecrawl", hosted)
    for path in "abc":
        if save:
            await read(SITE+path, purpose="research_save")
        for _ in range(2):
            assert (await read(SITE+path)).ok == success
    assert calls == [SITE+p for p in "abc"] and plain.await_count == browser.await_count == 2

def test_bounded_table(ladder):
    for i in range(ru._REFUSAL_LIMIT + 3):
        ru._refusal(ru._read_key(f"https://shop{i}.example/"), message="blocked")
    assert len(ru._refusals) == ru._REFUSAL_LIMIT
    assert not ru._refusal(ru._read_key("https://shop0.example/"))
    for i in range(70):
        ru._refusal(ru._read_key(SITE+str(i)), message="blocked")
    assert len(next(reversed(ru._refusals.values())).addresses) == 64

@pytest.mark.parametrize("deadline, phrase", [(112.2, "13 seconds"), (None, "no scheduled end")])
def test_wait_message(monkeypatch, deadline, phrase):
    from kazma_core.web_acquire import origin_state as state

    monkeypatch.setattr(state, "mutate", lambda name, change: change({}))
    monkeypatch.setattr(state, "_row", lambda *a: {"waiting": {"token": []}, "cooldown": deadline})
    monkeypatch.setattr(state, "checked_clock", lambda row: 100)
    with pytest.raises(ru.AcquisitionError) as caught:
        state.start(("https", "shop.example", 443), "token", 0)
    assert caught.value.code == Code.THROTTLED
    assert "shop.example asked Kazma to wait" in str(caught.value)
    assert phrase in str(caught.value)

async def test_knowledge_resume_dispatches_on_closed_origin(ladder, monkeypatch, journal, scripted):
    from kazma_core.stores import knowledge_ingest as ki
    from kazma_core.web_acquire import fetch_text
    from tests.test_crawl_resume_keeps_its_budget import _refused, _run_until, _script

    monkeypatch.setattr(ki, "_web_fetch_text", fetch_text)
    urls = _script(scripted, [_refused] * 3)
    plain, _ = ladder
    await asyncio.gather(*(ru.read_url(url) for url in urls[:2]))
    assert "Earlier refusal" in await ru.read_url(urls[2])
    assert (await _run_until("closed", stop_at=urls[1]))["status"] == "interrupted"
    assert plain.await_count == 3 and plain.await_args.args[1] == urls[0]
    await _run_until("closed", resume=True)
    assert [call.args[1] for call in plain.await_args_list[3:]] == urls[1:]

async def test_browser_fixture_has_no_http_origin(ladder, monkeypatch):
    result = FetchResult(ok=True, url=SITE, final_url="data:text/html,article", backend="chromium", text="article")
    monkeypatch.setattr(ru, "_fetch_full_text_impl", AsyncMock(return_value=result))
    assert (await read(SITE)).page_ok
