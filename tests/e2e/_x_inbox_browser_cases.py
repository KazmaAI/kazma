"""Inbox, with a real local page and invented X responses."""
from __future__ import annotations

from contextlib import contextmanager
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import sync_playwright

from tests._x_workday import workday
from tests.e2e._unified_turn_harness import unified_turn_server
from tests.e2e._x_one_menu_browser_cases import show_workday


def sample(lang):
    ar = lang == "ar"
    row = workday(lang)["rows"][0]
    row.update(summon="@bay_shop هل تفتحون يوم الجمعة؟" if ar else "@bay_shop Are you open on Friday?",
               said="تعرّفوا على ساعات عمل فروعنا في نهاية الأسبوع." if ar else "Our weekend opening hours are here.",
               target="bay_shop", subject="subject_secret", subject_names=["التوصيل" if ar else "Delivery", None],
               approval_token="revision1", can_retry=True, can_archive=True, can_deny=True,
               weighted_chars=45, max_chars=280, reasons=[], reason="", url="https://x.com/i/web/status/801")
    row["checks"] = [dict(check=key, verdict=verdict, reason=reason, subject_index=topic)
                     for topic in range(2) for key, verdict, reason in [
                         ("safety", "pass", "لا ضرر في الرد." if ar else "No harmful wording."),
                         ("evidence", "unknown", "راجِع ساعات العمل." if ar else "Check opening hours."),
                         ("context", "fail", "السياق ناقص." if ar else "Missing context.")]]
    return row


@contextmanager
def desk():
    with unified_turn_server() as host, sync_playwright() as driver, driver.chromium.launch() as browser:
        yield host.base, browser


def open_inbox(base, browser, lang="en", width=1366, theme="dark"):
    ctx = browser.new_context(viewport={"width": width, "height": 900}, reduced_motion="reduce")
    ctx.add_cookies([dict(name="kazma-lang", value=lang, url=base)])
    ctx.route("**/*", lambda route: route.continue_() if route.request.url.startswith(base + "/") else route.abort())
    page = ctx.new_page()
    page.set_default_timeout(8500)
    show_workday(page, lang)
    row = sample(lang)
    info = dict(rows=[row], waiting=37, posts=[], errors=[], fail="", history=["First version", "Older version"])
    page.on("pageerror", lambda exc: info["errors"].append(str(exc)))

    def handle(route):
        req = route.request
        url = urlsplit(req.url)
        path = url.path.split("/api/x/")[-1]
        if path == "reply/conversations":
            state = parse_qs(url.query).get("state", [""])[0]
            if state == "initial":
                state = "awaiting_approval" if info["waiting"] else ""
            rows = [r for r in info["rows"] if not state or state == r["status"] or
                    (state == "awaiting_approval" and r.get("writing"))]
            return route.fulfill(json=dict(ok=True, rows=rows, waiting=info["waiting"]))
        if path.startswith("reply/history/"):
            return route.fulfill(json=dict(ok=True, rows=[dict(record=dict(draft=v), attempt_no=i + 1)
                                                           for i, v in enumerate(info["history"])]))
        if path == "preview":
            return route.fulfill(json=dict(ok=True, chars=len(req.post_data_json["text"]), max_chars=280))
        if req.method == "POST" and path.startswith("reply/"):
            info["posts"].append((path, req.post_data_json))
            if info["fail"]:
                return route.fulfill(status=info["fail"], json=dict(ok=False, error="Changed"))
            if path == "reply/retry":
                row.update(reply="New version", approval_token="revision2")
                return route.fulfill(json=dict(ok=True, action="awaiting_approval"))
            row.update(status="posted" if path == "reply/approve" else "skipped", can_approve=False)
            info["waiting"] -= 1
            return route.fulfill(json=dict(ok=True))
        return route.fallback()

    page.route("**/api/x/**", handle)
    page.goto(base + "/x?tab=conversations", wait_until="domcontentloaded")
    page.locator(".xs-conv").first.wait_for()
    page.evaluate("(theme) => document.documentElement.setAttribute('data-theme', theme)", theme)
    return page, info


