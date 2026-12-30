"""Actual isolated search entries under hostile HTTP, DNS and parser behavior."""
from __future__ import annotations

import asyncio
import importlib
import json
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from kazma_core.security import process_budget
from kazma_core.web_acquire import origin_state, resources, search_http, search_runtime
from kazma_core.web_acquire.result import AcquisitionError, FetchErrorCode


@pytest.fixture
def services(monkeypatch, tmp_path):
    monkeypatch.setattr("kazma_core.security.ssrf._resolve_host_ips", lambda host: ["127.0.0.1"])
    from kazma_core import config_store
    from kazma_core.web_acquire import origins

    store = config_store.ConfigStore(str(tmp_path / "settings.db"))
    monkeypatch.setattr(config_store, "get_config_store", lambda: store)
    monkeypatch.setattr(origins, "_SCHEDULER", origins._OriginScheduler(durable=True))
    ws = importlib.import_module("kazma_core.tools.web_search")
    bases = ["http://127.0.0.1:8088", "http://localhost:8088", "http://localhost:8080"]
    monkeypatch.setattr(ws, "_searxng_cache", {})
    monkeypatch.setenv("KAZMA_SEARXNG_URL", bases[0])
    store.set("search.searxng_url", bases[2])
    monkeypatch.setenv("KAZMA_ACQUISITION_MODE", "local_only")
    monkeypatch.setattr("kazma_core.proxy.client.get_active_proxy_url", lambda: None)
    calls, replies = [], []

    def worker(command, **kwargs):
        request = json.loads(kwargs["input"])
        calls.append((request["base"] or request["backend"], request["query"]))
        assert replies, "Unexpected search dispatch"
        reply = replies.pop(0)
        data = dict(status="ok", reached=True, results=[], detail="")
        if isinstance(reply, int):
            url = search_http._endpoint(request["backend"], request["base"])
            data.update(status="http", detail=str(reply),
                        origin_feedback=dict(url=url, status=reply, retry_after="120"))
        elif reply == "hit":
            data["results"] = [dict(title=request["query"], href="https://example.org", body="")]
        else:
            data.update(reply)
        return SimpleNamespace(returncode=0, stdout=json.dumps(data))

    monkeypatch.setattr(process_budget, "run_bounded", worker)
    yield ws, bases, calls, replies
    store.close()


@pytest.mark.parametrize("base,known", [("http://searxng:8080", None), ("http://192.168.1.20:8088", None),
                                        ("http://192.168.1.20:8088", "http://127.0.0.1:8088")])
def test_pause_skips_guesses(services, monkeypatch, base, known):
    from kazma_core.config_store import get_config_store
    ws, _, calls, replies = services
    get_config_store().set("search.searxng_url", "")
    monkeypatch.setenv("KAZMA_SEARXNG_URL", base)
    ws._searxng_cache["base"] = known  # a guess that answered before may be the same server
    replies.extend([429, "hit"])
    assert ws._run_search("Kuwait", 2)[2] == "bing"
    assert [name for name, _ in calls] == [known or base, "bing"]


def test_search_429_skips_alias_and_uses_second_address(services):
    ws, bases, calls, replies = services
    query = "تاريخ الكويت"
    replies.extend([429, "hit"])
    rows, attempts, winner = ws._run_search(query, 2)
    assert calls == [(bases[0], query), (bases[2], query)]
    assert winner == "searxng" and rows[0]["title"] == query
    assert "searxng:cooldown" in attempts[0] and "120" in attempts[0]
    assert attempts[-1].startswith("searxng:ok")


def test_503_then_saved_pause_across_searches(services, monkeypatch):
    from kazma_core.web_acquire import origins

    ws, bases, calls, replies = services
    from kazma_core.config_store import get_config_store
    get_config_store().set("search.searxng_url", "")
    replies.extend([503, "hit", "hit"])
    for _ in range(2):
        monkeypatch.setattr(origins, "_SCHEDULER", origins._OriginScheduler(durable=True))
        rows, attempts, winner = ws._run_search("Kuwait", 2)
        assert winner == "bing" and rows
        assert attempts[0].startswith("searxng:cooldown") and "seconds" in attempts[0]
    assert [name for name, _ in calls] == [bases[0], "bing", "bing"]
    assert not ws._searxng_cache.get("dead_until")


