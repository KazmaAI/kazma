"""An approval card is built and sent to its chat app here, for a turn that stops to ask and for one that goes on and asks again."""

from __future__ import annotations

import asyncio
from contextlib import ExitStack
from typing import Any

from kazma_gateway.adapters.markup import card_message
from kazma_gateway.adapters.slack_commands import keeping_an_answer

from . import hitl


async def send_card(manager: Any, platform: str, target_id: str, payload: dict[str, Any], thread_id: str,
                    ctx: dict[str, Any]) -> bool:
    """Send the approval card of *payload*; whether the card was sent."""
    with ExitStack() as kept:
        if platform == "slack" and ctx.get("native_reply_id") and (slack := manager.adapter_named("slack")):
            kept.enter_context(keeping_an_answer(slack, ctx))  # Slack takes five private answers: one is the card's
        # The card reads the HITL settings and the gate registry (AUD-111): off the loop.
        prompt = await asyncio.to_thread(hitl._build_approval_prompt, payload, thread_id, platform=platform)
    return await manager.send(card_message(platform, target_id, prompt, ctx))
