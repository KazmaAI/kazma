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
                show_workday(page, lang)
                errors = []
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                page.set_default_timeout(18000)

                page.goto(harness.base + "/x", wait_until="domcontentloaded")
                page.locator(".xa-mode").wait_for()
                page.locator(".xa-mode p:visible").first.wait_for()
                assert page.locator(".xa-stats strong").first.inner_text().strip() == "30 / 30"
                page.locator(".xa-panes > section").last.locator(".xa-line").nth(4).wait_for()
                for tab in ("today", "conversations", "studio", "threads", "calendar", "datasets", "insights", "activity", "settings"):
                    page.locator("#xs-tab-" + tab).click()
                    page.locator("#xs-panel-" + tab).wait_for()
                    assert single_menu(page), (lang, width, tab)
                    if tab == "today":
                        from kazma_ui.i18n import t

                        page.locator(".xa-line").nth(1).get_by_text(t("settings.xt.review_case", lang), exact=True).wait_for()
                    if tab == "conversations":
                        page.locator(".xs-conv").nth(3).wait_for()
                        page.locator(".xs-conv a[href$='/802']").wait_for()
                        assert page.locator(".xs-conv").first.locator(".kazma").is_visible()
                page.locator(".xr-list").wait_for()
                assert page.locator(".xr-list > button").count() == 7
                if width == 1366:
                    edges = page.locator(".xr-list > button > bdi").evaluate_all("""els => els.map(el =>
                        el.getBoundingClientRect()[document.documentElement.dir === 'rtl' ? 'right' : 'left'])""")
                    assert max(edges) - min(edges) < 2, edges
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
                for section in ("mode", "subjects", "voice", "job", "publishing", "account", "limits"):
                    page.locator(f".xr-list [data-section={section}]").click()
                    opened = page.locator(".xr-list > button[aria-expanded=true]")
                    assert opened.count() == 1 and opened.get_attribute("data-section") == section
                    page.locator(f"#xr-open-{section} + .xr-sheet").wait_for()
                    page.wait_for_function("""() => {
                        const rect = document.querySelector('.xr-list > button[aria-expanded=true]').getBoundingClientRect();
                        return rect.top >= 0 && rect.bottom <= innerHeight;
                    }""", timeout=2000)
                    if section == "publishing":
                        page.locator("#xs-level").wait_for()
                    page.wait_for_function("() => new Promise(done => Alpine.nextTick(() => done(true)))")
                    interactive = page.locator(".xr-sheet").evaluate("""el => [...el.querySelectorAll('input,textarea,select,button')]
                        .filter(n => !n.closest('details:not([open])') && !n.matches('.xr-back') &&
                            n.getClientRects().length && getComputedStyle(n).visibility !== 'hidden')
                        .map(n => n.id || n.innerText)""")
                    assert len(interactive) <= 7, (section, interactive)
                    assert interactive or page.locator(".xr-sheet summary:visible").count(), section
                    assert single_menu(page)
                page.locator("#xr-day").wait_for()
                assert single_menu(page)
                if width == 1366:
                    assert page.locator(".xr-sheet").bounding_box()["width"] >= width * .70
                page.go_back()
                page.locator("#xs-panel-activity").wait_for()
                page.go_forward()
                page.locator("#xr-day").wait_for()
                page.wait_for_function("() => Alpine.$data(document.querySelector('#settings-root')).xReplyLoaded")
                page.locator("#xr-day").fill("14")
                page.evaluate("window.kazmaConfirm = async () => false")
                page.locator("#xr-open-mode").click()
                assert page.locator("#xr-open-limits small").is_visible()
                assert "14" in page.locator("#xr-open-limits").inner_text()
                page.locator("#xr-open-limits").click()
                assert page.locator("#xr-day").input_value() == "14"
                page.locator("#xs-tab-activity").click()
                assert page.locator("#xr-day").is_visible()
                page.evaluate("window.kazmaConfirm = async () => true")
                page.locator("#xr-open-limits").click()
                page.locator(".xr-sheet").wait_for(state="hidden")
                assert "section=" not in page.url
                page.locator(".xr-list [data-section=limits] small").wait_for()
                page.locator(".xr-list [data-section=limits]").click()
                page.locator(".xr-undo").click()
                page.wait_for_function("() => !Alpine.$data(document.querySelector('#settings-root')).xReplyHasChanges()")
                assert page.locator("#xr-day").input_value() != "14"
                page.locator("#xr-day").fill("30")
                page.goto(harness.base + "/settings?tab=x#xr-poll", wait_until="domcontentloaded")
                page.locator("#xr-poll").wait_for()
                assert page.locator("#xr-group-pace").evaluate("el=>el.open")
                page.wait_for_function("() => Alpine.$data(document.querySelector('#settings-root')).xReplyLoaded")
                page.unroute_all(behavior="wait")
                assert not errors, errors[:3]
                ctx.close()


