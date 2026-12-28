"""Keep a text file's own line endings when a tool rewrites it.

Python's text mode translates newlines both ways: ``read_text`` turns
``\\r\\n`` into ``\\n`` and ``write_text`` turns ``\\n`` into the platform's
newline. So on Windows every tool that read a file, changed it and wrote it
back turned an LF file into CRLF (a whole-file diff for one edited line), and
on Linux it turned a CRLF file into LF. ``file_apply_patch`` had logic to
keep a CRLF file CRLF, but it could never run: the text it inspected had
already been translated. The checkpoint rollback was worse -- it stored a
file's exact bytes and wrote them back in text mode, so a CRLF file came back
as ``\\r\\r\\n`` (found 2026-09-26 by ``tests/test_tool_paths.py``).

The rule for every file tool: read with :func:`read_exact`, write with
``newline=""`` in the file's existing style (:func:`existing_newline` +
:func:`in_newline_style`). A NEW file keeps the platform default.
"""

from __future__ import annotations

import codecs
import stat
from pathlib import Path

__all__ = ["existing_newline", "in_newline_style", "newline_of", "read_exact", "write_new_text"]

_SNIFF_BYTES = 65536


def looks_utf16(raw: bytes) -> bool:
    """UTF-16 without its mark: every second byte is the letter's block, below 9
    for English (0), Greek, Cyrillic, Hebrew and Arabic (6). A lone NUL is text."""
    sample = raw[:8192]
    if b"\0" not in sample:
        return False
    even, odd = (sum(byte < 9 for byte in sample[lane::2]) for lane in (0, 1))
    return max(even, odd) >= 2 and abs(even - odd) * 4 >= len(sample)


def save_problem(path: Path) -> str:
    """Check the original only for in-place edits or possible replacement letters."""
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            return "not_file"
        decoder = codecs.getincrementaldecoder("utf-8")()
        with path.open("rb") as source:  # in pieces, so a large file is checked whole
            while chunk := source.read(1 << 20):
                if looks_utf16(chunk):
                    return "not_utf8"
                decoder.decode(chunk)
            decoder.decode(b"", final=True)
    except FileNotFoundError:
        return ""
    except UnicodeDecodeError:
        return "not_utf8"
    except OSError:
        return "unchecked"
    return ""


def save_refusal(path: Path, name: str, *, before_card: bool = False) -> str:
    problem = save_problem(path)
    if not problem:
        return ""
    advice = {
        "not_file": "is not a regular file. Choose a file name",
        "unchecked": "could not be checked. Check file permissions or try again after closing the file",
        "not_utf8": "holds non-UTF-8 bytes. Convert to UTF-8 first or write under another name",
    }
    reason = f"{name} {advice[problem]}."
    return reason if before_card else f"Error: {reason} No save was made and nothing was changed."


def _majority(crlf: int, breaks: int) -> str:
    """Keep the existing CRLF tie-break, including in the byte probe."""
    return "\r\n" if crlf and crlf * 2 >= breaks else "\n"


def newline_of(text: str) -> str:
    """``"\\r\\n"`` when most of *text*'s line breaks are CRLF, else ``"\\n"``."""
    return _majority(text.count("\r\n"), text.count("\n"))


def existing_newline(path: Path) -> str | None:
    """The newline *path* already uses, or None (new, empty, one line, unreadable)."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(_SNIFF_BYTES)
    except OSError:
        return None
    if b"\n" not in head:
        return None
    return _majority(head.count(b"\r\n"), head.count(b"\n"))


def in_newline_style(text: str, newline: str) -> str:
    """*text* with every line break written as *newline*."""
    lf = text.replace("\r\n", "\n")
    return lf.replace("\n", "\r\n") if newline == "\r\n" else lf


def write_new_text(path: Path, text: str) -> None:
    """A new file takes the platform's line endings. Text with CRLF ends is
    written as it is: text mode made them \\r\\r\\n."""
    path.write_text(text, encoding="utf-8", newline="" if "\r\n" in text else None)


def read_exact(path: Path, encoding: str = "utf-8") -> str:
    """A file's text with its line endings untouched (no newline translation)."""
    return path.read_bytes().decode(encoding)
