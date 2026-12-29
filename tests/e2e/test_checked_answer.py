"""Live settlement and reload of a checked answer in the browser."""
from __future__ import annotations
from pathlib import Path
import pytest
from playwright.sync_api import sync_playwright
from tests.e2e._waits import expect
pytestmark = pytest.mark.e2e
@pytest.mark.parametrize("case", ["approval", "prior", "beside", "repeat", "ordinary"])
@pytest.mark.parametrize("lead,first,more,saved", [("Looking.", "Mercury.", "Distance.", "Saved."), ("أبحث.", "عطارد.", "المسافة.", "حُفظ.")])
def test_checked_answer(case, lead, first, more, saved):
    from kazma_ui.turn_document import merge_parts
    if case == "beside":
        first, more = first + "\n\n" + more, saved
    more = first + " " + more if case == "ordinary" else more
    texts = ([lead] if case == "prior" else []) + [first, more]
    from tests.test_late_stretch_merge import DATA
    template = next(c for c in DATA["cases"] if c["name"] == "checked " + (case if case in ("prior", "beside") else "approval"))
    it = iter(texts)
    parts = [dict(p, text=next(it)) if p["type"] == "text" else p for p in template["writes"][0]]
    final = more if case == "ordinary" else first + (" " if case == "repeat" else "\n\n") + more
    script = Path(__file__).resolve().parents[2] / "kazma-ui/kazma_ui/static/js/modules/turn_document.js"
    with sync_playwright() as pw:
        page = pw.chromium.launch(headless=True).new_page()
        for live in (True, False):
            if not live:
                page.reload()
                parts = merge_parts(parts, [dict(type="text", text=final)])
            for path in (script, script.with_name("turn_view.js")):
                page.add_script_tag(path=str(path))
            page.evaluate("""([parts, content, live]) => {
                const td = window.KazmaTurnDocument;
                const doc = live ? td.applyEvent({...td.empty('t'), parts}, {type:'done',content})
                    : td.fromMessage({role:'assistant', turn_id:'t', parts, content});
                document.body.innerHTML = '<div class="message-assistant"><div class="message-content"></div></div>';
                window.KazmaTurnView.create({document, turnDocument:td}).render(document.body.firstElementChild, doc, {
                    build: entry => document.createElement(['text','narration'].includes(entry.kind) ? 'p' : 'div'),
                    paint(e, node) { if (node.tagName === 'P') node.textContent = e.kind === 'text' ? td.textOf(doc.parts) : e.part.text; }
                });
            }""", [parts, final, live])
            expect(page.locator("p")).to_have_text(texts)
        page.context.browser.close()
