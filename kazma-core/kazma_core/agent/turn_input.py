"""Build agent turn input with checkpointer + session continuity.

Both the gateway and Web SSE paths previously diverged:

* Gateway restored full checkpoint history (including tool chains)
* SSE rebuilt from SessionManager text-only projection and overwrote
  the checkpointer (no ``add_messages`` reducer on SupervisorState)

That caused post-HITL "amnesia" on Web and any path that forgot restore.

After a **server restart**, the checkpointer can be thinner than the UI
session (or empty) while SessionStore still has the full chat — using only
the checkpoint then makes "Proceed" look like a blank conversation.

Use :func:`build_turn_messages` for every new user turn.
"""

from __future__ import annotations

import logging
import re
from contextvars import ContextVar, Token
from typing import Any

from kazma_core.turn_notes import note_kind, opens_with, strip_turn_notes

__all__ = [
    "build_turn_messages",
    "same_user_turn",
    "load_checkpoint_messages",
    "contentful_turn_count",
    "normalize_history_messages",
    "is_short_continuation",
    "is_explicit_topic_shift",
    "is_memory_store_intent",
    "is_memory_graph_cleanup_intent",
    "is_multi_part_memory_work",
    "is_bulk_document_message",
    "extract_store_focus_query",
    "latest_turn_priority_note",
    "classify_turn_intent",
    "prior_substantive_user_texts",
    "stub_prior_tool_chains",
    "should_stub_prior_tools",
    "semantic_topic_drift",
    # Explicit working memory + deterministic pruning
    "WORKING_MEMORY_MARKER",
    "AUDIT_ONLY_CONSTRAINTS",
    "AUDIT_ONLY_ALLOWLIST",
    "audit_only_allowlist",
    "WRITE_EXECUTE_TOOL_NAMES",
    "parse_hard_constraints",
    "extract_active_attachments",
    "extract_latest_user_text",
    "count_latest_user_pictures",
    "format_working_memory_anchor",
    "filter_tools_for_constraints",
    "is_tool_allowed_under_constraints",
    "trim_messages_deterministic",
    "resolve_trim_token_budget",
    "build_turn_working_memory",
    "set_active_turn_context",
    "reset_active_turn_context",
    "get_active_turn_context",
    "should_suppress_memory_recall",
    "should_quarantine_documents_search",
    "filter_file_search_path",
    "bind_scratchpad_thread",
    "reset_scratchpad_thread",
    "apply_scratchpad_write",
    "drain_scratchpad_writes",
]

logger = logging.getLogger(__name__)

def _paths_data_dir():
    """``paths.data_dir()``, imported lazily.

    Lazy because ``data_dir()`` reads ``KAZMA_DATA_DIR`` from the
    environment; binding it at module import would freeze whatever was
    set when the first importer happened to load this module.
    """
    from kazma_core.paths import data_dir

    return data_dir()


# Short follow-ups that inherit the prior task (same-session continuity).
_CONTINUATION_PHRASES = frozenset(
    {
        "try now",
        "try again",
        "go",
        "go ahead",
        "do it",
        "yes",
        "yep",
        "ok",
        "okay",
        "same",
        "again",
        "finish",
        "finish it",
        "pick up",
    }
)

#: Answers an offer too ("Yes please."): goes on only as the bare word, and never once the task is over.
_BARE_ASSENT = frozenset({"go", "yes", "yep", "ok", "okay", "same", "again"})

# Vowel marks (harakat, shadda, sukun, superscript alef) and the tatweel.
_ARABIC_MARKS_RE = re.compile("[\u064b-\u065f\u0670\u0640]")
_COURTESY = r"(?:please|kindly|لو سمحتي?|من فضلك|رجاءا?|فضلا|تكفى|تكفين)"
_POLITE_OPEN = re.compile(rf"^{_COURTESY}[,،]? ")
_POLITE_END = re.compile(rf"[,،]? {_COURTESY}$")
_ASSENT = re.compile(
    r"^(?:yes|yeah|yep|ok|okay|sure|great|good|perfect|alright|done|approved|thanks"
    r"|نعم|[أا]يوه?|[إا]يه?|[أا]وكي?|تمام|يلا|طيب|زين|حسنا|ماشي|خلاص|موافق|[أا]كيد|شكرا)[,،.!]* (?=\w)"
)
_CONTINUE_EN = re.compile(r"(proceed|continue|resume|retry|go on|carry on|keep going)\b(.*)")
# What follows the word when it is talked about or a new wish starts.
_NOT_ONWARD = re.compile(
    r"[^\w]*(?:is|was|are|means?|does|vs|versus|or|but)\b"
    r"| and (?!(?:finish|complete|do the rest|don't stop|do not stop|let me know|(?:tell|show) me (?:when|the result))\b)"
)
_CV = re.compile(r" (?:writing|formats?|templates?|examples?|samples?|tips|reviews?|builder|advice|for an?)\b")
# "Go on vacation", "carry on luggage": these two need a word that leads on.
_LEADS_ON = re.compile(r" (?:with|from|to|until|till|as|where|now|like|and)\b")
_CONTINUE_AR = re.compile(r"([أا]?كمل|[إا]ستمر|تابع|واصل)(?:ي|وا|و)?(?:ه|ها|هم)?(?: (.+))?")
_ONWARD_AR = r"(?:من|في|لين|[إا]ل[ىي]|حت[ىي]|علي نفس|على نفس|بنفس|يا|زي|مثل|كما|الحين|ال[آا]ن|لل[ء-ي]+|بال[ء-ي]+)(?: \w+){0,3}"
_OBJECT_AR = r"(?:لي )?(?:ال[ء-ي]+(?: ال[ء-ي]+| \d+)?|(?:خطو[ةه]|جزء|نقط[ةه]) \w+|و[ا]?خلص[ء-ي]*|شغلك|عملك|اللي \w+|(?:باقي|بقي[ةه]) \w+)"
_WORK_AR = r"(?:في )?ال(?:شرح|عمل|شغل|كلام|بحث|قراء[ةه]|كتاب[ةه]|مهم[ةه]|موضوع|حل|باقي|خطوات|تنفيذ|ترجم[ةه]|قص[ةه]|تقرير)"
# "He continued" is written the same. «تابع أسعار الذهب» is "follow", «واصل المطار» "I am at the airport".
_AFTER_AR = {
    "كمل": re.compile(f"(?:{_ONWARD_AR}|{_OBJECT_AR})"),
    "واصل": re.compile(f"(?:{_ONWARD_AR}|{_WORK_AR})"),
    "ستمر": re.compile(_ONWARD_AR),
    "تابع": re.compile(rf"(?:من \w+(?: \w+){{0,3}}|{_WORK_AR})"),
}
_ABOUT_WORD_AR = re.compile(r"\b(?:يعني|تعني|معن[ىا]ه?ا?|شنو|وش|ماذا|ليش|كيف|هل|لا|بس|لكن|ثم|بعدين|ولا)\b")

# "… to the ShipX memory" / "ShipX memory:"
_STORE_SUBJECT_RE = re.compile(
    r"(?is)\b(?:to|into|in)\s+(?:the\s+)?([A-Za-z][\w .-]{1,40}?)\s+memory\b"
)
_NAMED_PROJECT_RE = re.compile(
    r"(?is)\b(?:overview|about|regarding)\s+(?:of\s+)?([A-Za-z][\w]{1,32})\b"
    r"|\b([A-Za-z][\w]{1,32})\s+is\s+an?\s+"
)

def _short_command(text: str) -> str:
    """"Yes, continue please!" as "continue". "" for a message that is not short."""
    s = " ".join(_ARABIC_MARKS_RE.sub("", (text or "")).strip().lower().split())
    if len(s) > 48:
        return ""
    bare = s.rstrip("".join(c for c in s if not (c.isalnum() or c in "_?؟")))
    said = _POLITE_END.sub("", bare if bare and bare[-1] not in "?؟" else s)
    said = _POLITE_OPEN.sub("", _ASSENT.sub("", said))
    return s if said in _BARE_ASSENT else said


def is_short_continuation(text: str) -> bool:
    """True for short same-session continuations like 'Proceed' / 'try now'.

    Arabic is read without vowel marks, so "كمّل" and "كمل" are the same
    word (2026-11-05).
    """
    s = _short_command(text)
    if s in _CONTINUATION_PHRASES:
        return True
    if len(s) >= 40 or _TOPIC_SHIFT_RE.search(s):  # "go on to a new topic"
        return False
    if said := _CONTINUE_EN.fullmatch(s):
        verb, rest = said.groups()
        if not rest.strip(" ?"):
            return not rest
        if _NOT_ONWARD.match(rest) or (verb == "resume" and _CV.match(rest)):
            return False
        return " " not in verb or bool(_LEADS_ON.match(rest))
    if said := _CONTINUE_AR.fullmatch(s):
        verb, rest = said.groups()
        after = _AFTER_AR[verb if verb in _AFTER_AR else verb[1:]]
        return not rest or bool(after.fullmatch(rest)) and not _ABOUT_WORD_AR.search(rest)
    return False


# Explicit topic pivots — user is abandoning / suspending the open task.
# Keep patterns exclusive enough that "continue with the other step" still
# routes through is_short_continuation, not shift.
#
# A pivot names the subject it leaves ("new topic", "let's switch topics",
# "خلنا نغير الموضوع"), anywhere, or opens the message with a word that drops
# it ("never mind, ...", "forget that.", "anyway, ...", "مو مهم، ..."). The
# same words inside a question about the user's own past are no pivot: "Did
# I switch to more water?", "Did I forget it at the office?", "Was the
# meeting unrelated to the budget?", "كان الاجتماع مو مهم؟". Until
# 2026-11-22 "switch to", "anyway", "unrelated", "forget it" and "مو مهم"
# anywhere were pivots, and memory recall was suppressed for a question
# about the user's own coffee (the memory plan's finding 11).
_TOPIC_SHIFT_RE = re.compile(
    r"(?is)"
    r"("
    # A subject named as left, anywhere in the message.
    r"\b(?:new\s+topic|different\s+(?:topic|question|subject)|change\s+(?:of\s+|the\s+)?subject"
    r"|switch(?:ing)?\s+(?:the\s+)?(?:topics?|subjects?)"
    r"|switch(?:ing)?\s+to\s+(?:something\s+else|(?:a\s+(?:different|new)|another)\s+(?:topic|subject|question))"
    r"|side\s+question|unrelated\s+(?:question|topic|note))\b"
    r"|"
    r"\b(?:by\s+the\s+way|btw)\b.{0,20}\b(?:unrelated|different|new)\b"
    r"|"
    # A word that drops the open subject, opening the message.
    r"^\s*(?:(?:ok(?:ay)?|so|well|alright),?\s+)?"
    r"(?:forget\s+(?:that|this|it|about\s+it)|never\s*mind|nvm|anyway|moving\s+on|unrelated)\b"
    r"|"
    # Arabic pivots (common Gulf/Levantine chat): the subject named as left.
    r"(?:موضوع\s*ثاني|موضوع\s*جديد|غير\s*موضوع|خلنا\s*نغير\s*(?:ال)?(?:موضوع|سالفة|سالفه)|"
    r"نغير\s*(?:الموضوع|السالفة|السالفه)|"
    r"اسأل\s*سؤال\s*ثاني|سؤال\s*ثاني|خلاص\s*غير\s*هالموضوع)"
    r"|"
    # ... and the word that drops it, opening the message.
    r"^\s*مو\s*مهم"
    r")"
)

