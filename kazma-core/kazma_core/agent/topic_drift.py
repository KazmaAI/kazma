"""Topic-drift detection + prior-tool-chain stubbing for subject soft-reset.

Embedding distance is **fail-open**: if the embedder is unavailable or encode
fails, we never force a shift (regex/heuristic classifiers still apply).

Tool stubbing collapses completed prior-turn tool chains so attention is not
dominated by old multi-step tool payloads after a pivot or finished task.
"""

from __future__ import annotations

import logging
import math
import re
from collections import Counter
from typing import Any

from kazma_core.agent.tool_loop_breaker import ToolOutcome, classify_tool_result
from kazma_core.documents.arabic import fold_for_search, fold_keeping_word_ends
from kazma_core.memory.query_terms import closed_words_apart, content_terms, normalised_word, text_words

__all__ = [
    "cosine_distance",
    "is_interrogative_checkin",
    "semantic_topic_drift",
    "topic_drift_config",
    "stub_prior_tool_chains",
    "should_stub_prior_tools",
]

logger = logging.getLogger(__name__)

_DEFAULT_THRESHOLD = 0.55
_DEFAULT_ENABLED = True
# S2-2: 12 let "what going on?" (15 chars) score as maximally distant from
# the open goal and flip the whole recovery subsystem off. 25 + a content
# word means short contentless text fails OPEN (not drifted) instead.
_MIN_CHARS = 25

# Match the whole question, including an optional reference to the work.
# A named subject after "what happened" still deserves a comparison.
# text_words drops the contraction ending in "what's" and "how's".
_INTERROGATIVE_EN_RE = re.compile(
    r"(?:(?:hi|hey|hello|ok|okay|so|well|and|please|just checking) )*+"
    r"(?:"
    r"what(?:s| is)? (?:going on|happening|happened|was that|went wrong|new|left|next|the latest)"
    r"|what (?:have |has |did )?(?:you|we|it) (?:do|done|finish|finished|complete|completed)"
    r"|where (?:are we(?: at)?|are you|do (?:we|you) stand|did we leave off)"
    r"|how (?:much longer|long)(?: left| to go| (?:until|till) (?:you|we|it) (?:finish|are done|is ready))?"
    r"|how far(?: along)?(?: are (?:we|you))?"
    r"|how(?:s| is| are| did)? (?:(?:it|that|this|you|we|things|the work|the task) )?"
    r"(?:go|going|doing|coming|progressing|moving|getting)(?: along| on)?"
    r"|why (?:did )?(?:it|you|that) (?:stop|fail|pause)"
    r"|(?:can |could |would )?(?:i get |you give me |you send me |you tell me )?"
    r"(?:what(?:s| is)? |is there |are there |have you made )?(?:any |the |a |an )?(?:quick |latest |current |new )?"
    r"(?:status(?: report| update)?|progress|updates?|news|luck|results?|anything new)(?: for me| me)?"
    r"|(?:(?:are|is|have|has|did|will|was) )?(?:(?:we|you|it|that|this) )?(?:still |all |almost )?"
    r"(?:done|ready|finished|complete|completed|running|stuck|working|on it|on track|there yet|there)"
    r"|(?:did|have|has) (?:you|we|it|that) (?:work|go through|get it done|finish(?:ed)?(?: it| that)?)"
    r"|when (?:will|can) (?:it|you|we) (?:finish|be done|be ready)"
    r"|wtf|sup"
    r")(?: (?:on|with|of) (?:it|this|that|the work|the task|the job))?"
    r"(?: (?:yet|now|there|so far|then))?(?: please)?"
)
_CHECK_WORDS = frozenset(
    "ها شنو وش وشو شو ايش ماذا ما كيف شلون وين اين الي ليش لماذا كم هل في شصار خلصت انتهيت تم متي "
    "العمل الشغل المهمه الموضوع الامور الطلب".split()
)
_INTERROGATIVE_AR_RE = re.compile(
    r"(?:(?:و |ف )?(?:ها|هلا|طيب|زين|بشر|يلا|لو سمحت|من فضلك|اذا سمحت) )*+(?:و |ف )?"
    r"(?:شصار|شسر|شفيه|شفيها"
    r"|(?:شنو|وش|وشو|شو|ايش|ماذا|ما) (?:اللي )?(?:صار|حصل|حدث|بقي|باقي)"
    r"|(?:شنو |وش |شو |ايش |ما |شلون |كيف )?(?:اخر )?"
    r"(?:الوضع|الاخبار|شخبار|الجديد|الحال|السالفه|التقدم|التطورات|المستجدات|الشغل|الامور)"
    r"|(?:شلون|كيف) (?:تمشي|ماشي|ماشيه|يسير|تسير|تتقدم|صار)"
    r"|(?:الي )?(?:وين|اين) (?:وصل(?:ت|تي|نا|توا|تم|تو)?|صرت|صرنا)"
    r"|(?:ليش|لماذا) ت?وقف(?:ت|نا)?"
    r"|متي (?:تخلص|نخلص|تنتهي|ينتهي)"
    r"|كم (?:باقي|بقي|تبقي|الوقت)(?: من الوقت)?"
    r"|(?:هل )?(?:في|فيه|هناك|من) (?:اي |شي |شيء )?(?:جديد|يديد|تقدم|تحديثات|تحديث|اخبار|مستجدات)"
    r"|(?:هل )?(?:تم الانتهاء|(?:خلص|انتهي|انهي|انجز|كمل|تم|جاهز)(?:ت|تي|نا|توا|تم|تو)?)"
    r")(?: (?:فيه|عليه|معك|معاك|معاكم))?"
    r"(?: (?:(?:علي|في|من|ب) )?(?:العمل|الشغل|المهمه|الموضوع|الامور|الطلب))?"
    r"(?: (?:ولا )?(?:الحين|الان|بعد|للحين))?(?: لو سمحت| من فضلك)?"
)

