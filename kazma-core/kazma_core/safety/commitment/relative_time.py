"""Candidate relative-time resolver + remind conflict detection (Phase 0, §R2.4).

This is the heuristic implementation G1 (latency) and G2 (accuracy) measure.
It is deliberately heuristic — no extra LLM call (plan §R2.7). The two things
it must get right, because they are the CoPilot incident class:

  1. **Anchor resolution.** A relative phrase ("in 2 days") must bind to a
     memory event ("before the CoPilot reset") when one is referenced, NOT
     invent a new absolute event from ``request_at``. The incident happened
     because the agent treated "in 2 days" as the event date (now + 2d) and
     then overwrote the real ``copilot_next_reset = 2026-09-01``.

  2. **Ambiguity surfacing.** A bare relative phrase with a *relevant* event
     in memory but no explicit "before <event>" cue is ambiguous → clarify,
     never silently pick one interpretation.

Design notes
------------
- Language: EN + AR (Arabic-Indic + Eastern Arabic digits normalized).
  Arabic is a first-class corpus language (plan §R2.3), not an afterthought.
- Belief objects are free-text dates ("2026-09-01", "August 10, 02:48") —
  parsed leniently via ``dateutil`` when available, else ISO/fallbacks.
- The resolver NEVER overwrites a belief. A resolution implying a contradicting
  event date returns a conflict/clarify, not a silent supersede.
- This is a candidate: G2 measures its false-allow / false-clarify. If it
  cannot reach zero false-allow on held-out goldens at an acceptable clarify
  rate, plan §R2.2 triggers structured tool args before Phase 2.
"""

from __future__ import annotations

import functools
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import Any

from kazma_core.documents.arabic import fold_for_search
from kazma_core.memory import time_words
from kazma_core.memory.own_words import message_words
from kazma_core.memory.query_terms import closed_word, without_prefix
from kazma_core.number_words import AR, EN

logger = logging.getLogger(__name__)

__all__ = [
    "TimeExpression",
    "RemindResolution",
    "parse_time_expressions",
    "resolve_remind",
    "detect_conflicts",
    "normalize_digits",
    "parse_belief_date",
    "parse_absolute_timing",
    "compact_relative_delta",
    "validate_timing_against_memory",
]


# ──────────────────────────────────────────────────────────────────────────
# Digit + language normalization
# ──────────────────────────────────────────────────────────────────────────

_AR_INDIC = "٠١٢٣٤٥٦٧٨٩"      # Arabic-Indic
_AR_EASTERN = "۰۱۲۳۴۵۶۷۸۹"    # Eastern Arabic (Persian/Urdu)
_DIGIT_MAP = str.maketrans(_AR_INDIC + _AR_EASTERN, "0123456789" * 2)


def normalize_digits(text: str) -> str:
    """Map Arabic-Indic / Eastern Arabic digits to ASCII 0-9."""
    return (text or "").translate(_DIGIT_MAP)


# ──────────────────────────────────────────────────────────────────────────
# Unit maps (EN + AR) → seconds
# ──────────────────────────────────────────────────────────────────────────

_UNIT_SECONDS_EN = {
    "min": 60, "mins": 60, "minute": 60, "minutes": 60,
    "hour": 3600, "hours": 3600, "hr": 3600, "hrs": 3600,
    "day": 86400, "days": 86400,
    "week": 604800, "weeks": 604800,
    "month": 2592000, "months": 2592000,  # 30d approx
}

# Arabic unit forms → (per_unit_seconds, implied_count_or_None).
#   implied_count: 1 (singular يوم), 2 (dual يومين), None (plural أيام —
#   needs a count). A written count overrides the implied one.
_AR_FORM_TO_SECS: dict[str, tuple[int, int | None]] = {
    # dual (implied count 2)
    "شهرين": (2592000, 2), "يومين": (86400, 2), "ساعتين": (3600, 2), "أسبوعين": (604800, 2),
    "اسبوعين": (604800, 2), "دقيقتين": (60, 2),
    # singular (implied count 1)
    "يوم": (86400, 1), "ساعة": (3600, 1), "أسبوع": (604800, 1),
    "اسبوع": (604800, 1), "دقيقة": (60, 1), "شهر": (2592000, 1),
    # plural (requires an explicit count)
    "ايام": (86400, None), "أيام": (86400, None), "ساعات": (3600, None),
    "أسابيع": (604800, None), "اسابيع": (604800, None),
    "دقائق": (60, None), "أشهر": (2592000, None), "اشهر": (2592000, None),
}


# ──────────────────────────────────────────────────────────────────────────
# Regexes — relative time phrases (compiled once)
# ──────────────────────────────────────────────────────────────────────────

_COUNTS_EN: dict[str, float] = {word: n for word, n in EN.items() if 0 < n <= 90}
_COUNTS_EN.update({"a": 1, "an": 1, "a couple of": 2, "half an": .5, "half a": .5,
                   "a quarter of an": .25, "three quarters of an": .75, "a hundred": 100,
                   **{f"{tens}{sep}{one}": n + m for tens, n in EN.items() if 20 <= n <= 90
                      for one, m in EN.items() if 1 <= m <= 9 for sep in ("-", " ")}})
_COUNTS_AR: dict[str, float] = {word: n for word, n in AR.items() if 0 < n <= 90} | {
    "ست": 6, "نص": .5, "نصف": .5, "ربع": .25, "ثلث": 1 / 3, "ميه": 100, "حدعش": 11, "احدعشر": 11, "اثنعش": 12, "اثنعشر": 12}
_TENS_AR = {word: n for word, n in _COUNTS_AR.items() if 20 <= n <= 80}
_ONE_STEMS = {"احد": 1, "احدي": 1}
_TEEN_STEMS = {**_ONE_STEMS, "اثنا": 2, "اثني": 2, "اثنتا": 2, "اثنتي": 2}


def _lead(seconds: float) -> timedelta:
    """A length of time. One too long for any date stays too long, never an error."""
    try:
        return timedelta(seconds=seconds)
    except (OverflowError, ValueError):
        return timedelta(days=timedelta.max.days)


def _moved(when: datetime, lead: timedelta) -> datetime | None:
    """*when* and *lead* together, None past the years 1 to 9999. A day is left there for the zone."""
    return when + lead if 1 < when.toordinal() + lead.days < date.max.toordinal() else None


def _arabic_count(raw: str) -> float:
    if raw.isdigit() or raw in _COUNTS_AR:
        return _COUNTS_AR.get(raw) or float(raw)
    first, *rest = raw.split()
    if rest[0] in ("عشر", "عشره"):
        return 10 + (_TEEN_STEMS.get(first) or _COUNTS_AR[first])
    return (_ONE_STEMS.get(first) or _COUNTS_AR[first]) + _TENS_AR[without_prefix("".join(rest), "و")]


def _alternatives(words) -> str:
    return "|".join(re.escape(w).replace(r"\ ", r"\s++") for w in words)


def _arabic_counts() -> str:
    ones = [w for w, n in _COUNTS_AR.items() if 1 <= n <= 9]
    _COUNTS_AR.update({word + suffix: _COUNTS_AR[word] + 10 for word in ones if _COUNTS_AR[word] >= 3 for suffix in ("طعش", "طعشر", "تعش", "تعشر")})
    return (rf"(?:{_alternatives(_TEEN_STEMS)}|{_alternatives(ones)})\s++عشره?"
            rf"|(?:{_alternatives(_ONE_STEMS)}|{_alternatives(ones)})\s++و\s*+(?:{_alternatives(_TENS_AR)})"
            rf"|{_alternatives(_COUNTS_AR)}")


# Two captures (count, unit). Words need a complete unit: "one daytime trip" is not a delay.
_UNIT_PATTERN = r"(?:min(?:ute)?s?|hrs?|hours?|days?|weeks?|months?)"
_FRACTION = r"(?:\s++and\s++(?:a\s++half|a\s++quarter|three\s++quarters)\b)?"
_RE_CUE = re.compile(r"\b(in|after|within|و?بعد|و?عقب|خلال|في غضون|كمان|in less than|باقل من)(?:\s+(?:about|around|approximately|roughly|exactly|another|the next|حوالي|تقريبا|نحو|ما يقارب))?$")
_RE_ASKED = re.compile(r"\bremind|ت?(?:ذك\u0651?ر|نب\u0651?ه)ي?ني|تذكيري|تنس", re.I)
_RE_EVENT = re.compile(r"\b(?:عندي|موعدي|رحلتي|طيارتي|(?:[بس][يتن]|[يت])(?:نتهي|و?صل|بد[أاإ]|طلع|جي|سكر|فتح|سافر|رجع|تجدد|خلص|مطر|نخصم|روح|مشي|زور)(?:ون|وني)?|بسافر|(?:مسافر|راجع|واصل|رايح)\w{0,2}|جاي(?:ين|\w)?|عيد ميلاد(?:ه|ها|هم)|it['’]s|is|are|due|arrives?|lands?|leaves?|starts?|begins?|ends?|expires?|renews|travels|flies|comes?|closes|opens|be(?! (?:sure|great|nice|good))|have|has)\b", re.I)
#: "The baby is asleep so in an hour remind me", «عندي شغل وبعد ساعة ذكرني»: the time opens its own clause.
_RE_AND_THEN = re.compile(r"(?:\b(?:so|and|but)|\s[-–—]|\sبس|\sو(?=[بع]))\s*(?=(?:please\s+)?(?:in|after|tomorrow|بعد|عقب|باچر|باجر|بكرة|بكره)\b[^,،]{0,40}$)", re.I)
#: "أن آخذ", "ان ادفع", "أن نروح": my errand after «أن». Not a name ("ان احمد مسافر"), a noun ("ان امتحاني") or kin ("أن أمي").
_MY_ERRAND = r"(?!(?:[أا](?:حمد|سامه|براهيم|مل|سماء|نور|ياد|يام|يمان|(?:م|بو?|خو?|خت|هل|سرت)(?:ك|ه|ها|هم|نا|كم)?|بو\w+|ستاذ\w*|ول|خر|حد|هم|ذان|نس|شرف|كرم|سعد|مجد|يمن|دهم|يهم|سيل|ريج|يوب|دم|سيا|مال|مير|ميره|مينه|سلام|روى|روي|نوار|منه|سبوع|لمانيا)|آ(?:خر|لاء|دم|سيا|مال|يات))\b)(?:آ\w*[^\Wة]|ألـ*\w+|[أا](?:(?!ل|\w{2,}ا\w(?:نا)?\b)\w*[^\Wية]|شتري|صلي|سوي|ودي|عطي|سقي|مشي|طفي|رمي|نهي|جري|عبي|خلي|كوي|غلي|نادي|رتاح|ختار)|ن(?:أخذ|اخذ|ذهب|روح|دفع|شتري|تصل|حجز|زور|طلع|جدد|سوي|راجع|رسل|كلم))\b"
_RE_THAT = re.compile(r"^((?:(?!\b(?:to|about|of)\b).)*?)\b(?:(?:that\b|(?<=remind me )(?=(?:i|we|he|she|they)\b))(?!\s*(?:i|we)(?:['’]ve|\s+have)?\s+(?:(?:need|have|got) to|gotta|(?:must|should)(?! be))\b)|(?<![أا]كد )(?<!شيك )(?<!شوف )ب?[أاإ]ن(?:ن?ي|نا)?(?!\s+(?:شا|لازم|عليّ|(?:لا|ما)\s+[أاآ]|" + _MY_ERRAND + r")))\b.*", re.I | re.S)
#: Around a time and its request: "in an hour or so can you remind me". Other words there tell an event: "in an hour we fly, remind me to pack".
_RE_TO_ASK = re.compile(r"(?:\W*+(?:or so|(?:from|right) now|today|tonight|at \d[\d:]*+(?: ?[ap]\.?m)?|(?:on )?(?:mon|tues|wednes|thurs|fri|satur|sun)day|(?:in the )?(?:morning|afternoon|evening)|(?:i|you|it)['’](?:d|ll|s)"
                        r"|time|exactly|later|then|and|so|please|pls|kindly|just|quick|can|could|will|would|should|must|you|u|i|it|we|want|need|have|like|love|mind|good|great|to|a|make|be|sure|set|give|send|me|also|ok|okay|yes|sure|thanks|thank|kazma|hey|hi|hello"
                        r"|من (?:الان|الحين|اليوم|فضل[كج])|(?:صباح|مساء?) (?:الخير|النور|الورد)|الحين|اليوم|الساعه (?:\d[\d:]*+|\w+)|الصبح|الظهر|العصر|المغرب|المساء?|بالليل|صباحا|مساء|تقريبا|بال[ضظ]بط|ان ?شا(?:ء? ?ا)?لله|لو سمحتي?|رجاء|ارجوك?|ممكن(?: طلب| خدمه)?|ابي[كج]|ابي|من[كج]|ابغا[كج]|ابغي[كج]|ابغي|اريد[كج]?|احتاج[كج]?|ودي|يا ?[رل]يت|يا|كاظمه|بس|ان|طيب|هل|يمكن[كج]?|تقدرين?|لازم|يلا|بعدين|شكرا|مشكوره?|هلا(?: والله| وغلا)?|هاي|اهل(?:ا|ين)|اوكي|خلاص|بليز|عفيه|تكف(?:ي|ين)|(?:شلون|شخبار)[كج]|حيا[كج](?: الله)?|(?:الله )?(?:يعطي|يعافي|يخلي|يسلم|يحفظ|يقوي)[كج](?: العافيه)?|(?:اذا )?ما علي[كج] امر|مرحبا|ايوه|اي والله|والله|يالله|انزين|عفوا|هاه?|قوه|قوا[كج] الله|فديت[كج]|تسلم(?:ين)?|لا هنتي?|شي ثاني|(?:ال)?سلام عليكم(?: ورحمه الله(?: وبركاته)?)?|سلام|حبيبت?ي)\b)*+\W*+"
                        r"(?:(?:if|when|once|unless|اذا|لما|لو)\b[^.;؛!؟?\n]{0,80}?)?(?:remind|[وف]?ت?(?:ذكر|نبه)ي?ني|تذكيري|(?:لا )?تنس)")
