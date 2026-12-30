"""Conversation Pacing — Manages conversational flow and timing.

Enforces cultural norms around greeting phases, transition timing,
and response delays to create natural-feeling conversations.
"""

from __future__ import annotations

import logging
import random
import re
from dataclasses import dataclass
from enum import Enum
from typing import Any

from kazma_core.documents.arabic import fold_for_search, fold_keeping_word_ends
from kazma_core.memory.denial_adds import _THERE
from kazma_core.memory.episode_text import (
    _FAREWELL_PATTERNS,
    _GREETING_PHRASES as _GREETING_PATTERNS,
    _courtesy_phrase,
)
from kazma_core.memory.pasted_text import _MY_PEOPLE_AR_RAW
from kazma_core.memory.query_terms import closed_word, text_words

__all__ = ["ConversationPacing", "ConversationTurn", "Intent", "PacingState", "TransitionDecision"]

logger = logging.getLogger(__name__)


# ── Intent detection ──────────────────────────────────────────────────


class Intent(Enum):
    """Detected conversational intent."""

    GREETING = "greeting"
    INQUIRY = "inquiry"
    TRANSACTION = "transaction"
    FAREWELL = "farewell"
    UNKNOWN = "unknown"


class TransitionDecision(Enum):
    """Decision on whether to transition from social to transactional phase."""

    STAY_SOCIAL = "stay_social"
    READY_TO_TRANSITION = "ready_to_transition"
    SKIP_TO_TRANSACTION = "skip_to_transaction"


# ── Kuwaiti greeting patterns ─────────────────────────────────────────
# Greetings and farewells are the one list in memory.episode_text. A ready
# reply is sent only when the whole message is one of them.

#: What Arabic writes onto the end of a word: "me", "you", "it", "them".
_ENDINGS = ("", "ني", "نا", "ك", "ج", "كم", "كما", "كن", "ه", "ها", "هم", "هما")
_TRANSACTION_PATTERNS = frozenset({
    "ممكن", "كيف اقدر", "وين اقدر", "الطلب", "الفاتوره", "السعر",
    *("عندي " + thing + more for thing in ("طلب", "استفسار") for more in ("", "ات", "ين")),
    *(base + ending for base in ("كم سعر", "هل يمكن", "شلون اسوي", "اريد", "ابغي", "ابغا", "بغيت") for ending in _ENDINGS),
})
_QUESTIONS = frozenset({"شلون", "كيف", "وين", "ليش", "شنو", "هل"})
_WANT = frozenset("ابي" + ending for ending in ("", "ك", "ج", "كم", "ه", "ها", "هم"))
_HEADS = _QUESTIONS | _WANT | {pattern.split()[0] for pattern in _TRANSACTION_PATTERNS}
_OPENERS = {phrase.split()[-1] for phrase in _GREETING_PATTERNS} | {
    "انا", "بعد", "الحين", "اليوم", "طيب", "زين", "بس", "سمحت", "سمحتي", "فضلك", "رجاء", "كاظمه",
}
_NOT = frozenset({"غير", "مو", "ما", "لا", "لم", "لن"})
#: What says something of a father, after "أبي": where he is, how he is, his
#: name. Never a thing one asks for.
_OF_HIM = (_THERE | _NOT | set("في عند عنده هو اسمه عمره رحمه الله مسافر مريض تعبان مشغول متقاعد نايم بخير توفي".split())) - {"غير"}
_MY_PEOPLE = frozenset(map(fold_for_search, _MY_PEOPLE_AR_RAW))
_CLAUSE_END = re.compile(r"[.,،؛;:!؟?\n]+")


def _of_him(word: str, written: str) -> bool:
    if word in _OF_HIM or closed_word(word, _MY_PEOPLE)[0]:  # "أبي وأمي"
        return True
    if word[0] in "ات" and word.endswith("ي") and not written.endswith("ي"):  # "اشترى", not "أشتري"
        return True
    # A verb of his ("يشتغل"), not one done to me ("يوصلني") nor a day.
    return len(word) >= 3 and word.startswith("ي") and not word.startswith("يوم") and not word.endswith(("ني", "لي"))


