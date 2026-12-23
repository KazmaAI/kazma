"""Inbox, with a real local page and invented X responses."""
from __future__ import annotations

from contextlib import contextmanager
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import sync_playwright

from tests._x_workday import workday
from tests.e2e._unified_turn_harness import unified_turn_server
from tests.e2e._waits import eventually, expect, stays_absent
from tests.e2e._x_one_menu_browser_cases import show_workday


def sample(lang):
    ar = lang == "ar"
    row = workday(lang)["rows"][0]
    row.update(summon="@bay_shop هل تفتحون يوم الجمعة؟" if ar else "@bay_shop Are you open on Friday?",
               said="تعرّفوا على ساعات عمل فروعنا في نهاية الأسبوع." if ar else "Our weekend opening hours are here.",
               target="bay_shop", subject="subject_secret", subject_names=["التوصيل" if ar else "Delivery", None],
               approval_token="revision1", can_retry=True, can_archive=True, can_deny=True,
               weighted_chars=45, max_chars=280, reasons=[], reason="", url="https://x.com/i/web/status/801")
    from kazma_core.x_api.text_length import validate_text

    row["weighted_chars"] = validate_text(row["reply"]).weighted
    row["checks"] = [dict(check=key, verdict=verdict, reason=reason, subject_index=topic)
                     for topic in range(2) for key, verdict, reason in [
                         ("safety", "pass", "No harmful wording. | لا ضرر في الرد."),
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
            expect(box).to_have_count(1)
            expect(card).not_to_contain_text(info["rows"][0]["reply"], use_inner_text=True)
            expect(card).not_to_contain_text("subject_secret", use_inner_text=True)
            eventually(box, lambda at: at.bounding_box()["width"],
                       lambda wide: wide > card.bounding_box()["width"] * .8)
            expect(card.locator(".xi-mention")).to_have_attribute("dir", "rtl" if lang == "ar" else "ltr")
            height = box.bounding_box()["height"]
            box.fill("line\n" * 14)
            eventually(box, lambda at: at.bounding_box(), lambda box: box["height"] > height)
            card.locator(".xi-undo").click()
            expect(box).to_have_value(info["rows"][0]["reply"])
            card.locator(".xi-checks summary").click()
            expect(card.locator(".xi-check")).to_have_count(6)
            expect(card).to_contain_text("لا ضرر في الرد." if lang == "ar" else "No harmful wording.",
                use_inner_text=True)
            expect(card).not_to_contain_text(" | ", use_inner_text=True)
            card.locator(".xi-more").press("ArrowDown")
            page.wait_for_selector(".xs-conv [role=menuitem]:focus")
            page.keyboard.press("Escape")
            expect(card.locator(".xi-more")).to_be_focused()
            assert not info["errors"]
            page.context.close()


def test_x_inbox_versions(tmp_path, monkeypatch):
    from kazma_core.x_api import reply_store

    with desk() as (base, browser):
        store = reply_store.XReplyStore(tmp_path / "versions.db")
        monkeypatch.setattr(reply_store, "get_reply_store", lambda: store)
        for draft in ("Older version", "First version", "New version"):
            assert store.claim(summon_id="801", parent_id="700", target_handle="bay", summoner="noura")
            store.mark_awaiting("801", draft=draft, subject_id="hours")
            if draft != "New version":
                assert store.release("801", approval_token=store.get("801").approval_token)
        page, info = open_inbox(base, browser)
        # The history request reaches FastAPI and the real store, never the fixture below it.
        page.route("**/api/x/reply/history/**", lambda route: route.continue_())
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
        expect(box).to_have_value("My own version")
        assert len(info["posts"]) == 1
        info["fail"] = 503
        card.locator(".xi-undo").click()
        card.locator(".xi-again").click()
        card.locator(".xi-error").wait_for()
        expect(box).to_have_value("New version")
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
        expect(card.locator(".xi-issues button")).to_have_count(4)
        expect(card.locator(".xi-post:visible")).to_be_disabled()
        card.locator(".xi-issues button").nth(1).click()
        page.wait_for_function("!document.querySelector('.xi-issues button:enabled') || !document.querySelector('.xi-issues button').offsetWidth")
        assert info["posts"] == [("reply/deny", {"summon_id": "801", "approval_token": "revision1", "issue": "tone"})]
        stays_absent(page.locator(".confirmation-layer"))
        page, info = open_inbox(base, browser)
        card = page.locator(".xs-conv").first
        card.locator(".xi-again").click()
        card.locator(".xi-prev").click()
        page.wait_for_function("document.activeElement.value === 'First version'")
        card.locator(".xi-post:visible").click()
        dialog = page.locator(".confirmation-layer")
        dialog.wait_for()
        eventually(dialog, lambda at: at.inner_text(),
            lambda said: all(s in said for s in ("@bay_shop", "@noura", "First version")))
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
        page.wait_for_selector("#xs-conversation-state [value=awaiting_approval][aria-pressed=true]")
        expect(needs).to_contain_text("37", use_inner_text=True)
        expect(needs).to_have_attribute("aria-pressed", "true")
        page.locator("#xs-conversation-side").wait_for(state="hidden")
        page.locator("#xi-filter").click()
        page.locator("#xs-conversation-side").wait_for()
        expect(page.locator("#xs-conversation-side")).to_be_visible()
        page.locator("#xs-row-801 .xi-deny").click()
        page.locator("#xs-row-801 .xi-issues button").last.click()
        page.wait_for_function("document.activeElement.id === 'xs-row-802'")
        expect(needs).to_contain_text("36", use_inner_text=True)
        assert not info["errors"]
        info.update(waiting=0, rows=[dict(info["rows"][0], status="posted")])
        page.reload()
        page.locator(".xs-conv").wait_for()
        expect(page.locator("#xs-conversation-state button").last).to_have_attribute("aria-pressed", "true")

STATES = ("danger", "member", "stop", "misread", "duplicate", "paused", "used-up", "safety",
          "owner", "unrestricted", "conflict", "delete", "unknown", "checks", "writing", "failed")


def display(page, info, state, lang):
    """Show a single scenario with the live template, controls and handlers."""
    row = sample(lang)
    ar = lang == "ar"
    info.update(fail="", posts=[])
    holds = []
    if state == "danger":
        row = workday(lang)["rows"][1]
        row.update(can_archive=False, can_deny=False, can_retry=False)
    if state == "member":
        row.update(can_approve=False, can_archive=False, can_clear=False, approver_required=True)
    if state in ("stop", "misread"):
        words = "أوقفوا الساعة" if ar else "Stop the clock"
        row.update(opt_out=dict(state="asked", person="noura", words=words, may_lift=True, said_at=row["at"], at=row["at"]),
                   summon=words, can_approve=False, can_deny=False, can_retry=False, status="skipped", reply="", checks=[])
        if state == "misread":
            row["opt_out"].update(state="lifted", why="misread", actor="Salma")
    if state == "duplicate":
        row.update(duplicate=True, duplicate_url="https://x.com/i/web/status/123")
    if state in ("paused", "used-up"):
        key = "all" if state == "paused" else "daily"
        holds = [dict(key="settings.xt.hold." + key, url="/x?tab=settings")]
    if state == "safety":
        row.update(unrestricted=True, final_safety=dict(reason="إهانة شخصية" if ar else "Personal insult"))
    if state == "owner":
        row.update(owner_override=True)
    if state == "unrestricted":
        row.update(unrestricted=True, owner_override=True)
    if state in ("delete", "unknown"):
        row.update(can_approve=False, can_retry=False, can_deny=False, checks=[], status="posted", tweet_id="7312")
        if state == "unknown":
            row.update(status="outcome_unknown", tweet_id="", can_archive=False)
    if state == "writing":
        row.update(writing=True, status="drafting", can_approve=False)
    if state in ("conflict", "failed"):
        info["fail"] = 409 if state == "conflict" else 503
    info["rows"] = [row]
    page.evaluate("""([row,holds]) => {
        const studio = Alpine.$data(document.querySelector('.xs-wrap'));
        studio.qualification = {...studio.qualification,reply_holds:holds};
        studio.conversations = [row];
        studio.conversationState = ['posted','skipped'].includes(row.status) ? '' : 'awaiting_approval';
        studio.waiting = 2;
    }""", [row, holds])
    card = page.locator(".xs-conv").first
    card.wait_for()
    checks = card.locator(".xi-checks")
    checks.evaluate("el => el.open = false")
    if state in ("conflict", "failed"):
        card.locator(".xi-again").click()
        card.locator(".xi-error").wait_for()
    if state == "checks":
        checks.locator("summary").click()
    if state == "delete":
        card.locator(".xi-more").click()
        card.locator(".shell-menu button").last.click()
        page.locator(".confirmation-layer").wait_for()
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve(true))))")
    return card


