"""Shorten the saved context of a web or chat-app conversation."""

from __future__ import annotations

import logging
from typing import Any

from kazma_core.agent import semantic_compact
from kazma_core.agent.steer import is_question
from kazma_core.agent.turn_identity import COMPACTED
from kazma_core.safety.prompt_fence import whole_fences
from kazma_core.summarizer import estimate_tokens

from kazma_ui.thread_locks import thread_busy, thread_mutation
from kazma_ui.thread_rewind import open_questions

logger = logging.getLogger(__name__)


async def compact_checkpoint(graph: Any, config: dict[str, Any], thread_id: str) -> str:
    """Shorten completed history without running the previous turn a second time."""
    if graph is None:
        return "chat.compact_failed"
    if thread_busy(thread_id):
        return "chat.compact_busy"
    async with thread_mutation(thread_id):
        if thread_busy(thread_id) or any(await open_questions(graph, thread_id)):
            return "chat.compact_busy"
        state = await graph.aget_state(config)
        messages = list(state.values.get("messages") or []) if state else []
        # Steers and graph prompts belong to the exchange they continued.
        questions = [i for i, m in enumerate(messages) if is_question(m)]
        if len(questions) < 2:
            return "chat.compact_small"
        earlier = messages[: questions[-1]]
        note = await semantic_compact.inject_summary_of_dropped(earlier, [], llm=None, heads=40)
        if not note or len(note) != 1 or note[0].get("role") != "system":
            return "chat.compact_failed"
        body = note[0].get("content") or ""
        if whole_fences(body, source="compaction") != [(0, len(body))]:
            return "chat.compact_failed"
        note[0][COMPACTED] = True  # the next web turn doesn't take it for a gap (turn_input)
        anchors = [m for m in earlier if m.get("role") not in ("user", "assistant", "tool")]
        shorter = anchors + note + messages[questions[-1] :]
        if estimate_tokens(shorter) >= estimate_tokens(messages):
            return "chat.compact_small"

        saved = await graph.aupdate_state(config, {"messages": shorter}, as_node="respond")
        checked = await graph.aget_state(config) if saved else None
        if not checked or checked.values.get("messages") != shorter:
            logger.warning("/compact checkpoint write not confirmed")
            return "chat.compact_failed"
        return "chat.compact_done"