# A word that points back at the work: "that one", "did you", "منها", "كتبته".
_POINTS_BACK_EN = re.compile(
    r"\b(?:it|its|they|them|their|this|that|these|those|ones?|others?|else|rest"
    r"|(?:did|have|had|were) (?:you|we)|are you)\b"
)
_POINTS_BACK_AR = re.compile(
    r"هذا|هذي|هذه|هذول|ذاك|ذيك|ذلك|تلك|(?:من|عن|في|علي|بين|مع|عند|ل|ب)(?:ه|ها|هم)"
    r"|\w{3,}(?<!ا)ت|\w{2,}(?<!ا)ت(?:ه|ها|هم)|\w{3,}هم"
)
# What is read of a long message or answer, as for the embedder.
_READ_CHARS = 2000

# Contentless short text fails OPEN — tokens that carry no topic at all.
# Arabic question particles and chat filler are included so "وش؟" never
# reaches the embedder either.
_STOPWORDS = {
    # EN
    "what", "whats", "what's", "why", "how", "where", "when", "who", "whose",
    "which", "wtf", "sup", "status", "progress", "update", "going", "on",
    "happened", "is", "are", "was", "were", "the", "a", "an", "it", "this",
    "that", "now", "please", "just", "with", "and", "or", "so", "ok", "okay",
    # AR (bidi: particles, not content)
    "شنو", "وش", "وشو", "ايش", "ليش", "شفيه", "شفيها", "وين", "متي",
    "شلون", "شصار", "شسر", "شو", "هذا", "هذي", "في", "من", "علي", "عن",
    "هل", "لا", "نعم", "يلا", "زين", "كمل", "اكمم", "مو",
}


def is_interrogative_checkin(text: str) -> bool:
    """True when *text* is an interrogative check-in on prior work (EN/AR).

    "what going on?", "status?", "شنو صار؟" — a contentless question about
    the current work can never be classified as a topic shift.
    """
    folded = fold_for_search(text or "")
    phrase = " ".join(text_words(closed_words_apart(folded, _CHECK_WORDS)))
    return bool(_INTERROGATIVE_EN_RE.fullmatch(phrase) or _INTERROGATIVE_AR_RE.fullmatch(phrase))


def _same_word(a: str, b: str) -> bool:
    """One word in two forms: "test" and "tests", "move" and "moved", "سيارة" and "سيارات"."""
    alike = next((i for i, (x, y) in enumerate(zip(a, b, strict=False)) if x != y), min(len(a), len(b)))
    shorter = min(len(a), len(b))
    return alike >= 3 and alike == shorter or alike >= max(4, shorter - 2)