# Casual off-task asks that should not inherit multi-step tool goals when
# there is a substantive prior user goal in history (heuristic shift).
_CASUAL_PIVOT_RE = re.compile(
    r"(?is)^(?:"
    r"(?:what(?:'s|\s+is)\s+the\s+weather|how(?:'s|\s+is)\s+the\s+weather)"
    r"|(?:what\s+time\s+is\s+it|what(?:'s|\s+is)\s+today(?:'s)?\s+date)"
    r"|(?:tell\s+me\s+a\s+joke|good\s+morning|good\s+night|hello|hi\s+there)"
    r"|(?:check\s+my\s+email|any\s+new\s+email|read\s+my\s+inbox)"
    r"|(?:who\s+are\s+you|what\s+model\s+are\s+you|what(?:'s|\s+is)\s+your\s+name)"
    r"|(?:الطقس|الجو\s*شلون|كم\s*الساعه|كم\s*الساعة|وش\s*الوقت|مرحبا|السلام\s*عليكم)"
    r")\b"
)


def is_explicit_topic_shift(text: str) -> bool:
    """True when the user explicitly abandons or suspends the current subject."""
    t = (text or "").strip()
    if not t:
        return False
    # Continuations win — "continue anyway" is not a pivot.
    if is_short_continuation(t):
        return False
    return bool(_TOPIC_SHIFT_RE.search(t))


def prior_substantive_user_texts(
    messages: list[dict[str, Any]] | None,
    *,
    exclude: str = "",
    min_chars: int = 24,
    limit: int = 3,
) -> list[str]:
    """Last N non-continuation user texts (oldest→newest among the window)."""
    if not messages:
        return []
    excl = (exclude or "").strip()
    found: list[str] = []
    for m in messages:
        if not isinstance(m, dict) or m.get("role") != "user":
            continue
        c = m.get("content")
        if not isinstance(c, str):
            continue
        s = c.strip()
        if not s or s == excl:
            continue
        if is_short_continuation(s):
            continue
        if len(s) < min_chars and not is_memory_store_intent(s):
            # Keep short-but-tasky lines only if they look like real asks
            if len(s) < 8:
                continue
        found.append(s)
    if limit > 0:
        return found[-limit:]
    return found


def classify_turn_intent(
    text: str,
    *,
    messages: list[dict[str, Any]] | None = None,
    task_status: str = "",
    task_goal_summary: str = "",
    use_embedding_drift: bool = True,
) -> str:
    """Classify this user turn for focus / recall policy.

    Returns one of:
      ``continue`` | ``store`` | ``cleanup`` | ``multi_part`` |
      ``shift_explicit`` | ``shift_inferred`` | ``normal``

    Priority: explicit memory work, continuation, explicit/heuristic
    shift, optional embedding drift, normal.

    S2-1 split: regex/heuristic pivots return ``shift_explicit`` (recall may
    be suppressed, task superseded); embedding drift returns
    ``shift_inferred`` (recall stays ON — a misread pivot must not erase the
    thing being asked about). Legacy callers may still see bare ``shift``
    from old checkpoints; consumers treat it as explicit.
    """
    t = (text or "").strip()
    if not t:
        return "normal"

    # Specialized memory work — already has focused recall paths.
    mode, _ = _memory_work(t)
    if mode:
        return mode

    # True same-session continuations only when an open task is plausible.
    if is_short_continuation(t):
        status = (task_status or "").strip().lower()
        # If the prior task was already completed/superseded, treat bare
        # "ok"/"yes" as normal chat unless history still has an open ask —
        # every other continuation ("Continue.", «كملي») still is one.
        hard_continue = _short_command(t) not in _BARE_ASSENT
        if hard_continue or status in ("", "idle", "in_progress"):
            return "continue"
        if status in ("completed", "superseded", "abandoned") and not hard_continue:
            return "normal"
        return "continue"

    if is_explicit_topic_shift(t):
        return "shift_explicit"

    # Heuristic: casual pivot after a substantive multi-step prior goal.
    priors = prior_substantive_user_texts(messages, exclude=t, min_chars=40, limit=2)
    if priors and _CASUAL_PIVOT_RE.search(t):
        # Only when the prior goal looks like multi-step work (not prior small talk).
        prior_blob = " ".join(priors).lower()
        multi_markers = (
            "memory",
            "github",
            "graph",
            "entity",
            "entities",
            "kazma",
            "repo",
            "pipeline",
            "pat",
            "token",
            "ذاكر",
            "جراف",
            "مشروع",
        )
        if any(m in prior_blob for m in multi_markers) or any(
            len(p) >= 120 for p in priors
        ):
            return "shift_explicit"

    # Semantic embedding drift vs open goal / last substantive user ask.
    # Fail-open inside semantic_topic_drift — never forces shift on errors.
    # S2-2: interrogative check-ins ("what going on?") never reach the
    # embedder — a contentless question is categorically not a topic change.
    if use_embedding_drift:
        ref = (task_goal_summary or "").strip()
        if not ref and priors:
            ref = priors[-1]
        if not ref:
            # Fall back to any recent substantive line (including shorter)
            short_priors = prior_substantive_user_texts(
                messages, exclude=t, min_chars=16, limit=1
            )
            ref = short_priors[-1] if short_priors else ""
        status = (task_status or "").strip().lower()
        # Only run embed when focus is open (or just completed with a real goal).
        # Skip when already superseded — soft-reset already applied.
        _run_embed = bool(ref) and status in ("", "idle", "in_progress", "completed")
        if _run_embed:
            try:
                from kazma_core.agent.topic_drift import semantic_topic_drift

                said = next((m["content"] for m in reversed(messages or [])
                             if isinstance(m, dict) and m.get("role") == "assistant"
                             and isinstance(m.get("content"), str) and m["content"].strip()), "")
                if semantic_topic_drift(t, ref, said=said):
                    return "shift_inferred"
            except Exception:
                logger.debug("[turn_input] embedding drift skipped", exc_info=True)

    return "normal"


def stub_prior_tool_chains(
    messages: list[dict[str, Any]] | None,
    *,
    keep_last_n_user_turns: int = 1,
) -> list[dict[str, Any]]:
    """Re-export — collapse prior-turn tool chains into short stubs."""
    from kazma_core.agent.topic_drift import stub_prior_tool_chains as _stub

    return _stub(messages, keep_last_n_user_turns=keep_last_n_user_turns)


def should_stub_prior_tools(
    *,
    intent_mode: str = "",
    prev_task_status: str = "",
) -> bool:
    """Re-export — whether this turn should stub prior tool history."""
    from kazma_core.agent.topic_drift import should_stub_prior_tools as _should

    return _should(intent_mode=intent_mode, prev_task_status=prev_task_status)


def semantic_topic_drift(
    current: str,
    reference: str,
    *,
    threshold: float | None = None,
    enabled: bool | None = None,
) -> bool:
    """Re-export — embedding cosine-distance topic drift (fail-open)."""
    from kazma_core.agent.topic_drift import semantic_topic_drift as _drift

    return _drift(current, reference, threshold=threshold, enabled=enabled)


def is_bulk_document_message(text: str, *, min_chars: int = 600) -> bool:
    """True for long paste payloads (architecture dumps, handoffs, etc.)."""
    return len((text or "").strip()) >= min_chars


def _memory_work(text: str) -> tuple[str, bool]:
    from kazma_core.agent.memory_work import memory_work

    return memory_work(text, bulk=is_bulk_document_message(text))


def is_multi_part_memory_work(text: str) -> bool:
    """True for explicit compound work or in-depth career research."""
    return _memory_work(text)[0] == "multi_part"


def is_memory_graph_cleanup_intent(text: str) -> bool:
    """True for an explicit graph operation on its own."""
    return _memory_work(text)[0] == "cleanup"


def is_memory_store_intent(text: str) -> bool:
    """True for a save request, including one step in a larger task."""
    return _memory_work(text)[1]


def extract_store_focus_query(text: str) -> str:
    """Build a short recall query for store intents (subject, not full paste).

    Full multi-KB pastes match unrelated FTS terms poorly and still get
    *session_boost* on the prior reminder thread — so we prefer the named
    subject (ShipX) + first heading line.
    """
    t = (text or "").strip()
    if not t:
        return ""
    parts: list[str] = []
    m = _STORE_SUBJECT_RE.search(t)
    if m:
        subj = (m.group(1) or "").strip(" .:-")
        if subj and subj.lower() not in ("your", "the", "my", "our"):
            parts.append(subj)
    # Keep the heading and include a later request in the user's own spelling.
    parts.append(t.splitlines()[0][:120])
    if "\n" in t[:800] and not is_bulk_document_message(t):
        from kazma_core.memory.own_words import own_words
        from kazma_core.memory.remember_request import is_remember_request

        for line in own_words(t, questions=True).splitlines():
            if is_remember_request(line):
                parts.append(line.strip()[:120])
                break
    m2 = _NAMED_PROJECT_RE.search(t[:800])
    if m2:
        name = (m2.group(1) or m2.group(2) or "").strip()
        if name and name not in parts:
            parts.append(name)
    # Unique preserve order
    seen: set[str] = set()
    out: list[str] = []
    for p in parts:
        k = p.lower()
        if k in seen:
            continue
        seen.add(k)
        out.append(p)
    q = " ".join(out).strip()
    return q[:240] if q else t[:200]


#: A blank left in a template the user pasted: ``<FILL IN, e.g. ...>``,
#: ``[FILL IN]``, ``<your name>``, ``{{area}}``, ``<اكتب ...>``. Live
#: 2026-11-14 a data-collection prompt arrived with both "Scope" lines still
#: ``<FILL IN, e.g. ...>``, and the model ran a 15-minute task on the examples.
_BLANK = re.compile(
    r"<\s*(?:fill\s*in|your\s|enter\s|insert\s|todo|tbd|placeholder|"
    r"اكتب|أدخل|ادخل|املأ)"
    r"[^<>\n]{0,160}>"
    r"|\[\s*(?:fill\s*in|todo|tbd|placeholder|اكتب|أدخل|ادخل|املأ)"
    r"[^\[\]\n]{0,160}\]"
    r"|\{\{\s*[A-Za-z_؀-ۿ][\w ؀-ۿ-]{0,40}\}\}",
    re.IGNORECASE,
)
#: "Translate this: Hello {{name}}": the text stands behind the order.
_EDIT_TEXT = re.compile(
    r"^(?:(?:can|could|would|will) you |ممكن |تقدر(?:ين)? )?"
    rf"(?:{_COURTESY} )?"
    r"(?:translate|explain|correct|rewrite|rephrase|proofread|edit|paraphrase"
    r"|ت?(?:ترجم|اشرح|شرح|صحح|عدل|فسر|عيد صياغ[ةه]|[أا]عد (?:صياغ[ةه]|كتاب[ةه])|صيغ)(?:ي|وا|ين)?)\b"
)
#: "Translate [FILL IN]": the marker itself, with nothing it names.
_BARE_MARKER = re.compile(
    r"[\[<]\s*(?:fill\s*in|todo|tbd|placeholder|(?:enter|insert) here|(?:اكتب|أدخل|ادخل|املأ)(?: هنا)?)\s*[\]>]",
    re.IGNORECASE,
)
_ABOUT_BLANK = re.compile(
    r"^(?:what is|what's|what are|ما هو|ما هي|ما|شنو|وش|ايش) [«\"']?§\W*$"
    r"|\b(?:how (?:do|can|should) (?:i|we) use|(?:شلون|كيف) [أا]ستخدم) §\W*$"
    r"|\b(?:means?|meaning|placeholder|syntax|stands? for|refer to|jinja|handlebars|mustache"
    r"|what (?:goes|belongs) (?:in|inside)|معنى|معنا[هت]ا?|يعني|تعني|المقصود|يرمز)\b"
)
#: "What does {{word}} mean in {{language}}?" waits for its values.
_IN_BLANK = re.compile(r"\b(?:in|into|for|باللغ[ةه]|في) §")
_NAMES_TEXT = re.compile(r"\b(?:text|template|form|message|e?mail|letter|(?:ه?ال)?(?:نص|قالب|نموذج|رسال[ةه]|جمل[ةه]|[إا]يميل))\b")
_SAYS_HOW = re.compile(r"\b(?:as follows|كالتالي|كال[آا]تي|كما يلي)\b")
_THIS_MARK = re.compile(r"\b(?:this|the) (?:tag|placeholder|variable|field|marker|word)\b|\b(?:الوسم|العلامة|الكلمة|كلمة)\b")


