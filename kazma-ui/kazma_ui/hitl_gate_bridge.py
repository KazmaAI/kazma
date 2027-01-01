"""Write + read bridge: web HITL sites ↔ the gate registry.

The registry (`kazma_core.safety.hitl_gates`) is the DECISION-TRUTH store
(P6). Web readers (`hitl_thread_status`, pending-approvals, ``close_turn``,
chat via ``gate_views`` + ``gates_authoritative``) treat a registry row as the
answer. Kill-switch off or a registry outage degrades to a **thin
execution fallback**: a live checkpoint interrupt is pending (live card),
never an inferred Approved stamp. ``created_missing`` / ``orphaned``
counters remain the residual drift signal.

Rendering and lifecycle writes remain best-effort. Execution entry points
claim and mark resuming with ``strict=True``: registry failures propagate,
and an unavailable or disabled registry keeps execution paused. All entry
points are async (`asyncio.to_thread` under the hood — §23).

Alias convergence (two-id rule): both this bridge and any pre-pause
registration compute the SAME deterministic alias via
:func:`hitl_gates.make_gate_id`, so a graph-side provisional row and the
post-stream row with the real LangGraph id merge into one row — one pause
can never mint two cards.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from typing import Any

logger = logging.getLogger(__name__)

__all__ = [
    "abort_thread_hitl",
    "gate_pending_from_payload",
    "gate_claimed",
    "gate_claimed_for_thread",
    "gate_is_pending",
    "json_card",
    "gate_names_interrupt",
    "gate_not_pending",
    "gate_resuming",
    "settle_thread_gates",
    "stamp_waiting_card",
    "registry_on",
    "gate_row_to_pending_item",
    "pending_items_from_registry",
    "ensure_paused_gate",
]


async def _gate_row(gate_id: str) -> Any | None:
    """The registry's row for *gate_id*, or None: off, unreadable, or unknown.

    For display and probes only. An answer must distinguish a read failure.
    """
    try:
        from kazma_core.safety.hitl_gates import (
            gate_for_async,
            gate_registry_enabled,
        )

        if not gate_registry_enabled():
            return None
        return await gate_for_async(gate_id)
    except Exception:
        logger.debug("[HITL] gate-state probe failed", exc_info=True)
        return None


def _deny_only(card: dict[str, Any]) -> bool:
    """Whether *card* can only be denied: by its note, or by its calls, for one asked by an earlier Kazma. Blocking."""
    from kazma_core.safety.card_notes import text_missing
    from kazma_core.security.approval_args import covered_notes

    return text_missing(card) or bool(covered_notes(card))


async def gate_not_pending(thread_id: str, gate_id: str, *,
                           live: tuple[str, dict[str, Any]] | None = None, approved: bool = False) -> str:
    """Report recorded decisions. A live answer also needs positive proof of identity."""
    if not gate_id:
        return ""
    if live is None:
        row = await _gate_row(gate_id)
    else:
        from kazma_core.safety.hitl_gates import gate_for_async

        try:
            if not registry_on():
                return "unavailable"
            row = await gate_for_async(gate_id)
        except (sqlite3.Error, OSError, ValueError, RuntimeError):
            return "unavailable"
    if row is None:
        if live is not None and gate_id != live[0]:
            return "missing"
        # The very pause the chat waits on, whose row was never written: the claim writes it.
        return "text_missing" if live and approved and await asyncio.to_thread(_deny_only, live[1]) else ""
    if str(getattr(row, "thread_id", "") or "") not in ("", thread_id):
        # Someone else's gate id on this thread. Refusing by state would
        # be an accident; refuse by ownership and say so.
        return "foreign"
    state = str(getattr(row, "state", "") or "")
    if state == "pending" and live is not None:
        if not _matches(row, thread_id, *live):
            return "different"
        if approved and (row.text_missing() or await asyncio.to_thread(_deny_only, live[1])):
            return "text_missing"
    return "" if state == "pending" else (state or "")


async def gate_is_pending(thread_id: str, gate_id: str) -> bool:
    """True only when the registry holds *gate_id*, on this thread, ``pending``.

    The positive question :func:`gate_not_pending` deliberately does not
    answer: "no objection" there includes a registry that is off or has
    never heard of the id. A caller that will wait on the strength of the
    answer needs the gate on the record as an open question.
    """
    if not gate_id:
        return False
    row = await _gate_row(gate_id)
    if row is None:
        return False
    if str(getattr(row, "thread_id", "") or "") not in ("", thread_id):
        return False
    return str(getattr(row, "state", "") or "") == "pending"


async def gate_names_interrupt(
    thread_id: str, gate_id: str, live_iid: str, live_payload: dict[str, Any] | None,
) -> bool:
    """A transcript card can only stand for a verified live interrupt."""
    row = await _gate_row(gate_id) if gate_id else None
    return row is not None and _matches(row, thread_id, live_iid, live_payload)


def _matches(row: Any, thread_id: str, live_iid: str, live_payload: dict[str, Any] | None) -> bool:
    from kazma_core.safety.hitl_gates import is_card_of

    return is_card_of(row, live_iid, _alias_for(thread_id, live_payload or {}))


async def show_the_waiting_card(
    thread_id: str, refused_id: str, live_iid: str, live_payload: dict[str, Any],
) -> None:
    """After an answer to a card the chat does not wait on: it is closed (its question is gone; a worker's
    waits elsewhere), and the one that waits is on record with its own calls for every page to show.
    One somebody just answered stays as it is, so nothing is settled here."""
    refused = await _gate_row(refused_id)
    if refused is not None and refused.gate_id != live_iid and refused.mechanism == "graph":
        from kazma_core.safety.hitl_gates import supersede_gate

        try:
            await asyncio.to_thread(supersede_gate, refused.gate_id, live_iid)
        except (sqlite3.Error, OSError):
            logger.warning("[GateBridge] a refused card was not closed gate=%s", refused.gate_id, exc_info=True)
    await gate_pending_from_payload(
        {**live_payload, "thread_id": thread_id, "interrupt_id": live_iid},
        session_id=str(getattr(refused, "session_id", "") or ""), settle=False)


def registry_on() -> bool:
    try:
        from kazma_core.safety.hitl_gates import gate_registry_enabled

        return gate_registry_enabled()
    except Exception:
        return False


def _alias_for(thread_id: str, payload: dict[str, Any], tool: str = "") -> str:
    """The hash id of the card *payload*: its thread, tool and whole calls."""
    from kazma_core.safety.hitl_gates import card_calls, make_gate_id

    return make_gate_id(thread_id, tool or str(payload.get("tool") or ""), card_calls(payload))


async def gate_pending_from_payload(
    payload: dict[str, Any],
    *,
    session_id: str = "",
    turn_id: str = "",
    tenant_id: str = "",
    mechanism: str = "graph",
    settle: bool = True,
) -> None:
    """Register a pending gate row from a saved HITL payload.

    Called from the post-stream interrupt scan — the primary register site
    (the pause is observed and ``interrupt_id`` is the real id when LangGraph
    provided one). Idempotent on both ids; safe to call on every scan.
    """
    if not registry_on():
        return
    try:
        from kazma_core.safety.hitl_gates import GateRow, register_gate_async

        thread_id = str(payload.get("thread_id") or "")
        tool = str(payload.get("tool") or "")
        gate_id = str(payload.get("interrupt_id") or "").strip()
        args = payload.get("args") or {}
        alias = _alias_for(thread_id, payload)
        if not gate_id:
            gate_id = alias
        row = GateRow(
            gate_id=gate_id,
            alias_id=alias if alias != gate_id else "",
            thread_id=thread_id,
            tenant_id=tenant_id,
            session_id=session_id,
            turn_id=turn_id,
            mechanism=mechanism,
            kind=str(payload.get("kind") or "security"),
            tool=tool,
            # Whose card it is: the turn's asker, which the graph names on
            # the card once Spaces is enforced (S2-05) -- never whoever this
            # registration happens to run for.
            asker=str(payload.get("asker") or ""),
            # Whole and real: register_gate keeps them as a card shows them
            # and their digest, and bounds what it keeps (a JSON text cut
            # before it is masked no longer parses, and its secrets stay).
            args_json=json.dumps(args, default=str),
            message=str(payload.get("message") or ""),
            payload_json=json.dumps(payload, default=str),
        )
        # A new pause means prior claimed/resuming gates on this thread
        # finished their tool. Settle them so live_gates (and the view
        # stamped on this frame) is only the new ask — not inflight leftovers.
        if thread_id and settle:
            await settle_thread_gates(thread_id)
        # The transition counter is recorded by the registry itself
        # (GateEvents.publish), once per real transition (FA-257).
        await register_gate_async(row)
    except Exception:
        logger.warning("[GateBridge] register failed (user action unaffected)", exc_info=True)
        _mismatch("register")


async def gate_claimed(
    thread_id: str,
    interrupt_id: str,
    decision: str,
    actor: str,
    *,
    tool: str = "",
    payload: dict[str, Any] | None = None,
    strict: bool = False,
    named_gate: str = "",
) -> str:
    """Record the human decision on the pause the caller verified.
    Its row may not be written yet (a crash between the pause and the write): it is written here.
    *named_gate* is the card the answer named: by any other id than the pause's own, its row must still be there.
    """
    if not registry_on():
        if strict:
            raise RuntimeError("Durable approval recording is disabled")
        return ""
    try:
        from kazma_core.metrics import record_hitl_gate_reconciled
        from kazma_core.safety.hitl_gates import (
            GateRow,
            TransitionConflict,
            claim_gate_async,
            gate_for_async,
            register_gate_async,
        )

        gid = str(interrupt_id or "").strip()
        if named_gate not in ("", gid) and await gate_for_async(named_gate) is None:
            raise TransitionConflict(named_gate, "pending", None)
        row = await gate_for_async(gid) if gid else None
        if row is None:
            # Reconcile-on-approve: legacy verified a real pending interrupt.
            src = dict(payload or {})
            alias = _alias_for(thread_id, src, tool)
            create = GateRow(
                gate_id=gid or alias,
                alias_id=alias if gid and gid != alias else "",
                thread_id=thread_id,
                # The card's own asker (S2-05), never the person answering.
                asker=str(src.get("asker") or ""),
                tool=tool or str(src.get("tool") or ""),
                kind=str(src.get("kind") or "security"),
                args_json=json.dumps(src.get("args") or {}, default=str),
                message=str(src.get("message") or ""),
                payload_json=json.dumps(src, default=str),
            )
            row = await register_gate_async(create)
            record_hitl_gate_reconciled("created_missing")
        try:
            if strict:
                if row.thread_id != thread_id:
                    raise ValueError("Approval belongs to a different thread")
                claimed = await claim_gate_async(row.gate_id, decision, actor, allow_reclaim=False)
            else:
                claimed = await claim_gate_async(row.gate_id, decision, actor)
            return claimed.gate_id
        except TransitionConflict as tc:
            # The endpoint verified a real pending interrupt but the
            # registry disagrees — exactly the drift the parity counter
            # exists for. The claim proceeds (the checkpoint interrupt is
            # execution truth); the mismatch is recorded, not hidden.
            logger.warning(
                "[GateBridge] claim conflict gate=%s expected=pending actual=%s "
                "(parity mismatch recorded)", row.gate_id, tc.actual,
            )
            _mismatch("claim")
            if strict:
                raise
    except Exception:
        logger.warning("[GateBridge] claim failed (user action unaffected)", exc_info=True)
        _mismatch("claim")
        if strict:
            raise
    return ""


async def gate_resuming(interrupt_id: str, *, strict: bool = False) -> None:
    """CAS claimed→resuming when the resume drive is spawned."""
    if not registry_on() or not interrupt_id:
        if strict:
            raise RuntimeError("Durable approval recording is unavailable")
        return
    try:
        from kazma_core.safety.hitl_gates import (
            TransitionConflict,
            gate_for_async,
            mark_resuming_async,
        )

        row = await gate_for_async(str(interrupt_id))
        if row is None:
            _mismatch("resuming")
            if strict:
                raise RuntimeError("Approval claim was not persisted")
            return
        try:
            await mark_resuming_async(row.gate_id)
        except TransitionConflict:
            _mismatch("resuming")
            if strict:
                raise
    except Exception:
        logger.warning("[GateBridge] mark_resuming failed", exc_info=True)
        if strict:
            raise


def stamp_waiting_card(thread_id: str, session_id: str, turn_id: str, state: str) -> bool:
    """The chat's waiting approval card stamped *state* in its transcript
    (turn *turn_id* of chat *session_id*), so a reload never shows it live
    again: a chat that goes away and stays (archived) stamps it ``settled``
    (``chat_runs_end``); an abort, :func:`_deny_waiting_cards`. Blocking (the
    chat store); False when nothing was written."""
    if not (thread_id and session_id and turn_id):
        return False
    from kazma_ui.hitl_status import persisted_hitl_for_thread
    from kazma_ui.turn_runtime import persist_reply

    part = persisted_hitl_for_thread(thread_id) or {}
    if not isinstance(part, dict) or not part:
        return False
    raw_payload = part.get("payload")
    payload = raw_payload if isinstance(raw_payload, dict) else {}
    iid = str(part.get("interrupt_id") or payload.get("interrupt_id") or "")
    return persist_reply(
        session_id,
        turn_id,
        "",
        interrupted=False,
        thread_id=thread_id,
        parts=[{
            "type": "hitl",
            "tool": str(part.get("tool") or payload.get("tool") or ""),
            "state": state,
            "interrupt_id": iid,
            "payload": payload,
        }],
    )


def _deny_waiting_cards(thread_id: str, session_id: str) -> None:
    """Stamp ``denied`` on each card of the chat's last turn that still asks,
    and close that turn. A card that was answered keeps its answer: stamping
    the last one whatever it said told a person who pressed Stop after an
    approved write that the write had been denied. Blocking (the chat store)."""
    from kazma_ui.hitl_status import last_reply_row
    from kazma_ui.reply_sink import close_reply_turn
    from kazma_ui.turn_document import hitl_parts_of
    from kazma_ui.turn_runtime import persist_reply

    row = last_reply_row(thread_id) or {}
    turn_id = str(row.get("turn_id") or "")
    if not turn_id:
        return
    asking = [p for p in hitl_parts_of(row.get("parts")) if str(p.get("state") or "pending") == "pending"]
    if not asking:
        close_reply_turn(thread_id, session_id, turn_id)
    elif not persist_reply(session_id, turn_id, "", interrupted=False, thread_id=thread_id,
                           parts=[{**p, "state": "denied"} for p in asking]):
        logger.warning("[GateBridge] the waiting card of a stopped turn was not stamped thread=%s", thread_id[:12])


async def abort_thread_hitl(thread_id: str, *, session_id: str = "") -> None:
    """Release a paused HITL turn after ``/abort`` or Stop. Never raises.

    ``/abort`` used to write ``task_status=abandoned`` and leave the live
    gate + persisted pending HITL part in place. After a restart the client
    hydrated that part into a live card, locked the composer, and rewrote
    the next prompt as ``/steer …`` — which then 200'd as ``no_active_task``
    and never started a turn (2026-09-02).

    Abort is terminal: settle every live gate (including pending), stamp
    the HITL part denied so refresh cannot revive the card, clear the
    in-memory paused flag, and drop pending commitments on the thread.
    """
    if not thread_id:
        return
    try:
        from kazma_ui.sse_chat._streaming import mark_thread_unpaused

        mark_thread_unpaused(thread_id)
    except Exception:
        logger.debug("[GateBridge] unpause on abort skipped", exc_info=True)
    if registry_on():
        try:
            from kazma_core.safety.hitl_gates import (
                TransitionConflict,
                live_gates_async,
                settle_gate_async,
            )

            for row in await live_gates_async(thread_id):
                try:
                    await settle_gate_async(row.gate_id, "aborted")
                except TransitionConflict:
                    _mismatch("abort_settle")
        except Exception:
            logger.warning("[GateBridge] abort settle failed", exc_info=True)
    if session_id:
        try:
            await asyncio.to_thread(_deny_waiting_cards, thread_id, session_id)
        except Exception:
            logger.debug("[GateBridge] abort HITL stamp skipped", exc_info=True)
    try:
        from kazma_core.safety.commitment.store import async_abort_pending_for_thread

        await async_abort_pending_for_thread(thread_id, reason="user_abort")
    except Exception:
        logger.debug("[GateBridge] abort commitments skipped", exc_info=True)


async def settle_thread_gates(thread_id: str, *, outcome: str = "") -> None:
    """Settle every claimed/resuming gate on a thread (turn reached terminal).

    Deliberately leaves ``pending`` rows alone — a second gate that paused
    the drive again is a live question, not a leftover (the silence rule).
    """
    if not registry_on() or not thread_id:
        return
    try:
        from kazma_core.safety.hitl_gates import (
            TransitionConflict,
            live_gates_async,
            settle_gate_async,
        )

        for row in await live_gates_async(thread_id):
            if row.state in ("claimed", "resuming"):
                try:
                    await settle_gate_async(row.gate_id, outcome)
                except TransitionConflict:
                    _mismatch("settle")
    except Exception:
        logger.warning("[GateBridge] settle failed", exc_info=True)


async def gate_claimed_for_thread(
    thread_id: str,
    decision: str,
    actor: str,
    *,
    tool: str = "",
    payload: dict[str, Any] | None = None,
    strict: bool = False,
) -> str:
    """Claim the OLDEST pending gate on a thread (gateway/platform path —
    platform cards are per-thread, they carry no interrupt id)."""
    if not registry_on() or not thread_id:
        if strict:
            raise RuntimeError("Durable approval recording is unavailable")
        return ""
    try:
        from kazma_core.safety.hitl_gates import live_gates_async

        target = ""
        for row in await live_gates_async(thread_id):
            if row.state == "pending":
                target = row.gate_id
                break
        if target:
            return await gate_claimed(
                thread_id, target, decision, actor, tool=tool, payload=payload, strict=strict
            )
        else:
            # Legacy verified a real pending interrupt the registry missed.
            return await gate_claimed(
                thread_id, "", decision, actor, tool=tool, payload=payload, strict=strict
            )
    except Exception:
        logger.warning("[GateBridge] thread claim failed", exc_info=True)
        if strict:
            raise
    return ""


def json_card(value: Any) -> Any:
    """Keep non-finite arguments visible on registry, checkpoint and sampling cards."""
    import math

    if isinstance(value, float) and not math.isfinite(value):
        return "NaN" if math.isnan(value) else ("Infinity" if value > 0 else "-Infinity")
    if isinstance(value, dict):
        return {key: json_card(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_card(item) for item in value]
    return value


def worker_tip(row: Any) -> str:
    from kazma_core.db.pg_helpers import store_errors
    from kazma_core.safety.yolo import yolo_allowed
    from kazma_ui.i18n import current_language, t
    from kazma_ui.routes_direct.misc import worker_may_use_yolo

    try:
        if worker_may_use_yolo(row) and yolo_allowed():
            return t("chat.worker_yolo_tip", current_language())
    except (*store_errors(), LookupError) as exc:
        logger.warning("Worker hint unavailable (%s)", type(exc).__name__)
    return ""


WORKER_CARD_MECHANISMS = ("swarm_bus", "bus_bridge")


def chat_app_card(card: dict[str, Any]) -> dict[str, Any]:
    """What the pages show of a chat app's card ({} for another): its app, and that an answer is for the one call."""
    from kazma_core.spaces.chat_links import PLATFORM_LABELS
    from kazma_ui.i18n import current_language, t

    app = PLATFORM_LABELS.get(str(card.get("asked_from") or ""))
    return {"chat_app": app, "always_ask": True, "yolo_allowed": False,
            "worker_tip": t("chat.hitl_from_chat_app", current_language(), app=app)} if app else {}