def test_x_inbox_safeguards():
    from kazma_ui.i18n import TRANSLATIONS

    with desk() as (base, browser):
        for lang, width in (("en", 1366), ("ar", 375)):
            page, info = open_inbox(base, browser, lang, width)
            page.wait_for_function("!Alpine.$data(document.querySelector('.xs-wrap')).convLoading")
            for state in STATES:
                card = display(page, info, state, lang)
                expect(card, state).not_to_contain_text("subject_secret", use_inner_text=True)
                assert not info["errors"], (state, info["errors"])
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), state
                if state == "danger":
                    eventually(card, lambda at: at.inner_text(),
                               lambda said: said.startswith(TRANSLATIONS["x_studio.danger"][lang]))
                    expect(card.get_by_text(TRANSLATIONS["x_studio.danger_clear"][lang])).to_be_visible()
                    stays_absent(card.locator(".xi-post:visible"))
                    page.evaluate("Alpine.$data(document.querySelector('.xs-wrap')).conversations[0].can_clear=false")
                    card.get_by_text(TRANSLATIONS["x_studio.danger_clear"][lang]).wait_for(state="hidden")
                elif state == "member":
                    expect(card.locator(".xi-approver")).to_be_visible()
                    stays_absent(card.locator(".xi-post:visible"))
                elif state == "stop":
                    eventually(card, lambda at: at.inner_text(),
                               lambda said: said.count(info["rows"][0]["summon"]) == 1)
                    expect(card.locator("select")).to_be_visible()
                elif state == "misread":
                    expect(card).to_contain_text("Salma", use_inner_text=True)
                    expect(card).to_contain_text(TRANSLATIONS["x_studio.opt_out_why_misread"][lang], use_inner_text=True)
                elif state == "duplicate":
                    expect(card.locator(".xi-post:visible")).to_be_disabled()
                    expect(card.locator("a[href$='/123']")).to_be_visible()
                elif state in ("paused", "used-up"):
                    held = "settings.xt.hold." + ("all" if state == "paused" else "daily")
                    expect(card).to_contain_text(TRANSLATIONS[held][lang], use_inner_text=True)
                elif state == "safety":
                    expect(card.locator(".xi-safety")).to_be_visible()
                    card.get_by_text(TRANSLATIONS["x_studio.post_anyway"][lang]).click()
                    page.locator(".confirmation-layer").wait_for()
                    page.keyboard.press("Escape")
                    assert not info["posts"]
                elif state in ("owner", "unrestricted"):
                    why = "settings.xt.unrestricted" if state == "unrestricted" else "x_studio.owner_override"
                    expect(card).to_contain_text(TRANSLATIONS[why][lang], use_inner_text=True)
                elif state == "conflict":
                    expect(card).to_contain_text(TRANSLATIONS["x_studio.stale_retry"][lang], use_inner_text=True)
                    assert len(info["posts"]) == 1
                elif state == "delete":
                    expect(page.locator(".confirmation-layer")).to_contain_text("7312", use_inner_text=True)
                    page.keyboard.press("Escape")
                    assert not info["posts"]
                elif state == "unknown":
                    expect(card).to_contain_text(TRANSLATIONS["x_studio.status_outcome_unknown"][lang], use_inner_text=True)
                    stays_absent(card.locator(".xi-actions button:visible"))
                elif state == "checks":
                    expect(card.locator(".xi-check:visible")).to_have_count(6)
                    expect(card).to_contain_text(TRANSLATIONS["x_studio.xi_missing"][lang], use_inner_text=True)
                elif state == "writing":
                    expect(card.locator(".xi-writing")).to_be_visible()
                    stays_absent(card.locator(".xi-actions button:visible"))
                elif state == "failed":
                    expect(card.locator("textarea")).to_have_value(info["rows"][0]["reply"])
                    expect(card).to_contain_text(TRANSLATIONS["x_studio.xi_retry_error"][lang], use_inner_text=True)
            page.context.close()


