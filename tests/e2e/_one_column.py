from __future__ import annotations

import pytest
from playwright.sync_api import sync_playwright

from tests.e2e._unified_turn_harness import unified_turn_server
from tests.e2e._waits import eventually, expect, stays_absent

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
        expect(tabs).to_have_count(3)
        stays_absent(page.locator('.nav-links [href="/settings"]'))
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
        stays_absent(page.locator("#settings-root nav.settings-nav, #settings-nav-select"))
        page.reload(wait_until="domcontentloaded")
        page.locator(".shell-views [aria-selected=true][data-view=settings]").wait_for()
        expect(group).to_have_attribute("aria-expanded", "false")
        page.locator("#settings-tab-x").click()
        page.wait_for_url("**/x?tab=settings")
        page.locator(".xr-list").wait_for()



def test_menu_colors_and_contrast():
    with unified_turn_server() as h, sync_playwright() as driver, driver.chromium.launch() as browser:
        page = browser.new_page()
        page.goto(h.base + "/chat", wait_until="domcontentloaded")
        page.wait_for_function("() => !!document.querySelector('.sidebar')?._x_dataStack")
        for theme in ("dark", "light"):
            page.evaluate("theme => document.documentElement.dataset.theme = theme", theme)
            fills = set()
            for name in ("pages", "chats", "settings"):
                tab = page.locator("#view-" + name)
                tab.click()
                page.wait_for_function("name => document.querySelector('#view-' + name).ariaSelected === 'true'", arg=name)
                page.evaluate("() => Promise.all(document.getAnimations().filter(a => a.effect.target.closest('.sidebar') && a.effect.getTiming().iterations !== Infinity).map(a => a.finished.catch(()=>{})))")
                colors = page.locator(".shell-views button").evaluate_all("""buttons => {
                    const ctx = document.createElement('canvas').getContext('2d');
                    const lum = value => {
                        ctx.fillStyle = value;
                        ctx.fillRect(0,0,1,1);
                        return Array.from(ctx.getImageData(0,0,1,1).data).slice(0,3).map(n => n/255)
                        .map(v => v <= .04045 ? v/12.92 : ((v+.055)/1.055)**2.4)
                        .reduce((sum, v, i) => sum + v * [.2126,.7152,.0722][i],0); };
                    return buttons.map(el => {
                        const style = getComputedStyle(el);
                        const bg = el.ariaSelected === 'true' ? style.backgroundColor : getComputedStyle(el.parentElement).backgroundColor;
                        const a = lum(bg), b = lum(style.color);
                        return [bg, (Math.max(a,b)+.05)/(Math.min(a,b)+.05), style.fontWeight];
                    });
                }""")
                active = colors[("pages", "chats", "settings").index(name)]
                assert len(colors) == 3 and all(item[1] >= 4.5 for item in colors), (theme, name, colors)
                assert int(active[2]) >= 700
                fills.add(active[0])
            assert len(fills) == 3


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_keyboard_history_and_small_menu(lang):
    with unified_turn_server() as h, sync_playwright() as driver, driver.chromium.launch() as browser:
        page = browser.new_page(viewport={"width": 1366, "height": 720})
        page.set_default_timeout(12000)
        page.context.add_cookies([dict(name="kazma-lang", value=lang, url=h.base)])
        page.goto(h.base + "/chat", wait_until="domcontentloaded")
        chats = page.locator("#view-chats")
        settings = page.locator("#view-settings")
        page.wait_for_function("() => !!document.querySelector('.sidebar')?._x_dataStack")
        chats.press("ArrowRight" if lang == "en" else "ArrowLeft")
        expect(settings).to_be_focused()
        expect(settings).to_have_attribute("aria-selected", "true")
        assert page.url.endswith("/chat")
        page.evaluate("document.documentElement.style.fontSize='200%'; document.documentElement.style.setProperty('--col-shell-sidebar','200px')")
        assert page.locator(".shell-views button").evaluate_all("buttons => buttons.every(b => b.scrollWidth <= b.clientWidth && b.ariaLabel)")
        page.evaluate("document.documentElement.style.removeProperty('font-size')")
        page.locator('#settings-tab-appearance').click()
        page.wait_for_url("**/settings?tab=appearance")
        page.locator('#settings-tab-appearance.active').wait_for()
        page.locator('#settings-tab-shortcuts').click()
        page.wait_for_url("**/settings?tab=shortcuts")
        page.go_back()
        page.locator('#settings-tab-appearance.active').wait_for()
        page.go_forward()
        page.locator('#settings-tab-shortcuts.active').wait_for()
        page.goto(h.base + "/memory", wait_until="domcontentloaded")
        page.wait_for_function("() => !!document.querySelector('.sidebar')?._x_dataStack")
        page.keyboard.press("Control+,")
        page.locator('#settings-tab-shortcuts.active').wait_for()



