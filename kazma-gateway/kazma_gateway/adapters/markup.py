"""Buttons on a chat app's message: one table for every platform (2026-11-14).

Each chat app carries its interactive controls in its own field of the send
context: Telegram ``reply_markup``, Discord ``components``, Slack ``blocks``,
WhatsApp ``whatsapp_buttons``. The approval card (graph interrupts, both in a
turn and after a resume) and the run supervisor's incident card used to name
the three fields at each site, so a new chat app needed every site found by
hand. They ask here:

* :func:`attach_markup` puts a built markup in the platform's field;
* :func:`approval_markup` builds Approve / Deny (/ Approve for task) for one
  approval card, with the labels the card chose (a public action names
  itself on the approving button and has no task approval);
* :func:`semantic_markup` builds one button per option of a clarify/confirm
  question.

A platform with no buttons gets None, and the card's own text (which always
says ``hitl approve <id>``) is the way to answer it.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from typing import Any

from kazma_gateway.gateway import DRAWN_KEY, OutboundMessage

logger = logging.getLogger(__name__)

__all__ = ["MARKUP_KEYS", "approval_markup", "attach_markup", "card_message", "drawn", "semantic_markup"]

#: The send-context field each platform reads its buttons from.
MARKUP_KEYS: dict[str, str] = {
    "telegram": "reply_markup",
    "discord": "components",
    "slack": "blocks",
    "whatsapp": "whatsapp_buttons",
}


#: What Telegram links, or WhatsApp draws and cannot escape: its word goes in code.
_MARK = re.compile(r"__|[*`]|\]\(|://|\b_|\B~")


def _coded(text: str, code: Callable[[str], str]) -> str:
    return re.sub(r"\S+", lambda word: code(word[0]) if _MARK.search(word[0]) else word[0], text)


def _whatsapp_code(word: str) -> str:
    """*word* in inline code, or in a block when it holds a backtick or may be cut in two: inline code ends there."""
    from kazma_core.security.approval_args import fence_safe

    return f"```\u200b{fence_safe(word)}\u200b```" if "`" in word or len(word) > 200 else f"`{word}`"


def drawn(platform: str, card: str, *, links: bool = False) -> str:
    """*card* as *platform* is sent it, for a person to read exactly: a call's own words, a draft
    (``as_written``) go in a code block, where no app draws a mark, a link or a hidden ``||spoiler||``, the
    rest is escaped. *links*: the rest is Kazma's own words, and an address in them can be pressed."""
    from kazma_core.security.approval_args import card_parts, fence_safe
    from kazma_core.swarm.approval_card import public_page
    from kazma_gateway.adapters import discord_send, slack_send
    from kazma_gateway.telegram_format import tg_escape

    def fenced(words: str) -> str:
        return f"```\n{fence_safe(words)}\n```"

    outside, block = {
        "telegram": (lambda words: _coded(tg_escape(words), "<code>{}</code>".format),
                     lambda words: f"<pre>{tg_escape(words)}</pre>"),
        "discord": (discord_send.escape_markup, fenced),
        "slack": (slack_send.escape_markup, lambda words: fenced(slack_send.escape_markup(words))),
        "whatsapp": (lambda words: _coded(words, _whatsapp_code), fenced),
    }.get(platform, (str, str))
    if links:
        # Discord drops a lone backslash before a mark, and Windows folders are full of them.
        outside = {"telegram": tg_escape, "slack": slack_send.escape_markup,
                   "discord": lambda words: words.replace("\\", "\\\\")}.get(platform, str)
    # The one address a card names that can be pressed: Kazma's approvals page, alone on its line.
    page = public_page("/dashboard")
    pressed = {"telegram": tg_escape, "slack": slack_send.escape_markup}.get(platform, str)(page)

    def words(part: str) -> str:
        lines = re.split(rf"^({re.escape(page)})$", part, flags=re.MULTILINE) if page else [part]
        return "".join(pressed if i % 2 else outside(line) for i, line in enumerate(lines))

    return "".join(block(part) if i % 2 and part.strip() else words(part)
                   for i, part in enumerate(card_parts(card)))