def test_x_inbox_related_fields():
    with desk() as (base, browser):
        page, info = open_inbox(base, browser)
        page.evaluate("""() => {
          const vm = Alpine.$data(document.querySelector('.xs-wrap'));
          vm.subjectCards = [{id:'subject_internal',target:'',allow_draft:true,side:'support'}];
        }""")
        page.locator("#xs-subjects summary").click()
        expect(page.locator("#xs-subjects")).not_to_contain_text("subject_internal", use_inner_text=True)
        page.locator("#xs-tab-studio").click()
        box = page.locator("#xs-brief")
        box.wait_for()
        height = box.bounding_box()["height"]
        box.fill("A long brief\n" * 18)
        eventually(box, lambda at: at.bounding_box(), lambda box: box["height"] > height)
        assert box.evaluate("el => el.clientWidth >= el.parentElement.clientWidth * .75")
        assert not info["errors"]


def test_a_warning_reads_in_whole_words_on_a_phone():
    """A squeezed part of the danger warning once ran down the card letter by letter."""
    tall = """card => [...card.querySelectorAll('.notice > span, .notice > div > *, .notice > button')]
        .filter(el => el.offsetWidth && el.innerText.trim())
        .filter(el => el.getBoundingClientRect().height > 64 || el.getBoundingClientRect().right > innerWidth ||
            el.getBoundingClientRect().left < 0).map(el => el.innerText)"""
    with desk() as (base, browser):
        for lang in ("en", "ar"):
            page, info = open_inbox(base, browser, lang, 375)
            card = display(page, info, "danger", lang)
            expect(card.locator(".notice > span").nth(1)).to_be_attached()
            assert card.evaluate(tall) == [], lang
            page.context.close()
