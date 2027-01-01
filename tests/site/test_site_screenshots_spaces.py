"""Capture Spaces for kazma.ai, with real sessions in the isolated site harness."""

from __future__ import annotations

import os
from unittest.mock import AsyncMock

import pytest

if not os.environ.get("KAZMA_SITE_SHOTS_DIR"):
    pytest.skip("website screenshots: run scripts/site_screenshots.py", allow_module_level=True)

from tests.e2e._waits import expect  # noqa: E402
from tests.e2e.test_people_page_browser import _settings_loaded, _t  # noqa: E402
from tests.site import test_site_screenshots as site  # noqa: E402

if site.AR:
    NOURA, SARA, YOUSEF = "نورة العتيبي", "سارة كيم", "يوسف حداد"
    FAMILY, TEAM, TRAVEL = "العائلة", "فريق المنتج", "خطط السفر"
    TURNS = (
        (NOURA, "متى موعد الإصدار القادم؟", "يوم الجمعة، بعد المراجعة الأخيرة لفهرس البحث."),
        (site.DEMO_NAME, site.QUICK[0][0], "شكراً يا سارة على مراجعة البحث. بفضلك انتبهنا إلى العمود الناقص في الفهرس."),
        (SARA, "أضف صفحة البحث إلى قائمة الإصدار، وذكّرنا يوم الاثنين.",
         "أين أحفظ قائمة الإصدار، وفي أي ساعة أذكّركم يوم الاثنين؟"),
    )
else:
    NOURA, SARA, YOUSEF = "Noura Al-Otaibi", "Sara Kim", "Yousef Haddad"
    FAMILY, TEAM, TRAVEL = "Family", "Product team", "Travel plans"
    TURNS = (
        (NOURA, "When is the next release?", "Friday, after the final review of the search index."),
        (site.DEMO_NAME, site.QUICK[0][0], "Thanks for reviewing search, Sara. You caught the missing column in the index."),
        (SARA, "Add the search page to the release list, and remind us on Monday.",
         "Where should I save the release list, and what time on Monday should I remind you?"),
    )

MEMBERS = {FAMILY: (NOURA, YOUSEF), TEAM: (NOURA, SARA, YOUSEF), TRAVEL: (SARA,)}


def _seed():
    from kazma_core.spaces import identity, people, scope

    owner = scope.OWNER_ACCOUNT_ID
    identity.set_display_name(owner, site.DEMO_NAME)
    ids = {name: people.create_person(name, "demo-only-password", by=owner)["id"]
           for name in (NOURA, SARA, YOUSEF)}
    spaces = {}
    for name, members in MEMBERS.items():
        spaces[name] = identity.create_space(name, created_by=owner)["id"]
        for member in members:
            identity.add_member(spaces[name], ids[member])
    return ids, spaces


def _page(browser, base, name, user_id):
    from kazma_core.security import web_sessions

    role = "admin" if name == site.DEMO_NAME else "operator"
    session = web_sessions.create_session(role=role, actor="login", username=name, user_id=user_id)
    ctx = browser.new_context(viewport={"width": site.WIDTH, "height": site.HEIGHT},
                              device_scale_factor=2, color_scheme=site.THEME)
    ctx.add_cookies([{"name": "kazma-lang", "value": site.LANG, "url": base},
                     {"name": web_sessions.SESSION_COOKIE, "value": session, "url": base}])
    ctx.route("**/*", lambda r: r.continue_() if r.request.url.startswith(base + "/") else r.abort())
    pg = ctx.new_page()
    pg.route("**/api/setup/status", lambda r: r.fulfill(json={"ready": True}))
    return pg


