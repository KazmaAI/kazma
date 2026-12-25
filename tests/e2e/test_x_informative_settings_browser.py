"""An Informative card kept in Studio survives a Settings save of another field."""

from __future__ import annotations

import pytest

pytest.importorskip("playwright")
pytest.importorskip("uvicorn")

from tests.e2e._unified_turn_harness import unified_turn_server  # noqa: E402
from tests.e2e._waits import expect  # noqa: E402

pytestmark = [pytest.mark.e2e, pytest.mark.slow]


def test_an_informative_card_survives_a_settings_save_of_another_field():
    from playwright.sync_api import sync_playwright

    card = {
        "schema_version": 2, "id": "harbor", "target": "Harbor", "match": ["harbor"],
        "side": "informative", "mood": "dry", "allow_draft": True, "libraries": ["harbor-notes"],
    }
    with unified_turn_server() as harness, sync_playwright() as playwright:
        from kazma_core.config_store import get_config_store
        from kazma_core.stores.knowledge import get_knowledge_store
        from kazma_core.tenant_context import tenant_scope

        with tenant_scope("default"):
            get_knowledge_store().create_library("harbor-notes", "Harbor notes")
            get_config_store().set("connectors.x.reply.subjects", [card])
            get_config_store().set("connectors.x.reply.mode", "draft")
            get_config_store().set("connectors.x.reply.enabled", False)
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_context(viewport={"width": 1280, "height": 900}).new_page()
            page.goto(harness.base + "/settings?tab=x&section=limits", wait_until="domcontentloaded")
            page.wait_for_url("**/x?tab=settings*")
            page.locator('#settings-root').wait_for()
            page.wait_for_function(
                "() => { const el = document.querySelector('#settings-root');"
                " return el && Alpine.$data(el).xReplyLoaded; }",
                timeout=30000,
            )
            page.locator("#xr-group-pace > summary").click()
            expect(page.locator("#xr-poll")).to_have_value("10")
            page.locator("#xr-poll").fill("15")
            page.locator(".x-controls button.btn-primary", has_text="Apply changes").click()
            page.wait_for_function(
                "() => { const d = Alpine.$data(document.querySelector('#settings-root'));"
                " return d && !d.xReplySaving && !(d.xReplyProblems || []).length"
                " && Number(d.xReply.poll_interval_s) === 900; }",
                timeout=30000,
            )
            with tenant_scope("default"):
                stored = get_config_store().get("connectors.x.reply.subjects")
                interval = get_config_store().get("connectors.x.reply.poll_interval_s")
            assert interval == 900
            assert stored and stored[0]["id"] == "harbor" and stored[0]["libraries"] == ["harbor-notes"]
        finally:
            browser.close()


# The owner's override of the release qualification, beside Mode on this same
# Settings -> X page, in English and Arabic. Its cases are in their own
# module, run here with this file's browser job.
from tests.e2e._x_owner_override_browser_cases import (  # noqa: E402,F401
    test_the_owner_override_switch_asks_first_and_x_agent_says_it_is_on,
)


def test_choose_voice_and_review_before_using_facts():
    from playwright.sync_api import sync_playwright
    from kazma_ui.i18n import t

    from tests.e2e._x_one_menu_browser_cases import show_workday

    def preview(proposal):
        return lambda route: route.fulfill(json={"ok": True, "suggestion": proposal})

    with unified_turn_server() as harness, sync_playwright() as driver, driver.chromium.launch() as browser:
        for lang, name, choice in (("en", "Pine", "we"), ("ar", "Kazma", "female")):
            ctx = browser.new_context(viewport={"width": 375, "height": 880})
            ctx.add_cookies([dict(name="kazma-lang", value=lang, url=harness.base)])
            ctx.route("**/*", lambda r: r.continue_() if r.request.url.startswith(harness.base + "/") else r.abort())
            page = ctx.new_page()
            page.set_default_timeout(12000)
            show_workday(page, lang)
            words = "We make pottery." if lang == "en" else "نعمل في الكويت."
            page.route("**/api/x/reply/preview", preview(words))
            page.goto(harness.base + "/x?tab=settings", wait_until="domcontentloaded")
            page.locator("#xr-open-subjects").click()
            # Account and subjects arrive on separate requests. A late status
            # response would otherwise overwrite the fixture's verified handle.
            page.wait_for_function("""() => {
                const vm = Alpine.$data(document.querySelector('#settings-root'));
                return vm.xReplyLoaded && vm.xStatusLoaded && vm.xStatus.verified_username === 'bay_shop';
            }""")
            page.evaluate("""name => {
                const vm = Alpine.$data(document.querySelector('#settings-root'));
                vm.xStatus.verified_username = name + 'AI';
                vm.xReply.subjects[0].target = name;
                vm.xReplyOpen = 0;
            }""", name)
            page.get_by_text(t("x_studio.account_suggest", lang), exact=True).first.wait_for()
            voice = page.locator("#xr-voice-0")
            expect(voice).to_have_value("")
            voice.select_option(choice)
            page.get_by_text(t("x_studio.account_propose", lang), exact=True).first.click()
            use = page.get_by_text(t("x_studio.account_use", lang), exact=True).first
            use.wait_for()
            expect(page.locator("#xr-facts-0")).to_have_value("")
            use.click()
            page.wait_for_function("words => document.querySelector('#xr-facts-0').value === words", arg=words)
            saved = page.evaluate("Alpine.$data(document.querySelector('#settings-root')).xReplySubjectPayload()[0]")
            assert saved["account_voice"] == choice and saved["account_facts"] == words
            ctx.close()
