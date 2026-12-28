"""Embedded page data, using only invented HTML."""
from __future__ import annotations

import json

import httpx
import pytest

from kazma_core.web_acquire.parser import parse_document
from kazma_core.web_acquire.page_data import extract_page_data, join_lines, _looks_like_js_shell
from tests.test_web_acquisition_results import fetch_text, ru, target as target


def script(value, *, next_data=False):
    attrs = 'id="__NEXT_DATA__" type="application/json"' if next_data else 'type="application/ld+json"'
    return f'<script {attrs}>{value}</script>'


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
    assert any(all(word in line for word in ("سيارة", "450 KWD", "حولي", "/car"))
               for line in text.splitlines())

@pytest.mark.parametrize("browser", ["Menu\n  Details\n  Details", "OK", "x" * ru.PAGE_TEXT_MAX], ids=["long", "short", "cap"])
async def test_offer_and_browser(target, browser):
    offer = {"price": 12, "priceCurrency": "USD", "availability": "https://schema.org/InStock",
             "seller": {"name": "Bookshop"}, "url": "https://shop.example/book"}
    tags = '<meta property="og:title" content="Book"><meta property="product:price:amount" content="13">'
    tags += '<meta property="product:price:currency" content="USD">'
    tags += script(json.dumps({"@type": "Product", "name": "Atlas", "offers": offer}))
    html = tags + '<div id="__next">Menu</div>'
    calls = target(lambda r: httpx.Response(200, text=html, headers={"content-type": "text/html"}))
    ru._recover_hard_page.return_value = browser
    result = await fetch_text("https://first.example/product", purpose="kb_discovery")
    assert calls == ["https://first.example/product"]
    if len(browser) == ru.PAGE_TEXT_MAX:
        assert result.text == browser and result.truncated and "text_limit" in result.truncation_reasons
        return
    assert result.text.index("JSON-LD") < result.text.index("13 USD")
    assert all(s in result.text for s in ("Atlas", "12 USD", "InStock", "Bookshop", "/book"))
    assert result.text.startswith((browser if len(browser) > 4 else "Menu") + "\n")


async def test_next_list():
    items = [{"title": f"Flat {i}", "price": i, "currency": "KWD"} for i in range(200)]
    data = {"menu": [{"title": str(i), "url": "/"} for i in range(70)],
            "sections": [{"title": "Newest", "count": 200, "edges": [{"node": i} for i in items]}]}
    text = await read(script(json.dumps(data), next_data=True))
    assert "__NEXT_DATA__" in text and "200" in text
    assert text.count("Flat ") == 60 and "Flat 59" in text and "Flat 60" not in text
    assert "0 KWD" in text and "Total: 200" in text and "Newest" not in text


@pytest.mark.parametrize("bad", ["{oops", "[" * 100_000 + "]" * 100_000,
                                '{"price":1,"name":"Oversized' + 'x' * (5 * 1024**2) + '"}'],
                         ids=["broken", "deep", "large"])
async def test_bad_block(bad):
    tags = script(bad) + script('{"@type":"Article","headline":"Report","datePublished":"2026-12-28"}')
    tags += '<script>window.__NUXT__ = run("Never");</script>'
    text = await read(tags)
    assert "Report" in text and "2026-12-28" in text
    assert "Oversized" not in text and "Never" not in text


async def test_normal_article():
    html = "<article><p>Ordinary article.</p></article>"
    plain = await parse_document(html, "https://example.org/")
    assert plain["text"] == "Ordinary article."
    assert await parse_document(script('{"name":"Hidden","price":1}') + html, "https://example.org/") == plain


async def test_sufficient_data_skips_browser_and_stays_fenced(target):
    items = [{"title": f"House {i} " + "x" * 300, "price": 1, "url": "https://other.example/"} for i in range(60)]
    html = script(json.dumps({"items": items}), next_data=True)
    calls = target(lambda r: httpx.Response(200, text=html, headers={"content-type": "text/html"}))
    answer = await ru.read_url("https://first.example/houses")
    assert "House 0" in answer and "UNTRUSTED" in answer.upper()
    assert calls == ["https://first.example/houses"]
    ru._recover_hard_page.assert_not_awaited()
    assert len(await read(html)) == 16_000


