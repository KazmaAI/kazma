"""Research intent detection + soft multi-source guardrails + R4 routing.

Prevents the shallow attractor: one ``web_search`` + snippet summary when
the user asked for thorough research. Used by the supervisor graph and
product-knowledge protocol.

R4 routing:
  * ``deep_research_route_hint`` — first-turn system hint for deep intent
  * ``should_prefer_pipeline`` — if deep intent but model is multi-hopping
    without ``run_research_pipeline``, nudge once toward the pipeline tool
"""

from __future__ import annotations

import json
import os
import re
from typing import Any

__all__ = [
    "RESEARCH_PROTOCOL",
    "is_deep_research_intent",
    "is_research_intent",
    "soft_min_sources",
    "should_nudge_more_sources",
    "deep_research_route_hint",
    "should_prefer_pipeline",
    "turn_sources",
    "extract_topic_hint",
    "has_extractable_topic",
    "research_on_here",
]

# Injected into product knowledge / tool guidance.
RESEARCH_PROTOCOL = """
### Research protocol (follow when the user asks to research / investigate / report)
1. Open with a short ```plan (3–7 steps) when you will use tools. Close the fence on its own line; never glue the answer onto ```.
2. Run **≥2 distinct** `web_search` queries (different angles), not one query only.
3. Read **≥2 full sources** via `read_url`. Follow the next offset for long pages.
4. Use `read_url_to_file` only when asked for a saved file, and `digest_research_file` on a saved page before writing conclusions.
5. For documentation roots: `crawl_site` or `knowledge_ingest_site` / `knowledge_search`.
6. For comprehensive papers / "deep research": call `run_research_pipeline` (or `/research deep …`).
7. Final answer: structured sections + **URL citations**. Never claim thorough research from titles/snippets alone.
Casual factual Q&A may use a single search.
""".strip()

# Report-shaped phrases carry an on/about tail: "reproduce a full report"
# (render your findings) is NOT a research ask, while "a full report on X"
# is (2026-09-04: the bare "full report" alternative auto-dispatched the
# web pipeline on a local file-audit instruction).
_DEEP_RE = re.compile(
    r"("
    r"deep\s*research|research\s+thorough\w*|thoroughly\s+research|"
    r"comprehensive\s+(report|paper)\s+(on|about)|"
    r"comprehensive\s+(research|analysis)|"
    r"full\s+report\s+(on|about)|research\s+paper|in[- ]depth|"
    r"write\s+a\s+(report|paper)\s+(on|about)|investigate\s+deeply|"
    r"/research\s+deep|"
    # Arabic, Gulf and MSA (review of b8814f3ce, M2: "ابحث بعمق في ..." was
    # general chat): "بعمق" (in depth), "بحث معمّق / شامل / مفصّل", "تقرير
    # شامل عن", "دراسة شاملة عن".
    r"بعمق|بحث[اً]*\s+(?:معمّ?ق[اً]*|شامل[اً]*|مفصّ?ل[اً]*)|"
    r"تقرير[اً]*\s+(?:شامل[اً]*|مفصّ?ل[اً]*|كامل[اً]*)\s+(?:عن|حول)|"
    r"دراسة\s+(?:شاملة|معمّ?قة)\s+(?:عن|حول)"
    r")",
    re.I,
)