_EVENTS_EN = "flight|exam|test|meeting|appointment|interview|party|wedding|match|game|dinner|lunch|class|train|concert|deadline"
_EVENTS_AR = r"عيد|عرس|زفاف|زواج|موعد\w*|رحله|مباراه|امتحان|اختبار|اجتماع|حفله"
#: "remind me to pack, flight in 3 hours", "cancel it before it renews in 3 days", «ذكرني أجهز، الضيوف بعد ساعتين»: a clause of its own after the request.
_RE_NOUN_EVENT = re.compile(r"(?:\b(?:because|cuz|since|before|until|till) (?:i|we|he|she|it|they|my|our|the|his|her|their)\b|(?<!\w)(?:قبل (?:ما|لا|ال(?!نوم))|لان(?:ي|ه|ها|هم|نا)?\b)|[,،.;؛!?؟]\s*+(?:(?:i|we|he|she|it|they)\b|(?:my|our|the|his|her|their) \w+ (?:\w+s|will)\b|(?:(?:(?:my|our|the) )?(?:" + _EVENTS_EN + r"|\w+['’]s birthday)|ال(?!يوم|حين|ليل|ساع|صبح|مسا|ان\b)\w+|\w?خر (?:يوم|موعد)|" + _EVENTS_AR + r")\b))(?:(?!remind|ذكر|نبه)[^,،.;؛!?؟])*+$")
_RE_ANSWER = re.compile(r"(?:(?:yes|no|ok|okay|please|make it|let's say|snooze|(?:set )?(?:an? )?(?:timer|alarm)|wait|remind me|reminder|for"
                        r"|اي|لا|نعم|طيب|تمام|زين|بس|مو الحين|لو سمحتي?|خلها|خليها|اجلها|حطي? منبه|ذكريني|ذكرني)\b\W*+)*")
_RE_N_UNITS_EN = re.compile(
    rf"(?<!\d)(\d++|\b(?a:{_alternatives(_COUNTS_EN)})(?={_FRACTION}\s++{_UNIT_PATTERN}\b))"
    rf"{_FRACTION}\s++({_UNIT_PATTERN}){_FRACTION}", re.IGNORECASE)
# bare calendar relatives
_RE_CALENDAR_EN = re.compile(
    r"\b((?:the\s+)?day\s+after\s+tomorrow|tomorrow|next\s+week|next\s+month)\b",
    re.IGNORECASE,
)
# The same calendar relatives in Arabic, MSA and Gulf (roadmap theme 6,
# 2026-11): "بكرة الساعة 9 الصبح" found no time expression at all and asked
# when, while "tomorrow at 9am" fired at nine -- the resolver's docstring
# named the Arabic as handled. An optional و ("and") may lead.
_RE_CALENDAR_AR = re.compile(
    r"(?<![\w])و?("
    r"(?:بعد|عقب)\s+(?:بكرة|بكره|باجر|باچر|غد|الغد)"
    r"|بكرة|بكره|باجر|باچر|غدا|غداً|غدًا"
    r"|ال[أاإ]سبوع\s+(?:الجاي|الياي|القادم|المقبل)"
    r"|الشهر\s+(?:الجاي|الياي|القادم|المقبل)"
    r")(?![\w])"
)
# Scheduler-native compact shorthand: "5m", "24h", "1386m" (mirrors
# the scheduler's relative delays, cron.timing.resolve_timing). Without this the commitment
# gate rejects the exact format the schedule_task docstring advertises
# (incident 2026-08-16: "1386m" → "no time expression found").
_RE_COMPACT_EN = re.compile(r"\b(\d+)\s*(m|h)\b", re.IGNORECASE)

# Capture an optional count and an Arabic unit. Longer (dual) forms precede singular so the
# regex prefers them. The lookbehind/lookahead on Arabic letters (incl.
# tatweel + diacritics) prevent a unit matching INSIDE a longer word — e.g.
# "اسبوع" must not match inside the adjective "الاسبوعية", nor "شهر" inside
# "الشهرية" (those are event-alias words, not time units).
# Real Arabic letters only (excludes tatweel U+0640 + diacritics). Used for
# word-boundary guards so a unit matches after the بـ prefix's tatweel but NOT
# inside a larger word like "الاسبوعية" / "الشهرية".
_AR_LETTER_CLASS = r"[\u0621-\u063a\u0641-\u064a]"
_RE_AR_UNIT = re.compile(
    # A number read once, whole, and a whitespace run from its start: from
    # every position of a long run the old pattern rescanned it (quadratic).
    # Two captures (num, unit). Only words take a leading ب. Digits can directly follow a unit.
    r"(?:(?:(?=\d)|(?<=\bو)|(?<!\w)(?:بـ*+(?=[ء-ي]))?)"
    rf"(?P<num>(?<!\d)\d++|(?:{_arabic_counts()})(?=\s)))?(?<!\s)\s*+"
    r"(?:(?<=\bب)|(?<=\bو)|(?<![\u0621-\u063a\u0641-\u064a]))(?P<unit>شهرين|يومين|ساعتين|اسبوعين|دقيقتين|يوما|شهور|"
    r"يوم|ايام|ساعة|ساعه|ساعات|اسبوع|اسابيع|دقيقه|دقايق|شهر|اشهر)"
    r"(?![\u0621-\u063a\u0641-\u064a])"
    r"(?:\s++(?:و\s*+(?:نصف?|ربع|ثلث)|الا\s++(?:ربع|ثلث))\b)?"
)
_RE_AR_DIR = re.compile(r"(?<!\w)[وف]?قبل(?![ء-ي])")
# Direction cue (before/after the event) — English
_RE_BEFORE_EVENT_EN = re.compile(
    r"\b(before|prior\s+to|ahead\s+of)\b", re.IGNORECASE
)
#: A second length without its "and" can be the errand's: "in 2 hours 10 minutes walk", "بعد ساعة 10 دقايق رياضة".
#: It is the delay's only where the delay clearly ends (folded): "to call Ali", "أكلم علي". Any other word leaves it alone.
_RE_DELAY_ENDS = re.compile(r"(?<!\s)\s*+(?:$|[.!?؟;؛])")
_RE_DELAY_ENDS_BEFORE = re.compile(
    _RE_DELAY_ENDS.pattern + r"|(?<!\s)\s*+(?:to|about|(?:that|so)\s++(?:i|we|he|she|they|it|the|my|our)|or so|please|pls|from now|later|remind|(?:can|could|would|will) you"
    r"|i (?:need|have|want|must|should)|من ال(?:ان|حين)|لو سمحتي?|رجاء|بليز|تقريبا|بالضبط|(?:عل?|ل)شان|ت?(?:ذكر|نبه)ي?ني"
    r"|(?:(?:ان|لازم) )?(?:اخذ|ناخذ|[ان](?:كلم|تصل|طلع|روح|ذهب|دفع|شتري|رسل|حجز|راجع|زور|جدد|سوي|نام|قوم|صلي|شرب|فتح|سكر|قفل"
    r"|طفي|شغل|وقف|مشي|رجع|تاكد|شوف|شيك|نزل|حط|طلب|كتب|قرا|غسل|وصل|جيب|جهز|نظف|طبخ|حضر|تابع|سال|شحن|حول|طبع|لغي|لبس|ذاكر|درس)))\b")
_SIDE_BY_SIDE = frozenset(("", "and", ", and", "و", "، و", ",", "،"))
#: After «يوم»: the day's number or name, so no length of a day.
_RE_DAY_NAMED = re.compile(r"\s*+(?:\d++(?!\s*+(?:ساعه|ساعات|دقيقه|دقايق)\b)|ال(?:احد|اثنين|ثلاثا|اربعا|خميس|جمعه|سبت))")


# ──────────────────────────────────────────────────────────────────────────
# Event aliases — map belief predicates to text a user might write
# ──────────────────────────────────────────────────────────────────────────

# Canonical alias table. Extend as new functional predicates ship. Aliases are
# matched case-insensitively as substrings (word-boundary preferred).
_EVENT_ALIASES_EN: dict[str, tuple[str, ...]] = {
    "copilot_next_reset": (
        "copilot reset", "copilot monthly reset", "copilot next reset",
        "github copilot reset", "copilot renewal", "copilot quota",
    ),
    "grok_next_reset": (
        "grok reset", "grok weekly reset", "grok next reset",
        "supergrok reset", "supergrok renewal",
    ),
    "zcode_next_reset": ("zcode reset", "zcode weekly reset", "zcode next reset"),
    "claude_next_reset": ("claude reset", "claude next reset", "anthropic reset"),
    "cursor_next_reset": ("cursor reset", "cursor next reset"),
    "openai_next_reset": ("openai reset", "openai next reset"),
    "chatgpt_next_reset": ("chatgpt reset", "chatgpt next reset"),
    "subscription_ends": (
        "subscription ends", "subscription end", "sub ends", "sub end",
        "subscription reset", "subscription resets",
        "subscription renews", "subscription renewal",
    ),
}

_EVENT_ALIASES_AR: dict[str, tuple[str, ...]] = {
    "copilot_next_reset": (
        "إعادة تعيين copilot", "تجديد copilot", "copilot الشهرية",
        "اعادة copilot",
    ),
    "grok_next_reset": ("إعادة تعيين grok", "تجديد grok", "grok الاسبوعية"),
    "subscription_ends": (
        "انتهاء الاشتراك", "تجديد الاشتراك", "انتهاء اشتراك",
    ),
}


#: Predicate head tokens too common to identify a subject on their own.
_GENERIC_PREDICATE_HEADS = frozenset({
    "user", "owner", "person", "account", "current", "preferred", "default",
    "primary", "daily", "weekly", "monthly", "yearly", "next", "last",
    "system", "agent", "session", "email", "phone", "address", "value",
    # Short heads became matchable when matching went whole-word (2026-09-25);
    # these are the short ones that still say nothing about a subject.
    "due", "end", "day", "date", "time", "new", "old", "top", "set", "get",
    "app", "api", "key", "url", "age", "home", "work", "main", "plan",
})

#: Shortest head that can stand for its predicate. Five while aliases were
#: matched as raw substrings ("cursor" inside "cursory"); whole-word matching
#: makes three safe, so `tax_due` is found by "tax" as well as by "tax due".
_MIN_HEAD_LEN = 3


def event_aliases(predicate: str, lang: str = "en") -> list[str]:
    """Return text aliases for a belief predicate (derived + canonical)."""
    p = (predicate or "").strip().lower()
    out: list[str] = []
    if lang == "ar":
        out.extend(_EVENT_ALIASES_AR.get(p, ()))
    else:
        out.extend(_EVENT_ALIASES_EN.get(p, ()))
        # Derive aliases from the predicate name: "grok_next_reset" → "grok reset"
        base = p
        for suf in ("_next_reset", "_weekly_reset", "_quota_reset", "_reset_at"):
            if base.endswith(suf):
                base = base[: -len(suf)]
                break
        if base and base != p:
            out.append(f"{base} reset")
            out.append(f"{base} renewal")
        # The predicate spelled out, and its head token. "supergrok_heavy_reset"
        # matched nothing before: it ends in none of the suffixes above, so it
        # had no derived alias at all and the subject-scoping that depends on
        # this could never fire for it (2026-09-12).
        spelled = p.replace("_", " ").strip()
        if spelled and spelled != p:
            out.append(spelled)
        head = p.split("_", 1)[0]
        # Only a distinctive head. "user_timezone" → "user" would match almost
        # any sentence, and a false subject match turns an unrelated reminder
        # into a conflict.
        if len(head) >= _MIN_HEAD_LEN and head not in _GENERIC_PREDICATE_HEADS:
            out.append(head)
    # de-dup, preserve order
    seen: set[str] = set()
    return [a for a in out if not (a in seen or seen.add(a))]


