"""A page reached by soft navigation whose script does not load is loaded in
full, never bound without its components.

Once, right after a reload of the live server, the X page said "replyToId is
not defined", "threadSegments is not defined": the sidebar's soft navigation
(``modules/nav.js``) swapped the page in while the server was restarting, the
page's script (``x_studio.js``) answered 502, and nav.js bound Alpine on the
markup anyway -- every field of a component that was never defined threw.
nav.js now stops at a script that did not load and loads the page in full.

The test arrives at /x from another page by a link, with the script that
soft navigation asks for answering 502; the full load that follows gets it.

Control: the old nav.js (the script's failure not read) binds the page
without its component: every field throws, and the page stays broken.
"""

from __future__ import annotations

import re

import pytest

pytest.importorskip("playwright.sync_api")

from tests.e2e._unified_turn_harness import unified_turn_server  # noqa: E402
from tests.e2e._waits import eventually  # noqa: E402

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

#: What nav.js read of a page script's load before: nothing.
_READS_THE_LOAD = re.compile(
    r"if \(isPageBundle\(s\) && !\(await runPageBundle\(s\)\)\) \{\s*"
    r"throw new Error\('a page script did not load: ' \+ s\.getAttribute\('src'\)\);\s*\}")


_X_STATE_JS = """() => {
    const el = document.querySelector('.xs-wrap');
    let data = null;
    let dataError = '';
    try {
        data = window.Alpine && el ? Alpine.$data(el) : null;
    } catch (error) { dataError = String(error); }
    return {
        path: location.pathname,
        noFullLoad: window.__noFullLoad,
        hasWrap: !!el,
        hasAlpine: !!window.Alpine,
        dataError,
        composerLoaded: data ? !!data._composerLoaded : null,
        composerError: data ? data.composerError : null,
        destroyed: data ? !!data._destroyed : null,
    };
}"""


def _x_failure_detail(pg, said: list[str], failed: list[str]) -> str:
    """What the page and its requests actually said when the X page stayed broken."""
    try:
        state = pg.evaluate(_X_STATE_JS)
    except Exception as exc:  # noqa: BLE001 - diagnostics must not mask the failure
        state = {"evaluate_error": str(exc)[:300]}
    requests = "\n".join(line[:300] for line in failed[-15:]) or "(none recorded)"
    console = "\n".join(line[:300] for line in said[-15:]) or "(none)"
    return f"page state: {state!r}\nfailed requests:\n{requests}\nconsole:\n{console}"


def _missing_component(lines: list[str]) -> bool:
    return any("replyToId is not defined" in text or "xStudioPage is not defined" in text for text in lines)


def _arrive_at_x_with_its_script_failing(*, old_nav: bool) -> tuple[list[str], bool, str]:
    """Every error the page said on the way to /x, and whether the X page
    then works (its component bound, its composer loaded)."""
    from playwright.sync_api import sync_playwright

    with unified_turn_server() as h, sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            pg = browser.new_context().new_page()
            said: list[str] = []
            failed: list[str] = []
            pg.on("pageerror", lambda error: said.append(str(error)))
            pg.on("console", lambda message: said.append(message.text)
                  if message.type in ("error", "warning") else None)

            def _on_response(response) -> None:
                try:
                    if response.status >= 400:
                        failed.append(
                            f"HTTP {response.status} {response.request.method} {response.url}")
                except Exception:  # noqa: BLE001 - a gone request is not diagnostic
                    pass

            def _on_request_failed(request) -> None:
                try:
                    failed.append(
                        f"REQUEST FAILED {request.method} {request.url}: {request.failure}")
                except Exception:  # noqa: BLE001
                    pass

            pg.on("response", _on_response)
            pg.on("requestfailed", _on_request_failed)
            if old_nav:
                def serve_old_nav(route) -> None:
                    response = route.fetch(max_retries=2)
                    text = response.text()
                    old, count = _READS_THE_LOAD.subn("if (isPageBundle(s)) await runPageBundle(s);", text)
                    assert count == 1, "control: the read of a script's load was not found in nav.js"
                    route.fulfill(response=response, body=old)

                pg.route(re.compile(r"/static/js/modules/nav\.js"), serve_old_nav)
            pg.goto(f"{h.base}/memory", wait_until="domcontentloaded")
            pg.wait_for_function("() => !!window.Alpine", timeout=30000)
            # The script soft navigation asks for (it adds _sn=) answers as a
            # server restarting does; a page load's own request gets it.
            pg.route(re.compile(r"/static/js/x_studio\.js\?.*_sn="),
                     lambda route: route.fulfill(status=502, body="Bad Gateway"))
            pg.evaluate("""() => {
                window.__noFullLoad = true;
                const a = document.createElement('a');
                a.href = '/x';
                a.textContent = 'X';
                document.body.appendChild(a);
                a.click();
            }""")
            pg.wait_for_function("() => location.pathname === '/x'", timeout=30000)
            works = True
            # The real page gets a busy-machine-sized bound; the control keeps
            # the short wait: its broken page must stay unbound.
            composer_timeout = 20000 if old_nav else 60000
            try:  # loaded in full, its component bound and its composer read
                pg.wait_for_function(
                    "() => { const el = document.querySelector('.xs-wrap');"
                    " return window.__noFullLoad === undefined && el && window.Alpine"
                    " && Alpine.$data(el)._composerLoaded; }", timeout=composer_timeout)
            except Exception:  # noqa: BLE001 - the page not working is the answer
                works = False
            if old_nav:
                eventually(pg, lambda _: said, _missing_component)
            else:
                pg.wait_for_timeout(300)  # an expression error is thrown on a timer
            detail = "" if works else _x_failure_detail(pg, said, failed)
            return [text for text in said if "is not defined" in text], works, detail
        finally:
            browser.close()


def test_a_script_that_does_not_load_loads_the_page_in_full() -> None:
    unbound, works, detail = _arrive_at_x_with_its_script_failing(old_nav=False)
    assert unbound == [], unbound
    assert works, "the X page did not work after its full load\n" + detail


def test_control_the_old_soft_navigation_binds_the_page_without_its_component() -> None:
    unbound, works, _detail = _arrive_at_x_with_its_script_failing(old_nav=True)
    assert not works
    assert _missing_component(unbound), unbound
