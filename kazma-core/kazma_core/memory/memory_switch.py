"""Which turns memory may store by itself.

``config.memory_auto_store_enabled`` is the one rule, asked when a turn's
message is accepted, when the turn ends, and before work that waited (it then
goes on waiting). A turn that began or ended while it says no is noted by its
id (``forget_journal.turns_not_stored``), so turn reconcile, which writes
every stored turn memory lacks, never adds it. A note is no forget: the forget
ledger refuses every writer and erases what it finds, also what the person
asked Kazma to remember in that same turn.
"""

from __future__ import annotations

from contextlib import suppress
from typing import Any

from kazma_core.memory import forget_journal
from kazma_core.memory.config import memory_auto_store_enabled
from kazma_core.memory.consolidator import user_turn_index
from kazma_core.spaces.scope import NoSpaceBound, space_of_record

__all__ = ["may_store", "turn_accepted"]


def turn_accepted(turn_uid: str, tenant_id: str | None) -> None:
    """A turn opens, before its message is stored: noted now while memory
    stores nothing, so one with no end (a crash, a stop) is too. Blocking."""
    if turn_uid and not memory_auto_store_enabled():
        with suppress(NoSpaceBound):  # a run of no space: no chat of one holds it
            forget_journal.note_not_stored(turn_uid, tenant_id=tenant_id)


def may_store(values: dict[str, Any]) -> bool:
    """Whether memory may store the turn that ended with the state *values* by
    itself; noted when not. Raises when the notes cannot be read: turn
    reconcile then writes the turn. Blocking."""
    post = values.get("_post_turn_memory")
    if not isinstance(post, dict) or int(post.get("turn") or 0) != user_turn_index(values.get("messages") or []):
        return False  # no turn ended here: the record is an earlier one's
    turn_uid, tenant = str(post.get("turn_uid") or ""), space_of_record(post.get("tenant_id"))
    if memory_auto_store_enabled():
        return turn_uid not in forget_journal.turns_not_stored(tenant)
    if turn_uid:
        forget_journal.note_not_stored(turn_uid, tenant_id=tenant)
    return False