def _request(words: list[str], written: list[str]) -> bool:
    """Whether one clause asks for something. In the Gulf "I want" and "my
    father" are written alike ("أبي"): one that opens its clause is a request
    unless what follows speaks of him. A request read as talk is left undone;
    talk read as a request only gets "what can I do for you?"."""
    for i, word in enumerate(words):
        before = words[i - 1] if i else ""
        if before in _NOT:
            continue
        if word in _TRANSACTION_PATTERNS or " ".join(words[i:i + 2]) in _TRANSACTION_PATTERNS:
            return True
        if word not in _WANT:
            continue
        said = fold_for_search(written[i])
        if said != word:  # "and"/"so" written onto it; "لأبيك" is "to your father"
            opens = said[0] in "وف" and not closed_word(before, _MY_PEOPLE | {"انا"})[1]
        else:
            opens = not i or before in _OPENERS
        if opens and (word != "ابي" or i + 1 < len(words) and not _of_him(words[i + 1], written[i + 1])):
            return True
    return False


# ── Data models ───────────────────────────────────────────────────────


@dataclass
class ConversationTurn:
    """A single turn in the conversation."""

    role: str  # "user" or "assistant"
    text: str
    intent: Intent = Intent.UNKNOWN
    timestamp: float | None = None


@dataclass
class PacingState:
    """Tracks pacing state for a conversation."""

    greeting_count: int = 0
    transaction_attempted: bool = False
    social_phase_complete: bool = False
    last_intent: Intent = Intent.UNKNOWN
    turn_count: int = 0

    @property
    def is_in_social_phase(self) -> bool:
        """True if still in greeting/social phase."""
        return not self.social_phase_complete


# ── Public API ────────────────────────────────────────────────────────


