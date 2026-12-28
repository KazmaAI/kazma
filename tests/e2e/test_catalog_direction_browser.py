"""Measure the Arabic login notice offline, with the real template."""
from __future__ import annotations

from functools import partial
from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader

from kazma_ui.i18n import t

pytest.importorskip("playwright.sync_api")
from tests.e2e._waits import expect  # noqa: E402

pytestmark = [pytest.mark.e2e, pytest.mark.slow]


def test_login_dot_precedes_name():
    from playwright.sync_api import sync_playwright

    templates = Path(__file__).resolve().parents[2] / "kazma-ui/kazma_ui/templates"
    template = Environment(loader=FileSystemLoader(templates), autoescape=True).get_template("login.html")
    html = template.render(
        t=partial(t, lang="ar"), lang=lambda: "ar", dir=lambda: "rtl", theme=lambda: "light",
        css_version=str, js_version=str, everyone_signs_in=True,
    )
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(offline=True)
        page.set_content(html)
        note = page.locator("#everyone-signs-in")
        expect(note).to_be_visible()
        assert note.evaluate("""element => {
            const node = element.firstChild;
            const dot = node.data.indexOf('.env');
            const range = document.createRange();
            function rect(start, end) {
                range.setStart(node, start);
                range.setEnd(node, end);
                return range.getClientRects()[0];
            }
            const sign = rect(dot, dot + 1), name = rect(dot + 1, dot + 4);
            return sign.top === name.top && sign.left < name.left;
        }""")
        browser.close()
