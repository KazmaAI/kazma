"""Whether bytes are UTF-16, for readers of text files.

Alone in a module that imports nothing: ``env_files`` asks it before one
setting of ``.env`` is read. Its first copy stood in ``kazma_core.tools``,
which loads the whole agent: settings read at import missed ``.env``, and an
update held package files open (2026-12-28, ``test_update_holds_no_package``).
"""

from __future__ import annotations


def looks_utf16(raw: bytes) -> bool:
    """UTF-16 without its mark: every second byte is the letter's block, below 9
    for English (0), Greek, Cyrillic, Hebrew and Arabic (6). A lone NUL is text."""
    sample = raw[:8192]
    if b"\0" not in sample:
        return False
    even, odd = (sum(byte < 9 for byte in sample[lane::2]) for lane in (0, 1))
    return max(even, odd) >= 2 and abs(even - odd) * 4 >= len(sample)
