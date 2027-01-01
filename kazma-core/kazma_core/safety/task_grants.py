"""Task approval for local work. File cards grant only the received document.

The chat button and the check at use share the local tool policy. A file
card is answered in the graph and never enables a thread-wide grant.

Auto-expiry is two-layered:
  1. **New user message** — ``clear_task_grant(thread_id)`` is called at
     the gateway message-entry point, so the moment the user sends a new
     message (not a tool-approval callback), the task is done and safety
     re-engages. This is the natural task boundary.
  2. **TTL safety net** — 10 minutes, fixed (a caller may pass a shorter
     ``ttl_seconds``), so a grant can never persist indefinitely even if the
     user walks away. No environment variable changes it: the docs named
     one nothing read (audit 2026-10-26 AUD-062), and a longer net is a
     wider blast radius, not a setting.

Storage: ConfigStore key ``task_grant.{holder}``, category ``safety``: the
chat's thread id, and once Spaces is enforced the thread and the person
(``safety.grant_holder``, S2-06). Mirrors the ``hitl_grants.py`` pattern.
"""

from __future__ import annotations

import logging
import time
from typing import Any

logger = logging.getLogger(__name__)

__all__ = ["grant_task", "has_task_grant", "clear_task_grant", "task_grant_status"]

# Default TTL: 10 minutes. Enough for a multi-step task (fix a PDF, run a
# build, etc.) without leaving safety disabled indefinitely. Not read from
# the environment (audit 2026-10-26 AUD-062).
_DEFAULT_GRANT_TTL = 10 * 60


def _local_step(name: str) -> bool:
    from kazma_core.safety.hitl import ALWAYS_HITL_TOOLS
    from kazma_core.safety.outside_text_fetch import FETCH_URL_FIELDS
    from kazma_core.safety.side_effects import EffectKind, get_effect_profile

    profile = get_effect_profile(name)
    return (profile.registered and name not in ALWAYS_HITL_TOOLS and name not in FETCH_URL_FIELDS
            and not name.startswith(("mcp__", "memory_", "settings_", "vault_", "web_", "browser_",
                                     "http_", "x_", "email_", "send_"))
            and profile.effect in {EffectKind.WRITE_FS, EffectKind.WORKING_STATE, EffectKind.READ})


def card_scope(tools: list, tool: str, card: Any) -> str:
    """Which task, if any, this live card can authorize."""
    from kazma_core.safety.file_task import DOCUMENTS
    from kazma_core.safety.hitl_grants import one_time_only, tools_to_grant

    names = tools_to_grant(tools, tool)
    if not names:
        return ""
    payload = card if isinstance(card, dict) else {}
    notes = {note.get("code") for note in payload.get("card_notes") or () if isinstance(note, dict)}
    if ("file_task" in notes and len(tools) == 1
            and notes <= {"file_task", "risk_tier", "set_to_ask", "print_limits", "hidden_parts"}
            and set(names) <= DOCUMENTS and not payload.get("effect_card")):
        return "file"
    if "file_task" in notes or one_time_only(tools, tool, card=card) or not all(_local_step(name) for name in names):
        return ""
    return "local"


def _cs() -> Any:
    """Lazy ConfigStore accessor (avoids circular import at module load)."""
    from kazma_core.config_store import get_config_store

    return get_config_store()


def grant_task(
    thread_id: str,
    *,
    actor: str = "unknown",
    ttl_seconds: int | None = None,
    person: str | None = None,
    from_card: bool = False,
) -> dict[str, Any]:
    """Grant eligible steps for this thread until the next user message or TTL.

    Args:
        thread_id: The conversation thread to grant on.
        actor: Who approved (sender ID, for audit).
        ttl_seconds: Override the default TTL (default 10 min).

    Returns:
        Status dict with ``active``, ``expires_at``, etc.
    """
    if not thread_id:
        return {"active": False, "error": "no thread_id"}
    from kazma_core.safety.grant_holder import holder

    key_holder = holder(thread_id, person)
    if not key_holder:
        return {"active": False, "error": "no person to grant it to"}
    from kazma_core.spaces.approvals import standing_grant_refusal

    refused = standing_grant_refusal(person)
    if refused:
        # A person whose cards go to approvers does not skip them (Spaces
        # S2-05, N4); an approver's grant from the card they answered passes.
        logger.warning("[SECURITY] grant refused thread=%s actor=%s: %s", thread_id, actor, refused)
        return {"active": False, "error": refused}

    ttl = ttl_seconds if ttl_seconds is not None else _DEFAULT_GRANT_TTL
    now = time.time()
    from kazma_core.spaces.approvals import made_by_a_person

    payload = {
        "enabled": True,
        "local_only": from_card,
        "since": now,
        "actor": actor,
        "granted_by": made_by_a_person(),
        "ttl_seconds": ttl,
        "expires_at": (now + ttl) if ttl else None,
    }
    key = f"task_grant.{key_holder}"
    _cs().set(key, payload, category="safety")
    logger.warning(
        "[SECURITY] TASK GRANT enabled for thread=%s actor=%s ttl=%ds",
        thread_id,
        actor,
        ttl,
    )
    return task_grant_status(thread_id, person)