def gate_row_to_pending_item_fields(row: Any) -> dict[str, Any]:
    """Dashboard / timeout card shape from a pending registry row."""
    from kazma_core.safety.card_notes import card_fields

    payload = row.payload() if hasattr(row, "payload") else {}
    if not isinstance(payload, dict):
        payload = {}
    args = row.args() if hasattr(row, "args") else {}
    if not isinstance(args, dict) or not args:  # a long call is cut there, and whole in the card
        args = next((a for a in (payload.get("args"), payload.get("arguments")) if isinstance(a, dict) and a), {})
        if not args and getattr(row, "args_cut", False):
            worker = getattr(row, "mechanism", "") in WORKER_CARD_MECHANISMS
            notes = card_fields(payload).get("card_notes", []) if worker else []
            if not any(n.get("code") == "text_missing" for n in notes):
                notes.append({"code": "text_missing"})
            payload = {**payload, "card_notes": notes, "yolo_allowed": False}
    item = {
        "thread_id": str(getattr(row, "thread_id", "") or ""),
        "tool_name": str(getattr(row, "tool", "") or payload.get("tool") or ""),
        "arguments": args,
        "message": str(getattr(row, "message", "") or payload.get("message") or ""),
        "yolo_allowed": payload.get("yolo_allowed", True),
        # One-time approval only (X writes): the panel offers no "Allow tool".
        "always_ask": bool(payload.get("always_ask", False)),
        "gate_id": str(getattr(row, "gate_id", "") or ""),
        "alias_id": str(getattr(row, "alias_id", "") or ""),
        "interrupt_id": str(getattr(row, "gate_id", "") or ""),
        "kind": str(getattr(row, "kind", "") or "security"),
        "items": payload.get("items"),
        # Carried so the dashboard can admit a gate with no chat session
        # behind it -- `kazma mcp` queues through the registry from a separate
        # process and has only its tenant to be recognised by.
        "mechanism": str(getattr(row, "mechanism", "") or "graph"),
        "tenant_id": str(getattr(row, "tenant_id", "") or ""),
        # Whose card it is and the tools it asks about: who may answer it
        # is decided from them (Spaces S2-05, kazma_ui.hitl_answerers).
        "asker": str(getattr(row, "asker", "") or payload.get("asker") or ""),
        "tools": [t for t in payload.get("tools") or () if isinstance(t, (dict, str))],
        # The card's notes: a forget by text's forms, whose examples the
        # pending list renders live (routes_direct.misc, forget_by_text).
        "card_notes": [],
        "card_lang": "",
        **card_fields(payload),
        **chat_app_card(payload),
        # No forget fingerprint: a client could copy it and approve forms it
        # never saw. The pending list issues a receipt where it delivers them
        # (kazma_ui.forget_receipt; the high review's M1).
    }
    if isinstance(payload.get("answered_by"), list):
        item["answered_by"] = list(payload["answered_by"])
        item["answered_by_names"] = list(payload.get("answered_by_names") or [])
    if item["mechanism"] in WORKER_CARD_MECHANISMS:
        item.update(always_ask=True, yolo_allowed=False, worker_tip=payload.get("worker_tip", ""))
    return json_card(item)


