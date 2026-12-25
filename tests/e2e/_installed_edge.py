"""Starts this machine's own Microsoft Edge, with a profile that never asks Windows about the password.

A new, empty profile of Edge or Chrome asks Windows whether the account's
password is empty, and Windows counts the question as a wrong sign-in try:
ten in ten minutes lock the account. The browser keeps the answer in the
profile's ``Local State`` and asks again only after the password changed, so
a profile that holds it from the start never asks.

Playwright's ``launch`` makes an empty profile of its own, so Edge starts as a
persistent context on a prepared folder. The browser behind that context
makes further contexts like any other. ``tests/test_installed_edge_profile.py``
refuses every other start of an installed browser.
"""

from __future__ import annotations

import json
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from playwright.sync_api import Browser, Playwright

#: Chromium counts its time in microseconds from here.
_CHROMIUM_EPOCH = datetime(1601, 1, 1, tzinfo=UTC)


def _prepare(profile: Path) -> None:
    now = (datetime.now(UTC) - _CHROMIUM_EPOCH) // timedelta(microseconds=1)
    state = {"password_manager": {"os_password_blank": False, "os_password_last_changed": str(now)}}
    (profile / "Local State").write_text(json.dumps(state), encoding="utf-8")


@contextmanager
def installed_edge(p: Playwright) -> Iterator[Browser]:
    """The machine's Edge, without a window. Skips when it is not installed; any other failure to start is one."""
    with tempfile.TemporaryDirectory(prefix="kazma-edge-", ignore_cleanup_errors=True) as folder:
        _prepare(Path(folder))
        try:
            own = p.chromium.launch_persistent_context(folder, headless=True, channel="msedge")
        except Exception as exc:
            if "'msedge' is not found" not in str(exc):
                raise
            pytest.skip("Microsoft Edge is not installed on this machine; the Chromium case still runs")
        try:
            yield own.browser
        finally:
            own.close()
