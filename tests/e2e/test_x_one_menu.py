from __future__ import annotations

import pytest
from playwright.sync_api import sync_playwright

from tests.e2e._unified_turn_harness import unified_turn_server

pytestmark = [pytest.mark.e2e, pytest.mark.slow]


def test_x_one_menu():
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

                page.goto(harness.base + "/x", wait_until="domcontentloaded")
                page.locator(".xa-mode").wait_for()
                for tab in ("today", "conversations", "studio", "threads", "calendar", "datasets", "insights", "activity", "settings"):
                    page.locator("#xs-tab-" + tab).click()
                    page.locator("#xs-panel-" + tab).wait_for()
                    assert single_menu(page), (lang, width, tab)
                page.locator(".xr-list").wait_for()
                assert page.locator(".xr-list button").count() == 7
                page.evaluate("""() => {
                    for (let i = 0; i < 2; i++) {
                        const side = document.createElement("nav");
                        side.className = "settings-nav planted";
                        side.style.cssText = "display:block!important;position:fixed;top:0;left:0;width:120px;height:500px";
                        document.body.append(side);
                    }
                }""")
                assert not single_menu(page)
                page.evaluate("document.querySelectorAll('.planted').forEach(el => el.remove())")
                page.locator(".xr-list [data-section=limits]").click()
                page.locator("#xr-day").wait_for()
                assert single_menu(page)
                if width == 1366:
                    assert page.locator(".xr-sheet").bounding_box()["width"] >= width * .70
                page.go_back()
                page.locator(".xr-list").wait_for()
                page.go_forward()
                page.locator("#xr-day").wait_for()
                page.locator("#xr-day").fill("14")
                page.evaluate("window.kazmaConfirm = async () => false")
                page.locator(".xr-back").click()
                assert page.locator("#xr-day").is_visible()
                page.locator("#xs-tab-activity").click()
                assert page.locator("#xr-day").is_visible()
                page.evaluate("window.kazmaConfirm = async () => true")
                page.locator(".xr-back").click()
                page.locator(".xr-list [data-section=limits] small").wait_for()
                assert not errors, errors[:3]
                ctx.close()


def single_menu(page):
    return page.evaluate("""() => [...document.querySelectorAll('aside.sidebar,nav.settings-nav,.xr-menu,[aria-orientation=vertical][role=tablist]')]
        .filter(el => {const r = el.getBoundingClientRect(); return r.width && r.height && r.right > 0 && r.left < innerWidth;}).length <= 1""")
