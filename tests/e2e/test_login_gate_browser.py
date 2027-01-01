"""An expired upstream sign-in and an ordinary dropped connection in Chromium."""

from __future__ import annotations

import pytest
from kazma_ui.i18n import t

pytest.importorskip("playwright.sync_api")

from tests.e2e._unified_turn_harness import Script, unified_turn_server  # noqa: E402
from tests.e2e._waits import expect, stays_hidden  # noqa: E402


def _gate(route):
    # Another origin, blocked by the page's connect-src if followed.
    route.fulfill(status=302, headers={"Location": "http://127.0.0.1:1/sign-in"})


@pytest.mark.parametrize(("lang", "direction", "label", "message"), [
    ("en", "ltr", "Reload", "The sign-in in front of Kazma has ended. Reload this page to sign in there again."),
    ("ar", "rtl", "إعادة التحميل", "انتهى تسجيل دخولك في البوابة التي تسبق كاظمه. أعد تحميل الصفحة لتسجّل الدخول فيها من جديد."),
], ids=["en", "ar"])
def test_expired_gate_offers_reload(lang, direction, label, message):
    from playwright.sync_api import sync_playwright

    with unified_turn_server(Script(steps=[], final="ok")) as h, sync_playwright() as p:
        with p.chromium.launch() as browser:
            page = browser.new_page()
            page.context.add_cookies([{"name": "kazma-lang", "value": lang, "url": h.base}])
            url = h.base + "/login?next=%2Fsettings%3Ftab%3Daccount"
            page.goto(url)
            page.fill("#username", "sam")
            page.fill("#password", "test-password")
            alert = page.get_by_role("alert")
            reload = page.get_by_role("button", name=label, exact=True)
            login = "**/api/auth/login"

            def reply(status, **data):
                page.route(login, lambda route: route.fulfill(status=status, json=data), times=1)

            reply(401, detail="Invalid credentials")
            page.click("#btnUser")
            expect(alert).to_have_text("Invalid credentials")
            reply(503, error="sign_in_busy")
            page.click("#btnUser")
            expect(alert).to_have_text(t("login.busy", lang))
            page.route(login, lambda route: route.abort("connectionfailed"), times=1)
            page.click("#btnUser")
            expect(alert).to_have_text(t("login.network_error", lang))
            stays_hidden(reload)

            page.route(login, _gate, times=1)
            page.click("#btnUser")
            expect(alert).to_have_text(message, timeout=5000)
            expect(alert).to_have_css("direction", direction)
            expect(page.locator("#username")).to_have_value("sam")
            expect(page.locator("#password")).to_have_value("test-password")
            expect(page.locator("#btnUser")).to_be_enabled()
            page.focus("#sign-in-language")
            page.keyboard.press("Tab")
            expect(reload).to_be_focused()
            expect(reload).to_have_css("outline-style", "solid")
            with page.expect_navigation(url=url):
                page.keyboard.press("Enter")
            stays_hidden(reload)

            reply(401, second_factor_required=True)
            page.click("#btnUser")
            page.fill("#code", "000000")
            reply(429, second_factor_required=True, error="second_factor_paused")
            page.click("#btnCode")
            expect(alert).to_have_text(t("login.code_paused", lang))
            expect(page.locator("#code")).to_have_value("")
            stays_hidden(reload)

            # A tab already in use must keep its draft and show the same words.
            page.goto(h.base + "/chat")
            page.fill("#chat-input", "unfinished")
            page.route("**/api/auth/status", _gate)
            page.route("**/api/example", _gate)
            page.evaluate("fetch('/api/example').catch(() => null)")
            expect(page.locator(".toast-message", has_text=message)).to_be_visible()
            expect(page.locator("#chat-input")).to_have_value("unfinished")