def test_x_inbox_card():
    with desk() as (base, browser):
        for lang, width in (("en", 1366), ("ar", 375)):
            page, info = open_inbox(base, browser, lang, width)
            card = page.locator(".xs-conv").first
            box = card.locator("textarea")
            assert box.count() == 1 and info["rows"][0]["reply"] not in card.inner_text()
            assert "subject_secret" not in card.inner_text()
            assert box.bounding_box()["width"] > card.bounding_box()["width"] * .8
            assert card.locator(".xi-mention").get_attribute("dir") == ("rtl" if lang == "ar" else "ltr")
            height = box.bounding_box()["height"]
            box.fill("line\n" * 14)
            assert box.bounding_box()["height"] > height
            card.locator(".xi-undo").click()
            assert box.input_value() == info["rows"][0]["reply"]
            card.locator(".xi-checks summary").click()
            assert card.locator(".xi-check").count() == 6
            card.locator(".xi-more").press("ArrowDown")
            page.wait_for_selector(".xs-conv [role=menuitem]:focus")
            page.keyboard.press("Escape")
            assert card.locator(".xi-more").evaluate("el => el === document.activeElement")
            assert not info["errors"]
            page.context.close()


def test_x_inbox_versions():
    with desk() as (base, browser):
        page, info = open_inbox(base, browser)
        card = page.locator(".xs-conv").first
        box = card.locator("textarea")
        card.locator(".xi-again").click()
        page.wait_for_function("document.activeElement.value === 'New version'")
        assert info["posts"][0][1]["approval_token"] == "revision1"
        card.locator(".xi-prev").click()
        page.wait_for_function("document.activeElement.value === 'First version'")
        card.locator(".xi-prev").click()
        page.wait_for_function("document.activeElement.value === 'Older version'")
        assert not info["errors"]
        box.fill("My own version")
        card.locator(".xi-again").click()
        page.keyboard.press("Escape")
        assert box.input_value() == "My own version" and len(info["posts"]) == 1
        info["fail"] = 503
        card.locator(".xi-undo").click()
        card.locator(".xi-again").click()
        card.locator(".xi-error").wait_for()
        assert box.input_value() == "New version"
        info["rows"][0].update(writing=True, status="drafting", can_approve=False)
        page.reload()
        page.locator(".xi-writing").wait_for()
        assert page.locator(".xi-writing").evaluate("el => getComputedStyle(el).animationName") == "none"
        info["rows"][0].update(writing=False, reply="Recovered", status="awaiting_approval", can_approve=True)
        page.wait_for_function("document.querySelector('.xs-conv textarea')?.value === 'Recovered'")
        assert not info["errors"]


def test_x_inbox_decision():
    with desk() as (base, browser):
        page, info = open_inbox(base, browser)
        card = page.locator(".xs-conv").first
        card.locator(".xi-deny").click()
        assert card.locator(".xi-issues button").count() == 4
        assert card.locator(".xi-post:visible").is_disabled()
        card.locator(".xi-issues button").nth(1).click()
        page.wait_for_function("!document.querySelector('.xi-issues button:enabled') || !document.querySelector('.xi-issues button').offsetWidth")
        assert info["posts"] == [("reply/deny", {"summon_id": "801", "approval_token": "revision1", "issue": "tone"})]
        assert not page.locator(".confirmation-layer").count()
        page, info = open_inbox(base, browser)
        card = page.locator(".xs-conv").first
        card.locator(".xi-again").click()
        card.locator(".xi-prev").click()
        page.wait_for_function("document.activeElement.value === 'First version'")
        card.locator(".xi-post:visible").click()
        dialog = page.locator(".confirmation-layer")
        dialog.wait_for()
        assert all(s in dialog.inner_text() for s in ("@bay_shop", "@noura", "First version"))
        dialog.locator("button.btn").last.click()
        page.wait_for_function("!document.querySelector('.confirmation-layer')")
        assert info["posts"][-1] == ("reply/approve", {"summon_id": "801", "approval_token": "revision2",
                                                        "edited": "First version"})
        assert not info["errors"]


def test_x_inbox_list():
    with desk() as (base, browser):
        page, info = open_inbox(base, browser)
        info["rows"].append(dict(info["rows"][0], summon_id="802", summoner="huda"))
        page.reload()
        page.locator("#xs-row-802").wait_for()
        needs = page.locator("#xs-conversation-state button").first
        assert "37" in needs.inner_text() and needs.get_attribute("aria-pressed") == "true"
        assert not page.locator("#xs-conversation-side").is_visible()
        page.locator("#xi-filter").click()
        assert page.locator("#xs-conversation-side").is_visible()
        page.locator("#xs-row-801 .xi-deny").click()
        page.locator("#xs-row-801 .xi-issues button").last.click()
        page.wait_for_function("document.activeElement.id === 'xs-row-802'")
        assert "36" in needs.inner_text()
        assert not info["errors"]
        info.update(waiting=0, rows=[dict(info["rows"][0], status="posted")])
        page.reload()
        page.locator(".xs-conv").wait_for()
        assert page.locator("#xs-conversation-state button").last.get_attribute("aria-pressed") == "true"
