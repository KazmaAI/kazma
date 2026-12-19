from __future__ import annotations

import pytest
from playwright.sync_api import sync_playwright

from tests.e2e._unified_turn_harness import unified_turn_server

pytestmark = [pytest.mark.e2e, pytest.mark.slow]


def test_x_editor_matrix():
    with unified_turn_server() as harness, sync_playwright() as driver, driver.chromium.launch(headless=True) as browser:
        for lang in ("en", "ar"):
            for width in (1366, 375):
                ctx = browser.new_context(viewport={"width": width, "height": 900})
                ctx.add_cookies([dict(name="kazma-lang", value=lang, url=harness.base)])
                ctx.route("**/*", lambda route: route.continue_() if route.request.url.startswith(harness.base + "/") else route.abort())
                page = ctx.new_page()
                errors = []
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                page.set_default_timeout(18000)

                def capture(name):
                    assert not errors, errors[:5]
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 2"), (name, lang, width)

                page.goto(harness.base + "/x", wait_until="domcontentloaded")
                page.locator(".xa-mode").wait_for()
                capture("home")
                page.goto(harness.base + "/settings?tab=x&section=mode", wait_until="domcontentloaded")
                page.wait_for_url("**/x?tab=settings*")
                page.wait_for_function("() => window.Alpine && document.querySelector('#settings-root') && Alpine.$data(document.querySelector('#settings-root')).xReplyLoaded")
                page.evaluate("window.vm = Alpine.$data(document.querySelector('#settings-root'))")
                for index, name in enumerate(("mode", "limits", "subjects", "voice", "job", "publishing", "account")):
                    page.locator(".xr-back").click()
                    page.locator(".xr-list button").nth(index).click()
                    page.wait_for_function("name => vm.xSection === name", arg=name)
                    if name == "publishing":
                        page.locator("#xs-level").wait_for()
                    page.wait_for_function("() => new Promise(done => Alpine.nextTick(() => done(true)))")
                    assert page.locator("#xr-day").is_visible() == (name == "limits"), page.evaluate("""() => {
                      const hidden = [];
                      for (let e=document.querySelector('#xr-day');e;e=e.parentElement)
                        if (getComputedStyle(e).display === 'none') hidden.push(e.getAttribute('x-show') || e.className);
                      return hidden;
                    }""")
                    capture(name)
                page.locator(".xr-back").click()
                page.locator(".xr-list button").nth(1).click()
                page.locator("#xr-day").fill("23")
                page.locator("#x-max-day").fill("27")
                page.locator("#xr-target").fill("11")
                page.locator(".xr-apply button.btn-primary:visible").click()
                page.wait_for_function("() => !vm.xReplySaving && !vm.xReplyHasChanges()")
                page.reload(wait_until="domcontentloaded")
                page.wait_for_url("**/x?tab=settings*")
                page.wait_for_function("() => window.Alpine && document.querySelector('#settings-root') && Alpine.$data(document.querySelector('#settings-root')).xReplyLoaded")
                assert page.locator("#xr-day").input_value() == "23"
                assert page.locator("#x-max-day").input_value() == "27"
                assert page.locator("#xr-target").input_value() == "11"
                page.evaluate("window.vm = Alpine.$data(document.querySelector('#settings-root'))")
                page.locator("#xr-day").fill("24")
                page.locator("#xr-target").fill("25")
                page.locator(".xr-apply button.btn-primary:visible").click()
                page.locator("#xr-problems li").first.wait_for()
                assert page.locator("#xr-target").input_value() == "25"
                page.locator("#xr-target").fill("12")
                page.evaluate("window.kazmaConfirm = async () => false")
                page.evaluate("vm.loadXReply()")
                assert page.locator("#xr-day").input_value() == "24"
                page.evaluate("vm.xSetupVisit('limits'); vm.xReply.mode = 'auto'; vm.xReply.trigger = 'pending'")
                page.locator(r'button[\@click="xSaveLimits()"]').click()
                page.wait_for_function("!vm.xReplySaving && JSON.parse(vm.xReplySavedSignature).values.max_replies_per_day === 24")
                assert page.evaluate("vm.xReplyHasChanges() && vm.xReply.trigger === 'pending'")
                page.reload(wait_until="domcontentloaded")
                page.wait_for_url("**/x?tab=settings*")
                page.wait_for_function("() => window.Alpine && document.querySelector('#settings-root') && Alpine.$data(document.querySelector('#settings-root')).xReplyLoaded")
                assert page.locator("#xr-day").input_value() == "24"
                assert page.locator("#xr-target").input_value() == "12"
                assert page.locator("#xr-trigger").input_value() != "pending"
                assert not errors, errors[:5]
                ctx.close()
