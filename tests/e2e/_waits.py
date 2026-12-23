"""How a browser test reads the page: it waits for the state it asserts.

A page draws in its own steps: a click changes the data, and the screen
follows a moment later. Playwright's ``is_visible()``, ``count()``,
``inner_text()`` and the like answer at once, so an ``assert`` on one of
them races the drawing: it passes on an idle machine and fails on a loaded
CI runner (the Guide's question box in the merge queue, 2026-12-22).

* ``expect(locator)`` (Playwright's web-first assertions) retries until the
  state is there. Import it from here: Playwright's own default gives up
  after 5 seconds, sooner than the 30 its reads and clicks wait for their
  element, so a converted read would wait less than the read it replaced.
* ``eventually(where, read, check)`` is the same for what ``expect`` has no
  word for (a size, a text without its direction marks). It returns the
  value that passed.
* ``stays_hidden`` / ``stays_absent`` are for what must NOT come: a wait for
  "hidden" passes at its first look, before the page had time to be wrong.
  ``keeps(where, read, check)`` is the same for a value that must not change.
* ``at_rest(page)`` comes before a layout is measured: what the last action
  drew is on screen and nothing moves any more.

Playwright's own ``wait_for_function`` waits for a plain answer only. Given a
promise (an ``async`` function, a ``fetch``) it takes the first one for a yes,
also when it resolves to false: ``eventually(page, lambda p: p.evaluate(...))``
asks again until it is true.

``tests/test_browser_reads_gate.py`` refuses an ``assert`` on an immediate
read anywhere in this folder.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from typing import Any

import pytest

pytest.importorskip("playwright")

from playwright.sync_api import Locator, Page, expect  # noqa: E402
from playwright.sync_api import TimeoutError as PlaywrightTimeout  # noqa: E402

#: Playwright's own bound for an action, or a read that waits for its element.
SETTLE_MS = 30_000
#: How long something that must not come is watched. Playwright looks at 0,
#: 20, 70, 170 and 270 ms, and then only at 770.
QUIET_MS = 300
_POLL_MS = 50

expect.set_options(timeout=SETTLE_MS)

__all__ = ["QUIET_MS", "SETTLE_MS", "at_rest", "containing", "eventually", "expect", "keeps", "stays_absent",
           "stays_hidden"]

#: Two frames on, no transition or finite animation is running.
_AT_REST = """() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => done(
    document.getAnimations().every((a) => a.playState !== 'running'
        || (a.effect && a.effect.getTiming().iterations === Infinity))))))"""


def containing(text: str) -> re.Pattern[str]:
    """*text* anywhere in an attribute: ``to_have_attribute("class", containing("is-on"))``."""
    return re.compile(re.escape(text))


def eventually(where: Page | Locator, read: Callable[[Any], Any], check: Callable[[Any], Any] = bool,
               why: str = "", *, timeout: float = SETTLE_MS) -> Any:
    """Read ``read(where)`` until ``check(value)`` holds; return that value.

    Fails with the last value read. The pause between two reads runs the
    page's events, so a stubbed route is still answered meanwhile.
    """
    page = where.page if isinstance(where, Locator) else where
    deadline = time.monotonic() + timeout / 1000
    while True:
        value = read(where)
        if check(value):
            return value
        if time.monotonic() >= deadline:
            raise AssertionError(f"{why or 'the page never came to the expected state'}; last read: {value!r}")
        page.wait_for_timeout(_POLL_MS)


def keeps(where: Page | Locator, read: Callable[[Any], Any], check: Callable[[Any], Any],
          why: str = "", *, for_ms: float = QUIET_MS) -> Any:
    """``check`` holds for ``read(where)`` now and at every look within
    ``for_ms``; the last value read."""
    page = where.page if isinstance(where, Locator) else where
    deadline = time.monotonic() + for_ms / 1000
    while True:
        value = read(where)
        if not check(value):
            raise AssertionError(f"{why or 'it must not change'}; read: {value!r}")
        if time.monotonic() >= deadline:
            return value
        page.wait_for_timeout(_POLL_MS)


def at_rest(page: Page) -> None:
    """The last action is drawn and nothing on *page* is moving."""
    eventually(page, lambda page: page.evaluate(_AT_REST), why="something on the page never stopped moving")


def _never(locator: Locator, state: str, why: str, for_ms: float) -> None:
    try:
        locator.first.wait_for(state=state, timeout=for_ms)
    except PlaywrightTimeout:
        return
    raise AssertionError(f"{why or 'it must not come'}: {locator} is {state}")


def stays_hidden(locator: Locator, why: str = "", *, for_ms: float = QUIET_MS) -> None:
    """Nothing *locator* finds is shown now, nor within ``for_ms``."""
    _never(locator.filter(visible=True), "visible", why, for_ms)


def stays_absent(locator: Locator, why: str = "", *, for_ms: float = QUIET_MS) -> None:
    """*locator* finds nothing now, nor within ``for_ms``."""
    _never(locator, "attached", why, for_ms)