def has_task_grant(thread_id: str | None, person: str | None = None, *, tool: str = "") -> bool:
    """True if an active (non-expired) task grant exists for this thread.

    Auto-expires + cleans up on TTL. Returns False for empty thread_id.
    """
    if not thread_id:
        return False
    status = task_grant_status(thread_id, person)
    return bool(status.get("active")) and (not tool or not status.get("local_only") or _local_step(tool))


def task_grant_by(thread_id: str | None, person: str | None = None) -> str:
    """Who made the task grant (``granted_by``), "" when nobody is recorded."""
    from kazma_core.safety.grant_holder import holder

    key_holder = holder(thread_id, person)
    raw = _cs().get(f"task_grant.{key_holder}") if key_holder else None
    return str(raw.get("granted_by") or "") if isinstance(raw, dict) else ""


def clear_task_grant(thread_id: str, person: str | None = None) -> bool:
    """Remove a task grant (safety re-engages). Returns True if one was cleared."""
    from kazma_core.safety.grant_holder import holder

    key_holder = holder(thread_id, person)
    if not key_holder:
        return False
    key = f"task_grant.{key_holder}"
    try:
        existing = _cs().get(key)
        if existing is None:
            return False
        _cs().delete(key)
        logger.info("[SECURITY] TASK GRANT cleared for thread=%s", thread_id)
        return True
    except Exception:
        return False


def task_grant_status(thread_id: str | None, person: str | None = None) -> dict[str, Any]:
    """Return the task-grant status for a thread (auto-expires on TTL), for
    *person* once Spaces is enforced (the person bound now when None)."""
    from kazma_core.safety.grant_holder import holder

    key_holder = holder(thread_id, person)
    if not key_holder:
        return {"active": False}
    key = f"task_grant.{key_holder}"
    try:
        raw = _cs().get(key)
        if raw is None:
            return {"active": False}
        # Tolerate legacy bare-True payloads.
        if raw is True:
            raw = {"enabled": True, "since": 0, "ttl_seconds": _DEFAULT_GRANT_TTL}
        if not isinstance(raw, dict):
            return {"active": False}

        now = time.time()
        expires_at = raw.get("expires_at")
        ttl = raw.get("ttl_seconds", _DEFAULT_GRANT_TTL)

        # Check expiry.
        if expires_at is not None and now >= float(expires_at):
            try:
                _cs().delete(key)
            except Exception:
                # Safe to ignore (audit O3): the grant is already treated as
                # expired below regardless of whether the row was removed, so
                # a failed delete costs a stale row, never a live grant.
                logger.debug(
                    "[task_grants] could not delete expired grant %s", key,
                    exc_info=True,
                )
            logger.info(
                "[SECURITY] TASK GRANT expired (TTL %ds) for thread=%s",
                ttl,
                thread_id,
            )
            return {"active": False, "expired": True}

        remaining = (float(expires_at) - now) if expires_at else None
        return {
            "active": bool(raw.get("enabled")),
            "local_only": bool(raw.get("local_only", True)),
            "since": raw.get("since"),
            "actor": raw.get("actor"),
            "ttl_seconds": ttl,
            "remaining_seconds": round(remaining, 1) if remaining else None,
            "expires_at": expires_at,
        }
    except Exception as exc:
        logger.debug("[task_grants] status read failed for %s: %s", thread_id, exc)
        return {"active": False, "error": str(exc)}
