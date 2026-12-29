"""Task Scheduler Cron Native Skill — tools for scheduling reminders and agent tasks.

Scheduled audit 2026-10-13: every tool answers on a single-operator install
only (SCH-S03, decision D1), reads and changes the caller's tenant's jobs only,
never hands the model a chat address (SCH-S10), and resolves the operator's
zone and the delivery address once, off the event loop (SCH-E10).
"""

from __future__ import annotations

import asyncio
import json as _json
import logging
import sqlite3
from collections.abc import Awaitable
from typing import Any

from kazma_core.agent.tool_refusal import RefusedBeforeEffect, effect_unknown
from kazma_core.errors import described_error, safe_error

logger = logging.getLogger(__name__)


def _out(payload: dict[str, Any]) -> str:
    return _json.dumps(payload, ensure_ascii=False, indent=2)


async def _refused() -> dict[str, Any] | None:
    from kazma_core.cron.single_operator import REFUSAL_CODE, scheduled_refusal

    refusal = await asyncio.to_thread(scheduled_refusal)
    if refusal:
        return {"ok": False, "code": REFUSAL_CODE, "error": refusal}
    return None


def _context() -> dict[str, Any]:
    """The caller's tenant rule, zone, actor and source. Blocking (settings,
    the RBAC store): called through ``asyncio.to_thread``."""
    from kazma_core.cron.scheduler import get_cron_parent, resolve_cron_zone, scheduled_tenant_filter
    from kazma_core.safety.hitl import get_current_thread_id
    from kazma_core.tools.send_message import get_current_platform

    zone, zone_name = resolve_cron_zone()
    parent = get_cron_parent()
    thread = get_current_thread_id() or ""
    platform = get_current_platform() or "chat"
    if parent:
        source, actor = f"cron:{parent.get('job_id', '')}", f"agent:{parent.get('job_id', '')}"
    else:
        source, actor = "chat", f"agent:{platform}:{thread[:24]}"
    return {"tenant": scheduled_tenant_filter(), "zone": zone, "zone_name": zone_name,
            "thread": thread, "actor": actor, "source": source}


def _failure(message: str, exc: Exception) -> str:
    # Even verbose errors can contain private scheduler settings.
    info = safe_error(exc)
    return f"{message} ({info.code}, ref: {info.ref})."


async def _job_context() -> dict[str, Any]:
    try:
        return await asyncio.to_thread(_context)
    except Exception as exc:
        raise RefusedBeforeEffect(_failure("Error: Could not load scheduling context", exc)) from None


def _unchanged(verb: str, data: dict[str, Any]) -> RefusedBeforeEffect:
    reason = data.get("status") or data.get("code")
    return RefusedBeforeEffect(f"Error: The job was not {verb} ({reason}).\n{_out(data)}")


async def _change(call: Awaitable[dict[str, Any]], verb: str, *success: str) -> str:
    from kazma_core.cron.scheduler import CronLimitError
    from kazma_core.cron.timing import TimingError
    from kazma_core.spaces.identity import IdentityUnavailable

    try:
        # Each store method writes the job and event in one write_transaction.
        # A SQLite failure rolls back, including a failed commit. The scheduler
        # makes no database calls after that write. Keep reply formatting outside.
        try:
            result = await call
        except (sqlite3.Error, IdentityUnavailable) as exc:
            raise RefusedBeforeEffect(_failure(f"Error: The job was not {verb}", exc)) from None
        except RuntimeError as exc:
            if str(exc) != "CronStore DB not initialized":  # SQLiteCronStore._conn
                raise
            raise RefusedBeforeEffect(_failure(f"Error: The job was not {verb}", exc)) from None
        if not success:
            return _out({"ok": True, **_public(result)})
        if result["status"] not in success:
            raise _unchanged(verb, result)
        return _out(result)
    except (RefusedBeforeEffect, CronLimitError, TimingError):
        raise
    except Exception as exc:
        return effect_unknown(_failure(f"Error: Could not confirm whether the job was {verb}", exc))