def gate_row_to_pending_item(row: Any) -> dict[str, Any]:
    item = gate_row_to_pending_item_fields(row)
    if item["mechanism"] == "swarm_bus":
        item["worker_tip"] = worker_tip(row)
        return item
    # Countdown surface: an unattended card auto-denies at the watchdog
    # deadline — show it counting down instead of dropping silently.
    try:
        if str(getattr(row, "state", "") or "") == "pending":
            from kazma_core.safety.hitl import approval_deadline_from

            dl = approval_deadline_from(getattr(row, "created_at", None))
            if dl:
                item["approval_deadline"] = dl
    except Exception:
        pass
    return item


async def pending_items_from_registry() -> list[dict[str, Any]] | None:
    """Pending dashboard items from the registry.

    Returns ``None`` when the registry is off or unreadable so the caller
    can degrade to a checkpoint scan. An empty list means "nothing pending"
    and is authoritative.
    """
    if not registry_on():
        return None
    try:
        from kazma_core.safety import hitl_gates

        rows = await hitl_gates.pending_gates_async()
        # A native-id row carries the hash as alias_id. The hash-id ghost
        # of the same pause must not become a second dashboard card; another
        # person's card for the same calls has that hash too, and stays.
        named: dict[str, list[Any]] = {}
        for r in rows:
            named.setdefault(r.alias_id, []).append(r)
        collapsed = [r for r in rows if all(hitl_gates._askers_differ(r, own) for own in named.get(r.gate_id, ()))]
        # Each item's deadline reads the HITL settings (audit 2026-10-26 AUD-111).
        return await asyncio.to_thread(lambda: [gate_row_to_pending_item(r) for r in collapsed])
    except Exception:
        logger.warning("[GateBridge] pending_gates read failed", exc_info=True)
        _mismatch("pending_read")
        return None