def _field(line: str) -> tuple[str, str]:
    """(label, blank) of a form's line whose whole value is a blank: "- Area: `<FILL IN ...>`"."""
    label, _, value = (part.strip().strip("`") for part in line.partition(":"))
    return (label, value) if label and _BLANK.fullmatch(value) else ("", "")


def _template_text(text: str) -> str:
    from kazma_core.documents import image_refs

    lines = []
    for line, code in image_refs._lines(text):
        if code:
            continue
        # A form often highlights the entire empty value; {{name}} there is code.
        highlighted = _field(line)[1].startswith(("<", "["))
        lines.append(line if highlighted else image_refs._without_code_spans(line))
    return "\n".join(lines)


def _is_the_text(body: str) -> bool:
    """Whether the person wants the text that holds the blanks translated,
    explained or corrected. "Explain {{topic}} to a child" is a template."""
    plain = _ARABIC_MARKS_RE.sub("", _BLANK.sub("§", body)).lower()
    mark = ":" if ":" in plain.partition("\n")[0] else "\n"
    order, _, held = plain.partition(mark)
    order = _POLITE_OPEN.sub("", " ".join(order.split()))
    edit = _EDIT_TEXT.match(order)
    if not edit:
        return False
    if "§" in order:
        first = _BLANK.search(body)
        return bool(first and _BARE_MARKER.fullmatch(first[0])
                    and re.match(r"\W*(?:(?:me|this|لي|لنا)\W+)?§", order[edit.end():]))
    # A form to fill: "Edit my CV:\nJob: {{job}}". Not "Translate this template:\nName: {{name}}".
    for line in body.partition(mark)[2].splitlines():
        label, blank = _field(line)
        if blank and (blank[0] != "{" or not _NAMES_TEXT.search(order) or _NAMES_TEXT.search(label.lower())):
            return False
    return bool(re.search(r"\w", held)) and not _SAYS_HOW.search(order) or bool(_THIS_MARK.search(order))


def unfilled_blanks(text: str, *, limit: int = 5) -> list[str]:
    """The template blanks *text* still holds, in order, each once."""
    if not _BLANK.search(text or ""):
        return []
    body = _template_text(text)
    if _is_the_text(body):
        return []
    found: list[str] = []
    for line in re.split(r"(?<=[?؟])|\n", body):
        context = _ARABIC_MARKS_RE.sub("", _BLANK.sub("§", line)).lower().strip()
        about = _ABOUT_BLANK.search(context)
        if about and not _IN_BLANK.search(context, about.end()) and re.search(
            r"[?؟]|\b(?:what|which|how|why|does|is|شنو|وش|ما|ماذا|ايش|كيف|شلون|هل)\b", context
        ):
            continue
        for match in _BLANK.finditer(line):
            blank = match.group(0).strip()
            if blank not in found:
                found.append(blank)
            if len(found) >= limit:
                return found
    return found


def latest_turn_priority_note(
    *,
    store_intent: bool = False,
    graph_cleanup: bool = False,
    multi_part: bool = False,
    topic_shift: bool = False,
    focus: str = "",
    blanks: list[str] | None = None,
    pictures: int = 0,
) -> str:
    """System note so the model does not pivot to an old recalled topic.
    *blanks* are template blanks the message still holds
    (:func:`unfilled_blanks`): the model asks for them before it acts.
    *pictures* is the number of images shown directly in the latest user
    message (:func:`count_latest_user_pictures`)."""
    base = (
        "LATEST USER MESSAGE PRIORITY: Your job this turn is to fulfill the "
        "user's *most recent* message. Recalled memory and earlier chat are "
        "supporting context only. Do NOT change subject to an unrelated "
        "recalled topic (e.g. reminders, quota resets, prior tools) when the "
        "latest message is about something else."
    )
    if pictures > 0:
        if pictures == 1:
            base += (
                " The user's message shows 1 picture to you directly: look at "
                "it and answer from what you see; it is not a file in the "
                "workspace, and no tool or code is needed to open it."
            )
        else:
            base += (
                f" The user's message shows {pictures} pictures to you directly: "
                "look at them and answer from what you see; they are not files "
                "in the workspace, and no tool or code is needed to open them."
            )
    if blanks:
        shown = "; ".join(b[:80] for b in blanks)
        base += (
            " UNFILLED BLANKS: the message is a template whose blanks are still "
            f"empty ({shown}). Do not fill them from the template's own examples "
            "and do not start the work: ask the user for each value in one short "
            "message, in their language, and stop. Only if the user says to use "
            "the examples may you use them."
        )
    if topic_shift:
        base += (
            " TOPIC SHIFT: The user changed subject or suspended the prior "
            "open task. Treat any previous multi-step goal as SUPERSEDED for "
            "this turn — do NOT resume unfinished tool steps, GitHub/memory "
            "cleanup, or auto-continue the old task unless they explicitly "
            "ask to resume. Answer only the latest message."
        )
        return base
    if multi_part and not graph_cleanup:
        focus_bit = f" Focus: {focus}." if focus else ""
        base += (
            " MULTI-PART TASK — complete the requested steps in order. "
            "If a step fails, report it and continue independent steps. "
            f"Use only the actions the user requested.{focus_bit}"
        )
    elif graph_cleanup:
        base += (
            " MEMORY GRAPH CLEANUP TASK: Inspect the relevant entities or beliefs "
            "and perform only the requested graph changes. Ask if the target is "
            "unclear. Finish in a bounded number of tool rounds."
        )
        if focus:
            base += f" Focus keywords: {focus}."
    elif store_intent:
        focus_bit = f" Subject focus: {focus}." if focus else ""
        base += (
            " MEMORY STORE TASK: Save only the information the user asked to "
            f"remember.{focus_bit} Ask for clarification if the scope is unclear."
        )
    return base


# ═══════════════════════════════════════════════════════════════════════════
# Explicit Working Memory + Deterministic Pruning (no mid-turn LLM summary)
# ═══════════════════════════════════════════════════════════════════════════

WORKING_MEMORY_MARKER = "[KAZMA_WORKING_MEMORY]"

# Constraint tags placed into SupervisorState.hard_constraints at iter 0.
SEND_LIMITS = frozenset({"no_send", "send_taken_back", "no_email"})
AUDIT_ONLY_CONSTRAINTS = frozenset(
    {
        "audit_only",
        "read_only",
        "no_code_change",
        "no_writes",
        *SEND_LIMITS,
    }
)

# Strict allowlist under audit_only / read_only (prefer allowlist over denylist).
AUDIT_ONLY_ALLOWLIST = frozenset(
    {
        "read_document",
        "parse_document",
        "ocr_document",
        "file_read",
        "file_list",
        "file_search",
        "file_view",
        "read_file_part",
        "codebase_search",
        "codebase_status",
        "current_datetime",
        "context_info",
        "memory_list_entities",
        "memory_list_beliefs",
        "memory_search",
        "memory_read",
        "memory_list",
        "update_scratchpad",  # typed findings only — does not mutate files
        "web_search",  # optional; still no writes
        "read_url",
        # The long-task plan: it writes only Kazma's own task record, and a
        # read-only task must still plan its steps (spec section 13). Its
        # "write" tier dropped it here, so a read-only task never started
        # (live burn-in, 2026-12-08).
        "task_plan",
    }
)

# Sensitive reads that stay blocked even under audit_only (internal DBs,
# host logs). Everything else with HITL tier read/safe is allowed — a
# "read-only diagnostic" must be able to call git_status / config_read /
# email_list, not just file_read (Part A battery 2026-09-17).
_AUDIT_ONLY_DENY = frozenset(
    {
        "execute_db_query",
        "inspect_db_schema",
        "sqlite_query",
        "read_system_logs",
        "list_active_processes",
        "vault_list",
    }
)


def audit_only_allowlist() -> frozenset[str]:
    """Effective allowlist: base names ∪ HITL read/safe tools, minus deny."""
    names: set[str] = set(AUDIT_ONLY_ALLOWLIST)
    try:
        from kazma_core.safety.hitl import TOOL_TIERS

        names.update(
            n
            for n, t in TOOL_TIERS.items()
            if t in ("read", "safe") and n not in _AUDIT_ONLY_DENY
        )
    except Exception:
        pass
    return frozenset(names)

# Tools that mutate filesystem/code, execute shell, or deliver outbound files.
# Matched by exact name or prefix (mcp__* write-ish names checked separately).
WRITE_EXECUTE_TOOL_NAMES = frozenset(
    {
        "shell_exec",
        "python_exec",
        "file_write",
        "file_apply_patch",
        "file_apply_patch_set",
        "file_create",
        "file_delete",
        "file_restore",
        "file_edit",
        "file_move",
        "file_rename",
        "generate_docx",
        "generate_pdf",
        "generate_pptx",
        "generate_xlsx",
        "convert_document",
        "send_file",
        "send_email",
        "email_send",
        "memory_store",
        "memory_delete_entity",
        "memory_invalidate",
        "memory_forget_mentions",
        "memory_merge_entities",
        "memory_link_entities",
        "git_commit",
        "git_push",
        "git_write",
        "browser_navigate",
        "browser_click",
        "browser_type",
        "browser_screenshot",
        "computer_use",
    }
)

# Per-async-task turn context (set by supervisor / tool_worker).
_active_turn_ctx: ContextVar[dict[str, Any] | None] = ContextVar(
    "kazma_active_turn_ctx", default=None
)

