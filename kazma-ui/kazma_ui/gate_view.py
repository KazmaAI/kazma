"""HITL display state — one function, at the wire.

The client paints ``view``. It does not re-derive. Plan:
``docs/plans/HITL_VIEW_MODEL.md``.

Interactivity is never taken from a part stamp. The stamp may label a
gate that is already known not-interactive (historical Approved/Denied).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Mapping, NotRequired, Sequence, TypedDict

from kazma_core.security.approval_args import redact_gate
from kazma_ui.turn_document import hitl_parts_of

logger = logging.getLogger(__name__)

__all__ = [
    "GateView",
    "apply_views_to_parts",
    "attach_gate_views_to_done_frame",
    "attach_view_to_hitl_frame",
    "interrupt_id_of",
    "is_hitl_frame_type",
    "resolve_gate_views",
    "stamp_parts_for_read",
    "view_for_interrupt",
    "live_snapshot",
    "live_snapshot_async",
]

_TERMINAL_PART_STATES = frozenset({
    "approved",
    "denied",
    "timeout",
    "error",
    "settled",
    "done",
    "inflight",
})
_INFLIGHT_ROW_STATES = frozenset({"claimed", "resuming"})
_TERMINAL_ROW_STATES = frozenset({
    "settled",
    "timeout",
    "superseded",
    "error",
})


class GateView(TypedDict):
    gate_id: str
    interrupt_id: str
    tool: str
    kind: str
    state: str
    interactive: bool
    slot: str
    payload: NotRequired[dict[str, Any]]


def interrupt_id_of(part: Mapping[str, Any] | None) -> str:
    """Interrupt / gate id stamped on a HITL part (or its payload)."""
    if not isinstance(part, Mapping):
        return ""
    raw = part.get("interrupt_id") or part.get("gate_id")
    if raw:
        return str(raw).strip()
    payload = part.get("payload")
    if isinstance(payload, Mapping):
        return str(
            payload.get("interrupt_id") or payload.get("gate_id") or ""
        ).strip()
    return ""


def _part_state(part: Mapping[str, Any]) -> str:
    return str(part.get("state") or "pending").strip().lower() or "pending"


def _part_tool(part: Mapping[str, Any]) -> str:
    raw = str(part.get("tool") or part.get("tool_name") or "").strip()
    if raw:
        return raw
    payload = part.get("payload")
    if isinstance(payload, Mapping):
        return str(payload.get("tool") or payload.get("tool_name") or "").strip()
    return ""


def _part_kind(part: Mapping[str, Any]) -> str:
    payload = part.get("payload")
    if isinstance(payload, Mapping):
        kind = str(payload.get("kind") or "").strip()
        if kind:
            return kind
    return str(part.get("kind") or "security").strip() or "security"


def _row_id(row: Any) -> str:
    return str(getattr(row, "gate_id", "") or "").strip()


def _row_alias(row: Any) -> str:
    return str(getattr(row, "alias_id", "") or "").strip()


def _row_state(row: Any) -> str:
    return str(getattr(row, "state", "") or "").strip().lower()


def _row_tool(row: Any) -> str:
    return str(getattr(row, "tool", "") or "").strip()


def _row_kind(row: Any) -> str:
    return str(getattr(row, "kind", "") or "security").strip() or "security"


def _index_rows(live_rows: Sequence[Any] | None) -> dict[str, Any]:
    by: dict[str, Any] = {}
    for row in live_rows or ():
        gid = _row_id(row)
        if gid and gid not in by:
            by[gid] = row
        alias = _row_alias(row)
        if alias and alias not in by:
            by[alias] = row
    return by


def _view(
    *,
    gate_id: str,
    interrupt_id: str,
    tool: str,
    kind: str,
    state: str,
    interactive: bool,
    slot: str,
) -> GateView:
    return {
        "gate_id": gate_id,
        "interrupt_id": interrupt_id or gate_id,
        "tool": tool,
        "kind": kind or "security",
        "state": state,
        "interactive": bool(interactive),
        "slot": slot,
    }


def worker_outcome(row: Any, outcome: str | None = None) -> Any:
    from dataclasses import replace
    if getattr(row, "mechanism", "") != "swarm_bus" or _row_state(row) not in ("pending", "claimed"):
        return row
    if outcome is None:
        from kazma_core.db.pg_helpers import store_errors
        from kazma_core.swarm import shared_approvals
        try:
            outcome = (shared_approvals.get(row.gate_id) or {}).get("status")
            if outcome == "pending":
                import json
                from kazma_ui.hitl_gate_bridge import worker_tip

                return replace(row, payload_json=json.dumps(dict(row.payload(), worker_tip=worker_tip(row))))
        except store_errors():
            logger.warning("[gate_view] worker decision unavailable")
    return replace(row, state="settled", decision=outcome) if outcome in ("approved", "denied") else row


def status_rows(thread_id: str) -> tuple[list[Any], list[Any]]:
    from kazma_core.safety.hitl_gates import display_gates, recent_worker_gates
    rows = display_gates(thread_id)
    live = [r for r in rows if r.is_live]
    views = {r.gate_id: worker_outcome(r) for r in rows}
    views.update((r.gate_id, r) for r in recent_worker_gates(thread_id))
    return live, sorted(views.values(), key=lambda r: r.created_at)


def _view_from_row(row: Any, *, part: Mapping[str, Any] | None = None) -> GateView:
    iid = interrupt_id_of(part) if part else ""
    gid = _row_id(row)
    st = _row_state(row)
    tool = _part_tool(part) if part else ""
    kind = _part_kind(part) if part else ""
    if st == "pending":
        out = _view(
            gate_id=gid,
            interrupt_id=iid or gid,
            tool=tool or _row_tool(row),
            kind=kind or _row_kind(row),
            state="pending",
            interactive=True,
            slot="pending",
        )
        from kazma_ui.hitl_gate_bridge import WORKER_CARD_MECHANISMS, chat_app_card, gate_row_to_pending_item_fields

        if getattr(row, "mechanism", "") in WORKER_CARD_MECHANISMS:
            item = gate_row_to_pending_item_fields(row)
            out["payload"] = dict(item, args=item["arguments"], tool=item["tool_name"])
            return out
        try:
            pl = row.payload() if hasattr(row, "payload") else None
            if isinstance(pl, dict) and pl:
                out["payload"] = {**pl, **chat_app_card(pl)}
                if not out["tool"]:
                    out["tool"] = str(pl.get("tool") or pl.get("tool_name") or "")
        except Exception:
            pass
        return out
    if st in _INFLIGHT_ROW_STATES:
        from kazma_ui.hitl_decision import DECISIONS

        # The graph can still be resuming after the decision was recorded.
        # Require the stamp and the registry to agree, including auto-denial.
        stamp = _part_state(part or {})
        confirmed = st == "resuming" and (stamp, getattr(row, "decision", "")) in DECISIONS.values()
        return _view(
            gate_id=gid,
            interrupt_id=iid or gid,
            tool=tool or _row_tool(row),
            kind=kind or _row_kind(row),
            state=stamp if confirmed else "inflight",
            interactive=False,
            slot="settled",
        )
    outcome = st
    if st == "settled":
        decision = str(getattr(row, "decision", "") or "").strip().lower()
        if decision in ("approve", "approved", "yolo") or decision.startswith("option:"):
            outcome = "approved"
        elif decision in ("deny", "denied", "aborted", "cancelled"):
            outcome = "denied"
        else:
            ps = _part_state(part or {})
            outcome = ps if ps in _TERMINAL_PART_STATES and ps != "inflight" else "error"
    return _view(
        gate_id=gid,
        interrupt_id=iid or gid,
        tool=tool or _row_tool(row),
        kind=kind or _row_kind(row),
        state=outcome,
        interactive=False,
        slot="settled",
    )


def _view_from_part_alone(part: Mapping[str, Any]) -> GateView:
    iid = interrupt_id_of(part)
    ps = _part_state(part)
    if ps == "pending":
        state = "error"
    elif ps in _TERMINAL_PART_STATES:
        state = ps
    else:
        state = ps or "error"
    return _view(
        gate_id=iid,
        interrupt_id=iid,
        tool=_part_tool(part),
        kind=_part_kind(part),
        state=state,
        interactive=False,
        slot="settled",
    )


def resolve_gate_views(
    parts: Sequence[Mapping[str, Any]] | None,
    live_rows: Sequence[Any] | None,
    *,
    authoritative: bool,
) -> list[GateView]:
    """Return the display state for every HITL part (and uncovered live rows).

    ``authoritative=False`` (registry unread / kill-switch / missing list)
    omits every gate — honest empty, not a lying card.

    ``live_rows`` is the display snapshot (live questions plus failed
    resumes). Historical settled gates have no covering row; their label
    comes from the part stamp inside this function, never from the client.
    """
    if not authoritative:
        return []

    by_id = _index_rows(live_rows)
    seen_row_ids: set[str] = set()
    out: list[GateView] = []

    for part in hitl_parts_of(list(parts) if parts is not None else None):
        iid = interrupt_id_of(part)
        row = by_id.get(iid) if iid else None
        if row is not None:
            view = _view_from_row(row, part=part)
            seen_row_ids.add(_row_id(row))
        else:
            view = _view_from_part_alone(part)
        out.append(view)

    for row in live_rows or ():
        gid = _row_id(row)
        if not gid or gid in seen_row_ids:
            continue
        out.append(_view_from_row(row))
        seen_row_ids.add(gid)
    return out


def apply_views_to_parts(
    parts: Sequence[Mapping[str, Any]] | None,
    views: Sequence[Mapping[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Shallow-copy *parts* and stamp matching HITL entries with ``view``.

    Does not mutate the input. Parts without a matching view are copied
    unchanged (no ``view`` key) so a client that consumes ``part.view``
    omits chrome rather than inventing it.
    """
    by: dict[str, Mapping[str, Any]] = {}
    for view in views or ():
        if not isinstance(view, Mapping):
            continue
        for key in (view.get("interrupt_id"), view.get("gate_id")):
            kid = str(key or "").strip()
            if kid and kid not in by:
                by[kid] = view
    out: list[dict[str, Any]] = []
    for part in parts or ():
        if not isinstance(part, Mapping):
            continue
        copied = dict(part)
        if str(copied.get("type") or "") == "hitl":
            if isinstance(copied.get("payload"), dict):
                copied["payload"] = redact_gate(copied["payload"])
            iid = interrupt_id_of(copied)
            view = by.get(iid) if iid else None
            if view is not None:
                copied["view"] = dict(view)
        out.append(copied)
    return out


