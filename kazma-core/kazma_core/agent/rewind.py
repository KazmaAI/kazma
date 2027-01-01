"""What /undo and /edit do to a chat's messages (Memory audit M09).

The gateway's ``/undo`` and ``/edit`` rewrote the checkpoint inline; the
transforms live here so the rewrite and its memory side
(``memory.forget.rewind_memory``) can be exercised through a real graph.
"""

from __future__ import annotations

from typing import Any

__all__ = ["drop_last_answer", "replace_last_answer", "turn_of_answer"]


def _role(message: Any) -> str | None:
    return message.get("role") if isinstance(message, dict) else None


def drop_last_answer(messages: list[Any]) -> list[Any] | None:
    """*messages* without the last assistant answer, and the tool calls and
    results of that turn just before it; None when there is no answer."""
    out = list(messages)
    i = len(out) - 1
    while i >= 0:
        if _role(out[i]) == "assistant":
            out.pop(i)
            # Every tool step: with one left, the turn read as answered and none of it was forgotten.
            j = i - 1
            while j >= 0 and (_role(out[j]) == "tool" or (_role(out[j]) == "assistant" and out[j].get("tool_calls"))):
                out.pop(j)
                j -= 1
            return out
        i -= 1
    return None


def turn_of_answer(messages: list[Any], answer: int) -> int:
    """The number (``user_turn_index``'s) of the turn ``messages[answer]`` ends: its question's, never a steer's."""
    from kazma_core.agent.steer import is_question, opens_turn
    from kazma_core.agent.turn_identity import uid_of
    from kazma_core.memory.chat_history import normalize_message
    from kazma_core.memory.consolidator import user_turn_index

    asked = [i for i in range(answer) if opens_turn(messages[i])]
    # Keep the old positional rule for chats without ids. In newer chats a
    # command has no id either, but unlike a graph prompt it owns its reply.
    if any(uid_of(messages[i]) for i in asked):
        asked = [i for i in asked if uid_of(messages[i]) or is_question(normalize_message(messages[i]))]
    at = asked[-1] if asked else 0
    return max(1, user_turn_index(messages[: at + 1]))


def replace_last_answer(messages: list[Any], corrected: str) -> tuple[list[Any], int | None]:
    """*messages* with the last plain assistant answer replaced by
    *corrected* (its tool calls dropped), and that answer's index; with no
    answer to replace, *corrected* appended and None."""
    out = list(messages)
    for i in range(len(out) - 1, -1, -1):
        msg = out[i]
        if _role(msg) == "assistant":
            # Keep tool_calls-only intermediate assistants out of "last reply".
            if msg.get("tool_calls") and not (msg.get("content") or "").strip():
                continue
            out[i] = {**msg, "role": "assistant", "content": corrected}
            out[i].pop("tool_calls", None)
            return out, i
    out.append({"role": "assistant", "content": corrected})
    return out, None
