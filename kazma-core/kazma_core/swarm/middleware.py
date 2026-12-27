"""Bound individual tool results and the worker history sent to the model."""

from __future__ import annotations

import json
import logging
import re
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from kazma_core.safety.outside_text_fetch import SEARCH_TOOLS
from kazma_core.safety.prompt_fence import fence_spans, whole_fences
from kazma_core.safety.side_effects import is_plain_read

__all__ = ["MAX_TOKENS", "ToolHistory", "ToolOutput", "TruncationMiddleware"]

logger = logging.getLogger(__name__)

MAX_TOKENS = 2000


@dataclass(slots=True)
class ToolOutput:
    """Tool execution result after middleware processing."""
    tool_name: str
    success: bool
    output: str = ""
    truncated: bool = False
    original_length: int = 0
    error: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


_WINDOW = re.compile(r"\[chars (\d{1,16}):(\d{1,16}) of \d+[^\n]{0,160}\]\n\n")
_CHUNK = re.compile(r"\[chunk \d+/\d+ chars (\d{1,16}):\d+ of \d+[^\n]{0,80}\]\n\n")
_PAGE = 16_000
_HISTORY = 60_000
_READERS = {"ocr_document", "digest_research_file", "summarize_research_file"}  # write tier, but asked again they give the same


def _bounds(text: str) -> tuple[int, int, str]:
    """Keep the acquisition notice and fence outside the page allowance."""
    spans = fence_spans(text)
    if spans:
        _, end, start, stop = spans[0]
        if start <= 4000:
            _, mark, note = (text[end:] if len(spans) == 1 else "").partition("\n\nOCR read")
            return start, stop, text[stop:end] + mark + note
    return 0, len(text), ""


def _posts(text: str, offset: int, end: int, tail: str) -> str:
    # Posts, not characters. Trim complete rows before the ledger's
    # continuation field, which otherwise points past omitted posts.
    try:
        kept, used = [], 0
        for post in json.loads(text)["recent_posts"]:
            used += len(json.dumps(post, ensure_ascii=False)) + 2
            if used > _PAGE - 200:
                break
            kept.append(post)
        return (json.dumps(kept, ensure_ascii=False)
                + f"\n[truncated; continue x_status at offset={offset + len(kept)} with fewer posts]")
    except (ValueError, TypeError, KeyError):
        return text[:end] + tail + "\n[truncated; request fewer recent posts]"


def _continue_page(name: str, text: str, start: int, end: int, tail: str, offset: int) -> str:
    if name in ("email_list", "memory_list"):
        end = max(start, text.rfind("\n", start, end + 1))
        rows = text.count("\n", start, end) + 1
        shown = max(0, rows - 2) if name == "email_list" else rows
        if name == "memory_list":
            opening = fence_spans(text)[0][0] if start else 0
            text, end = text[opening:], end - opening
        hint = f"continue {name} at offset={offset + shown}"
    elif name == "file_read":
        # Lines are one-based. Leave a partial line for the next read.
        boundary = text.rfind("\n", start, end + 1)
        if boundary >= start:
            end = boundary
            line = text[end + 1:end + 20].partition("|")[0]
            offset = int(line) if line.isdecimal() else max(1, offset) + text.count("\n", start, end + 1)
            hint = f"continue file_read at offset={offset}"
        else:
            hint = "line exceeds the window; use file_search for the relevant text"
    else:
        hint = f"continue {name} at offset={offset + _PAGE}"
    return text[:end] + tail + f"\n[truncated; {hint}]"


