"""An outage is not an empty search. A chat page gets one deadline."""
from __future__ import annotations

import asyncio
import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from kazma_core.playwright_loop import run_in_browser_loop
from kazma_core.web_acquire import browser, search_http
from tests.test_read_refusal import SITE, ladder as ladder

ws = importlib.import_module("kazma_core.tools.web_search")
ru = importlib.import_module("kazma_core.tools.read_url")


@pytest.mark.parametrize("query", ["solar panels", "ألواح شمسية"])
@pytest.mark.parametrize("reply", ["offline", "empty", "pause", "mixed"])
async def test_search_receipts(monkeypatch, query, reply):
    def service(backend, *args, **kwargs):
        if backend == "bing" and reply in ("pause", "mixed"):
            raise search_http.SearchCooldown(60)
        empty = backend == "searxng" and reply in ("empty", "mixed")
        return dict(status="ok" if empty else "error", results=[], reached=empty, detail="")

    monkeypatch.setattr(ws, "_searxng_cache", {})
    monkeypatch.setattr(ws, "_searxng_candidate_bases", lambda: ["http://localhost:8088"])
    monkeypatch.setattr(ws, "tavily_key", lambda: "")
    monkeypatch.setattr(search_http, "run_http_search", service)
    monkeypatch.setattr("kazma_core.proxy.client.get_active_proxy_url", lambda: None)
    answer = await ws.web_search(query)
    assert answer.startswith("Error:") == (reply != "empty")
    assert ("Rephrase" in answer) == ("صياغة" in answer) == (reply in ("empty", "mixed"))
    if reply == "offline":
        assert "reach any search service" in answer and "تعذّر الاتصال" in answer
        assert "try again later" in answer and "لاحقًا" in answer
    elif reply == "empty":
        assert answer.startswith("No web results") and "لا توجد نتائج" in answer
    else:
        assert "after the pause" in answer and "بعد انتهاء المهلة" in answer


@pytest.mark.parametrize("configured,limit", [(None, 30), ("2", 2)])
async def test_chat_deadline_joins_the_render(ladder, monkeypatch, configured, limit):
    # Advance the outer timer only once the browser has an open page.
    if configured:
        monkeypatch.setenv("KAZMA_FETCH_DEADLINE_SECONDS", configured)
    else:
        monkeypatch.delenv("KAZMA_FETCH_DEADLINE_SECONDS", raising=False)
    loop = asyncio.get_running_loop()
    timers, renders = [], []

    def timeout(seconds):
        timer = asyncio.timeout(seconds)
        timers.append((seconds, timer))
        return timer

    async def hang(*args, **kwargs):
        renders.append(asyncio.current_task())
        loop.call_soon_threadsafe(timers[0][1].reschedule, 0)
        await asyncio.Event().wait()

    page = AsyncMock()
    page.goto.side_effect = hang
    broker = AsyncMock()
    owner = browser.BrowserJob()
    owner.context = SimpleNamespace(new_page=AsyncMock(return_value=page))
    monkeypatch.setattr(owner, "_start_impl", AsyncMock())
    monkeypatch.setattr(browser, "BrowserNetwork", lambda *a, **kw: broker)
    monkeypatch.setattr(ru, "asyncio", SimpleNamespace(
        timeout=timeout, to_thread=asyncio.to_thread, get_running_loop=asyncio.get_running_loop))

    async def render(url):
        await run_in_browser_loop(browser._render_once(owner, url, challenge=None, profile="generic"))

    monkeypatch.setattr(ru, "_fetch_with_playwright", render)
    monkeypatch.setattr(ru, "_hosted_recovery", hosted := AsyncMock())
    answer = await ru.read_url(SITE + "article?private=omitme")
    assert renders and renders[0].done()
    page.close.assert_awaited_once()
    broker.aclose.assert_awaited_once()
    hosted.assert_not_awaited()
    assert [seconds for seconds, _ in timers] == [limit]
    assert answer.startswith("Error:") and SITE + "article" in answer and "omitme" not in answer
    assert "refused" in answer and "رفض" in answer
    assert "again now" in answer and "الآن" in answer


@pytest.mark.parametrize("reader", ["plain", "browser"])
@pytest.mark.parametrize("purpose,status,whole,silent", [
    ("chat", 403, 30, 10), ("chat", 200, 90, 10), ("research", 403, 90, 30)])
async def test_only_a_silent_site_gets_the_short_limit(ladder, monkeypatch, purpose, status, whole, silent, reader):
    """A page that has begun to arrive keeps the whole limit, and a plain
    reader left hanging leaves the browser its turn."""
    from kazma_core.proxy import client
    from tests.test_read_refusal import page

    monkeypatch.delenv("KAZMA_FETCH_DEADLINE_SECONDS", raising=False)
    timers, loop = [], asyncio.get_running_loop()

    def timeout(seconds):
        timers.append((loop.time(), asyncio.timeout(seconds)))
        return timers[-1][1]

    async def answers(*args, observe_response, **kwargs):
        found = page(status, '{"a":1}', **{"content-type": "application/json"})
        observe_response(found[0])
        await limits()
        return found

    async def limits():
        await asyncio.sleep(0)
        began, timer = timers[0]
        ends.append(timer.when() - began)

    async def renders(url):
        async def document():  # the browser works in its own loop, in another thread
            with ru.AttemptSpan("httpx", url) as attempt:
                attempt.response(status, final_url=url)

        await run_in_browser_loop(document())
        await limits()

    ends: list[float] = []
    ladder[0].side_effect = answers if reader == "plain" else httpx.ReadTimeout("silent")
    if reader == "browser":
        ladder[1].side_effect = renders
    monkeypatch.setattr(ru, "asyncio", SimpleNamespace(
        timeout=timeout, to_thread=asyncio.to_thread, get_running_loop=asyncio.get_running_loop))
    await ru.fetch_result(SITE + "begun", purpose=purpose)
    assert ends[0] == pytest.approx(whole, abs=1)
    assert client.get_scraping_client.call_args.kwargs["timeout"] == silent


async def test_stalled_http_names_the_page(ladder, monkeypatch):
    async def silent(*args, **kwargs):
        await asyncio.Event().wait()

    ladder[0].side_effect = silent
    monkeypatch.setenv("KAZMA_FETCH_DEADLINE_SECONDS", "1")
    result = await ru.fetch_result(SITE + "slow", purpose="chat")
    assert result.error_code == ru.FetchErrorCode.DEADLINE and result.transient
    assert SITE + "slow" in result.error and "did not respond" in result.error and "لم تستجب" in result.error
    assert not ladder[1].called and result.attempts[-1].outcome == "cancelled"


@pytest.mark.parametrize("failure", [None, TimeoutError(), ConnectionError()])
async def test_early_failure_names_the_page_in_both_languages(ladder, failure):
    if failure:
        ladder[0].side_effect = failure
        ladder[1].side_effect = None
        ladder[1].return_value = None
    answer = await ru.read_url(SITE + "story")
    assert answer.startswith("Error:") and SITE + "story" in answer
    assert "another source" in answer and "مصدرًا آخر" in answer


def test_unrelated_hits_are_not_an_outage():
    answer = ws._format_empty("Kuwait", ["bing:unrelated", "wikipedia:error"])
    assert answer.startswith("No web results") and "لا توجد نتائج" in answer