_AUDIT_ONLY_RE = re.compile(
    r"(?is)\b("
    r"just\s+audit|audit\s+only|read[\s-]?only(?!\.\w)|"
    r"don'?t\s+change\s+(codes?|code|anything)|"
    r"do\s+not\s+change\s+(codes?|code|anything)|"
    r"no\s+code\s+changes?|without\s+changing\s+code|"
    r"don'?t\s+(edit|modify|write|regenerate)|"
    r"do\s+not\s+(edit|modify|write|regenerate)|"
    r"no\s+writes?|inspect\s+only|diagnose\s+only"
    r")\b"
)
# Folded as in intent detection (شيئا → شييا). A qualifier narrows the prohibition.
_WITHOUT = r"(?:من دون|بدون|دون|من غير)"
_REFUSE = rf"(?:لا|(?:ما ?|لا |م)(?:ابي|ابغ[اي]|اريد)(?:ك[من]?|ج)?(?: ان)?|{_WITHOUT} ما)"
_AR_AUDIT_ONLY_RE = re.compile(
    r"\bو?(?:(?P<only>بس (?:اقر[ايو]|راجع|شوف)(?:ي|وا?|ا|ن)?(?:ه|ها|هم|هما|هن)?"
    r"|(?:اقر[ايو]|راجع|شوف)(?:ي|وا?|ا|ن)?(?:ه|ها|هم|هما|هن)? (?:فقط|وبس))|"
    rf"(?:(?P<told>{_REFUSE} ت(?:غير|عدل|كتب|حذف|لمس|مسح)(?:ي|ين|وا?|ون|ا|ن)?"
    # A lone Latin initial after "anything" leaves it global. After "the file" it names the file.
    r"(?:ها?|هم|(?: (?:علي|في)ها?)? (?:اي ملف(?:ات)?|(?:اي )?شي(?:ء|يا?|ءا)?(?: [a-z]$)?|الملف(?:ات)?|الكود))?"
    rf"|{_REFUSE} تسو(?:ي|ين|وا?|ون|يا|ن)? (?:اي )?(?:تعديل|تغيير)(?:ات)?)"
    rf"|(?:وضع )?(?:لل|ال)?(?:قراءه|مراجعه|اطلاع) فقط|{_WITHOUT} (?:اي )?(?:تعديل|تغيير)(?:ات)?)"
    r"(?=(?: (?:(?:في |ب)ال(?:ملف(?:ات)?|مشروع|كود|مجلد)|فيها?|الان|الحين|اليوم))?"
    r"(?:$| ?[،,.:؛;!?؟…]| (?:و|(?:ثم|بعدين|لو سمحت(?:ي|وا?)?|من فضلكم?|رجاءا?|فضلا|بس)\b))))\b"
)
_AUDIT_EXAMPLE = re.compile(
    r"\b(?:(?:(?:ترجم|اشرح)(?:ي|وا)?|translate|explain)(?: (?:لي|التالي|this))? ?[:：]"
    r"|مثال(?: \w+){1,3} ?[:：]|مثال|مثلا|(?:ال)?(?:عباره|جمله)|معني|example|phrase)[ :：]*$"
)
_NO_SEND_RE = re.compile(
    r"\b(?:"
    r"(?:(?:dont|do\s+not|never)\s+(?:(?:ever|actually)\s+)?|"
    r"(?:i|we)\s+(?:dont|do\s+not)\s+want\s+you\s+to\s+)(?:send|e-?mail)|"
    r"no\s+(?:telegram|email\s+send|sending)|without\s+sending|"
    r"[وف]?(?:"
    r"(?:لا\s*|بلاش\s+|(?:ب?دون|من\s+غير)\s+(?:ما|[أا]ن)\s+|"
    r"ما\s*[أا]بي[كج]\s+|لا\s+[أا]ريد[كج]?\s+[أا]ن\s+)"
    r"(?:ترسل|تدز|تطرش|تبعث|تبعت)(?:ي|ين|و|وا|ون|ن)?(?:ه|ها|هم|هما|هن|نا|لي|له|لها|لهم|لنا)?|"
    r"(?:عدم|ب?دون|ممنوع|لا|لا\s+تق(?:م|ومي|وم|ومين|وموا)\s+ب)\s*(?:ال)?[إا]رسال(?:ه|ها|هم)?"
    r")"
    r")\b"
)

# A quoted order cannot authorize sending. Only an introduced example can
# hide a prohibition. Exclude openers inside each quote for linear matching.
_SEND_QUOTE = r"""(?:"[^"\r\n]*"|'[^'\r\n]*'|‘[^‘'\r\n]*'|“[^“”\r\n]*”|«[^«»\r\n]*»|`[^`\r\n]*`)"""
_SEND_EXAMPLE = re.compile(
    r"\b(?:translate|explain|example|phrase|wording|what does|meaning of|mean by|how do (?:i|you) say|"
    r"ترجمي?|اشرحي?|مثال|مثلا|[بل]?(?:عبارة|جملة|كلمة)|(?:وش|شو|شنو|ما) (?:يعني|معنى)|كيف [أا]قول)"
    r"(?:[ \t]+(?:this|the following|the sentence|the phrase|هذه|التالي|الجملة|العبارة))?[ \t:،,：]*"
    + _SEND_QUOTE
)
_SEND_MENTION = re.compile(
    r"\b(?:what does|meaning of|how do (?:i|you) say|(?:وش|شو|شنو|ما) (?:يعني|معنى)|كيف [أا]قول)$"
)
_SEND_DESCRIBED = re.compile(r"""["'”»`]\s+(?:means?|is an example|is a phrase|تعني|يعني|مثال|عبارة)\b""")
_SEND_REPORT = re.compile(
    r"(?:^|[.!?؟] )(?:i|we|they|why do you|(?:our|my) \w+s|هي|الشركة|المدرسة|المنصة|"
    r"(?:شركة|إدارة) \w+|(?:لماذا|ليش)(?: دايما)?)$"
)
_SEND_OR = re.compile(r"(?<!لا )\b(?:[أات]رسل|تدز|تطرش|تبعث|تبعت)[^.!؟?]*$")
_SEND_QUESTION = re.compile(r"[^.!؟?\n]{0,200}[؟?]")
_SEND_DEFERRED = re.compile(r"\b(?:when|once|(?<!even )if|until|unless|after|[إا]ذا|لما|بعد ما|عقب ما|إلا|later|بعدين)\b")
#: How a request opens; "the first email", "why would you send" and "إي أرسلها علي" (he sent it) are none.
_SEND_LEAD = (
    r"(?:^|[,،] ?)(?:(?:please|kindly|also|first|ok|okay|yes|yeah|sure|thanks|hey|hi|kazma|let's|so|now|and|then|عادي|ثم|بس|من فضلك|رجاء"
    r"|لو سمحتي?|يلا|هلا|كاظم[ةه]?|[أا]ول شي|(?:نعم|[إا]يه?|[أا]يوه|تمام|زين|طيب|خلاص)(?= ت| \S+ي| \S+ (?:ل|ال|[إا]لى))) )*"
)
_SEND_ORDER = re.compile(
    r"(?:(?:\b(?:please|then|and|now|but|just|so) |" + _SEND_LEAD
    + r"(?:(?:(?:can|could|will|would) you|you (?:can|may)|i(?: want| need|'d like) you to) (?:please |kindly |also |just )?)?)"
    r"(?:send|forward|(?<!first )e-?mail(?= (?!to\b|for\b|draft\b|about\b)\w))\b"
    r"|(?:\b(?:عادي|ثم|بس|من فضلك|لو سمحتي?) |\b[وف]|" + _SEND_LEAD + r")(?:[أا]رسل|دز|طرش|[إا]بعث|[إا]بعت)"
    r"|" + _SEND_LEAD + r"(?:ممكن|[أا]بي[كج]|[أا]بغا?[كج]|[أا]ريدك(?: [أا]ن)?|تقدر(?:ين)?) ت(?:رسل|دز|طرش|بعث|بعت))"
    r"(?:ي|ين|وا)?(?:ه|ها|هم|لي|له|لها)?\b"
)
#: Every word that can order a send, with or without what leads it: two of them are more than one order.
_SEND_VERB = re.compile(
    r"\b(?:send|forward|e-?mail(?= (?!to\b|for\b|draft\b|about\b)\w))\b"
    r"|\b[وف]?(?:[أا]رسل|دز|طرش|[إا]بعث|[إا]بعت|ت(?:رسل|دز|طرش|بعث|بعت))(?:ي|ين|وا)?(?:ه|ها|هم|لي|له|لها)?\b"
)
#: Where what a stop is about ends.
_SEND_STOP = re.compile(
    r"[.,،!?؟:;؛…()\n]|\s[-–—]|\b(?:until|unless|before|because|since|and|but|قبل|لين|حتى|لأن|لان|بس|إلا إذا|الا اذا)\b"
)
#: Words that add nothing to "don't send it": what is left names something more.
_SEND_NOTHING_MORE = frozenset(
    "it this that them these those anything any out yet now today tonight just right still anymore after all at for the "
    "moment please thanks actually ok okay to my your anyone anybody "
    "شي شيء شيئا أي اي لي الحين هالحين هاللحين الآن الان اليوم الليلة أبدا ابدا خلاص رجاء لو سمحت سمحتي من فضلك إلى الى "
    "أحد احد لأحد لاحد شخص لأي لاي هذا هذه هذي ذلك الإيميل الايميل هالإيميل هالايميل الرسالة هالرسالة رسالتي المسودة الرد".split()
)
_SEND_THE_MESSAGE = re.compile(
    r"\b(?:(?:the|this|that|my|your) (?:e-?mail|message|mail|reply|draft|letter)|(?:it|this|that|them) any more)\b"
)
_SEND_TO_THEM = frozenset("him her them له لها لهم إليه اليه إليها اليها إليهم اليهم".split())
#: A label a list or a remark opens with; any other colon hands over a text.
_SEND_LABEL = re.compile(
    r"(?:\b(?:(?:two|three|a few|\d) things|https?|شيئين|شغلتين|أمرين)|(?:^|(?<=[.!?؟\n]))[ \t]*(?:notes?|ps|to[- ]?do|tasks?|reminder"
    r"|important|update|next|steps?|ملاحظة|مهم|المطلوب|المهام|تذكير|تحديث))[ \t]?[:：]"
)
_SEND_ASKED = re.compile(
    _SEND_LEAD + r"(?:(?:can|could|will) you|would you (?:please|kindly|(?:send|e-?mail) me))\b(?! send e-?mails?\b)"
    r"|" + _SEND_LEAD + r"(?:ممكن|تقدر(?:ين)?) ت\w+(?! [إا]يميلات)"
)


def _bare(words: str) -> set[str]:
    """The words of *words*, an Arabic "to" and "the" written onto them left out."""
    return {re.sub(r"^(?:لل|ال|ل(?=\w{3}))", "", w) for w in re.findall(r"\w+", words)}


# One order to send and its take-back, nothing else in the message: "Send it to Ali. Never mind." A plain line
# only, with no "and" or comma in the order: with more in it, it stays open what is taken back, and the model reads that. The words speak to Kazma:
# "I changed my mind" or «هونت» can be what is to be sent, "خلاص", "stop" or "cancel it" can mean something else.
_TAKE_BACK = re.compile(
    r"(?:(?:oh|ah|er|um|hmm|actually|sorry|please|ok|okay|well|right|yeah|so|no|wait|stop|hold on|on second thought"
    r"|لا|لحظ[ةه]|عفوا|[أاآ]سف[ةه]?|والله|يعني|طيب|زين|يلا|خلاص),? ){0,3}"
    r"(?:never ?mind(?: that| it)?|nvm|forget (?:about )?(?:it|that)|scratch that|cancel that|no,? no"
    r"|لا,? لا|لا,? خلاص|خلاص,? لا|(?:لا|خلاص),? ما ?[أا]بي"
    r"|(?:كنسلي?|[أاإ]?لغي?|[أاإ]نس[يى]?) (?:الموضوع|ال[أا]مر))"
)
_NOT_PLAIN = re.compile(
    r"""[\n"“”«»`‘:：?؟]|(?<!\w)'|'(?!\w)|\b(?:if|when|unless|until|in case|otherwise|or else"""
    r"|and|also|then|plus|too|but|or|as well|و\w*|ثم|[أا]و|[أا]يضا|كمان|كذلك|بعدين|بعدها|ف?(?:[إا]ذا|لو|[إا]ن|لما|عندما|ما لم))\b")


