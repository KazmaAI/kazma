"""Live division sandbox + cross-division authorization.

Fail-open when no division is configured (default single-operator).
When ``KAZMA_DIVISION`` / ``agent.division`` is set, MCP servers listed
in ``kazma-permissions.yaml`` ``divisions.<name>.denied_mcp_servers``
are blocked. Calls request authorization, listings only report omissions.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable
from typing import Any

from kazma_core.permissions import PermissionFileError, read_permission_file

__all__ = [
    "aclose_division_runtime",
    "check_division_tool",
    "current_division_context",
    "division_enforcement_on",
    "get_authorization_flow",
    "get_division_sandbox",
    "list_auth_requests",
    "mcp_server_from_tool",
    "reset_division_runtime",
]

logger = logging.getLogger(__name__)

_rbac: Any = None
_sandbox: Any = None
_flow: Any = None
_yaml_cache: dict[str, dict] = {}
_known_division: str | None = None  # the last one read from the settings

# Strong refs for best-effort close tasks scheduled from sync contexts.
_RESET_TASKS: set = set()


async def _aclose_component(comp: Any) -> None:
    """Close one runtime component's async resources (best-effort)."""
    if comp is None:
        return
    closer = getattr(comp, "close", None)
    if closer is not None:
        try:
            await closer()
        except Exception:
            logger.debug("[division] component close failed", exc_info=True)
    # AuthorizationFlow holds its AuditLogger (aiosqlite) internally —
    # close it too when present and not already owned by comp.close().
    audit_close = getattr(getattr(comp, "audit", None), "close", None)
    if audit_close is not None:
        try:
            await audit_close()
        except Exception:
            logger.debug("[division] audit close failed", exc_info=True)


async def aclose_division_runtime() -> None:
    """Close and reset all division-runtime singletons (async contexts).

    The components hold aiosqlite connections whose worker threads are
    NON-DAEMON — dropping the references without closing hangs interpreter
    shutdown after the event loop is gone (the CI POISON hang in
    tests/test_still_not_doing.py, deep-audit 2026-08-19 CI triage).
    """
    global _rbac, _sandbox, _flow
    old = [_rbac, _sandbox, _flow]
    _rbac = None
    _sandbox = None
    _flow = None
    _yaml_cache.clear()
    for comp in old:
        await _aclose_component(comp)


def reset_division_runtime() -> None:
    """Reset singletons, best-effort closing their async resources.

    From a running event loop the close is scheduled (strong-referenced);
    from sync context with no loop it runs on a throwaway loop. Components
    created on an already-closed loop may not fully close — prefer
    :func:`aclose_division_runtime` from async tests/teardowns.
    """
    import asyncio

    from kazma_core.eventloop import run_coroutine_sync

    global _rbac, _sandbox, _flow
    old = [_rbac, _sandbox, _flow]
    _rbac = None
    _sandbox = None
    _flow = None
    _yaml_cache.clear()

    async def _close_all() -> None:
        for comp in old:
            await _aclose_component(comp)

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop is not None:
        task = loop.create_task(_close_all())
        _RESET_TASKS.add(task)
        task.add_done_callback(_RESET_TASKS.discard)
    else:
        try:
            run_coroutine_sync(_close_all(), name="kazma-division-close")
        except Exception:
            logger.debug("[division] offline close failed", exc_info=True)


def division_enforcement_on() -> bool:
    """True exactly when :func:`check_division_tool` can block something.

    That needs a division (``KAZMA_DIVISION`` or ``agent.division``); without
    one every tool is allowed. A ``KAZMA_DIVISION_ENFORCE=1`` switch used to
    turn this on with no division set, so Settings reported "enforced" while
    nothing was — and a 2026-09-21 audit note cited it as a second way to
    enforce. It was never read by the check itself, and is gone (2026-09-25).
    """
    return current_division_context() is not None


def prime_division() -> None:
    """Remember the install setting when the built-in tools start."""
    if _known_division is not None:
        return
    from kazma_core.db.pg_helpers import store_errors
    from kazma_core.eventloop import run_where_no_loop

    try:
        run_where_no_loop(current_division_context)
    except store_errors() as exc:
        logger.warning("Division setting unavailable at startup (%s)", type(exc).__name__)


