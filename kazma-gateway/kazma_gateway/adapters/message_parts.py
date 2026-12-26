"""Boundary-aware splitting for chat messages. Never discard a suffix."""

from __future__ import annotations

import re

_CLOSING = re.compile(r"\n*```\n*")


def boundary(window: str) -> int:
    """Prefer a paragraph, line or word. A single overlong word must span messages."""
    for separator in ("\n\n", "\n"):
        at = window.rfind(separator)
        if at >= len(window) // 2:
            return at + len(separator)
    for i in range(len(window) - 1, 0, -1):
        if window[i].isspace():
            return i + 1
    return len(window)


def markdown_parts(text: str, limit: int) -> list[str]:
    """Keep Discord and Slack fences balanced, including the extra delimiters in the limit. A picture
    character counts as two, the strictest count: a part past an app's limit is refused whole."""
    from kazma_gateway.adapters.telegram_send import _telegram_units, telegram_cut

    if limit < 10:
        raise ValueError("A message must have room for a fenced picture character")
    chunks: list[str] = []
    start = 0
    prefix = ""
    while text and start < len(text):
        room = limit - len(prefix)
        window = text[start:start + room]
        window = window[:telegram_cut(window, room)]
        if start + len(window) == len(text):
            chunks.append(prefix + window)
            break
        cut = boundary(window)
        if (prefix + window[:cut]).count("```") % 2 and _telegram_units(window[:cut]) + 4 > room:
            cut = boundary(window[:telegram_cut(window, room - 4)])
        part = prefix + window[:cut]
        open_fence = part.count("```") % 2
        chunks.append(part + ("\n```" if open_fence else ""))
        start += cut
        # The block ends right here: closed above, not begun again. An empty
        # block takes the next opening fence for its end, on Discord.
        if open_fence and (closing := _CLOSING.match(text, start)):
            start, open_fence = closing.end(), 0
        prefix = "```\n" if open_fence else ""
    return chunks
