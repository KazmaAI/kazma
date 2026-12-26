"""One rule for a chat card's length: cut its own words, never its end."""

from __future__ import annotations

from collections.abc import Callable

from kazma_core.english_count import count_noun
from kazma_gateway.adapters.telegram_send import _telegram_units, telegram_cut


def _left_out(hidden: int) -> str:
    return f"… [{count_noun(hidden, 'char', shown=str(hidden))} hidden]"


def whole_card(head: str, words: str, foot: str, limit: int, safe: Callable[[str], str] = str) -> str:
    """A card within an app's *limit*, measured after *safe* made each part safe for it: that adds
    characters. Only *words*, a call's or an error's own, are cut, and the card says so: *foot*
    (the end of a code block, a time limit) always arrives. Counted as Telegram counts, the
    strictest: a picture character is two."""
    head, words, foot = safe(head), safe(words), safe(foot)
    room = limit - _telegram_units(head + foot)
    if _telegram_units(words) > room:
        kept = words[:telegram_cut(words, room - 30)].rstrip("\\")  # never half of an escape
        words = kept + safe(_left_out(len(words) - len(kept)))
    return head + words + foot


def block_end(hidden: int) -> str:
    """The end of a report's code block, which says how many characters the report left out."""
    return f"{_left_out(hidden)}\n```" if hidden > 0 else "\n```"
