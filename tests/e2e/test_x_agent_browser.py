"""Exercise the X operator controls with the isolated server and no X account."""

from __future__ import annotations

import pytest
from kazma_ui.i18n.catalog.x_studio import TRANSLATIONS
from playwright.sync_api import sync_playwright

from tests.e2e._unified_turn_harness import unified_turn_server
from tests.e2e._waits import at_rest, eventually, expect
from tests.e2e.test_pages_load_clean import _settle, page_problems

pytestmark = [pytest.mark.e2e, pytest.mark.slow]


def test_pause_and_resume_in_arabic_and_english():
    with unified_turn_server() as harness, sync_playwright() as driver:
        with driver.chromium.launch(headless=True) as browser:
            for language, width in (("en", 1280), ("ar", 375)):
                context = browser.new_context(viewport={"width": width, "height": 850})
                context.add_cookies([{"name": "kazma-lang", "value": language, "url": harness.base}])
                page = context.new_page()
                errors = []
                page.on("pageerror", lambda exc, captured=errors: captured.append(str(exc)))
                page.goto(harness.base + "/x", wait_until="domcontentloaded")
                _settle(page)
                page.set_default_timeout(6000)
                page.get_by_role("heading", name=TRANSLATIONS["x_studio.briefing"][language]).wait_for()
                page.get_by_text(TRANSLATIONS["x_studio.nothing_due"][language], exact=True).wait_for()
                page.get_by_role("button", name=TRANSLATIONS["x_studio.review_inbox"][language]).click()
                expect(page.locator("#xs-conversation-state [value=awaiting_approval]")).to_have_attribute(
                    "aria-pressed", "true")
                page.locator("#xs-tab-today").click()
                page.locator("#xs-tab-studio").click()
                text = ("هذه جملة عربية. " if language == "ar" else "Here is a sentence. ") * 30
                page.locator("#xs-text").fill(text)
                label = TRANSLATIONS["x_studio.split"][language]
                page.locator("summary", has_text=label).click()
                page.get_by_role("button", name=label, exact=True).click()
                if language == "ar":
                    # The previous session saved the English thread on this same account.
                    page.get_by_text(TRANSLATIONS["x_studio.replace_segments"][language], exact=True).wait_for()
                    eventually(page.locator("#xs-thread-0"), lambda at: at.input_value(),
                        lambda value: value.startswith("1/"))
                    page.locator(".modal-footer button", has_text=label).first.click()
                page.locator("#xs-thread-0").wait_for()
                eventually(page.locator("#xs-thread-0"), lambda at: at.input_value(),
                    lambda value: value.startswith("١/" if language == "ar" else "1/"))
                expect(page.locator("#xs-text")).to_have_value(text)
                page.locator("#xs-tab-today").click()
                page.wait_for_function("() => {const s = Alpine.$data(document.querySelector('.xs-wrap')); "
                                       "return !s._composerSaving && s._composerSignature() === s._composerSaved;}")
                pause = TRANSLATIONS["x_studio.pause_all"][language]
                saved = TRANSLATIONS["x_studio.writes_paused"][language]
                apply = TRANSLATIONS["x_studio.apply_controls"][language]
                page.get_by_role("button", name=pause, exact=True).click()
                page.get_by_text(saved, exact=True).wait_for()
                page.reload(wait_until="domcontentloaded")
                _settle(page)
                page.get_by_text(saved, exact=True).wait_for()
                page.locator("#xs-tab-settings").click()
                page.locator(".xr-list [data-section=publishing]").click()
                page.get_by_role("checkbox", name=pause, exact=True).uncheck()
                page.locator("#xs-level").select_option("watch")
                page.locator("#xs-group-quiet_group summary").click()
                page.get_by_label(TRANSLATIONS["x_studio.zone"][language]).fill("Asia/Kuwait")
                for label, value in (("quiet_start", "23:00"), ("quiet_end", "06:00")):
                    page.get_by_label(TRANSLATIONS["x_studio." + label][language]).fill(value)
                at_rest(page)
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
                page.get_by_role("button", name=apply, exact=True).click()
                page.locator(".modal-footer button", has_text=apply).first.click()
                page.get_by_role("button", name=pause, exact=True).wait_for()
                page.locator("#xs-level").wait_for(state="detached")
                page.reload(wait_until="domcontentloaded")
                _settle(page)
                page.locator("#xs-level").wait_for()
                expect(page.locator("#xs-level")).to_have_value("watch")
                expect(page.get_by_label(TRANSLATIONS["x_studio.quiet_start"][language])).to_have_value("23:00")
                assert not page_problems(page, "/x", errors)
                context.close()


# The settings tab and its one side menu. The cases are in their own module, run
# here with this file's browser job.
from tests.e2e._x_one_menu_browser_cases import (  # noqa: E402,F401
    test_x_one_menu,
)

from tests.e2e._x_inbox_browser_cases import test_x_inbox_card, test_x_inbox_versions  # noqa: E402,F401
from tests.e2e._x_inbox_browser_cases import test_x_inbox_decision  # noqa: E402,F401
from tests.e2e._x_inbox_browser_cases import test_x_inbox_list  # noqa: E402,F401
from tests.e2e._x_inbox_browser_cases import test_x_inbox_safeguards  # noqa: E402,F401
from tests.e2e._x_inbox_browser_cases import test_x_inbox_related_fields  # noqa: E402,F401
from tests.e2e._x_inbox_browser_cases import test_a_warning_reads_in_whole_words_on_a_phone  # noqa: E402,F401
