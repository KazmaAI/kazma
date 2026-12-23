"""Settings in labelled groups, and My account's session list, in a real
browser (2026-12-04, the owner).

Reached by the sidebar (soft navigation runs the page scripts again), in
English and Arabic:

* every tab is in its group, under its group's label, and opens its panel;
* the old deep links -- ``?tab=connectors``, ``?tab=models``,
  ``?tab=embedder`` and plain tab names -- still open the right tab when an
  in-app link is followed;
* a phone shows one picker with the same groups, and it opens the tab;
* My account lists this device first, then the most recently used, five
  of them, with "Show N more" (in its plural form) opening the rest and
  "Show fewer" closing them; each row names the device and when.
"""

from __future__ import annotations

from tests.e2e._shell_navigation import open_settings
import os
import time

import pytest

pytest.importorskip("playwright.sync_api")

from tests.e2e._unified_turn_harness import Script, unified_turn_server  # noqa: E402
from tests.e2e._waits import containing, eventually, expect, stays_absent, stays_hidden  # noqa: E402

pytestmark = [pytest.mark.e2e]

#: The list, as the owner sees it with Spaces off: each section's label key
#: and its tabs, in order.
GROUPS = [
    ("account", "settings.area_account", ["account"]),
    ("space", "settings.area_space", ["email", "x"]),
    ("ai", "settings.group_ai", ["providers_connectors", "agent", "memory", "voice"]),
    ("tools", "settings.group_tools", ["tools", "mcp", "skills", "documents"]),
    ("interface", "settings.group_interface", ["appearance", "shortcuts"]),
    ("operations", "settings.group_operations", ["system", "alerts", "backup", "import", "packages"]),
]

ROOT_JS = "document.querySelector('#settings-root')._x_dataStack[0]"


def _t(key: str, lang: str) -> str:
    from kazma_ui.i18n import t

    return t(key, lang)


def _sign_in_on() -> None:
    """Sign-in on, so the browser holds a session of its own (the harness
    runs with it off and puts the variable back)."""
    os.environ["KAZMA_SECRET"] = "settings-groups-test-secret-" + "x" * 24


def _soft_nav(pg, href: str) -> None:
    if pg.evaluate("p => location.pathname === p", href):
        return
    pg.evaluate(
        "(href) => document.querySelector('.sidebar .nav-links a[href=\"' + href + '\"]').click()", href)
    pg.wait_for_function("(p) => location.pathname === p", arg=href, timeout=20000)


def _settings_loaded(pg) -> None:
    pg.locator("#settings-root.settings-shell").wait_for(state="attached", timeout=30000)
    pg.wait_for_function(
        "() => { const el = document.querySelector('#settings-root');"
        " return el && el._x_dataStack && !el._x_dataStack[0].loading; }", timeout=30000)


def _visit_x_and_return(pg):
    pg.wait_for_url("**/x?tab=settings")
    pg.locator(".xr-list").wait_for()
    expect(pg.locator("#xs-tab-settings")).to_have_attribute("aria-selected", "true")
    expect(pg.locator(".xs-tabs [aria-selected=true]")).to_have_count(1)
    stays_absent(pg.locator(".page-body nav.settings-nav"))
    assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    pg.go_back()
    pg.wait_for_url("**/settings*")
    _settings_loaded(pg)


def _open_by_sidebar(pg, base: str) -> None:
    # The Voice tab requests the provider's catalog. Layout tests stay local.
    pg.route("**/api/voice/voices**", lambda route: route.fulfill(json=[]))
    pg.goto(f"{base}/chat", wait_until="domcontentloaded")
    pg.wait_for_function("() => !!window.Alpine", timeout=20000)
    open_settings(pg)
    _settings_loaded(pg)


def _follow_in_app_link(pg, href: str) -> None:
    """An in-app link (the bell's, a page's), followed the way nav.js
    follows it: a click on an anchor of this site."""
    pg.evaluate("""(href) => { const a = document.createElement('a'); a.href = href;
        a.textContent = 'go'; document.querySelector('.page-body').appendChild(a); a.click(); }""", href)
    pg.wait_for_function("(h) => location.pathname + location.search === h || location.pathname === '/settings'",
                         arg=href, timeout=20000)
    _settings_loaded(pg)


