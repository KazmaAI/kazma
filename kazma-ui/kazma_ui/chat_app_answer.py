"""A chat app's approval card, answered on the web by the install's owner alone, signed in to this session themselves
(with the second factor, once they have one). Before Spaces the card is one of their own chat; with Spaces enforced
the card's own rule says whose it is (``hitl_answerers.refusal_for_card``). Everyone else is told where to answer."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse
from kazma_core.spaces.chat_links import PLATFORM_LABELS, owners_own_chat

logger = logging.getLogger(__name__)


def app_of(state: Any) -> str:
    """The chat app the paused turn *state* came from, by its own routing, or ""."""
    app = str(((getattr(state, "values", None) or {}).get("_gateway") or {}).get("platform") or "")
    return app if app in PLATFORM_LABELS else ""


def refusal(request: Request, thread_id: str, app: str) -> JSONResponse | None:
    """Why this caller answers no card of *thread_id*, a chat of *app*, here, or None. What cannot be read is a
    refusal. Blocking."""
    from kazma_core.db.pg_helpers import store_errors
    from kazma_core.sessions.directory import ThreadOwnerUnavailable
    from kazma_core.spaces.identity import IdentityUnavailable
    from kazma_core.spaces.scope import OWNER_ACCOUNT_ID, spaces_enforced
    from kazma_ui import auth, sign_in_api, space_binding
    from kazma_ui.i18n import current_language, t

    principal = auth.get_request_principal(request) or {}
    try:
        if (principal.get("actor") == "login" and auth.admin_decision(request) == "ok"
                and sign_in_api._not_the_owner(request) is None
                and space_binding.account_of(principal) == OWNER_ACCOUNT_ID
                and (spaces_enforced() or owners_own_chat(app, thread_id))):
            return None
    except (*store_errors(), ThreadOwnerUnavailable, IdentityUnavailable):
        logger.warning("[HITL] whose %s card this is could not be read", app, exc_info=True)
    logger.warning("[HITL] a web answer to a %s card refused (thread=%s)", app, thread_id[:12])
    return JSONResponse({
        "ok": False, "status": "refused", "reason": "answer_in_chat_app", "running": False, "hitl_state": "pending",
        "error": t("chat.answer_in_chat_app", current_language(), app=PLATFORM_LABELS.get(app, app)),
    }, status_code=403)


def name_chats(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The pending *items*, a chat app's with its chat's name. Blocking."""
    from kazma_ui.session_manager import get_session_manager

    chat = get_session_manager().get_by_thread_id
    return [{**item, "chat_title": getattr(chat(item["thread_id"]), "title", "")} if item.get("chat_app") else item
            for item in items]
