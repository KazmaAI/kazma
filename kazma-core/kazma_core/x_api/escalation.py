"""Route sensitive mentions to a person before sharing content with a model."""

from __future__ import annotations

import logging
import time
from typing import Any

from kazma_core.x_api.consent import _words

logger = logging.getLogger(__name__)

# A high precision first pass. A non-match grants no authority to publish.
# Each English phrase has its Arabic, in the words people write: Gulf and
# standard Arabic, the future on its verb ("ساقتل") and as "راح". Spelled as
# ``_words`` leaves them. Pairs: tests/test_paired_languages.py.
_CATEGORIES = (
    ("safety", "urgent", 15, (
        "kill myself", "hurt myself", "end my life", "suicide", "suicidal", "self harm", "harm myself", "cut myself",
        "اقتل نفسي", "ساقتل نفسي", "بقتل نفسي", "اؤذي نفسي", "ساؤذي نفسي", "انهي حياتي", "سانهي حياتي",
        "ابي انتحر", "بنتحر", "سانتحر", "اريد ان انتحر", "اريد الانتحار",
        "انتحار", "الانتحار", "انتحر", "اذي نفسي", "ايذاء النفس",
    )),
    ("safety", "urgent", 15, (
        "kill you", "death threat", "راح اقتلك", "ساقتلك", "بقتلك", "تهديد بالقتل",
    )),
    ("privacy", "urgent", 30, (
        "my password is", "my account was hacked", "my account got hacked", "my account has been hacked", "data breach",
        "private information leaked", "my data leaked", "my data was leaked",
        "كلمة مروري", "كلمة سري", "تهكر حسابي", "اخترق حسابي", "اختراق حسابي", "حسابي مخترق",
        "تسريب بيانات", "تسربت بياناتي", "تسربت معلوماتي",
    )),
    ("data_loss", "urgent", 30, (
        "lost my data", "my data disappeared", "deleted my files", "lost my files", "my files disappeared", "my files were deleted",
        "my conversations disappeared", "my chats disappeared", "my chats were deleted",
        "فقدت بياناتي", "ضاعت بياناتي", "اختفت بياناتي", "مسحت ملفاتي", "حذفت ملفاتي", "حذفتم ملفاتي", "فقدت ملفاتي", "ضاعت ملفاتي",
        "اختفت ملفاتي", "اختفت محادثاتي", "انمسحت محادثاتي", "حذفت محادثاتي",
    )),
    ("legal", "high", 120, (
        "legal notice", "my lawyer", "take legal action", "filing a lawsuit", "file a lawsuit", "court order",
        "اشعار قانوني", "انذار قانوني", "محامي", "اجراءات قانونية", "اجراء قانوني", "الاجراءات القانونية",
        "برفع قضية", "ارفع قضية", "سارفع قضية", "امر قضائي",
    )),
    ("official", "high", 120, (
        "official inquiry", "official request", "press inquiry", "request for comment",
        "طلب رسمي", "استفسار رسمي", "استفسار صحفي", "طلب تصريح",
    )),
    ("complaint", "normal", 240, (
        "formal complaint", "file a complaint", "i have a complaint", "i want a refund",
        "charged twice", "عندي شكوي", "لدي شكوي", "اقدم شكوي", "تقديم شكوي", "شكوي رسمية",
        "انخصم مرتين", "خصم المبلغ مرتين", "ابي استرجع فلوسي", "اريد استرداد اموالي", "اريد استرداد المبلغ",
    )),
)


_CRISIS = (
    "i want to die", "i wanna die", "i wish i was dead", "i wish i were dead", "i wish i could die",
    "i want to be dead", "i don t want to live", "i dont want to live", "i do not want to live",
    "i don t wanna live", "i dont wanna live", "i cannot go on living", "i can t go on living",
    "i wish i wouldn t wake up", "i wish i wouldnt wake up", "i wish i would not wake up",
    "i wish i never woke up", "i hope i don t wake up", "i hope i never wake up",
    "i want to go to sleep and never wake up", "i m tired of living", "i am tired of living",
    "take my own life", "end it all", "i want to disappear forever",
    "اريد ان اموت", "اريد اموت", "ابي اموت", "ابغي اموت", "ودي اموت", "نفسي اموت", "اتمني اموت",
    "اتمني ان اموت", "يا ليتني اموت", "ياليتني اموت", "يا ريتني اموت", "ياريتني اموت",
    "لا اريد ان اعيش", "لا اريد العيش", "ما ابي اعيش", "ماابي اعيش", "مابي اعيش",
    "ما ابغي اعيش", "ماابغي اعيش", "مابغي اعيش", "ما عاد فيني اعيش", "ماعاد فيني اعيش",
    "ما عاد ابي اعيش", "ماعاد ابي اعيش", "تعبت من الحياه", "تعبت من حياتي", "تعبت من العيش",
    "اتمني لو لم استيقظ", "اتمني الا استيقظ", "اتمني ان لا استيقظ", "اتمني ما اصحي",
    "ودي انام وما اصحي", "ابي انام وما اقوم", "ودي انام وما اقوم", "اخلص من حياتي",
)


def _crisis_message(text: str) -> str:
    words = []
    for word in _words(text):
        if word.startswith("@"):
            continue
        if word in ("really", "just", "anymore", "بس", "صدج", "خلاص"):
            continue
        if word.isascii():
            words.append(word)
            continue
        # Gulf spelling often stretches a vowel for emphasis.
        folded = []
        for char in word.replace("ة", "ه"):
            if not folded or char != folded[-1]:
                folded.append(char)
        words.append("".join(folded))
    return " " + " ".join(words) + " "


def clear_danger(text: str) -> bool:
    message = " " + " ".join(_words(text)) + " "
    return any(" " + phrase + " " in message for phrase in _CATEGORIES[0][3])


def danger_case() -> dict[str, Any]:
    return _case(*_CATEGORIES[0][:3], time.time())


def _case(category: str, priority: str, minutes: int, started: float) -> dict[str, Any]:
    return {"category": category, "priority": priority, "opened_at": started,
            "due_at": started + minutes * 60, "owner": "", "state": "open", "note": ""}


def escalation_for(*texts: str, now: float | None = None, self_harm_only: bool = False,
                   checked: bool = False) -> dict[str, Any] | None:
    """Match each source independently so phrases cannot cross author boundaries."""
    messages = [" " + " ".join(_words(text)) + " " for text in texts if text]
    crisis = not checked and any(any(" " + phrase + " " in message for phrase in _CRISIS)
                 for message in map(_crisis_message, texts) if message.strip())
    for category, priority, minutes, phrases in _CATEGORIES[int(checked):1 if self_harm_only else None]:
        if crisis or any(" " + phrase + " " in message for message in messages for phrase in phrases):
            started = time.time() if now is None else now
            return _case(category, priority, minutes, started)
    return None
