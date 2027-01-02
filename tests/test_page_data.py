"""Embedded page data, using only invented HTML."""
from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest

from kazma_core.web_acquire.parser import _decode, parse_document
from kazma_core.web_acquire.page_data import extract_page_data, join_lines, _looks_like_js_shell
from kazma_core.web_acquire.result import AcquisitionError, FetchResult
from tests.test_web_acquisition_results import fetch_text, ru, target as target


def script(value, *, next_data=False):
    attrs = 'id="__NEXT_DATA__" type="application/json"' if next_data else 'type="application/ld+json"'
    return f'<script {attrs}>{value}</script>'


async def visit(target, html, browser, purpose="generic"):
    """The page through the real reader. The browser is always asked, and brings *browser* and one link."""
    async def recover(url, **_kwargs):
        if browser:
            ru.active_trace.get().recovered_source = FetchResult(ok=True, url=url, backend="chromium", links=("/seen",))
        return browser

    target(lambda r: httpx.Response(200, text=html, headers={"content-type": "text/html"}))
    ru._recover_hard_page.side_effect = recover
    result = await fetch_text("https://first.example/page", purpose=purpose)
    ru._recover_hard_page.assert_awaited_once()
    return result


async def read(tags):
    html = '<html><body><div id="root">Menu</div>' + tags + "</body></html>"
    parsed = await parse_document(html, "https://example.org/")
    assert not parsed["links"]
    return parsed.get("page_data", "")


async def test_arabic_listing():
    item = {"name": "سيارة", "offers": {"price": 450, "priceCurrency": "KWD"},
            "url": "https://example.org/car", "address": {"addressLocality": "حولي"}}
    listing = {"@type": "ItemList", "numberOfItems": 75, "itemListElement": [{"item": item}]}
    text = await read(script(json.dumps(listing)))
    assert "From the page's own data (JSON-LD)" in text and "Total: 75" in text
    assert any(all(word in line for word in ("سيارة", "450 KWD", "حولي", "/car")) for line in text.splitlines())


@pytest.mark.parametrize("browser", ["Menu\n  Details\n  Details", "x" * ru.PAGE_TEXT_MAX], ids=["fits", "full"])
async def test_offer_and_browser(target, browser):
    offer = {"price": 12, "priceCurrency": "USD", "availability": "https://schema.org/InStock",
             "seller": {"name": "Bookshop"}, "url": "https://shop.example/book"}
    tags = ('<meta property="og:title" content="Book"><meta property="product:price:amount" content="13">'
            '<meta property="product:price:currency" content="USD">') + script(json.dumps({"@type": "Product", "name": "Atlas", "offers": offer}))
    result = await visit(target, tags + '<div id="__next">Menu</div>', browser, "chat")
    assert result.quality == "usable" and not result.truncated and result.links == ("/seen",)
    if len(browser) == ru.PAGE_TEXT_MAX:
        assert result.text == browser  # no room: the page's own text is worth more
        return
    assert result.text.index("JSON-LD") < result.text.index("13 USD")
    assert all(s in result.text for s in ("Atlas", "12 USD", "InStock", "Bookshop", "/book"))
    assert result.text.startswith(browser + "\n")


async def test_next_list():
    items = [{"title": f"Flat {i}", "price": i, "currency": "KWD"} for i in range(200)]
    data = {"menu": [{"title": str(i), "url": "/"} for i in range(70)],
            "sections": [{"title": "Newest", "count": 200, "edges": [{"node": i} for i in items]}]}
    text = await read(script(json.dumps(data), next_data=True))
    assert "__NEXT_DATA__" in text and text.count("Flat ") == 60 and "Flat 59" in text and "Flat 60" not in text
    assert "0 KWD" in text and "Total: 200" in text and "Newest" not in text
    meta = '<meta property="og:title" content="Homes"><meta property="og:price:amount" content="1">'
    tail = script(json.dumps(data), next_data=True)
    assert (await read(meta + tail)).count("Flat ") == 59
    full = script(json.dumps(items[:60]))
    assert await read(full + meta + tail) == await read(full)


@pytest.mark.parametrize("bad", [
    "{oops", "[" * 100_000 + "]" * 100_000, '{"price":1,"name":"Oversized' + 'x' * (5 * 1024**2) + '"}',
], ids=["broken", "deep", "large"])
async def test_bad_block(bad):
    tags = script(bad) + script('{"@type":"Article","headline":"Report","datePublished":"2026-12-28"}')
    tags += '<script>window.__NUXT__ = run("Never");</script>'
    text = await read(tags)
    assert "Report | 2026-12-28" in text and "Oversized" not in text and "Never" not in text


async def test_normal_article():
    html = "<article><p>Ordinary article.</p></article>"
    plain = await parse_document(html, "https://example.org/")
    assert plain["text"] == "Ordinary article."
    assert await parse_document(script('{"name":"Hidden","price":1}') + html, "https://example.org/") == plain