def test_one_navigation_column_on_every_page():
    from pathlib import Path

    from kazma_ui.nav_menu import ITEMS

    from tests.e2e._shell_navigation import single_menu

    paths = {item.href for item in ITEMS} | {"/setup", "/memory/you", "/login", "/invite", "/second-factor"}
    templates = Path(__file__).resolve().parents[2] / "kazma-ui/kazma_ui/templates"
    names = {"/knowledge": "knowledge_base", "/x": "x_studio"}
    covered = {names.get(p, p[1:].replace("/", "_").replace("-", "_")) for p in paths}
    assert {p.stem for p in templates.glob("*.html")} == covered | {"base", "error"}
    with unified_turn_server() as h, sync_playwright() as driver, driver.chromium.launch() as browser:
        page = browser.new_page(viewport={"width": 1366, "height": 900})
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(h.base + "/") else route.abort())
        page.goto(h.base + "/settings", wait_until="domcontentloaded")
        settings = eventually(page.locator("[data-settings-tab]"),
                              lambda at: at.evaluate_all("els => els.map(e => e.dataset.settingsTab)"),
                              lambda names: "account" in names and "appearance" in names)
        paths.update("/settings?tab=" + name for name in settings if name != "x")
        paths.add("/x?tab=settings")
        for path in sorted(paths):
            response = page.goto(h.base + path, wait_until="load")
            assert response.ok, (path, response.status)
            if path not in ("/login", "/invite", "/second-factor"):
                page.wait_for_function("() => !!document.querySelector('.sidebar')?._x_dataStack", timeout=15000)
                expect(page.locator(".sidebar")).to_have_count(1)
            assert single_menu(page), path
        page.goto(h.base + "/settings?tab=appearance", wait_until="load")
        page.locator(".settings-nav").wait_for()
        assert single_menu(page)
        page.evaluate("""() => {
            const extra = document.createElement('nav');
            extra.style.cssText = 'position:fixed;inset:0;width:140px;height:500px';
            document.body.append(extra);
        }""")
        assert not single_menu(page)


def test_the_tabs_keep_their_words_on_a_narrow_menu():
    """The owner chose words. On a menu he had made narrower they had turned into icons (2026-12-20)."""
    read = """() => [...document.querySelectorAll('.sidebar .shell-views [role=tab]')].map(tab => {
        const word = tab.querySelector('.view-name'), box = tab.getBoundingClientRect(), text = document.createRange();
        text.selectNodeContents(word);
        const at = text.getBoundingClientRect();
        return {seen: word.offsetWidth > 0, inside: at.left >= box.left - .5 && at.right <= box.right + .5,
                size: parseFloat(getComputedStyle(word).fontSize), icon: !!tab.querySelector('.view-icon').offsetWidth};
    })"""
    with unified_turn_server() as harness, sync_playwright() as driver, driver.chromium.launch() as browser:
        for lang in ("en", "ar"):
            for width in (200, 215, 248):
                context = browser.new_context(viewport={"width": 1180, "height": 900})
                context.add_cookies([{"name": "kazma-lang", "value": lang, "url": harness.base}])
                context.add_init_script(f"localStorage.setItem('kazma.col.shell-sidebar', '{width}')")
                page = context.new_page()
                page.goto(harness.base + "/memory", wait_until="domcontentloaded")
                page.locator("#view-settings").wait_for()
                page.wait_for_function("w => Math.abs(document.querySelector('.sidebar').offsetWidth - w) < 3", arg=width)
                for tab in eventually(page, lambda page: page.evaluate(read), lambda tabs: len(tabs) == 3):
                    assert tab["seen"] and tab["inside"] and not tab["icon"] and tab["size"] >= 11, (lang, width, tab)
                context.close()