def stamp_parts_for_read(
    parts: Sequence[Mapping[str, Any]] | None,
    live_rows: Sequence[Any] | None,
    *,
    authoritative: bool,
) -> list[dict[str, Any]] | None:
    """Read-side stamp used by ``GET /messages``. None in, None out."""
    if parts is None:
        return None
    views = resolve_gate_views(parts, live_rows, authoritative=authoritative)
    return apply_views_to_parts(parts, views)


def view_for_interrupt(
    thread_id: str,
    interrupt_id: str,
    *,
    tool: str = "",
    state_hint: str = "",
) -> GateView | None:
    """Display view for one interrupt after a claim/409. Never raises.

    After approve CAS the live row is claimed/resuming, so the view is
    inflight (not pending). If the snapshot misses, return a non-interactive
    inflight view so the client does not jump the card back under the answer.
    """
    iid = str(interrupt_id or "").strip()
    if not iid:
        return None
    try:
        rows, auth = live_snapshot(thread_id)
        part = {
            "type": "hitl",
            "interrupt_id": iid,
            "tool": tool,
            "state": state_hint or "pending",
        }
        views = resolve_gate_views([part], rows, authoritative=bool(auth) or bool(rows))
        if views:
            return views[0]
    except Exception:
        logger.debug("[gate_view] view_for_interrupt failed", exc_info=True)
    hint = str(state_hint or "inflight").strip().lower() or "inflight"
    if hint == "pending":
        hint = "inflight"
    interactive = hint == "pending"
    return {
        "gate_id": iid,
        "interrupt_id": iid,
        "tool": str(tool or ""),
        "kind": "security",
        "state": hint,
        "interactive": interactive,
        "slot": "pending" if interactive else "settled",
    }


