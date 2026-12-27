"""Which turns memory may store by itself: the time when something was said decides, never the moment of writing.

``config.memory_rule`` is asked when a message is accepted, words are added to a turn, a turn ends or a later pass
begins, so a period of memory off in which something was said is on record. All of it blocks.
"""

from __future__ import annotations

import time
from typing import Any

from kazma_core.agent.steer import is_steer_row, opens_turn, steer_row_words
from kazma_core.agent.turn_identity import uid_of
from kazma_core.memory.chat_history import epoch_of
from kazma_core.memory.config import memory_rule


def may_store(values: dict[str, Any], session_id: str) -> bool:
    """Whether memory may store by itself the turn that ends now with the state *values* in the chat *session_id*."""
    from kazma_ui.session_manager import get_session_manager

    on, periods = memory_rule()
    if not on or not periods:
        return bool(on)  # None, never readable yet: turn reconcile's, once it can be read
    chat, uid = get_session_manager().get(session_id) if session_id else None, str(values.get("turn_uid") or "")
    rows, read = list(chat.messages) if chat else [], set()
    for message in values.get("messages") or []:  # the words added to this turn, or before it and read by it
        read = set() if opens_turn(message) else read | ({steer_row_words(message)} if is_steer_row(message) else set())
    asked = next((m for m in reversed(rows) if opens_turn(m) and uid_of(m) in ("", uid) and m.get("ts")), None)
    added = {steer_row_words(m): m for m in rows if is_steer_row(m)}
    turn = [asked or {"ts": values.get("created_at")}, *(added[words] for words in read & added.keys())]
    return kept_answer(periods, turn, "given now", time.time()) is not None


def kept_answer(periods: list, turn: list[dict[str, Any]], answer: str, until: float | None) -> str | None:
    """The answer memory may store with the question of *turn* (its rows); None: neither. *until*: when it had ended,
    if its reply has no time. A question said while memory was on whose turn failed or was cut off is stored alone."""
    def off(first: float, last: float) -> bool:
        return any((end is None or first < end) and (start <= first or start < last) for start, end in periods)

    asked, until = epoch_of(turn[0].get("ts")), float("inf") if until is None else until
    if asked is None:  # nothing says when: left out once memory was off before *until*
        return None if any(start < until for start, _end in periods) else answer
    if off(asked, asked):
        return None
    ends = [(at, str(m.get("content") or "").strip() == answer.strip()) for m in turn if m.get("role") == "assistant"
            and (at := epoch_of(m.get("closed_at") or (not m.get("open") and m.get("ts")))) is not None]
    # The answer's own time, the first when a turn's end was recorded twice.
    last = min((at for at, given in ends if given), default=max((at for at, _given in ends), default=until))
    first = min([asked, *(at for m in turn if is_steer_row(m) and (at := epoch_of(m.get("ts"))) is not None)])
    if answer and off(first, last):
        return "" if answer.lstrip().startswith("⚠️") or turn[-1].get("open") else None
    return answer