def _tab(pg) -> str:
    return pg.evaluate(f"() => {ROOT_JS}.tab")


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_every_tab_is_in_its_group_and_opens(lang):
    from playwright.sync_api import sync_playwright

    errors: list[str] = []
    with unified_turn_server(Script(steps=[], final="ok")) as h, sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            context = browser.new_context(viewport={"width": 1366, "height": 900})
            context.add_cookies([{"name": "kazma-lang", "value": lang, "url": h.base}])
            pg = context.new_page()
            pg.on("pageerror", lambda exc: errors.append(str(exc)))
            _open_by_sidebar(pg, h.base)
            assert pg.evaluate("() => document.documentElement.lang") == lang

            nav = pg.locator("nav.settings-nav")
            expect(nav).to_be_visible()
            stays_hidden(pg.locator("#settings-nav-select"), "the phone's picker on a wide page")
            for section, label_key, tabs in GROUPS:
                if section in ("account", "space"):
                    holder = nav.locator(f".settings-area[data-area='{section}']")
                    label = holder.locator(f"#settings-area-{section}")
                else:
                    holder = nav.locator(f".settings-area[data-area='install'] .settings-section[data-section='{section}']")
                    label = holder.locator(f"#settings-section-{section}")
                eventually(label, lambda at: at.inner_text(),
                    lambda said: said.strip().casefold() == _t(label_key, lang).casefold(), str(section))
                listed = holder.locator("[role='tablist'] button.settings-tab").evaluate_all(
                    "(bs) => bs.map((b) => b.dataset.settingsTab)")
                assert listed == tabs, (section, listed)
                # The tablist is named by its group's label.
                expect(holder.locator("[role='tablist']")).to_have_attribute("aria-labelledby", label.get_attribute("id"))
                for tab in tabs:
                    button = holder.locator(f"[data-settings-tab='{tab}']")
                    expect(button).to_contain_text(_t(f"settings.tab_{tab}", lang), use_inner_text=True)
                    button.click()
                    if tab == "x":
                        _visit_x_and_return(pg)
                        continue
                    pg.wait_for_function(f"(t) => {ROOT_JS}.tab === t", arg=tab, timeout=20000)
                    expect(button).to_have_attribute("aria-selected", "true")
                    expect(nav.locator("button.settings-tab[aria-selected='true']")).to_have_count(1)
            eventually(pg.locator("#settings-area-install"), lambda at: at.inner_text(),
                lambda said: said.strip().casefold() == _t("settings.area_install", lang).casefold())

            # The providers tab's own sub-tabs: the same pills, as tabs.
            nav.locator("[data-settings-tab='providers_connectors']").click()
            sub = pg.locator(".settings-subtabs[role='tablist']")
            sub.wait_for(state="visible", timeout=20000)
            pg.locator("#hub-subtab-models").click()
            expect(pg.locator("#hub-subtab-models")).to_have_attribute("aria-selected", "true")
            expect(pg.locator("#hub-subtab-providers")).to_have_attribute("aria-selected", "false")
            expect(pg.locator("#hub-subtab-models")).to_have_attribute("class", containing("active"))
        finally:
            browser.close()
    assert errors == [], errors


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_the_tab_groups_say_how_they_are_laid_out(lang):
    """13 Dec owner decision: every desktop keeps a vertical list beside the form.

    The old 4 Dec layout jumped above the form at 1359px. Check physical position,
    all tab groups and the selected section on both sides of both boundaries.
    """
    from playwright.sync_api import sync_playwright

    layout = """() => {
        const nav = document.querySelector('nav.settings-nav');
        const form = document.querySelector('.settings-content');
        const tabs = [...nav.querySelectorAll('[role=tablist]')];
        const box = nav.getBoundingClientRect(), panel = form.getBoundingClientRect();
        const beside = document.dir === 'rtl' ? box.left >= panel.right : box.right <= panel.left;
        return {
            beside: beside && box.width > 0 && panel.width > 0 && nav.closest('.sidebar') !== null,
            vertical: tabs.length > 0 && tabs.every(t => t.getAttribute('aria-orientation') === 'vertical'
                && getComputedStyle(t).flexDirection === 'column'),
            fits: nav.scrollWidth <= nav.clientWidth + 1 && form.scrollWidth <= form.clientWidth + 1
                && document.querySelector('.page-body').scrollWidth <= document.querySelector('.page-body').clientWidth + 1,
            sticky: nav.closest('.sidebar') !== null && getComputedStyle(nav).overflowY === 'auto'
        };
    }"""
    errors: list[str] = []
    with unified_turn_server(Script(steps=[], final="ok")) as h, sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            context.add_cookies([{"name": "kazma-lang", "value": lang, "url": h.base}])
            context.add_init_script("localStorage.setItem('kazma.col.settings-nav', '420')")
            pg = context.new_page()
            pg.on("pageerror", lambda exc: errors.append(str(exc)))
            _open_by_sidebar(pg, h.base)
            pg.locator('[data-settings-tab="account"]').first.click()
            pg.wait_for_function(f"() => {ROOT_JS}.tab === 'account'")
            nav = pg.locator("nav.settings-nav")
            picker = pg.locator("#settings-nav-select")
            handle = pg.locator('.col-resizer[data-col="settings-nav"]')
            for width in (1440, 1360, 1359, 1200, 1024, 821, 820, 821, 1280, 1440):
                pg.set_viewport_size({"width": width, "height": 900})
                pg.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done())))")
                assert _tab(pg) == "account"
                expect(picker).to_have_count(0)
                expect(handle).to_have_count(0)
                expect(nav).to_be_visible()
                if width == 820:
                    expect(pg.locator(".sidebar.mobile-open")).to_have_count(0)
                    continue
                pg.wait_for_function("""() => document.querySelector('.sidebar').getAnimations().every(
                    a => a.playState !== 'running')""")
                state = pg.evaluate(layout)
                assert all(state.values()), (lang, width, state)
                if width == 1440:
                    eventually(nav, lambda at: at.bounding_box()["width"],
                               lambda wide: wide <= pg.locator(".sidebar").bounding_box()["width"] < 420)
            # Check every permitted section with the least desktop room.
            pg.set_viewport_size({"width": 821, "height": 900})
            for button in nav.locator("[data-settings-tab]").all():
                name = button.get_attribute("data-settings-tab")
                button.click()
                if name == "x":
                    _visit_x_and_return(pg)
                else:
                    pg.wait_for_function(f"(t) => {ROOT_JS}?.tab === t", arg=name, timeout=10000)
                expect(pg.locator(".settings-content"), str((name, pg.url))).to_have_count(1)
                pg.wait_for_function("""() => document.getAnimations().every(a =>
                    !a.effect?.target?.closest('.settings-content') ||
                    a.effect.getTiming().iterations === Infinity || a.playState !== 'running'
                )""", timeout=5000)
                state = pg.evaluate(layout)
                assert all(state.values()), (lang, button.get_attribute("data-settings-tab"), state)
            # A regression that leaves the accessible name intact but moves the list must fail.
            planted = pg.add_style_tag(content="nav.settings-nav { position:fixed !important; inset:0 !important; width:100vw !important }")
            assert not pg.evaluate(layout)["beside"]
            planted.evaluate("el => el.remove()")
            assert pg.evaluate(layout)["beside"]
        finally:
            browser.close()
    assert errors == [], errors


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_old_deep_links_open_the_right_tab(lang):
    from playwright.sync_api import sync_playwright

    links = [
        ("/settings?tab=connectors", "providers_connectors", "connectors"),
        ("/settings?tab=models", "providers_connectors", "models"),
        ("/settings?tab=embedder", "memory", None),
        ("/settings?tab=backup", "backup", None),
        ("/settings?tab=email", "email", None),
        ("/settings?tab=agent", "agent", None),
        ("/settings?tab=shortcuts", "shortcuts", None),
    ]
    with unified_turn_server(Script(steps=[], final="ok")) as h, sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            context = browser.new_context(viewport={"width": 1366, "height": 900})
            context.add_cookies([{"name": "kazma-lang", "value": lang, "url": h.base}])
            pg = context.new_page()
            pg.goto(f"{h.base}/chat", wait_until="domcontentloaded")
            pg.wait_for_function("() => !!window.Alpine", timeout=20000)
            for href, tab, subtab in links:
                _soft_nav(pg, "/chat")
                _follow_in_app_link(pg, href)
                pg.wait_for_function(f"(t) => {ROOT_JS}.tab === t", arg=tab, timeout=20000)
                expect(pg.locator(f"nav.settings-nav [data-settings-tab='{tab}']"),
                    str(href)).to_have_attribute("aria-selected", "true")
                if subtab:
                    assert pg.evaluate(f"() => {ROOT_JS}.hubSubtab") == subtab, href
                # A direct load of the same address opens it too.
                pg.goto(f"{h.base}{href}", wait_until="domcontentloaded")
                _settings_loaded(pg)
                pg.wait_for_function(f"(t) => {ROOT_JS}.tab === t", arg=tab, timeout=20000)
        finally:
            browser.close()


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_a_phone_shows_the_same_groups_in_the_drawer(lang):
    from playwright.sync_api import sync_playwright

    with unified_turn_server(Script(steps=[], final="ok")) as h, sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
            context.add_cookies([{"name": "kazma-lang", "value": lang, "url": h.base}])
            pg = context.new_page()
            _open_by_sidebar(pg, h.base)
            stays_absent(pg.locator("#settings-nav-select"))
            for dest in ("backup", "account"):
                pg.locator(".hamburger-btn").click()
                nav = pg.locator(".sidebar.mobile-open nav.settings-nav")
                nav.wait_for()
                groups = nav.locator("[role=tablist]").evaluate_all("""lists => lists.map(g => [
                    document.getElementById(g.getAttribute('aria-labelledby')).innerText.trim(),
                    [...g.querySelectorAll('[data-settings-tab]')].map(b => b.dataset.settingsTab)])""")
                assert groups == [[_t(key, lang), tabs] for _section, key, tabs in GROUPS]
                expect(nav.locator(".active")).to_have_attribute("data-settings-tab", _tab(pg))
                nav.locator("#settings-tab-" + dest).click()
                pg.wait_for_function(f"() => {ROOT_JS}.tab === '{dest}'")
                pg.locator(".sidebar.mobile-open").wait_for(state="hidden")
        finally:
            browser.close()


