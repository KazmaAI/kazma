"""Settings -> X -> The whole X API in a browser, reached by the sidebar, in
English and Arabic (2026-11-17).

- The card shows how many of X's operations Kazma can call and which of the
  three sign-ins it has; a Bearer token saved there is kept, never shown, and
  marks the app sign-in as set.
- Sign in with X: the button goes to X's consent page in the same tab (a
  stand-in page here) with a PKCE challenge, and X's answer back lands on
  Settings -> X with "Signed in with X (@...)"; the card then names the
  account.
- Arabic: the card reads in Arabic.

Set ``KAZMA_TEST_SHOTS`` to a folder to keep screenshots.
"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from tests.e2e._shell_navigation import open_pages, open_settings

pytest.importorskip("playwright")
pytest.importorskip("uvicorn")

from tests.e2e._unified_turn_harness import Harness, unified_turn_server  # noqa: E402
from tests.e2e._waits import at_rest, eventually, expect  # noqa: E402

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

BEARER = "AAAAAAAAAAAAAAAAAAAAAbearer%2Btoken%3Dvalue"


@pytest.fixture
def server(monkeypatch):
    from kazma_core.x_api import client as xc
    from kazma_core.x_api import oauth2_sign_in

    monkeypatch.setenv("KAZMA_VAULT_KEY", "k" * 64)
    monkeypatch.delenv("X_BEARER_TOKEN", raising=False)

    def exchange(code, state, attempt):
        assert code == "code-from-x"
        return {"access_token": "user-access", "refresh_token": "user-refresh", "expires_in": 7200,
                "scope": "tweet.read users.read offline.access"}

    async def account(self, *, auth="user"):
        return {"id": "42", "username": "kazmaai", "name": "Kazma"}

    monkeypatch.setattr(oauth2_sign_in, "exchange", exchange)
    monkeypatch.setattr(xc.XClient, "get_account", account)
    with unified_turn_server() as h:
        # X sends the browser back to the install's own address; the PKCE
        # verifier is made from Kazma's own secret (a real install makes one
        # at its first start; the harness clears it).
        monkeypatch.setenv("KAZMA_PUBLIC_URL", h.base)
        monkeypatch.setenv("KAZMA_SECRET", "s" * 64)
        yield h


def _shot(page, name: str) -> None:
    folder = os.environ.get("KAZMA_TEST_SHOTS")
    if folder:
        Path(folder).mkdir(parents=True, exist_ok=True)
        page.locator("#xr-api-section").screenshot(path=str(Path(folder) / f"{name}.png"))


def _open_x(page, base: str, tab_label: str) -> None:
    page.goto(base + "/", wait_until="domcontentloaded")
    open_pages(page)
    open_settings(page, "account")
    page.wait_for_function("location.pathname === '/settings'", timeout=20000)
    page.locator("nav.settings-nav").get_by_role("tab", name=tab_label, exact=True).click()
    page.locator(".xr-list > button").nth(6).click()
    page.locator("#xr-group-title > summary").click()
    page.locator("#xr-api-section").wait_for(state="visible", timeout=20000)
    page.wait_for_function(
        "(document.querySelector('#xr-api-section strong') || {}).innerText !== '0 / 0'", timeout=20000)


def test_the_whole_x_api_card(server) -> None:
    from playwright.sync_api import sync_playwright

    h: Harness = server
    errors: list[str] = []
    host = h.base.split("//", 1)[1].split(":", 1)[0]
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            pg = browser.new_context(viewport={"width": 1366, "height": 900}, locale="en-US").new_page()
            pg.on("pageerror", lambda exc: errors.append(str(exc)))
            _open_x(pg, h.base, "X")
            expect(pg.locator("#xr-api-title")).to_have_text("The whole X API", use_inner_text=True)

            # The Bearer token: kept, never shown back.
            pg.locator("#x-api-bearer").fill(BEARER)
            pg.locator("#xr-api-section button", has_text="Save").first.click()
            pg.wait_for_function("document.querySelector('#x-api-bearer').value === ''", timeout=15000)
            eventually(pg, lambda pg: pg.evaluate(
                "fetch('/api/x/api-access').then(r => r.json()).then(d => d.available_auth.app === true)"), timeout=15000)
            assert BEARER not in pg.content()
            expect(pg.locator("#x-api-bearer")).to_have_attribute("placeholder", "********")

            # Sign in with X: to X's page in this tab, and back.
            pg.locator("#x-api-client-id").fill("client-id-12345")
            pg.locator("#xr-api-section button", has_text="Save client").click()
            eventually(pg, lambda pg: pg.evaluate(
                "fetch('/api/x/api-access').then(r => r.json()).then(d => d.client_id === 'client-id-12345')"), timeout=15000)
            consent: dict = {}

            def x_page(route):
                consent["url"] = route.request.url
                route.fulfill(status=200, content_type="text/html", body="<p>X consent</p>")

            pg.route("https://x.com/**", x_page)
            with pg.expect_response("**/api/x/oauth2/start") as started:
                pg.locator("#xr-api-section button", has_text="Sign in with X").click()
            assert started.value.status == 200, started.value.text()
            pg.wait_for_function("location.host === 'x.com'", timeout=15000)
            query = parse_qs(urlparse(consent["url"]).query)
            assert query["code_challenge_method"] == ["S256"] and query["client_id"] == ["client-id-12345"]
            assert query["redirect_uri"][0].endswith("/api/x/oauth2/callback")
            state = query["state"][0]
            # X sends the browser back with its code (the harness's own address).
            pg.goto(f"{h.base}/api/x/oauth2/callback?code=code-from-x&state={state}", wait_until="domcontentloaded")
            pg.wait_for_function("location.pathname === '/x'", timeout=20000)
            pg.locator("#xr-api-section").wait_for(state="visible", timeout=20000)
            pg.wait_for_function("document.body.innerText.includes('Signed in with X (@kazmaai)')", timeout=20000)
            pg.wait_for_function("(document.querySelector('#xr-api-section') || {}).innerText.includes('@kazmaai')",
                                 timeout=20000)
            assert "x_oauth" not in pg.url
            _shot(pg, "x-api-en")

            # Arabic, by the sidebar too.
            ctx = browser.new_context(viewport={"width": 1366, "height": 900})
            ctx.add_cookies([{"name": "kazma-lang", "value": "ar", "domain": host, "path": "/"}])
            ar = ctx.new_page()
            ar.on("pageerror", lambda exc: errors.append(str(exc)))
            _open_x(ar, h.base, "إكس")
            assert ar.evaluate("document.documentElement.dir") == "rtl"
            expect(ar.locator("#xr-api-title")).to_have_text("واجهة X كاملة", use_inner_text=True)
            # The sign-in line comes with the status read, after the title: wait
            # for it as the English page does (CI read the card before it came,
            # 2026-11-26).
            ar.wait_for_function(
                "(document.querySelector('#xr-api-section') || {}).innerText.includes('@kazmaai')",
                timeout=20000)
            expect(ar.locator("#xr-api-section")).to_contain_text("مسجّل الدخول بحساب X باسم", use_inner_text=True)
            _shot(ar, "x-api-ar")
        finally:
            browser.close()
    assert errors == [], errors


@pytest.mark.parametrize("language,width", [("en", 1280), ("ar", 390), ("en", 390), ("ar", 1280)])
def test_x_fixed_rules(language, width):
    """x_fixed_rules.html on the limits page and on one subject card."""
    from kazma_core.config_store import get_config_store
    from kazma_core.tenant_context import tenant_scope
    from playwright.sync_api import sync_playwright

    card = {"schema_version": 2, "id": "port", "target": "Port", "match": ["port"],
            "side": "support", "mood": "professional", "allow_draft": True}
    with unified_turn_server() as server, sync_playwright() as driver, driver.chromium.launch() as browser:
        with tenant_scope("default"):
            get_config_store().set("connectors.x.reply.subjects", [card])
            get_config_store().set("connectors.x.reply.enabled", False)
        page = browser.new_page(viewport={"width": width, "height": 860})
        page.context.add_cookies([{"name": "kazma-lang", "value": language, "url": server.base}])
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(server.base + "/x?tab=settings&section=limits", wait_until="domcontentloaded")
        save = page.locator('.xr-apply button[\\@click="saveXReply()"]')
        words = page.locator("#xr-fixed-words-text-all")
        links = page.locator("#xr-fixed-no_links-0")
        sites = page.locator("#xr-fixed-allowed_sites-text-0")

        def subject():
            page.locator("#xr-open-subjects").click()
            page.locator(".x-policy-card button[aria-expanded]").first.click()
            page.locator("#xr-fixed-0 > summary").click()

        def limits():
            page.wait_for_function("""() => {
                const el = document.querySelector('#settings-root');
                return el && window.Alpine && Alpine.$data(el).xReplyLoaded;
            }""", timeout=15000)
            if not page.locator("#xr-fixed-all").is_visible():
                page.locator("#xr-open-limits").click()
            page.locator("#xr-fixed-all > summary").click()

        limits()
        switch = page.locator("#xr-fixed-words-all")
        expect(switch).not_to_be_checked()
        switch.press("Space")
        words.fill("خصم\ntwo words")
        with page.expect_response("**/api/x/reply") as response:
            save.click()
        assert response.value.status == 422
        expect(page.locator("#xr-fixed-all [role=alert]:visible")).to_contain_text(
            "السطر 2" if language == "ar" else "Line 2", use_inner_text=True)
        expect(words).to_have_value("خصم\ntwo words")
        words.fill("خصم\nsale")
        account_links = page.locator("#xr-fixed-no_links-all")
        account_sites = page.locator("#xr-fixed-allowed_sites-text-all")
        account_links.check()
        account_sites.fill("example.org")
        subject()
        links.check()
        sites.fill("example.org\nwrong/site")
        with page.expect_response("**/api/x/reply") as response:
            save.click()
        assert response.value.status == 422
        expect(page.locator("#xr-fixed-0 [role=alert]:visible")).to_contain_text(
            "السطر 2" if language == "ar" else "Line 2", use_inner_text=True)
        sites.fill("example.org")
        at_rest(page)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        with page.expect_response("**/api/x/reply") as response:
            save.click()
        assert response.value.ok, response.value.text()
        expect(save).to_be_hidden()
        page.reload(wait_until="domcontentloaded")
        limits()
        expect(words).to_have_value("خصم\nsale")
        for toggle, box in ((account_links, account_sites), (links, sites)):
            if toggle is links:
                subject()
            expect(toggle).to_be_checked()
            expect(box).to_have_value("example.org")
            box.fill("")
            toggle.uncheck()
            toggle.check()
            expect(box).to_have_value("")
        with page.expect_response("**/api/x/reply") as response:
            save.click()
        assert response.value.ok
        expect(save).to_be_hidden()
        page.reload(wait_until="domcontentloaded")
        limits()
        expect(account_links).to_be_checked()
        expect(account_sites).to_have_value("")
        subject()
        expect(links).to_be_checked()
        expect(sites).to_have_value("")
        assert not errors