# Non-deep research as an *ask* at the start of the utterance, not a
# mention in product copy ("runs research", "research on demand"). Arabic
# beside English (M2): "ابحث / ابحثي في ..." (MSA), "دوّر لي على ...",
# "شوف لي ..." (Gulf), "تحرّى عن ...", "استقصِ ...", after an optional "من
# فضلك / لو سمحت / ممكن / تقدر".
_EN_POLITE = r"(?:(?:can|could)\s+you\s+)?(?:please\s+)?"
_AR_POLITE = r"(?:(?:من\s+فضلك|لو\s+سمحت|ممكن|تقدر|أبي|ابي|أبغى|ابغى)\s+)?"
# "Research solar panels thoroughly": the depth word stands behind the
# subject. The message opens with the request, the word closes it, and the
# subject between them is no question, no order and nothing that itself
# explains ("research how to clean a carpet thoroughly", "find a video that
# explains it in detail").
_DEPTH_BEHIND = re.compile(
    r"^(?:\d+[.)]\s*)?(?:(?:hi|hello|hey|kazma|هلا|مرحبا|كاظم\w|السلام\s+عليكم)\b[\s,،!.]*){0,3}"
    r"(?:(?:i\s+(?:want|need)\s+you\s+to|i['’]d\s+like\s+you\s+to|[اأ]بيك|[اأ]بغاك|[اأ]ريدك)\s+)?"
    r"(?:" + _EN_POLITE + r"research|" + _AR_POLITE + r"(?:[اإأ]بحث(?:ي|وا)?|تبحث(?:ي|ين|ون)?))"
    r"(?:\s+(?!(?:how|why|whether|ways?|that|which|who|not?|without|explain\w*|read|check"
    r"|ليس|غير|مو|مب|مش|بدون|بلا|كيف\w*|ليش|لماذا|طرق|اللي|الذي|التي|[يت]شرح\w*|شرح|و?[اأ]?قر[اأ]\w*|فيديو|مقطع|كتاب|مقال\w*|دورة|وصفة)\b)"
    r"[^\s.!?؟]+){0,14}?"
    r"(?P<depth>\s+(?:thoroughly|in[- ]depth|بعمق|بالتفصيل))"
    r"(?=\s*(?:$|[.,!?؟،])|\s+(?:and|then|please|for|before|so|ثم)\s|\s+و(?:[اأ]?كتب|[اأ]?عط|لخص|سو|[اأ]رسل))", re.I,
)
_DETAIL_FIRST = re.compile(r"^" + _AR_POLITE + r"(?:[اإأ]بحث(?:ي|وا)?|تبحث(?:ي|ين|ون)?)(?:\s+لي)?\s+بالتفصيل\b")
# Words that ask for no research: "don't research thoroughly", a question
# about research, "breathe deeply", "I researched it deeply yesterday".
_NOT_AN_ASK = re.compile(
    r"\b(?:don['’]?t|do\s+not|no\s+need\s+(?:to|for))\s+(?:(?:do|start|run|any|an?|the)\s+){0,2}"
    r"(?:thoroughly\s+|in[- ]depth\s+|deep\s*)?research\b(?:(?:\s+[^\s.!?؟،,]+){0,8}?\s+(?:thorough\w*|in[- ]depth))?"
    r"|^how\s+(?:do(?:es)?|did|is|are)\s+(?:(?:an?|do|the|this|you|your|kazma(?:['’]s)?)\s+){0,2}"
    r"(?:in[- ]depth\s+|deep\s*)?research\b(?:\s+(?:thorough\w*|in[- ]depth))?"
    r"|^what(?:['’]s|\s+(?:is|are))\s+(?:an?\s+|the\s+)?(?:deep\s*research|in[- ]depth\s+research|research\s+papers?)\b"
    r"|^كيف\s+[اأتين]بحث\w*(?:\s+[^\s.!?؟،]+){0,4}?\s+بعمق"
    r"|(?<!\S)لا\s+تبحث\w*(?:\s+[^\s.!?؟،]+){0,6}?\s+بعمق"
    r"|(?<!\S)(?:تنفس\w*|فكر\w*|ت[اأ]ثر\w*|نمت|بحث(?:ت|نا)\w*)\s+بعمق", re.I,
)
_RESEARCH_ASK_RE = re.compile(
    r"(?is)\A" + _EN_POLITE + r"(?:research|investigate|look\s+up|find\s+out)\b"
    r"|\b(?:what\s+do\s+sources|survey|literature|compare\s+vendors|"
    r"market\s+analysis)\b"
    r"|\A" + _AR_POLITE + r"(?:[اإأ]?بحث\w*|تبحث\w*|دوّ?ر\s+(?:لي\s+)?(?:على|عن)|"
    r"شوف\s+لي|تحرّ?[ىي]\s+عن|استقص\w*)(?:\s|$)",
)


