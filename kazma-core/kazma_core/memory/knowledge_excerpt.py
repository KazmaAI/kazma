"""Choose a readable window in a Knowledge hit, in original character offsets."""
from __future__ import annotations

import re
from collections import Counter, deque
from functools import lru_cache

from kazma_core.documents.arabic import fold_for_search
from kazma_core.memory import query_terms as words
from kazma_core.memory.name_alphabets import is_a_name

_QUOTES = re.compile(r""" "([^"]+)"|«([^«»]+)»|“([^“”]+)”|`([^`]+)`|(?<!\w)'([^']+)' """, re.X)
# A fence and what follows it. A longer run is the line under a heading, or a rule.
_FENCE = re.compile(r"^[ \t>]*(`{3,9}(?!`)|~{3,9}(?!~))(.*)", re.M)
_TITLE = re.compile(r"[ \t]*#.*\n(?:[ \t\r]*\n)*")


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


def _block(body: str, at: int) -> tuple[int, int, str]:
    """Where the opening of the code block that *at* stands in starts and ends, with the
    file name above or below it, and its fence. A longer fence may hold a shorter one."""
    start, end, fence = at, at, ""
    for m in _FENCE.finditer(body):
        if m.end(1) > at:
            break
        if fence and m[1].startswith(fence) and not m[2].strip():
            start, end, fence = at, at, ""
        elif not fence and m[1][0] not in m[2]:  # else a span of code that opens a line
            start, end, fence = m.start(), body.find("\n", m.start()) + 1 or len(body), m[1]
    if fence:
        label = body[end:body.find("\n", end) + 1]
        if label.lstrip().startswith(("#", "//")) or ("." in label and " " not in label.strip()):
            end += len(label)
        above = body.rfind("\n", 0, len(body[:start].rstrip())) + 1
        if start - above <= 40 and body[above:start].lstrip()[:1] not in "|>`~":  # "run.ini:"
            start = above
    return start, end, fence


def _heading(body: str, at: int) -> tuple[int, int, str]:
    """What a window from *at* must show above it: its block's opening, or its table's heading if the text holds it."""
    if (block := _block(body, at))[2]:
        return block
    start = at = body.rfind("\n", 0, at) + 1
    sep = next((c for c in "|\t" if c in body[at:(body.find("\n", at) + 1) or None]), "")
    while sep and start:
        up = body.rfind("\n", 0, start - 1) + 1
        if body[up:start] == "…\n":  # an excerpt that is cut once more
            up = body.rfind("\n", 0, max(0, up - 1)) + 1
        if sep not in body[up:start]:
            break
        start = up
    end = body.find("\n", start) + 1
    under = body[end:(body.find("\n", end) + 1) or None]
    ruled = not under.strip(" >|:-\t\r\n")
    if start == at or (sep == "|" and not ruled):
        return at, at, ""
    return start, end + len(under) * ruled, ""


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
    """Show the best matching part, paying for its heading and every cut mark."""
    if len(text) <= limit:
        return text
    if limit < 64:  # no room for a heading or a fence
        return text[:max(0, limit - 1)] + ("…" if limit > 0 else "")
    head = m[0] if (m := _TITLE.match(text)) and m.end() <= limit // 2 else ""
    body = text[len(head):]
    longest = max((len(m[1]) for m in _FENCE.finditer(body)), default=0)
    mark = "\n" if head or longest else ""
    before, after = "…" + mark, mark + "…"
    room = limit - len(head) - 2 * len(before) - (2 * longest + 2 if longest else 0)
    a, b = _focus(body, query, room) if query else (0, 0)
    left, right = _start(body, a, b, room) if b else 0, room + len(before)
    if left:
        top, rows, fence = _heading(body, left)
        less = room - (rows - top) - 5
        at = _start(body, a, b, less) if 0 < rows - top <= limit // 3 and b - a <= less else top
        if top < at and _heading(body, at)[::2] == (top, fence):
            left, room, after = max(at, rows), less, "\n…"
            head += ("…\n" if top else "") + body[top:rows] + ("…\n" if left > rows else "")
        else:
            left = rows if top < left < rows and not fence else left  # never a ruled line alone
            head += before + (fence and fence + "\n")
    if b:
        b, right = max(b, left), min(len(body), left + room)
    if right < len(body):
        gap = body.rfind("\n", b, right) if b else -1
        gap = gap if gap >= 0 or not b else body.rfind(" ", b, right)
        right = gap if gap >= 0 else right
    fence = _block(body, right)[2]
    return head + body[left:right] + (after if right < len(body) else "") + (fence and "\n" + fence)