# ──────────────────────────────────────────────────────────────────────────
# Date parsing for belief objects
# ──────────────────────────────────────────────────────────────────────────

# Trailing timezone qualifiers the model appends to belief dates, e.g.
# "2026-08-17 02:48 Kuwait (UTC+3)" or "2026-08-19 13:47 (+8)". Stripped so
# the numeric core parses; the wall-clock time is what matters for anchoring
# (incident 2026-08-16: these suffixes made the gate blind to the real reset
# dates, so a correct fire time was rejected as a "conflict").
# Each starts at a whitespace run's start and reads it once (possessive): from
# every position of a long run they rescanned it, 0.5 s per 4,000-character
# belief during reminder authorization.
_RE_TZ_QUALIFIER = re.compile(
    r"(?<!\s)\s++(?:kuwait|asia/kuwait|gmt|utc|local|local time)\s*+"
    r"(\((?:utc\s*+)?[+-]\d{1,2}(?::\d{2})?\))?$",
    re.IGNORECASE,
)
_RE_TZ_PAREN_ONLY = re.compile(r"(?<!\s)\s*+\((?:utc\s*+)?[+-]\d{1,2}(?::\d{2})?\)\s*+$", re.IGNORECASE)


def _strip_tz_qualifier(text: str) -> str:
    """Strip trailing timezone qualifiers (names, '(UTC+3)', '(+8)')."""
    out = _RE_TZ_QUALIFIER.sub("", text).strip()
    out = _RE_TZ_PAREN_ONLY.sub("", out).strip()
    return out


# A belief object is only a date if it looks like one. dateutil parses bare
# numbers: "31.22" (a RAM reading) and "5619785097518559" (a cloud uid) both
# come back as real instants, and the CoPilot guard then counted them as
# "stored dates" -- so every absolute or recurring booking was refused as
# "not within 2 days of any stored date", naming a memory that is not a date
# at all. 2026-12-01: the operator asked for a weekly report and could not
# book it because memory held ram_total_gb = "31.22".
_RE_MONTH_NAME = re.compile(
    r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\b", re.IGNORECASE)
_RE_NUMERIC_DATE = re.compile(
    r"\s*(\d{1,4})\s*([-/.])\s*(\d{1,2})(?:\s*([-/.])\s*(\d{1,4}))?\s*")


def _looks_like_a_date(text: str) -> bool:
    """Whether *text* is plausibly a date, before handing it to dateutil.

    A month name is enough ("Sep 1"). A numeric form needs plausible ranges,
    and a dot-separated pair is not one: "31.22" is a measurement. Compact
    eight-digit dates (20260914) are accepted; longer digit runs are ids.
    """
    raw = (text or "").strip()
    if not raw:
        return False
    if _RE_MONTH_NAME.search(raw):
        return True
    m = _RE_NUMERIC_DATE.fullmatch(raw)
    if m:
        if m.group(4) is not None:  # three components: 2026-09-14, 14.09.2026
            return True
        if m.group(2) == ".":       # "31.22" — not a date
            return False
        first, second = int(m.group(1)), int(m.group(3))
        return (first <= 31 and 1 <= second <= 12) or (
            first <= 12 and 1 <= second <= 31)
    return bool(re.fullmatch(r"\d{8}", raw))


def parse_belief_date(obj: str, *, default_year: int | None = None) -> datetime | None:
    """Leniently parse a belief object into a UTC datetime.

    Belief objects are free text: "2026-09-01", "August 10, 2026 02:48",
    "Sep 1", "2026-08-17 02:48 Kuwait (UTC+3)". Tries ISO, then a tz-qualifier
    strip + retry, then dateutil, then a few common formats. Returns None if
    unparseable (the caller treats an unparseable event date as
    "event referenced but date unknown" → clarify, never invent).
    """
    raw = normalize_digits((obj or "").strip())
    if not raw:
        return None
    # Strip trailing timezone-ish noise / local qualifiers the model appends.
    raw_clean = re.sub(r"(?<!\s)\s++(local|local time|utc|gmt)$", "", raw, flags=re.I)
    raw_clean = _strip_tz_qualifier(raw_clean) or raw_clean

    # 1. ISO 8601 (with or without time/tz)
    iso_candidates = [raw_clean]
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_clean):
        iso_candidates.append(raw_clean + "T00:00:00")
    for cand in iso_candidates:
        try:
            dt = datetime.fromisoformat(cand.replace("Z", "+00:00"))
            return _to_utc(dt)
        except (ValueError, OverflowError):
            pass

    # 2. dateutil (best effort — optional dep). Gated on the text looking like
    # a date: a belief object that is not a date must stay undated, or the
    # guard below treats a RAM reading as a stored event date.
    if not _looks_like_a_date(raw_clean):
        return None
    try:
        from dateutil import parser as _du_parser  # type: ignore

        dt = _du_parser.parse(raw_clean)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        pass

    # 3. Common explicit formats
    for fmt in ("%B %d, %Y %H:%M", "%B %d, %Y", "%b %d, %Y", "%B %d %Y",
                "%d %B %Y", "%d %b %Y", "%Y/%m/%d", "%d/%m/%Y"):
        try:
            dt = datetime.strptime(raw_clean, fmt)
            return dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def parse_absolute_timing(timing: str, *, zone: tzinfo | None = None) -> datetime | None:
    """Parse a schedule_task ``timing`` arg as an ABSOLUTE datetime, or None.

    Accepts ISO 8601 forms (``2026-08-19``, ``2026-08-19T05:17:00+00:00``,
    trailing ``Z``). Returns ``None`` for relative values (``2d``,
    ``in 2 days``, ``tomorrow``, ``next week``) so the caller falls back to
    chat-text resolution. This is stricter than ``parse_belief_date`` on
    purpose: only a real absolute timestamp counts as "the model already
    resolved the fire time" (PR4 / Class C — incident 2026-08-12).

    A time with no offset is in *zone* -- the operator's zone, as the
    scheduler reads it (Scheduled audit SCH-E03). It was read as UTC here, and
    the gate rewrote the booking to that instant: "09:00" booked from chat
    fired at 12:00 for an operator in Asia/Kuwait. *zone* None keeps UTC for
    callers that compare stored dates.
    """
    raw = normalize_digits((timing or "").strip())
    if not raw:
        return None
    candidates = [raw]
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        candidates.append(raw + "T00:00:00")
    for cand in candidates:
        try:
            dt = datetime.fromisoformat(cand.replace("Z", "+00:00").replace("z", "+00:00"))
            if dt.tzinfo is None and zone is not None:
                dt = dt.replace(tzinfo=zone)
            return _moved(_to_utc(dt), timedelta())
        except (ValueError, OverflowError):
            continue
    return None


# ── Recurrence and clock times in what the user said (SCH-E05) ───────────
#
# "Remind me every day at 9am" reached the gate as timing "daily at 9am",
# which no rule here read: the gate denied it ("pass Nm/Nh or ISO") or, when
# the text held any relative phrase ("starting tomorrow"; the Arabic "كل يوم",
# where يوم reads as one day), allowed it and REWROTE it to one fire at
# request_at + 1 day -- the recurrence and the 09:00 both gone.

# Phrases, not words: "daily standup" or "my weekly report" are not a request
# to repeat, and "يومين" (two days) begins with "يومي".
_RE_RECURRING_EN = re.compile(
    r"\b(every\s+(day|morning|evening|night|week|weekday|monday|tuesday|wednesday|thursday|friday|"
    r"saturday|sunday|mon|tue|wed|thu|fri|sat|sun)s?|each\s+(day|morning|evening|week)"
    r"|daily\s+at|weekdays\s+at|on\s+weekdays|remind\s+me\s+(daily|weekly))\b",
    re.IGNORECASE,
)
_RE_RECURRING_AR = re.compile(
    r"(كل\s*(يوم|صباح|مساء|ليلة|أسبوع|اسبوع|اثنين|إثنين|ثلاثاء|أربعاء|اربعاء|خميس|جمعة|سبت|أحد|احد)"
    r"(?![ء-ي])"
    r"|(يوميا|يومياً|يوميًا|أسبوعيا|اسبوعيا|أسبوعياً|اسبوعياً)(?![ء-ي]))"
)


def is_recurring_request(text: str | None) -> bool:
    """Whether the user asked for something that repeats (English or Arabic)."""
    norm = normalize_digits(text or "")
    return bool(_RE_RECURRING_EN.search(norm) or _RE_RECURRING_AR.search(norm))


_RE_CLOCK_NAMED = re.compile(
    r"\bat\s+(?:noon|midday|midnight|\d|(?:half past |(?:a )?quarter (?:to|past) )?(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)(?=\s*(?:[,.;!?]|$)|\s+(?:am|pm|o'clock|in the|at night|to|that|sharp|fifteen|thirty|forty)\b))"
    r"|(?<!\w)(?:الساعة|الساعه|(?:وحد\w|ثنتين|ثلاث|\wربع|خمس|ست|سبع|ثمان|تسع|عشر)\s+(?:الصبح|الظهر|العصر|المسا|المغرب|بالليل))", re.IGNORECASE)
#: "tomorrow evening", «باچر العصر», or a bare day: a part belongs only to the day it stands beside.
_NIGHT = "night|الليل|بالليل|ليلا"
_MORNING = "early|morning|الصبح|الصباح|صباح|صباحا|الفجر|فجر|فجرا|بدري"
_AFTERNOON = "afternoon|الظهر|ظهرا|العصر|عصرا"
_EVENING = f"evening|المسا|المساء|مساء|مساءا|المغرب|العشا|العشاء|{_NIGHT}"
_PERIODS = {
    **dict.fromkeys((*_MORNING.split("|"), "ص", "am", "midnight"), "am"),
    **dict.fromkeys((*_AFTERNOON.split("|"), *_EVENING.split("|"), "م", "pm", "noon", "midday"), "pm"),
    **dict.fromkeys(_NIGHT.split("|"), "night"),
}
_PERIOD = rf"(?:[ap]\.?m\b\.?|(?:in the |at |في )?(?:{'|'.join(_PERIODS)})\b)"
# With no introductory word, require ":" and minutes, or a period. "20.00" and "3" could be an amount.
_RE_CLOCK = re.compile(
    rf"(?<!\w)(?:(?:at\b|الساعه|ساعه) *+|(?=\d{{1,2}}(?::\d\d|(?:\.\d\d)? ?{_PERIOD})))"
    rf"(\d{{1,2}})(?:[:.](\d{{2}}))?(?: ?o['’]clock)?(?: ?({_PERIOD}))?(?!\w|[:.]\d)")
_PARTS = rf"(?:early |in the |في |من ){{0,2}}(?:{_MORNING}|{_AFTERNOON}|{_EVENING})\b"
_PART_AT = rf"(?: ?[,،](?= {_PARTS}(?: (?:at|الساعه) \d|\W*$)))?"  # "tomorrow, in the morning at 6"
_RE_DAY_PART = re.compile(
    rf"\b(?:({_MORNING}) )?(?:tomorrow|days?|weeks?|months?|بكره|باجر|باچر|غدا?|يوم|يومين|ايام|اسبوع|اسبوعين)"
    rf"(?:{_PART_AT} (?:early |in the |في |من ){{0,2}}(?:({_MORNING})|({_AFTERNOON})|({_EVENING})))?(?<!\bday)(?<!\bيوم)\b")
_RE_OTHER_DAY = re.compile(r"\d|(?<!birth)day\b|\b(?:next|every|each|week|month)|(?<!\w)(?:كل|يوم)(?!\w)|ال(?:احد|اثنين|ثلاثا|اربعا|خميس|جمعه|سبت)", re.I)
# «الساعة ٩ ونص», «الساعة ٩ إلا ربع»: read as 9:30 and 8:45. Before twelve stays unread, noon and night differ.
_RE_CLOCK_PART_AR = re.compile(r"(الساع[ةه]\s+)(?!12\s*[إا]لا)(\d{1,2})\s*(?:و\s?|([إا]لا\s))(?:ال)?(ن|ر|ث)(?:صف?|بع|لث)(?!\w)")