def _taken_back(text: str) -> bool:
    text = re.sub(r"[—–]|\s-\s", ", ", text.strip()).replace("،", ",")
    if text.endswith(",") or _NOT_PLAIN.search(text):
        return False
    said = [part for part in (part.strip(" ,") for part in re.split(r"[.!;؛…]+", text)) if part]
    if len(said) == 1:
        said = [*said[0].rpartition(",")[::2]]
    return (len(said) == 2 and "," not in said[0] and _TAKE_BACK.fullmatch(" ".join(said[1].split())) is not None
            and _SEND_ORDER.search(" ".join(said[0].split())) is not None and len(_SEND_VERB.findall(said[0])) == 1)


_SEND_HERE = re.compile(r"\b(?:me|here|in (?:the|this) chat|[أاإ]?(?:رسل|دز|طرش|بعث|بعت)ي?لي|لي|هني|هنا|بالمحادثة)\b")
_SEND_BY_MAIL = re.compile(r"\be-?mail|[إا]يميل|بريد")


def _requests_delivery(text: str) -> tuple[bool, set[str], int]:
    """Chat delivery, the words of external orders and where the first one stands, read once for all stops."""
    here = False
    ordered: set[str] = set()
    first = len(text)
    text = re.sub(_SEND_QUOTE, lambda m: "…" * len(m[0]), text)
    text = _SEND_LABEL.sub(lambda m: " " * (len(m[0]) - 1) + ".", text)
    text = re.split(r"[:：](?!\d)", text, maxsplit=1)[0]
    for part in re.finditer(r"[^.!?؟;؛\n]+[?؟]?", text):
        sentence = " ".join(part[0].split())
        order = _SEND_ORDER.search(sentence)
        if not order or re.match(r"(?:dear|hi|hello|السلام عليكم)\b(?! (?:kazma|كاظم))", sentence):
            continue
        limit = _NO_SEND_RE.search(sentence, order.end())
        end = limit.start() if limit else len(sentence)
        if _SEND_DEFERRED.search(sentence, 0, end):
            continue
        wanted = sentence[order.start():end]
        question = sentence.endswith(("?", "؟")) and not _SEND_ASKED.search(sentence)
        if _SEND_HERE.search(wanted) and not _SEND_BY_MAIL.search(wanted):
            here |= not question or limit is not None
        elif not question:
            ordered |= _bare(wanted)
            first = min(first, part.start())
    return here, ordered, first


def _send_limit(text: str) -> str:
    from kazma_core.safety.prompt_fence import outside_fences

    text = outside_fences(text)
    # The apostrophe in "don't" does not end a single-quoted example.
    text = _ARABIC_MARKS_RE.sub("", text).lower().replace("’", "'").replace("don't", "dont")
    taken_back = _taken_back(text)
    text = _SEND_EXAMPLE.sub(" … ", text)
    ordered = None
    here = False
    first = 0
    for match in _NO_SEND_RE.finditer(text):
        # Bound the context per match even in a long list of examples.
        before = text[max(0, match.start() - 96):match.start()]
        prefix = " ".join(before.split())
        if _SEND_MENTION.search(prefix) or _SEND_DESCRIBED.match(text, match.end()):
            continue
        if _SEND_REPORT.search(prefix):
            continue
        if match[0] == "لا ترسل" and re.fullmatch(r"\w+ة", prefix) and text.startswith(" لي ", match.end()):
            continue
        if match[0].startswith("ولا") and _SEND_OR.search(prefix) and _SEND_QUESTION.match(text, match.end()):
            continue
        if ordered is None:
            here, ordered, first = _requests_delivery(text)
        # A plain stop also retracts an earlier order. An outward-only stop
        # still permits a file explicitly requested in this chat.
        if "telegram" in match[0]:
            continue
        rest = _SEND_STOP.split(text[match.end():match.end() + 200], maxsplit=1)[0]
        words = set(re.findall(r"\w+", _SEND_THE_MESSAGE.sub("it", rest)))
        if first < match.start() and not (ordered & _SEND_TO_THEM) - words:
            words -= _SEND_TO_THEM  # "Send it to Ali. No, don't send it to him."
        if not _bare(" ".join(words - _SEND_NOTHING_MORE)) - ordered and (
                ordered or not re.search(r"e-?mail|\bout\b|to any|[إا]يميل|[لأا]حد", match[0] + rest)):
            return "no_send"
    if taken_back:
        return "send_taken_back"
    if ordered is None or ordered:
        return ""
    return "no_email" if here else "no_send"


_OUTSIDE_SCOPE = re.compile(r"(?:(?:files?|code|anything)\s+)?(?:outside|beyond)\b|خارج(?:\s|$)", re.I)
_MOUNT_DESCRIPTION = re.compile(r"(?:mount|volume|filesystem)\b", re.I)


def _has_global_audit_instruction(text: str, full_message: str | None = None) -> bool:
    """Keep global refusals, without widening a workspace boundary into one.

    Mount descriptions are execution facts, not a request to audit only.
    Exemptions are deliberately narrow; a separate global prohibition wins.
    """
    for match in _AUDIT_ONLY_RE.finditer(text):
        phrase = match.group(0).lower()
        end = match.end()
        start = end
        while start < len(text) and text[start].isspace():
            start += 1
        if re.search(r"(?:write|edit|modify|regenerate|change|changing)", phrase):
            if start > end and _OUTSIDE_SCOPE.match(text, start):
                continue
        if re.fullmatch(r"read[\s-]?only", phrase):
            prefix = text[max(0, match.start() - 40):match.start()]
            if re.search(r"\bmounted\s+(?:as\s+)?$", prefix, re.I):
                continue
            if start > end and _MOUNT_DESCRIPTION.match(text, start):
                continue
        return True
    message = text if full_message is None else full_message
    if message.isascii():
        return False
    from kazma_core.agent.intent.heuristics import has_doing_order, only_reads, unquoted_request

    words = unquoted_request(message, newline="؛")
    rest = _AR_AUDIT_ONLY_RE.sub(" ", words)
    acts, reads = has_doing_order(rest), only_reads(rest)
    for match in _AR_AUDIT_ONLY_RE.finditer(words):
        if _AUDIT_EXAMPLE.search(words[max(0, match.start() - 80):match.start()]):
            continue
        # "Don't change anything" holds beside all but an action. "Without changes" and "read only" can also
        # describe a thing or an action: they hold only when the whole message asks for a reading.
        if match["only"] or match["told"]:
            if not acts:
                return True
        elif reads and words[match.end():].lstrip()[:1] not in ("؟", "?"):
            return True
    return False

# MCP tools that write/exec — blocked under audit_only.
_MCP_WRITE_RE = re.compile(
    r"(?i)(write|delete|move|rename|create|remove|unlink|exec|shell|run|put|patch|post)"
)


def extract_latest_user_text(
    messages: list[dict[str, Any]] | None, *, image_marker: bool = True,
) -> str:
    """Return the text of the most recent user message (multimodal-aware).

    *image_marker* False leaves an image out entirely (no "[image
    attachment]" words): what recall, the language lock and the router read
    (Memory audit M17 -- they read ``str(content)``, a photo's base64
    included)."""
    if not messages:
        return ""
    for m in reversed(messages):
        if not isinstance(m, dict) or m.get("role") != "user":
            continue
        content = m.get("content", "")
        if isinstance(content, list):
            parts: list[str] = []
            for p in content:
                if isinstance(p, dict):
                    if p.get("type") == "text" and p.get("text"):
                        parts.append(str(p["text"]))
                    elif p.get("type") == "image_url" and image_marker:
                        parts.append("[image attachment]")
                elif p:
                    parts.append(str(p))
            return "\n".join(parts).strip()
        return str(content or "").strip()
    return ""


def count_latest_user_pictures(messages: list[dict[str, Any]] | None) -> int:
    """Count ``image_url`` parts in the most recent user message only."""
    if not messages:
        return 0
    for m in reversed(messages):
        if not isinstance(m, dict) or m.get("role") != "user":
            continue
        content = m.get("content")
        if not isinstance(content, list):
            return 0
        return sum(
            1
            for p in content
            if isinstance(p, dict) and p.get("type") == "image_url"
        )
    return 0


def pin_read_only(state: dict[str, Any]) -> None:
    """The Read-only switch: the same lock as the phrase, with no question.

    ``read_only_pinned`` tells TASK_CHECK the person already decided, so it
    does not ask about the write steps.
    """
    found = [str(c) for c in (state.get("hard_constraints") or [])]
    for name in ("audit_only", "read_only", "no_code_change", "no_writes"):
        if name not in found:
            found.append(name)
    state["hard_constraints"] = found
    state["read_only_pinned"] = True


def parse_hard_constraints(text: str, *, full_message: str | None = None) -> list[str]:
    """Parse structural hard constraints from the user message (iter 0)."""
    t = (text or "").strip()
    if not t:
        return []
    found: list[str] = []
    if _has_global_audit_instruction(t, full_message):
        found.extend(["audit_only", "read_only", "no_code_change", "no_writes"])
    # A long draft can end with a no-send instruction beyond the goal preview.
    if limit := _send_limit(t if full_message is None else full_message):
        found.append(limit)
    return found


