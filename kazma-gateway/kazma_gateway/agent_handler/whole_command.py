"""What an approval card has no room for is shown whole in the chat, above the card.

A command, code, a draft or a login list its card cuts goes first, in up to four numbered messages or as a text file:
the card's own text without its limit (credentials masked, hidden characters as marks). The card offers Approve only
when the app confirmed every part and the gate's row keeps one hash of these very calls and this chat; a press on a cut
card is asked for the same hash, after a restart too. Whatever is not certain leaves Deny alone. No part is sent twice.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import sqlite3
import sys
from bisect import bisect_right
from dataclasses import replace
from typing import Any

import httpx
from kazma_core.tools.send_message import SendResult

from kazma_gateway.adapters.discord_send import DISCORD_MAX_MESSAGE_LEN
from kazma_gateway.adapters.markup import card_message, drawn
from kazma_gateway.adapters.slack_send import SLACK_MAX_MESSAGE_LEN
from kazma_gateway.adapters.telegram_send import TELEGRAM_MAX_MESSAGE_LEN, _telegram_units
from kazma_gateway.adapters.whatsapp_format import MAX_TEXT
from kazma_gateway.adapters.whatsapp_send import make_whatsapp_send_handler
from kazma_gateway.approval_words import as_written, lang_of, plain_card, say_key
from kazma_gateway.gateway import Attachment, OutboundMessage, send_once

from . import hitl

logger = logging.getLogger(__name__)

#: What each app takes in one message, counted as Telegram counts (the strictest).
_LIMITS = {"telegram": TELEGRAM_MAX_MESSAGE_LEN, "discord": DISCORD_MAX_MESSAGE_LEN,
           "slack": SLACK_MAX_MESSAGE_LEN, "whatsapp": MAX_TEXT}
_MAX_PARTS, _MAX_FILE_BYTES = 4, 200 * 1024
#: Everything a card's approval runs or publishes.
_CALL_KEYS = ("tool", "args", "arguments", "tools", "proposal", "login_lines")


def _cut_texts(payload: dict[str, Any], lang: str) -> list[tuple[str, str]]:
    """``(what it is, its whole text)`` of everything the card cuts, when one of them may only be approved read whole."""
    if payload.get("kind") in ("semantic_clarify", "semantic_confirm"):  # a question: it shows no call
        return []
    tools = payload.get("tools")
    many = isinstance(tools, list) and len(tools) > 1
    budget, found, needed = hitl._MULTI_BUDGET if many else hitl._ARGS_BUDGET, [], False
    for number, call in enumerate(tools if many else [payload], 1):
        call = call if isinstance(call, dict) else {}
        name = str((call.get("name") if many else "") or call.get("tool") or "")
        if hitl._CLIP_MARK in (shown := hitl._call_text(name, call, lang, budget=budget)):
            needed = needed or hitl._command_card_cut(name, shown) or hitl._follow_card_clipped(name, shown)
            what = hitl.visible_marks(name)[0]
            found.append((f"{number}. {what}" if many else what, hitl._call_text(name, call, lang, budget=sys.maxsize)))
    whole = hitl._proposal_lines(payload, tools, lang, budget=sys.maxsize)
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


def _messages(platform: str, found: list[tuple[str, str]], lang: str, most: int) -> list[str]:
    """*found* as numbered messages (… above one that begins inside a line); none when that needs more than *most*."""
    def head(what: str, n: int, total: int, goes_on: bool) -> str:
        return say_key("gateway.hitl.whole_part", lang, what=what, n=n, total=total) + (" …\n" if goes_on else "\n")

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


def _parts(platform: str, target_id: str, payload: dict[str, Any], ctx: dict[str, Any]) -> list[OutboundMessage]:
    """What to send above the card: nothing when it cuts nothing, or more than fits a file. Blocking."""
    lang = lang_of(payload)
    found = _cut_texts(payload, lang)
    # Neither the voice reply nor the reaction to the person's message is asked for once per part.
    ctx = {k: v for k, v in ctx.items() if k not in ("voice_transcribed", "message_id")}
    private = platform == "slack" and bool(ctx.get("native_reply_id"))  # five answers in all, and no file
    texts = _messages(platform, found, lang, _MAX_PARTS - private)
    if texts or not found:
        return [card_message(platform, target_id, {"card": text}, ctx) for text in texts]
    data = "\n\n".join(f"{what}\n\n{text}" for what, text in found).encode("utf-8", "backslashreplace")
    if private or len(data) > _MAX_FILE_BYTES:
        return []
    named = card_message(platform, target_id, {"card": say_key("gateway.hitl.whole_file", lang)}, ctx)
    return [replace(named, attachments=[Attachment("file", "text/plain", "approval.txt", data)])]


async def _arrived(manager: Any, part: OutboundMessage) -> bool:
    """Send *part* once; whether the app confirmed it (WhatsApp: by ``make_whatsapp_send_handler``'s rule)."""
    send = lambda *_to, **_more: send_once(manager, part)  # noqa: E731
    if part.target_id.startswith("whatsapp:"):
        send = make_whatsapp_send_handler(manager, send)
    try:
        outcome = SendResult(await send(part.target_id, part.text)).outcome
    except (httpx.HTTPError, OSError, ValueError, LookupError, TypeError, RuntimeError) as exc:
        outcome = type(exc).__name__
    if outcome != "sent":
        logger.warning("[HITL] %s did not confirm a part of a long command: %s", part.target_id.split(":")[0], outcome)
    return outcome == "sent"


def was_shown(payload: dict[str, Any], chat: str, *, keep: bool = False) -> bool:
    """Whether *chat* (``telegram:123``) was shown the REAL calls of this live card whole, by the card's own row.
    *keep*: note there that it was, and whether that was kept. Blocking."""
    from kazma_core.safety.hitl_gates import gate_for, note_shown_whole

    gate = str(payload.get("interrupt_id") or "")
    calls = [chat, gate, {key: payload.get(key) for key in _CALL_KEYS}]
    note = hashlib.sha256(json.dumps(calls, sort_keys=True, default=str).encode()).hexdigest()
    try:
        return bool(gate) and (note_shown_whole(gate, note) if keep else getattr(gate_for(gate), "shown_whole", "") == note)
    except (sqlite3.Error, OSError):
        logger.warning("[HITL] the record of a command shown whole is not available", exc_info=True)
        return False


async def send_card(manager: Any, platform: str, target_id: str, payload: dict[str, Any], thread_id: str,
                    ctx: dict[str, Any]) -> bool:
    """Send the approval card of *payload*, after the whole text of what it cuts; whether the card was sent."""
    lang, said = lang_of(payload), {}
    if parts := await asyncio.to_thread(_parts, platform, target_id, payload, ctx):
        while parts and await _arrived(manager, parts[0]):
            parts.pop(0)
        whole = not parts and await asyncio.to_thread(was_shown, payload, target_id, keep=True)
        said = {"above" if whole else "cut_why": say_key(
            "gateway.hitl.whole_above" if whole else "gateway.hitl.whole_not_confirmed", lang)}
    # The card reads the HITL settings and the gate registry (AUD-111): off the loop.
    prompt = await asyncio.to_thread(hitl._build_approval_prompt, payload, thread_id, platform=platform, **said)
    return await manager.send(card_message(platform, target_id, prompt, ctx))
