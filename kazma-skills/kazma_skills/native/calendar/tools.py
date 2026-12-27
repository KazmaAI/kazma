"""Calendar Native Skill — list/create/update/delete events + find free slots.

Backends are selected by the router (``router.py``): Google Calendar and
Microsoft Outlook when a vault/env OAuth token is configured. Explicit
``provider=google`` / ``outlook`` fail closed (no silent sandbox). Auto
falls back to the in-memory sandbox when no account is connected.
All tools return human-readable ``str`` results.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Annotated, TypedDict

from kazma_core.agent.tool_refusal import RefusedBeforeEffect
from kazma_skills.native.calendar.backends.base import asked_times, operator_zone

logger = logging.getLogger(__name__)


class _EventFields(TypedDict, total=False):
    """The event fields to change; the others keep their values."""

    summary: Annotated[str, "the event's title"]
    start: Annotated[str, "the new start, ISO 8601 with its offset"]
    end: Annotated[str, "the new end, ISO 8601 with its offset"]
    location: Annotated[str, "the place"]
    description: Annotated[str, "the event's notes"]


async def _instants(times: dict[str, str], *, window: bool = False) -> dict[str, str]:
    """``asked_times`` on the operator's clock; what cannot be is refused
    before anything is sent."""
    try:
        return asked_times(times, await asyncio.to_thread(operator_zone), window=window)
    except ValueError as exc:
        raise RefusedBeforeEffect(f"Error: {exc}.") from exc


def _default_window(time_min: str = "", time_max: str = "") -> tuple[str, str]:
    """Default to 7 days from the start asked for, or from now."""
    lo = (time_min or "").strip() or datetime.now(timezone.utc).isoformat()
    if (time_max or "").strip():
        return lo, time_max
    try:
        if len(lo) == 10:  # a date as the end covers that whole day
            return lo, (datetime.fromisoformat(lo) + timedelta(days=6)).date().isoformat()
        return lo, (datetime.fromisoformat(lo) + timedelta(days=7)).isoformat()
    except (ValueError, OverflowError):
        return lo, lo  # refused by ``asked_times``, which says why


def _fmt(events: list) -> str:
    if not events:
        return "No events found."
    lines = []
    for e in events:
        loc = f" @ {e.get('location')}" if e.get("location") else ""
        lines.append(
            f"• {e.get('summary', '(no title)')}\n"
            f"  {e.get('start')} → {e.get('end')}{loc}\n"
            f"  id: {e.get('id')} ({e.get('provider', '?')})"
        )
    return "\n".join(lines)


async def list_events(
    time_min: str = "",
    time_max: str = "",
    max_results: int = 25,
    provider: str = "auto",
    account: str = "",
) -> str:
    """List upcoming calendar events (ISO 8601 bounds; defaults to next 7 days)."""
    from kazma_skills.native.calendar.router import (
        CalendarNotConnectedError,
        get_backend,
    )

    lo, hi = _default_window(time_min, time_max)
    bounds = await _instants({"start": lo, "end": hi}, window=True)
    try:
        # account: a mail account's name or address picks its calendar.
        # The router reads settings and the vault: off the event loop.
        backend = await asyncio.to_thread(get_backend, provider, account or None)
        events = await backend.list_events(bounds["start"], bounds["end"], max_results)
    except CalendarNotConnectedError as exc:
        # Raised while choosing the account, before anything was read or sent.
        raise RefusedBeforeEffect(f"Error: {exc.hint}") from exc
    except Exception as exc:  # noqa: BLE001
        return f"Error: could not list events — {type(exc).__name__}: {exc}"
    listing = f"Calendar: {backend.name}\n{_fmt(events)}"
    try:
        from kazma_core.safety.prompt_fence import fence_untrusted

        return fence_untrusted(listing, source="calendar")
    except Exception:
        logger.debug("prompt fence unavailable for calendar", exc_info=True)
        return listing


async def create_event(
    summary: str,
    start: str,
    end: str,
    location: str = "",
    description: str = "",
    provider: str = "auto",
    account: str = "",
) -> str:
    """Create a calendar event (start/end in ISO 8601)."""
    if not summary or not summary.strip():
        raise RefusedBeforeEffect("Error: event summary is required.")
    if not start or not end:
        raise RefusedBeforeEffect("Error: give start and end as ISO 8601 times, for example 2027-01-05T15:00.")
    when = await _instants({"start": start, "end": end})
    from kazma_skills.native.calendar.router import (
        CalendarNotConnectedError,
        get_backend,
    )

    try:
        # account: a mail account's name or address picks its calendar.
        # The router reads settings and the vault: off the event loop.
        backend = await asyncio.to_thread(get_backend, provider, account or None)
        ev = await backend.create_event(
            summary.strip(), when["start"], when["end"], location, description
        )
    except CalendarNotConnectedError as exc:
        # Raised while choosing the account, before anything was read or sent.
        raise RefusedBeforeEffect(f"Error: {exc.hint}") from exc
    except Exception as exc:  # noqa: BLE001
        return f"Error: could not create event — {type(exc).__name__}: {exc}"
    return f"Event created ({backend.name}):\n{json.dumps(ev, indent=2, default=str)}"


async def update_event(
    event_id: str,
    fields: _EventFields,
    provider: str = "auto",
    account: str = "",
) -> str:
    """Update an event by id.

    fields: only the fields to change (summary, start, end, location, description)
    """
    if not event_id or not event_id.strip().strip("."):  # ".." is no event: it is the calendar itself
        raise RefusedBeforeEffect("Error: event_id is required.")
    from kazma_skills.native.calendar.router import (
        CalendarNotConnectedError,
        get_backend,
    )

    # A null is a field not named, never "clear it"; a name no calendar has
    # changed nothing and was answered "updated".
    changes = {name: value for name, value in (fields or {}).items() if value is not None}
    known = list(_EventFields.__annotations__)
    if not changes or not set(changes) <= set(known):
        raise RefusedBeforeEffect(f"Error: name what to change, from: {', '.join(known)}.")
    changes |= await _instants({name: changes[name] for name in ("start", "end") if name in changes})
    try:
        # account: a mail account's name or address picks its calendar.
        # The router reads settings and the vault: off the event loop.
        backend = await asyncio.to_thread(get_backend, provider, account or None)
        ev = await backend.update_event(event_id.strip(), changes)
    except CalendarNotConnectedError as exc:
        # Raised while choosing the account, before anything was read or sent.
        raise RefusedBeforeEffect(f"Error: {exc.hint}") from exc
    except Exception as exc:  # noqa: BLE001
        return f"Error: could not update event — {type(exc).__name__}: {exc}"
    return f"Event updated ({backend.name}):\n{json.dumps(ev, indent=2, default=str)}"


async def delete_event(event_id: str, provider: str = "auto", account: str = "") -> str:
    """Delete a calendar event by id."""
    if not event_id or not event_id.strip().strip("."):  # ".." is no event: it is the calendar itself
        raise RefusedBeforeEffect("Error: event_id is required.")
    from kazma_skills.native.calendar.router import (
        CalendarNotConnectedError,
        get_backend,
    )

    try:
        # account: a mail account's name or address picks its calendar.
        # The router reads settings and the vault: off the event loop.
        backend = await asyncio.to_thread(get_backend, provider, account or None)
        ok = await backend.delete_event(event_id.strip())
    except CalendarNotConnectedError as exc:
        # Raised while choosing the account, before anything was read or sent.
        raise RefusedBeforeEffect(f"Error: {exc.hint}") from exc
    except Exception as exc:  # noqa: BLE001
        return f"Error: could not delete event — {type(exc).__name__}: {exc}"
    return f"Event {event_id} deleted ({backend.name})." if ok else f"Event {event_id} not found."


async def find_free_slots(
    date: str,
    duration_minutes: int = 30,
    provider: str = "auto",
    account: str = "",
) -> str:
    """Find free slots of ``duration_minutes`` on ``date`` (YYYY-MM-DD or ISO):
    its working day in the operator's zone (``backends.base.free_slots``)."""
    when = await _instants({"date": date})
    from kazma_skills.native.calendar.router import (
        CalendarNotConnectedError,
        get_backend,
    )

    try:
        # account: a mail account's name or address picks its calendar.
        # The router reads settings and the vault: off the event loop.
        backend = await asyncio.to_thread(get_backend, provider, account or None)
        slots = await backend.find_free_slots(when["date"], duration_minutes)
    except CalendarNotConnectedError as exc:
        # Raised while choosing the account, before anything was read or sent.
        raise RefusedBeforeEffect(f"Error: {exc.hint}") from exc
    except Exception as exc:  # noqa: BLE001
        return f"Error: could not find free slots — {type(exc).__name__}: {exc}"
    if not slots:
        return f"No {duration_minutes}-minute free slots found on {date} ({backend.name})."
    lines = [f"Free slots on {date} ({backend.name}, {duration_minutes} min):"]
    for s in slots:
        lines.append(f"  {s['start']} → {s['end']}")
    return "\n".join(lines)
