"""Embedded page data, using only invented HTML."""
from __future__ import annotations

import json

import pytest

from kazma_core.web_acquire.parser import parse_document
from tests.test_web_acquisition_results import target as target


def script(value, *, next_data=False):
    attrs = 'id="__NEXT_DATA__" type="application/json"' if next_data else 'type="application/ld+json"'
    return f'<script {attrs}>{value}</script>'


async def read(tags):
    html = '<html><body><div id="root">Menu</div>' + tags + "</body></html>"
    parsed = await parse_document(html, "https://example.org/")
    assert not parsed["links"]
    return parsed.get("page_data", "")


@pytest.mark.asyncio
async def test_arabic_listing():
    item = {"name": "سيارة", "offers": {"price": 450, "priceCurrency": "KWD"},
            "url": "https://example.org/car", "address": {"addressLocality": "حولي"}}
    listing = {"@type": "ItemList", "numberOfItems": 75, "itemListElement": [{"item": item}]}
    text = await read(script(json.dumps(listing)))
    assert "From the page's own data (JSON-LD)" in text
    assert "75" in text
    assert any(all(word in line for word in ("سيارة", "450 KWD", "حولي", "/car"))
               for line in text.splitlines())

@pytest.mark.asyncio
async def test_offer_and_browser(target):
    import httpx

    from tests.test_web_acquisition_results import fetch_text, ru

    offer = {"price": 12, "priceCurrency": "USD", "availability": "https://schema.org/InStock",
             "seller": {"name": "Bookshop"}, "url": "https://shop.example/book"}
    tags = '<meta property="og:title" content="Book"><meta property="product:price:amount" content="13">'
    tags += '<meta property="product:price:currency" content="USD">'
    tags += script(json.dumps({"@type": "Product", "name": "Atlas", "offers": offer}))
    html = tags + '<div id="root">Menu</div>'
    calls = target(lambda r: httpx.Response(200, text=html, headers={"content-type": "text/html"}))
    ru._recover_hard_page.return_value = "Menu\nDetails\nDetails"
    result = await fetch_text("https://first.example/product")
    assert calls == ["https://first.example/product"]
    assert result.text.index("JSON-LD") < result.text.index("13 USD")
    assert all(s in result.text for s in ("Atlas", "12 USD", "InStock", "Bookshop", "/book"))
    assert result.text.splitlines().count("Details") == 1


@pytest.mark.asyncio
async def test_next_list():
    items = [{"title": f"Flat {i}", "price": i, "currency": "KWD"} for i in range(200)]
    data = {"props": {"pageProps": {"total": 200, "items": items}}}
    text = await read(script(json.dumps(data), next_data=True))
    assert "__NEXT_DATA__" in text and "200" in text
    assert text.count("Flat ") == 60 and "Flat 59" in text and "Flat 60" not in text
    assert "0 KWD" in text


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["{oops", "[" * 100_000 + "]" * 100_000,
                                '{"name":"Oversized' + 'x' * (5 * 1024**2) + '"}'],
                         ids=["broken", "deep", "large"])
async def test_bad_block(bad):
    tags = script(bad) + script('{"@type":"Article","headline":"Report","datePublished":"2026-12-28"}')
    tags += '<script>window.__NUXT__ = run("Never");</script>'
    text = await read(tags)
    assert "Report" in text and "2026-12-28" in text
    assert "Oversized" not in text and "Never" not in text


@pytest.mark.asyncio
async def test_normal_article():
    html = "<article><p>Ordinary article.</p></article>"
    plain = await parse_document(html, "https://example.org/")
    assert plain["text"] == "Ordinary article."
    assert await parse_document(script('{"name":"Hidden"}') + html, "https://example.org/") == plain


@pytest.mark.asyncio
async def test_sufficient_data_skips_browser_and_stays_fenced(target):
    import httpx

    from tests.test_web_acquisition_results import ru

    items = [{"title": f"House {i} " + "x" * 300, "url": "https://other.example/"} for i in range(60)]
    html = script(json.dumps({"items": items}), next_data=True)
    calls = target(lambda r: httpx.Response(200, text=html, headers={"content-type": "text/html"}))
    answer = await ru.read_url("https://first.example/houses")
    assert "House 0" in answer and "UNTRUSTED" in answer.upper()
    assert calls == ["https://first.example/houses"]
    ru._recover_hard_page.assert_not_awaited()
    assert len(await read(html)) == 16_000


def test_shared_byte_budget():
    from kazma_core.web_acquire.page_data import extract_page_data

    block = json.dumps({"name": "First", "pad": "س" * 550_000}, ensure_ascii=False)
    text = extract_page_data(script(block) + script(block.replace("First", "Second")))
    assert "First" in text and "Second" not in text