def _fractions_in_digits(text: str) -> str:
    part = {"ن": 30, "ر": 15, "ث": 20}
    return _RE_CLOCK_PART_AR.sub(lambda m: f"{m[1]}{int(m[2]) - 1 or 12}:{60 - part[m[4]]}" if m[3] else f"{m[1]}{m[2]}:{part[m[4]]}", text)


def _read_hour(raw: str, minute: int, marker: str | None) -> tuple[int, int] | None:
    from kazma_core.cron.timing import clock_hour

    word = marker.replace(".", "").split()[-1] if marker else ""
    if word in ("noon", "midday", "midnight") and int(raw) != 12:
        return None  # "pay 5 at noon" holds no clock at five.
    hour = clock_hour(int(raw), _PERIODS.get(word))
    return (hour, minute) if hour is not None and 0 <= minute <= 59 else None


def _clock_in_text(text: str | re.Match[str] | None, *, proposed: time | None = None) -> tuple[int, int] | None:
    """Read a clock in the request or compare a token from the memory check."""
    if isinstance(text, re.Match):
        hour = int(_HOURS.get(text["hour"], text["hour"]))
        minute = 30 if text["half"] else {"ربع": 15, "ثلث": 20}.get(text["part_hour"], 30) if text["part_hour"] else int(text["minute"] or 0)
        if text["less"]:
            hour, minute = hour - 1 or 12, 60 - minute
        marker = text["period"]
        if not marker and 1 <= hour <= 12 and proposed and text["hour"][0] != "0":
            marker = "pm" if proposed.hour >= 12 else "am"
        return _read_hour(str(hour), minute, marker)
    norm = fold_for_search(_fractions_in_digits(normalize_digits(text or "")))
    return _clock_value(_RE_CLOCK.search(norm))


def _clock_value(m: re.Match[str] | None) -> tuple[int, int] | None:
    if not m:
        return None
    if m[3]:
        return _read_hour(m[1], int(m[2] or 0), m[3])
    before, after = ([*_RE_DAY_PART.finditer(side.strip())] for side in (m.string[:m.start()], m.string[m.end():]))
    part = after[0] if after and (not before or after[0].start() < 2) else before[-1] if before else None
    marker = part[part.lastindex] if part and part.lastindex else None
    if marker and part in before and part.lastindex > 2 and (asked := _RE_ASKED.search(part.string, part.end())) and not _RE_TO_ASK.fullmatch(part.string[:part.start()] + re.sub(r"\b(?:after|before|بعد|عقب|قبل)\b.*(?=\b\w+$)", "", part.string[part.end():asked.end()])):
        return None  # "I'm cooking tomorrow evening, remind me at 10": in the morning or at night?
    if m[1] in ("1", "2", "3", "4", "5", "6"):
        if not marker or part.lastindex == 4 or (part.lastindex < 3 and int(m[1]) <= 3 and part.start() and len(part.string) - part.end() >= 2):
            return None  # "at 5", "in the morning ... the kids at 3"
    return _read_hour(m[1], int(m[2] or 0), marker)


# Same form cron.timing.resolve_timing accepts for relative delays.
_RE_NATIVE_COMPACT = re.compile(r"^(\d+)\s*(m|h)$", re.IGNORECASE)


def compact_relative_delta(timing: str) -> timedelta | None:
    """Return the delay for scheduler-native ``5m`` / ``2h``, else None.

    This is the format ``schedule_task`` advertises. It is an explicit
    from-now delay, not an invented calendar date (the CoPilot class).
    """
    raw = normalize_digits((timing or "").strip())
    m = _RE_NATIVE_COMPACT.fullmatch(raw)
    if not m:
        return None
    lead = _lead(float(m[1]) * (60 if m[2].lower() == "m" else 3600))
    return lead if _moved(datetime.now(timezone.utc), lead) else None


# A model-supplied instant only has to fit the words. Unlike the resolver we
# needn't pick a default hour for "Friday", or one half of the day for "at 5".
_WEEKDAYS = time_words._WEEKDAYS_EN | time_words._said_words().weekdays | {"sat": 5, "sun": 6}
_MONTH_NUMBERS = time_words._EN_MONTHS | time_words._said_words().months
_HOURS = {w: n for w, n in (EN | _COUNTS_AR).items() if 1 <= n <= 12}
_HOURS.update(zip("الواحده الثانيه الثالثه الرابعه الخامسه السادسه السابعه الثامنه التاسعه العاشره".split(),
                  range(1, 11), strict=True))
_HOURS.update({"وحده": 1, "الحاديه عشره": 11, "الثانيه عشره": 12})
_DAY_OFFSETS = {
    "today": 0, "اليوم": 0, "tomorrow": 1, "بكره": 1, "باجر": 1, "باچر": 1, "باكر": 1, "غدا": 1, "غد": 1,
    "day after tomorrow": 2, "the day after tomorrow": 2,
    **{f"{after} {day}": 2 for after in ("بعد", "عقب") for day in ("بكره", "باجر", "باچر", "باكر", "غد", "الغد")},
}
_PART_HOURS = {
    **dict.fromkeys(_MORNING.split("|"), range(4, 12)),
    **dict.fromkeys(_AFTERNOON.split("|"), range(11, 18)),
    **dict.fromkeys(_EVENING.split("|"), range(16, 24)),
    **dict.fromkeys(("tonight", "الليله", "ليلا", "هالليله", "end of the day", "end of day", "اخر اليوم", "نهايه اليوم"), range(16, 24)),
    **dict.fromkeys(("after lunch", "بعد الغدا", "بعد الغداء", "عقب الغدا", "عقب الغداء", "بعد الظهر", "عقب الظهر"), range(12, 17)),
    "noon": range(12, 13), "midday": range(12, 13), "الظهر": range(11, 15), "ظهرا": range(11, 15),
    "عصرا": range(13, 18), "مساءا": range(16, 24), "هالصبح": range(4, 12),
}
_TIME_WORDS = {w for phrase in (*_WEEKDAYS, *_MONTH_NUMBERS, *_DAY_OFFSETS, *_PART_HOURS)
               for w in phrase.split()} | {"الساعه", "نص", "نصف", "ربع", "ثلث"}
_MONTH_WORD = _alternatives(_MONTH_NUMBERS)
# Consume only a run of time words adjoining the request. The first errand
# word ends it, even in Arabic where there's often no "to" between them.
_RE_WHEN = re.compile(
    rf"(?:(?:on |for |في |حق |this |in the |at the |at |around |by |late )?(?P<part>{_alternatives(_PART_HOURS)})"
    rf"|(?P<relative>{_alternatives(_DAY_OFFSETS)})"
    rf"|(?:يوم |this (?:coming )?|(?P<next>next ))?(?P<weekday>{_alternatives(_WEEKDAYS)})(?: (?P<coming>(?:الجاي|الياي|القادم|المقبل|اللي [جي]اي)ه?))?"
    rf"|(?:(?P<month>{_MONTH_WORD})\.? (?P<md>\d{{1,2}})(?:st|nd|rd|th)?"
    rf"|(?:يوم |the )?(?P<dm>\d{{1,2}})(?:st|nd|rd|th)? (?:of |من )?(?:شهر )?(?P<month_last>{_MONTH_WORD})"
    r"|(?:يوم |تاريخ |the )(?P<dom>\d{1,2})(?:st|nd|rd|th)?|(?P<ordinal>\d{1,2})(?:st|nd|rd|th))"
    r"(?:(?P<next_month> of next month| (?:من |ب)?الشهر (?:الجاي|الياي|القادم|المقبل))| of (?:this|the) month| من الشهر| هالشهر|,? (?P<year>\d{4}))?"
    rf"|(?P<clock>(?P<at>at |around |by |about (?=\d[\d:]*+ ?[ap]\.?m)|(?:علي |ع |حوالي |تقريبا |في تمام )?الساعه )?(?P<half>half past )?(?P<hour>\d{{1,2}}|{_alternatives(sorted(_HOURS, key=len, reverse=True))})"
    rf"(?:[:.](?P<minute>\d{{2}})| (?P<less>الا )?(?P<part_hour>نصف?|ربع|ثلث))?(?: o['’]clock)?(?: ?(?P<period>{_PERIOD}))?)"
    r"|(?P<link>on|for|and|yes|sometime|في|حق|please|عند|لو سمحت|بالضبط|تقريبا|هذا|هذي|اي|نعم))(?=$|[\s,،.!?؟:;؛–—-])"
)
_RE_REQUEST = re.compile(r"\b(?:remind(?:ed|er(?: for me)?| (?:me|us))?|wake me(?: up)?|ت?(?:ذكر|نبه)ي?ني|تذكير(?:ي)?|منبه)\b")
# What stands here says more about the day or the clock: "Friday after next", "3 to 5", «الجمعة اللي بعدها».
_RE_MORE_TIME = re.compile(
    r"\d|(?:at|or|next|before(?! i\b)|in|not(?! to\b)|between|from|until|till|after (?:next|\d\w*)|week|every|each|except|no later|past|fifteen|twenty|thirty|forty|gmt|utc|[ecmp][sd]t"
    r"|of (?:next|this|every|each)|الساعه|او|قبل(?! (?:لا|ما) )|بعد|مو|بين|من (?:\d++|كل|ال(?:ساعه|شهر))|اللي|(?:ال)?شهر|الاسبوع|كل (?:شهر|اسبوع)|الا|نص|و(?:عشر|خمس)|عقب ال(?:ساعه|عصر|مغرب|عشا)|بتوقيت)(?!\w)")


def _fits_day(m: re.Match[str], today: date, day: date, gone: bool) -> bool:
    first = today + timedelta(days=gone)  # On a Tuesday at ten, "Tuesday at 9" is next week's.
    if m["relative"]:
        return (day - today).days == _DAY_OFFSETS[m["relative"]]
    if m["weekday"]:
        ahead = (_WEEKDAYS[m["weekday"]] - first.weekday()) % 7 + gone
        if not ahead and (m["next"] or m["coming"]):
            ahead = 7
        return (day - today).days == ahead
    return day == _next_day_number(m, today, first)


def _next_day_number(m: re.Match[str], today: date, first: date) -> date | None:
    number = int(m["md"] or m["dm"] or m["dom"] or m["ordinal"])
    month = _MONTH_NUMBERS.get(m["month"] or m["month_last"])
    if m["year"]:
        try:
            return date(int(m["year"]), month, number) if month else None
        except ValueError:
            return None
    # First such day on or after today, including year rollover and leap day.
    for offset in (1,) if m["next_month"] else range(12 * 8):
        year, index = divmod(today.year * 12 + today.month - 1 + offset, 12)
        if month and index + 1 != month:
            continue
        try:
            candidate = date(year, index + 1, number)
        except ValueError:
            continue
        if candidate >= first:
            return candidate
    return None


def _names_moment(text: str, request_at: datetime, when: datetime, zone: tzinfo, either_half: bool) -> bool:
    """Do the reminder's own words name *when*? A bare "at 9" is also 21:00 beside a part of the day, or with *either_half*."""
    now = _to_utc(request_at)
    if when <= now or not _moved(when, timedelta()):
        return False
    local, today = when.astimezone(zone), now.astimezone(zone).date()
    spoken = _reminder_words(message_words(text), now, zone)
    words = fold_for_search(spoken)
    words = re.sub(r"[ء-ي]++", lambda m: closed_word(m[0], _TIME_WORDS)[1] or m[0], words)
    request = _RE_REQUEST.search(words)
    before, after = (words[:request.start()], words[request.end():]) if request else ("", words)
    if re.search(r"\b(?:not|never|cancel|don['’]?t(?! forget)|لا(?! (?:تنس|تخل|انس))|مو)\b", before):
        return False
    named_day = named_clock = named_part = other_half = False
    for leading, side in ((True, before), (False, after)):
        pos = 0
        while pos < len(side):
            if side[pos] in " ,،.!?؟:;؛–—-":
                pos += 1
                continue
            m = _RE_WHEN.match(side, pos)
            if not m:
                if leading and (named_day or named_clock or named_part):
                    return False
                if _RE_MORE_TIME.match(side, pos):
                    return False
                break
            pos = m.end()
            if m["link"]:
                continue
            if m["part"]:
                if local.hour not in _PART_HOURS[m["part"]]:
                    return False
                named_part = True
            elif m["clock"]:
                if not (m["at"] or m["half"] or m["minute"] or m["part_hour"] or m["period"]
                        or named_part or side[pos:].lstrip().split(" ", 1)[0] in _PART_HOURS):
                    return False
                if named_clock or _clock_in_text(m, proposed=local.time()) != (local.hour, local.minute):
                    return False
                named_clock, other_half = True, _clock_in_text(m) != (local.hour, local.minute)
            else:
                if not _fits_day(m, today, local.date(), local.time() <= now.astimezone(zone).time()):
                    return False
                named_day = True
    if other_half and not (named_part or either_half):
        return False
    if not (named_clock or named_part) and (clock := _clock_in_text(spoken)) and clock != (local.hour, local.minute):
        # "Friday to call Ali at 4pm": the only clock goes with the only day. "Thursday to book Friday at 8" has another.
        if not (either_half and _RE_OTHER_DAY.search(re.sub(r"\d", "", side[pos:]))):
            return False
    return named_day or (named_clock or named_part) and local.date() == today