@pytest.mark.asyncio
async def test_every_service_paused(services, monkeypatch):
    from kazma_core.web_acquire import serp

    _, _, calls, replies = services
    monkeypatch.setenv("KAZMA_ACQUISITION_MODE", "local_first_with_remote_fallback")
    monkeypatch.setenv("KAZMA_ACQUISITION_REMOTE_PROVIDERS", "tavily")
    monkeypatch.setenv("KAZMA_TAVILY_API_KEY", "tvly-demo-fixture-key")
    replies.extend([429, 503, 429, 429, 429])
    result = await serp.search("Kuwait")
    assert not result.ok and not result.urls and len(calls) == 5
    assert "pause" in result.markdown and "120 seconds" in result.error
    assert result.error.count("searxng:cooldown") == 2
    assert "tavily:cooldown" in result.error
    assert "bing:cooldown" in result.error and "wikipedia:cooldown" in result.error


@pytest.mark.parametrize("status,code", [("routing", FetchErrorCode.ROUTING),
                                        ("limit", FetchErrorCode.LIMIT),
                                        ("broken", FetchErrorCode.DECODING)])
def test_pause_cannot_hide_a_fatal_receipt(services, status, code):
    ws, bases, calls, replies = services
    feedback = dict(url=bases[0], status=429, retry_after="120")
    replies.append(dict(status=status, origin_feedback=feedback))
    with pytest.raises(AcquisitionError) as failure:
        ws._run_search("Kuwait", 2)
    assert failure.value.code == code and len(calls) == 1
    with pytest.raises(search_http.SearchCooldown):
        search_http.run_http_search("searxng", "Kuwait", 2, base=bases[0], local=True)
    if status == "routing":
        assert "direct fallback refused" in str(failure.value)


@pytest.mark.parametrize("status,detail", [(502, "502"), (429, "503")])
def test_bad_pause_feedback(services, status, detail):
    ws, bases, _, replies = services
    replies.append(dict(status="http", detail=detail,
                        origin_feedback=dict(url=bases[0], status=status, retry_after="60")))
    with pytest.raises(AcquisitionError) as failure:
        ws._run_search("Kuwait", 2)
    assert failure.value.code == FetchErrorCode.DECODING


def test_cancel_between_addresses(services, monkeypatch):
    from kazma_core.web_acquire import search_sdk
    ws, _, _, _ = services
    event = threading.Event()
    def pause(*args, **kwargs):
        event.set()
        raise search_http.SearchCooldown(60)
    run = Mock(side_effect=pause)
    monkeypatch.setattr(search_http, "run_http_search", run)
    monkeypatch.setattr(search_sdk, "search_cancel", Mock(get=lambda: event))
    with pytest.raises(InterruptedError):
        ws._searxng_search("Kuwait", 2)
    run.assert_called_once()


@pytest.mark.parametrize("rollback", [False, True])
def test_saved_alias_clock(services, monkeypatch, rollback):
    _, bases, _, replies = services
    replies.append(429)
    with pytest.raises(search_http.SearchCooldown):
        search_http.run_http_search("searxng", "Kuwait", 2, base=bases[0], local=True)
    if rollback:
        monkeypatch.setattr(time, "time", Mock(return_value=time.time() - 3600))
    with pytest.raises(AcquisitionError, match="clock moved" if rollback else "cooldown"):
        search_http.run_http_search("searxng", "Kuwait", 2, base=bases[1], local=True)


def test_dead_configured_address_rests(services):
    ws, bases, calls, replies = services
    replies.extend([429, dict(status="error", reached=False), "hit", "hit"])
    for _ in range(2):
        assert ws._run_search("Kuwait", 2)[2] == "bing"
    assert [name for name, _ in calls] == [bases[0], bases[2], "bing", "bing"]


@pytest.mark.parametrize("reached,later,asked", [(False, 0, False), (False, 61, True), (True, 0, True)])
def test_only_an_unreached_address_rests_and_only_a_minute(services, monkeypatch, reached, later, asked):
    ws, bases, calls, replies = services
    replies.extend([429, dict(status="error", reached=reached), "hit", "hit"])
    ws._run_search("Kuwait", 2)
    monkeypatch.setattr(time, "time", Mock(return_value=time.time() + later))
    assert ws._run_search("Kuwait", 2)[2] == ("searxng" if asked else "bing")
    assert calls[-1][0] == (bases[2] if asked else "bing")