def _live_row_covers_snapshot(rows: list[Any], snapshot: Any) -> bool:
    """True when a claimed/resuming row is the leftover of this snapshot pause."""
    try:
        from kazma_ui.hitl_status import snapshot_interrupt_id, snapshot_interrupt_payload
    except Exception:
        return False
    iid = snapshot_interrupt_id(snapshot)
    payload = snapshot_interrupt_payload(snapshot) or {}
    tool = str(payload.get("tool") or payload.get("tool_name") or "").strip().lower()
    for row in rows:
        st = str(getattr(row, "state", "") or "")
        if st not in ("claimed", "resuming"):
            continue
        gid = str(getattr(row, "gate_id", "") or "")
        alias = str(getattr(row, "alias_id", "") or "")
        if iid and iid in (gid, alias):
            return True
        rtool = str(getattr(row, "tool", "") or "").strip().lower()
        if tool and rtool and tool == rtool and not iid:
            return True
    return False


async def ensure_paused_gate(
    thread_id: str,
    snapshot: Any,
    *,
    session_id: str = "",
    turn_id: str = "",
) -> bool:
    """Paused + no covering pending row ⇒ register from the snapshot.

    Absence of a row for a paused thread is an unregistered pending gate,
    never "no question" (P6 amendment). Returns True when a pending
    question exists after this call (existing or just backfilled).

    A claimed/resuming row that matches this snapshot is a leftover of
    Approve — do not mint a ghost pending card for it.
    """
    if not thread_id or not registry_on():
        return False
    try:
        from kazma_core.metrics import record_hitl_gate_reconciled
        from kazma_core.safety.hitl_gates import live_gates_async
        from kazma_ui.hitl_status import snapshot_interrupt_payload

        rows = await live_gates_async(thread_id)
        if any(r.state == "pending" for r in rows):
            return True
        if _live_row_covers_snapshot(rows, snapshot):
            return False
        payload = snapshot_interrupt_payload(snapshot)
        if not payload:
            return False
        try:
            from kazma_ui.hitl_status import snapshot_interrupt_id

            iid = snapshot_interrupt_id(snapshot)
            if iid and not payload.get("interrupt_id"):
                payload = dict(payload)
                payload["interrupt_id"] = iid
        except Exception:
            pass
        # Leftover checkpoint interrupt of a gate already persisted as
        # approved is not a new question — do not mint a ghost pending row.
        try:
            from kazma_ui.hitl_status import (
                is_new_gate,
                persisted_hitl_for_thread,
            )

            part = await asyncio.to_thread(persisted_hitl_for_thread, thread_id)
            st = str((part or {}).get("state") or "").lower()
            if st in ("approved", "denied", "inflight", "settled") and not is_new_gate(
                part, snapshot
            ):
                return False
        except Exception:
            pass
        if not payload.get("thread_id"):
            payload = dict(payload)
            payload["thread_id"] = thread_id
        await gate_pending_from_payload(
            payload, session_id=session_id, turn_id=turn_id
        )
        record_hitl_gate_reconciled("created_missing")
        return True
    except Exception:
        logger.debug("[GateBridge] ensure_paused_gate skipped", exc_info=True)
        return False


def _mismatch(site: str) -> None:
    try:
        from kazma_core.metrics import record_hitl_gate_parity_mismatch

        record_hitl_gate_parity_mismatch(site)
    except Exception:
        pass
