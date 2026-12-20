from __future__ import annotations

import pytest
from playwright.sync_api import sync_playwright

from tests.e2e._unified_turn_harness import unified_turn_server

pytestmark = [pytest.mark.e2e, pytest.mark.slow]


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_settings_list(lang):
    with unified_turn_server() as h, sync_playwright() as driver, driver.chromium.launch() as browser:
        page = browser.new_page(viewport={"width": 1366, "height": 768})
        page.set_default_timeout(9000)
        page.context.add_cookies([dict(name="kazma-lang", value=lang, url=h.base)])
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(h.base + "/") else route.abort())
        page.goto(h.base + "/chat", wait_until="domcontentloaded")
        page.wait_for_function("() => !!document.querySelector('.sidebar')?._x_dataStack")
        tabs = page.locator(".shell-views [role=tab]")
        assert tabs.count() == 3
        assert not page.locator('.nav-links [href="/settings"]').count()
        tabs.nth(2).click()
        assert page.url.endswith("/chat")
        finder = page.locator("#find-setting")
        appearance = page.locator("#settings-tab-appearance")
        for query in ("theme", "الألوان", "appearance"):
            finder.fill(query)
            appearance.wait_for()
            page.locator("#settings-tab-backup").wait_for(state="hidden")
        finder.fill("")
        group = page.locator("#settings-section-tools")
        group.click()
        page.locator("#settings-tab-mcp").wait_for(state="hidden")
        appearance.click()
        page.wait_for_url("**/settings?tab=appearance")
        page.locator("#settings-root").wait_for()
        assert not page.locator("#settings-root nav.settings-nav, #settings-nav-select").count()
        page.reload(wait_until="domcontentloaded")
        page.locator(".shell-views [aria-selected=true][data-view=settings]").wait_for()
        assert group.get_attribute("aria-expanded") == "false"
        page.locator("#settings-tab-x").click()
        page.wait_for_url("**/x?tab=settings")
        page.locator(".xr-list").wait_for()
