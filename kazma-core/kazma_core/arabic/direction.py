"""Lightweight direction helpers for Arabic text."""
from __future__ import annotations

import unicodedata

_LRM = "\u200e"


def _is_strong_rtl(char: str) -> bool:
    return unicodedata.bidirectional(char) in ("R", "AL")


def _is_strong_ltr(char: str) -> bool:
    return unicodedata.bidirectional(char) == "L"


_NAME_SIGNS = frozenset("./~-@#\\")


def _tag_end(text: str, i: int) -> int:
    """The place behind a tag's ``>``; one inside a quoted value doesn't end it."""
    quote = ""
    while i < len(text):
        c = text[i]
        i += 1
        if quote:
            if c == quote:
                quote = ""
        elif c in "\"'":
            quote = c
        elif c == ">":
            break
    return i


def _starts_a_name(text: str, sign: int, first: int) -> bool:
    """A Latin name with its signs, not a sign that separates two words."""
    if first >= len(text) or not text[first].isalpha() or not unicodedata.name(text[first], "").startswith("LATIN "):
        return False
    prev = text[sign - 1] if sign else ""
    conjunction = prev == "و" and (sign == 1 or not text[sign - 2].isalnum())
    return not prev.isdigit() and (not prev or conjunction or not _is_strong_rtl(prev))


def mark_ltr_names(text: str) -> str:
    """Anchor signed Latin names in RTL labels, leaving document runs alone.

    Only visible letters set the preceding direction. Skip template fields,
    markup and Markdown destinations without rewriting their contents. A sign
    right after an Arabic letter separates two words unless the letter is a standalone conjunction و.
    """
    if _NAME_SIGNS.isdisjoint(text):
        return text
    parts: list[str] = []
    left = False
    code = None
    backtick = False
    start = i = 0
    while i < len(text):
        char = text[i]
        if char == "`":
            if code is None or backtick:
                backtick = not backtick
                code = i if backtick else None
            i += 1
            continue
        if char == "<" and i + 1 < len(text) and text[i + 1].isascii() and (
            text[i + 1].isalpha() or text[i + 1] == "/"
        ):
            if code is None and text[i:i + 5].lower() == "<code" and text[i + 5:i + 6] in (">", " ", "\n", "\t"):
                code = i
            elif not backtick and text[i:i + 7].lower() == "</code>":
                code = None
            i = _tag_end(text, i + 1)
            continue
        if char == "{" or text.startswith("](", i):
            end = text.find("}" if char == "{" else ")", i + 1)
            if end < 0:
                break
            i = end + 1
            continue
        if text.startswith("//", i):
            # An address can itself contain RTL path segments or host names.
            while i < len(text) and not text[i].isspace() and text[i] != "<":
                i += 1
            continue
        if char in _NAME_SIGNS or text.startswith("*.", i):
            j = i + 1
            while j < len(text) and text[j] in _NAME_SIGNS:
                j += 1
            if not left and _starts_a_name(text, i, j):
                # Keep copied code byte-for-byte intact, even across multiple names.
                anchor = i if code is None else code
                if (not parts or anchor > start) and (not anchor or text[anchor - 1] != _LRM):
                    parts.extend((text[start:anchor], _LRM))
                    start = anchor
            i = j
            continue
        if _is_strong_ltr(char) or char in "\u2066\u2067\u2068":
            left = True
        elif _is_strong_rtl(char) or unicodedata.bidirectional(char) in ("B", "AN", "PDI"):
            left = False
        i += 1
    return "".join([*parts, text[start:]]) if parts else text
