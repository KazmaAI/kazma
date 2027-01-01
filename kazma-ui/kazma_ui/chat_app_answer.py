"""A chat app's approval card on the web: the install's owner answers it, signed in to this session themselves.
Before Spaces it is a card of their own chat, or a worker's for anyone's chat; then the card's own rule says whose
(``hitl_answerers``), and the person it names to approve for someone else answers it here too. Switching asking off in
such a chat is the owner's alone."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse
from kazma_core.spaces.chat_links import PLATFORM_LABELS, owners_own_chat

logger = logging.getLogger(__name__)


def app_of(thread_id: str, state: Any = None) -> str:
    """The chat app the turn *state* came from, by its own routing; with none, the one whose person owns *thread_id*;
    "" for the web's. A turn typed on the web is the web's in a chat app's chat too: its card is asked and answered
    there. Raises when the owner cannot be read. Blocking."""
    from kazma_core.sessions.directory import thread_owner

    routing = (getattr(state, "values", None) or {}).get("_gateway") or {}
    app = str(routing.get("platform") or "").strip().lower()
    if not app:
        owner = thread_owner(thread_id, strict=True)
        app = (owner if ":" in owner else thread_id.removeprefix("gw-").replace("-", ":")).partition(":")[0].lower()
    return app if app in PLATFORM_LABELS else ""


def _may_answer(request: Request, thread_id: str, app: str, card: tuple[str, dict[str, Any]] | None,
                worker: bool) -> bool:
    """Whether the caller is surely the owner, of their own chat (a *worker*'s card: of any), or whom *card*'s rule
    names to approve. Blocking."""
    from kazma_core.spaces.approvals import answer_refusal
    from kazma_core.spaces.scope import OWNER_ACCOUNT_ID, spaces_enforced
    from kazma_ui import auth, sign_in_api, space_binding
    from kazma_ui.hitl_answerers import whose_card

    principal = auth.get_request_principal(request) or {}
    if principal.get("actor") != "login" or sign_in_api._not_the_owner(request) is not None:
        return False
    account = space_binding.account_of(principal)
    if account == OWNER_ACCOUNT_ID:
        return auth.admin_decision(request) == "ok" and (
            worker or spaces_enforced() or owners_own_chat(app, thread_id))
    if not (account and card and spaces_enforced()):
        return False
    whose = whose_card(thread_id, *card)
    return account != whose.asker and answer_refusal(
        whose.space_id, whose.asker, whose.tools, caller=account, own=whose.own) is None


def refusal(request: Request, thread_id: str, app: str,
            card: tuple[str, dict[str, Any]] | None = None, *, worker: bool = False) -> JSONResponse | None:
    """Why this caller answers no card of *thread_id*, a chat of *app*, here, or None. *card*: the live one's id and
    payload. *worker*: it is a worker's. What cannot be read is a refusal. Blocking."""
    from kazma_core.db.pg_helpers import store_errors
    from kazma_core.sessions.directory import ThreadOwnerUnavailable
    from kazma_core.spaces.identity import IdentityUnavailable
    from kazma_ui.i18n import current_language, t

    try:
        if _may_answer(request, thread_id, app, card, worker):
            return None
    except (*store_errors(), ThreadOwnerUnavailable, IdentityUnavailable):
        logger.warning("[HITL] whose %s card this is could not be read", app, exc_info=True)
    logger.warning("[HITL] a web answer to a %s card refused (thread=%s)", app, thread_id[:12])
    said = "chat.answer_worker_card" if worker else "chat.answer_in_chat_app"  # no app shows each worker's card
    return JSONResponse({
        "ok": False, "status": "refused", "reason": "answer_in_chat_app", "running": False, "hitl_state": "pending",
        "error": t(said, current_language(), app=PLATFORM_LABELS.get(app, app)),
    }, status_code=403)


async def _app_now(thread_id: str, graph: Any) -> str:
    state = await graph.aget_state({"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}) if graph else None
    return await asyncio.to_thread(lambda: app_of(thread_id, state) or app_of(thread_id))


async def refused_mid_turn(request: Request, thread_id: str, graph: Any, card: dict[str, Any]) -> JSONResponse | None:
    """:func:`refusal` for *card*, a question a running turn asks without a pause. Raises when its chat cannot be read."""
    app = await _app_now(thread_id, graph)
    return await asyncio.to_thread(refusal, request, thread_id, app, ("", card)) if app else None


def worker_refused(request: Request, gate_id: str) -> JSONResponse | None:
    """:func:`refusal` for a worker's card *gate_id* that a chat app's chat asked. None for one that belongs to no chat
    app or is sent to none (Spaces: a member's stays in its space, for who asked), and for another space's, which its
    road does not find. What cannot be read is a refusal. Blocking."""
    from kazma_core.db.pg_helpers import store_errors
    from kazma_core.safety.hitl_gates import gate_for, gate_registry_enabled
    from kazma_core.spaces.identity import IdentityUnavailable
    from kazma_core.swarm import shared_approvals
    from kazma_core.swarm.single_operator import for_the_owner
    from kazma_ui.i18n import current_language, t
    from kazma_ui.swarm_panel.routes_approvals import _not_this_spaces

    try:
        asked = shared_approvals.get(gate_id) or {}
        gate = gate_for(gate_id) if gate_registry_enabled() else None
        if not asked and gate is not None:  # no chat app shows it, so nothing but its gate record was opened
            asked = {**gate.payload(), "space": gate.tenant_id, "asker": gate.asker, "tool": gate.tool}
        thread_id = str(asked.get("thread") or getattr(gate, "thread_id", ""))
        app = app_of(thread_id)
        if (not app or _not_this_spaces(asked)
                or not for_the_owner(str(asked.get("space") or ""), str(asked.get("asker") or "") or None)):
            return None
    except (*store_errors(), IdentityUnavailable):
        logger.warning("[HITL] whose chat asked for %s could not be read", gate_id, exc_info=True)
        return JSONResponse({"ok": False, "status": "refused", "reason": "unavailable",
                             "error": t("chat.card_read_retry", current_language())}, status_code=503)
    return refusal(request, thread_id, app, (gate_id, {"asker": asked.get("asker"), "tool": asked.get("tool")}),
                   worker=True)


async def switching_refused(request: Request, thread_id: str, graph: Any, text: str | None = None) -> str:
    """Why this caller may not switch asking off in *thread_id*, or "": it is a chat app's chat, whoever wrote in it
    last, or a scheduled task's own thread. *text*: what they typed, None for a card's button; one that switches
    nothing off is not refused."""
    from kazma_core.agent.capacity_commands import capacity_command_enables_yolo
    from kazma_core.db.pg_helpers import store_errors
    from kazma_ui.i18n import current_language, t

    if text is not None and text.lower() not in ("/yolo", "/yolo on") and not capacity_command_enables_yolo(text):
        return ""
    if text is not None and thread_id.startswith("cron-"):  # cron.scheduler: each run of the task would stop asking, in no chat
        return t("chat.command_scheduled_task", current_language())
    try:
        app = await _app_now(thread_id, graph)
    except store_errors():
        logger.warning("[HITL] whose chat thread=%s is could not be read", thread_id[:12], exc_info=True)
        return t("chat.command_chat_unread", current_language())
    if not app or await asyncio.to_thread(refusal, request, thread_id, app) is None:
        return ""
    return t("chat.command_in_chat_app", current_language(), app=PLATFORM_LABELS[app])


def left_approved(gate_id: str, *, failed: bool = False) -> Callable[[str], str] | None:
    """What became of the approved call of *gate_id*, in a language, when its run *failed* or Kazma stopped (the caller
    asked that nothing runs): it did not run, or a call started and that is not known. None for another card. Blocking."""
    from kazma_core.agent.effect_journal import started_since
    from kazma_core.agent.unknown_outcome import step_target
    from kazma_core.runs.text import gate_fate_word
    from kazma_ui.hitl_answerers import _row
    from kazma_ui.i18n import t

    gate = _row(gate_id)
    if gate is None or not (failed or gate.state in ("claimed", "resuming", "error")) or not str(
            gate.decision or "").lower().startswith(("approve", "tool", "yolo")):
        return None
    if not started_since(gate.thread_id, float(gate.claimed_at or 0)):
        return lambda lang: t("gateway.hitl.approved_not_run", lang)
    target = step_target(gate.tool, gate.args_json or "{}")
    return lambda lang: f"⚠️ {gate.tool}: {gate_fate_word('cut', lang, gate.tool, target)}."


def name_chats(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The pending *items*, a chat app's with its chat's name. Blocking."""
    from kazma_ui.session_manager import get_session_manager

    chat = get_session_manager().get_by_thread_id
    return [{**item, "chat_title": getattr(chat(item["thread_id"]), "title", "")} if item.get("chat_app") else item
            for item in items]