def test_shared_byte_budget():
    block = json.dumps({"name": "First", "price": 1, "pad": "س" * 550_000}, ensure_ascii=False)
    text, _enough = extract_page_data(script(block) + script(block.replace("First", "Second")))
    assert "First" in text and "Second" not in text

def test_preserve_text():
    page = "Menu\n  1.500\n\n  1.500\n"
    assert join_lines(page, "From the page's own data (JSON-LD)\nMenu") == page
    assert join_lines(page, "Menu\nTea") == page + "\nTea"


@pytest.mark.parametrize(("raw", "expected"), [
    ('"priceSpecification":{"price":"12.5","priceCurrency":"KWD"}', "12.5 KWD"),
    ('"price":{"amount":12.5,"currency":"USD"}', "12.5 USD"),
    ('"offers":{"@type":"AggregateOffer","lowPrice":90,"highPrice":400,"priceCurrency":"USD"}', "from 90 to 400 USD"),
    ('"offers":[{"price":100,"currency":"KWD"},{"price":320,"currency":"USD"}]', "100 KWD, 320 USD"),
    ('"startDate":"today\nnoon","availability":"http://schema.org/InStock"', "InStock | today noon"),
    ('"price":NaN', ""),
    ('"url":"/menu"', ""),
    ('"@type":"Organization","address":"Town"', ""),
])
def test_shapes(raw, expected):
    block = script('{"name":"Thing",' + raw + '}')
    text, _enough = extract_page_data(block * 2)
    assert text.splitlines()[1:] == (["Thing | " + expected] if expected else [])


def test_limits():
    from types import SimpleNamespace
    from kazma_core.web_acquire import parser
    from kazma_core.web_acquire.result import AcquisitionError

    assert extract_page_data(script('{"@type":"BreadcrumbList","itemListElement":[{"name":"Menu","price":3}]}')) == ("", False)
    assert extract_page_data(script(json.dumps([{"url": "/" + str(i)} for i in range(70)]))) == ("", False)
    assert _looks_like_js_shell("window.__INITIAL_STATE__")
    item = {"name": "\ud800" + "x" * 600, "price": 4}
    tags = script(json.dumps({"total": 199.5, "itemListElement": [item]}))
    text, _enough = extract_page_data(tags + '{"name":"Leak","price":5}<![invalid]>')
    assert text.splitlines()[1:] == ["?" + "x" * 499 + " | 4"]
    data = dict(status="ok", page_data="x" * 16001, data_enough=False, text="", links=[], truncated=False,
                login=False, dynamic_tabs=False, links_complete=True)
    with pytest.raises(AcquisitionError):
        parser._decode(SimpleNamespace(stdout=json.dumps(data), returncode=0))


@pytest.mark.parametrize("browser", [None, "Tea\n1.500\nCoffee\n1.500"])
async def test_empty_meta(target, browser):
    html = '<meta property="og:title" content="Docs"><div id="__nuxt"></div>'
    target(lambda r: httpx.Response(200, text=html, headers={"content-type": "text/html"}))
    ru._recover_hard_page.return_value = browser
    result = await fetch_text("https://first.example/menu")
    ru._recover_hard_page.assert_awaited_once()
    assert result.text == browser if browser else not result.ok and "Could not extract" in result.error


@pytest.mark.parametrize("item", ['"headline":"News","datePublished":"2026-12-28"', '"name":"Café","address":"Kuwait City"'])
@pytest.mark.parametrize("browser", ["The whole story, as the script writes it.", None])
async def test_a_date_or_a_place_alone_does_not_stand_for_the_page(target, item, browser):
    html = '<div id="root">Loading</div>' + script("{" + item + "}")
    target(lambda r: httpx.Response(200, text=html, headers={"content-type": "text/html"}))
    ru._recover_hard_page.return_value = browser
    result = await fetch_text("https://first.example/story")
    ru._recover_hard_page.assert_awaited_once()
    assert result.text.startswith((browser or "Loading") + "\n") and item.split('"')[-2] in result.text
    assert result.quality == ("usable" if browser else "thin")


async def test_priced_meta(target):
    html = '<div id="root"></div><meta property="og:title" content="Tea"><meta property="product:price:amount" content="1.500">'
    target(lambda r: httpx.Response(200, text=html, headers={"content-type": "text/html"}))
    result = await fetch_text("https://first.example/tea")
    assert result.ok and "Tea | 1.500" in result.text
    ru._recover_hard_page.assert_not_awaited()