def _asks_about_the_work(text: str, work: str) -> bool:
    """A question that points back, or that names a word of the work (its
    goal and the last answer). Read as a new subject it would lose the tool
    results it asks about; a new subject read as the work only keeps them."""
    from kazma_core.memory.own_words import _QUESTION_WORDS_AR, _QUESTION_WORDS_EN
    from kazma_core.memory.question_shape import ends_in_question

    written = text_words(fold_keeping_word_ends(text[:_READ_CHARS]))
    words = [fold_for_search(word) for word in written]
    if not (ends_in_question(text) or (_QUESTION_WORDS_EN | _QUESTION_WORDS_AR).intersection(words[:2])):
        return False
    if _POINTS_BACK_EN.search(" ".join(words)):
        return True
    # A noun with its article ("البيت") is no "you did" ("نقلت").
    if any(_POINTS_BACK_AR.fullmatch(w) for w, word in zip(written, words, strict=True) if normalised_word(word) == word):
        return True
    known: dict[str, list[str]] = {}  # by the first three letters, which two forms share
    for word in content_terms(work):
        known.setdefault(word[:3], []).append(word)
    return any(_same_word(a, b) for a in content_terms(text[:_READ_CHARS]) for b in known.get(a[:3], ()))


def _has_content_word(text: str) -> bool:
    """≥1 alphabetic token outside the stopword list (EN + AR)."""
    return any(len(word) >= 2 and word not in _STOPWORDS for word in text_words(fold_for_search(text)))


def topic_drift_config() -> dict[str, Any]:
    """Live-read ConfigStore/env defaults for embedding topic drift.

    Keys (flat ConfigStore):
      ``agent.topic_drift.enabled`` (bool, default True)
      ``agent.topic_drift.threshold`` (float, default 0.55) — cosine *distance*
        (1 - similarity); higher = only flag more dissimilar pairs.
    """
    enabled = _DEFAULT_ENABLED
    threshold = _DEFAULT_THRESHOLD
    try:
        from kazma_core.config_store import get_config_store

        store = get_config_store()
        raw_en = store.get("agent.topic_drift.enabled", None)
        if raw_en is not None:
            if isinstance(raw_en, str):
                enabled = raw_en.strip().lower() in ("1", "true", "yes", "on")
            else:
                enabled = bool(raw_en)
        raw_th = store.get("agent.topic_drift.threshold", None)
        if raw_th is not None:
            threshold = float(raw_th)
    except Exception:
        pass
    try:
        threshold = max(0.05, min(0.95, float(threshold)))
    except (TypeError, ValueError):
        threshold = _DEFAULT_THRESHOLD
    return {"enabled": bool(enabled), "threshold": threshold}


def cosine_distance(a: list[float] | tuple[float, ...], b: list[float] | tuple[float, ...]) -> float | None:
    """Return cosine distance ``1 - cos_sim`` in ``[0, 2]``, or None if undefined."""
    if not a or not b or len(a) != len(b):
        return None
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b, strict=False):
        fx = float(x)
        fy = float(y)
        dot += fx * fy
        na += fx * fx
        nb += fy * fy
    if na <= 0.0 or nb <= 0.0:
        return None
    sim = dot / (math.sqrt(na) * math.sqrt(nb))
    # Clamp numerical noise
    if sim > 1.0:
        sim = 1.0
    elif sim < -1.0:
        sim = -1.0
    return 1.0 - sim


