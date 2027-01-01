"""What an approval card has no room for is shown whole in the chat, above the card.

A command, code, a draft or a login list its card cuts goes first, in up to four numbered messages or as a text file:
the card's own text without its limit (credentials masked, hidden characters as marks). The parts and the card carry one
mark. The card says that the whole text stands above only when the app confirmed every part, and every call of the card is
whole there or on the card. No part is sent twice, and whatever goes wrong here, the card still goes out, with Deny.
"""

from __future__ import annotations

import asyncio
import logging
from bisect import bisect_right
from dataclasses import replace
from typing import Any

from kazma_core.tools.send_message import SendResult

from kazma_gateway.adapters.discord_send import DISCORD_MAX_MESSAGE_LEN
from kazma_gateway.adapters.markup import card_message, drawn
from kazma_gateway.adapters.slack_commands import answers_left
from kazma_gateway.adapters.slack_send import SLACK_MAX_MESSAGE_LEN
from kazma_gateway.adapters.telegram_send import TELEGRAM_MAX_MESSAGE_LEN, _telegram_units
from kazma_gateway.adapters.whatsapp_format import MAX_TEXT
from kazma_gateway.adapters.whatsapp_send import make_whatsapp_send_handler
from kazma_gateway.approval_words import as_written, lang_of, plain_card, say_key, word
from kazma_gateway.gateway import Attachment, OutboundMessage, send_once

from . import hitl

logger = logging.getLogger(__name__)

#: What each app takes in one message, counted as Telegram counts (the strictest).
_LIMITS = {"telegram": TELEGRAM_MAX_MESSAGE_LEN, "discord": DISCORD_MAX_MESSAGE_LEN,
           "slack": SLACK_MAX_MESSAGE_LEN, "whatsapp": MAX_TEXT}
_MAX_PARTS, _MAX_FILE_BYTES = 4, 200 * 1024
#: How long the card waits for all its parts together (an app may answer "try again in 15 minutes" to each).
_PARTS_S = 60.0


def _cut_texts(payload: dict[str, Any], lang: str) -> list[tuple[str, str]]:
    """``(what it is, its whole text)`` of everything the card cuts, when one of them may only be approved read whole."""
    tools = payload.get("tools")
    many = isinstance(tools, list) and len(tools) > 1
    budget, found, needed = hitl._MULTI_BUDGET if many else hitl._ARGS_BUDGET, [], False
    for number, call in enumerate(tools if many else [payload], 1):
        call = call if isinstance(call, dict) else {}
        name = str((call.get("name") if many else "") or call.get("tool") or "")
        shown, full = (hitl._call_text(name, call, lang, budget=room) for room in (budget, hitl.WHOLE))
        if shown != full:
            needed = needed or hitl._command_card_cut(name, shown) or hitl._follow_card_clipped(name, shown)
            what = hitl.visible_marks(name)[0]
            found.append((f"{number}. {what}" if many else what, full))
    whole = hitl._proposal_lines(payload, tools, lang, budget=hitl.WHOLE)
    for i, shown in enumerate(hitl._proposal_lines(payload, tools, lang)):
        if hitl._CLIP_MARK in shown:  # the line before it names the drafts
            needed = True
            found.append((whole[i - 1].rstrip(":"), plain_card(whole[i])))
    return found if needed else []


