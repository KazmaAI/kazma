"""Exercise the real page, space wrapper and sidebar offline."""
from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

import pytest
from jinja2 import DictLoader, Environment

from tests.e2e._waits import expect

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

_SHELL = """
<!doctype html><meta charset="utf-8"><meta name="kazma-space" content="demo">
<meta name="kazma-spaces-enforced" content="1">
<nav><a href="/dashboard">Dashboard</a></nav>
<main id="main-content"><div class="page-body">{% block content %}{% endblock %}</div></main>
<script src="/static/js/space_scope.js"></script>
<script>
window.Alpine = {};
window.kazmaAddLeaveHook = () => {};
window.KazmaStream = {ws: () => ({})};
window.kazmaGetJson = url => fetch(url).then(r => r.json());
window.t = key => ({{ words | tojson }})[key] || key;
window.kazmaCount = (key,n) => t(key + (['.zero', '.one'][n] || '.other'));
</script>
<script type="module" src="/nav-init.js"></script>
{% block scripts %}{% endblock %}
"""


@pytest.mark.parametrize("lang", ["en", "ar"])
@pytest.mark.parametrize("sidebar", [False, True])
def test_dashboard_arrival(lang, sidebar):
    from kazma_core.runs.contract import Run, RunState
    from kazma_ui.i18n import TRANSLATIONS
    from kazma_ui.runs_api import _run_view, _runs_view
    from playwright.sync_api import sync_playwright

    ui = Path(__file__).resolve().parents[2] / "kazma-ui/kazma_ui"
    source = (ui / "templates/dashboard.html").read_text("utf-8")
    env = Environment(loader=DictLoader({"base.html": _SHELL, "dashboard.html": source}), autoescape=True)
    words = {k: v[lang] for k, v in TRANSLATIONS.items() if k.startswith("runs.count_") or k == "load_failed"}
    pages = {url: env.get_template(name).render(
        words=words, t=lambda key, **kw: words.get(key, key), t_plural=lambda *args: "", plural_forms=lambda key: {},
        js_version=lambda: "1", metrics={}, traces=[]) for url, name in [("/memory", "base.html"), ("/dashboard", "dashboard.html")]}
    run = Run("id", "chat_task", "task", "title", RunState.WAITING_HUMAN, "waiting", waiting_approval=True)
    turn = Run("turn", "chat_turn", "task", "turn", RunState.WAITING_HUMAN, "awaiting_approval")
    assets = {"/static/js/" + name: (ui / "static/js" / name).read_text("utf-8")
              for name in ("modules/nav.js", "space_scope.js", "dashboard.js", "dash_lists.js", "runs_panel.js")}
    assets["/nav-init.js"] = "import {initSoftNav} from '/static/js/modules/nav.js'; initSoftNav();"
    failed = partial = False

    def reply(route):
        path = urlsplit(route.request.url).path
        if path in pages:
            return route.fulfill(content_type="text/html", body=pages[path])
        if path.endswith(".js"):
            return route.fulfill(content_type="application/javascript", body=assets.get(path, ""))
        if path == "/api/memory/v2/admin/summary":
            if failed or route.request.headers.get("x-kazma-space") != "demo":
                return route.fulfill(status=400, json={"ok": False})
            if partial:
                return route.fulfill(json=dict(ok=True, beliefs_live=8, entities=None, entities_empty=0))
            return route.fulfill(json=dict(ok=True, beliefs_live=7, entities=3, entities_empty=0, entities_isolated=1))
        if path == "/api/runs":
            return route.fulfill(json={"ok": True, **_runs_view([run, turn], lang)})
        return route.fulfill(json={"ok": False})

    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page()
            page.route("**/*", reply)
            page.goto("https://demo.invalid/" + ("memory" if sidebar else "dashboard"))
            if sidebar:
                page.evaluate("document.body.dataset.original = 'yes'")
                page.locator("nav a").click()
            expect(page.locator("#memory-hub-kpis .dash-kpi-val")).to_have_text(["7", "3", "0", "1"], timeout=4000)
            if sidebar:
                expect(page.locator("body")).to_have_attribute("data-original", "yes")
            expect(page.locator("#runs-summary")).to_have_text(
                words["runs.count_attention.one"] + " · " + words["runs.count_active.zero"], timeout=4000)
            expect(page.locator("#runs-list .runs-row-state")).to_have_text([_run_view(run, lang)["state_label"]] * 2)
            expect(page.locator("#memory-hub-error")).to_be_hidden()
            expect(page).to_have_url("https://demo.invalid/dashboard")
            partial = True
            page.locator("#dash-refresh").click()
            expect(page.locator("#memory-hub-kpis .dash-kpi-val")).to_have_text(["8", "–", "0", "–"], timeout=4000)
            failed = True
            page.reload()
            error = page.locator("#memory-hub-error")
            expect(error).to_be_visible(timeout=4000)
            expect(error).to_have_text(words["load_failed"])
            failed = partial = False
            page.reload()
            expect(page.locator("#hub-beliefs")).to_have_text("7", timeout=4000)
            expect(error).to_be_hidden()
        finally:
            browser.close()