def _opening_window(text: str) -> str:
    """First-line / first-ask slice. Mentions deeper in a paste are ignored."""
    t = (text or "").strip()
    if not t:
        return ""
    first = t.split("\n", 1)[0].strip()
    if len(first) <= 220:
        return first
    return t[:180]

_ACQUIRE_TOOLS = frozenset(
    {
        "read_url",
        "read_url_to_file",
        "crawl_site",
        "crawl_page",
        "digest_research_file",
        "list_research_chunks",
        "read_research_chunk",
        "summarize_research_file",
        "run_research_pipeline",
        "synthesize_from_digests",
        "knowledge_ingest_url",
        "knowledge_ingest_site",
    }
)

_PIPELINE_TOOLS = frozenset({"run_research_pipeline"})

_MANUAL_RESEARCH_TOOLS = frozenset(
    {
        "web_search",
        "web_search_duckduckgo",
        "read_url",
        "read_url_to_file",
        "crawl_site",
        "crawl_page",
        "digest_research_file",
        "synthesize_from_digests",
    }
)

# Strip common deep-research prefixes so remaining text is a usable topic.
_TOPIC_STRIP = re.compile(
    r"^" + _EN_POLITE + r"("
    r"deep\s*research(\s+on)?|"
    r"research\s+thoroughly(?:\s+on\b)?|"
    r"thoroughly\s+research(?:\s+on\b)?|"
    r"write\s+a\s+((comprehensive|full)\s+)?(report|paper)\s+(on|about)|"
    r"full\s+report\s+(on|about)|"
    r"comprehensive\s+(report|research|paper|analysis)\s+(on|about)|"
    r"in[- ]depth\s+(research|analysis)\s+(on|about)|"
    r"research(?:\s+on\b)?|investigate(\s+(on|about))?"
    r"|\s*/research(\s+deep)?\s*"
    # Arabic (M2): "ابحث (بعمق) في / عن / حول", "بحث معمّق عن", "دوّر لي على".
    r"|بحث[اً]*\s+(?:معمّ?ق[اً]*|شامل[اً]*|مفصّ?ل[اً]*)(?:\s+(?:في|عن|حول))?"
    r"|" + _AR_POLITE + r"(?:[اإأ]?بحث\w*|تبحث\w*)(?:\s+لي\b)?"
    r"(?:\s+(?:بعمق|بالتفصيل)\b)?(?:\s+(?:في|عن|حول)\b)?"
    r"|دوّ?ر\s+(?:لي\s+)?(?:على|عن)"
    r")\s*[:\-]?\s*",
    re.I,
)


def is_deep_research_intent(text: str) -> bool:
    """True when the user is *asking* for deep research, not mentioning it.

    Intent execute auto-starts ``start_deep_research`` at confidence 0.86.
    A pasted Telegram reminder that listed "deep research on demand" as a
    product bullet was treated as that ask (2026-09-02) and burned a real
    8-source pipeline on the alert text. Only the opening ask (or an
    explicit ``/research`` line) counts.
    """
    t = (text or "").strip()
    if not t:
        return False
    if re.search(r"(?m)^[^\S\n]*/research(\s+deep)?\b", t, re.I):  # its own line: linear
        return True
    opening = _NOT_AN_ASK.sub(" ", _opening_window(t))
    return any(rule.search(opening) for rule in (_DEEP_RE, _DEPTH_BEHIND, _DETAIL_FIRST))


def is_research_intent(text: str) -> bool:
    if not text:
        return False
    if is_deep_research_intent(text):
        return True
    return bool(_RESEARCH_ASK_RE.search(_opening_window(text)))


def soft_min_sources() -> int:
    raw = (os.environ.get("KAZMA_RESEARCH_MIN_SOURCES") or "2").strip()
    try:
        return max(1, min(8, int(raw)))
    except ValueError:
        return 2


