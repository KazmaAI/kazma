"""Account-specific evidence and the one universal automation disclosure."""
from __future__ import annotations

import logging
import re

from kazma_core.x_api.consent import _words

logger = logging.getLogger(__name__)

PROFILE_QUERY = "location services website من نحن موقعنا خدماتنا"
EN = "This account uses Kazma AI Agent: kazma.ai"
AR = "هذا الحساب يستخدم وكيلة الذكاء الاصطناعي كاظمه: kazma.ai"
GULF = "نستخدم بهالحساب كاظمه، وكيلة الذكاء الاصطناعي: kazma.ai"


def language(text: str) -> str:
    words = set(_words(text))
    if words.intersection(("شنو", "منو", "شلون", "هالحساب", "وش", "تستخدمونه", "وين")):
        return "gulf"
    return "ar" if any("ء" <= c <= "ي" for c in text) else "en"


def _automation_question(text: str) -> bool:
    words = [w for w in _words(text) if not w.startswith("@")]
    phrase = " " + " ".join(words) + " "
    if any(" " + cue + " " in phrase for cue in (
        "are you a bot", "are you an ai", "are you automated", "are you human", "who runs this account", "who runs your account", "what runs your account",
        "what runs you", "who handles your replies", "who controls this account", "who is replying",
        "who manages this account", "who writes your replies", "who answers for you", "what runs this account",
        "who replies for you", "who is behind this account", "what powers you", "what powers this account", "who operates this account", "are you a robot",
        "منو يدير هالحساب", "من يدير هذا الحساب", "من يشغل الحساب", "من يدير الحساب", "من يكتب الردود",
        "من يكتب ردودكم", "منو يكتب ردودكم", "من يرد علي الرسائل", "مين بيدير الحساب", "مين بيرد", "من يكتب ردودك", "منو يرد عليكم", "من يرد علي",
        "هل انت بوت", "هل انتي بوت", "هل انت روبوت", "هل انت انسان", "انت ذكاء اصطناعي",
    )):
        return True
    tokens = set(words)
    if "؟" in text and any(cue in phrase for cue in (" انت بوت ", " انتي بوت ", " انت روبوت ")):
        return True
    asking = (tokens.intersection(("what", "which", "how", "who", "هل", "اي", "شنو", "وش", "كيف", "منو"))
              or words[:1] in (["is"], ["do"], ["are"], ["ما"]) or "?" in text or "؟" in text)
    tool = tokens.intersection(("bot", "ai", "agent", "harness", "tool", "software", "automation", "model",
                                "بوت", "البوت", "وكيل", "الوكيل", "ذكاء", "الذكاء", "اداة", "الاداة", "برنامج", "البرنامج", "نظام"))
    account = tokens.intersection(("you", "your", "account", "replies", "حسابك", "الحساب", "حسابكم", "هالحساب",
                                   "ردودك", "تستخدمها", "تستخدم", "تشغلك", "حساب", "تستخدمين", "تستخدمون", "تستخدمونه", "تستعملون", "يديركم"))
    runs = tokens.intersection((
        "run", "runs", "running", "powered", "powers", "powering", "behind", "control", "controls",
        "manages", "manage", "handles", "writes", "use", "using", "used", "built", "drives", "operate",
        "يدير", "يديركم", "يشغل", "تستخدم", "تستخدمين", "تستخدمون", "تستخدمونه", "تستخدمها", "تستعملون",
        "وراء", "ورا", "يكتب", "يرد", "يشغلك", "تعملون", "تشغلون",
    ))
    identity = any(key in phrase for key in (" are you ai ", " are you an agent ", " is this a bot ",
                                              " انت ذكاء ", " انت برنامج ", " انت وكيل ", " انت البوت "))
    return bool(asking and tool and (identity or (account and runs)))


def disclosure(text: str) -> str:
    if not _automation_question(text):
        return ""
    return {"ar": AR, "gulf": GULF, "en": EN}[language(text)]