class ConversationPacing:
    """Manages conversational flow and timing.

    Enforces:
    - Minimum greeting exchanges before transactions
    - Appropriate response delays based on formality
    - Cultural event awareness (Ramadan extends social phase)
    - User override support (user can skip to transaction)
    """

    def __init__(
        self,
        min_greetings: int = 2,
        max_greeting_tokens: int = 500,
    ) -> None:
        self.min_greetings = min_greetings
        self.max_greeting_tokens = max_greeting_tokens
        self._state = PacingState()

    @property
    def state(self) -> PacingState:
        """Current pacing state."""
        return self._state

    def reset(self) -> None:
        """Reset pacing state for a new conversation."""
        self._state = PacingState()

    def detect_intent(self, text: str) -> Intent:
        """Detect the intent of a user message.

        Returns the most likely intent based on pattern matching.
        """
        text = text.strip()
        phrase = _courtesy_phrase(text)

        # The whole message is a goodbye. "باي" inside "ايباي" is not.
        if phrase in _FAREWELL_PATTERNS:
            return Intent.FAREWELL

        words: set[str] = set()
        for clause in _CLAUSE_END.split(text):
            written = text_words(fold_keeping_word_ends(clause))
            folded = [fold_for_search(word) for word in written]
            heads = [closed_word(word, _HEADS)[1] or word for word in folded]
            if _request(heads, written):
                return Intent.TRANSACTION
            words.update(heads)

        # The whole message is a greeting. "هلا" before a question is not.
        if phrase in _GREETING_PATTERNS:
            return Intent.GREETING

        # Check for inquiry (question marks or question words)
        if "?" in text or "؟" in text or _QUESTIONS.intersection(words):
            return Intent.INQUIRY

        return Intent.UNKNOWN

    async def should_transition_to_transaction(
        self,
        conversation: list[dict[str, Any]],
        user_intent: Intent | None = None,
        greeting_extension: int = 0,
    ) -> TransitionDecision:
        """Determine whether to transition from social to transactional phase.

        Rules:
        - Minimum greeting exchanges before any transaction
        - If user explicitly requests transaction, skip to it
        - During Ramadan/Eid, extend greeting phase (greeting_extension)
        - Respect user's pace (don't rush)

        Args:
            conversation: List of {"role": "user"|"assistant", "text": "..."} dicts.
            user_intent: Detected intent of the latest user message.
            greeting_extension: Extra greetings required (from cultural context).

        Returns:
            TransitionDecision indicating what to do.
        """
        # If user explicitly wants a transaction, allow it immediately
        if user_intent == Intent.TRANSACTION:
            logger.info("User explicitly requested transaction — skipping social phase")
            self._state.transaction_attempted = True
            return TransitionDecision.SKIP_TO_TRANSACTION

        # Count greeting turns
        greeting_count = 0
        for turn in conversation:
            if turn.get("role") == "user":
                intent = self.detect_intent(turn.get("text", ""))
                if intent == Intent.GREETING:
                    greeting_count += 1

        self._state.greeting_count = greeting_count
        self._state.turn_count = len(conversation)

        required_greetings = self.min_greetings + greeting_extension

        if greeting_count < required_greetings:
            logger.info(
                "Greeting phase: %d/%d (extension=%d) — staying social",
                greeting_count,
                required_greetings,
                greeting_extension,
            )
            return TransitionDecision.STAY_SOCIAL

        # Enough greetings — ready to transition
        self._state.social_phase_complete = True
        logger.info(
            "Greeting phase complete: %d/%d greetings — ready for transaction",
            greeting_count,
            required_greetings,
        )
        return TransitionDecision.READY_TO_TRANSITION

    def calculate_response_delay(self, formality: Any = None) -> float:
        """Calculate appropriate response delay in seconds.

        More formal responses are slightly slower (not instant).
        This creates a natural conversational rhythm.

        Args:
            formality: FormalityLevel enum or string. If None, uses normal delay.

        Returns:
            Delay in seconds (0.3 – 1.5 range).
        """
        # Base delay range
        min_delay = 0.3
        max_delay = 1.5

        # Determine formality factor
        formality_str = ""
        if hasattr(formality, "value"):
            formality_str = formality.value
        elif isinstance(formality, str):
            formality_str = formality

        if "very_formal" in formality_str:
            # Very formal: slightly slower
            return random.uniform(0.8, max_delay)
        elif "formal" in formality_str:
            # Formal: moderate delay
            return random.uniform(0.6, 1.2)
        elif "casual" in formality_str:
            # Casual: quicker
            return random.uniform(min_delay, 0.6)
        else:
            # Normal: standard range
            return random.uniform(0.4, 1.0)

    def get_greeting_response(
        self,
        dialect: str = "kw",
        is_ramadan: bool = False,
        is_eid: bool = False,
        greeting_number: int = 1,
    ) -> str:
        """Generate an appropriate greeting response.

        Args:
            dialect: Dialect code for response style.
            is_ramadan: Whether it's Ramadan.
            is_eid: Whether it's Eid.
            greeting_number: Which greeting exchange this is (1-based).

        Returns:
            Culturally appropriate greeting response.
        """
        if is_eid:
            if greeting_number == 1:
                return "عيد مبارك عليكم! كل عام وأنتم بخير"
            return "تقبل الله منا ومنكم"

        if is_ramadan:
            if greeting_number == 1:
                return "رمضان كريم! عساك من عواده"
            return "اللهم بلغنا رمضان"

        # Default Kuwaiti greetings
        responses = [
            "الحمد لله بخير",
            "الله يسلمك",
            "تمام الحمد لله",
            "بخير الله يخليك",
        ]
        idx = min(greeting_number - 1, len(responses) - 1)
        return responses[idx]

    def get_greeting_reply(
        self,
        text: str,
        *,
        is_ramadan: bool = False,
        is_eid: bool = False,
    ) -> str:
        """Type-matched greeting reply (2026-08-15 Majlis fix).

        The reply must relate to WHAT the user said: وعليكم السلام answers
        السلام عليكم — not "الحمد لله بخير" (an answer to شلونك). Greeting
        subtype is detected from *text*; Ramadan/Eid replies still take
        precedence (mirrors get_greeting_response).
        """
        import random

        if is_eid:
            return "عيد مبارك عليكم! كل عام وأنتم بخير"
        if is_ramadan:
            return "رمضان كريم! عساك من عواده"

        t = _courtesy_phrase(text)
        # Ordered: most specific greeting first (السلام عليكم before هلا).
        replies_by_type: list[tuple[tuple[str, ...], tuple[str, ...]]] = [
            (("السلام عليكم", "سلام عليكم"), ("وعليكم السلام ورحمة الله وبركاته", "وعليكم السلام")),
            (("صباح الخير", "صباح الورد"), ("صباح النور ☀️", "صباح الخيرات")),
            (("مساء الخير", "مساء الورد"), ("مساء النور 🌙", "مساء الخيرات")),
            (
                ("مرحبا", "مرحب", "مرحبتين", "أهلا", "اهلا", "هلا", "حياك"),
                ("هلا والله، حياك الله", "أهلا وسهلا", "مرحبتين"),
            ),
            (
                ("شلونك", "شلونكم", "كيف حالك", "كيفك", "كيفكم", "شخبارك", "عساك طيب"),
                ("الحمد لله بخير، وأنت شحالك؟", "تمام الحمد لله", "بخير الله يخليك"),
            ),
            (("الحمد لله", "الله يسلمك", "تمام الحمد"), ("الله يسلمك", "تسلم", "الحمد لله")),
        ]
        for patterns, replies in replies_by_type:
            if any(p in t for p in patterns):
                return random.choice(replies)
        return "هلا والله، حياك الله"

    def should_allow_transaction(self, text: str) -> bool:
        """Check if the user is trying to initiate a transaction.

        Used to detect when the user wants to skip social pleasantries.
        """
        intent = self.detect_intent(text)
        return intent == Intent.TRANSACTION
