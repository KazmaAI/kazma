"""Revision-bound X review controls, including Telegram's 64-byte callback."""
from __future__ import annotations

import base64
import logging
import re
import time
from urllib.parse import quote
from contextvars import ContextVar
from typing import Any

logger = logging.getLogger(__name__)

# Set only while delivering the verified notification, never parsed out of post text.
current_review: ContextVar[tuple[str, str] | tuple[str, str, str] | None] = ContextVar("current_review", default=None)
_ACTIONS = {"a": "approve", "d": "deny", "r": "retry", "c": "clear"}


def actions(rec: Any) -> dict[str, bool]:
    """Off-loop snapshot only. Publishing rechecks the revision and live holds."""
    from kazma_core.x_api.approval import binding_hold, evidence_binding_hold
    from kazma_core.x_api.reply import _republishable

    case = rec.decision.get("escalation")
    awaiting = rec.status == "awaiting_approval"
    candidate = not case and bool(rec.draft_text.strip()) and (awaiting or _republishable(rec))
    ready = candidate and not binding_hold(rec.decision.get("approval_basis")) and not evidence_binding_hold(
        rec.decision, automatic=False)
    return {"approve": bool(ready), "deny": awaiting and not case and bool(rec.draft_text.strip()),
            "retry": not case and (rec.status in ("skipped", "failed", "awaiting_approval", "retry_pending") or
                                   (rec.status == "drafting" and rec.updated_at <= time.time() - 600))}


def inbox(rec: Any) -> str:
    from kazma_core.x_api.governance import REVIEW_ACTIONS

    return REVIEW_ACTIONS["inbox"] + " /x?tab=conversations&summon=" + quote(rec.summon_id, safe="")


def presentation(rec: Any) -> tuple[str, tuple[str, ...] | None]:
    """Every transport sees the complete draft or an exact Inbox link. The draft, and any other words that
    are not Kazma's, are marked (``as_written``) for each to show them as they are (``markup.drawn``)."""
    from kazma_core.observability.alert_card import format_operator_card
    from kazma_core.security.approval_args import as_written, fence_safe, visible_marks
    from kazma_core.x_api.governance import REVIEW_ACTIONS

    ident, token = rec.summon_id, rec.approval_token
    if rec.danger_id:
        return rec.danger_card(), (ident, token, rec.danger_id)
    allowed = actions(rec)
    heading = f"{REVIEW_ACTIONS['review']} · {ident}"
    why = "\n".join(as_written(visible_marks(item["en"])[0]) if item["code"] == "legacy" else
                    f"{item['en']} · {item['ar']} {item['url']}" for item in rec.reasons())
    draft, hidden = visible_marks(rec.draft_text)
    if allowed["approve"]:
        from kazma_core.x_api.approval import source_age_notice

        age = source_age_notice(rec.decision)
        if age:
            why += f"\n{age['en']}\n{age['ar']}"
    commands = [f"/x {name} {ident} {token}" for name, available in allowed.items() if available
                and not (name == "approve" and rec.decision.get("final_safety"))]
    if rec.can_archive:
        commands.append(f"/x delete {ident} {token}")
    detail = "\n".join(filter(None, [f"https://x.com/i/web/status/{rec.parent_id}", why,
                                     REVIEW_ACTIONS["hidden"] if hidden else "", draft and as_written(draft),
                                     *commands, inbox(rec)]))
    if len(fence_safe(detail).encode("utf-8")) > 1700:
        return format_operator_card("X", "info", heading, inbox(rec)), None
    review = (ident, token) if all(allowed.values()) and not rec.decision.get("final_safety") else None
    return format_operator_card("X", "info", heading, detail), review


def callback_command(data: str) -> str:
    if not data.startswith("xr:") or len(data) != 58 or data[3].lower() not in _ACTIONS:
        return ""
    try:
        payload = base64.b64decode(data[4:] + "==", altchars=b"-_", validate=True)
    except ValueError:
        return ""
    if len(payload) != 40:
        return ""
    ident = str(int.from_bytes(payload[:8], "big"))
    if data[3].isupper():
        ident = "manual:" + ident
    return f"/x {_ACTIONS[data[3].lower()]} {ident} {payload[8:].hex()}"


def markup(platform: str, ident: str, token: str, text: str = "", danger_id: str = "") -> Any:
    from kazma_core.security.approval_args import fence_safe
    from kazma_core.x_api.governance import REVIEW_ACTIONS

    numeric = ident.removeprefix("manual:")
    if (not re.fullmatch("[1-9][0-9]{0,19}", numeric) or int(numeric) >= 2**64
            or not re.fullmatch("[0-9a-f]{64}", token)):
        return None
    payload = int(numeric).to_bytes(8, "big") + bytes.fromhex(token)
    encoded = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
    buttons = [(f"xr:{code.upper() if ident != numeric else code}{encoded}", REVIEW_ACTIONS[name])
               for code, name in _ACTIONS.items() if (name == "clear") == bool(danger_id)]
    url = "https://x.com/i/web/status/" + danger_id
    if danger_id and not re.fullmatch("[0-9]{1,20}", danger_id):
        return None
    if platform == "telegram":
        rows = [[{"text": label, "callback_data": data} for data, label in buttons]]
        if danger_id:
            rows.insert(0, [{"text": REVIEW_ACTIONS["open"], "url": url}])
        return {"inline_keyboard": rows}
    if platform == "discord":
        links = [{"type": 2, "style": 5, "label": REVIEW_ACTIONS["open"], "url": url}] if danger_id else []
        return [{"type": 1, "components": links + [{"type": 2, "style": 1, "label": label, "custom_id": data}
                                           for data, label in buttons]}]
    if platform == "slack":
        open_button = [{"type": "button", "url": url, "action_id": "x_open",
                        "text": {"type": "plain_text", "text": REVIEW_ACTIONS["open"]}}] if danger_id else []
        return [{"type": "section", "text": {"type": "plain_text", "text": fence_safe(text)[:2900] or "X", "emoji": False}},
                {"type": "actions", "elements": open_button + [
                    {"type": "button", "action_id": "x_reply_" + data[3], "value": data,
                     "text": {"type": "plain_text", "text": label}} for data, label in buttons]}]
    if platform == "whatsapp":
        if danger_id:
            return {"buttons": [(buttons[0][0], REVIEW_ACTIONS["write"])], "prompt": REVIEW_ACTIONS["clear"]}
        return {"buttons": buttons, "prompt": REVIEW_ACTIONS["review"]}
    return None


def notice_markup(platform: str, text: str) -> Any:
    from kazma_core.security.approval_args import plain_card

    review = current_review.get()
    if not review or len(text) > {"telegram": 3900, "discord": 1900, "slack": 2850}[platform]:
        return None
    return markup(platform, review[0], review[1], plain_card(text), review[2] if len(review) == 3 else "")