def test_a_rest_is_not_made_longer(services):
    ws, bases, _, replies = services
    ws._searxng_cache["resting"] = {bases[2]: time.time() + 20}
    replies.extend([dict(status="error", reached=False)] * 8)
    ws._searxng_search("Kuwait", 2)
    assert ws._searxng_cache["dead_until"] < time.time() + 21


@pytest.mark.parametrize("retry,wait", [("9" * 200, " (more than an hour)"), ("9" * 300, "")])
def test_pause_advice(services, retry, wait):
    ws, bases, _, replies = services
    replies.extend([dict(status="http", detail="429",
                         origin_feedback=dict(url=bases[0], status=429, retry_after=retry)), {}, {}, {}])
    _, notes, _ = ws._run_search("Kuwait", 2)
    assert notes[0] == f"searxng:cooldown{wait}@{bases[0]}"
    for tried, others in ((notes, True), (notes[:1], False)):
        message = ws._format_empty("Kuwait", tried)
        assert "after the pause" in message and "read_url" in message
        assert ("Rephrase" in message) is ("found nothing" in message) is others


def test_tavily_pause_accounting(services, monkeypatch):
    from kazma_core.web_acquire import accounting
    ws, _, calls, replies = services
    monkeypatch.setenv("KAZMA_ACQUISITION_MODE", "local_first_with_remote_fallback")
    monkeypatch.setenv("KAZMA_ACQUISITION_REMOTE_PROVIDERS", "tavily")
    monkeypatch.setenv("KAZMA_TAVILY_API_KEY", "tvly-demo-fixture-key")
    replies.append(429)
    for _ in range(2):
        with pytest.raises(search_http.SearchCooldown):
            ws._tavily_search("Kuwait", 2)
        assert [row["http_status"] for row in accounting.snapshot()["recent"]] == [429]
    assert len(calls) == 1


@pytest.mark.parametrize("hours", [-1, 1])
def test_clock_moves_while_a_pause_is_read(services, monkeypatch, hours):
    services[3].append(429)
    for ended in (True, hours > 0):
        with pytest.raises(AcquisitionError) as refused:
            search_http.run_http_search("searxng", "Kuwait", 2, base="http://127.0.0.1:8088", local=True)
        assert isinstance(refused.value, search_http.SearchCooldown) is ended
        clock = Mock(return_value=time.time() + 3600 * hours)
        monkeypatch.setattr(origin_state, "release", lambda *a: monkeypatch.setattr(time, "time", clock))


def test_spent_allowance_after_pause_asks_the_next_service(services, monkeypatch):
    ws, bases, calls, replies = services
    from kazma_core.config_store import get_config_store
    get_config_store().set("search.searxng_url", "")
    replies.extend([503, "hit"])
    monkeypatch.setattr(ws, "_tavily_search", lambda q, n: (None, "tavily:resource_limit"))
    rows, attempts, winner = ws._run_search("Kuwait", 2)
    assert winner == "bing" and rows and attempts[1] == "tavily:resource_limit"


@pytest.mark.parametrize("answer,pause", [('307, headers={"Retry-After": "75", "Location": "/x"}', True),
                                          ('200, headers={"Retry-After": "75"}, json={"results": []}', False),
                                          ('502, headers={"Retry-After": "75"}', False)])
def test_what_counts_as_a_pause(child_http, answer, pause):
    child_http[0](f"  return httpx.Response({answer})")
    if pause:
        with pytest.raises(search_http.SearchCooldown, match="75 seconds"):
            search_http.run_http_search("searxng", "Kuwait", 2, base="http://search.example")
    else:
        search_http.run_http_search("searxng", "Kuwait", 2, base="http://search.example")


def test_missing_pause_feedback_is_a_damaged_receipt(services):
    ws, _, calls, replies = services
    replies.append(dict(status="http", detail="429"))
    with pytest.raises(AcquisitionError) as failure:
        ws._run_search("Kuwait", 2)
    assert failure.value.code == FetchErrorCode.DECODING and len(calls) == 1


