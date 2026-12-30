"""Choose a readable window in a Knowledge hit, in original character offsets."""
from __future__ import annotations

import re
from collections import Counter, deque
from functools import lru_cache

from kazma_core.documents.arabic import fold_for_search
from kazma_core.memory import query_terms as words
from kazma_core.memory.name_alphabets import is_a_name

_QUOTES = re.compile(r""" "([^"]+)"|«([^«»]+)»|“([^“”]+)”|`([^`]+)`|(?<!\w)'([^']+)' """, re.X)
_FENCES = ("```", "~~~")
_FENCE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})", re.M)


def _literal(raw: str) -> str:
    """Ignore surrounding punctuation in any script, keeping path separators."""
    start, end = 0, len(raw)
    while start < end and not raw[start].isalnum() and raw[start] not in "/\\_":
        start += 1
    while end > start and not raw[end - 1].isalnum() and raw[end - 1] not in "/\\_":
        end -= 1
    return fold_for_search(raw[start:end])


def _matches(text: str, query: str) -> list[tuple[int, int, str]]:
    terms = frozenset(words.content_terms(query, digits=True))
    forms = {v: k for k, vs in words.asked_forms(query).items() for v in vs if v not in terms}
    asked = terms.union(forms)
    literals = {w for w in map(_literal, query.split()) if any(c in w for c in "/\\._")}
    # A capital opens every English question: only a later one says a name.
    names = {fold_for_search(w) for w in words.text_words(query)[1:] if w[:1].isupper()}
    names.update(term for term in terms if is_a_name(term))
    phrases = [fold_for_search(m[m.lastindex]).split() for m in _QUOTES.finditer(query)]

    # Local to this read. Tables and configuration files repeat the same cells.
    # Plain keys count distinct terms, ! marks a literal and = an exact spelling.
    @lru_cache(maxsize=512)
    def keys(raw: str) -> tuple[str, list[str]]:
        folded = _literal(raw)
        tokens = set(words.text_words(folded))
        found = []
        for _, _, term in words.word_spans(raw, asked, forms):
            if not term.isdigit() or term in tokens:
                found.append(term)
                if term in tokens:
                    strong = term in names or any(c.isdigit() for c in term)
                    found.append(("!" if strong else "=") + term)
        if folded and folded in literals:
            found.append("!" + folded)
        return folded, found

    spans = []
    recent = deque(maxlen=max(map(len, phrases), default=0))
    for m in re.finditer(r"[^\s|=]+", text):
        folded, found = keys(m[0])
        if phrases:
            recent.append((m.start(), folded))
            for phrase in phrases:
                n = len(phrase)
                if n and folded == phrase[-1] and [w for _, w in list(recent)[-n:]] == phrase:
                    spans.append((recent[-n][0], m.end(), "!" + " ".join(phrase)))
        spans.extend((m.start(), m.end(), key) for key in found)
    return spans


def _focus(text: str, query: str, room: int) -> tuple[int, int]:
    """Sliding window. Count each term once, favour literals, then coverage,
    rarity within this hit, exact spelling and finally the tightest cluster."""
    spans = _matches(text, query)
    freq = Counter(key for _, _, key in spans)
    latest: dict[str, int] = {}
    start = end = 0
    best = ()
    for pos, stop, key in spans:
        # Ordered by end, even when a quoted phrase overlaps its own words.
        latest[key] = pos
        latest = {k: p for k, p in latest.items() if stop - p <= room}
        if not latest:
            continue
        at = min(latest.values())
        normal = [k for k in latest if not k.startswith(("!", "="))]
        score = (sum(k.startswith("!") for k in latest), len(normal),
                 sum(1 / freq[k] for k in normal), len(latest), at - stop)
        if score > best:
            best, start, end = score, at, stop
    return start, end


def _open(text: str) -> bool:
    """Is a code block still open where *text* ends?"""
    return sum(line.lstrip().startswith(_FENCES) for line in text.splitlines()) % 2 == 1