_DECISION_FRAME_STATES = frozenset({
    "approved",
    "denied",
    "timeout",
    "error",
    "settled",
    "done",
})

_HITL_FRAME_TYPES = frozenset({
    "hitl",
    "approval_required",
    "approval_needed",
    "paused_for_approval",
})


def is_hitl_frame_type(frame_type: str) -> bool:
    return str(frame_type or "") in _HITL_FRAME_TYPES


def _hitl_parts_for_thread(thread_id: str) -> list[dict[str, Any]]:
    """HITL parts on the open assistant row. Never raises."""
    if not thread_id:
        return []
    try:
        from kazma_ui.session_manager import get_session_manager

        sess = get_session_manager().get_by_thread_id(thread_id)
        if sess is None:
            return []
        messages = getattr(sess, "messages", None) or []
        for m in reversed(list(messages)):
            if not isinstance(m, dict):
                continue
            if str(m.get("role") or "").lower() != "assistant":
                continue
            parts = m.get("parts") if isinstance(m.get("parts"), list) else []
            return [dict(p) for p in hitl_parts_of(parts)]
    except Exception:
        logger.debug("[gate_view] open-turn HITL parts skipped", exc_info=True)
    return []


def attach_view_to_hitl_frame(frame: dict[str, Any], thread_id: str) -> dict[str, Any]:
    """Stamp ``view`` + ``gate_views`` on a journaled HITL frame. Never raises.

    A covering *pending* row must not win when the frame itself is a
    decision (emit-before-CAS). Resolve that part from the frame state so
    live and refresh agree without a second JS table.
    """
    try:
        from kazma_core.safety.hitl_gates import display_gates
        from kazma_ui.hitl_gate_bridge import registry_on

        if not thread_id or not registry_on():
            return frame
        data = frame.get("data") if isinstance(frame.get("data"), dict) else None
        src = data if data is not None else frame
        iid = str(src.get("interrupt_id") or src.get("gate_id") or "")
        part_state = str(src.get("state") or src.get("hitl_state") or "pending")
        part = {
            "type": "hitl",
            "state": part_state,
            "interrupt_id": iid,
            "tool": str(src.get("tool") or ""),
            "payload": src,
        }
        rows = [worker_outcome(r) for r in display_gates(thread_id) or []]
        rows_for_this = rows
        if str(part_state).lower() in _DECISION_FRAME_STATES and iid:
            rows_for_this = [
                r for r in rows
                if not (
                    _row_state(r) == "pending"
                    and (_row_id(r) == iid or _row_alias(r) == iid)
                )
            ]
        views = resolve_gate_views([part], rows_for_this, authoritative=True)
        if not views:
            return frame
        view = dict(views[0])
        all_parts = _hitl_parts_for_thread(thread_id)
        if iid and part_state in _DECISION_FRAME_STATES:
            # The transcript write is best-effort. Both views must describe this decision.
            all_parts = [part if interrupt_id_of(p) == iid else p for p in all_parts]
        if iid and not any(interrupt_id_of(p) == iid for p in all_parts):
            all_parts = list(all_parts) + [part]
        elif not all_parts:
            all_parts = [part]
        all_views = [
            dict(v) for v in resolve_gate_views(
                all_parts, rows_for_this, authoritative=True
            )
        ]
        out = dict(frame)
        out["view"] = view
        if data is not None:
            payload = dict(data)
            payload["view"] = view
            payload["gate_views"] = all_views
            out["data"] = payload
        else:
            out["gate_views"] = all_views
        return out
    except Exception:
        logger.debug("[gate_view] hitl frame stamp skipped", exc_info=True)
        return frame