def semantic_topic_drift(
    current: str,
    reference: str,
    *,
    threshold: float | None = None,
    enabled: bool | None = None,
    said: str = "",
) -> bool:
    """True when embedding distance between *current* and *reference* ≥ θ.

    *said*: the last answer, whose words a question may take up.
    Fail-open: returns False on any error, missing embedder, or short text.
    """
    cfg = topic_drift_config()
    if enabled is None:
        enabled = bool(cfg["enabled"])
    if not enabled:
        return False
    if threshold is None:
        threshold = float(cfg["threshold"])

    cur = (current or "").strip()
    ref = (reference or "").strip()
    if len(cur) < _MIN_CHARS or len(ref) < _MIN_CHARS:
        return False
    # Identical / near-identical text is never a shift
    if cur.lower() == ref.lower():
        return False
    # S2-2 hard gates — BEFORE the embedder, so a mocked/maximum-distance
    # embedder cannot classify a check-in as a pivot:
    #   1. An interrogative check-in ("what going on?", "شنو صار؟") is
    #      categorically not a topic change.
    #   2. Short contentless text (no content word outside the stopword
    #      list) fails OPEN — it cannot be scored as distant.
    if is_interrogative_checkin(cur):
        return False
    if not _has_content_word(cur):
        return False
    if _asks_about_the_work(cur, f"{ref[:_READ_CHARS]} {said[:_READ_CHARS]}"):
        return False

    try:
        from kazma_core.memory.embedder import get_embedder, scaled_cosine_distance

        emb = get_embedder()
        if emb is None or not getattr(emb, "loaded", True):
            return False  # a local model that is still loading after a start: the message doesn't wait for it
        # The threshold is on bge-m3's scale (0.55 was set on it); a model
        # whose unrelated texts sit closer together reads it on its own
        # (2026-12: the Light model at 0.55 never found a shift on the
        # benchmark's messages; at 0.55 on its scale it finds them about as
        # often as bge-m3 does). Inside the fail-open block, as every error.
        threshold = scaled_cosine_distance(threshold)
        # Prefer batch when available (one round-trip for remote providers)
        if hasattr(emb, "encode_batch"):
            try:
                vecs = emb.encode_batch([cur[:2000], ref[:2000]])
                if not vecs or len(vecs) < 2:
                    return False
                va, vb = vecs[0], vecs[1]
            except Exception:
                va = emb.encode(cur[:2000])
                vb = emb.encode(ref[:2000])
        else:
            va = emb.encode(cur[:2000])
            vb = emb.encode(ref[:2000])
        dist = cosine_distance(va, vb)
        if dist is None:
            return False
        drifted = dist >= float(threshold)
        if drifted:
            logger.info(
                "[topic_drift] semantic shift dist=%.3f threshold=%.3f",
                dist,
                threshold,
            )
            logger.debug(
                "[topic_drift] shift detail cur=%r ref=%r",
                cur[:60],
                ref[:60],
            )
        else:
            logger.debug(
                "[topic_drift] no shift dist=%.3f threshold=%.3f",
                dist,
                threshold,
            )
        return drifted
    except Exception:
        logger.debug("[topic_drift] embed check failed (fail-open)", exc_info=True)
        return False


def should_stub_prior_tools(
    *,
    intent_mode: str = "",
    prev_task_status: str = "",
) -> bool:
    """Whether completed/prior tool chains should be stubbed for this turn.

    S2-1: both explicit AND inferred shifts stub (the point is attention
    hygiene, not recall policy) — but on ``shift_inferred`` the caller passes
    ``keep_assistant_prose=True`` so a misread pivot cannot erase the very
    assistant prose the user is asking about.
    """
    mode = (intent_mode or "").strip().lower()
    status = (prev_task_status or "").strip().lower()
    if mode == "continue":
        return False
    if mode in ("shift", "shift_explicit", "shift_inferred"):
        return True
    if status in ("completed", "superseded", "abandoned") and mode not in ("continue",):
        return True
    return False


def _result_status(result: dict[str, Any]) -> str:
    """Prefer the receipt. Older tool messages may carry only prose."""
    if result.get("effect_uncertain"):
        return "unknown"
    if any(result.get(flag) for flag in ("refused", "known_effect_error", "not_run")):
        return "err"
    explicit = result.get("outcome") or result.get("tool_outcome")
    status = result.get("status")
    if result.get("is_error") is True or status in ("error", "failed"):
        return "err"
    if explicit:
        if explicit not in tuple(ToolOutcome):
            return "unknown"
        outcome = classify_tool_result(result)
        if outcome == ToolOutcome.EMPTY:  # a search that ran and found nothing
            return "ok" if result.get("is_error") is False else "unknown"
        return "ok" if outcome == ToolOutcome.OK else "err"
    if status:
        return "ok" if status in ("success", "ok") else "unknown"
    if result.get("is_error") is False:
        return "ok"

    # The breaker's default for plain text is OK. That is not a receipt.
    from kazma_core.agent.tool_registry import _json_reports_failure
    from kazma_core.safety.prompt_fence import outside_fences

    body = outside_fences(result.get("content")).strip()
    if classify_tool_result(result) not in (ToolOutcome.OK, ToolOutcome.EMPTY):
        return "err"
    if body.startswith("⚠") or _json_reports_failure(body):
        return "err"
    # An error label or a failure verb, never a mention like "Error count: 0".
    if re.match(r"(?:(?:error|failure|خطا)(?: *:|$)|(?:failed|فشل|فشلت|تعذر)\b)", fold_for_search(body)):
        return "err"
    return "unknown"