def _booking_refused(exc: Exception, code: str) -> RefusedBeforeEffect:
    """A booking the scheduler refused before it wrote anything -- a job
    cap, the prompt, the address (``CronLimitError``), a timing it cannot
    book (``TimingError``) -- as a refusal: the model can correct the call
    and the turn goes on. Returned as ``{"ok": false}`` it read "effects
    unknown; this call must not be repeated" (the many-spaces soak S4-09, at
    the per-space cap). The cap it reached is named (``limit``)."""
    answer: dict[str, Any] = {"ok": False, "code": code, "error": str(exc)}
    limit = getattr(exc, "limit", None)
    if limit is not None:
        answer["limit"] = limit
    return _unchanged("scheduled", answer)


def _public(job: dict[str, Any]) -> dict[str, Any]:
    """A job as the model sees it: never the delivery address (SCH-S10)."""
    job = dict(job)
    job.pop("delivery_target", None)
    job.pop("tenant_id", None)
    return job


async def schedule_task(timing: str, prompt: str, kind: str = "reminder", tools: str = "read",
                        catchup_minutes: int = 0) -> str:
    """Schedule a reminder or an agent task for a future time.

    Args:
        timing: When it fires. One-off: '30m', '2h', '3d', or a date and time
            ('2026-12-01T09:00' is read in the operator's time zone; an offset
            or 'Z' is honored). Recurring: 'daily at 9am', 'daily at 21:30',
            'weekdays at 08:30', 'every mon,wed at 9:15pm', optionally followed
            by 'until 2026-12-31' or 'count 5'. Must be in the future.
        prompt: For a reminder, the EXACT message to deliver (do NOT wrap it in
            'send via Telegram' -- the scheduler delivers it). For a task, the
            goal the agent works on when it fires.
        kind: 'reminder' (default) delivers the prompt as written and runs no
            model; 'task' runs the agent at fire time and delivers its answer.
        tools: For a task, what it may use while nobody is watching: 'read'
            (default, read-only tools) or 'read_write'. Approval-gated tools
            are never available to a fired task.
        catchup_minutes: How late it may still run after downtime (default:
            the operator's setting, 60 minutes). Later, it is recorded as
            missed and the chat gets one notice instead.

    Returns:
        JSON with the job id, when it fires (UTC and the operator's zone), and
        what it will do -- or an error saying why it was not booked.
    """
    refused = await _refused()
    if refused:
        raise _unchanged("scheduled", refused)
    from kazma_core.cron.capabilities import normalize_capabilities, normalize_kind
    from kazma_core.cron.scheduler import CronLimitError, get_cron_scheduler, needs_own_address
    from kazma_core.cron.timing import TimingError
    from kazma_core.tools.send_message import resolve_delivery_target

    try:
        # The scheduler's own reading of both, asked before anything else.
        normalize_kind(kind, default="task")
        normalize_capabilities(tools)
    except ValueError as e:
        raise _booking_refused(e, "invalid_request") from None

    try:
        minutes = int(catchup_minutes)
    except (TypeError, ValueError, OverflowError):
        minutes = None
    if (minutes is None or minutes < 0 or isinstance(catchup_minutes, bool)
            or (not isinstance(catchup_minutes, str) and minutes != catchup_minutes)):
        raise RefusedBeforeEffect(
            "Error: catchup_minutes must be a whole number of 0 or more. Use 0 for the default."
        )

    scheduler = get_cron_scheduler()
    if scheduler is None:
        raise RefusedBeforeEffect("Error: Cron scheduler not initialized.")

    # Capture the chat this reminder was booked from so the result routes back
    # to the right conversation at fire time (AGENTS §16B). Web SSE/WS never
    # used to stamp `_gateway.delivery_target`, so every job was born
    # `target=(none)` and UNDELIVERABLE at fire time (2026-09-02).
    delivery_target = await asyncio.to_thread(resolve_delivery_target)
    # A person with no chat app of their own linked (S3-05): the scheduler
    # refuses it (``no_own_address``), saying how to link one.
    if not delivery_target and not needs_own_address():
        raise _unchanged("scheduled", {
            "ok": False, "code": "no_address",
            "error": (
                "Cannot schedule: no delivery address. Book from Telegram, or "
                "set connectors.telegram.swarm_chat_id / allowed_users so a "
                "Web-booked reminder can alert you."
            ),
        })
    platform = delivery_target.split(":", 1)[0] if ":" in delivery_target else "telegram"
    ctx = await _job_context()
    # A task booked after this turn read outside text: its prompt is the
    # model's words, so the fired turn starts having read outside text, with
    # the hosts the real user named (safety.outside_text_fetch).
    from kazma_core.safety.outside_text_fetch import delegation_state

    carried = delegation_state()
    try:
        return await _change(scheduler.schedule(
            timing=timing,
            prompt=prompt,
            platform=platform,
            # The booking thread: the cancel_job resolver verifies against
            # this thread's pending jobs (incident 2026-08-16).
            thread_id=ctx["thread"],
            delivery_target=delivery_target,
            kind=kind,
            capabilities=tools,
            catchup_minutes=minutes or None,
            tenant_id=ctx["tenant"] or None,
            actor=ctx["actor"],
            source=ctx["source"],
            zone=ctx["zone"],
            zone_name=ctx["zone_name"],
            outside_text=carried,
        ), "scheduled")
    except CronLimitError as e:
        raise _booking_refused(e, e.code) from None
    except TimingError as e:
        raise _booking_refused(e, "invalid_timing") from None


