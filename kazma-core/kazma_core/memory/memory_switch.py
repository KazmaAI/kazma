"""Which turns memory may store by itself.

``config.memory_auto_store_enabled`` is the one rule, asked when a turn's message is accepted, when words
are added to it, when it ends, and right before turn reconcile or work that waited writes. A turn for which
it said no is marked on its stored question (``turn_identity.NOT_STORED``), and turn reconcile leaves it out.
The mark is no forget: what the person asks Kazma to remember is stored. Everything here is blocking.
"""

from __future__ import annotations

from contextlib import suppress
from typing import Any

from kazma_core.agent.steer import opens_turn
from kazma_core.agent.task_liveness import task_is_driven
from kazma_core.agent.turn_identity import NOT_STORED, not_stored, uid_of
from kazma_core.memory.config import memory_auto_store_enabled
from kazma_core.memory.consolidator import handed_over, user_turn_index

#: Threads given words while memory was off and no turn ran: the next reads them.
_for_next_turn: set[str] = set()


def turn_accepted(question: dict[str, Any]) -> None:
    """A turn opens with *question*, not stored yet: a turn with no end is marked too."""
    if memory_auto_store_enabled() is False:
        question[NOT_STORED] = True


def turn_steered(thread_id: str) -> None:
    """Words are added to the turn of *thread_id*: all of it is marked."""
    from kazma_ui.turn_runtime import resolve_session_id

    if memory_auto_store_enabled() is False:
        if task_is_driven(thread_id):
            _mark(resolve_session_id(thread_id))
        else:
            _for_next_turn.add(thread_id)


def may_store(values: dict[str, Any], session_id: str) -> bool:
    """Whether memory may store by itself the turn that ended with the state *values*
    in the chat *session_id*; marked when not. Its first end decides, no later close."""
    from kazma_ui.session_manager import get_session_manager

    post, messages = values.get("_post_turn_memory"), values.get("messages") or []
    if not isinstance(post, dict) or int(post.get("turn") or 0) != user_turn_index(messages):
        return False  # no turn ended here: the record is an earlier one's
    turn_uid, thread_id = str(post.get("turn_uid") or ""), str(post.get("session_id") or "")
    if handed_over(turn_uid):
        return False
    on, chat = memory_auto_store_enabled(), get_session_manager().get(session_id) if session_id else None
    marked = not_stored([*messages, *(chat.messages if chat else ())])
    if on is False or turn_uid in marked or thread_id in _for_next_turn:
        _for_next_turn.discard(thread_id)
        _mark(session_id, turn_uid)
        return False
    return bool(on)  # None, never readable yet: turn reconcile's, once it can be read


def _mark(session_id: str, turn_uid: str = "") -> None:
    """Mark the stored question of the turn *turn_uid*, the newest without one."""
    from kazma_ui.session_manager import ChatDeleted, get_session_manager

    if session_id and get_session_manager().get(session_id):  # else nothing holds the turn for later
        with suppress(ChatDeleted), get_session_manager().transact(session_id) as chat:
            for row in [m for m in chat.messages if opens_turn(m) and turn_uid in ("", uid_of(m))][-1:]:
                row[NOT_STORED] = True