def stub_prior_tool_chains(
    messages: list[dict[str, Any]] | None,
    *,
    keep_last_n_user_turns: int = 1,
    keep_assistant_prose: bool = False,
    receipts: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Collapse tool chains that belong to *prior* user turns into short stubs.

    The last ``keep_last_n_user_turns`` user segments keep full tool fidelity
    (needed if the newest turn already has partial tools — rare at turn entry).
    Earlier assistant ``tool_calls`` + matching ``tool`` results become a single
    plain assistant line with counts of known successes, errors and unknowns.

    ``keep_assistant_prose=True`` (S2-1, ``shift_inferred``): assistant
    message text is kept IN FULL — only the tool payloads collapse. The
    2026-08-30 incident lost 8 tweet drafts because prior assistant prose was
    reduced to a 200-char head on a misread pivot; a misread must not be able
    to erase the thing being asked about.

    *receipts*: the recorded results by call id (``tool_results`` of the
    state). A tool message itself holds only the words; its record says
    whether the call worked. An id used again counts only for its own words.

    Always re-sanitizes chains so OpenAI tool-message pairing stays valid.
    """
    if not messages:
        return []

    msgs = [dict(m) if isinstance(m, dict) else m for m in messages]

    # Indices of user messages that demarcate turns
    user_idxs = [
        i
        for i, m in enumerate(msgs)
        if isinstance(m, dict) and m.get("role") == "user"
    ]
    if not user_idxs:
        return msgs

    # Protect messages from the start of the Nth-last user turn to the end
    protect_from = user_idxs[-keep_last_n_user_turns] if keep_last_n_user_turns > 0 else len(msgs)

    out: list[dict[str, Any]] = []
    i = 0
    stubbed = 0
    while i < len(msgs):
        m = msgs[i]
        if not isinstance(m, dict):
            out.append(m)
            i += 1
            continue

        # Inside protected (recent) window — keep as-is
        if i >= protect_from:
            out.append(m)
            i += 1
            continue

        role = m.get("role")
        if role == "assistant" and m.get("tool_calls"):
            names: list[str] = []
            for tc in m.get("tool_calls") or []:
                if not isinstance(tc, dict):
                    continue
                fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                name = (fn or {}).get("name") or tc.get("name") or "tool"
                names.append(str(name))
            # Consume following tool responses belonging to this call set
            tc_ids = Counter(tc.get("id") for tc in m["tool_calls"] if isinstance(tc, dict))
            results: dict[str, str] = {}
            j = i + 1
            while j < len(msgs) and j < protect_from:
                nxt = msgs[j]
                if not isinstance(nxt, dict) or nxt.get("role") != "tool":
                    break
                tid = nxt.get("tool_call_id") or ""
                if tid and tc_ids[tid] == 1:
                    kept = (receipts or {}).get(tid)
                    same = isinstance(kept, dict) and kept.get("content") == nxt.get("content")
                    status = _result_status(kept if same else nxt)
                    results[tid] = status if results.get(tid, status) == status else "unknown"
                j += 1
            label = ", ".join(names) if names else "tools"
            counts = Counter(results.values())
            counts["unknown"] += len(names) - len(results)
            status_bit = ", ".join(f"{counts[k]} {k}" for k in ("ok", "err", "unknown") if counts[k])
            prior_text = m.get("content")
            if keep_assistant_prose and isinstance(prior_text, str) and prior_text.strip():
                # S2-1 inferred-shift path: keep the FULL assistant prose,
                # only the tool payloads collapse.
                content = (
                    f"{prior_text.strip()}\n"
                    f"[Earlier tool runs collapsed: {label} — {status_bit}]"
                )
            elif isinstance(prior_text, str) and prior_text.strip():
                # Keep a short slice of assistant narrative if any
                head = prior_text.strip()[:200]
                content = f"{head}\n[Executed tools: {label} — {status_bit}]"
            else:
                content = f"[Executed tools: {label} — {status_bit}]"
            out.append({"role": "assistant", "content": content})
            stubbed += 1
            i = j
            continue

        if role == "tool":
            # Orphan tool before protect window (no matching assistant kept) — drop
            stubbed += 1
            i += 1
            continue

        out.append(m)
        i += 1

    if stubbed:
        logger.info(
            "[topic_drift] stubbed %d prior tool-chain segments (%d → %d msgs)",
            stubbed,
            len(msgs),
            len(out),
        )
    try:
        from kazma_core.agent.graph_builder import sanitize_tool_chains

        return sanitize_tool_chains(out)
    except Exception:
        return out