def _frame(text: str, limit: int) -> tuple[str, str, str]:
    """The heading, the code block's opening and its file label; the rest; the fence."""
    found = _FENCE_RE.search(text)
    plain = "", text, found[1] if found else ""
    lines = text[:limit].splitlines(keepends=True)
    head = ""
    if not lines[0].lstrip().startswith(_FENCES):
        i = 1
        while i < len(lines) and not lines[i].strip():
            i += 1
        if lines[0].lstrip().startswith("#") or (i < len(lines) and lines[i].lstrip().startswith(_FENCES)):
            head, lines = "".join(lines[:i]), lines[i:]
    if len(head) > limit // 2:
        return plain
    if not lines or not lines[0].lstrip().startswith(_FENCES):
        return head, text[len(head):], plain[2]
    fence, opener = plain[2], lines[0]
    body = text[len(head) + len(opener):]
    if body.rstrip().endswith("\n" + fence):
        body = body.rstrip().removesuffix("\n" + fence)
    if len(head + opener) > limit // 2:
        return fence[:3] + "…\n", body, fence[:3]
    head += opener
    first, _, rest = body.partition("\n")
    label = first.lstrip().startswith(("#", "//")) or ("." in first and " " not in first)
    if label and rest and len(first) + len(head) < limit // 2:
        head, body = head + first + "\n", rest
    return head, body, fence


def _table_heading(body: str, at: int) -> tuple[int, int]:
    """Where the heading of the table that *at* stands in starts and ends.
    Nothing for its first row, or for a table whose heading went to another hit."""
    start = at = body.rfind("\n", 0, at) + 1
    sep = next((c for c in "|\t" if c in body[at:(body.find("\n", at) + 1) or None]), "")
    while sep and start and sep in body[(up := body.rfind("\n", 0, start - 1) + 1):start]:
        start = up
    end = body.find("\n", start) + 1
    under = body[end:(body.find("\n", end) + 1) or None]
    ruled = not under.strip(" |:-\t\r\n")
    if start == at or (sep == "|" and not ruled):
        return at, at
    return start, end + len(under) * ruled


def _start(body: str, a: int, b: int, room: int) -> int:
    """Where a window of *room* around a..b starts: with a whole line, or at least a whole word."""
    first, last = body.rfind("\n", 0, a) + 1, body.find("\n", b)
    last = len(body) if last < 0 else last
    if last - first <= room:
        a, b = first, last
    left = max(0, min((a + b - room) // 2, len(body) - room))
    if not left or body[left - 1] == "\n":
        return left
    gap = body.find("\n", left, a)
    return (gap if gap >= 0 else body.find(" ", left, a)) + 1 or left


def knowledge_excerpt(text: str, query: str, limit: int) -> str:
    """Show the best matching part, paying for the frame and every cut mark."""
    if len(text) <= limit:
        return text
    if limit < 16:
        return text[:max(0, limit - 1)] + ("…" if limit > 0 else "")
    head, body, fence = _frame(text, limit)
    # A window may start and end on either side of a fence.
    space = limit - len(head) - (2 * len(fence) + 2 if fence else 0)
    before, after = ("…\n", "\n…") if head or fence else ("…", "…")
    room = space - len(before) - len(after)
    a, b = _focus(body, query, room) if query else (0, 0)
    left, right, heading = 0, space - len(after), ""
    if b:
        left = _start(body, a, b, room)
        if left and not _open(head + body[:left]):
            top, rows = _table_heading(body, left)
            less = room - (rows - top) - 5
            left = rows if top < left < rows else left  # never its ruled line alone
            if top < rows <= top + limit // 3 and b - a <= less:
                at = _start(body, a, b, less)
                if top < at and _table_heading(body, at)[0] == top:
                    left, room = max(at, rows), less
                    heading = ("…\n" if top else "") + body[top:rows]
                    before, after = "…\n" if left > rows else "", "\n…"
        right = min(len(body), left + room)
    if right < len(body):
        gap = body.rfind("\n", b, right) if b else -1
        gap = gap if gap >= 0 or not b else body.rfind(" ", b, right)
        right = gap if gap >= 0 else right
    turn = fence + "\n" if _open(head) != _open(head + body[:left]) else ""
    end = "\n" + fence if fence and _open(head + body[:right]) else ""
    return (head + heading + (before if left else "") + turn + body[left:right]
            + (after if right < len(body) else "") + end)