def _cut_at(platform: str, text: str, room: int) -> int:
    """How much of *text* one message takes: to a line's end, else to a space, which is then seen first in the next."""
    window = text[:room]
    fits = bisect_right(range(len(window) + 1), room,
                        key=lambda n: _telegram_units(drawn(platform, as_written(window[:n])))) - 1
    for end, kept in (("\n", 1), (" ", 0)) if fits < len(text) else ():
        if (at := window.rfind(end, fits // 2, fits)) > 0:
            return at + kept
    return fits


def _messages(platform: str, found: list[tuple[str, str]], lang: str, most: int, mark: str) -> list[str]:
    """*found* as numbered messages (one that begins inside a line says so); none when that needs more than *most*."""
    def head(what: str, n: int, total: int, goes_on: bool) -> str:
        on = (lambda each: " · " + word("gateway.hitl.whole_goes_on", each)) if goes_on else ""
        return say_key("gateway.hitl.whole_part", lang, what=f"{what} ({mark})", n=n, total=total, on=on) + "\n"

    limit, pieces = _LIMITS.get(platform, 0), []
    for what, text in found:
        room, goes_on = limit - _telegram_units(drawn(platform, head(what, most, most, True))), False
        while text:
            if len(pieces) == most or room <= limit // 2:  # no room beside a name this long
                return []
            piece = text[:_cut_at(platform, text, room)]
            pieces.append((what, piece, goes_on))
            text, goes_on = text[len(piece):], not piece.endswith("\n")
    return [head(what, n, len(pieces), goes_on) + as_written(piece) for n, (what, piece, goes_on) in enumerate(pieces, 1)]


def _room(manager: Any, platform: str, ctx: dict[str, Any]) -> int:
    """How many messages may stand above the card. Slack gives a private answer five in all and no file: one is the card's."""
    if platform != "slack" or not ctx.get("native_reply_id"):
        return _MAX_PARTS
    return max(0, min(_MAX_PARTS, answers_left(manager.adapter_named("slack"), ctx)) - 1)


def _parts(platform: str, target_id: str, payload: dict[str, Any], ctx: dict[str, Any], most: int, mark: str) -> list[OutboundMessage]:
    """What to send above the card: nothing when it cuts nothing, or more than fits. Blocking."""
    lang = lang_of(payload)
    found = _cut_texts(payload, lang)
    # Neither the voice reply nor the reaction to the person's message is asked for once per part.
    ctx = {k: v for k, v in ctx.items() if k not in ("voice_transcribed", "message_id")}
    texts = _messages(platform, found, lang, most, mark)
    if texts or not found:
        return [card_message(platform, target_id, {"card": text}, ctx) for text in texts]
    data = "\n\n".join(f"{what}\n\n{text}" for what, text in found).encode("utf-8", "backslashreplace")
    if most < _MAX_PARTS or len(data) > _MAX_FILE_BYTES:
        return []
    named = card_message(platform, target_id, {"card": say_key("gateway.hitl.whole_file", lang, mark=mark)}, ctx)
    return [replace(named, attachments=[Attachment("file", "text/plain", f"approval-{mark}.txt", data)])]


async def _arrived(manager: Any, part: OutboundMessage) -> bool:
    """Send *part* once; whether the app confirmed it (WhatsApp: in the delivery status of each of its messages)."""
    send = lambda *_to, **_more: send_once(manager, part)  # noqa: E731
    if part.target_id.startswith("whatsapp:"):
        send = make_whatsapp_send_handler(manager, send, confirm=True)
    outcome = SendResult(await send(part.target_id, part.text)).outcome
    if outcome != "sent":
        logger.warning("[HITL] %s did not confirm a part of a long command: %s", part.target_id.split(":")[0], outcome)
    return outcome == "sent"


async def send_card(manager: Any, platform: str, target_id: str, payload: dict[str, Any], thread_id: str,
                    ctx: dict[str, Any]) -> bool:
    """Send the approval card of *payload*, after the whole text of what it cuts; whether the card was sent."""
    lang, mark = lang_of(payload), str(payload.get("interrupt_id") or "")[-4:]  # the end of the id its answers carry
    why = say_key("gateway.hitl.whole_not_confirmed", lang)
    try:
        parts = await asyncio.to_thread(_parts, platform, target_id, payload, ctx, _room(manager, platform, ctx), mark)
        why = why if parts else ""
        async with asyncio.timeout(_PARTS_S):
            # Another message may take one of Slack's private answers meanwhile: asked again before each part.
            while parts and _room(manager, platform, ctx) and await _arrived(manager, parts[0]):
                parts.pop(0)
        if why and not parts:
            why = say_key("gateway.hitl.whole_above", lang, mark=mark)
    except Exception as exc:  # noqa: BLE001 -- a card that does not come cannot be answered
        logger.warning("[HITL] the whole text of a long command was not sent: %s", type(exc).__name__)
    # The card reads the HITL settings and the gate registry (AUD-111): off the loop.
    prompt = await asyncio.to_thread(hitl._build_approval_prompt, payload, thread_id, platform=platform, cut_why=why)
    return await manager.send(card_message(platform, target_id, prompt, ctx))
