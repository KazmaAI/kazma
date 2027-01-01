"""Shared mail identifier validation and known partial-result signal."""

from __future__ import annotations

from typing import Any


def valid_id(value: Any) -> str:
    """Trimmed *value*, or ``""`` when empty or only dots (``"."``, ``".."``)."""
    cleaned = str(value or "").strip()
    return "" if not cleaned.strip(". ") else cleaned


class MoveRefused(RuntimeError):
    """A change succeeded before the provider refused the move that followed."""

    def __init__(self, done: list[str], reason: str) -> None:
        super().__init__(reason)
        self.done = done
        self.reason = reason
