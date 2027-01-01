"""Settings -> Restore settings backup, in a browser (2026-10-01).

The owner downloads a backup, a setting changes, and the backup file is
picked: the page shows what will change (nothing written yet), writes the
harmless settings on Restore and a setting that decides something only once it
is ticked and a second dialog says yes, offers a restart (declined here: it
would stop the test's server), and offers to undo the restore -- which puts
both back as they were. The same file read in Arabic on a phone shows the
preview in Arabic, inside the screen.
Screenshots of the preview and the undo offer go to pytest's tmp_path.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

pytest.importorskip("playwright")
pytest.importorskip("uvicorn")

from tests.e2e._unified_turn_harness import (  # noqa: E402
    Harness,
    Script,
    unified_turn_server,
)
from tests.e2e._waits import at_rest, eventually, expect  # noqa: E402

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

KEY = "memory.v2.working_ttl_hours"
HARMLESS = "cron.timezone"
TICKED = "Restore the ticked settings"

_SAVE = """([k, v, c]) => window.kazmaSave('/api/settings/single',
    {method: 'PUT', body: {key: k, value: v, category: c}})"""
_READ = """(k) => fetch('/api/settings').then((r) => r.json()).then((all) => {
    for (const cat of Object.values(all)) { if (k in cat) return cat[k]; }
    return null;
})"""


@pytest.fixture
def harness() -> Iterator[Harness]:
    with unified_turn_server(Script(steps=[], final="ok")) as h:
        yield h


def _answer(pg, button: str, *words: str) -> None:
    """Press *button* in the open dialog, once it says *words*. (The Settings
    page holds other, hidden modals: the dialog is the one with a message.)"""
    dialog = pg.locator(".modal", has=pg.locator(".confirm-message"))
    dialog.wait_for(timeout=15000)
    text = eventually(dialog.locator(".confirm-message"), lambda at: at.inner_text(),
                      lambda said: said and all(word in said for word in words), str(words))
    dialog.locator(".modal-footer").get_by_role("button", name=button, exact=True).click()
    pg.wait_for_function(
        "(t) => { const el = document.querySelector('.modal .confirm-message');"
        " return !el || el.innerText !== t; }",
        arg=text, timeout=10000,
    )


def test_a_backup_restores_and_undoes_through_the_page(harness: Harness, tmp_path: Path) -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        try:
            pg = context.new_page()
            pg.goto(f"{harness.base}/settings?tab=system", wait_until="domcontentloaded", timeout=30000)
            pg.wait_for_function("() => !!window.kazmaSave && !!window.Alpine", timeout=30000)
            pg.evaluate(_SAVE, [KEY, 4, "memory"])
            pg.evaluate(_SAVE, [HARMLESS, "Asia/Kuwait", "cron"])
            backup = pg.evaluate("() => fetch('/api/settings/system/backup').then((r) => r.text())")
            assert "kazma_settings_backup: 1" in backup and f"{KEY}: 4" in backup
            pg.evaluate(_SAVE, [KEY, 9, "memory"])
            pg.evaluate(_SAVE, [HARMLESS, "Asia/Dubai", "cron"])
            file = tmp_path / "kazma-settings-2026-10-01.yaml"
            file.write_text(backup, encoding="utf-8")

            pg.set_input_files("#settings-restore-file", str(file))
            pg.locator(".modal .confirm-message").wait_for(timeout=15000)
            pg.screenshot(path=str(tmp_path / "restore-preview.png"))
            waiting = pg.locator(".restore-waiting fieldset")
            expect(waiting).to_have_count(1)
            expect(waiting.locator("input:checked")).to_have_count(0)
            expect(waiting.locator("li bdi")).to_have_text(["9", "4"])
            _answer(pg, "Restore", HARMLESS, "kazma-settings-2026-10-01.yaml", "Nothing is deleted")
            pg.get_by_text("Settings that will change: 0").wait_for(timeout=15000)
            box = pg.get_by_role("checkbox", name=KEY)
            assert pg.evaluate(_READ, HARMLESS) == "Asia/Kuwait" and pg.evaluate(_READ, KEY) == 9
            # By keyboard: the dialog holds the focus, and the first box follows its close button.
            pg.wait_for_function("() => !!document.activeElement.closest('.confirmation-layer')", timeout=10000)
            pg.keyboard.press("Tab")
            pg.keyboard.press("Space")
            expect(box).to_be_checked()
            _answer(pg, TICKED, "Settings that will change: 0")
            _answer(pg, "Cancel", KEY, "only if you know where this file comes from")
            _answer(pg, TICKED, "Settings that will change: 0")  # the tick is still there
            _answer(pg, TICKED, KEY, "only if you know where this file comes from")

            _answer(pg, "Cancel", "read when Kazma starts")  # the restart offer: declined
            assert pg.evaluate(_READ, KEY) == 4

            undo = pg.locator("button", has_text="Undo last restore")
            undo.wait_for(state="visible", timeout=10000)
            pg.screenshot(path=str(tmp_path / "restore-undo-offer.png"))
            undo.click()
            _answer(pg, "Undo", KEY, HARMLESS)
            _answer(pg, "Cancel")  # the restart offer again
            assert pg.evaluate(_READ, KEY) == 9 and pg.evaluate(_READ, HARMLESS) == "Asia/Dubai"
            pg.locator("button", has_text="Undo last restore").wait_for(state="hidden", timeout=10000)
        finally:
            context.close()
            browser.close()


def test_the_preview_reads_in_arabic(harness: Harness, tmp_path: Path) -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        host = harness.base.split("//", 1)[1].split(":", 1)[0]
        context = browser.new_context(viewport={"width": 375, "height": 812}, locale="en-US")
        context.add_cookies([{"name": "kazma-lang", "value": "ar", "domain": host, "path": "/"}])
        try:
            pg = context.new_page()
            pg.goto(f"{harness.base}/settings?tab=system", wait_until="domcontentloaded", timeout=30000)
            pg.wait_for_function("() => !!window.kazmaSave && !!window.Alpine", timeout=30000)
            assert pg.evaluate("() => document.documentElement.lang") == "ar"
            pg.evaluate(_SAVE, [KEY, 4, "memory"])
            backup = pg.evaluate("() => fetch('/api/settings/system/backup').then((r) => r.text())")
            pg.evaluate(_SAVE, [KEY, 9, "memory"])
            file = tmp_path / "backup.yaml"
            file.write_text(backup, encoding="utf-8")
            # Exercise the new reply even while the installed server still offers one button.
            plan = dict(changed=[], keys_to_reenter=[], keys_restored=[], waiting_digest="w",
                        messages=[dict(host="chat.example", name="demo")],
                        waiting=[dict(key=KEY, group="safety", changes=[dict(at=KEY, old="9", new="4")])])
            pg.route("**/system/restore?*", lambda route: route.fulfill(json={"status": "ok", "plan": plan}))
            pg.set_input_files("#settings-restore-file", str(file))
            pg.locator(".modal .confirm-message").wait_for(timeout=15000)
            pg.screenshot(path=str(tmp_path / "restore-preview-ar.png"))
            group = pg.locator(".restore-waiting")
            group.wait_for(timeout=5000)
            expect(group).to_contain_text("الموافقات والحدود والأمان")
            at_rest(pg)
            assert group.evaluate("(el) => getComputedStyle(el).direction") == "rtl"
            assert group.evaluate("(el) => { const b = el.closest('.modal-body'); return b.scrollWidth <= b.clientWidth; }")
            box = group.get_by_role("checkbox", name=KEY)
            expect(box).not_to_be_checked()
            pg.wait_for_function("() => !!document.activeElement.closest('.confirmation-layer')", timeout=5000)
            pg.keyboard.press("Tab")
            pg.keyboard.press("Space")
            expect(box).to_be_checked()
            _answer(pg, "استعادة الإعدادات المحددة", "ستذهب رسائلك إلى", "chat.example", "لا يُحذف شيء")
            _answer(pg, "إلغاء", "ستذهب رسائلك إلى", "chat.example", KEY)
            _answer(pg, "إلغاء", "الإعدادات التي ستتغير")
            assert pg.evaluate(_READ, KEY) == 9, "a cancelled preview writes nothing"
        finally:
            context.close()
            browser.close()