def current_division_context() -> tuple[str, str] | None:
    """``(user_id, division)`` or ``None`` when enforcement is off.

    During a settings outage use the last successful read, including an
    empty division. With no such read and no environment value, raise."""
    global _known_division
    div = (os.environ.get("KAZMA_DIVISION") or "").strip()
    if not div:
        from kazma_core.config_store import get_config_store

        try:
            _known_division = str(get_config_store().get("agent.division") or "").strip()
        except Exception as exc:
            if _known_division is None:
                raise
            logger.warning("[division] settings not readable (%s), the last known division counts", type(exc).__name__)
        div = _known_division
    if not div:
        return None
    user = (os.environ.get("KAZMA_DIVISION_USER") or "default").strip() or "default"
    return user, div


def mcp_server_from_tool(tool_name: str) -> str:
    name = (tool_name or "").strip()
    if name.startswith("mcp__"):
        from kazma_core.mcp.manager import mcp_tool_parts

        return mcp_tool_parts(name)[0]
    return ""


def _load_division(division: str) -> dict:
    data = read_permission_file(division=division) or {}
    return _yaml_cache.setdefault(division, data.get("divisions", {}).get(division, {}))


def _get_rbac() -> Any:
    global _rbac
    if _rbac is None:
        from kazma_core.rbac import RBACEngine

        _rbac = RBACEngine()
    return _rbac


def get_division_sandbox() -> Any:
    global _sandbox
    if _sandbox is None:
        from kazma_core.division_sandbox import DivisionSandbox

        _sandbox = DivisionSandbox(_get_rbac())
    return _sandbox


def get_authorization_flow() -> Any:
    global _flow
    if _flow is None:
        from kazma_core.authorization_flow import AuthorizationFlow

        _flow = AuthorizationFlow(_get_rbac())
    return _flow


def list_auth_requests() -> list[dict[str, Any]]:
    flow = get_authorization_flow()
    reqs = getattr(flow, "_requests", {}) or {}
    out = []
    for r in reqs.values():
        out.append(
            {
                "id": r.id,
                "user_id": r.user_id,
                "source_division": r.source_division,
                "target_division": r.target_division,
                "resource": r.resource,
                "justification": r.justification,
                "status": r.status,
                "created_at": r.created_at,
                "expires_at": r.expires_at,
            }
        )
    return out


def _mcp_allowed(server: str, spec: dict) -> bool:
    allowed = spec.get("allowed_mcp_servers", [])
    return server not in spec.get("denied_mcp_servers", []) and (not allowed or server in allowed)


async def division_result(check: Awaitable[str | None]) -> str | None:
    """Keep the same refusal at every dispatch boundary."""
    try:
        return await check
    except Exception as exc:
        logger.error("Division permissions check failed: %s", type(exc).__name__)
        try:
            if await asyncio.to_thread(current_division_context) is None:
                return None
        except Exception:
            logger.error("Could not determine the current division")
        return "Division permissions check failed. Nothing ran."


async def check_division_tool(tool_name: str, *, server: str | None = None, ask: bool = True) -> str | None:
    """Return an error string to block the tool, or None to allow.

    No division configured → None (fail-open). *ask* False makes no
    authorization request: a list over every server asks for nothing.
    """
    ctx = await asyncio.to_thread(current_division_context)  # a settings read (audit 2026-10-26 AUD-111)
    if ctx is None:
        return None
    user, division = ctx
    try:
        rbac = _get_rbac()
        if division in rbac.divisions and not await rbac.is_user_in_division(
            user, division
        ):
            await rbac.assign_role(
                user, division, "admin", granted_by="division_runtime"
            )
    except Exception:
        logger.debug("[division] membership ensure skipped", exc_info=True)
    if server is None:
        server = mcp_server_from_tool(tool_name)
    if not server:
        return None
    try:
        spec = _yaml_cache.get(division)
        if spec is None:
            spec = await asyncio.to_thread(_load_division, division)
        denied = not _mcp_allowed(server, spec)
    except PermissionFileError as exc:
        return str(exc)
    except Exception as exc:
        logger.error("Division permissions check failed: %s", type(exc).__name__)
        return "Division permissions check failed. Nothing ran."
    if denied and not ask:
        return f"[division] MCP server {server!r} denied for division {division!r}"
    if denied:
        try:
            flow = get_authorization_flow()
            req = await flow.request_access(
                user_id=user,
                source_division=division,
                target_division=division,
                resource=server,
                justification=f"tool {tool_name} needs MCP server {server}",
            )
            return (
                f"[division] MCP server {server!r} is outside {division} "
                f"allowlist. Authorization request {req.id} pending."
            )
        except Exception as exc:
            logger.debug("[division] auth request failed: %s", exc)
            return (
                f"[division] MCP server {server!r} denied for division "
                f"{division!r}"
            )
    return None
