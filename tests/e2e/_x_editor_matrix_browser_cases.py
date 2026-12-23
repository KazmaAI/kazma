"""Every X settings group: change, save, reload and read again.
Run from ``tests/e2e/test_x_studio_browser.py``, which the browser CI job names.
"""

from __future__ import annotations

import pytest
from playwright.sync_api import sync_playwright

from tests.e2e._unified_turn_harness import unified_turn_server
from tests.e2e._waits import at_rest, eventually, expect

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
                    page.locator(".xr-list > button[aria-expanded=true]").click()
                    page.locator(".xr-list > button").nth(index).click()
                    page.wait_for_function("name => vm.xSection === name", arg=name)
                    if name == "publishing":
                        page.locator("#xs-level").wait_for()
                    at_rest(page)
                    # [shown, why not: the x-show or class of each hidden ancestor].
                    eventually(page.locator("#xr-day"), lambda at: [at.is_visible(), at.evaluate("""day => {
                        const hidden = [];
                        for (let e = day; e; e = e.parentElement)
                            if (getComputedStyle(e).display === 'none') hidden.push(e.getAttribute('x-show') || e.className);
                        return hidden; }""")], lambda day: day[0] == (name == "limits"), f"the day's limit on {name}")
                    capture(name)
                page.locator(".xr-list > button[aria-expanded=true]").click()
                page.locator(".xr-list > button").nth(1).click()
                page.locator("#xr-day").fill("23")
                page.locator("#x-max-day").fill("27")
                page.locator("#xr-target").fill("11")
                page.locator(".xr-apply button.btn-primary:visible").click()
                page.wait_for_function("() => !vm.xReplySaving && !vm.xReplyHasChanges()")
                page.reload(wait_until="domcontentloaded")
                page.wait_for_url("**/x?tab=settings*")
                page.wait_for_function("() => window.Alpine && document.querySelector('#settings-root') && Alpine.$data(document.querySelector('#settings-root')).xReplyLoaded")
                expect(page.locator("#xr-day")).to_have_value("23")
                expect(page.locator("#x-max-day")).to_have_value("27")
                expect(page.locator("#xr-target")).to_have_value("11")
                page.evaluate("window.vm = Alpine.$data(document.querySelector('#settings-root'))")
                page.locator("#xr-day").fill("24")
                page.locator("#xr-target").fill("25")
                page.locator(".xr-apply button.btn-primary:visible").click()
                page.locator("#xr-problems li").first.wait_for()
                expect(page.locator("#xr-target")).to_have_value("25")
                page.locator("#xr-target").fill("12")
                page.evaluate("window.kazmaConfirm = async () => false")
                page.evaluate("vm.loadXReply()")
                expect(page.locator("#xr-day")).to_have_value("24")
                page.evaluate("vm.xSetupVisit('limits'); vm.xReply.mode = 'auto'; vm.xReply.trigger = 'pending'")
                page.locator(r'button[\@click="xSaveLimits()"]').click()
                page.wait_for_function("!vm.xReplySaving && JSON.parse(vm.xReplySavedSignature).values.max_replies_per_day === 24")
                assert page.evaluate("vm.xReplyHasChanges() && vm.xReply.trigger === 'pending'")
                page.reload(wait_until="domcontentloaded")
                page.wait_for_url("**/x?tab=settings*")
                page.wait_for_function("() => window.Alpine && document.querySelector('#settings-root') && Alpine.$data(document.querySelector('#settings-root')).xReplyLoaded")
                expect(page.locator("#xr-day")).to_have_value("24")
                expect(page.locator("#xr-target")).to_have_value("12")
                expect(page.locator("#xr-trigger")).not_to_have_value("pending")
                assert not errors, errors[:5]
                ctx.close()


def test_x_guided_limit_round_trip():
    from kazma_core.config_store import get_config_store
    from kazma_core.x_api.limits import CONFIRMED

    with unified_turn_server() as server, sync_playwright() as driver, driver.chromium.launch(headless=True) as browser:
        store = get_config_store()
        field = "max_replies_per_target_per_day"
        key = "connectors.x.reply." + field
        store.set("connectors.x.reply.max_replies_per_day", 24)
        for language in ("en", "ar"):
            for old in (30, 10):
                store.set(CONFIRMED, {})
                store.set(key, old)
                ctx = browser.new_context(service_workers="block")
                ctx.add_cookies([dict(name="kazma-lang", value=language, url=server.base)])
                ctx.route("**/*", lambda r: r.continue_() if r.request.url.startswith(server.base + "/") else r.abort())
                page = ctx.new_page()
                page.set_default_timeout(12000)
                page.goto(server.base + "/x?tab=settings&setup=limits", wait_until="domcontentloaded")
                ready = """() => window.Alpine && document.querySelector('#settings-root') &&
                    (window.vm = Alpine.$data(document.querySelector('#settings-root'))).xReplyLoaded"""
                page.wait_for_function(ready)
                target = page.locator("#xr-target")
                expect(target).to_have_value("10")
                assert page.evaluate("!!vm.xReply.limited_values." + field) == (old == 30)
                for value in (12, 10):
                    target.fill(str(value))
                    with page.expect_request(lambda req: req.method == "PUT" and req.url.endswith("/api/x/reply")) as put:
                        page.locator(r'button[\@click="xSaveLimits()"]').click()
                    assert put.value.post_data_json[field] == value
                    page.wait_for_function("!vm.xReplySaving && !vm.xReplyHasChanges()")
                    assert store.get(key) == value
                page.reload(wait_until="domcontentloaded")
                page.wait_for_function(ready)
                expect(target).to_have_value("10")
                ctx.close()
