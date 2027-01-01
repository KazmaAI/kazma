"""Abort a chat turn: cancel it and mark it abandoned.

The web chat's ``POST /api/chat/abort`` and the run supervisor's Cancel on a
chat turn (``kazma_core.runs``) do the same thing through
:func:`abort_turn`: drop pending steers, cancel the running task, write the
abandonment marker into the checkpoint under the thread's mutation lock
(TT-04), rewind memory past the aborted request (M09), close the turn
(``close_aborted_turn``) and release its approval cards.

A chat that goes away and keeps its state (archived, ``chat_runs_end``)
has its cut turn ended the same way through :func:`mark_turn_abandoned`: the
marker and the memory rewind, so its next turn does not answer the request
that was cut and memory does not keep it as asked (M09).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from kazma_ui.active_turns import cancel_turn

__all__ = ["abort_turn", "aborted_turn", "mark_turn_abandoned", "question_at_cancel"]

from kazma_core.spaces.scope import space_of_state

logger = logging.getLogger(__name__)


def _config(thread_id: str) -> dict[str, Any]:
    return {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}


def _question(values: dict[str, Any]) -> tuple[int, str, str] | None:
    """The last turn's number, id and question, counted as memory counts them.
    None when there is none, when it was aborted or stopped already, or when
    it isn't clear."""
    from kazma_core.agent.plan_fence import is_graph_nudge
    from kazma_core.agent.steer import is_abort_marker, opens_turn, row_role_and_text
    from kazma_core.agent.turn_identity import uid_of
    from kazma_core.memory.consolidator import user_turn_index

    messages = values.get("messages") or []
    for i in reversed(range(len(messages))):
        row = messages[i]
        if is_abort_marker(row):
            return None
        text = row_role_and_text(row)[1]
        if not opens_turn(row) or is_graph_nudge(text):
            continue
        uid = uid_of(row)
        # A command has no id. A turn's rows and its state carry one id.
        if (not uid and (not text or text.startswith("/"))) or (values.get("turn_uid") or uid) != uid:
            return None
        if any(uid_of(m) and uid_of(m) != uid for m in messages[i + 1:]):
            return None
        return user_turn_index(messages[:i + 1]), uid, text
    return None


async def question_at_cancel(thread_id: str, graph_inst: Any) -> tuple[int, str, str] | None:
    """The question of the turn that was just cancelled, read while its work
    is stopped, never before it: a store that is away takes 30 s to say so.
    None when it can't be read (no graph yet: AttributeError)."""
    from kazma_core.db.pg_helpers import store_errors
    from langgraph.errors import EmptyChannelError, InvalidUpdateError

    try:
        async with asyncio.timeout(5):
            snap = await graph_inst.aget_state(_config(thread_id))
        return _question((snap.values if snap else None) or {})
    except (*store_errors(), LookupError, AttributeError, EmptyChannelError, InvalidUpdateError):
        logger.debug("[turn] the aborted question of thread=%s was not read", thread_id[:12], exc_info=True)
        return None


def aborted_turn(thread_id: str, snap: Any, asked: tuple[int, str, str] | None) -> int:
    """The number of the turn that an abort cut, for :func:`rewind_memory`; 0
    when no turn was open or it isn't clear which: memory then keeps all.
    Read under the thread's lock, before the marker is written."""
    from kazma_ui.active_turns import is_turn_running

    if not getattr(snap, "next", None):
        return 0  # the last turn had ended
    found = _question(snap.values or {})
    if found is None or found != asked or is_turn_running(thread_id):
        logger.warning("[turn] unclear which turn of thread=%s was aborted; its memory is kept", thread_id[:12])
        return 0
    return found[0]