def _stripped_topic(text: str) -> str:
    """*text* without the words that ask for research (its first line's depth
    word too), on one line; *text* itself when it doesn't open with them."""
    text, _, more = text.strip().partition("\n")
    behind = _DEPTH_BEHIND.match(text)
    kept = text[:behind.start("depth")] + text[behind.end("depth"):] if behind else text
    text, kept = (re.sub(r"\s+", " ", f"{part} {more}").strip() for part in (text, kept))
    topic, stripped = _TOPIC_STRIP.subn("", kept)
    return (topic if stripped else text).strip(" .,:;-!?؟")


def extract_topic_hint(text: str) -> str:
    """Best-effort topic string for deep research (not a full NLP parser)."""
    t = (text or "").strip()
    if not t:
        return ""
    # Drop trailing polite fluff
    t = re.sub(r"\s+", " ", t)
    cleaned = _stripped_topic(text)
    return cleaned[:300] if cleaned else t[:300]


def has_extractable_topic(text: str) -> bool:
    """True when a research prefix was actually STRIPPED — the hint is a
    subject, not the instruction echoed back.

    ``extract_topic_hint`` falls back to the raw message when nothing
    strips. Feeding that to the web pipeline researches the command string
    itself (2026-09-04: "finish the two unread files then reproduce a full
    report" started a real 8-source session on its own instruction text).
    The execute auto-dispatch must not fire without an honest subject.
    """
    t = re.sub(r"\s+", " ", (text or "").strip())
    if not t:
        return False
    stripped = _stripped_topic(text)
    return bool(stripped) and stripped != t.strip(" .,:;-!?؟")


def research_on_here() -> bool:
    """Whether the person of the work bound now may have research done
    (Spaces S2-11: their Research feature; True where no rule applies).
    Unreadable grants: False -- nothing pushes research then. Blocking (one
    identity read): call it off the loop."""
    from kazma_core.spaces import features
    from kazma_core.spaces.identity import IdentityUnavailable

    try:
        grants = features.grants_here()
    except IdentityUnavailable:
        return False
    return grants is None or grants.has("research")


def deep_research_route_hint(user_text: str, *, research_on: bool) -> str | None:
    """First-turn system hint when the user asked for deep/comprehensive research.

    Soft routing (default): prefer ``run_research_pipeline`` over ad-hoc search.
    Disable with ``KAZMA_RESEARCH_ROUTE=0``. Nothing when *research_on* is
    False -- the person's Research is off, or the pipeline tool is not
    offered this turn: its "fall back to manual multi-hop" was exactly the
    stand-in the feature-off note forbids (review of b8814f3ce, M3).
    """
    if not research_on:
        return None
    mode = (os.environ.get("KAZMA_RESEARCH_ROUTE") or "soft").strip().lower()
    if mode in ("0", "off", "false", "no"):
        return None
    if not is_deep_research_intent(user_text):
        return None
    topic = extract_topic_hint(user_text)
    topic_line = f' Topic hint: "{topic}".' if topic else ""
    return (
        "DEEP RESEARCH ROUTE (R4): The user asked for deep/comprehensive research."
        f"{topic_line} "
        "Prefer calling the tool `run_research_pipeline` once with "
        f'topic="{topic or "…"}" and depth="deep" (max_sources=8) instead of '
        "manually chaining many web_search/read_url calls. "
        "After it returns, summarize the executive extract and cite the report path. "
        "Only fall back to manual multi-hop if the pipeline tool is unavailable or errors."
    )


def should_prefer_pipeline(
    messages: list[dict[str, Any]],
    tool_names_this_turn: list[str],
    *,
    research_on: bool,
    already_nudged: bool = False,
) -> str | None:
    """If deep intent and model multi-hops without pipeline, nudge once.
    Nothing when the person's Research is off (*research_on*, M3)."""
    if already_nudged or not research_on:
        return None
    mode = (os.environ.get("KAZMA_RESEARCH_ROUTE") or "soft").strip().lower()
    if mode in ("0", "off", "false", "no"):
        return None
    user = _last_user_text(messages)
    if not is_deep_research_intent(user):
        return None
    names = [str(n or "").lower() for n in (tool_names_this_turn or [])]
    if any(n in _PIPELINE_TOOLS for n in names):
        return None
    # Nudge when they already started manual research path
    manual = sum(1 for n in names if n in _MANUAL_RESEARCH_TOOLS)
    if manual < 1:
        return None
    topic = extract_topic_hint(user)
    return (
        "DEEP RESEARCH ROUTE: You started manual web tools for a deep-research request. "
        "Switch to `run_research_pipeline` "
        f'(topic="{topic or "…"}", depth="deep") for multi-query search, rank, '
        "acquire, digests, synthesis, gap fill, and a scored report — then answer from "
        "its summary. Do not finalize from snippets alone."
    )