def _chat(browser, base, admin, ids, team):
    url = f"{base}/chat?space={team}"
    for i, (name, question, answer) in enumerate(TURNS):
        pg = admin if name == site.DEMO_NAME else _page(browser, base, name, ids[name])
        pg.goto(url, wait_until="load")
        expect(pg.locator("#account-name")).to_have_text(name)
        expect(pg.locator("#space-name")).to_have_text(TEAM)
        pg.wait_for_function("() => !!window.KazmaChat?.memoryChoiceState?.().chat")
        if i:
            expect(pg.locator(".message-assistant").last).to_contain_text(TURNS[i - 1][2])
        site._send(pg, question)
        expect(pg.locator(".message-assistant").last).to_contain_text(answer)
        expect(pg.locator(".turn-header.is-completed")).to_have_count(i + 1)
        if not i:
            session = pg.evaluate("() => window.KazmaChat.currentSessionId()")
            assert session
            url += f"&s={session}"

    # Read the saved conversation as Layla, including author tags from history.
    admin.goto(url, wait_until="load")
    rows = admin.locator(".message-user[data-person-colour]")
    expect(rows.locator(".message-author")).to_have_text([NOURA, _t("colours.you", site.LANG), SARA])
    expect(rows.locator(".message-text")).to_have_text([q for _, q, _ in TURNS])
    expect(admin.locator(".message-assistant")).to_contain_text([a for _, _, a in TURNS])
    colours = {row.get_attribute("data-person-colour") for row in rows.all()}
    assert len(colours) == 3 and "none" not in colours
    pages = admin.locator(".shell-views button").first
    pages.click()
    expect(pages).to_have_attribute("aria-selected", "true")
    admin.locator("#space-switcher").click()
    menu = admin.locator("#space-options")
    expect(menu).to_be_visible()
    # identity.spaces_of puts the personal space first, then sorts the translated names.
    expect(menu.locator("bdi")).to_have_text([_t("spaces.personal", site.LANG), *sorted(MEMBERS)])
    expect(menu.locator('[aria-checked="true"] bdi')).to_have_text(TEAM)
    site._shot(admin, "spaces")
    expect(menu).to_be_visible()


def _people(pg, base, ids, spaces):
    pg.goto(f"{base}/settings?space=default", wait_until="domcontentloaded")
    _settings_loaded(pg)
    pg.locator(".settings-tab", has_text=_t("settings.tab_people", site.LANG)).click()
    expect(pg.locator("#settings-people")).to_be_visible()
    for name, account in ids.items():
        expect(pg.locator(f'[data-person="{account}"]')).to_contain_text(name)
        for space, members in MEMBERS.items():
            if name in members:
                expect(pg.locator(f'[data-person-spaces="{account}"]')).to_contain_text(space)
    expect(pg.locator("#people-invitations .empty-state")).to_be_visible()
    expect(pg.locator("#invite-make")).to_be_in_viewport(ratio=1)
    expect(pg.locator("#invite-email")).to_have_value("")
    expect(pg.locator("[data-invite-link]")).to_be_hidden()
    site._shot(pg, "spaces-people")

    shared = pg.locator("#people-shared-spaces")
    shared.evaluate("el => el.scrollIntoView({block:'start', behavior:'instant'})")
    expect(shared.locator("h3")).to_be_in_viewport()
    for name, members in MEMBERS.items():
        row = shared.locator(f'[data-shared-space="{spaces[name]}"]')
        expect(row).to_contain_text(name)
        expect(row.locator("[data-space-member]")).to_have_count(len(members) + 1)
        expect(row).to_be_in_viewport(ratio=1)
    site._shot(pg, "spaces-shared")


def test_site_shots_spaces(monkeypatch):
    from kazma_core.config_store import get_config_store
    from kazma_core.mcp.manager import AsyncMCPManager
    from kazma_core.security import web_sessions
    from kazma_core.spaces import scope
    from kazma_gateway import chat_adapters
    from kazma_ui import routes_voice
    from playwright.sync_api import sync_playwright

    def disabled(store, platform):
        return chat_adapters._PlatformSettings(platform=platform, enabled=False)

    monkeypatch.setattr(chat_adapters, "_read_platform_settings", disabled)
    monkeypatch.setattr(AsyncMCPManager, "connect_from_config", AsyncMock(return_value=0))
    monkeypatch.setattr(routes_voice, "_edge_voices", AsyncMock(return_value=list(routes_voice._EDGE_FALLBACK_VOICES)))
    monkeypatch.setattr(site.harness, "HARNESS_MODEL", site.MODEL)
    script = site.SiteScript()
    script.scenarios = {q: ([], a) for _, q, a in TURNS}
    with site.unified_turn_server(script) as h, sync_playwright() as p:
        assert os.environ["KAZMA_DATA_DIR"] == h.data_dir
        os.environ["KAZMA_SECRET"] = "spaces-site-test-" + "x" * 24
        cs = get_config_store()
        cs.set("appearance.theme", site.THEME, category="appearance")
        providers = cs.get("providers.list")
        providers[0]["display_name"] = "DeepSeek"
        cs.set("providers.list", providers, category="providers")
        scope.set_enforced(True)
        try:
            ids, spaces = _seed()
            with p.chromium.launch() as browser:
                admin = _page(browser, h.base, site.DEMO_NAME, web_sessions.OWNER_USER_ID)
                _people(admin, h.base, ids, spaces)
                _chat(browser, h.base, admin, ids, spaces[TEAM])
        finally:
            scope.set_enforced(False)