@pytest.fixture
def child_http(tmp_path, monkeypatch):
    monkeypatch.setattr("kazma_core.security.ssrf._resolve_host_ips", lambda host: ["127.0.0.1"])
    module, marker = tmp_path / 'network.py', tmp_path / 'ready.json'
    original = process_budget.run_bounded
    calls, children = [], []
    def run(command, **kwargs):
        calls.append((command, kwargs))
        attach = kwargs.get('on_started')
        def started(proc, tree, threads):
            children.append((proc, tree, threads))
            if attach:
                attach(proc, tree, threads)
        kwargs['on_started'] = started
        program = f'import runpy;runpy.run_path({str(module)!r});runpy.run_path({search_http.__file__!r},run_name="__main__")'
        return original([sys.executable, '-I', '-c', program], **kwargs)
    monkeypatch.setattr(process_budget, 'run_bounded', run)
    monkeypatch.setattr('kazma_core.proxy.client.get_active_proxy_url', lambda: None)
    def install(body):
        module.write_text('import httpx,os,json,time,socket\n'
            'original=httpx.Client\n'
            'def client(**kwargs):\n'
            f' with open({str(marker)+".pending"!r},"w") as f: json.dump({{"pid":os.getpid(),"env":dict(os.environ),"proxy":kwargs.get("proxy")}},f)\n'
            f' os.replace({str(marker)+".pending"!r},{str(marker)!r})\n'
            ' def handler(request):\n' + body + '\n'
            ' def raw(request):\n'
            '  response=handler(request)\n'
            '  if response.is_stream_consumed: return httpx.Response(response.status_code,headers=response.headers,stream=httpx.ByteStream(response.content))\n'
            '  return response\n'
            ' return original(**kwargs,transport=httpx.MockTransport(raw))\n'
            'httpx.Client=client\n', encoding='utf-8')
    yield install, marker, calls, children, module
    assert search_runtime._OWNERS.drain(timeout=3)
    for proc, tree, threads in children:
        assert tree.closed and proc.returncode is not None
        assert not any(thread.is_alive() for thread in threads)
        assert all(stream.closed for stream in (proc.stdin, proc.stdout, proc.stderr))


@pytest.mark.parametrize("count", [1, 4, 15])
def test_searxng_candidates_before_cut(child_http, monkeypatch, count):
    ws = importlib.import_module("kazma_core.tools.web_search")
    base = "http://localhost:8088"
    monkeypatch.setattr(ws, "_searxng_cache", {})
    monkeypatch.setattr(ws, "_searxng_candidate_bases", lambda: [base])
    query = "28240881A Ducati throttle body used for sale"
    rows = [{"title": "Install Chrome"}, {"title": "Part", "content": "Ducati"},
            {"title": "Browser help"}, {"title": "Stock", "url": "https://parts.example/28240881A"}]
    rows += [{"title": str(i)} for i in range(30)]
    child_http[0](f'  return httpx.Response(200,json={{"results":{rows!r}}})')
    receipt = search_http.run_http_search("searxng", query, count, base=base, local=True)
    assert len(receipt["results"]) == min(3 * count, 30)
    monkeypatch.setattr(search_http, "run_http_search", lambda *a, **kw: receipt)
    results, _ = ws._searxng_search(query, count)
    expected = ["Part", "Stock", "Install Chrome", "Browser help"] + [str(i) for i in range(30)]
    assert [row["title"] for row in results] == expected[:count]
    assert not ws._answers_the_query(query, [{"title": "Install Chrome"}])


def test_only_searxng_reads_more_rows_than_asked_for():
    assert [search_http._candidate_limit(name, 4) for name in ("searxng", "tavily", "bing", "wikipedia")] == [12, 4, 4, 4]