def _cut(name: str, text: str, limit: int, paged: bool, offset: int, tools: set[str]) -> str:
    start, stop, tail = _bounds(text)
    chunk = _CHUNK.match(text) if name == "read_research_chunk" else None
    header = _WINDOW.match(text, start) if name in ("read_url", "crawl_page") else None
    if paged or chunk or header:
        if chunk:
            start = max(start, chunk.end())
        if header:
            start = header.end()
            offset = int(header[1])
        end = start + _PAGE
        if stop <= end or (header and 0 <= int(header[2]) - offset <= _PAGE):
            return text
        if header:
            # Replace the whole stale range, remaining count and next offset.
            return (text[:header.start()] + f"[chars {offset}:{offset + _PAGE}; "
                    f"next offset={offset + _PAGE}]\n\n" + text[start:end] + tail)
        if chunk:
            # A chunk selector has no character offset. Rebase onto the
            # smallest supported chunks and name any overlap explicitly.
            position = int(chunk[1]) + _PAGE
            index, skip = divmod(position, 500)
            return (text[chunk.end():end] + tail + f"\n[truncated; resume at character {position} "
                    f"with chunk_size=500, chunk_index={index}; skip {skip} characters]")
        if name == "file_read" and whole_fences(text, source="document"):
            hint = (f"continue with read_document on the same path at offset={_PAGE}" if "read_document" in tools
                    else "file_read cannot read the rest of this document")
            return text[:end] + tail + f"\n[truncated; {hint}]"
        if name == "x_status":
            return _posts(text, offset, end, tail)
        return _continue_page(name, text, start, end, tail, offset)

    if len(text) <= limit:
        return text
    if name in SEARCH_TOOLS:
        hint = "\n[truncated; narrow the search query]"
        limit -= len(hint) + len(tail)
    else:
        hint = f"\n\n[...truncated {len(text) - limit} chars; narrow the request, do not repeat an action]"
    return text[:limit] + tail + hint


class TruncationMiddleware:
    """Per-result character limits, with a separate allowance for paged tools."""

    def __init__(self, max_tokens: int = MAX_TOKENS) -> None:
        self.max_tokens = max_tokens

    def process(self, tool_name: str, output: str, *, paged: bool = False, offset: int = 0,
                tools: set[str] | None = None) -> ToolOutput:
        limit = 8000 if tool_name in SEARCH_TOOLS else self.max_tokens
        shown = _cut(tool_name, output, limit, paged, offset, tools or set())
        return ToolOutput(tool_name, True, shown, shown != output, len(output))


class ToolHistory:
    """Track tool messages in arrival order, separately for each dispatch."""

    def __init__(self) -> None:
        self.size = 0
        self.full: deque[tuple[dict, dict, str]] = deque()
        self.heads: deque[tuple[dict, dict, bool]] = deque()
        self.reread: set[str] = set()

    def add(self, messages: list[dict], assistant: dict, key: str) -> None:
        message = messages[-1]
        self.size += len(message["content"])
        self.full.append((message, assistant, key))
        while self.size >= _HISTORY and len(self.full) > 2:
            old, owner, old_key = self.full.popleft()
            name = old_key.partition(":")[0]
            read = is_plain_read(name) or name in _READERS
            self.heads.append((old, owner, read))
            text = old["content"]
            start, _, tail = _bounds(text)
            header = _WINDOW.match(text, start)
            end = (header.end() if header else start) + 500
            hint = (f"To read again, repeat {name} with the same arguments as call {old['tool_call_id']} for the cached result."
                    if read else "shortened; do not make this call again")
            head = text[:end] + tail + f"\n[{hint}]"
            if len(head) < len(text):
                self.size -= len(text) - len(head)
                old["content"] = head
                if read and all(k != old_key for _, _, k in self.full):
                    self.reread.add(old_key)

        # Even heads can fill the budget on a 400-round run. Retire the
        # oldest call and reply together, preserving the provider protocol:
        # reads first, or the worker forgets what it did and does it again.
        while self.size >= _HISTORY and self.heads:
            old, owner, _ = gone = next((head for head in self.heads if head[2]), self.heads[0])
            self.heads.remove(gone)
            self.size -= len(old["content"])
            messages.remove(old)
            owner["tool_calls"][:] = [call for call in owner["tool_calls"] if call["id"] != old["tool_call_id"]]
            if not owner["tool_calls"]:
                messages.remove(owner)
