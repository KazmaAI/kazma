"""Revision-bound X review controls, including Telegram's 64-byte callback."""
from __future__ import annotations

import base64
import logging
import re
from contextvars import ContextVar
from typing import Any

logger = logging.getLogger(__name__)

# Set only while delivering the verified notification, never parsed out of post text.
current_review: ContextVar[tuple[str, str] | None] = ContextVar("current_review", default=None)
_ACTIONS = {"a": "approve", "d": "deny", "r": "retry"}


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


def markup(platform: str, ident: str, token: str, text: str = "") -> Any:
    from kazma_core.x_api.governance import REVIEW_ACTIONS

    numeric = ident.removeprefix("manual:")
    if (not re.fullmatch("[1-9][0-9]{0,19}", numeric) or int(numeric) >= 2**64
            or not re.fullmatch("[0-9a-f]{64}", token)):
        return None
    payload = int(numeric).to_bytes(8, "big") + bytes.fromhex(token)
    encoded = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
    buttons = [(f"xr:{code.upper() if ident != numeric else code}{encoded}", REVIEW_ACTIONS[name])
               for code, name in _ACTIONS.items()]
    if platform == "telegram":
        return {"inline_keyboard": [[{"text": label, "callback_data": data} for data, label in buttons]]}
    if platform == "discord":
        return [{"type": 1, "components": [{"type": 2, "style": 1, "label": label, "custom_id": data}
                                           for data, label in buttons]}]
    if platform == "slack":
        return [{"type": "section", "text": {"type": "plain_text", "text": text[:2900] or "X"}},
                {"type": "actions", "elements": [
                    {"type": "button", "action_id": "x_reply_" + data[3], "value": data,
                     "text": {"type": "plain_text", "text": label}} for data, label in buttons]}]
    if platform == "whatsapp":
        return {"buttons": buttons, "prompt": REVIEW_ACTIONS["review"]}
    return None


def notice_markup(platform: str, text: str) -> Any:
    review = current_review.get()
    if not review or len(text) > {"telegram": 3900, "discord": 1900, "slack": 2850}[platform]:
        return None
    return markup(platform, *review, text)