def card_message(platform: str, target_id: str, prompt: dict[str, Any], ctx: dict[str, Any]) -> OutboundMessage:
    """An approval card (``hitl._build_approval_prompt``), or a notice of one, that a person reads exactly
    as its ``text`` (:func:`drawn`). Slack shows a card in its buttons' blocks."""
    out = {**ctx, DRAWN_KEY: True, "approval_card": prompt.get("id", ""), **({"parse_mode": "HTML"} if platform == "telegram" else {})}
    return OutboundMessage(target_id=target_id, text=drawn(platform, prompt["card"]),
                           context_metadata=attach_markup(out, platform, prompt.get("markup")))


async def closed_card_reason(outbound: OutboundMessage) -> str:
    """Stored card IDs are thread~interrupt. An unreadable or absent registry makes no objection."""
    thread, _, gate = str((outbound.context_metadata or {}).get("approval_card") or "").partition("~")
    if not gate:
        return ""
    try:
        from kazma_ui.hitl_gate_bridge import gate_not_pending
    except ImportError:
        return ""
    return await gate_not_pending(thread, gate)


def attach_markup(ctx: dict[str, Any], platform: str | None, markup: Any) -> dict[str, Any]:
    """*ctx* with *markup* in *platform*'s field (no markup, or no field: as it was)."""
    key = MARKUP_KEYS.get((platform or "").lower())
    if markup and key:
        ctx[key] = markup
    return ctx


def x_reply_markup(platform: str, ident: str, token: str, text: str = "", danger_id: str = "") -> Any:
    from kazma_core.x_api.review_card import markup

    return markup(platform, ident, token, text, danger_id)


def approval_markup(platform: str | None, request_id: str, *, details: str = "", **labels: Any) -> Any:
    """The approval card's buttons on *platform*, or None."""
    plat = (platform or "telegram").lower()
    try:
        if plat == "telegram":
            from kazma_gateway.adapters.telegram import TelegramAdapter

            return TelegramAdapter.build_approval_keyboard(request_id, **labels)
        if plat == "discord":
            from kazma_gateway.adapters.discord import DiscordAdapter

            return DiscordAdapter.build_approval_keyboard(request_id, **labels)
        if plat == "slack":
            from kazma_gateway.adapters.slack import SlackAdapter

            return SlackAdapter.build_approval_keyboard(request_id, details=details, **labels)
        if plat == "whatsapp":
            from kazma_gateway.adapters.whatsapp import WhatsAppAdapter

            return WhatsAppAdapter.build_approval_keyboard(request_id, **labels)
    except Exception as exc:  # noqa: BLE001 - the card's text still says how to answer
        logger.warning("Approval buttons could not be built for %s: %s", plat, exc, exc_info=True)
    return None


def semantic_markup(platform: str | None, request_id: str, question: str, options: list[dict[str, Any]],
                    **labels: Any) -> Any:
    """One button per option of a clarify/confirm question on *platform*, or None.
    *labels*: the words of what a question with no options falls back to, in
    the card's language (``approval_words.button_labels``)."""
    plat = (platform or "telegram").lower()
    try:
        if plat == "telegram":
            from kazma_gateway.adapters.telegram_keyboards import build_semantic_keyboard

            return build_semantic_keyboard(request_id, options, **labels)
        if plat == "discord":
            from kazma_gateway.adapters.platform_keyboards import discord_semantic_components

            return discord_semantic_components(request_id, options, **labels)
        if plat == "slack":
            from kazma_gateway.adapters.platform_keyboards import slack_semantic_blocks

            return slack_semantic_blocks(request_id, question, options, **labels)
        if plat == "whatsapp":
            from kazma_gateway.adapters.whatsapp import WhatsAppAdapter

            return WhatsAppAdapter.build_semantic_markup(request_id, options, **labels)
    except Exception as exc:  # noqa: BLE001 - the card's text still says how to answer
        logger.warning("Option buttons could not be built for %s: %s", plat, exc, exc_info=True)
    return None
