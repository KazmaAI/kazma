"""How the preview of a settings restore writes a text: nothing in it is unseen, and a host says where it leads."""

from __future__ import annotations

import re
import unicodedata
from typing import Any

__all__ = ["plain", "spelled"]

#: Signs that draw nothing, or a blank, though Python calls them printable.
_UNSEEN = frozenset(map(chr, (0x34F, 0x115F, 0x1160, 0x17B4, 0x17B5, *range(0x180B, 0x1810), 0x2800, 0x3164,
                              *range(0xFE00, 0xFE10), 0xFFA0, *range(0xE0100, 0xE01F0))))
#: A word that can be a host, with what stands before it in an address.
_WORD = re.compile(r"(://|@)?([^\s/:?#@\"'<>()|;,=\\]+)")


def _letter(sign: str) -> bool:
    return sign.isalpha() and not sign.isascii()


def _with_its_own_form(found: re.Match[str]) -> str:
    """A host with letters beyond ASCII, and the ``xn--`` form a program looks up. Arabic prose stays as it is."""
    before, word = found[1], found[2]
    if word.isascii() or before != "://" and not re.search(r"[^.]\.[^.]", word):
        return found[0]
    if not before and all(unicodedata.name(c, "").startswith("ARABIC") for c in word if c.isalpha()):
        return found[0]
    try:
        return f"{found[0]} ({word.encode('idna').decode()})"
    except UnicodeError:  # no host at all
        return f"{found[0]} ({ascii(word)[1:-1]})"


def plain(text: str, *, name: bool = False) -> str:
    """*text* on one line, with each sign that is unseen or turns the text written out. In a *name* that counts
    for the two joiners of Arabic and Persian writing too; in a value they stay between two such letters."""
    if not name:
        text = re.sub(r" {8,}", lambda run: f" ␣×{len(run[0])} ", _WORD.sub(_with_its_own_form, text))
    text, out = re.sub(r"\r\n?|\n", "⏎", text), []
    for i, c in enumerate(text):
        joins = not name and c in "\u200c\u200d" and _letter(text[i - 1:i]) and _letter(text[i + 1:i + 2])
        out.append(c if joins or c.isprintable() and c not in _UNSEEN else f"\\u{ord(c):04x}")
    return "".join(out)


def spelled(names: Any) -> Any:
    """Every name in *names*, a list or a mapping of them, as :func:`plain` writes it."""
    if isinstance(names, dict):
        return {plain(name, name=True): spelled(one) for name, one in sorted(names.items())}
    return plain(names, name=True) if isinstance(names, str) else [spelled(one) for one in names]