async def list_scheduled() -> str:
    """List scheduled reminders and tasks: status, timing, what each does,
    and how its last run and delivery went.

    Returns:
        JSON list of jobs.
    """
    refused = await _refused()
    if refused:
        return _out(refused)
    from kazma_core.cron.scheduler import get_cron_scheduler

    scheduler = get_cron_scheduler()
    if scheduler is None:
        return "Error: Cron scheduler not initialized."
    try:
        ctx = await _job_context()
        jobs = await scheduler.list_jobs(tenant_id=ctx["tenant"], scoped=ctx["tenant"] is not None,
                                         zone=ctx["zone"], zone_name=ctx["zone_name"])
        return _out([_public(j) for j in jobs])
    except RefusedBeforeEffect:
        raise
    except Exception as e:
        return described_error("Error: listing scheduled tasks", e)


async def cancel_scheduled(job_id: str) -> str:
    """Cancel a scheduled reminder or task by its job ID.

    A job running right now is cancelled when this run ends.

    Args:
        job_id: The unique identifier of the job to cancel.

    Returns:
        JSON with the outcome: cancelled, cancel_pending, not_found or not_cancellable.
    """
    refused = await _refused()
    if refused:
        raise _unchanged("cancelled", refused)
    from kazma_core.cron.scheduler import get_cron_scheduler

    scheduler = get_cron_scheduler()
    if scheduler is None:
        raise RefusedBeforeEffect("Error: Cron scheduler not initialized.")
    ctx = await _job_context()
    call = scheduler.cancel(job_id, tenant_id=ctx["tenant"], actor=ctx["actor"], source=ctx["source"])
    return await _change(call, "cancelled", "cancelled", "cancel_pending")


async def edit_scheduled(job_id: str, timing: str = "", prompt: str = "") -> str:
    """Edit a scheduled job's timing and/or prompt.

    Provide at least one of timing or prompt. A job that already finished is
    not brought back by an edit (book it again instead); a job running right
    now takes the change when this run ends.

    Args:
        job_id: The unique identifier of the job to edit.
        timing: New timing, in the forms schedule_task accepts (optional).
        prompt: New prompt (optional).

    Returns:
        JSON with the outcome: rescheduled, edit_pending, not_found,
        not_editable, not_yours (a new prompt for a job that acts for
        someone else) or error.
    """
    refused = await _refused()
    if refused:
        raise _unchanged("changed", refused)
    from kazma_core.cron.scheduler import get_cron_scheduler

    scheduler = get_cron_scheduler()
    if scheduler is None:
        raise RefusedBeforeEffect("Error: Cron scheduler not initialized.")

    if not (timing or "").strip() and not (prompt or "").strip():
        raise RefusedBeforeEffect("Error: provide at least one of timing or prompt to edit.")

    ctx = await _job_context()
    # A prompt rewritten after this turn read outside text takes the
    # turn's state, as a booking does (safety.outside_text_fetch).
    from kazma_core.safety.outside_text_fetch import delegation_state

    return await _change(scheduler.reschedule(
        job_id,
        timing=(timing or "").strip() or None,
        prompt=(prompt or "").strip() or None,
        tenant_id=ctx["tenant"],
        actor=ctx["actor"],
        source=ctx["source"],
        zone=ctx["zone"],
        zone_name=ctx["zone_name"],
        outside_text=delegation_state(),
    ), "changed", "rescheduled", "edit_pending")