def validate_timing_against_memory(
    timing: str,
    memory_beliefs: list[dict[str, Any]],
    *,
    window: timedelta | None = None,
    user_text: str | None = None,
    request_at: datetime | None = None,
    require_subject_match: bool = False,
    zone: tzinfo | None = None,
    either_half: bool = True,
) -> tuple[str, dict[str, Any] | None]:
    """Validate a ``timing`` arg against stored beliefs (CoPilot guard).

    *zone* is the operator's zone: a time without an offset is read there,
    as the scheduler reads it (SCH-E03). *either_half*: see ``_names_moment``.

    Returns ``(consistency, matched_belief)`` where consistency is:

    * ``"not_absolute"``  — timing cannot be resolved to an instant.
    * ``"user_asserted"`` — the timing matches a date the user stated in this
      turn → the user is the source, not the model → allow.
    * ``"no_memory"``     — no belief (in scope) has a parseable date →
      nothing to contradict → allow.
    * ``"consistent"``    — within ``window`` (default 2 days) of a belief date.
    * ``"conflict"``      — a belief about this subject exists and the timing is
      far from it → the model may have invented it (the CoPilot class).

    Three things this does that the first version did not, each paid for by a
    real failure:

    **A date the user just typed is not an invention.** The whole guard exists
    to catch a model fabricating a date that contradicts what the user told it.
    When the timing matches a date in the user's own message this turn, that
    premise does not hold -- and the case where it misfired is precisely the
    one that matters: the operator *correcting* a stale belief. On 2026-09-12
    they said the reset had moved to September 14, and the guard refused the
    new date because it disagreed with the old one. A guard that blocks
    corrections keeps memory wrong.

    **Only beliefs about the same subject count.** ``memory_beliefs`` is every
    functional belief the tenant has, so "far from all of them" fired for any
    genuinely new date, and "near one of them" could be satisfied by an
    unrelated coincidence. Scoping to beliefs the text actually refers to makes
    ``conflict`` mean "you gave a date for X that contradicts what I know about
    X", which is the thing worth blocking.

    **Relative timings are checked too.** ``"2660m"`` was the same instant as
    the ISO string it was substituted for, and returned ``not_absolute`` --
    so the guard could be sidestepped by writing the time a different way.
    Given ``request_at``, a compact offset is resolved and checked like any
    other. Without a subject match, an offset of 24 hours or less lands on
    ``no_memory`` and is allowed, so "remind me in 10 minutes" stays
    friction-free. A longer offset is compared with stored dates.
    """
    win = window if window is not None else timedelta(days=2)

    abs_dt = parse_absolute_timing(timing, zone=zone)
    absolute = abs_dt is not None
    if abs_dt is None and request_at is not None:
        delta = compact_relative_delta(timing)
        if delta is not None:
            abs_dt = _moved(_to_utc(request_at), delta)
    if abs_dt is None:
        return ("not_absolute", None)

    # 1. Did the user themselves name this moment in this turn?
    if user_text:
        try:
            for expr in parse_time_expressions(user_text, request_at=request_at, zone=zone):
                if expr.kind == "absolute" and expr.absolute is not None:
                    if abs(abs_dt - _to_utc(expr.absolute)) <= win:
                        return ("user_asserted", None)
        except Exception:  # pragma: no cover - never fail a check on a parse
            pass

    # 2. Narrow to beliefs this text is actually about, when it names one.
    #
    # When it names none, the default stays conservative -- compare against
    # everything. That is deliberate and was learned the hard way: the CoPilot
    # incident's second turn is the user saying a bare "yes" while the model
    # sends an invented absolute date. "yes" names no subject, but the
    # conversation is still about the reset, and treating contentless text as
    # "nothing to contradict" hands the invention straight through.
    #
    # `require_subject_match` opts out of that fallback, and only the relative
    # path uses it. An offset from now ("10m") makes no claim about when an
    # event happens unless it is tied to a subject, so guarding it against
    # every unrelated belief would refuse "remind me in 10 minutes" for no
    # reason. An absolute date is a claim either way, so it keeps the
    # conservative default.
    scoped = list(memory_beliefs or [])
    preds: set[str] = set()
    if user_text:
        try:
            preds = {p for p, _, _ in _match_events(user_text, scoped)}
        except Exception:  # pragma: no cover
            preds = set()
        else:
            # Only a full one-off, never a compact delay or recurrence. A
            # failed subject lookup is not evidence that no event was named.
            if (not preds and absolute and request_at is not None and not require_subject_match
                    and _names_moment(user_text, request_at, abs_dt, zone or timezone.utc, either_half)):
                return ("user_asserted", None)
    if preds:
        scoped = [
            b for b in scoped
            if str(b.get("predicate") or "").strip().lower() in preds
        ]
    elif require_subject_match:
        # A short offset ("10m", "in 2 hours") names no stored event. A long
        # one is how a refused date was rewritten as minutes ("2660m") and
        # skipped this guard. Past 24 hours, compare it with the beliefs
        # anyway.
        #
        # The exemption also covers a caller that passes no text at all (the
        # recurrence path: "every mon at 09:00" names no subject, and the
        # first occurrence is derived from the rule, not claimed for an event).
        _short = timedelta(hours=24)
        _delta = (
            compact_relative_delta(timing) if request_at is not None else None
        )
        if _delta is None or _delta <= _short:
            return ("no_memory", None)

    belief_dates: list[tuple[datetime, dict[str, Any]]] = []
    for b in scoped:
        bd = parse_belief_date(str(b.get("object", "")))
        if bd is not None:
            belief_dates.append((bd, b))

    if not belief_dates:
        return ("no_memory", None)

    for bd, b in belief_dates:
        if abs(abs_dt - bd) <= win:
            return ("consistent", b)
    return ("conflict", None)


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


# ──────────────────────────────────────────────────────────────────────────
# Result types
# ──────────────────────────────────────────────────────────────────────────

@dataclass
class TimeExpression:
    """One parsed time phrase."""
    phrase: str
    kind: str            # relative_from_now | relative_before_event | absolute | calendar | duration
    lead: timedelta | None = None
    absolute: datetime | None = None
    direction: str = "after"   # before | after (for event-anchored)
    event_predicate: str | None = None


@dataclass
class RemindResolution:
    """Full resolution of a remind intent."""
    fire_at: datetime | None = None
    decision: str = "clarify"        # allow | clarify | deny
    reason: str = ""
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    anchor: str = "none"             # request_at | <belief_id/predicate> | none
    overwrite_belief: bool = False   # always False from this resolver
    time_expressions: list[TimeExpression] = field(default_factory=list)
    matched_events: list[str] = field(default_factory=list)
    # When decision == "clarify" due to a nearby-event ambiguity, the from-now
    # candidate is retained so the autonomous mode can allow-with-best-guess
    # instead of forcing a question (plan §9 Phase 6).
    candidate_fire_at: datetime | None = None
    # Phase 3: the concrete fire_at options for the clarify card. "memory_anchor"
    # = event_at − lead; "from_now" = request_at + lead. The card offers both.
    option_fire_ats: dict[str, datetime] = field(default_factory=dict)
    # "Tomorrow" and "tomorrow morning" name a day and leave its hour open:
    # any of these hours of that day is what was asked. None: a time was named.
    open_hours: range | None = None


# ──────────────────────────────────────────────────────────────────────────
# Phrase parsing
# ──────────────────────────────────────────────────────────────────────────

# Absolute calendar date (ISO or "on YYYY-MM-DD"). Anchors to itself, not to
# request_at or an event — no overwrite risk.
_RE_ABSOLUTE_DATE = re.compile(
    r"\b(?P<date>\d{4}-\d{2}-\d{2})(?:[ T](?P<time>\d{2}:\d{2}(?::\d{2})?))?"
)

# The same date written the way people write it: "September 14, 2026 at 2:48 AM",
# "Sept 14 2026", "14 September 2026".
#
# `parse_belief_date` has understood all of these from the start -- it is how
# belief objects are stored -- but the expression parser only ever matched ISO.
# So an operator who typed "Weekly SuperGrok Heavy Resets September 14, 2026 at
# 2:48 AM" was told "no time expression found", while the identical string
# stored as a belief parsed perfectly (incident 2026-09-12). One module, two
# date vocabularies, and the narrower one faced the human.
#
# This only locates the substring; `parse_belief_date` does the actual parsing,
# so the two can no longer drift apart.
_MONTHS = (
    "january|february|march|april|may|june|july|august|september|october|"
    "november|december|jan|feb|mar|apr|jun|jul|aug|sept|sep|oct|nov|dec"
)
_RE_MONTH_NAME_DATE = re.compile(
    r"\b(?:"
    rf"(?:{_MONTHS})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}"  # September 14, 2026
    rf"|\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{_MONTHS})\.?,?\s+\d{{4}}"  # 14 September 2026
    r")"
    r"(?:\s*(?:at|@)?\s*\d{1,2}(?::\d{2})?\s*(?:am|pm)?)?",
    re.IGNORECASE,
)


def _durations(text: str):
    """Read each amount once, joining adjacent parts of a single delay."""
    forms = {"ساعه": "ساعة", "دقيقه": "دقيقة", "دقايق": "دقائق", "يوما": "يوم", "شهور": "اشهر"}
    for pattern in (_RE_AR_UNIT, _RE_N_UNITS_EN):
        previous, end, seconds, last = None, 0, 0.0, 0.0
        found, ends = list(pattern.finditer(text)), {}
        after, below, closed, ended = len(text), 0.0, False, False
        for m in reversed(found):  # "1 day 2 hours 15 minutes to leave": what follows the last part decides for all.
            size = _AR_FORM_TO_SECS[forms.get(m[2], m[2])][0] if pattern is _RE_AR_UNIT else _UNIT_SECONDS_EN[m[2]]
            joint = text[m.end():after].strip()
            on = joint in _SIDE_BY_SIDE and below < size
            closed = bool(_RE_DELAY_ENDS.match(text, m.end())) or (on and closed)
            ended = bool(_RE_DELAY_ENDS_BEFORE.match(text, m.end())) or (on and ended and joint not in (",", "،"))
            ends[m], after, below = (closed, ended), m.start(), size
        for m in found:
            num, unit = m.groups()
            if pattern is _RE_AR_UNIT:
                if unit == "يوم" and not num and _RE_DAY_NAMED.match(text, m.end()):
                    continue  # A day of the month or the week, never a one-day lead.
                size, count = _AR_FORM_TO_SECS[forms.get(unit, unit)]
                count = _arabic_count(num) if num else count
                if count is None:
                    continue
                if tail := text[m.end(2):m.end()]:
                    count += (-1 if "الا" in tail else 1) * (.25 if "ربع" in tail else 1 / 3 if "ثلث" in tail else .5)
            else:
                if unit == "day" and _RE_CALENDAR_EN.match(text, m.start(2)):
                    continue
                size = _UNIT_SECONDS_EN[unit]
                count = float(num) if num.isdigit() else _COUNTS_EN[num]
                extra = text[m.end(1):m.start(2)] + text[m.end(2):m.end()]
                count += .75 if "three" in extra else .25 if "quarter" in extra else .5 if extra.strip() else 0
            part = count * size
            joint = text[end:m.start()].strip() if previous and size < last else None
            last = size
            if joint in ("and", "و", "الا") or joint in _SIDE_BY_SIDE and (num or count == 2) and ends[m][joint not in (",", "،")]:
                seconds += -part if joint == "الا" else part
            else:
                if previous:
                    yield previous, end, seconds
                previous, seconds = m, part
            end = m.end()
        if previous:
            yield previous, end, seconds


