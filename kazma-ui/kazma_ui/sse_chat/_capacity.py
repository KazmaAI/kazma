"""SSE slash fast-path: /long /mission /unrestricted /plan /yolo.

Extracted from ``sse_chat/__init__.py`` so the stream handler stays a
router, not a command catalog. Live YOLO replies go only to the caller.
Other confirmations journal a ``capacity`` frame and persist an instant
turn. ``/plan go`` rewrites the user text and falls through to the graph.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from typing import Any

from fastapi.responses import StreamingResponse

from kazma_ui import active_turns
from kazma_ui.sse_chat._persistence import _persist_instant_turn
from kazma_ui.sse_chat._streaming import _journal_fast_path
from kazma_ui.sse_utils import sse_frame as _sse_frame

__all__ = ["intercept_capacity_fast_path", "is_yolo_command"]

logger = logging.getLogger(__name__)
_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
}


def _stream(gen: AsyncGenerator[str, None]) -> StreamingResponse:
    return StreamingResponse(
        gen,
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


def yolo_turn_open(thread_id: str) -> bool:
    from kazma_core.db.pg_helpers import store_errors

    from kazma_ui.gate_view import status_rows

    try:
        return active_turns.is_turn_running(thread_id) or bool(status_rows(thread_id)[0])
    except (*store_errors(), IndexError) as exc:  # The error's own words can hold a card's text.
        logger.warning("[Chat] approvals unreadable (%s); the YOLO reply stays live", type(exc).__name__)
        return True


def is_yolo_command(raw_msg: str) -> bool:
    return raw_msg.lower() in ("/yolo", "/yolo on", "/yolo off", "/yolo status")


def intercept_capacity_fast_path(
    *,
    session: Any,
    thread_id: str,
    session_id: str,
    raw_msg: str,
    live_yolo: bool = False,
) -> tuple[StreamingResponse | None, str | None]:
    """Handle capacity/plan/yolo slashes without the graph.

    Returns ``(response, rewrite)``. A non-None *response* should be
    returned immediately. A non-None *rewrite* replaces the user text
    and continues into the graph (``/plan go``).
    """
    actor = f"web:{session_id[:12]}"

    from kazma_core.agent.capacity_commands import (
        apply_capacity_command,
        is_capacity_command,
    )

    if is_capacity_command(raw_msg, require_slash=True):
        _cap = apply_capacity_command(thread_id, raw_msg, actor=actor)
        if _cap.rewrite_user_text:
            # `/long mission` + a pasted task: budget is armed; the body
            # falls through to the graph (battery paste used to die here).
            return None, _cap.rewrite_user_text
        _persist_instant_turn(
            session, thread_id, raw_msg, _cap.reply, kind="capacity"
        )

        async def _long_generator() -> AsyncGenerator[str, None]:
            yield await _journal_fast_path(thread_id, "capacity", {
                "long_active": _cap.long_active,
                "yolo_active": _cap.yolo_active,
                "action": _cap.action,
                "reply": _cap.reply,
            })
            yield await _journal_fast_path(thread_id, "done", {
                "tokens": 0,
                "cost": 0.0,
                "duration_ms": 0,
                "content": _cap.reply,
                # Capacity ack: excludes this done frame from cursor replay
                # (it now carries the full reply — replaying it into a
                # reconnecting client double-paints, same class as the
                # 2026-08-16 duplicated-MISSION-ON) and from the terminal
                # Web Push choke in delivery.py (a push per /long ack is
                # noise, not an assistant reply).
                "capacity": True,
            })

        return _stream(_long_generator()), None

    from kazma_core.agent.plan_mode import apply_plan_command, is_plan_command

    if is_plan_command(raw_msg, require_slash=True):
        _pl = apply_plan_command(thread_id, raw_msg, actor=actor)
        if _pl.rewrite_user_text:
            return None, _pl.rewrite_user_text
        if _pl.handled:
            _persist_instant_turn(
                session, thread_id, raw_msg, _pl.reply, kind="capacity"
            )

            async def _plan_generator() -> AsyncGenerator[str, None]:
                yield await _journal_fast_path(thread_id, "capacity", {
                    "plan_active": _pl.plan_active,
                    "action": _pl.action,
                    "reply": _pl.reply,
                })
                yield await _journal_fast_path(thread_id, "done", {
                    "tokens": 0,
                    "cost": 0.0,
                    "duration_ms": 0,
                    "content": _pl.reply,
                    # Capacity ack — see the /long generator note above.
                    "capacity": True,
                })

            return _stream(_plan_generator()), None

    if is_yolo_command(raw_msg):
        # Switch first: reading the approvals can wait for a locked store.
        workers: list[dict[str, str]] = []
        confirmation = _yolo_confirmation(thread_id, session_id, raw_msg, workers)
        running = bool(workers) or yolo_turn_open(thread_id)  # Another tab may not know of the turn yet.
        private = live_yolo or running
        if not running:
            _persist_instant_turn(session, thread_id, raw_msg, confirmation, kind="capacity")

        async def _yolo_generator() -> AsyncGenerator[str, None]:
            if private:
                # Every attached page refreshes without painting an answer.
                await _journal_fast_path(thread_id, "capacity", {"action": "yolo"})
            ack = {"action": "yolo", "reply": confirmation}
            done = {
                "tokens": 0,
                "cost": 0.0,
                "duration_ms": 0,
                "content": confirmation,
                # Capacity ack — see the /long generator note above.
                "capacity": True,
            }
            if workers:
                done["yolo_workers"] = workers
            for event, payload in (("capacity", ack), ("done", done)):
                if private:
                    yield _sse_frame(event, payload)
                else:
                    yield await _journal_fast_path(thread_id, event, payload)

        return _stream(_yolo_generator()), None

    return None, None


def _yolo_confirmation(thread_id: str, session_id: str, raw_msg: str,
                       answered: list[dict[str, str]] | None = None) -> str:
    from kazma_core.safety.yolo import (
        YoloDisabledError,
        disable_yolo,
        enable_yolo,
        yolo_allowed,
        yolo_status,
    )

    cmd = raw_msg.lower().strip()
    actor = f"web:{session_id[:12]}"
    if cmd == "/yolo status":
        st = yolo_status(thread_id)
        grant_note = ""
        try:
            from kazma_core.safety.hitl_grants import list_grants

            grants = list_grants(thread_id)
            if grants:
                names = ", ".join(g["tool"] for g in grants)
                grant_note = f"\nPer-tool grants active: `{names}`"
        except Exception:
            pass
        if st.get("active"):
            rem = st.get("remaining_seconds")
            ttl_note = (
                f"Expires in ~{rem // 60}m." if rem is not None
                else "No auto-expiry."
            )
            return (
                f"🚀 YOLO is **ON** for this session. {ttl_note}\n"
                f"Disable: `/yolo off`{grant_note}"
            )
        prod_note = ""
        if not yolo_allowed():
            prod_note = (
                "\nProduction mode blocks YOLO "
                "(set `KAZMA_ALLOW_YOLO=1` to opt in)."
            )
        return (
            "🛡️ YOLO is **OFF**. HITL approvals are required for danger tools."
            f"{grant_note}{prod_note}\n"
            "Tip: on an approval card use **Allow tool (session)** to stop "
            "repeat prompts for one tool without full YOLO."
        )
    if cmd == "/yolo off":
        disable_yolo(thread_id, actor=actor)
        return "🛡️ YOLO deactivated. Safety gates and tool grants are cleared."
    from kazma_ui.i18n import current_language, t, t_plural

    lang = current_language()
    try:
        st = enable_yolo(thread_id, actor=actor)
        from kazma_ui.routes_direct.misc import answer_yolo_workers, yolo_note

        if not st.get("active"):
            return t("chat.yolo_sign_in", lang)
        workers = answer_yolo_workers(thread_id)
        if answered is not None:
            answered.extend(workers)
        window = st.get("ttl_seconds") if st.get("remaining_seconds") is not None else None
        from kazma_core.agent.capacity_commands import _yolo_window_words

        if window is None:
            length = t("chat.yolo_no_end", lang)
        elif int(window) % 60:
            length = t("chat.yolo_time", lang, length=t_plural("task.turn_seconds", int(window), lang))
        else:
            length = t("chat.yolo_time", lang, length=_yolo_window_words(int(window))[lang == "ar"])
        return f"{t('chat.yolo_on_reply', lang, time=length)} {yolo_note(workers)}".rstrip()
    except YoloDisabledError as yde:
        if yde.reason_code == "disabled":
            return t("chat.yolo_disabled", lang)
        if yde.reason_code == "production":
            return t("chat.yolo_production", lang)
        if yde.reason_code == "approvers_decide":
            return t("chat.yolo_approvers", lang)
        return t("chat.yolo_unavailable", lang)
