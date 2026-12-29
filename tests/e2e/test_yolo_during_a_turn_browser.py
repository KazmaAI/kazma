"""Two independent pages observe YOLO while the model is still answering."""

from __future__ import annotations

import asyncio
import threading

import pytest
from playwright.sync_api import sync_playwright

from tests.e2e._unified_turn_harness import Script, Step, unified_turn_server
from tests.e2e._waits import at_rest, eventually, expect


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_yolo_reaches_another_device(monkeypatch, lang):
    from kazma_core.llm_provider import LLMProvider
    from kazma_core.llm_stream import StreamDelta

    script = Script(steps=[], final="The lighthouse is still shining.")
    release = threading.Event()
    started = threading.Event()

    async def held(self, messages, *args, **kwargs):
        started.set()
        await asyncio.to_thread(release.wait, 45)
        yield StreamDelta(response=script.respond(messages))

    monkeypatch.setenv("KAZMA_ALLOW_YOLO", "1")
    with unified_turn_server(script) as h, sync_playwright() as p:
        monkeypatch.setattr(LLMProvider, "chat_stream", held)
        browser = p.chromium.launch()
        try:
            page, other = browser.new_page(), browser.new_page()
            page.context.add_cookies([{"name": "kazma-lang", "value": lang, "url": h.base}])
            page.goto(h.base + "/chat")
            page.fill("#chat-input", "Tell me about the light")
            page.press("#chat-input", "Enter")
            assert started.wait(15)
            sid = page.evaluate("KazmaChat.currentSessionId()")
            other.goto(h.base + "/chat?s=" + sid)
            pill = '.capacity-pill[data-cap="/yolo"]'
            expect(other.locator(pill)).to_be_enabled()
            expect(other.locator(pill)).to_have_attribute("aria-pressed", "false")
            page.locator(pill).click(timeout=8000)
            ar = lang == "ar"
            notice = page.locator("#yolo-notice").filter(has_text="وضع YOLO مفعّل" if ar else "YOLO ON")
            expect(notice).to_contain_text("تثق بهذه المحادثة تمامًا" if ar else "fully trust this chat")
            expect(notice).not_to_contain_text("**")
            for width in (1280, 390):
                page.set_viewport_size({"width": width, "height": 844})
                at_rest(page)
                eventually(notice, lambda n: n.evaluate(
                    "n=>document.querySelector('.turn-header-stop').getBoundingClientRect().bottom<=n.getBoundingClientRect().top"))
                for control in ("#chat-input", "#send-btn"):
                    eventually(notice, lambda n: n.evaluate(
                        "(n,c)=>n.getBoundingClientRect().bottom<=document.querySelector(c).getBoundingClientRect().top", control))
            expect(notice).to_contain_text("لهذه المحادثة فقط" if ar else "for this chat only")
            expect(notice).to_contain_text("الأدوات الخطرة بلا موافقة" if ar else "Danger tools can run without approval")
            expect(notice).to_contain_text("في كل مرة تطلبها منك" if ar else "still ask each time")
            expect(notice).to_contain_text("/yolo off")
            expect(notice).to_contain_text("KAZMA_YOLO_TTL_SECONDS")
            for tab in (page, other):
                expect(tab.locator(pill)).to_have_attribute("aria-pressed", "true", timeout=8000)
            expect(page.locator("#send-btn.stop-mode")).to_be_visible()
            page.fill("#chat-input", "/yolo status")
            page.press("#chat-input", "Enter")
            expect(page.locator("#yolo-notice").filter(has_text="YOLO is ON")).to_contain_text("/yolo off")
            release.set()
            expect(page.locator("#chat-messages")).to_contain_text(script.final, timeout=15000)
        finally:
            release.set()
            browser.close()


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_card_reload(tmp_path, monkeypatch, lang):
    step = Step(tool="file_write", args={"path": str(tmp_path / "out.txt"), "content": "x"}, narration="Part zero.")
    monkeypatch.setenv("KAZMA_ALLOW_YOLO", "0")
    with unified_turn_server(Script(steps=[step], final="The note is ready.")) as h, sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page()
            page.context.add_cookies([{"name": "kazma-lang", "value": lang, "url": h.base}])
            page.goto(h.base + "/chat")
            for text in ("Write the note", "/yolo", "/yolo status"):
                page.fill("#chat-input", text)
                with page.expect_response("**/api/chat/stream"):
                    page.press("#chat-input", "Enter")
                page.locator(".hitl-approve").last.wait_for()
                if text.startswith("/"):
                    notice = page.locator("#yolo-notice")
                    if text == "/yolo":
                        expect(notice).to_contain_text("معطّل عبر KAZMA_ALLOW_YOLO" if lang == "ar"
                                                       else "turned off by KAZMA_ALLOW_YOLO")
                        expect(notice).to_contain_text("الموافقة على طلب واحد" if lang == "ar"
                                                       else "still approve a single call")
                    else:
                        expect(notice).to_contain_text("YOLO is OFF")
            eventually(page.locator("#yolo-notice"), lambda n: n.evaluate(
                "n=>[...document.querySelectorAll('.hitl-approval-card button')].every(b=>"
                "b.getBoundingClientRect().bottom<=n.getBoundingClientRect().top)"))
            page.locator(".hitl-approve").last.click()
            messages = page.locator("#chat-messages")
            expect(messages).to_contain_text("The note is ready.", timeout=20000)
            page.reload()
            expect(messages).to_contain_text("The note is ready.")
            expect(messages.locator(".message-user")).to_have_count(1)
            expect(messages).to_contain_text("Write the note")
        finally:
            browser.close()