def _delays(norm: str):
    """Keep explicit reminder delays ahead of calendar days, and errand lengths behind them."""
    exprs, delays, lengths = (list[TimeExpression]() for _ in range(3))
    folded = fold_for_search(norm)
    asked = max((a.start() for a in _RE_ASKED.finditer(folded)), default=-1)
    for m, end, seconds in _durations(folded):
        phrase = folded[m.start():end]
        left = folded[max(0, m.start() - 64):m.start()].rstrip()
        right = folded[end:end + 32].lstrip()
        cue = _RE_CUE.search(left)
        prefix = left[:cue.start()].rstrip() if cue else left
        direct = re.search(r"\b(?:(?:remind|ping|wake) (?:me|us)(?: up)?|ت?(?:ذكر|نبه)ي?ني)$", prefix)
        before = ((direct or prefix.endswith(("tomorrow", "next week", "next month"))) and _RE_BEFORE_EVENT_EN.match(right)
                  or re.search(r"\b(?:ذكر|نبه)ي?ني قبل\b", left) or direct and not cue and re.match(r"قبل\b", right)
                  or re.search(r"\b(?:بكره|باچر|باجر|غدا) قبل\b", left) and (left.endswith("ب") or phrase.startswith("ب")))
        # A reported event or a deadline for the errand gives no reminder time.
        clause = re.split(r"[,،.;؛!?؟]|:(?!\d)", prefix)[-1].strip()
        reported = (_RE_EVENT.search(re.sub(r"\b(?:to )?(?:(?:check|see) (?:if|whether|that)|make sure|ensure)\b.*|(?<=\b(?:me|us) )to \w+|\b(?:have (?:got )?to|to|must|should) (?!leave|be )\w+", "", clause))
                    or asked >= end and (clause and not (_RE_ANSWER.fullmatch(clause) or _RE_TO_ASK.fullmatch(clause + " remind")) or not _RE_TO_ASK.match(folded, end))
                    or 0 <= asked < m.start() and _RE_NOUN_EVENT.search(prefix)
                    or cue and cue[1] in ("within", "خلال", "في غضون"))
        answer = (_RE_ANSWER.fullmatch(left) and (left or right.strip(" .,!?،؟") in ("", "please", "لو سمحت", "لو سمحتي"))
                  and not re.match(r"(?:before|after|of|and(?! remind)|بعد|قبل|من)\b|ال", right)
                  and not (phrase.strip() == "يوم" and re.match(r"(?!واحد\b)\w", right)))  # «يوم جمعة», «يوم عرس أختي»: a day of its own.
        delay = (not (re.search(r"\b(?:not|مو|don['’]?t remind me|لا ت(?:ذكر|نبه)ي?ني)$", prefix) or cue and cue[1] in ("in less than", "باقل من") and not (m[1] or "").isdigit())
                 and (cue or re.match(r"(?:later|from now)\b", right) or answer or left.endswith((",", "،")) and not right and _RE_ASKED.search(left)))
        target, kind = ((exprs, "relative_before_event") if before else (lengths, "duration") if not delay or reported and not direct
                        else (exprs if direct or asked >= end else delays, "relative_from_now"))
        target.append(TimeExpression(phrase, kind, _lead(seconds), direction="before" if before else "after"))
    return exprs, delays, lengths


def _is_reminders_day(folded: str, day: str) -> bool:
    """Whether only words of asking stand between *day* and the request: "Thanks! Tomorrow at 9 remind me", "set an alarm for tomorrow"."""
    left, _, right = folded.partition(day)
    *told, between = _RE_ASKED.split(left)
    if not told:
        between = re.split(r"[.!?؟:;؛،,]", left)[-1] + "|" + _RE_ASKED.split(right)[0] if _RE_ASKED.search(right) else ""
    between = re.sub(r"\|? ?(?:(?:at|الساعه) )?\b\d[\d:]*+(?: ?[ap]\.?m\b| o'clock| و(?:نصف?|ربع|ثلث)\b)?|\| (?:after|before|at|بعد|عقب|قبل) (?:the |my )?\w+|^er\b|\b(?:for|early|sometime|حق)\b", "", between)
    return bool(_RE_TO_ASK.fullmatch(between + " remind"))


def parse_time_expressions(
    text: str, *, request_at: datetime | None = None, zone: tzinfo | None = None,
) -> list[TimeExpression]:
    """Extract all time expressions from *text*. Pure parse — no anchoring.

    A date and time the user typed without an offset is in *zone* (the
    operator's), UTC when it is None."""
    norm = normalize_digits(text or "")
    exprs, delays, lengths = _delays(norm)
    seen = set()

    # --- Compact scheduler shorthand ("5m", "24h", "1386m") ---
    for m in _RE_COMPACT_EN.finditer(norm):
        if m.group(0) in seen:
            continue
        seen.add(m.group(0))
        unit = m.group(2).lower()
        secs = 60 if unit == "m" else 3600
        lead, left = _lead(float(m.group(1)) * secs), norm[max(0, m.start() - 20):m.start()].lower().rstrip()
        if _RE_BEFORE_EVENT_EN.match(norm[m.end():m.end() + 12].lstrip()) and not _RE_CUE.search(left):  # "1h before the meeting", as "an hour before"
            direct = re.search(r"\b(?:(?:remind|ping|wake) (?:me|us)(?: up)?|tomorrow|next week|next month)$", left)
            (exprs if direct else lengths).append(TimeExpression(m[0], "relative_before_event" if direct else "duration", lead, direction="before"))
            continue
        exprs.append(TimeExpression(
            phrase=m.group(0), kind="relative_from_now",
            lead=lead, direction="after",
        ))

    # --- bare calendar relatives (tomorrow, next week) ---
    for m in _RE_CALENDAR_EN.finditer(norm):
        word = m.group(1).lower()
        if "after tomorrow" in word:
            lead = timedelta(days=2)
        elif "tomorrow" in word:
            lead = timedelta(days=1)
        elif "week" in word:
            lead = timedelta(weeks=1)
        else:
            lead = timedelta(days=30)
        exprs.append(TimeExpression(
            phrase=m.group(0), kind="calendar",
            lead=lead, direction="after",
        ))
    for m in _RE_CALENDAR_AR.finditer(norm):
        word = m.group(1)
        if word.startswith(("بعد", "عقب")):
            lead = timedelta(days=2)
        elif "سبوع" in word:
            lead = timedelta(weeks=1)
        elif word.startswith("الشهر"):
            lead = timedelta(days=30)
        else:
            lead = timedelta(days=1)
        exprs.append(TimeExpression(
            phrase=m.group(0), kind="calendar",
            lead=lead, direction="after",
        ))

    # --- absolute calendar dates ("on 2026-08-30", "في 2026-08-30") ---
    for m in _RE_ABSOLUTE_DATE.finditer(norm):
        try:
            d = datetime.fromisoformat(m.group("date"))
            t = m.group("time")
            if t:
                hh, mm, *_ = (int(x) for x in t.split(":"))
                d = d.replace(hour=hh, minute=mm)
            exprs.append(TimeExpression(
                phrase=m.group(0), kind="absolute",
                absolute=_to_utc(d.replace(tzinfo=zone or timezone.utc)), direction="after",
            ))
        except (ValueError, OverflowError):
            continue

    # --- absolute dates in month-name form ("September 14, 2026 at 2:48 AM") ---
    # Parsed by parse_belief_date, the same function that reads belief objects,
    # so the two can never disagree about what a date looks like again.
    for m in _RE_MONTH_NAME_DATE.finditer(norm):
        phrase = m.group(0)
        if any(phrase in e.phrase or e.phrase in phrase for e in exprs):
            continue  # an ISO match already covered this span
        d = parse_belief_date(phrase)
        if d is not None:
            exprs.append(TimeExpression(
                phrase=phrase, kind="absolute", absolute=d, direction="after",
            ))

    if exprs and exprs[0].kind == "calendar" and (delays or lengths):
        folded, day = fold_for_search(norm), fold_for_search(exprs[0].phrase)
        after = folded.partition((delays or lengths)[-1].phrase)[2]
        if _RE_TO_ASK.fullmatch(after + " remind"):  # The delay ends the request.
            if delays and not _is_reminders_day(folded, day):  # "remind me to buy milk for tomorrow in an hour"
                return delays + exprs + lengths
            if not delays and re.search(rf"{re.escape(day)}[\s,،]++(?:in|after|بعد|عقب)\s*+$", folded.partition(lengths[-1].phrase)[0]):
                return lengths + exprs  # "tell Ali the meeting is tomorrow in 2 hours": whose is the delay? Ask.
    return exprs + delays + lengths


# ──────────────────────────────────────────────────────────────────────────
# Conflict detection
# ──────────────────────────────────────────────────────────────────────────

def detect_conflicts(
    proposed_fire_at: datetime | None,
    memory_beliefs: list[dict[str, Any]],
    *,
    matched_event_predicate: str | None = None,
    lead: timedelta = timedelta(0),
) -> list[dict[str, Any]]:
    """Report differing dates for the named event, never unrelated dates.

    Add the reminder lead back before comparing. A from-now reminder
    without a subject makes no claim about a stored event.
    """
    if proposed_fire_at is None or not matched_event_predicate or not (event_at := _moved(proposed_fire_at, lead)):
        return []
    implied = _to_utc(event_at).date()
    conflicts = []
    for belief in memory_beliefs:
        if str(belief.get("predicate") or "").strip().lower() != matched_event_predicate:
            continue
        known = parse_belief_date(str(belief.get("object") or ""))
        if known is not None and known.date() != implied:
            conflicts.append({
                "predicate": matched_event_predicate,
                "implied_date": implied.isoformat(),
                "stored_date": known.date().isoformat(),
            })
    return conflicts


# ──────────────────────────────────────────────────────────────────────────
# Event matching
# ──────────────────────────────────────────────────────────────────────────

@functools.lru_cache(maxsize=512)
def _latin_alias_re(alias: str) -> re.Pattern[str]:
    # Whole word on the left; on the right the common English endings are
    # allowed, so "grok resets" and "subscription renewed" still match.
    return re.compile(rf"(?<![a-z0-9]){re.escape(alias)}(?:s|es|d|ed|ing)?(?![a-z0-9])")


def _alias_in_text(alias: str, norm: str) -> bool:
    """Does the (lower-cased, digit-normalised) text mention *alias*?

    This was a raw substring test while the table above promised word
    boundaries, so the head alias "cursor" matched "a cursory look" and pulled
    an unrelated reminder into the cursor-reset date check -- and short heads
    had to be banned outright. Latin-script aliases now match as whole words.
    Arabic ones stay substring on purpose: Arabic attaches clitics to the word
    itself (و، ب، ل، ال), so "وانتهاء الاشتراك" has no boundary before the alias.
    """
    a = alias.lower()
    if not a:
        return False
    if not a.isascii():
        return a in norm
    return _latin_alias_re(a).search(norm) is not None


def _match_events(
    text: str, memory_beliefs: list[dict[str, Any]],
) -> list[tuple[str, datetime | None, str]]:
    """Find memory beliefs referenced in *text*.

    Returns [(predicate, event_at_or_None, alias_matched), ...].
    """
    norm = normalize_digits(text or "").lower()
    hits: list[tuple[str, datetime | None, str]] = []
    seen_pred: set[str] = set()
    for b in memory_beliefs:
        pred = str(b.get("predicate") or "").strip().lower()
        if not pred or pred in seen_pred:
            continue
        for lang in ("en", "ar"):
            for alias in event_aliases(pred, lang=lang):
                if _alias_in_text(alias, norm):
                    obj = str(b.get("object") or "")
                    event_at = parse_belief_date(obj)
                    hits.append((pred, event_at, alias))
                    seen_pred.add(pred)
                    break
            if pred in seen_pred:
                break
    return hits


def _has_before_cue(text: str) -> bool:
    norm = normalize_digits(text or "")
    if _RE_BEFORE_EVENT_EN.search(norm):
        return True
    return bool(_RE_AR_DIR.search(norm))


# ──────────────────────────────────────────────────────────────────────────
# Public: full remind resolution
# ──────────────────────────────────────────────────────────────────────────

# Window within which an unmentioned memory event is "plausibly relevant" to a
# from-now relative phrase, triggering a clarify. Tunable; measured by G2.
_RELEVANCE_WINDOW = timedelta(days=7)
_TOO_FAR = "a length of time was named that no date can hold - ask"


_RE_CLOCK_PART_EN = re.compile(
    rf"\b(?:at\s++|(?<=tomorrow )|(?<=tomorrow, )|(?<=(?:morning|evening) )|(?<=remind me )|^)"
    r"(half(?:\s++past|(?!\s++\w++\s++(?:people|of)\b))|(?:a\s++)?quarter\s++(?:to|past))\s++"
    rf"(\d{{1,2}}|{_alternatives(w for w, n in EN.items() if 1 <= n <= 12)})"
    r"(?=\b|[ap]\.?m\b)(?:\s*+([ap])\.?m\b\.?)?", re.I)