def test_a_tab_pressed_while_settings_load_stays_open():
    """The page opens the tab of its address once its settings are read. A
    tab pressed before that was left for the address's one: Packages went
    back to My account under the reader (2026-12-23)."""
    from playwright.sync_api import sync_playwright

    with unified_turn_server(Script(steps=[], final="ok")) as h, sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            pg = browser.new_page()
            held: list = []
            pg.route("**/api/settings", lambda route: held.append(route))
            with pg.expect_request("**/api/settings"):
                pg.goto(f"{h.base}/settings?tab=appearance", wait_until="domcontentloaded")
            pressed = pg.locator("nav.settings-nav #settings-tab-shortcuts")
            pressed.click()
            expect(pressed).to_have_attribute("aria-selected", "true")
            for route in held:
                route.continue_()
            # The page opens the address's tab in the same step that ends the load.
            _settings_loaded(pg)
            assert _tab(pg) == "shortcuts"
            # Control: with no press, the address's tab opens.
            pg.unroute("**/api/settings")
            pg.goto(f"{h.base}/settings?tab=appearance", wait_until="domcontentloaded")
            _settings_loaded(pg)
            assert _tab(pg) == "appearance"
        finally:
            browser.close()


def _plant_sessions() -> list[str]:
    """Six more of the owner's sessions, each last used at its own time:
    the order the list must show after this device."""
    from kazma_core.security import web_sessions

    plan = [  # (browser, os, minutes ago)
        ("firefox", "linux", 300),
        ("safari", "ios", 2),       # the most recent after this device
        ("chrome", "android", 60),
        ("edge", "windows", 1440),
        ("", "", 30),               # an unknown device
        ("opera", "macos", 4000),
    ]
    from kazma_core.config_store import get_config_store

    now = time.time()
    for browser_code, os_code, minutes in plan:
        sid = web_sessions.create_session(role="admin", actor="auto-cookie", via="local_network",
                                          device={"browser": browser_code, "os": os_code})
        key = web_sessions.SESSION_KEY_PREFIX + web_sessions._hash(sid)
        # Each began a week ago, in reverse of the order it was used in.
        payload = dict(get_config_store().get(key))
        payload["created_at"] = now - 7 * 86400 - minutes
        get_config_store().set(key, payload, category="auth")
        web_sessions._cache_evict(key)
        web_sessions._note_seen(key, now - minutes * 60)
    order = sorted(plan, key=lambda row: row[2])
    return [f"{b}/{o}" for b, o, _m in order]