async def test_a_long_list_is_fenced_and_marked_thin_without_the_browser(target):
    items = [{"title": f"House {i} " + "x" * 300, "price": 1, "url": "https://other.example/"} for i in range(60)]
    html = '<div id="root">Menu</div>' + script(json.dumps({"items": items}), next_data=True)
    target(lambda r: httpx.Response(200, text=html, headers={"content-type": "text/html"}))
    answer = await ru.read_url("https://first.example/houses")
    assert "House 0" in answer and "UNTRUSTED" in answer.upper()
    assert "quality thin" in answer
    ru._recover_hard_page.assert_awaited_once()
    assert len(await read(html)) == 16_000


def test_shared_byte_budget():
    block = json.dumps({"name": "First", "price": 1, "pad": "س" * 550_000}, ensure_ascii=False)
    text = extract_page_data(script(block) + script(block.replace("First", "Second")))
    assert "First" in text and "Second" not in text


def test_preserve_text():
    page = "Menu\n  1.500\n\n  1.500\n"
    assert join_lines(page, "From the page's own data (JSON-LD)\nMenu") == page
    assert join_lines(page, "Menu\nTea") == page + "\nTea"


@pytest.mark.parametrize(("raw", "expected"), [
    ('"priceSpecification":{"price":"12.5","priceCurrency":"KWD"}', "12.5 KWD"),
    ('"priceSpecification":[{"price":"12.5","priceCurrency":"KWD"}]', "12.5 KWD"),
    ('"price":{"amount":12.5,"currency":"USD"}', "12.5 USD"),
    ('"price":{"value":12.5,"currency":"USD"}', "12.5 USD"),
    ('"offers":{"@type":"AggregateOffer","lowPrice":90,"highPrice":400,"priceCurrency":"USD"}', "from 90 to 400 USD"),
    ('"offers":[{"price":100,"currency":"KWD"},{"price":320,"currency":"USD"}]', "100 KWD, 320 USD"),
    ('"startDate":"today\nnoon","availability":"http://schema.org/InStock"', "InStock | today noon"),
    ('"price":NaN', ""),
    ('"url":"/menu"', ""),
    ('"@type":"Organization","address":"Town"', ""),
])
def test_shapes(raw, expected):
    text = extract_page_data(script('{"name":"Thing",' + raw + '}') * 2)
    assert text.splitlines()[1:] == (["Thing | " + expected] if expected else [])


def test_limits():
    assert extract_page_data(script('{"@type":"BreadcrumbList","itemListElement":[{"name":"Menu","price":3}]}')) == ""
    assert extract_page_data(script(json.dumps([{"url": "/" + str(i)} for i in range(70)]))) == ""
    assert extract_page_data('<meta property="og:title" content="Docs">') == ""  # a title alone is no entry
    assert _looks_like_js_shell("window.__INITIAL_STATE__")
    tags = script(json.dumps({"total": 199.5, "itemListElement": [{"name": "\ud800" + "x" * 600, "price": 4}]}))
    text = extract_page_data(tags + '{"name":"Leak","price":5}<![invalid]>')
    assert text.splitlines()[1:] == ["?" + "x" * 499 + " | 4"]
    data = dict(status="ok", title="", page_data="x" * 16001, text="", links=[], truncated=False,
                login=False, dynamic_tabs=False, links_complete=True)
    with pytest.raises(AcquisitionError):
        _decode(SimpleNamespace(stdout=json.dumps(data), returncode=0))


@pytest.mark.parametrize(("item", "line"), [
    (script('{"headline":"News","datePublished":"2026-12-28"}'), "News | 2026-12-28"),
    (script('{"name":"Café","address":"Kuwait City"}'), "Café | Kuwait City"),
    (script('{"name":"Concert","startDate":"2026-12-30"}'), "Concert | 2026-12-30"),
    (script('{"name":"غلاية","price":"24.99"}'), "غلاية | 24.99"),
    ('<meta property="og:title" content="Tea"><meta property="product:price:amount" content="1.500">', "Tea | 1.500"),
])
@pytest.mark.parametrize("browser", ["The whole story, as the script writes it.", "OK", None])
async def test_data_never_stands_for_the_page(target, item, line, browser):
    result = await visit(target, '<div id="root">Loading</div>' + item, browser, "crawl")
    browser = browser if browser != "OK" else None  # the longer text is the page's
    assert result.text.startswith((browser or "Loading") + "\n") and result.text.endswith("\n" + line)
    assert result.quality == ("usable" if browser else "thin") and result.links == (("/seen",) if browser else ())


@pytest.mark.parametrize("purpose", ["chat", "research", "research_save", "crawl", "kb", "kb_discovery"])
async def test_data_alone_is_no_page(target, purpose):
    """The browser is missing or failed: nothing is kept, and the next try asks it again. A library reads the page only."""
    data = script('{"headline":"News","datePublished":"2026-12-28"}')
    result = await visit(target, '<div id="__next"></div>' + data, None, purpose)
    assert not result.ok and "Could not extract" in result.error and "News" not in result.text
    ru._recover_hard_page.reset_mock()
    result = await visit(target, '<div id="__next"></div>' + data, "Loading...", purpose)
    assert result.text == "Loading..." if purpose.startswith("kb") else result.text.endswith("\nNews | 2026-12-28")
