"""Two independent pages observe YOLO while the model is still answering."""

from __future__ import annotations

import asyncio
import threading

from playwright.sync_api import sync_playwright

from tests.e2e._unified_turn_harness import Script, unified_turn_server
from tests.e2e._waits import expect


def test_yolo_reaches_another_device(monkeypatch):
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
            notice = page.locator(".toast-message").filter(has_text="YOLO ON")
            expect(notice).to_contain_text("fully trust this session")
            expect(notice).not_to_contain_text("**")
            for tab in (page, other):
                expect(tab.locator(pill)).to_have_attribute("aria-pressed", "true", timeout=8000)
            expect(page.locator("#send-btn.stop-mode")).to_be_visible()
            page.fill("#chat-input", "/yolo status")
            page.press("#chat-input", "Enter")
            expect(page.locator(".toast-message").filter(has_text="YOLO is ON")).to_contain_text("/yolo off")
            release.set()
            expect(page.locator("#chat-messages")).to_contain_text(script.final, timeout=15000)
        finally:
            release.set()
            browser.close()
