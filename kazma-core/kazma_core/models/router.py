"""Multi-model routing — selects the best model per task.

Classifies user messages into task profiles (reasoning, coding, fast, default)
and routes to the optimal model. Config-driven via kazma.yaml.

Usage:
    router = ModelRouter.from_config(kazma_yaml["models"])
    profile = ModelRouter.classify("write a Python function to sort a list")
    spec = router.route(profile)
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from kazma_core.documents.arabic import FILE_WORD_CHARS, fold_for_search
from kazma_core.memory.query_terms import closed_word, normalised_word, text_words

__all__ = ["ModelRouter", "ModelSpec", "TaskProfile", "classify_prompt"]

logger = logging.getLogger(__name__)

_VISION = frozenset("""
    image photo picture screenshot diagram ocr photograph
    صوره صور صورتين صورتان سكرينشوت مخطط
""".split())
_REASONING = frozenset("""
    why explain compare analyze analyse architecture design plan strategy research evaluate assess think reason
    consider comparison analysis
    لماذا ليش اشرح فسر وضح قارن وازن حلل قيم خطط فكر ابحث مقارنه تحليل تقييم استراتيجيه
    ايجابيات سلبيات مفاضله
""".split())
_FAST = frozenset("""
    hi hello status ok thanks bye ping
    مرحبا اهلا هلا شكرا مشكور تمام وداعا
""".split())

# A language name can be a research topic. Generic verbs and ambiguous
# nouns (fix, test, class, error, code) need software context too.
_SOFTWARE = frozenset("""
    debug debugging refactor refactoring traceback git def coding programming pytest unittest
    برمجه برمجي برمجيه سكربت سكريبت
""".split())
_CODING_CONTEXT = frozenset("""
    parser api endpoint cli module database schema
    regex algorithm daemon sql json yaml html css python javascript typescript rust
    golang java bash dockerfile makefile repo repository compiler software
    داله دوال خوارزميه بايثون جافا جافاسكريبت
""".split())
# For nouns with everyday senses, require a direct object, e.g. "write a
# client" versus "write an email to my client".
_CODE_OBJECT = frozenset("""
    script package library server client query wrapper hook shell branch patch migration
    code function class classes bug app كود شفره استعلام مستودع تطبيق
""".split())
_CODE_ACTION = frozenset("""
    write create build implement fix repair update run test testing import commit compile review
    optimize rewrite generate modify
    اكتب انشي ابني نفذ صلح اصلح اصلحوا عدل شغل اختبر راجع حسن سو سوي
