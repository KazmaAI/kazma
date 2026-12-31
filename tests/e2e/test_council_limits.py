"""Click the Council page offline and submit its actual request to the in-process router."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jinja2 import Template
from kazma_core.council import prompts, spend
from kazma_ui import auth
from kazma_ui.i18n.catalog.council import TRANSLATIONS

from tests._council_world import seats_of, wait_for
from tests.e2e._waits import eventually, expect
from tests.test_council_unlimited import api  # noqa: F401

UI = Path(__file__).resolve().parents[2] / "kazma-ui/kazma_ui"
pytestmark = pytest.mark.e2e


@pytest.mark.parametrize("lang", ["en", "ar"])
@pytest.mark.parametrize("limit", ["tokens", "usd", "both"])
def test_raise_and_continue(api, lang, limit, monkeypatch):
    from playwright.sync_api import sync_playwright

    client, world = api
    client.headers["x-test-role"] = "operator"
    monkeypatch.setattr("kazma_core.provider_check.known_price", lambda *_: {"input": 1, "output": 2})
    dollars, tokens = spend.close_reserve([spend.Price(1, 2)] * 2, prompts.close_prompt_bound())
    # The closing fits. Even one opening does not.
    body = {"subject": "Discuss", "seats": seats_of(world), "max_rounds": 3,
            "cap_usd": 2 if limit == "tokens" else dollars + 0.0001,
            "cap_tokens": 1_000_000 if limit == "usd" else tokens + 1}
    started = client.post("/api/council", json=body)
    assert started.status_code == 200, started.text
    cid = started.json()["id"]
    url = f"/api/council/{cid}"
    assert client.portal.call(wait_for, cid, ("paused", "done"))["council"]["pause_reason"] == "cap"
    assert not world.calls
    state = client.get(url).json()
    for path, method in (("/council", "GET"), (url, "GET"), (url + "/continue", "POST")):
        assert auth.principal_allows({"role": "operator"}, path, method)
        assert not auth.principal_allows({"role": "viewer"}, path, method)
    low = client.post(url + "/continue", json={"cap_usd": dollars if limit != "tokens" else 2,
                                               "cap_tokens": tokens if limit != "usd" else 1_000_000}).json()
    assert low["code"] == "cap_too_low"
    minimum = {}
    if limit != "tokens":
        minimum["need_usd"] = (int(dollars * 100) + 1) / 100
    if limit != "usd":
        minimum["need_tokens"] = tokens + 1
    assert low["info"] == minimum
    base = (UI / "templates/base.html").read_text(encoding="utf-8")
    bootstrap = base.split("<script data-kazma-i18n-bootstrap>")[1].split("</script>")[0]
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        page = browser.new_page(offline=True)
        page.set_content(f'<html lang="{lang}"><div id="council-root"></div>'
                         f'<script type="application/json" id="kazma-i18n-data">{json.dumps(TRANSLATIONS)}</script>')
        page.add_script_tag(content=Template(bootstrap).render(lang=lambda: lang))
        page.add_script_tag(path=UI / "static/js/locale_format.js")
        page.evaluate("""([state, low]) => {
            location.hash = state.council.id;
            window.EventSource = undefined;
            window.kazmaGetJson = async () => state;
            window.kazmaInstallSettings = () => false;
            window.showToast = message => { document.querySelector('output').textContent = message; };
            document.body.append(document.createElement('output'));
            window.kazmaSave = async (url, request) => {
                if (!window.refused) { window.refused = true; throw {body: low}; }
                window.sent = {url, ...request};
            };
        }""", [state, low])
        page.add_script_tag(path=UI / "static/js/council.js")
        expect(page.locator(".capped h2")).to_contain_text(TRANSLATIONS["council.cap.limit_" + limit][lang])
        if lang == "ar":
            page.locator('[data-do="tab"][data-to="costs"]').first.click()
        expect(page.locator('[data-on="raise"] option[value="unlimited"]')).to_have_count(0)
        if limit != "usd":
            expect(page.locator("select[data-on=raise] option").first).to_contain_text(
                "250,000 tokens" if lang == "en" else "250,000 رمز")
        if limit == "both":
            expect(page.locator('[data-do="raise"]')).to_have_text(TRANSLATIONS["council.cap.raise_both"][lang])
        page.locator('[data-do="raise"]').click()
        if "need_usd" in minimum:
            expect(page.locator("output")).to_contain_text(f"${minimum['need_usd']:.2f}")
        if "need_tokens" in minimum:
            expect(page.locator("output")).to_contain_text(f"{tokens + 1:,}")
            expect(page.locator("output")).to_contain_text("token limit" if lang == "en" else "سقف الرموز")
        if lang == "ar":
            page.locator("select[data-on=raise]").select_option(index=1)
        page.locator('[data-do="raise"]').click()
        sent = eventually(page, lambda pg: pg.evaluate("window.sent"))
        browser.close()
    expected = {}
    if limit != "tokens":
        expected["cap_usd"] = 2 if lang == "en" else 3
    if limit != "usd":
        expected["cap_tokens"] = 250_000 if lang == "en" else 500_000
    assert sent == {"url": url + "/continue", "method": "POST", "body": expected}
    assert client.post(sent["url"], json=sent["body"]).status_code == 200
    end = client.portal.call(wait_for, cid, ("paused", "done"))["council"]
    assert end["status"] == "done" and world.calls and not end["cap_unlimited"]
