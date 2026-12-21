from __future__ import annotations

from playwright.sync_api import sync_playwright

from tests.e2e._unified_turn_harness import unified_turn_server

BOXES = {
    "/ide": "ide-fallback ide-chat-input",
    "/scheduled": "f-cron-form-prompt f-x-form-text",
    "/settings": "f-agent-system-prompt about-me-text f-import-data",
    "/swarm": "dispatch-task dispatch-context conditional-routes pipeline-prompt play-dispatch-task play-adv-metadata add-system-prompt tmpl-prompt",
    "/workspace": "ws-app-key",
    "/dashboard": "guide-question report-note",
}

MEASURE = """async id => {
    const el = document.getElementById(id);
    if (!el) return null;
    for (let node = el; node && node !== document.body; node = node.parentElement) {
        if (node.tagName === 'DETAILS') node.open = true;
        node.hidden = false;
        node.removeAttribute('x-cloak');
        if (getComputedStyle(node).display === 'none') node.style.setProperty('display','block','important');
    }
    function lines(n) {
        el.value = Array(n).fill('example مثال').join('\\n');
        el.dispatchEvent(new Event('input', {bubbles:true}));
        return new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve(el.offsetHeight))));
    }
    return [await lines(1),await lines(24),await lines(1)];
}"""

def test_long_fields_grow_and_shrink():
    """Exercise the real pages, opening hidden form ancestors without saving."""
    sizes = {}
    with unified_turn_server() as h, sync_playwright() as pw, pw.chromium.launch(headless=True) as browser:
        p = browser.new_page()
        p.route("**/*",lambda r: r.continue_() if r.request.url.startswith(h.base + "/") and r.request.method == "GET" else r.abort())
        p.goto(h.base + "/dashboard",wait_until="domcontentloaded")
        for path, ids in BOXES.items():
            resp=p.goto(h.base + path,wait_until="load")
            assert resp.status == 200
            if path == "/settings":
                p.wait_for_function("() => !Alpine.$data(document.querySelector('#settings-root')).loading")
            if path=="/dashboard":
                p.evaluate("""() => {const g=Alpine.store('guide'); g.menu={kind:'menu',menu:[]}; g.shown=true; Alpine.store('report').shown=true}""")
            for name in ids.split():
                sizes[name] = p.evaluate(MEASURE, name)
        browser.close()
    assert len(sizes) == 18
    failures = {name: sizes[name] for name in sizes if not sizes[name] or
                not (sizes[name][0] < sizes[name][1] and sizes[name][0] == sizes[name][2])}
    assert not failures, failures
