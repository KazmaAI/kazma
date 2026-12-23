"""Settings -> Embedder offers Standard and Light, says what a switch costs, and switches only when asked (2026-12).

The owner: setup offers the model in use "or a smaller one in case their PC
can't handle this one", and the same choice stays in Settings -> Embedder.
The page shows both sizes with their measured memory, which one is in use,
the machine's suggestion, and before a switch what it re-embeds; the switch
is the ordinary ``embedding.*`` save, after a confirmation. In Arabic every
word of it is Arabic.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

pytest.importorskip("playwright")
pytest.importorskip("uvicorn")

from tests.e2e._unified_turn_harness import (  # noqa: E402
    Harness,
    Script,
    unified_turn_server,
)
from tests.e2e._waits import expect  # noqa: E402

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

LIGHT = "ibm-granite/granite-embedding-97m-multilingual-r2"


@pytest.fixture
def harness() -> Iterator[Harness]:
    with unified_turn_server(Script(steps=[], final="ok")) as h:
        yield h


def _open(p, harness: Harness, lang: str):
    browser = p.chromium.launch(headless=True)
    host = harness.base.split("//", 1)[1].split(":", 1)[0]
    context = browser.new_context(viewport={"width": 1280, "height": 900}, locale="en-US")
    context.add_cookies([{"name": "kazma-lang", "value": lang, "domain": host, "path": "/"}])
    pg = context.new_page()
    with pg.expect_response(lambda r: r.url.endswith("/api/settings/embedder") and r.request.method == "GET",
                            timeout=30000):
        pg.goto(f"{harness.base}/settings?tab=memory", wait_until="domcontentloaded", timeout=30000)
    pg.wait_for_function("() => !!window.Alpine", timeout=30000)
    section = pg.locator("#embedder-profile-section")
    section.wait_for(state="visible", timeout=15000)
    return browser, context, pg, section


def _seed_memories(n: int) -> None:
    """*n* turns in the harness's own memory database, embedded by bge-m3."""
    import sqlite3
    import struct
    import time

    from kazma_core.memory.schema_v2 import ensure_primary_schema
    from kazma_core.paths import primary_memory_db

    db = sqlite3.connect(primary_memory_db())
    try:
        ensure_primary_schema(db)
        for i in range(n):
            db.execute(
                "INSERT INTO episodes (id, tenant_id, session_id, turn_number, user_text, assistant_text, "
                "summary_text, tier, structural_importance, created_at, embedding, embedding_model_version) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (f"seed{i}", "default", "s", i, f"turn {i}", "ok", "", "episodic", 1, time.time(),
                 struct.pack("4f", 1, 0, 0, 0), "BAAI/bge-m3"))
        db.commit()
    finally:
        db.close()


def test_the_sizes_are_offered_and_a_switch_asks_first(harness: Harness) -> None:
    from kazma_core.config_store import get_config_store
    from playwright.sync_api import sync_playwright

    _seed_memories(3)
    with sync_playwright() as p:
        browser, context, pg, section = _open(p, harness, "en")
        try:
            expect(section).to_contain_text("Standard (best quality)", use_inner_text=True)
            expect(section).to_contain_text("Light (for smaller PCs)", use_inner_text=True)
            expect(section).to_contain_text("In use", use_inner_text=True)
            expect(section).to_contain_text("GB of memory", use_inner_text=True)
            expect(section).to_contain_text("Suggested for this PC", use_inner_text=True)
            switch = section.locator("button.btn-primary")
            expect(switch, "the size in use is picked: nothing to switch").to_be_disabled()

            section.locator("input[value='light']").check()
            warning = section.locator(".notice.tone-warning")
            warning.wait_for(state="visible", timeout=5000)
            expect(warning).to_contain_text("re-embeds every stored memory", use_inner_text=True)
            expect(warning).to_contain_text("(3 memories here)", use_inner_text=True)
            expect(warning).to_contain_text("words only", use_inner_text=True)
            expect(warning).to_contain_text("after a restart", use_inner_text=True)

            # Cancelled: nothing sent, nothing saved.
            puts: list[str] = []
            pg.on("request", lambda r: puts.append(r.url) if r.method == "PUT" else None)
            switch.click()
            dialog = pg.locator(".modal", has=pg.locator(".confirm-message"))
            dialog.wait_for(timeout=15000)
            dialog.locator(".modal-footer button", has_text="Cancel").click()
            pg.locator(".modal .confirm-message").wait_for(state="hidden", timeout=10000)
            assert puts == []
            assert get_config_store().get("embedding.model") in (None, "", "BAAI/bge-m3")

            # Confirmed: the ordinary embedding.* keys, the Light model and size.
            switch.click()
            dialog.wait_for(timeout=15000)
            with pg.expect_response(lambda r: r.url.endswith("/api/settings/embedder")
                                    and r.request.method == "PUT", timeout=15000) as put:
                dialog.locator(".modal-footer button", has_text="Switch").click()
            assert put.value.request.post_data_json == {"profile": "light"}
            assert put.value.json()["status"] == "ok"
            store = get_config_store()
            assert store.get("embedding.model") == LIGHT and int(store.get("embedding.dim")) == 384
        finally:
            context.close()
            browser.close()


def test_the_sizes_read_in_arabic(harness: Harness) -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser, context, pg, section = _open(p, harness, "ar")
        try:
            assert pg.evaluate("() => document.documentElement.lang") == "ar"
            expect(section).to_contain_text("قياسي (أفضل جودة)", use_inner_text=True)
            expect(section).to_contain_text("خفيف (للأجهزة الأصغر)", use_inner_text=True)
            expect(section).to_contain_text("غيغابايت من الذاكرة", use_inner_text=True)
            expect(section).to_contain_text("المقترح لهذا الجهاز", use_inner_text=True)
            for english in ("Standard", "Light", "memory", "Suggested", "In use"):
                expect(section).not_to_contain_text(english, use_inner_text=True)
            section.locator("input[value='light']").check()
            warning = section.locator(".notice.tone-warning")
            warning.wait_for(state="visible", timeout=5000)
            expect(warning).to_contain_text("تضمين", use_inner_text=True)
            expect(warning).to_contain_text("إعادة التشغيل", use_inner_text=True)
            expect(warning).not_to_contain_text("re-embed", use_inner_text=True)
            expect(warning).not_to_contain_text("restart", use_inner_text=True)
        finally:
            context.close()
            browser.close()