def test_searxng_arabic_candidates_fit_output(child_http, monkeypatch):
    ws = importlib.import_module("kazma_core.tools.web_search")
    monkeypatch.setattr(ws, "_searxng_cache", {})
    monkeypatch.setattr(ws, "_searxng_candidate_bases", lambda: ["http://localhost:8088"])
    child_http[0]('  return httpx.Response(200,stream=httpx.ByteStream(json.dumps({"results":'
                  '[{"title":"English page"}] + [{"title":"الكويت","content":"س"*8192}]*29},'
                  'ensure_ascii=False).encode()))')
    results, _ = ws._searxng_search("تاريخ الكويت", 15)
    assert 1 < len(results) < 15
    assert results[0]["title"] == "الكويت"
    assert results[-1]["title"] == "English page"


@pytest.mark.parametrize('backend,body,href', [
    ('searxng', '  return httpx.Response(200,json={"results":[{"title":"دليل","url":"https://docs.example/a?q=1","content":"snippet"}]})',
     'https://docs.example/a?q=1'),
    ('bing', '  return httpx.Response(200,text=\'<li class="b_algo"><h2><a href="https://docs.example/a?q=1">دليل</a></h2><div class="b_caption">snippet</div></li>\')',
     'https://docs.example/a?q=1'),
    # Wikipedia's full-text search: the snippet is HTML, the address is the article's.
    ('wikipedia', '  return httpx.Response(200,json={"query":{"search":[{"title":"دليل","snippet":"<span class=\'searchmatch\'>snippet</span>"}]}})',
     'https://en.wikipedia.org/wiki/%D8%AF%D9%84%D9%8A%D9%84'),
])
def test_actual_child_extracts_each_backend_without_ambient_secrets(child_http, monkeypatch, backend, body, href):
    install, marker, calls, _, _ = child_http
    install(body)
    for key in ('HTTP_PROXY', 'OPENAI_API_KEY', 'NODE_OPTIONS', 'PYTHONPATH'):
        monkeypatch.setenv(key, 'fixture-private')
    result = search_http.run_http_search(backend, 'private query', 2, base='http://localhost:8088')
    assert result['results'] == [{'title': 'دليل', 'href': href, 'body': 'snippet'}]
    assert 'fixture-private' not in json.loads(marker.read_text())['env'].values()
    command, options = calls[0]
    assert 'private query' not in repr(command) and command[1] == '-I'
    assert options['memory_bytes'] == 512 * 1024**2 and options['output_bytes'] == 512 * 1024


@pytest.mark.parametrize('body,status', [
    ('  return httpx.Response(429)', 'http'),
    ('  return httpx.Response(200,headers={"content-encoding":"gzip"},stream=httpx.ByteStream(b"invalid"))', 'encoding'),
    ('  return httpx.Response(200,json={"results":[]})', 'ok'),
    ('  return httpx.Response(200,content=b"not json")', 'error'),
    ('  return httpx.Response(200,text="<html>Another program</html>")', 'error'),
    ('  return httpx.Response(200,json={"status":"ok"})', 'error'),
    ('  return httpx.Response(200,json={"error":"غير موجود"})', 'error'),
    ('  return httpx.Response(302,headers={"location":"https://foreign.example/"})', 'error'),
])
def test_empty_status_and_redirect_refusals_are_explicit(child_http, body, status):
    child_http[0](body)
    if '429' in body:
        with pytest.raises(AcquisitionError) as failure:
            search_http.run_http_search('searxng', 'fixture', 2, base='http://localhost:8088', local=True)
        assert failure.value.code == FetchErrorCode.THROTTLED
        return
    result = search_http.run_http_search('searxng', 'fixture', 2, base='http://localhost:8088', local=True)
    assert result['status'] == status and result['reached'] and not result['results']


def test_wire_body_excess_is_not_accepted_as_empty_or_partial(child_http):
    child_http[0]('  return httpx.Response(200,content=b"x"*(1024**2+1))')
    with pytest.raises(AcquisitionError) as failure:
        search_http.run_http_search('bing', 'fixture', 2)
    assert failure.value.code == FetchErrorCode.LIMIT


