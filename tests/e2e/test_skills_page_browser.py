"""The Skills page in a real browser, English and Arabic.

What goes wrong for the owner: a refused switch shows a skill off while its
tools still run; Uninstall does not name what it removes, or is offered on a
skill that ships with Kazma, where it removes nothing; and a member is shown
a Validate tab whose button does nothing for them.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api")

from tests.e2e._shell_navigation import open_pages  # noqa: E402
from tests.e2e._unified_turn_harness import Script, unified_turn_server  # noqa: E402
from tests.e2e._waits import eventually, expect, stays_absent  # noqa: E402

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

NAME = "tide-table"
TABS = ".skills-tabs .tab"
ABOUT = "جدول المد والجزر <img src=x onerror=alert(1)>"


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KAZMA_SKILLS_HOME", str(tmp_path / "home"))
    made = tmp_path / "home" / ".agents" / "skills" / NAME
    made.mkdir(parents=True)
    (made / "SKILL.md").write_text(f"---\nname: {NAME}\ndescription: {ABOUT}\n---\nTides.\n", encoding="utf-8")
    return made


@contextmanager
def _skills_page(cookies):
    """A new server's Skills page, reached by the sidebar with *cookies()*."""
    from playwright.sync_api import sync_playwright

    with unified_turn_server(Script(steps=[], final="ok")) as h, sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            ctx = browser.new_context()
            ctx.add_cookies([{"name": k, "value": v, "url": h.base} for k, v in cookies().items()])
            pg = ctx.new_page()
            pg.goto(f"{h.base}/chat", wait_until="domcontentloaded")
            open_pages(pg)
            pg.locator("a.nav-link[href='/skills']").first.click()
            pg.wait_for_function("location.pathname === '/skills' && !!window.skillsApp", timeout=20000)
            yield h.base, pg
        finally:
            browser.close()


def _card(pg, name: str):
    return pg.locator(".skill-card", has=pg.locator("h3", has_text=name))


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_the_owner_switches_and_uninstalls_a_skill(folder: Path, lang: str, monkeypatch) -> None:
    from kazma_core.config_store import ConfigStore
    from kazma_ui.i18n import t

    save = ConfigStore.set

    def locked(self, name, *args, **kwargs):
        if name == f"agent_skills.enabled.{NAME}":
            raise sqlite3.OperationalError("database is locked")
        return save(self, name, *args, **kwargs)

    with _skills_page(lambda: {"kazma-lang": lang}) as (base, pg):
        card, box = _card(pg, NAME), _card(pg, NAME).locator("input[type=checkbox]")
        expect(pg.locator(TABS)).to_have_count(4)
        expect(card.locator(".skill-desc")).to_have_text(ABOUT, use_inner_text=True)
        expect(card.locator(".skill-desc img"), "a skill's own text became HTML").to_have_count(0)
        monkeypatch.setattr(ConfigStore, "set", locked)
        card.locator(".toggle-slider").click()
        expect(pg.locator(".toast", has_text=t("skills.ui.toggle_failed", lang)).first).to_be_visible()
        expect(box, "the switch shows off and the skill still runs").to_be_checked()
        monkeypatch.setattr(ConfigStore, "set", save)
        card.locator(".toggle-slider").click()
        eventually(pg, lambda page: {s["name"]: s["enabled"] for s in page.request.get(f"{base}/api/skills").json()},
                   lambda enabled: enabled[NAME] is False, "the switch did not reach the server")
        expect(box).not_to_be_checked()
        shipped = _card(pg, "kazma-release-notes")
        expect(shipped, "a skill that ships with Kazma").to_have_count(1)
        stays_absent(shipped.locator(".btn-danger"), "Uninstall is offered on a skill that ships with Kazma")
        uninstall = card.locator(".btn-danger", has_text=t("skills.uninstall", lang))
        uninstall.click()
        expect(pg.locator(".modal-body .confirm-item")).to_have_text(NAME, use_inner_text=True)
        pg.locator(".modal-footer button").first.click()  # Cancel
        pg.locator(".modal-body .confirm-item").wait_for(state="hidden")
        assert (folder / "SKILL.md").is_file(), "a declined uninstall removed the skill"
        uninstall.click()
        pg.locator(".modal-footer button", has_text=t("skills.ui.uninstall", lang)).first.click()
        card.wait_for(state="detached")
        assert not folder.exists()


def test_a_member_is_offered_no_control_that_is_the_admins(folder: Path) -> None:
    from kazma_core.security import web_sessions
    from kazma_core.spaces import people, scope

    def member() -> dict[str, str]:
        os.environ["KAZMA_SECRET"] = "skills-page-secret-" + "x" * 24
        scope.set_enforced(True)
        person = people.create_person("dana-skills", "a-long-enough-password", by=scope.OWNER_ACCOUNT_ID)
        return {"kazma-session": web_sessions.create_session(role="operator", actor="login", username=person["name"],
                                                             user_id=person["id"])}

    try:
        with _skills_page(member) as (_base, pg):
            expect(_card(pg, NAME)).to_have_count(1)
            expect(pg.locator(TABS), "a tab whose button does nothing for a member").to_have_count(1)
            stays_absent(pg.locator(".skill-card .toggle, .skill-card .btn-danger"))
    finally:
        scope.set_enforced(False)
