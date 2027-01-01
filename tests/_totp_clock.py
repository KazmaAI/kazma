"""One wall clock for test codes, their verification and session ages."""

from __future__ import annotations

import time

import pytest
from kazma_core.security import totp


def freeze(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start halfway through the real step. Leave monotonic deadlines alone."""
    now = (time.time() // totp.PERIOD + 0.5) * totp.PERIOD
    monkeypatch.setattr(time, "time", lambda: now)


def next_step(monkeypatch: pytest.MonkeyPatch) -> None:
    now = time.time() + totp.PERIOD
    monkeypatch.setattr(time, "time", lambda: now)


def code(secret: str, step_offset: int = 0) -> str:
    return totp._code_at(secret, int(time.time() // totp.PERIOD) + step_offset)