@pytest.mark.parametrize('proxy', [None, 'http://user:fixture-secret@proxy.example:8080'])
def test_native_dns_stall_is_stopped_by_worker_deadline(child_http, monkeypatch, proxy):
    monkeypatch.setenv('KAZMA_ACQUISITION_MODE', 'local_first_with_remote_fallback')
    monkeypatch.setenv('KAZMA_ACQUISITION_REMOTE_PROVIDERS', 'proxy')
    install, marker, _, _, module = child_http
    install('  raise AssertionError("Native transport required")')
    with module.open('a', encoding='utf-8') as stream:
        stream.write('httpx.Client=original\nsocket.getaddrinfo=lambda *a,**k:time.sleep(30)\n')
    monkeypatch.setattr('kazma_core.proxy.client.get_active_proxy_url', lambda: proxy)
    monkeypatch.setattr(search_http, '_TIMEOUT', .8)
    if proxy:
        with pytest.raises(AcquisitionError) as failure:
            search_http.run_http_search('bing', 'fixture', 2)
        assert failure.value.code == FetchErrorCode.ROUTING and 'fixture-secret' not in str(failure.value)
    else:
        assert search_http.run_http_search('bing', 'fixture', 2)['status'] == 'timeout'


@pytest.mark.asyncio
async def test_repeated_cancel_retains_real_http_worker_until_cleanup(child_http, monkeypatch):
    install, marker, _, children, _ = child_http
    install('  time.sleep(30)\n  return httpx.Response(200,json={"results":[]})')
    ws = importlib.import_module('kazma_core.tools.web_search')
    monkeypatch.setattr(ws, '_searxng_candidate_bases', lambda: ['http://localhost:8088'])
    monkeypatch.setattr(ws, '_searxng_cache', dict(base=None, dead_until=0, note=''))
    fallback = Mock(side_effect=AssertionError('No backend after cancellation'))
    monkeypatch.setattr(ws, '_ddg_search', fallback)
    pool = resources._CapacityPool('fixture search', 1, 0)
    monkeypatch.setattr(resources, '_ACQUISITIONS', pool)
    original = process_budget._ProcessTree.close
    entered, release = threading.Event(), threading.Event()
    def held(tree):
        if any(tree is candidate for _, candidate, _ in children) and not tree.closed:
            entered.set()
            assert release.wait(5)
        return original(tree)
    monkeypatch.setattr(process_budget._ProcessTree, 'close', held)
    task = asyncio.create_task(ws.web_search('fixture cancellation'))
    try:
        async with asyncio.timeout(10):
            while not marker.exists():
                await asyncio.sleep(.01)
            task.cancel()
            while not entered.is_set():
                await asyncio.sleep(.01)
            task.cancel()
            assert not task.done() and pool.snapshot()['active'] == 1
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert pool.snapshot()['active'] == 0
        fallback.assert_not_called()
    finally:
        release.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_uncertain_http_cleanup_quarantines_and_blocks_fallback(child_http, monkeypatch):
    install, _, _, children, _ = child_http
    install('  return httpx.Response(200,json={"results":[]})')
    ws = importlib.import_module('kazma_core.tools.web_search')
    monkeypatch.setattr(ws, '_searxng_candidate_bases', lambda: ['http://localhost:8088'])
    monkeypatch.setattr(ws, '_searxng_cache', dict(base=None, dead_until=0, note=''))
    pool = resources._CapacityPool('fixture search', 1, 0)
    monkeypatch.setattr(resources, '_ACQUISITIONS', pool)
    fallback = Mock(side_effect=AssertionError('No fallback with uncertain cleanup'))
    monkeypatch.setattr(ws, '_ddg_search', fallback)
    original, fail = process_budget._ProcessTree.close, threading.Event()
    fail.set()
    def uncertain(tree):
        if fail.is_set() and any(tree is candidate for _, candidate, _ in children):
            raise OSError('Fixture cleanup unavailable')
        return original(tree)
    monkeypatch.setattr(process_budget._ProcessTree, 'close', uncertain)
    try:
        assert (await ws.web_search('fixture')).startswith('Error: resource_limit')
        assert pool.snapshot()['quarantined'] == 1
        fallback.assert_not_called()
        readiness = importlib.import_module('kazma_core.tools.research_readiness')
        report = readiness.research_readiness()
        assert not next(check['ok'] for check in report['checks'] if check['id'] == 'acquisition_search')
    finally:
        fail.clear()
        search_runtime._OWNERS._request_reap()
        assert await asyncio.to_thread(search_runtime._OWNERS.drain, 5)
    assert pool.snapshot()['active'] == 0