def extract_active_attachments(
    messages: list[dict[str, Any]] | None,
    *,
    user_text: str = "",
) -> list[dict[str, Any]]:
    """Extract attachment descriptors from the latest user turn / stubs."""
    atts: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _add(item: dict[str, Any]) -> None:
        key = (
            str(item.get("id") or "")
            + "|"
            + str(item.get("path") or item.get("filename") or item.get("name") or "")
        )
        if key in seen or key == "|":
            return
        seen.add(key)
        atts.append(item)

    # From multimodal user content blocks
    if messages:
        for m in reversed(messages):
            if not isinstance(m, dict) or m.get("role") != "user":
                continue
            content = m.get("content")
            if isinstance(content, list):
                for p in content:
                    if not isinstance(p, dict):
                        continue
                    if p.get("type") == "image_url":
                        url = ""
                        iu = p.get("image_url")
                        if isinstance(iu, dict):
                            url = str(iu.get("url") or "")
                        _add({"kind": "image", "filename": url[-80:] or "image", "url": url})
                    # Some transports embed attachment metadata
                    if p.get("filename") or p.get("attachment_id"):
                        _add(
                            {
                                "kind": str(p.get("kind") or "file"),
                                "id": str(p.get("attachment_id") or p.get("id") or ""),
                                "filename": str(p.get("filename") or ""),
                                "path": str(p.get("path") or ""),
                            }
                        )
            break

    # From textual stubs: [Attached: name — …] or [Attached file: name]
    blob = user_text or extract_latest_user_text(messages)
    stub_spans: list[tuple[int, int]] = []
    for m in re.finditer(
        r"\[Attached(?:\s+file)?[:\s]++([^\]]+?)\]",  # possessive: linear (2026-11-14)
        blob or "",
        flags=re.IGNORECASE,
    ):
        raw = m.group(1).strip()
        # Strip trailing " — use file_read…" clauses
        name = re.split(r"(?<!\s)\s++[—\-]\s+", raw, maxsplit=1)[0].strip()  # from a run's start
        if name:
            _add({"kind": "file", "filename": name, "path": name})
            stub_spans.append(m.span())

    # Keep the complete path the user named. Matching only the basename
    # invented a competing root-level release.txt for reports/release.txt.
    # URLs are not local attachments; do not extract a suffix of their host
    # or path as a relative file (including domains containing dots/hyphens).
    excluded_spans = stub_spans + [
        m.span() for m in re.finditer(r"\b(?:https?|ftp|file)://\S+", blob or "", re.IGNORECASE)
    ]
    for m in re.finditer(
        # Never from inside a run of "~": each "~" of a long run read the rest
        # of the run (quadratic on the event loop).
        r"(?<![~\w.:/\\-])((?:[A-Za-z]:)?[~\w./\\-]+\.(?:docx|pdf|pptx|xlsx|doc|txt|md|html))(?!\w|\.\w)",
        blob or "",
        flags=re.IGNORECASE,
    ):
        if any(start <= m.start() < end for start, end in excluded_spans):
            continue
        path = m.group(1)
        _add({"kind": "file", "filename": path.replace("\\", "/").rsplit("/", 1)[-1], "path": path})

    return atts


def format_working_memory_anchor(
    *,
    active_goal: str,
    active_attachments: list[dict[str, Any]] | None = None,
    hard_constraints: list[str] | None = None,
    intent_mode: str = "",
    scratchpad: dict[str, str] | None = None,
) -> str:
    """Build the immutable system-prompt working-memory block (+ typed scratchpad)."""
    goal = (active_goal or "").strip() or "(no goal captured)"
    constraints = [str(c) for c in (hard_constraints or []) if c]
    atts = active_attachments or []
    att_lines: list[str] = []
    for a in atts[:12]:
        name = a.get("path") or a.get("filename") or a.get("id") or a.get("name") or "?"
        kind = a.get("kind") or "file"
        att_lines.append(f"- ({kind}) {name}")
    att_block = "\n".join(att_lines) if att_lines else "- (none)"
    cons_block = ", ".join(constraints) if constraints else "(none)"
    intent_bit = f"\nIntent mode: {intent_mode}" if intent_mode else ""
    pad = scratchpad or {}
    if pad:
        pad_lines = [
            f"- **{k}:** {str(v)[:800]}"
            for k, v in list(pad.items())[:24]
            if str(k).strip()
        ]
        pad_block = "\n".join(pad_lines) if pad_lines else "- (empty)"
    else:
        pad_block = "- (empty — use update_scratchpad to save lasting findings)"
    return (
        f"{WORKING_MEMORY_MARKER}\n"
        "## Active Turn Working Memory (IMMUTABLE goal — do not replace with recalled topics)\n"
        f"**Active goal:** {goal[:2000]}\n"
        f"**Hard constraints:** {cons_block}\n"
        f"**Active attachments (prefer these paths over unrelated disk hits):**\n{att_block}"
        f"{intent_bit}\n"
        f"**Typed findings scratchpad (survives history trim):**\n{pad_block}\n"
        "Rules:\n"
        "1. Fulfill the Active goal above. Summary/history/memory are supporting only.\n"
        "2. If Hard constraints include audit_only / read_only / no_code_change / no_writes, "
        "only read/inspect tools are available — do NOT write, regenerate, shell, or send files.\n"
        "3. Do not resume superseded tasks from conversation history.\n"
        "4. Save durable intermediate conclusions with update_scratchpad(key, finding) "
        "so they survive deterministic context trim.\n"
        f"{WORKING_MEMORY_MARKER}"
    )


_PROPOSAL_INTENT_RE = re.compile(
    r"(?is)\b(post|send|publish|tweet|thread|announce)\b"
)


def proposal_nudge(user_text: str, *, active_goal: str = "") -> str | None:
    """S1-3 best-effort nudge: remind the model to persist outbound drafts.

    Fires when the turn's text/goal mentions the post/send/publish class.
    This is *advisory only* — the enforced chokepoint is the commitment
    layer's outbound resolver (``x_post``/``x_schedule_post`` refuse without
    a resolvable ``proposal_id``); the nudge just improves the hit rate so
    the common path is smooth instead of ending in the gate's refusal.
    """
    blob = f"{user_text or ''}\n{active_goal or ''}"
    if not _PROPOSAL_INTENT_RE.search(blob):
        return None
    return (
        "OUTBOUND DRAFTS: if this turn will propose or send an enumerated set of "
        "outbound drafts (posts/tweets/messages), FIRST persist them with "
        "save_proposal(kind, [draft, draft, …]) — then reference the returned "
        "proposal_id when posting. Approval must never depend on the drafts "
        "still being in conversation context: posting tools refuse without a "
        "resolvable proposal_id. A draft written in this turn is never "
        "published in this turn: show it to the user and post only after they "
        "ask in a later message."
    )