def _last_user_text(messages: list[dict[str, Any]]) -> str:
    from kazma_core.agent.plan_fence import latest_person_text

    return latest_person_text(messages)


def turn_sources(turn: list[dict[str, Any]], results: list[dict[str, Any]]) -> list[str]:
    """The tools of this turn's calls. A page counts once, however many windows of it were read or which tool read
    it, its saved copy too; a failed read is no source."""
    failed = {result.get("tool_call_id") for result in results if result.get("is_error")}
    texts = {result.get("tool_call_id"): str(result.get("content") or "") for result in results}
    copies: dict[str, str] = {}  # saved file -> the page it came from
    sources: dict[tuple[bool, str], str] = {}
    for call in (call for message in turn for call in message.get("tool_calls") or []):
        function = call.get("function") or {}
        name, page = str(function.get("name") or ""), call.get("id")
        if page in failed and (name in _ACQUIRE_TOOLS or name == "knowledge_search"):
            continue
        if name in _ACQUIRE_TOOLS:
            try:
                args = json.loads(function.get("arguments") or "{}")
                page = args.get("url") or args.get("start_url") or args.get("path") or page
            except (AttributeError, TypeError, ValueError):
                pass  # it counts as a call of its own
        page = str(page).partition("#")[0].rstrip("/")
        page = copies.get(page, page)
        if name == "read_url_to_file" and (copy := re.search(r"→ `([^`]+)`", texts.get(call.get("id"), ""))):
            copies[copy[1]] = page
        sources[name == "crawl_site", page] = name
    return list(sources.values())


def should_nudge_more_sources(
    messages: list[dict[str, Any]],
    tool_names_this_turn: list[str],
    *,
    research_on: bool,
    already_nudged: bool = False,
) -> str | None:
    """Return a system nudge string if research is too shallow, else None.
    Nothing when the person's Research is off (*research_on*, M3): more
    sources by hand is the stand-in the feature-off note forbids."""
    if already_nudged or not research_on:
        return None
    user = _last_user_text(messages)
    if not is_research_intent(user):
        return None
    # Default: only deep-worded requests get the soft min-sources gate.
    mode = (os.environ.get("KAZMA_RESEARCH_SOFT_NUDGE") or "deep").strip().lower()
    if mode in ("0", "off", "false", "no"):
        return None
    if mode == "deep" and not is_deep_research_intent(user):
        return None

    names = [str(n or "").lower() for n in tool_names_this_turn]
    if not names:
        return None
    # Pipeline already covers multi-source acquisition — no acquire nudge.
    if any(n in _PIPELINE_TOOLS for n in names):
        return None
    acquire = sum(1 for n in names if n in _ACQUIRE_TOOLS)
    # Knowledge returns matching passages, not a full source per lookup.
    searches = sum(1 for n in names if n in ("web_search", "web_search_duckduckgo", "knowledge_search"))
    min_src = soft_min_sources()

    if acquire >= min_src:
        return None
    if searches == 0 and acquire == 0:
        return None
    # Search without enough full-source acquires
    if acquire < min_src:
        return (
            "RESEARCH DEPTH: You have not acquired enough full sources yet "
            f"(need ≥{min_src} full sources via read_url or a crawl). "
            "Do **not** write the final comprehensive answer from search snippets alone. "
            "Prefer `run_research_pipeline` for deep requests, or use `read_url` on primary "
            "pages now, then answer with citations."
        )
    return None