async def _write_abandoned(
    graph_inst: Any, thread_id: str, *, stop: bool = False, asked: tuple[int, str, str] | None = None,
) -> str:
    """The checkpoint's turn marked abandoned under the thread's mutation
    lock (TT-04, as every rewriter): its request answered "cancelled"
    (``abort_messages``), no auto-continue, and memory rewound past the
    aborted request (M09). Return any memory notice for the caller."""
    from kazma_core.agent.steer import abort_messages
    from kazma_core.memory.forget import rewind_memory

    from kazma_ui.thread_locks import thread_mutation
    from kazma_ui.thread_rewind import memory_rewind_notice

    config = _config(thread_id)
    async with thread_mutation(thread_id):
        snap = await graph_inst.aget_state(config)
        values = (snap.values if snap and snap.values else {})
        if stop:
            # Stop retains the plan and partial answer. Never mark a completed
            # chat or a replacement turn that started while cancellation unwound.
            from kazma_ui.active_turns import is_turn_running

            if is_turn_running(thread_id) or not getattr(snap, "next", None):
                return ""
        turn = 0 if stop else aborted_turn(thread_id, snap, asked)
        msgs = list(values.get("messages") or [])
        before = list(msgs)
        msgs = abort_messages(msgs)
        await graph_inst.aupdate_state(config, {
            "messages": msgs,
            "task_status": "abandoned",
            "auto_continue": False,
            "tool_calls_pending": [],
        })
        # A turn aborted before its answer leaves memory too (M09).
        if turn:
            memory = await rewind_memory(thread_id, before, msgs, tenant_id=space_of_state(values),
                                         from_turn=turn, aborted=True)
            return memory_rewind_notice(memory)
        return ""


async def mark_turn_abandoned(thread_id: str, graph_inst: Any, *, stop: bool = False) -> bool:
    """End a cut turn in its checkpoint as :func:`abort_turn` does (the
    marker and the memory rewind), and nothing else: no cancel, no close.
    True when it was written; a failure is said at WARNING."""
    if not thread_id or graph_inst is None:
        return False
    from kazma_core.db.pg_helpers import store_errors
    from langgraph.errors import InvalidUpdateError

    try:
        asked = None if stop else await question_at_cancel(thread_id, graph_inst)
        await _write_abandoned(graph_inst, thread_id, stop=stop, asked=asked)
        return True
    except (*store_errors(), LookupError, InvalidUpdateError):  # the checkpointer's own; the caller goes on
        logger.warning("[turn] the abandonment marker of thread=%s was NOT written", thread_id[:12],
                       exc_info=True)
        return False


async def abort_turn(thread_id: str, graph_inst: Any, *, session_id: str = "") -> dict[str, Any]:
    """Return ok and cancelled, plus any marker warning or memory notice."""
    from kazma_core.agent.steer import clear_all_steers

    # Drop any pending steers first so a stray drain/resume can't fire.
    clear_all_steers(thread_id)
    from kazma_ui.reply_sink import current_reply_turn

    turn_id = current_reply_turn(thread_id)  # before its run ends and closes it
    # Cancel the running pump (no-op if no turn is running).
    cancelled = cancel_turn(thread_id) is not None
    answer: dict[str, Any] = {"ok": True, "cancelled": cancelled}
    written = False

    try:
        # Stop the long task before the rewind. The rewind scrubs the ledger
        # (memory forget, a turn taken back), and Stop only cancels children
        # of a row that is still active. The chat apps' /stop does the same.
        from kazma_core.agent.task_stop import stop_task_and_children

        asked, _ = await asyncio.gather(
            question_at_cancel(thread_id, graph_inst),
            stop_task_and_children(thread_id, reason="cancelled", settle_gates=False))
        # The marker and the memory rewind, under the thread's lock.
        if notice := await _write_abandoned(graph_inst, thread_id, asked=asked):
            answer["memory_notice"] = notice
        written = True
        from kazma_ui.turn_runtime import close_aborted_turn

        await close_aborted_turn(thread_id, turn_id)  # never raises
        from kazma_core.agent.task_ledger import scrub_ledger_for_forget
        from kazma_core.agent.task_runtime_config import task_runtime_enabled

        # A quiet chat's plan too, or "continue" goes on with it.
        await asyncio.to_thread(
            scrub_ledger_for_forget,
            thread_ids=[thread_id],
            reason="aborted",
            runtime_only=not await asyncio.to_thread(task_runtime_enabled),
        )
        try:
            from kazma_ui.hitl_gate_bridge import abort_thread_hitl

            await abort_thread_hitl(thread_id, session_id=session_id)
        except Exception:
            logger.debug("[SSE] abort HITL release skipped", exc_info=True)
        logger.info(
            "[SSE] Abort thread=%s cancelled=%s marker_written=True",
            thread_id[:12], cancelled,
        )
    except Exception as exc:  # noqa: BLE001 — never fail the HTTP call
        from kazma_ui.i18n import current_language, t

        logger.warning("[SSE] Abort of thread=%s failed (marker written: %s): %s", thread_id[:12], written, exc)
        if not written:
            answer.update(ok=cancelled, warning=t("chat.abort_marker_failed", current_language()))
    return answer