def _device_words(browser_code: str, os_code: str, lang: str) -> str:
    browsers = {"edge": "Edge", "chrome": "Chrome", "firefox": "Firefox", "safari": "Safari", "opera": "Opera"}
    systems = {"windows": "Windows", "macos": "macOS", "ios": "iOS", "android": "Android", "linux": "Linux"}
    if not browser_code:
        return _t("settings.session_unknown_device", lang)
    return _t("settings.session_device", lang).replace("{browser}", browsers[browser_code]).replace(
        "{os}", systems[os_code])


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_this_device_first_then_five_then_show_more(lang):
    from playwright.sync_api import sync_playwright

    with unified_turn_server(Script(steps=[], final="ok")) as h, sync_playwright() as p:
        _sign_in_on()
        browser = p.chromium.launch()
        try:
            context = browser.new_context(viewport={"width": 1366, "height": 900})
            context.add_cookies([{"name": "kazma-lang", "value": lang, "url": h.base}])
            pg = context.new_page()
            # The first page a loopback browser opens mints the owner's sign-in.
            pg.goto(f"{h.base}/chat", wait_until="domcontentloaded")
            pg.wait_for_function("() => !!window.Alpine", timeout=20000)
            expected_after_here = _plant_sessions()
            open_settings(pg)
            _settings_loaded(pg)
            pg.locator("nav.settings-nav [data-settings-tab='account']").click()
            rows = pg.locator("#account-sessions .session-row")
            rows.first.wait_for(state="visible", timeout=20000)

            expect(rows).to_have_count(5)
            first = rows.nth(0)
            expect(first).to_have_attribute("data-session-current", "true")
            expect(first).to_contain_text(_t("settings.session_this_device", lang), use_inner_text=True)
            # Chromium on this machine: a browser and a system the list names.
            expect(first.locator(".session-device")).not_to_contain_text(_t("settings.session_unknown_device", lang),
                use_inner_text=True)
            stays_hidden(first.locator("[data-end-session]"))
            want = [_device_words(*code.split("/"), lang) for code in expected_after_here[:4]]
            for i, device in enumerate(want, start=1):
                expect(rows.nth(i).locator(".session-device")).to_have_text(device, use_inner_text=True)
            # Each row says when it was last used and when it began, in the
            # page's language, and has its own End with a name.
            second = rows.nth(1)
            whens = eventually(second.locator(".session-when"), lambda at: at.all_inner_texts(),
                               lambda whens: len(whens) == 2 and all(w.strip() for w in whens))
            assert _t("settings.session_last_active", lang).split("{when}")[0].strip() in whens[0]
            end = second.locator("[data-end-session]")
            expect(end).to_be_visible()
            expect(end).to_have_attribute("aria-label",
                _t("settings.session_end_label", lang).replace("{device}", want[0]))

            more = pg.locator("#account-sessions-more")
            # "Show more" names the list it opens (4 Dec review).
            controls = eventually(more, lambda at: at.get_attribute("aria-controls"))
            expect(pg.locator(f"#{controls} .session-row")).to_have_count(5)
            hidden = 2
            forms = {"en": _t("settings.sessions_show_more.two", "en"),
                     "ar": _t("settings.sessions_show_more.two", "ar")}
            expect(more).to_have_text(forms[lang].replace("{n}", str(hidden)), use_inner_text=True)
            expect(more).to_have_attribute("aria-expanded", "false")
            more.click()
            pg.wait_for_function("() => document.querySelectorAll('#account-sessions .session-row').length === 7",
                                 timeout=10000)
            expect(more).to_have_attribute("aria-expanded", "true")
            expect(more).to_have_text(_t("settings.sessions_show_less", lang), use_inner_text=True)
            for i, code in zip((5, 6), expected_after_here[4:], strict=True):
                expect(rows.nth(i).locator(".session-device")).to_have_text(
                    _device_words(*code.split("/"), lang), use_inner_text=True)
            more.click()
            pg.wait_for_function("() => document.querySelectorAll('#account-sessions .session-row').length === 5",
                                 timeout=10000)

            # No KazmaFormat (a page whose script failed to load): the rows
            # drawn then have no dates, and no dot is left where they were
            # (4 Dec review).
            pg.evaluate("() => { window.__fmt = window.KazmaFormat; window.KazmaFormat = undefined; }")
            more.click()
            pg.wait_for_function("() => document.querySelectorAll('#account-sessions .session-row').length === 7",
                                 timeout=10000)
            dots = rows.nth(6).locator(".session-meta > span").evaluate_all(
                "(spans) => spans.filter((s) => getComputedStyle(s).display !== 'none')"
                ".map((s) => [s.textContent, getComputedStyle(s, '::before').content])")
            assert dots and all(text.strip() for text, _dot in dots), dots
            assert len(dots) == 1 and dots[0][1] in ("none", "normal"), dots  # the origin alone, no dot
            pg.evaluate("() => { window.KazmaFormat = window.__fmt; }")
            more.click()
            pg.wait_for_function("() => document.querySelectorAll('#account-sessions .session-row').length === 5",
                                 timeout=10000)

            # Ending one: the list reads again, the rest in the same order.
            second.locator("[data-end-session]").click()
            pg.locator(".modal-footer button", has_text=_t("sign_in.end", lang)).first.click()
            pg.wait_for_function(
                "(n) => { const b = document.querySelector('#account-sessions-more');"
                " return b && getComputedStyle(b).display !== 'none' && b.textContent.trim() === n; }",
                arg=_t("settings.sessions_show_more.one", lang).replace("{n}", "1"), timeout=20000)
            expect(rows.nth(1).locator(".session-device")).to_have_text(want[1], use_inner_text=True)
        finally:
            browser.close()


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_no_sessions_keeps_its_empty_state(lang):
    """Sign-in off: no session of one's own, the list says so as before."""
    from playwright.sync_api import sync_playwright

    with unified_turn_server(Script(steps=[], final="ok")) as h, sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            context = browser.new_context(viewport={"width": 1366, "height": 900})
            context.add_cookies([{"name": "kazma-lang", "value": lang, "url": h.base}])
            pg = context.new_page()
            _open_by_sidebar(pg, h.base)
            pg.locator("nav.settings-nav [data-settings-tab='account']").click()
            empty = pg.locator("#account-sessions .empty-state")
            empty.wait_for(state="visible", timeout=20000)
            expect(empty).to_have_text(_t("settings.no_active_sessions", lang), use_inner_text=True)
            stays_absent(pg.locator("#account-sessions .session-row"))
            stays_hidden(pg.locator("#account-sessions-more"))
        finally:
            browser.close()
