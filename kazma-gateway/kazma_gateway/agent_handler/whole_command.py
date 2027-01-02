"""What an approval card has no room for is shown whole in the chat, above the card.

A command, code, a draft or a login list its card cuts goes first, in up to four numbered messages or as a text file:
the card's own text without its limit (credentials masked, hidden characters as marks). The parts and the card carry one
mark. The card offers Approve only when the app confirmed every part and the gate's row keeps one hash of these very calls
and this chat; a press on a cut card is asked for the same hash, after a restart too. No part is sent twice, and whatever
goes wrong here, the card still goes out, with Deny alone.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import sqlite3
from bisect import bisect_right
from contextlib import ExitStack
from dataclasses import replace
from textwrap import indent
from typing import Any

from kazma_core.safety.card_notes import incomplete_card as _covers
from kazma_core.tools.send_message import SendResult

from kazma_gateway.adapters import discord_send, slack_send, telegram_send
from kazma_gateway.adapters.discord_send import DISCORD_MAX_MESSAGE_LEN
from kazma_gateway.adapters.markup import card_message, drawn
from kazma_gateway.adapters.slack_commands import keeping_an_answer
from kazma_gateway.adapters.slack_send import SLACK_MAX_MESSAGE_LEN
from kazma_gateway.adapters.telegram_send import TELEGRAM_MAX_MESSAGE_LEN, _telegram_units
from kazma_gateway.adapters.whatsapp import _keep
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
#: Everything a card's approval runs or publishes.
_CALL_KEYS = ("tool", "args", "arguments", "tools", "proposal", "login_lines")
#: The chat each app's own sender puts a message in.
_CHAT = {"telegram": telegram_send.resolve_chat_id, "discord": discord_send.resolve_channel_id,
         "slack": slack_send.resolve_channel_id}
#: The WhatsApp messages of each card's parts: the app may report one as failed after the card went out.
_PART_IDS: dict[str, list[str]] = {}


def _cut_texts(payload: dict[str, Any], lang: str) -> list[tuple[str, str]]:
    """``(what it is, its whole text)`` of everything the card cuts."""
    calls, tools, found = hitl._card_calls(payload), payload.get("tools"), []
    for number, (name, call, budget) in enumerate(calls, 1):
        if hitl._CLIP_MARK in hitl._call_text(name, call, lang, budget=budget):
            what = hitl.visible_marks(name)[0].replace("\r", "⟨U+000D⟩").replace("\n", "⟨U+000A⟩")  # one line
            found.append((f"{number}. {what}" if len(calls) > 1 else what, hitl._call_text(name, call, lang, budget=hitl.WHOLE)))
    whole = hitl._proposal_lines(payload, tools, lang, budget=hitl.WHOLE)
    for i, shown in enumerate(hitl._proposal_lines(payload, tools, lang)):
        if hitl._CLIP_MARK in shown:  # the line before it names the drafts
            found.append((whole[i - 1].rstrip(":"), plain_card(whole[i])))
    return found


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


def _size(held: Any) -> int:
    """How many characters of text *held* has, at any depth."""
    if isinstance(held, dict):
        return sum(len(str(name)) + _size(value) for name, value in held.items())
    return sum(map(_size, held)) if isinstance(held, (list, tuple)) else len(str(held))


def _hides(payload: dict[str, Any]) -> bool:
    """Whether a secret of a call or a draft of this card is hidden, in the text above it too. Blocking."""
    if any(isinstance(note, dict) and note.get("code") == "hidden_parts" for note in payload.get("card_notes") or ()):
        return True  # counted when the card was made: a draft's secrets are hidden only then
    calls = [(name, call.get("args") or call.get("arguments") or {}) for name, call, _room in hitl._card_calls(payload)]
    return any(hitl.redact_arguments(name, args) != args for name, args in calls)


def _parts(platform: str, target_id: str, payload: dict[str, Any], ctx: dict[str, Any], most: int, mark: str,
           *, file: bool = True) -> list[OutboundMessage]:
    """What to send above the card: nothing when it cuts nothing, or more than fits. Blocking."""
    lang = lang_of(payload)
    sizes = [(_size([call.get("login_lines") or call.get("args") or call.get("arguments"), call.get("proposal")]), room)
             for _name, call, room in hitl._card_calls(payload)]
    if sum(size for size, room in sizes if size > room) > _MAX_FILE_BYTES:  # cut, and no file may hold it: not built
        return []
    found = _cut_texts(payload, lang)
    # Neither the voice reply nor the reaction to the person's message is asked for once per part.
    ctx = {k: v for k, v in ctx.items() if k not in ("voice_transcribed", "message_id")}
    file = file and most == _MAX_PARTS
    is_file = any(what.split(" ")[-1] in hitl._CONTENT_TOOLS for what, _ in found)  # its text comes as one file
    texts = _messages(platform, found, lang, 1 if is_file and file else most, mark)
    if texts or not found or not file:
        return [card_message(platform, target_id, {"card": text}, ctx) for text in texts]
    # Each line of a text is indented: a line at the edge is a heading of Kazma's.
    data = "\n\n".join(f"{what}\n\n{indent(text, '    ')}" for what, text in found).encode("utf-8", "backslashreplace")
    if len(data) > _MAX_FILE_BYTES:
        return []
    words = "gateway.hitl.whole_file_hidden" if _hides(payload) else "gateway.hitl.whole_file"
    named = card_message(platform, target_id, {"card": say_key(words, lang, mark=mark)}, ctx)
    files = [Attachment("file", "text/plain", f"approval-{mark}.txt", data)]
    if ctx.get("native_reply_id"):  # a private answer on Discord puts English words above a file that has none
        return [replace(named, attachments=files)]
    # The file is a message of its own: what the app says of it is not said of the words above it.
    return [named, replace(named, text="", attachments=files)]


async def _arrived(manager: Any, part: OutboundMessage) -> str:
    """Send *part* once; what became of it (WhatsApp: in the delivery status of each of its messages)."""
    send = lambda *_to, **_more: send_once(manager, part)  # noqa: E731
    if part.target_id.startswith("whatsapp:"):
        send = make_whatsapp_send_handler(manager, send, confirm=True)
    outcome = SendResult(await send(part.target_id, part.text)).outcome
    if outcome != "sent":
        logger.warning("[HITL] %s did not confirm a part of a long command: %s", part.target_id.split(":")[0], outcome)
    return outcome


async def _all_arrived(manager: Any, parts: list[OutboundMessage]) -> str:
    """Send *parts* in turn: "sent" when the app confirmed each, else what became of the first it did not."""
    for part in parts:
        if (outcome := await _arrived(manager, part)) != "sent":
            return outcome
    return "sent"


def _covered(payload: dict[str, Any]) -> bool | None:
    """None when the check itself failed. Only a definite False permits sending the text."""
    return hitl.read_card(_covers, payload)


def part_was_lost(manager: Any, payload: dict[str, Any]) -> bool:
    """Whether WhatsApp reported a part of this card as not delivered, after it had confirmed it."""
    ids = _PART_IDS.get(str(payload.get("interrupt_id") or ""))
    adapter = manager.adapter_named("whatsapp") if ids else None
    return adapter is not None and adapter.any_failed(ids)


def was_shown(payload: dict[str, Any], target_id: str, ctx: dict[str, Any], *, keep: bool = False) -> bool:
    """Whether the chat of *target_id* and *ctx* was shown the REAL calls of this live card whole, by its row (an empty
    *target_id*: any chat); *keep* notes that there. Blocking."""
    from kazma_core.safety.hitl_gates import gate_for, note_shown_whole

    gate, app = str(payload.get("interrupt_id") or ""), target_id.partition(":")[0]
    try:
        if _covered(payload) is not False or (row := gate_for(gate)) is None:
            return False
        calls = json.dumps([gate, {key: payload.get(key) for key in _CALL_KEYS}], sort_keys=True, default=str)
        chat = f"{app}:{_CHAT[app](ctx, target_id)}" if app in _CHAT else target_id
        anywhere, here = (hashlib.sha256((where + calls).encode()).hexdigest() for where in ("", chat))
        if keep:
            return note_shown_whole(row.gate_id, anywhere + here)
        return row.shown_whole == anywhere + here if target_id else row.shown_whole.startswith(anywhere)
    except (sqlite3.Error, OSError, ValueError, TypeError, RuntimeError) as exc:
        logger.warning("[HITL] the record of a command shown whole is not available: %s", type(exc).__name__)
        return False


def _note_text(gate: str, missing: bool) -> bool:
    """A card without its text retires even an earlier receipt of its call, until one comes whole. Blocking."""
    from kazma_core.safety.hitl_gates import gate_for, note_shown_whole

    if missing:
        return note_shown_whole(gate, "text_missing")
    row = gate_for(gate)
    return row is None or row.shown_whole != "text_missing" or note_shown_whole(gate, "")


async def send_card(manager: Any, platform: str, target_id: str, payload: dict[str, Any], thread_id: str,
                    ctx: dict[str, Any]) -> bool:
    """Send the approval card of *payload*, after the whole text of what it cuts; whether the card was sent."""
    lang, gate = lang_of(payload), str(payload.get("interrupt_id") or "")
    mark = gate[-4:]  # the end of the id its answers carry
    why, above, most, ids = say_key("gateway.hitl.whole_not_confirmed", lang), "", _MAX_PARTS, []
    parts: list[OutboundMessage] | None = None
    with ExitStack() as kept:
        try:
            if platform == "slack" and ctx.get("native_reply_id"):  # a private answer: no file, and one is the card's
                most = min(_MAX_PARTS - 1, kept.enter_context(keeping_an_answer(manager.adapter_named("slack"), ctx)))
            if platform == "whatsapp":
                ids = kept.enter_context(manager.adapter_named("whatsapp").collecting_ids())
            covered = await asyncio.to_thread(_covered, payload)
            if covered is not None:
                parts = [] if covered else await asyncio.to_thread(_parts, platform, target_id, payload, ctx, most, mark)
            why = say_key("gateway.hitl.command_cut", lang) if parts is None else why if parts else ""
            async with asyncio.timeout(_PARTS_S):
                outcome = await _all_arrived(manager, parts or [])
                if outcome == "not_sent" and parts and parts[-1].attachments:  # refused: as messages, when they are enough
                    ids.clear()  # the file is no part of it any more
                    parts = None
                    parts = await asyncio.to_thread(_parts, platform, target_id, payload, ctx, most, mark, file=False)
                    why = why if parts else say_key("gateway.hitl.whole_file_refused", lang)
                    outcome = await _all_arrived(manager, parts) if parts else outcome
            if parts and outcome == "sent":
                hides = await asyncio.to_thread(_hides, payload)  # before the note: a card that fails here is Deny only
                _keep(_PART_IDS, gate, ids)  # with the note: of the last time the chat was shown all of it
                if not part_was_lost(manager, payload) and await asyncio.to_thread(
                        was_shown, payload, target_id, ctx, keep=True):
                    above = say_key("gateway.hitl.whole_above_hidden" if hides else "gateway.hitl.whole_above", lang, mark=mark)
        except Exception as exc:  # noqa: BLE001 -- a card that does not come cannot be answered
            logger.warning("[HITL] the whole text of a long command was not sent: %s", type(exc).__name__)
        # The card reads the HITL settings and the gate registry (AUD-111): off the loop.
        prompt = await asyncio.to_thread(
            hitl._build_approval_prompt, payload, thread_id, platform=platform, above=above, cut_why=why, missing=parts is None)
        if gate and not await asyncio.to_thread(hitl.read_card, _note_text, gate, bool(prompt.get("text_missing"))):
            logger.warning("[HITL] could not record whether the card's text was missing")
    return await manager.send(card_message(platform, target_id, prompt, ctx))