""".split())
_TEST = frozenset({"test", "اختبار", "اختبارات"})
_WRONG = frozenset("error exception bug problem issue خطا اخطاء خلل مشكله".split())
# One alone may be everyday ("a bank error", "my swift code"). Two are code.
_AMBIGUOUS = frozenset("error exception bug code function import commit script compile".split())
_PROGRAM_PART = frozenset(
    "variable attribute constructor callback console loop undefined null localhost runtime متغير مصفوفه".split())
# What only code looks like, in either language: an exception's name, a
# source file, a call, an operator, a block, a query.
_CODE_SHAPE = re.compile(
    r"(?<![A-Za-z])[A-Z][A-Za-z]*(?:Error|Exception)(?![A-Za-z])|(?<=\w)\(\)|\w [=!+]= \w|\)\s?\{|```"
    rf"|(?<=[{FILE_WORD_CHARS}])\.(?:py|ipynb|jsx?|tsx?|java|kt|go|rs|rb|cs|cpp|sql|sh|ps1|css|json|ya?ml|toml)(?![\w.])"
    r"|\bSELECT (?:\*|\w+,|\w+ FROM\b)"
)
_VOCABULARY = frozenset().union(_VISION, _REASONING, _FAST, _SOFTWARE, _CODING_CONTEXT, _CODE_OBJECT, _CODE_ACTION, _TEST,
                                _WRONG, _AMBIGUOUS, _PROGRAM_PART)


def _term(word: str) -> str:
    """Keep exact signals first, then read articles, prefixes and light plurals."""
    if word in _VOCABULARY:
        return word
    if word.isascii():
        singular = normalised_word(word)
        return singular if singular in _VOCABULARY else word
    if word.startswith("هال"):  # Gulf "this": هالكود is "this code"
        word = word[1:]
    return closed_word(word, _VOCABULARY)[1] or normalised_word(word)


def _coding(raw: list[str], tokens: list[str], words: set[str], phrase: str) -> bool:
    # "Implement dark mode" is an order for code, "the law they implement" is not.
    order = next((w for w in raw if w not in {"please", "can", "could", "you", "now"}), "")
    if words & _SOFTWARE or {"fix", "bug"} <= words or order in {"implement", "commit", "compile"}:
        return True
    signals = words & (_AMBIGUOUS | _PROGRAM_PART)
    if words & _CODING_CONTEXT and (signals or "class" in words) or words & _PROGRAM_PART and "class" in words:
        return True
    if len(signals) > 1 and " error code " not in phrase:
        return True
    # An English "error" or "function" inside an Arabic sentence is shop talk,
    # and الكود is "the code" where كود الخصم is a discount.
    if (any(w.isascii() for w in signals) and any("ء" <= w[0] <= "ي" for w in raw)
            or any(w.endswith(("الكود", "للكود")) for w in raw)):
        return True
    # Qualifiers belong to the test itself. "Failing my maths test"
    # and "test the heating unit" are both ordinary requests.
    if words & _TEST:
        if any(f" {part} " in phrase for part in (
            "unit test", "integration test", "regression test", "automated test", "test suite",
            "failing test", "broken test", "test is failing", "test are failing",
            "test that fails", "test that fail", "test that is failing",
        )):
            return True
        if any(f" {noun} {qualifier} " in phrase for noun in ("اختبار", "اختبارات") for qualifier in (
            "وحده", "وحدات", "تكامل", "تلقايي", "فاشل", "فاشله", "يفشل", "تفشل", "الذي يفشل", "التي تفشل",
            "اللي يفشل", "اللي تفشل", "معطل", "معطله",
        )):
            return True
    if words & _CODING_CONTEXT and words & (_CODE_ACTION | _WRONG):
        return True
    if words & _CODE_OBJECT:
        action = ""
        for token in tokens:
            if token in {"a", "an", "the", "this", "my", "our", "new", "لي", "هذا", "هذه"}:
                continue
            if action and token in _CODE_OBJECT:
                return True
            action = token if token in _CODE_ACTION else ""
    return any(f" {part} " in phrase for part in (
        "source code", "this code", "this function", "my code", "my function", "our code", "syntax error", "pull request",
        "code review", "code snippet", "bug fix", "stack trace", "قاعده بيانات",
        "هذا كود", "هذه شفره", "هذه داله", "في كود", "في شفره",
    ))


class TaskProfile(StrEnum):
    """Task classification profiles."""

    REASONING = "reasoning"  # Complex analysis, research, planning
    CODING = "coding"  # Code generation, debugging, refactoring
    VISION = "vision"  # Image analysis, diagrams, screenshots
    FAST = "fast"  # Simple Q&A, greetings, status checks
    GENERAL = "general"  # Capable general-purpose work
    DEFAULT = "default"  # Fallback (alias of general for routing)


@dataclass
class ModelSpec:
    """Specification for a model provider."""

    provider: str  # openai, deepseek, anthropic, openrouter, etc.
    model: str  # deepseek-flash, claude-sonnet-5-5, etc.
    profiles: list[TaskProfile]  # What this model specializes in
    max_tokens: int = 8192
    cost_per_1k_tokens: float = 0.0


class ModelRouter:
    """Routes tasks to the optimal model based on classification.

    Args:
        models:  List of ModelSpec entries.
        default: Default profile to fall back to (default: "default").
    """

    def __init__(self, models: list[ModelSpec], default: str = "default") -> None:
        self._models = models
        self._default = default
        # Build profile → model mapping (first match wins)
        self._profile_map: dict[str, ModelSpec] = {}
        for m in models:
            for profile in m.profiles:
                if profile.value not in self._profile_map:
                    self._profile_map[profile.value] = m
        # Ensure default fallback
        if self._default not in self._profile_map and models:
            self._profile_map[self._default] = models[0]

    def route(self, task_profile: TaskProfile) -> ModelSpec:
        """Return the best model for a given task profile.

        Args:
            task_profile: The classified task profile.

        Returns:
            ModelSpec for the chosen model.
        """
        return self._profile_map.get(
            task_profile.value,
            self._profile_map.get(self._default, self._models[0]),
        )

    @staticmethod
    def classify(message: str) -> TaskProfile:
        """Classify a user message into a task profile using heuristics.

        Args:
            message: The user's message text.

        Returns:
            TaskProfile enum value.
        """
        raw = text_words(fold_for_search(message).replace("-", " "))
        tokens = [_term(w) for w in raw]
        for i, w in enumerate(raw):  # "بصورة عامة" is "in general", "بصورة الفاتورة" a picture
            if w.endswith("بصوره") and not "".join(raw[i + 1:i + 2]).startswith("ال"):
                tokens[i] = w
        words = set(tokens)
        phrase = " " + " ".join(tokens) + " "

        # Read images before other work, e.g. "analyze this screenshot".
        if words & _VISION or " لقطه شاشه " in phrase or " رسم بياني " in phrase:
            return TaskProfile.VISION
        if _CODE_SHAPE.search(message) or _coding(raw, tokens, words, phrase):
            return TaskProfile.CODING
        if " what does this show " in phrase or " look at this " in phrase:
            return TaskProfile.VISION
        if words & _REASONING or " trade off " in phrase or " trade offs " in phrase or " pros and cons " in phrase:
            return TaskProfile.REASONING
        if len(tokens) <= 2 and tokens and tokens[0] in {"yes", "no", "نعم", "اي", "لا"}:
            return TaskProfile.FAST
        if len(message.split()) <= 5 and words & _FAST:
            return TaskProfile.FAST

        # Anything else with substance is general-purpose work. Threshold is
        # >3 words so short-but-substantive requests ("draft a welcome email")
        # classify as GENERAL rather than DEFAULT; the FAST branch above still
        # catches ≤3-word greetings.
        if len(message.split()) > 3:
            return TaskProfile.GENERAL

        return TaskProfile.DEFAULT

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> ModelRouter:
        """Build a ModelRouter from kazma.yaml models config.

        Args:
            config: The "models" section of kazma.yaml.

        Returns:
            Configured ModelRouter instance.
        """
        models: list[ModelSpec] = []
        providers = config.get("providers", {})

        for provider_name, provider_cfg in providers.items():
            for model_cfg in provider_cfg.get("models", []):
                profiles = []
                for p in model_cfg.get("profiles", ["default"]):
                    try:
                        profiles.append(TaskProfile(p))
                    except ValueError:
                        profiles.append(TaskProfile.DEFAULT)

                models.append(
                    ModelSpec(
                        provider=provider_name,
                        model=model_cfg["model"],
                        profiles=profiles,
                        max_tokens=model_cfg.get("max_tokens", 8192),
                        cost_per_1k_tokens=model_cfg.get("cost_per_1k_tokens", 0.0),
                    )
                )

        default_model = config.get("default", "default")
        logger.info(
            "[ModelRouter] Loaded %d models across %d providers",
            len(models),
            len(providers),
        )
        return cls(models=models, default=default_model)


def classify_prompt(text: str) -> TaskProfile:
    """Classify a task prompt into a TaskProfile (standalone, no router needed).

    Thin wrapper around :meth:`ModelRouter.classify` so swarm callers (autoscaler,
    worker model selection) can classify a prompt without constructing a full
    ModelRouter. Returns GENERAL for empty/None input instead of DEFAULT, so an
    auto-spawned worker always gets a usable capability hint.
    """
    if not text or not str(text).strip():
        return TaskProfile.GENERAL
    return ModelRouter.classify(str(text))