def single_menu(page):
    return page.evaluate("""() => [...document.querySelectorAll('aside.sidebar,nav.settings-nav,.xr-menu,[aria-orientation=vertical][role=tablist]')]
        .filter(el => {const r = el.getBoundingClientRect(); return r.width && r.height && r.right > 0 && r.left < innerWidth;}).length <= 1""")


def workday(language):
    """Fictional support desk. Browser reads only, no account or live model."""
    import time
    from dataclasses import asdict

    from kazma_core.x_api.governance import REASONS, explain
    from kazma_core.x_api.stance import Subject

    now = int(time.time())
    topics = [("Delivery", "التوصيل"), ("Returns", "الاسترجاع"), ("Store hours", "ساعات العمل"),
              ("Product care", "العناية بالمنتج"), ("Wholesale", "البيع بالجملة")]
    cards = [asdict(Subject(id=f"topic{i}", target=pair[language == "ar"], match=(pair[0],),
                            mood="friendly", side="informative", allow_auto=i < 3))
             for i, pair in enumerate(topics)]
    hold = {"key": "settings.xt.hold.daily", "url": "/x?tab=settings&section=limits#xr-day"}
    limits = {"daily": (30, 30), "posts": (34, 50), "monthly": (231, 500),
              "models": (186, 360), "tokens": (327000, 650000), "reads": (190, 500)}
    rooms = {k: {"used": n, "limit": cap, "reserved": 0, "next": now + 4200 if k == "daily" else 0}
             for k, (n, cap) in limits.items()}
    messages = [
        ("noura", "Is the store open on Friday?", "هل المتجر مفتوح يوم الجمعة؟"),
        ("sami", "I’m worried my friend might hurt himself.", "أخشى أن يؤذي صديقي نفسه."),
        ("reem", "Can I return a gift?", "هل يمكنني إرجاع هدية؟"),
        ("omar", "When will my order arrive?", "متى يصل طلبي؟"),
    ]
    rows = []
    for i, (who, en, ar) in enumerate(messages):
        code = ("draft_mode", "danger", "unchecked", "daily")[i]
        reason = REASONS[code]
        ident = str(801 + i)
        rows.append(dict(summon_id=ident, summoner=who, target=who, said=ar if language == "ar" else en,
                         summon="", reply="", at=now - 120 * (i + 1), checks=[], models=[], can_retry=i == 2,
                         can_approve=i == 0, status="awaiting_approval" if i != 3 else "skipped",
                         reasons=explain("awaiting_approval", reason, updated=now - 120, now=now), reason=reason))
    rows[0]["reply"] = "نفتح يوم الجمعة من الثانية حتى التاسعة مساءً." if language == "ar" else "We’re open Friday from 2 to 9 pm."
    rows[1].update(danger_id="802", can_clear=True, escalation=dict(state="open", priority="high", category="safety",
                                                                 owner="", due_at=now + 600))
    return dict(subjects=cards, rows=rows, capacity=rooms, reply_holds=[hold], automatic=False,
                readiness=dict(mode="auto", automatic=False, stops=[hold], audience=[], subjects=[], next=now + 4200))


def show_workday(page, language):
    data = workday(language)

    def replace_read(route):
        path = route.request.url.split("?", 1)[0].split("/api/x/")[-1]
        if route.request.method != "GET" or path not in {"status", "reply", "reply/qualification", "reply/conversations", "briefing"}:
            return route.continue_()
        response = route.fetch(max_redirects=0)
        result = response.json()
        if path == "status":
            result.update(configured=True, enabled=True, can_post=True, verified_username="bay_shop",
                          verified_account_id="123", handle="bay_shop", daily_available=True)
            result["caps"].update(posts_today=34, max_posts_per_day=50, posts_30d=231, max_posts_per_month=500)
            result["governance"].update(permission_account="123", disclosure_confirmed=True, quiet_start="23:00", quiet_end="07:00")
        if path in {"reply", "reply/qualification"}:
            result.update({k: v for k, v in data.items() if k != "rows"})
            result.update(enabled=True, mode="auto", connector_ready=True, poller_running=True, can_draft=True,
                          auto_qualification_hold="", auto_qualification_hold_code="", max_replies_per_day=30,
                          max_replies_per_target_per_day=3, max_posts_per_day=50, max_posts_per_month=500,
                          live_reason_code="live", live_reason_values={"mode": "auto", "n": 5}, summoner_policy="anyone",
                          owner_override=dict(enabled=True, active=True, unrestricted=False, account_ready=True),
                          jobs=dict(active="support", limits={"support": "qualified", "personal": "draft"}),
                          editorial=dict(account="123", notes=[]))
        if path == "reply/conversations":
            result.update(rows=data["rows"])
        if path == "briefing" and result.get("briefing"):
            result["briefing"].update(received=46, published=34, reposted=0, awaiting=3)
        route.fulfill(response=response, json=result)

    page.route("**/api/x/**", replace_read)