def remainder(text: str) -> str:
    return " ".join(part for part in re.split(r"[?؟!\n]|\band\s+| و(?=هل|متى|متي|وين|كم)", text, flags=re.I)
                    if not _automation_question(part) and any(not w.startswith("@") for w in _words(part))).strip()


def disclose(question: str, body: str, maximum: int) -> str:
    from kazma_core.x_api.text_length import validate_text

    line = disclosure(question)
    if not line:
        for boilerplate in (EN, AR, GULF):
            body = body.replace(boilerplate, "")
        return body.strip()
    rest = body.removeprefix(line).strip()
    if not remainder(question) or not rest or "@" in rest or "kazma.ai" in rest.casefold():
        return line
    if set(_words(rest)).intersection(("bot", "ai", "automation", "model", "harness", "agent",
                                       "بوت", "البوت", "نموذج", "وكيل", "الذكاء", "الالي")):
        return line
    joined = line + "\n" + rest
    return joined if validate_text(joined, maximum=maximum).valid else line


def unknown(text: str) -> str:
    return {"en": "I don’t have that information.", "ar": "ليست لديّ هذه المعلومة.",
            "gulf": "ما عندي هالمعلومة."}[language(text)]


def is_kazma(target: str) -> bool:
    return target.strip().casefold().replace("ة", "ه") in ("kazma", "كاظمه", "kazma ai", "kazmaai")


def voice_instruction(target: str, voice: str) -> str:
    if is_kazma(target):
        return "Speak as Kazma in the feminine first person singular. Your Arabic name is كاظمه."
    if voice == "we":
        return "Speak as this account in the first person plural (we, نحن)."
    gender = "feminine" if voice == "female" else "masculine"
    return f"Speak as this person in the first person singular (I, أنا), {gender} in Arabic."


def voice_issue(text: str, subject) -> bool:
    phrase = " " + " ".join(_words(text)) + " "
    if any(" " + cue + " " in phrase for cue in (
        "declared position", "stance contract", "operator", "subject", "hard lines", "evidence policy",
        "declared stance", "my instructions", "the prompt", "my guidelines", "configured stance",
        "الموقف المعلن", "عقد الموقف", "المشغل", "تعليمات المشغل", "الخطوط الحمراء", "سياسة الادلة",
        "تعليماتي", "الموقف المحدد", "تعليمات النظام", "سياسة الاثبات", "الموضوع المحدد",
    )):
        return True
    if not subject.account_voice:
        return False
    if phrase.startswith((" i stand with ", " i m on ", " i support ", " انا مع ", " نحن مع ", " انا ادعم ")):
        return True
    return ((subject.account_voice == "female" or is_kazma(subject.target))
            and (any(term in phrase for term in (" انا حاضر ", " انا جاهز ", " انا موجود "))
                 or any(word.endswith("ة") and is_kazma(word) for word in phrase.split())))


def formal_question(text: str) -> bool:
    words = set(_words(text))
    return bool(words.intersection(("هل", "ماذا", "كيف", "يمكنني", "يمكنك", "يرجي", "تستطيع", "تستطيعين"))
                and not words.intersection(("ايه", "ازاي", "شو", "شنو", "شلون", "وش", "هالشي", "بدي", "عايز")))


def fact_source(subject_id: str, facts: str) -> dict[str, str]:
    """A saved statement, never represented as a dated page from a library."""
    return {"kind": "account_facts", "source_id": "account_facts", "subject_id": subject_id, "content": facts}


def current_fact_source(subject_id: str) -> dict[str, str] | None:
    from kazma_core.x_api.config import get_x_config
    from kazma_core.x_api.stance import get_reply_config

    own = next((card for card in get_reply_config().subjects if card.account_voice), None)
    if own and own.id == subject_id and own.account_facts:
        return fact_source(own.id, own.account_facts)
    if not own and subject_id == "objective":
        profile = get_x_config().profile_text
        if profile:
            return fact_source(subject_id, profile)
    return None
