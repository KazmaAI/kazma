"""Live settlement and reload of a checked answer in the browser."""
from __future__ import annotations

from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from tests.e2e._waits import expect

pytestmark = pytest.mark.e2e


@pytest.mark.parametrize("case", ["approval", "prior", "beside"])
@pytest.mark.parametrize("words", [["Looking.", "Mercury.", "Distance.", "Saved."],
                                   ["أبحث.", "عطارد.", "المسافة.", "حُفظ."]])
def test_checked_answer(case, words):
    from kazma_ui.turn_document import merge_parts

    lead, first, more, saved = words
    if case == "beside":
        first, more = first + "\n\n" + more, saved
    texts = ([lead] if case == "prior" else []) + [first, more]
    parts = []
    for i, text in enumerate(texts):
        if i:
            parts.append(dict(type="tool", call_id=str(i), name="search", state="done"))
        if i and case == "approval":
            parts.append(dict(type="hitl", interrupt_id="card", state="approved"))
        parts.append(dict(type="text", text=text, stretch=i))
    final = first + "\n\n" + more
    script = Path(__file__).resolve().parents[2] / "kazma-ui/kazma_ui/static/js/modules/turn_document.js"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page()
        for live in (True, False):
            if not live:
                page.reload()
                parts = merge_parts(parts, [dict(type="text", text=final)])
            page.add_script_tag(path=str(script))
            page.add_script_tag(path=str(script.with_name("turn_view.js")))
            page.evaluate("""([parts, content, live]) => {
                const td = window.KazmaTurnDocument;
                const doc = live ? td.applyEvent({...td.empty('t'), parts}, {type:'done',content})
                    : td.fromMessage({role:'assistant', turn_id:'t', parts, content});
                const bubble = document.createElement('div');
                bubble.className = 'message-assistant';
                bubble.innerHTML = '<div class="message-content"></div>';
                document.body.append(bubble);
                const view = window.KazmaTurnView.create({document, turnDocument:td});
                view.render(bubble, doc, {
                    build(entry) {
                        return document.createElement(['text','narration'].includes(entry.kind) ? 'p' : 'div');
                    },
                    paint(entry, node) {
                        if (entry.kind === 'text') node.textContent = td.textOf(doc.parts);
                        if (entry.kind === 'narration') node.textContent = entry.part.text;
                    }
                });
            }""", [parts, final, live])
            expect(page.locator("p")).to_have_text(texts)
        browser.close()