def build_turn_working_memory(
    user_text: str,
    *,
    messages: list[dict[str, Any]] | None = None,
    client_attachments: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build working-memory fields at transport accept (before graph runs).

    Returns keys suitable for ``SupervisorState``:
    ``active_goal``, ``active_attachments``, ``hard_constraints``.

    Deliberately does NOT return ``scratchpad`` (S1-1): the transports merge
    this dict straight into the graph input, and an unconditional empty dict
    here wiped the checkpointed scratchpad at the start of every user turn
    (2026-08-30 incident). The scratchpad channel is a merge reducer now;
    the transport has nothing to contribute to it.
    """
    goal = (user_text or "").strip()[:4000]
    atts = extract_active_attachments(messages, user_text=goal)
    for raw in client_attachments or []:
        if not isinstance(raw, dict):
            continue
        atts.append(
            {
                "kind": str(raw.get("kind") or "file"),
                "id": str(raw.get("id") or ""),
                "filename": str(raw.get("filename") or raw.get("name") or ""),
                "path": str(raw.get("path") or ""),
                "mime": str(raw.get("mime") or ""),
            }
        )
    # Dedupe by filename/id
    seen: set[str] = set()
    deduped: list[dict[str, Any]] = []
    for a in atts:
        key = f"{a.get('id')}|{a.get('filename')}|{a.get('path')}"
        if key in seen:
            continue
        seen.add(key)
        deduped.append(a)
    return {
        "active_goal": goal,
        "active_attachments": deduped,
        "hard_constraints": parse_hard_constraints(goal, full_message=user_text),
    }


def set_active_turn_context(
    *,
    active_goal: str = "",
    active_attachments: list[dict[str, Any]] | None = None,
    hard_constraints: list[str] | None = None,
    intent_mode: str = "",
    suppress_memory_recall: bool = False,
    quarantine_documents_search: bool = False,
) -> Token:
    """Bind turn scope for tool implementations (file_search quarantine, etc.)."""
    return _active_turn_ctx.set(
        {
            "active_goal": active_goal or "",
            "active_attachments": list(active_attachments or []),
            "hard_constraints": list(hard_constraints or []),
            "intent_mode": intent_mode or "",
            "suppress_memory_recall": bool(suppress_memory_recall),
            "quarantine_documents_search": bool(quarantine_documents_search),
        }
    )


def reset_active_turn_context(token: Token) -> None:
    try:
        _active_turn_ctx.reset(token)
    except Exception:
        pass


def get_active_turn_context() -> dict[str, Any]:
    return dict(_active_turn_ctx.get() or {})


def should_suppress_memory_recall(
    *,
    intent_mode: str = "",
    hard_constraints: list[str] | None = None,
) -> bool:
    """True when V2 recall should be skipped for this turn (shift / audit).

    S2-1: only an EXPLICIT shift suppresses recall (legacy ``shift`` from old
    checkpoints counts as explicit). ``shift_inferred`` keeps recall ON —
    disabling recall the instant context is lost is precisely backwards.
    """
    cons = {str(c).lower() for c in (hard_constraints or []) if c}
    if cons.intersection({"audit_only", "read_only"}):
        return True
    if (intent_mode or "").strip().lower() in ("shift", "shift_explicit"):
        return True
    return False


def should_quarantine_documents_search(
    *,
    intent_mode: str = "",
    hard_constraints: list[str] | None = None,
    active_attachments: list[dict[str, Any]] | None = None,
) -> bool:
    """True when broad kazma-data/documents searches should be blocked."""
    if should_suppress_memory_recall(
        intent_mode=intent_mode, hard_constraints=hard_constraints
    ):
        return True
    # Always prefer attachment-first when attachments exist
    if active_attachments:
        return True
    return False


# Scratchpad mutation buffer (tool → tool_worker merge). Keyed by thread_id.
# Bounded: turns that abort before the drain (exception, abandoned HITL
# interrupt, /abort) would otherwise leak their buffer forever.
_MAX_SCRATCHPAD_THREADS = 256
_scratchpad_buffers: dict[str, dict[str, str]] = {}
_scratchpad_thread_ctx: ContextVar[str | None] = ContextVar(
    "kazma_scratchpad_thread", default=None
)


def bind_scratchpad_thread(thread_id: str) -> Token:
    return _scratchpad_thread_ctx.set(thread_id or "")


def reset_scratchpad_thread(token: Token) -> None:
    try:
        _scratchpad_thread_ctx.reset(token)
    except Exception:
        pass


def apply_scratchpad_write(key: str, finding: str) -> str:
    """Called by the update_scratchpad tool — buffers until tool_worker merges.

    S1-2: also writes through to the durable artifact store (same process
    restart / corrupt-checkpoint survival as proposals). The store write is
    best-effort — the in-process buffer remains the live merge path.
    """
    tid = _scratchpad_thread_ctx.get() or "_default"
    key_s = str(key or "").strip()[:80]
    if not key_s:
        return "Error: key must be non-empty"
    val = str(finding or "").strip()[:4000]
    # Shown again every turn of the chat: a finding written by a turn that
    # had read outside text carries its tag, so the turn that reads it has
    # read outside text too; one of a turn that read none taints nothing
    # (memory.outside_source.note_stamp, 2026-12).
    from kazma_core.memory.outside_source import note_stamp, note_tag

    tag = note_tag(note_stamp("update_scratchpad"), val)
    if tag:
        val = f"{tag} {val}"[:4000]
    while len(_scratchpad_buffers) > _MAX_SCRATCHPAD_THREADS:
        _scratchpad_buffers.pop(next(iter(_scratchpad_buffers)), None)
    buf = _scratchpad_buffers.setdefault(tid, {})
    buf[key_s] = val
    _store_err = ""
    try:
        from kazma_core.agent.artifacts import get_artifact_store
        from kazma_core.safety.hitl import get_current_tenant_id
        from kazma_core.spaces.scope import spaces_enforced

        # Once Spaces is enforced a note is filed in the space this step is
        # bound to, as a draft is (the store asks the scope when no tenant is
        # named), never under a tenant value an older checkpoint left in the
        # context. Not enforced: the bound tenant, exactly as before.
        get_artifact_store().put_scratchpad(
            None if spaces_enforced() else get_current_tenant_id(), tid, key_s, val
        )
    except Exception as exc:  # store down must not break the live buffer
        _store_err = f" (durable store write failed: {exc.__class__.__name__})"
    return f"Scratchpad saved: {key_s} ({len(val)} chars). Survives context trim.{_store_err}"


def drain_scratchpad_writes(thread_id: str) -> dict[str, str]:
    """Pop buffered writes for *thread_id* (merge into SupervisorState.scratchpad)."""
    tid = thread_id or "_default"
    return dict(_scratchpad_buffers.pop(tid, {}) or {})


def filter_file_search_path(path: str) -> str | None:
    """Return an error string if *path* is quarantined for this turn; else None."""
    ctx = get_active_turn_context()
    if not ctx.get("quarantine_documents_search"):
        return None
    p = (path or ".").replace("\\", "/").lower()
    # Allow explicit active attachment filenames anywhere
    atts = ctx.get("active_attachments") or []
    for a in atts:
        name = str(a.get("filename") or a.get("path") or "").lower()
        if name and name in p:
            return None
    # Quarantine bulk document store / gold corpora
    banned_fragments = (
        str(_paths_data_dir() / "documents"),
        "kazma-data\\documents",
        "/documents/",
        "\\documents\\",
    )
    if any(b in p for b in banned_fragments) or p.rstrip("/").endswith("documents"):
        names = [
            str(a.get("filename") or a.get("path") or "")
            for a in atts
            if a.get("filename") or a.get("path")
        ]
        hint = (
            f" Active attachments only: {', '.join(names[:5])}."
            if names
            else " Read the active attachment first."
        )
        return (
            "BLOCKED: broad search under documents/ is quarantined this turn "
            "(topic shift / audit_only / active attachment preferred)."
            f"{hint} Use read_document / file_read on the active file path."
        )
    return None


def _tool_name_from_def(td: dict[str, Any]) -> str:
    if not isinstance(td, dict):
        return ""
    if td.get("name"):
        return str(td["name"])
    fn = td.get("function")
    if isinstance(fn, dict) and fn.get("name"):
        return str(fn["name"])
    return ""


def _is_write_execute_tool(name: str) -> bool:
    n = (name or "").strip()
    if not n:
        return False
    if n in WRITE_EXECUTE_TOOL_NAMES:
        return True
    # MCP tools: block write/exec-ish names under audit_only
    if n.startswith("mcp__") and _MCP_WRITE_RE.search(n):
        return True
    low = n.lower()
    for banned in (
        "write",
        "delete",
        "generate_",
        "send_file",
        "shell_exec",
        "file_write",
        "file_delete",
        "move_file",
    ):
        if banned in low:
            return True
    return False


def is_tool_allowed_under_constraints(
    name: str,
    hard_constraints: list[str] | None,
) -> bool:
    """Return False if *name* is structurally forbidden this turn."""
    cons = {str(c).lower() for c in (hard_constraints or []) if c}
    if not cons:
        return True
    n = (name or "").strip()
    if not n:
        return False
    # Strict allowlist when audit/read-only is active (YOLO cannot expand this).
    if cons.intersection({"audit_only", "read_only", "no_code_change", "no_writes"}):
        if n in audit_only_allowlist():
            return True
        # MCP read-ish names only
        if n.startswith("mcp__") and not _MCP_WRITE_RE.search(n):
            # still block filesystem write MCP even if regex misses
            if any(x in n.lower() for x in ("write", "delete", "move", "create")):
                return False
            return "read" in n.lower() or "list" in n.lower() or "get" in n.lower()
        return False
    if n in ("send_email", "email_send") and cons.intersection(SEND_LIMITS):
        return False
    if n == "send_file" and cons.intersection(("no_send", "send_taken_back")):
        return False
    if n == "send_message" and "send_taken_back" in cons:
        return False
    if _is_write_execute_tool(n) and cons.intersection(
        {"audit_only", "read_only", "no_code_change", "no_writes"}
    ):
        # Deliberately NOT AUDIT_ONLY_CONSTRAINTS here — that set includes
        # no_send, which used to strip every write/exec tool (file_write,
        # shell_exec, memory_store, …) when the user only asked not to be
        # messaged on Telegram/email.
        return False
    return True


def filter_tools_for_constraints(
    tool_definitions: list[dict[str, Any]] | None,
    hard_constraints: list[str] | None,
) -> list[dict[str, Any]]:
    """Filter tool schemas under hard_constraints (strict allowlist for audit_only)."""
    tools = list(tool_definitions or [])
    if not tools:
        return tools
    cons = {str(c).lower() for c in (hard_constraints or []) if c}
    if not cons.intersection(AUDIT_ONLY_CONSTRAINTS):
        return tools

    filtered: list[dict[str, Any]] = []
    dropped: list[str] = []
    for td in tools:
        name = _tool_name_from_def(td)
        if is_tool_allowed_under_constraints(name, list(cons)):
            filtered.append(td)
        else:
            dropped.append(name or "?")
    if dropped:
        logger.info(
            "[turn_input] Allowlist filter removed %d tool(s) under constraints=%s: kept=%s dropped=%s",
            len(dropped),
            sorted(cons),
            [_tool_name_from_def(t) for t in filtered][:20],
            dropped[:20],
        )
    return filtered


def resolve_trim_token_budget(
    *,
    last_model: str | None = None,
    default: int | None = None,
) -> int:
    """Token budget for deterministic mid-turn trimming (chars/4 estimate).

    Default: the context window, ``max(4000, window × 0.95)`` (the rest is
    the reply's). Until 2026-10-18 it was ``min(24000, window × 0.6)``, kept
    from the 2026-08-30 context-integrity plan until real traffic was read:
    on the live install (a 1,000,000-token window) a day-long Telegram chat
    was trimmed to its latest message on every step, the model read 67 posts
    three times in one turn and lost the goal of the chat. The owner's
    decision that day: the context is the window. ``default`` caps it (a
    caller's own smaller budget).

    Operator override: ConfigStore key ``agent.trim.token_budget`` — an
    absolute budget (clamped to [4000, window × 0.95] so a misconfiguration
    cannot exceed the context window or trim to nothing). Live-read.
    """
    try:
        from kazma_core.token_counter import resolve_context_window

        window = resolve_context_window(None, last_model)
        ceiling = int(window * 0.95)
        base = max(4000, ceiling if default is None else min(int(default), ceiling))
        try:
            from kazma_core.config_store import get_config_store

            raw = get_config_store().get("agent.trim.token_budget", None)
            if raw is not None and str(raw).strip():
                configured = int(float(raw))
                if configured > 0:
                    base = max(4000, min(configured, int(window * 0.95)))
        except Exception:
            pass
        return base
    except Exception:
        return default if default is not None else 24000


def trim_messages_deterministic(
    messages: list[dict[str, Any]] | None,
    *,
    max_tokens: int = 24000,
    keep_last_tool_rounds: int = 8,
    active_goal: str = "",
    working_memory_block: str = "",
) -> list[dict[str, Any]]:
    """Deterministically trim history without LLM summarization.

    Preserves, in order:
      1. System messages that are anchors (working memory, personality, env)
      2. The Turn-0 user prompt (latest user message, or synthetic from active_goal)
      3. The last N assistant/tool interaction rounds after that user message

    Middle execution history is dropped (not summarized).
    """
    from kazma_core.summarizer import _normalize_msg, estimate_tokens

    if not messages:
        return []

    normalized = [_normalize_msg(m) for m in messages]
    if estimate_tokens(normalized) <= max_tokens:
        # Still ensure working-memory system block is present when provided.
        if working_memory_block and not any(
            opens_with(m, WORKING_MEMORY_MARKER) for m in normalized
        ):
            normalized.insert(0, {"role": "system", "content": working_memory_block})
        return _drop_orphan_tool_messages(normalized)

    # Partition
    system_msgs = [m for m in normalized if m.get("role") == "system"]
    # Prefer a single working-memory block (drop older duplicates)
    wm_msgs = [m for m in system_msgs if opens_with(m, WORKING_MEMORY_MARKER)]
    other_system = [m for m in system_msgs if not opens_with(m, WORKING_MEMORY_MARKER)]
    # Cap non-WM system noise (memory injects grow) — keep first env + last few
    if len(other_system) > 6:
        other_system = other_system[:2] + other_system[-4:]
    if working_memory_block:
        anchor_system = [{"role": "system", "content": working_memory_block}] + other_system
    elif wm_msgs:
        anchor_system = [wm_msgs[-1]] + other_system
    else:
        anchor_system = other_system

    # Find latest user index
    latest_user_idx = -1
    for i in range(len(normalized) - 1, -1, -1):
        if normalized[i].get("role") == "user":
            latest_user_idx = i
            break

    if latest_user_idx >= 0:
        turn0_user = dict(normalized[latest_user_idx])
        tail = normalized[latest_user_idx + 1 :]
    else:
        # Reconstruct user from active_goal if history lost it
        goal = (active_goal or "").strip()
        turn0_user = {
            "role": "user",
            "content": goal or "(active goal unavailable — check working memory)",
        }
        tail = [m for m in normalized if m.get("role") in ("assistant", "tool", "function")]

    # Keep last N tool rounds: each "round" ≈ assistant (optional tool_calls) + following tools
    # Simpler: keep last keep_last_tool_rounds*2 messages from tail (assistant+tool pairs)
    keep_n = max(2, int(keep_last_tool_rounds) * 2)
    if len(tail) > keep_n:
        tail = tail[-keep_n:]

    trimmed = anchor_system + [turn0_user] + tail
    # Drop dangling tool messages whose parent assistant tool_calls were sliced away.
    trimmed = _drop_orphan_tool_messages(trimmed)

    # If still over budget, drop older tool bodies harder
    if estimate_tokens(trimmed) > max_tokens:
        hardened: list[dict[str, Any]] = []
        for m in trimmed:
            if m.get("role") in ("tool", "function"):
                content = m.get("content", "")
                if isinstance(content, str) and len(content) > 800:
                    m = dict(m)
                    m["content"] = (
                        content[:800]
                        + f"\n\n[Tool output truncated from {len(content)} chars — deterministic trim]"
                    )
            hardened.append(m)
        trimmed = hardened

    # Last resort: keep only anchor + user + last 4 messages
    if estimate_tokens(trimmed) > max_tokens:
        non_sys = [m for m in trimmed if m.get("role") != "system"]
        user = next((m for m in non_sys if m.get("role") == "user"), turn0_user)
        rest = [m for m in non_sys if m is not user][-4:]
        trimmed = anchor_system + [user] + rest
        trimmed = _drop_orphan_tool_messages(trimmed)

    if latest_user_idx > 0:
        trimmed = _with_conversation_skeleton(
            trimmed, normalized[:latest_user_idx], anchor_count=len(anchor_system),
            max_tokens=max_tokens,
        )

    logger.info(
        "[turn_input] Deterministic trim: %d → %d msgs (~%d tokens budget=%d)",
        len(normalized),
        len(trimmed),
        estimate_tokens(trimmed),
        max_tokens,
    )
    return trimmed


#: Earlier turns kept by the trim: at most this many messages, each shortened
#: to this many characters.
_SKELETON_MAX_MESSAGES = 16
_SKELETON_MAX_CHARS = 1500


def _with_conversation_skeleton(
    trimmed: list[dict[str, Any]],
    earlier: list[dict[str, Any]],
    *,
    anchor_count: int,
    max_tokens: int,
) -> list[dict[str, Any]]:
    """The trimmed context with the earlier turns' requests and replies, as
    many as fit, newest first: the user's messages and the assistant's plain
    replies, no tool chains (they are what made the context too big).

    The trim kept the latest message and its tool rounds and dropped every
    earlier turn. Live 2026-10-18 (Telegram): over a day-long chat building
    a PDF archive of the X posts, "send me the file here" reached the model
    with nothing before it -- it listed the workspace, read the posts again
    and asked which file was meant; the turns that made and named the PDF
    were gone. These are the conversation the user sees, kept in order
    between the anchors and the latest message.
    """
    from kazma_core.agent.message_authors import carry_author
    from kazma_core.agent.turn_identity import carry
    from kazma_core.summarizer import estimate_tokens

    picked: list[dict[str, Any]] = []
    budget_left = max_tokens - estimate_tokens(trimmed)
    for m in reversed(earlier):
        if len(picked) >= _SKELETON_MAX_MESSAGES or budget_left <= 0:
            break
        role = m.get("role")
        content = m.get("content")
        if role == "user" and isinstance(content, list):
            content = extract_latest_user_text([m], image_marker=False)
        if role not in ("user", "assistant") or not isinstance(content, str) or not content.strip():
            continue
        if role == "assistant" and m.get("tool_calls"):
            continue
        if role == "user" and content.lstrip().startswith("SYSTEM:"):
            continue
        text = content if len(content) <= _SKELETON_MAX_CHARS else (
            content[:_SKELETON_MAX_CHARS] + " …[shortened by the context trim]"
        )
        # The turn's id stays, and so does who said it: another member's
        # message must not read as the asker's (message_authors).
        kept = carry_author(m, carry(m, {"role": role, "content": text}))
        cost = estimate_tokens([kept])
        if cost > budget_left:
            break
        picked.append(kept)
        budget_left -= cost
    if not picked:
        return trimmed
    picked.reverse()
    # A turn starts with its question: an assistant reply first would read as
    # an answer to nothing.
    while picked and picked[0]["role"] != "user":
        picked.pop(0)
    return trimmed[:anchor_count] + picked + trimmed[anchor_count:]


def _drop_orphan_tool_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Remove tool/function rows that no longer follow an assistant tool_calls."""
    out: list[dict[str, Any]] = []
    pending_ids: set[str] = set()
    for m in messages:
        role = m.get("role")
        if role == "assistant":
            pending_ids = set()
            for tc in m.get("tool_calls") or []:
                if isinstance(tc, dict):
                    tid = str(tc.get("id") or "")
                    if tid:
                        pending_ids.add(tid)
            out.append(m)
        elif role in ("tool", "function"):
            tid = str(m.get("tool_call_id") or m.get("id") or "")
            if pending_ids and tid and tid not in pending_ids:
                continue
            if not pending_ids and tid:
                # No open tool_calls parent in the kept window — drop orphan.
                continue
            out.append(m)
        else:
            pending_ids = set()
            out.append(m)
    return out


def contentful_turn_count(msgs: list[dict[str, Any]]) -> int:
    """Count user/assistant turns that carry real text (not empty tool shells)."""
    n = 0
    for m in msgs:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        if role not in ("user", "assistant"):
            continue
        if m.get("tool_calls"):
            continue
        content = m.get("content")
        if isinstance(content, str) and content.strip():
            n += 1
        elif isinstance(content, list) and content:
            n += 1
    return n


def normalize_history_messages(raw: list[Any] | None) -> list[dict[str, Any]]:
    """Project UI/session rows into graph-safe message dicts. A user row keeps
    its turn's id (``agent/turn_identity.py``) and its author
    (``agent/message_authors.py``); neither is sent to a model."""
    from kazma_core.agent.message_authors import AUTHOR
    from kazma_core.agent.turn_identity import KEY as TURN_UID

    if not raw:
        return []
    out: list[dict[str, Any]] = []
    for m in raw:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        if role not in ("system", "user", "assistant", "tool"):
            continue
        # Skip empty pending assistant placeholders
        content = m.get("content")
        if (
            role == "assistant"
            and not m.get("tool_calls")
            and not (isinstance(content, str) and content.strip())
            and m.get("pending")
        ):
            continue
        row = {
            k: v
            for k, v in m.items()
            if k in ("role", "content", "tool_calls", "tool_call_id", "name", TURN_UID, AUTHOR)
        }
        out.append(row)
    try:
        from kazma_core.agent.graph_builder import sanitize_tool_chains

        return sanitize_tool_chains(out)
    except Exception:
        return out


async def load_checkpoint_messages(
    graph: Any,
    config: dict[str, Any],
) -> list[dict[str, Any]]:
    """Load and sanitize messages from the LangGraph checkpointer."""
    if graph is None or getattr(graph, "checkpointer", None) is None:
        return []
    try:
        snap = await graph.aget_state(config)
        prior = list((snap.values or {}).get("messages") or []) if snap else []
    except Exception as exc:
        logger.debug("[turn_input] aget_state failed: %s", exc)
        return []

    if not prior:
        return []

    try:
        from kazma_core.agent.graph_builder import sanitize_tool_chains

        return sanitize_tool_chains(prior)
    except Exception:
        return prior


def same_user_turn(last: Any, incoming: dict[str, Any]) -> bool:
    """Equal words are a retry only for the same ID, or the same speaker when both IDs are absent."""
    from kazma_core.agent.message_authors import author_of
    from kazma_core.agent.turn_identity import uid_of

    if not isinstance(last, dict) or last.get("role") != "user":
        return False
    previous, current = uid_of(last), uid_of(incoming)
    if previous != current or (not current and author_of(last) != author_of(incoming)):
        return False
    return extract_latest_user_text([last], image_marker=False) == (incoming["content"] or "").strip()


def _comparable(rows: list[Any] | None, ckpt: list[dict[str, Any]]) -> list[Any]:
    """The transcript *rows* that show whether turns are missing in *ckpt*: all,
    or once Kazma shortened it on purpose (:data:`COMPACTED`), those
    from the oldest question it kept. A turn without an id behind that one is a
    quick command: no checkpoint holds it. In a chat from before turn ids that
    question goes by its words, at the last place where the questions kept
    follow each other."""
    from kazma_core.agent.steer import is_question
    from kazma_core.agent.turn_identity import COMPACTED, uid_of

    rows = [m for m in rows or [] if isinstance(m, dict)]
    if not any(m.get(COMPACTED) for m in ckpt):
        return rows
    asked = [m for m in ckpt if is_question(m)]
    if not asked:
        return []
    named = uid_of(asked[0])
    key = uid_of if named else lambda m: m.get("content")
    kept = [key(m) for m in asked]

    def is_turn(m: dict[str, Any]) -> bool:
        return bool(uid_of(m)) or not named and (
            key(m) == kept[0] or not str(m.get("content") or "").startswith("/"))

    turns = [(i, key(m)) for i, m in enumerate(rows) if is_question(m) and is_turn(m)]
    starts = [n for n, (_i, said) in enumerate(turns) if said == kept[0]]
    if not starts:
        return []
    start = next((n for n in reversed(starts)
                  if [said for _i, said in turns[n:n + len(kept)]] == kept), starts[-1])
    out: list[Any] = []
    counts = True
    for m in rows[turns[start][0]:]:
        if is_question(m):
            counts = is_turn(m)
        if counts:
            out.append(m)
    return out


async def build_turn_messages(
    graph: Any,
    config: dict[str, Any],
    *,
    user_text: str,
    system_messages: list[dict[str, Any]] | None = None,
    fallback_history: list[dict[str, Any]] | None = None,
    turn_uid: str = "",
) -> list[dict[str, Any]]:
    """Assemble the full message list for one new user turn.

    *turn_uid*: the turn's id its surface gave its stored row
    (``agent/turn_identity.py``); the new user message carries it.

    Priority:
      1. Checkpoint history when it is the richest source (tool-aware)
      2. Session/UI fallback when checkpoint is empty OR thinner (restart gap),
         counted from what the last shortening kept (:func:`_comparable`)
      3. Earlier turns' notes dropped, this turn's system_messages prepended
         (``turn_notes``; the base prompt only when not already present)
      4. The new user message always last

    SessionManager is the UI projection; after restart it often has more
    conversational turns than a thin/empty checkpoint — that continuity
    must win for "Proceed" / same-session work.
    """
    ckpt = await load_checkpoint_messages(graph, config)
    session_hist = normalize_history_messages(fallback_history)

    ckpt_n = contentful_turn_count(ckpt)
    sess_n = contentful_turn_count(normalize_history_messages(_comparable(fallback_history, ckpt)))

    if not ckpt:
        prior = session_hist
        if prior:
            logger.info(
                "[turn_input] checkpoint empty — using session history (%d contentful turns)",
                contentful_turn_count(session_hist),
            )
    elif sess_n > ckpt_n + 1:
        # Session is meaningfully richer (common after restart / failed turns
        # that never wrote full checkpoint state). Prefer session text history
        # so "Proceed" still sees the task the user already gave.
        prior = session_hist
        logger.warning(
            "[turn_input] session history richer than checkpoint "
            "(session=%d contentful, checkpoint=%d) — using session for continuity",
            sess_n,
            ckpt_n,
        )
    else:
        prior = ckpt

    # A new turn starts without the earlier turns' notes (turn_notes): the
    # checkpoint saved them with their turn, and kept they stacked one copy a
    # turn while the stale ones contradicted this one.
    out: list[dict[str, Any]] = strip_turn_notes(list(prior))

    # This turn's notes: a turn note of each kind once; anything else (the
    # base prompt) only when the history does not already hold it. The first
    # 80 characters of every note of one kind are the same, so that dedupe
    # threw away each later turn's fresh environment block.
    if system_messages:
        existing_sys = {
            (m.get("content") or "")[:80]
            for m in out
            if isinstance(m, dict) and m.get("role") == "system"
        }
        kinds_added: set[str] = set()
        to_prepend: list[dict[str, Any]] = []
        for sm in system_messages:
            if not isinstance(sm, dict) or sm.get("role") != "system":
                continue
            kind = note_kind(sm)
            if kind is not None:
                if kind not in kinds_added:
                    kinds_added.add(kind)
                    to_prepend.append(sm)
                continue
            key = (sm.get("content") or "")[:80]
            if key and key not in existing_sys:
                to_prepend.append(sm)
                existing_sys.add(key)
        if to_prepend:
            # Keep base system first if present in out
            if out and isinstance(out[0], dict) and out[0].get("role") == "system":
                out = [out[0], *to_prepend, *out[1:]]
            else:
                out = [*to_prepend, *out]

    from kazma_core.agent.message_authors import stamp_author
    from kazma_core.agent.turn_identity import stamp

    incoming = stamp_author(stamp({"role": "user", "content": user_text}, turn_uid))
    if out and same_user_turn(out[-1], incoming):
        # Keep a retry's attachments. open_turn may stamp the copy, never the checkpoint.
        out[-1] = dict(out[-1])
    else:
        out.append(incoming)
    return out
