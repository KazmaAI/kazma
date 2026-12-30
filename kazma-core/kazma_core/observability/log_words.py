"""At INFO and above, report the length of a person's words in every space."""

from __future__ import annotations

import re
import traceback
from pathlib import Path
from typing import Any

__all__ = ["args_for_log", "error_for_log", "words_for_log"]


def words_for_log(text: Any) -> str:
    """Count the whole value, including characters outside ASCII."""
    value = "" if text is None else str(text)
    return f"<{len(value)} chars>"


def args_for_log(args: Any) -> str:
    """Keep the tool's parameter names and count each value separately."""
    if not isinstance(args, dict):
        return words_for_log(args)
    return ", ".join(f"{key}={words_for_log(value)}" for key, value in args.items())


def error_for_log(exc: BaseException) -> str:
    """An error's kind, code, length and place: its own text can repeat what a person wrote."""
    try:
        codes = [str(getattr(exc, name, None) or "") for name in ("kind", "code", "sqlite_errorname", "sqlstate", "errno")]
        status = getattr(exc, "status_code", None) or getattr(getattr(exc, "response", None), "status_code", None)
        known = [code for code in codes if re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", code)] + ([f"HTTP {status}"] if isinstance(status, int) else [])
        steps = [(Path(frame.f_code.co_filename), line) for frame, line in traceback.walk_tb(exc.__traceback__)]
        own = [step for step in reversed(steps) if any(part.startswith("kazma_") for part in step[0].parts)]
        place = " < ".join(f"{path.name}:{line}" for path, line in dict.fromkeys([*steps[-1:], *own[:3]]))
        cause = f" from {error_for_log(exc.__cause__)}" if exc.__cause__ else ""
        return " ".join([type(exc).__name__, *known, words_for_log(exc)]) + (f" at {place}" if place else "") + cause
    except (AttributeError, LookupError, RuntimeError, TypeError, ValueError):  # its text or a property raises
        return type(exc).__name__