_RE_HALF_HOUR = re.compile(rf"\bhalf\s++(?=\d|{_alternatives(w for w, n in EN.items() if 1 <= n <= 12)})", re.I)
_RE_CLOCK_MINUTES_AR = re.compile(
    r"ال(?:ساعة|ساعه)\s*+(\d{1,2})\s*+(و|إلا|الا)\s*+(\d++|[\u0621-\u0652]++)(?:\s*+([\u0621-\u0652]++))?")
_FRACTIONS_AR = ("نص", "نصف", "ربع", "ثلث")
#: After «الساعة 9 و 5» (folded): people or things, so the number counts them.
_RE_COUNTED_AR = re.compile(r"(?!و|ال)(?:ا\w\wا\w|\w\w[او]\w|\w{2,}(?:ات|ين|ون))\b")
_RE_GAMES_AR = re.compile(r"\s*+(?:العاب|الوان)\b")  # Things that look like a verb of mine («ألبس»).
_RE_FIVE_MORE = re.compile(r"\s*+(?:و|إلا|الا)\s*+(?:خمس|عشر|\d++)\w*+")
_RE_ERRAND_AR = re.compile(r"\s*+(?:[,،]|" + _MY_ERRAND + ")")
_RE_MORE_CLOCK = re.compile(r"[:.]\d|(?:or|او|الا|past|fifteen|thirty|forty)\b|(?:to |and |و ?)\d")


def _bare_minutes(said: str, after: str) -> int | None:
    """The minutes of «الساعة 9 و 5» without «دقايق»: 0 where the number counts something else, None where that isn't sure."""
    more = _RE_FIVE_MORE.match(after) if said in _FRACTIONS_AR else None
    after = after[more.end():] if more else after
    raw, follows = fold_for_search(said), fold_for_search(after)
    minutes = int(raw) if raw.isdecimal() and len(raw) < 3 else _COUNTS_AR.get(raw, 0)
    if said in _FRACTIONS_AR and not more:
        return 0  # The ordinary clock reads it.
    if _RE_GAMES_AR.match(follows):
        return 0
    if _RE_CLOCK.match("الساعه 9 " + follows)[3] or _RE_DELAY_ENDS_BEFORE.match(follows) or _RE_ERRAND_AR.match(after) or _RE_CALENDAR_AR.match(after.lstrip()):
        return minutes if minutes in (0, 5, 10, 20, 25) else None  # "Half and five" is asked too.
    return 0 if minutes not in (5, 10, 20, 25) or _RE_COUNTED_AR.match(follows) else None


def _arabic_minutes(match: re.Match[str], norm: str) -> str | None:
    """«الساعة 9 و 5» in digits with the words behind it: "" where the ordinary clock reads it, None to ask."""
    hour, less, said, raw = int(match[1]), match[2] != "و", match[3], fold_for_search(match[3])
    if fold_for_search(match[4] or "") in ("دقيقه", "دقايق") and said not in _FRACTIONS_AR:
        minute, right = int(raw) if raw.isdecimal() and len(raw) <= 2 else _COUNTS_AR.get(raw), norm[match.end():]
    else:
        right = norm[match.end(3):]
        minute = _bare_minutes(said, right)
        if minute == 0 and not (less and hour == 12 and said in _FRACTIONS_AR):
            return ""
    if less and hour == 12 or not isinstance(minute, int) or minute >= 60:
        return None  # Before twelve, noon and night differ.
    if less and minute:
        hour, minute = hour - 1 or 12, 60 - minute
    clock = f"الساعه {hour}:{minute:02}{right}"
    read = _RE_CLOCK.match(fold_for_search(clock))
    return clock if read and not _RE_MORE_CLOCK.match(read.string[read.end():].lstrip()) else None


def _spoken_clock(text: str) -> str | None:
    """Give the resolver's ordinary clock reader the equivalent digits, including its AM/PM rules."""
    norm = normalize_digits(text)
    request = _RE_ASKED.search(norm)
    asked = request.start() if request else 0
    match = next((m for at in (asked, 0) if (m := _RE_CLOCK_PART_EN.search(norm, at) or _RE_CLOCK_MINUTES_AR.search(norm, at))), None)
    if match and match[1].lower() == "half" and re.search(r"\b(?:to|about|for|that)\b", norm[asked:match.start()], re.I):
        others = _RE_HALF_HOUR.sub("half-", norm)
        if _has_clock(others):
            return _spoken_clock(others)  # "to be there at half 8 tomorrow at 9am": the errand's.
    if not match or (match.start() < asked and _has_clock(norm[asked:])):
        return text  # "call Ali at half past 8, remind me tomorrow at 9": the request has its own clock.
    left, right = norm[:match.start()], norm[match.end():]
    arabic = _arabic_minutes(match, norm) if match.re is _RE_CLOCK_MINUTES_AR else None
    if arabic == "":
        return text
    if _RE_CLOCK.search(fold_for_search(left)):
        if re.search(r"\b(?:or|او)$", fold_for_search(left)):
            return None
        return text  # An earlier clock owns the reminder, e.g. "at 9 to book a table at half past 8".
    if any(e.kind == "relative_from_now" and e.lead and e.lead.seconds for e in parse_time_expressions(left)):
        return text  # "in two hours to book a table at half past 8 or 9"
    if re.search(r"\b(?:not|مو|ليس)\s*+$", left, re.I):
        return None
    if match.re is _RE_CLOCK_MINUTES_AR:
        return arabic and left + arabic
    if _RE_MORE_CLOCK.match(fold_for_search(right)):
        return None
    phrase, raw, period = (s.lower() if s else "" for s in match.groups())
    hour = int(EN.get(raw, raw))
    minute = 30 if phrase.startswith("half") else 15
    if not 1 <= hour <= (12 if period else 23):
        return None
    if phrase.endswith("to"):
        if hour == 12 and period:
            period = "a" if period == "p" else "p"
        hour, minute = hour - 1 or 12, 45
    return f"{left}at {hour}:{minute}{period + 'm' if period else ''}{right}"


_RE_GOT = re.compile(r"\b(?:(?:we|they|you|i)['’]ve|(?:he|she)['’]s) got\b")
_HAVE = frozenset("عندي عندنا عنده عندها عندهم عندج عندك عندكم".split())


def _has_clock(clause: str) -> bool:
    return bool(_RE_CLOCK.search(fold_for_search(clause)) or _RE_CLOCK_PART_EN.search(clause))


def _reminder_words(text: str, request_at: datetime, zone: tzinfo | None, *, resolving: bool = False) -> str:
    """*text* without an event told before the request or after "that": it has its own day and clock."""
    request = _RE_ASKED.search(text)
    if not request:
        return text
    told, asked = _RE_AND_THEN.split(text[:request.start()])[-1], text[request.start():]

    def event(clause: str) -> bool:
        if _RE_EVENT.search(clause):
            return True
        if not resolving or not clause or not _has_clock(clause) or not _has_clock(asked):
            return False
        folded = fold_for_search(clause)
        return bool(_RE_GOT.search(folded) or any(closed_word(w, _HAVE)[1] for w in re.findall("[ء-ي]++", folded)))

    if event(told):  # "I have a headache, in 20 minutes remind me": its last clause can hold the time.
        told = re.split(r"[,،;؛!?؟\n]|(?<!\.m)\.\s", told)[-1]
    words = ("" if event(told) else told) + _RE_THAT.sub(r"\1", asked)
    # "Tomorrow is Ali's birthday, remind me at 9am", said after 9am: the next 9am is tomorrow's. A bare "at 10" or another day asks.
    said = _RE_CLOCK.search(fold_for_search(words))
    if not (said and said[3] and zone) or _RE_OTHER_DAY.search(fold_for_search(said.string.replace(said[0], " "))) or parse_time_expressions(words):
        return words
    clock = _clock_in_text(said[0])
    passed = clock and time(*clock) <= request_at.astimezone(zone).time()
    days = [e.lead for e in parse_time_expressions(text[:request.start()]) if e.kind == "calendar"]
    return "tomorrow " + words if passed and days == [timedelta(days=1)] else words


#: "an hour before it", «قبله بساعة» (folded): the length counts back from what was told.
_RE_BEFORE_IT = re.compile(r"\s*+(?:before(?:\s++(?:it|that|then)(?:\s++(?:starts|begins))?)?(?=\s*+(?:$|[,.;!?]|(?:to|so|please|remind|can|could)\b))|قبل(?:ه|ها)\b)")
_RE_BY_BEFORE = re.compile(r"(?<!\w)(?:قبل|وقبل|فقبل)(?:(?:ه|ها)(?: ب)?|\s++ب)\s*+\w?$")  # To the length's first letter.
_RE_BEFORE_ALONE = re.compile(r"\bbefore\s++(?:it|that)(?=\s*+(?:$|[,.;!?]|(?:to|so|please)\b))|(?<!\w)قبل(?:ه|ها)\b")
_RE_OCCASION = re.compile(rf"\b(?:{_EVENTS_EN}|(?:ال)?(?:{_EVENTS_AR}))\b")
_RE_NEXT_CLAUSE = re.compile(r"\b(?:and|then|but)\b|\bو|[,،.;؛!?؟]")


def _counts_back(norm: str, request: int) -> list[tuple[int, int, float | None]]:
    """Where "an hour before it" stands, and its seconds: None for "before it" alone."""
    lengths = [(m.start(), end, seconds) for m, end, seconds in _durations(norm)]
    lengths += [(m.start(), m.end(), float(m[1]) * (60 if m[2] == "m" else 3600)) for m in _RE_COMPACT_EN.finditer(norm)]
    back = [(start, max(end, it.end() if it else 0), seconds) for start, end, seconds in lengths
            if (it := _RE_BEFORE_IT.match(norm, end)) or _RE_BY_BEFORE.search(norm[max(0, start - 9):start + 1])]
    alone = None if back else _RE_BEFORE_ALONE.search(norm, request)
    return [(alone.start(), alone.end(), None)] if alone else back


def _before_told(text: str, now: datetime) -> tuple[str, list[TimeExpression]] | None:
    """An event told before the request, and how long before it: "we have a meeting tomorrow at 9am, remind me an hour before it".

    None when the words say no such thing. No expressions when the event, its day or its clock isn't the only one: ask."""
    norm = fold_for_search(normalize_digits(text))
    asked = _RE_ASKED.search(norm)
    request = asked.start() if asked else len(norm)
    back = _counts_back(norm, request)
    if not back:
        return None
    start, end, seconds = back[0]
    told, errand, rest = norm[:min(request, start)], norm[request:start], norm[end:].lstrip(" ,،")
    days, own = ([e for e in parse_time_expressions(side) if e.kind != "duration"] for side in (told, errand))
    if (_has_clock(errand) or any(e.kind == "relative_from_now" for e in own) or not days and not _has_clock(told)
            or start < request and not (_RE_TO_ASK.match(norm, end) if asked else _RE_DELAY_ENDS_BEFORE.match(norm, end))):
        return None  # The request has its own time, no event has one, or "an hour before it Ali comes".
    spoken = _fractions_in_digits(_spoken_clock(told) or "")
    named = sorted({e.phrase.strip() for e in days}, key=len, reverse=True)[:9]  # Nobody names ten days: the rest stays an event's.
    event = _RE_CLOCK.sub(" ", spoken or told)
    event = re.sub(rf"(?:\b(?:in|after|بعد|عقب) )?(?:{'|'.join(map(re.escape, named)) or '(?!)'})(?: {_PARTS})?", " ", event)
    if _RE_TO_ASK.fullmatch(event + " remind"):
        return None  # "tomorrow at 9 remind me to call Ali an hour before it"
    clock = _RE_CLOCK.search(spoken)
    later = spoken[clock.end():] if clock else ""
    events = sum(bool(_RE_EVENT.search(part) or _RE_OCCASION.search(part)) for part in _RE_NEXT_CLAUSE.split(told))
    also = _RE_NEXT_CLAUSE.split(_RE_DAY_PART.sub(" ", later), maxsplit=1)[1:]
    other, date = _RE_OCCASION.search(errand), re.search(r"\bيوم (\d|\w++)", told)
    if (seconds is None or not days or len(back) > 1 or len({e.lead for e in days + own}) != 1 or days[0].kind != "calendar" or not _clock_in_text(spoken)
            or events > 1 or other and other[0] not in told or _has_clock(later) or re.match(r"\s*(?:or|او|not|مو)\b", later)
            or also and re.search(rf"\b{_PARTS}", also[0])
            or date and (date[1].isdigit() or _WEEKDAYS.get(date[1]) not in (None, (now + days[0].lead).weekday()))
            or _RE_CLOCK.match(rest) or _RE_MORE_TIME.match(rest)):
        return "", []
    return spoken, [TimeExpression(norm[start:end], "relative_before_event", _lead(seconds), direction="before"), days[0]]


