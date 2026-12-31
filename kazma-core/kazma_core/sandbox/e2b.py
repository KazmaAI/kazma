"""E2B Firecracker sandbox for untrusted ``python_exec``.

Default remains Docker/local (one trusted operator). When an E2B API key is
set, HITL-approved code runs in a microVM instead of on the Kazma host.

Kill-switch: ``KAZMA_E2B=0``. Keys: ``KAZMA_E2B_API_KEY`` or ``E2B_API_KEY``.
SDK is optional: the ``sandbox`` extra (``pip install -e ".[sandbox]"`` in
the Kazma folder).
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

from kazma_core.errors import described_error
from kazma_core.install_hint import extra_install_hint

logger = logging.getLogger(__name__)

__all__ = ["NotStarted", "e2b_api_key", "e2b_available", "e2b_enabled", "e2b_selected", "run_python"]


class NotStarted(RuntimeError):
    """E2B gave no sandbox, so the code never reached one. The message is safe to show."""


def e2b_api_key() -> str:
    return (
        os.environ.get("KAZMA_E2B_API_KEY") or os.environ.get("E2B_API_KEY") or ""
    ).strip()


def e2b_enabled() -> bool:
    """:func:`e2b_selected`, and no when the execution profile can't be read."""
    from kazma_core.safety.deployment_policy import policy_read_failures

    try:
        return e2b_selected()
    except policy_read_failures():
        logger.warning("[e2b] execution profile unavailable; refusing cloud execution", exc_info=True)
        return False


def e2b_selected() -> bool:
    """Effective backend choice shared by execution and approval preflight.
    With a key set, a settings read that fails is raised: who decides where
    code runs must not take it for "no E2B".
    Never in a turn that runs on the person's own key only (Spaces S2-04,
    ``spaces.install_paid``): E2B is paid with the install's key. Never for
    a person's code (S4-05, S4-05b, ``spaces.member_code``): E2B always has
    the internet, unfiltered by Kazma, and is the install's paid key; a
    person allowed the network gets Kazma's filtered network instead."""
    from kazma_core.safety.deployment_policy import container_required
    from kazma_core.spaces.daily_limits import own_keys_only
    from kazma_core.spaces.member_code import code_rule

    raw = (os.environ.get("KAZMA_E2B") or "").strip().lower()
    if raw in ("0", "false", "off", "no") or not e2b_api_key():
        return False
    return not (own_keys_only() or code_rule().container_only or container_required())


def e2b_available() -> bool:
    """True when enabled AND an E2B SDK can be imported."""
    if not e2b_enabled():
        return False
    return _sdk() is not None


def _sdk() -> tuple[str, Any] | None:
    try:
        from e2b_code_interpreter import Sandbox  # type: ignore[import-not-found]

        return ("interpreter", Sandbox)
    except ImportError:
        pass
    try:
        from e2b import Sandbox  # type: ignore[import-not-found]

        return ("core", Sandbox)
    except ImportError:
        return None


def _format_result(*, stdout: str, stderr: str, exit_code: int, timeout: int) -> str:
    stdout = (stdout or "").rstrip()
    stderr = (stderr or "").rstrip()
    parts = [f"[sandbox: e2b timeout={timeout}s]", f"[Exit code: {exit_code}]"]
    if stdout:
        parts.append(f"[stdout]\n{stdout}")
    if stderr:
        parts.append(f"[stderr]\n{stderr}")
    body = "\n".join(parts)
    max_chars = 4000
    if len(body) > max_chars:
        return body[: max_chars - 20] + "\n…[truncated]"
    return body


def _run_sync(code: str, timeout: int) -> str:
    sdk = _sdk()
    if sdk is None:
        raise NotStarted(
            "E2B is configured but the SDK is missing. "
            f"Install the sandbox extra: {extra_install_hint('sandbox')}"
        )
    kind, Sandbox = sdk
    key = e2b_api_key()
    kwargs: dict[str, Any] = {"api_key": key} if key else {}
    # timeout is seconds for our API; E2B create timeout is seconds in REST,
    # milliseconds in some SDK versions — pass generously.
    try:
        try:
            sbx = Sandbox.create(timeout=max(int(timeout), 15), **kwargs)
        except TypeError:
            sbx = Sandbox.create(**kwargs)
    except Exception as exc:
        raise NotStarted(described_error("E2B gave no sandbox", exc, level=logging.WARNING)) from exc
    try:
        if kind == "interpreter" and hasattr(sbx, "run_code"):
            execution = sbx.run_code(code)
            logs = getattr(execution, "logs", None)
            stdout = ""
            stderr = ""
            if logs is not None:
                out = getattr(logs, "stdout", "") or ""
                err = getattr(logs, "stderr", "") or ""
                stdout = "".join(out) if isinstance(out, (list, tuple)) else str(out)
                stderr = "".join(err) if isinstance(err, (list, tuple)) else str(err)
            text = getattr(execution, "text", None) or getattr(execution, "results", None)
            if text and not stdout:
                stdout = str(text)
            err_obj = getattr(execution, "error", None)
            exit_code = 1 if err_obj else 0
            if err_obj and not stderr:
                stderr = str(err_obj)
            return _format_result(
                stdout=stdout, stderr=stderr, exit_code=exit_code, timeout=timeout
            )
        # Core SDK: write snippet and run python3
        if hasattr(sbx, "files") and hasattr(sbx.files, "write"):
            sbx.files.write("/tmp/kazma_snippet.py", code)
            cmd = getattr(sbx, "commands", None)
            if cmd is not None and hasattr(cmd, "run"):
                result = cmd.run("python3 /tmp/kazma_snippet.py", timeout=timeout)
                return _format_result(
                    stdout=str(getattr(result, "stdout", "") or ""),
                    stderr=str(getattr(result, "stderr", "") or ""),
                    exit_code=int(getattr(result, "exit_code", 0) or 0),
                    timeout=timeout,
                )
        raise NotStarted("E2B Sandbox has no run_code or commands.run")
    finally:
        for meth in ("kill", "close"):
            fn = getattr(sbx, meth, None)
            if callable(fn):
                try:
                    fn()
                except Exception:
                    logger.debug("[e2b] sandbox %s failed", meth, exc_info=True)
                break


async def run_python(code: str, timeout: int = 30) -> str:
    """Run *code* in an E2B microVM. :class:`NotStarted` when it certainly did
    not run; after any other exception it may have."""
    if not await asyncio.to_thread(e2b_enabled):  # a settings read (audit 2026-10-26 AUD-111)
        raise NotStarted("E2B is not enabled")
    return await asyncio.to_thread(lambda: _run_sync(code, int(timeout)))