def attach_gate_views_to_done_frame(
    frame: dict[str, Any], thread_id: str
) -> dict[str, Any]:
    """Stamp ``gate_views`` on done/turn_complete. Never raises."""
    try:
        from kazma_ui.hitl_gate_bridge import registry_on

        if not thread_id or not registry_on():
            return frame
        rows, auth = live_snapshot(thread_id)
        parts = _hitl_parts_for_thread(thread_id)
        views = [
            dict(v) for v in resolve_gate_views(
                parts, rows, authoritative=bool(auth)
            )
        ]
        out = dict(frame)
        data = dict(out.get("data") or {}) if isinstance(out.get("data"), dict) else {}
        data["gate_views"] = views
        out["data"] = data
        return out
    except Exception:
        logger.debug("[gate_view] done gate_views stamp skipped", exc_info=True)
        return frame
        return frame


def live_snapshot(thread_id: str) -> tuple[list[Any], bool]:
    """``(rows, authoritative)``. Failures are ``([], False)`` — omit chrome."""
    if not thread_id:
        return [], False
    try:
        from kazma_ui.hitl_gate_bridge import registry_on
        from kazma_core.safety.hitl_gates import display_gates

        if not registry_on():
            return [], False
        return [worker_outcome(r) for r in display_gates(thread_id)], True
    except Exception:
        logger.debug("[gate_view] live snapshot failed", exc_info=True)
        return [], False


async def live_snapshot_async(thread_id: str) -> tuple[list[Any], bool]:
    if not thread_id:
        return [], False
    try:
        from kazma_ui.hitl_gate_bridge import registry_on
        from kazma_core.safety.hitl_gates import display_gates_async

        if not registry_on():
            return [], False
        rows = await display_gates_async(thread_id)
        return await asyncio.to_thread(lambda: [worker_outcome(r) for r in rows]), True
    except Exception:
        logger.debug("[gate_view] live snapshot failed", exc_info=True)
        return [], False