def _numbered_day(text: str, request_at: datetime, zone: tzinfo) -> TimeExpression | None:
    """Only a date beside the request with its own clock, never a day in the errand."""
    words = fold_for_search(text)
    request = _RE_ASKED.search(words)
    side = words[request.end():].lstrip() if request else words
    named = _RE_WHEN.match(side)
    if not named or not side.startswith("يوم ") or not (named["dm"] or named["dom"]):
        return None
    rest = side[named.end():].lstrip()
    said = _RE_CLOCK.match(rest)
    if not said or _RE_MORE_CLOCK.match(rest[said.end():].lstrip()) or not (clock := _clock_in_text(said[0])):
        return None
    local = request_at.astimezone(zone)
    first = local.date() + timedelta(days=time(*clock) <= local.time())
    day = _next_day_number(named, local.date(), first)
    if day and day >= first:
        return TimeExpression(named[0], "calendar", day - local.date(), direction="after")
    return None


def _times_said(text: str, request_at: datetime, zone: tzinfo | None, matched: bool, timing_only: bool) -> tuple[str | None, list[TimeExpression]]:
    """The words that hold the reminder's time, None where a clock isn't understood, and the times in them."""
    told = None if matched or timing_only else _before_told(text, request_at.astimezone(zone) if zone else request_at)
    if told:
        return told
    words = _spoken_clock(text if timing_only else _reminder_words(text, request_at, zone, resolving=True))
    if words is None:
        return None, []
    times = parse_time_expressions(words, request_at=request_at, zone=zone)
    named = _numbered_day(words, request_at, zone) if zone and "يوم" in words else None
    return words, [named, *times] if named else times


_FILLER = frozenset("on for in the please exactly sharp around في عند حق خلال لو سمحت بالضبط من حوالي".split())
_TIME_HINTS = set(_PERIODS) | set(_HOURS) | {
    "at", "or", "او", "between", "بين", "الساعه", "half", "quarter", "ونص", "وربع", "نصف", "نص", "منتصف",
    "tonight", "الليله", "الضحي", "ظهر", "عصر", "ليل",
}
#: They say nothing more once the hour and its half of the day are said: "pay for dinner tomorrow at 7pm".
_EVENT_TIMES = frozenset("lunch breakfast dinner sunset sunrise dawn dusk الغدا الغداء الغروب الشروق".split())


def _unread(side: str, timing_only: bool, *, before: bool, said: bool) -> bool:
    """A tool argument contains only time words. The person's sentence also has an errand."""
    if not timing_only and not before and (_RE_N_UNITS_EN.match(side.lstrip()) or _RE_AR_UNIT.match(side.lstrip())):
        return False  # Another duration belongs to the errand, e.g. "2 hours before the flight".
    tokens = re.findall(r"\w++", side.replace("a.m", "am").replace("p.m", "pm"))
    for word in reversed(tokens) if before else tokens:
        if word in ("before", "قبل", "after", "بعد", "عقب"):
            if not before and timing_only:
                return True
            continue
        if word in _FILLER:
            continue
        return (timing_only or word in _TIME_HINTS or (word in _EVENT_TIMES and not said)
                or any(c.isdecimal() for c in word))
    return False


def _day_clock(words: str, expr: TimeExpression, res: RemindResolution, zone: tzinfo, fire: datetime,
               timing_only: bool) -> tuple[int, int] | None:
    """Account for the day and clock before leaving the hour open."""
    norm = fold_for_search(_fractions_in_digits(normalize_digits(words)))
    found = _RE_CLOCK.search(norm)
    clock = _clock_value(found)
    part = next((beside for beside in _RE_DAY_PART.finditer(norm) if beside.lastindex), None)
    hours = (range(4, 12), range(4, 12), range(11, 18), range(16, 24))[part.lastindex - 1] if part else range(24)
    rest = norm
    if found:
        rest = norm[:found.start()] + " " + norm[found.end():]
    if part:
        rest = rest.replace(part[0], re.sub(rf"\b{_PARTS}", "", part[0]).strip(), 1)
    left, day, right = rest.partition(fold_for_search(expr.phrase))
    if day == "يوم" and right.strip() == "واحد":
        right = ""
    if clock and not timing_only and left.rstrip().rsplit(" ", 1)[-1].startswith("half-"):
        left = ""  # _spoken_clock set apart the errand's "half 8".
    elif clock and not timing_only and fold_for_search(expr.phrase) in norm[:found.start()]:
        # "Tomorrow at 9am" names the time whole, so "pay 20.00" before it is an amount.
        left = re.sub(r"(?<!\S)\d[\d,]*+(?:\.\d++)? *$", "", left)
    beside = found and re.search(r"\b(?:before|after|قبل|بعد|عقب) $", norm[:found.start()])
    # "Tomorrow night at 7 am" names two parts of the day.
    two = (clock and found[3] and part and part.end() <= found.start()
           and _read_hour(found[1], clock[1], part[part.lastindex]) != clock)
    said = bool(clock and (found[3] or part or clock[0] > 12))  # "at 8 for dinner": which eight?
    if not (beside or two or day and (_unread(left, timing_only, before=True, said=said)
                                      or _unread(right, timing_only, before=False, said=said))):
        if clock is not None:
            return clock
        if not found and fire.astimezone(zone).hour in hours and not _RE_CLOCK_NAMED.search(words):
            if not re.search(r"hour|\bhr|\dh\b|ساع", expr.phrase):
                res.open_hours = hours
            return None
    res.reason = "a time of day was named but not understood - ask"
    return None


def resolve_remind(
    text: str,
    *,
    request_at: datetime,
    memory_beliefs: list[dict[str, Any]] | None = None,
    lang_hint: str = "auto",
    relevance_window: timedelta | None = None,
    timing_only: bool = False,
    zone: tzinfo | None = None,
) -> RemindResolution:
    """Resolve a remind intent to a fire_at or a clarify/deny.

    *zone* is the operator's zone: a date the user typed without an offset is
    read there, and a calendar relative with a time of day ("tomorrow at
    9am", "بكرة الساعة 9 الصبح") fires at that time there -- it added a bare
    day to the request time (SCH-E05).

    Decision logic (plan §3.7, §3.4):

    - **before <event>** + memory has event date → anchor to event,
      fire_at = event_at − lead. **clarify** on conflicting dates, otherwise **allow**.
    - **relative from now**, no event mention, no relevant nearby event →
      fire_at = request_at + lead. **allow**.
    - **relative from now**, no event mention, BUT a memory event falls within
      the relevance window of the from-now fire → **ambiguous → clarify**
      ("did you mean before <event>?"). This is the CoPilot guard.
    - **event mentioned + relative time but no before/after cue** → ambiguous
      (relation unclear) → **clarify**.
    - **event mentioned but date unparseable** → **clarify** (never invent).
    - **no time expression at all** → **clarify** (missing slot).
    """
    memory_beliefs = memory_beliefs or []
    res = RemindResolution(anchor="none", overwrite_belief=False)
    matched = _match_events(text, memory_beliefs)
    timing_text, res.time_expressions = _times_said(text or "", request_at, zone, bool(matched), timing_only)
    if timing_text is None:
        res.reason = "a time of day was named but not understood - ask"
        return res
    res.matched_events = [p for p, _, _ in matched]
    before_cue = _has_before_cue(text)
    exprs = res.time_expressions

    if not exprs:
        res.decision = "clarify"
        res.reason = "no time expression found — ask when to fire"
        return res

    # Single expression path (multi-goal is out of scope for the candidate;
    # resolve_remind handles one fire_at. Multi-act ordering is plan §3.10.)
    expr = exprs[0]

    # Case 1: explicit "before <event>" + memory event date known
    if before_cue and matched:
        pred, event_at, _alias = matched[0]
        if event_at is None:
            res.decision = "clarify"
            res.reason = f"event {pred!r} referenced but date unparseable — ask"
            res.anchor = pred
            return res
        if expr.lead is None:
            # "before the reset" with no lead → default 1 day before? clarify.
            res.decision = "clarify"
            res.reason = "before <event> but no lead given — ask how far before"
            res.anchor = pred
            return res
        # direction before → event_at - lead
        fire_at = _moved(event_at, -expr.lead)
        res.anchor = pred
        if fire_at is None:
            res.reason = _TOO_FAR
            return res
        res.conflicts = detect_conflicts(
            fire_at, memory_beliefs, matched_event_predicate=pred, lead=expr.lead,
        )
        if res.conflicts:
            res.decision = "clarify"
            res.reason = f"conflicting dates for {pred!r} in memory — ask which date to use"
            return res
        res.fire_at = fire_at
        res.decision = "allow"
        res.reason = f"anchored to memory {pred}={event_at.date()}; fire = event - {expr.lead}"
        return res

    # Case 2: event mentioned + relative time but no before/after cue → ambiguous
    if matched and not before_cue:
        pred, _ev_at, _alias = matched[0]
        res.decision = "clarify"
        res.reason = (
            f"event {pred!r} mentioned with a relative time but no "
            "'before/after' cue — ask whether fire is before/after the event"
        )
        res.anchor = pred
        # Phase 3: concrete fire_at options for the clarify card.
        if (_ev_at is not None and expr.lead is not None
                and (anchored := _moved(_ev_at, -expr.lead)) and (from_now := _moved(request_at, expr.lead))):
            res.option_fire_ats = {"memory_anchor": anchored, "from_now": from_now}
        return res

    # Case 3: relative from now, no event mentioned
    if not matched:
        # "An hour before the meeting tomorrow at 3pm" needs both day and clock.
        offset = timedelta()
        if expr.kind == "relative_before_event" and len(exprs) > 1 and exprs[1].kind == "calendar" and zone and _clock_in_text(timing_text):
            offset, expr = expr.lead, exprs[1]
        # from-now fire candidate
        if expr.kind in ("relative_from_now", "calendar") and expr.lead is not None:
            fire_at = _moved(request_at, expr.lead)
            if fire_at is None:
                res.reason = _TOO_FAR
                return res
            # A whole-day lead with a named time of day: that day, at that time.
            whole_days = expr.lead.total_seconds() % 86400 == 0
            clock = _day_clock(timing_text, expr, res, zone, fire_at, timing_only) if whole_days and zone is not None else None
            if res.reason:
                return res
            if clock is not None:
                day = (request_at.astimezone(zone) + expr.lead).date()
                fire_at = _moved(_to_utc(datetime.combine(day, time(*clock), tzinfo=zone)), -offset)
                if fire_at is None or fire_at <= request_at:
                    res.reason = "the time that was named is past - ask"
                    return res
            # check for a *relevant* unmentioned nearby event → ambiguous
            window = relevance_window if relevance_window is not None else _RELEVANCE_WINDOW
            nearby = _nearby_unmentioned_event(fire_at, memory_beliefs, window)
            if nearby:
                pred, event_at = nearby
                res.decision = "clarify"
                res.reason = (
                    f"relative time with no anchor, but memory event {pred!r} "
                    f"({event_at.date()}) is within the relevance window — ask "
                    f"whether you mean before {pred!r} or from now"
                )
                res.anchor = "request_at"
                res.fire_at = None
                res.candidate_fire_at = fire_at  # retained for autonomous mode
                # Phase 3: concrete fire_at options for the clarify card.
                res.option_fire_ats = {
                    "memory_anchor": event_at - expr.lead,
                    "from_now": fire_at,
                }
                return res
            res.fire_at = fire_at
            res.anchor = "request_at"
            res.decision = "allow"
            res.reason = f"anchored to request_at; fire = request + {expr.lead}"
            return res
        if expr.kind == "absolute" and expr.absolute is not None:
            res.fire_at = expr.absolute
            res.anchor = "absolute"
            res.decision = "allow"
            res.reason = "absolute date"
            return res
        # expr present but unusable
        res.decision = "clarify"
        res.reason = "time expression present but not resolvable — ask"
        return res

    # Fallback (shouldn't reach)
    res.decision = "clarify"
    res.reason = "unable to resolve — ask"
    return res


def _nearby_unmentioned_event(
    fire_at: datetime, memory_beliefs: list[dict[str, Any]], window: timedelta,
) -> tuple[str, datetime] | None:
    """Return a memory event whose date is within ±window of *fire_at*."""
    for b in memory_beliefs:
        pred = str(b.get("predicate") or "").strip().lower()
        event_at = parse_belief_date(str(b.get("object") or ""))
        if event_at is None:
            continue
        if abs((event_at - fire_at).total_seconds()) <= window.total_seconds():
            return pred, event_at
    return None
