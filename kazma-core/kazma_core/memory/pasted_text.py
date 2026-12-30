"""What in a message is clearly not the user telling: text they pasted, and
text another person wrote (the memory plan's W4, its third review,
2026-11-25).

``own_words`` answers another question. It decides TRUST -- may a fact be
filed as the user's own statement -- and takes out whatever it is unsure of: a
reported sentence, an "if", a message over 2,000 characters, a line behind any
label. An event is never filed as the user's statement, only as Kazma's
reading, and dropping one loses something the person said: of 45 ordinary
openings with three events each, ``own_words`` as the event gate dropped 12
English events of 135 and 60 Arabic ones ("لو سمحت، بعت سيارتي أمس": the "لو"
of "please" read as "if"; "القصة: ...": no name list tells an Arabic heading
from a person). So the event gate (``event_text``) asks this module instead:
only text whose SHAPE says it is not the user telling.

* a data fence, an attachment's line, a code fence, ``>`` lines;
* a forwarded message or a mail with its header ("From:" with an address or
  "Subject:"; "From: Kuwait / To: Dubai" is a journey), to its sign-off, to an
  aside ("By the way, ...", "بالمناسبة ..."), to the paragraph that asks Kazma
  about it ("I already sold it. Help me reply."), or to the end;
* a chat export's lines, a copied chat's header and the message under it, the
  lines of a transcript -- a line is a speaker's when the label is one no
  heading is (a time, a phone number, a handle), or the message shows a
  conversation: a "Me:" line after another's, a label that comes back after
  another one, a line whose first word answers ("congrats", "مبروك"), a
  question to Kazma about that person ("What should I tell Omar?"). A label
  alone ("The story:", "Doctor:", "جدة:"), one that is named again, a "no" or
  a "?" say nothing;
* what another person is quoted as saying, after a colon ("My sister said:
  ...") or as a whole sentence in quotation marks, never what the user quotes
  themself saying ("I emailed my landlord: "I paid the rent"", "My caption:
  ...", "كلامي بالضبط: ...");
* the text an instruction works on ("Translate to French: ...", "صحح النص:
  ..."), to its line's end or, for multiple lines, the next blank line -- unless the head says
  it is the user's own ("Improve my sentence:", "لخص اللي سويته:").

In doubt it is the user's (the re-check of f68b21ae5, 2026-11-25): a paste
let in is filed as Kazma's reading, a line of theirs dropped is lost.

What is merely reported ("My manager told me I got the promotion"), supposed
("If I remember right, ..."), asked, or long is the user telling. A list of
shapes, read line by line; no model. At most ``_READ_MAX`` characters, so a
message costs its length once.
"""

from __future__ import annotations

import re
from functools import lru_cache

from kazma_core.memory import own_words as _own

__all__ = ["told_and_pasted"]

#: The most of a message that is read: four times what the deep pass shows a
#: model (``limits.DEEP_PASS_QUESTION``), where every event comes from.
_READ_MAX = 6000


# ── Words ────────────────────────────────────────────────────────────────

#: Verbs that only ever work on a text, whatever follows them.
_TRANSFORM_EN = ("translate", "proofread", "rephrase", "paraphrase", "reword", "rewrite")
_TRANSFORM_AR = frozenset({"ترجم", "ترجمي", "ترجملي", "ترجمه", "ترجمها", "ترجمو", "دقق", "دققي"})
#: A world to imagine is the user's way of telling ("Imagine! I sold my car",
#: "تخيل، بعت سيارتي"); a part to play is an instruction.
_SUPPOSING_EN = ("imagine", "suppose", "let's say", "lets say")
_SUPPOSING_AR = frozenset({"تخيل", "تخيلي", "افترض", "افترضي"})
_ROLES_PLAYED_EN = ("pretend", "act as", "act like", "play the role", "play as", "impersonate", "roleplay", "role-play",
                    "role play", "say as if", "speak as", "talk like")
_ROLES_PLAYED_AR = frozenset({"تقمص", "تقمصي"})
#: Nouns of a text: what is handed over ("Here is the email:") or asked about.
_TEXT_NOUNS_EN = (_own._TEXT_OBJECTS_EN | _own._PASTED_THINGS_EN | _own._SOURCE_NOUNS_EN | _own._TEXT_WORK_EN) - {
    "this", "these", "that", "it", "following", "below", "story", "note", "news", "fix", "google", "tone", "draft",
    "bio", "group", "book"}
_TEXT_NOUNS_AR = _own._TEXT_OBJECTS_AR - {"هذا", "هذي", "هذه", "هاذا", "التالي", "التاليه", "الكلام"}
#: What a question about a text asks of it ("What does this mean:").
_OF_A_TEXT = frozenset({"correct", "grammatical", "mean", "means", "spam", "scam", "phishing",
                        "معني", "معناه", "معناها", "صحيح", "صحيحه"})
#: Weak verbs of editing: "Check this: I sold my car!" asks nothing of a text.
_LOOKS_EN = ("check", "review")
#: What an instruction works on when the text is the user's own telling.
_OWN_TELLING_EN = frozenset({"story", "stories", "experience", "experiences", "journey", "life", "day", "week", "month",
                             "year", "trip", "biography", "achievements", "accomplishments", "diary", "journal"})
_OWN_TELLING_AR = frozenset({"قصتي", "قصتنا", "تجربتي", "تجاربي", "رحلتي", "حياتي", "يومي", "اسبوعي", "شهري", "سفرتي",
                             "انجازاتي", "يومياتي", "مذكراتي"})
#: "My CV", "my email": a text named, not shown ("Can you review my CV?").
_MY_TEXT_AR = frozenset({"رسالتي", "رسايلي", "ايميلي", "ايميلاتي", "سيرتي", "مقالي", "نصي", "تغريدتي", "منشوري"})
_COMPOSE_AR = frozenset({"اكتب", "اكتبي", "صغ", "صوغ", "جهز", "سو", "سوي", "انشر", "الف"})
_REPLY_AR = frozenset({"رد", "ردي", "ارد", "ترد", "تردين", "جاوب", "جاوبي", "تجاوب", "اجاوب"})
_POINTS_AR = frozenset({"هذا", "هذي", "هذه", "هاذا", "هاذي", "التالي", "التاليه"})
#: Written alike for "I" and for "she": "كتبت لأخوي: بعت سيارتي".
_I_OR_SHE_AR = frozenset({"كتبت", "سالت"})
_TO_ME_AR = frozenset({"لي", "لنا", "الي", "علي"})
#: The user's own saying before a quotation ("I emailed my landlord this: "..."").
_I_SAID_EN = re.compile(
    r"\b(?:i|we)(?:'ve|'d|'ll| will| have| had| just| also| then| already| even)* "
    r"(?:say|tell|write|text|reply|send|said|told|wrote|emailed|e-mailed|texted|messaged|sent|replied|answered|"
    r"posted|tweeted|noted|mentioned|announced|shouted|typed|wrote down|put|captioned)\b")
_I_SAID_AR = frozenset({"قلت", "قلنا", "كتبت", "كتبنا", "ارسلت", "رسلت", "طرشت", "دزيت", "رديت", "نشرت", "غردت",
                        "سجلت", "ذكرت", "خبرت", "بلغت", "اخبرت", "اجبت", "جاوبت", "حطيت", "نزلت", "علقت"})
#: Headings an Arabic line starts with: with or without the article, "ب" or a
#: pronoun ("القصة", "بصراحة", "وضعي"). And days, in both languages, which
#: head a diary's lines.
_HEADINGS_AR_RAW = (
    "قصة", "سالفة", "خلفية", "سياق", "مشكلة", "حل", "صراحة", "اختصار", "خلاصة", "أول", "أولا", "ثاني", "ثانيا",
    "ثالثا", "أخيرا", "أخبار", "خبر", "تحديث", "ملاحظة", "وضع", "حالة", "حقيقة", "يوم", "يومية", "صبح", "ظهر", "عصر",
    "مغرب", "عشاء", "غداء", "غدا", "فطور", "ليل", "ليلة", "مساء", "صباح", "شغل", "دوام", "بيت", "أهل", "عائلة",
    "دراسة", "صحة", "رياضة", "سفر", "مشتريات", "موعد", "اجتماع", "حلو", "سيء", "زين", "شين", "مهم", "سؤال", "جواب",
    "نتيجة", "سبب", "هدف", "خطة", "فكرة", "تذكير", "معلومة", "فائدة", "ميزة", "عيب", "بداية", "نهاية", "مختصر",
    "مفيد", "تفاصيل", "موضوع", "طلب", "مني", "عني", "إضافة", "توضيح", "تنبيه", "خطوة", "مرحلة", "أسبوع", "شهر", "سنة",
    "أمس", "بكرة", "اليوم", "الحين", "قبل", "بعد", "الآن", "واقع", "مفاجأة", "تخيل", "بشارة", "نقطة", "ملخص",
    "نوع", "ماركة", "لون", "مقاس", "حجم", "تاريخ", "وقت", "سعر", "تكلفة", "مجموع", "كمية", "مكان", "محل", "فئة", "مبلغ",
    "مدة", "مسافة", "سيارة", "عيال", "أولاد", "مدرسة", "نادي", "أكل", "نوم", "مزاج", "جو", "وظيفة", "تلفون", "حديقة",
    "قطوة", "قطة", "كلب", "حفلة", "عرس", "رحلة", "سفرة", "ويكند", "عطلة", "ربع")
_HEADINGS_EN = frozenset({
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "morning", "afternoon", "evening",
    "night", "noon", "midnight", "january", "february", "march", "april", "may", "june", "july", "august",
    "september", "october", "november", "december", "truth", "situation", "latest", "confession", "gossip", "good",
    "bad", "best", "worst", "highlight", "highlights", "lowlight", "family", "health", "money", "travel", "fitness",
    "shopping", "bought", "sold", "visited", "met", "done", "before", "after", "then", "earlier", "later", "wins",
    "type", "brand", "color", "colour", "size", "date", "time", "item", "cost", "price", "total", "condition",
    "quantity", "qty", "model", "place", "store", "shop", "notes", "category", "amount", "duration", "distance",
    "car", "house", "home", "work", "kids", "school", "gym", "food", "sleep", "mood", "weather", "job", "study", "sport",
    "phone", "garden", "pet", "pets", "cat", "dog", "party", "wedding", "trip", "plan", "weekend", "q1", "q2", "q3", "q4",
    "win", "loss", "losses", "reality", "surprise", "announcement", "diary", "journal", "log", "everything"})
#: Someone of the user's: only with "my" written onto it ("أختي", "مديري"), as
#: English asks "my" of its roles. Never a stem: "جدة" and "أبها" are cities,
#: "المدرسة" a heading, "الربيع" a season.
_MY_PEOPLE_AR_RAW = (
    "أختي", "أخوي", "أخي", "أمي", "أبوي", "أبي", "والدي", "والدتي", "زوجي", "زوجتي", "بنتي", "ابنتي", "ولدي", "ابني",
    "عمي", "خالي", "عمتي", "خالتي", "جدي", "جدتي", "صديقي", "صديقتي", "صاحبي", "صاحبتي", "ربعي", "مديري", "مديرتي",
    "زميلي", "زميلتي", "دكتوري", "دكتورتي", "طبيبي", "طبيبتي", "عميلي", "زبوني", "جاري", "جارتي", "محاميي", "مدرسي",
    "أستاذي", "أخواتي", "إخواني", "أهلي", "أصدقائي", "طالبي", "مستأجري", "موظفي", "خطيبتي", "خطيبي")
_SUFFIXES_AR = ("ي", "ه", "ها", "هم", "نا", "ك", "تي", "ته", "تها", "تهم", "تنا", "تك")
_ME = frozenset({"me", "myself", "انا"})
#: A labelled line whose first word answers another: a conversation.
_ANSWERS = re.compile(
    r"[ \t]{0,4}(?:congrats|congratulations|thanks(?! (?:to|god))|thank you|thx|lol|haha|"
    r"مبروك|مبارك(?! (?:عليكم|عيدكم))|شكرا(?! (?:لله|ل\w))|مشكور|مشكوره|تسلم|تسلمين|الله يبارك|ههه\w{0,9})(?!\w)",
    re.IGNORECASE)
#: The user asking Kazma what to say or do about what they show.
_ASKS_KAZMA = re.compile(
    r"\bhelp me (?:to )?(?:reply|answer|respond|write|say)\b"
    r"|\b(?:what|how|what else) (?:should|do|can|could|would|shall|must) (?:i|we) (?:\w{2,10} ){0,2}"
    r"(?:answer|reply|respond|say|tell|write|do)\b"
    r"|\b(?:should|can|shall) i (?:reply|answer|tell|mention)\b"
    r"|\b(?:draft|write|suggest) (?:me )?(?:a reply|an answer)\b|\breply for me\b"
    r"|(?<!\w)(?:ساعدني|ساعديني)(?: في)? (?:ال)?(?:ارد|رد|اجاوب|اكتب|اجيب)"
    r"|(?<!\w)(?:شنو|وش|ايش|شو|ماذا|بماذا|شلون|كيف|هل|بم) (?:ممكن |اقدر |لازم |يجب ان |علي ان )?"
    r"(?:ارد|اقول|اجاوب|اجيب|اكتب|اسوي|افعل|اخبر)\w{0,3}(?!\w)"
    r"|(?<!\w)(?:اكتب|جهز|صغ) (?:لي )?(?:رد|ردا|جواب|جوابا)(?!\w)")

_SIGN_OFF = re.compile(
    r"[ \t]*(?:(?:best|kind|warm|many)(?: (?:regards|wishes|thanks))?|regards|cheers|sincerely|yours(?: \w+)?|"
    r"yours sincerely|yours truly|thanks(?: again)?|thank you|love|respectfully|"
    r"(?:مع |اطيب |خالص |مع خالص |مع اطيب |وتقبلوا )?(?:تحياتي|التحيات|التحيه|تحيه|تحياتنا)|شكرا(?: لك| لكم)?|"
    # The mark and its spaces read once ("[ \t]*[,،.!]?[ \t]*" read a run of
    # spaces twice: quadratic, step 4's review).
    r"اخوك|اخوكم|المخلص|مع الشكر|ودمتم)(?:[ \t]\w+)?[ \t]*(?:[,،.!][ \t]*)?")
_LETTER_OPENS = re.compile(
    r"[ \t]*(?:hi|hello|hey|dear|good (?:morning|afternoon|evening)|هلا|اهلا|مرحبا|عزيزي|عزيزتي|السلام عليكم|"
    r"حضره|الاخ|الاخت|الساده|سعاده)\b[^\n.!?؟]{0,60}[,،:!]?[ \t]*", re.IGNORECASE)
_MAIL_HEADER = re.compile(r"(?:from|subject|to|date|sent|cc|bcc|reply-to|من|الي|الموضوع|التاريخ|نسخه)[ \t]*:",
                          re.IGNORECASE)
#: Asides that end a pasted text, beside ``own_words``'s.
_MORE_ASIDES_EN = ("anyway", "anyways", "besides that", "separately")
_MORE_ASIDES_AR = ("المهم", "عالعموم", "على العموم", "علي العموم", "بعيدا عن")
_FORWARD_WORDS_MAX = 6


@lru_cache(maxsize=4)
def _folded_set(words: tuple[str, ...]) -> frozenset[str]:
    return frozenset(_own._fold(w) for w in words)


def _arabic_stems(word: str) -> set[str]:
    """*word* (folded) without "و", "ب", the article or a pronoun."""
    out = {word}
    for w in tuple(out):
        if len(w) > 3 and w[0] in "وبف":
            out.add(w[1:])
    for w in tuple(out):
        if w.startswith("ال") and len(w) > 3:
            out.add(w[2:])
    for w in tuple(out):
        for suffix in _SUFFIXES_AR:
            if w.endswith(suffix) and len(w) - len(suffix) >= 2:
                out.add(w[: -len(suffix)])
                if suffix.startswith("ت"):
                    out.add(w[: -len(suffix)] + "ه")  # "قصتي": "قصه"
    return out


def _is_heading(label: str) -> bool:
    for word in _own._WORD_RE.findall(_own._fold(label)):
        if word.lower() in _HEADINGS_EN:
            return True
        if not word.isascii() and (_arabic_stems(word) & _folded_set(_HEADINGS_AR_RAW) or _is_weekday_ar(word)):
            return True
    return False


def _is_weekday_ar(word: str) -> bool:
    from kazma_core.memory.time_words import is_weekday

    return is_weekday(word)


def _somebody(label: str) -> bool:
    """Whether *label* may name who spoke: ``own_words``'s names, never a
    heading of either language."""
    return not _is_heading(label) and _own._names_a_speaker(label)


def _my_person(words: list[str]) -> bool:
    """"My sister", "أختي": someone of the user's."""
    if any(not w.isascii() for w in words):
        people = _folded_set(_MY_PEOPLE_AR_RAW)
        return any(w in people or (len(w) > 4 and w[0] in "لوبك" and w[1:] in people) for w in words)
    return any(w in ("my", "our") and any(x in _own._ROLES_EN or x.endswith("'s") for x in words[at + 1:at + 4])
               for at, w in enumerate(words))


def _certain_speaker(label: str) -> bool:
    """A label only a speaker has: a phone number, an ``@handle``, a numbered
    role. A name or a role ("Omar", "my sister", "الدكتور") is a heading as
    often, so it needs a conversation (:func:`_speaker_lines`)."""
    label = label.strip()
    if label.startswith("@") and _own._handle(label):
        return True
    if _own._PHONE_RE.fullmatch(label) and sum(ch.isdigit() for ch in label) >= 7:
        return True
    return bool(_own._numbered_role(label))


# ── Whose words a head hands over ────────────────────────────────────────

#: What came to the user: "the email I got" is another's.
_CAME_EN = ("got get receive received copied copy found find saw see read pasted paste have had need want am was were "
            "don't didn't can't cannot can could should would will must may might understand").split()
_I_VERB_EN = re.compile(r"\b(?:i|we)(?:'ve|'d)? (?:(?:have|had|just|already|also) ){0,2}([a-z']{2,14})")
_YOU_SAID_EN = re.compile(r"\byou(?:'ve| have| had| just)? (?:asked|ask|said|told|mentioned|wrote|suggested)\b")
_SAID_YES_NO = re.compile(r"\b(?:said|says|answered|replied) (?:no|yes|ok|okay)\b"
                          r"|(?<!\w)[وف]?(?:قال|قالت|قالوا|يقول|تقول) (?:لا|اي|ايه|نعم|اوكي|تمام)(?!\w)")
_OF_YOU_AR = frozenset({"انك", "بانك", "انت", "سوالك", "سؤالك", "كلامك", "رسالتك", "سالتني", "طلبت"})
_WHAT_I_DID_AR = re.compile(r"(?<!\w)(?:اللي|الذي|التي|ما|عما|باللي|بما) (?!\w?ا)(\w{2,8})(?:ت|نا)(?:ه|ها)?(?!\w)")
_CAME_AR = frozenset({"وصل", "جا", "لقي", "شف", "قري", "قرا", "نسخ", "استلم"})
_NOT_MINE_AR = frozenset({"الذي", "اللي", "هذي", "هاذي", "التالي", "حالي", "عالي", "عربي", "انجليزي", "فرنسي", "الماني",
                          "رسمي", "ثاني", "سمحتي", "تكفي", "نادي", "لي", "الي", "علي", "في", "حقي", "بعدي", "شوي",
                          "تستطيعي", "ممكني", "اضافي", "اصلي", "نهائي", "نهايي", "قانوني", "تسويقي"})
_MINE_AR = frozenset({"مالي", "مالتي", "تبعي", "حقتي"})


def _the_users_own(head: str) -> bool:
    """Whether *head* says the words it hands over are the user's own: "My
    caption:", "Improve my sentence:", "Summarize what I did:", "كلامي
    بالضبط:", "لخص اللي سويته:". Never somebody's of theirs ("My boss
    wrote:", "رسالة أختي:"), nor what came to them ("the email I got")."""
    lowered = head.lower().replace("’", "'")
    words = re.findall(r"[a-z']+", lowered)
    folded = [_own._fold(w) for w in _own._WORD_RE.findall(head)]
    if _my_person(words) or _my_person(folded):
        return False
    if any(w in ("my", "our") for w in words):
        return True
    if any(m[1] not in _CAME_EN for m in _I_VERB_EN.finditer(lowered)):
        return True
    if any(w in _MINE_AR for w in folded):
        return True
    if any(m[1] not in _CAME_AR for m in _WHAT_I_DID_AR.finditer(_own._fold(head))):
        return True
    # "جملتي", "كلامي": a noun of mine, never "وصلني", a feminine order, or an
    # adjective under its article. Read as written: "معنى" folds to "معني".
    return any(len(w) > 3 and raw.endswith("ي") and not w.endswith("ني") and w not in _NOT_MINE_AR
               and not w.startswith(("ال", "لل", "بال", "وال"))
               and not (at == 0 and any(v[:-1] in _own._AR_VERBS or v in _own._AR_VERBS for v in _own._ar_verb_forms(w)))
               for at, (raw, w) in enumerate(zip(_own._WORD_RE.findall(head), folded, strict=True)))


# ── The parts ────────────────────────────────────────────────────────────


class _Message:
    """A message's body and which of its characters are pasted."""

    def __init__(self, body: str) -> None:
        self.body = body
        self.pasted = bytearray(len(body))
        self.lines: list[tuple[int, int]] = []
        self.headers: dict[int, bool] = {}
        self._signed: list[int] | None = None
        at = 0
        for line in body.split("\n"):
            self.lines.append((at, at + len(line)))
            at += len(line) + 1

    def mark(self, start: int, end: int) -> None:
        end = min(end, len(self.body))
        if end > start:
            self.pasted[start:end] = b"\x01" * (end - start)

    def text(self, number: int) -> str:
        start, end = self.lines[number]
        return self.body[start:end].translate(_own._BIDI_MARKS)

    def mark_lines(self, first: int, last: int) -> None:
        """The lines from *first* to *last*, the last one left out."""
        for number in range(first, min(last, len(self.lines))):
            self.mark(self.lines[number][0], self.lines[number][1] + 1)

    def blank(self, number: int) -> bool:
        return number >= len(self.lines) or not self.text(number).strip()

    def taken(self, number: int) -> bool:
        start, end = self.lines[number]
        return end > start and bool(self.pasted[start])

    def paragraph_end(self, number: int) -> int:
        """The first blank line at or after *number*."""
        while number < len(self.lines) and not self.blank(number):
            number += 1
        return number

    def next_text(self, number: int) -> int:
        while number < len(self.lines) and self.blank(number):
            number += 1
        return number

    def line_of(self, at: int) -> int:
        from bisect import bisect_right

        return bisect_right(self.lines, (at, len(self.body) + 1)) - 1

    def signed_after(self, number: int, *, by_name: bool = False) -> bool:
        """Whether a sign-off stands at or after line *number*; *by_name*, with
        a name under it: a last "Thanks" alone may be the user's to Kazma."""
        if self._signed is None:
            self._signed = [n for n in range(len(self.lines))
                            if _SIGN_OFF.fullmatch(_own._fold(self.text(n)).strip().lower())]
        at = next((n for n in self._signed if n >= number), None)
        return at is not None and (not by_name or self.names(self.next_text(at + 1)))

    def names(self, number: int) -> bool:
        """Whether line *number* may be the name under a sign-off."""
        line = "" if self.blank(number) else self.text(number).rstrip()
        return bool(line) and len(line.split()) <= 3 and not line.endswith((".", "?", "؟"))

    def parted(self) -> tuple[str, str]:
        told = "".join(" " if gone else ch for ch, gone in zip(self.body, self.pasted, strict=True))
        kept = "".join(ch if gone else " " for ch, gone in zip(self.body, self.pasted, strict=True))
        return told, kept


#: "Also I sold my car", "وبعد بعت سيارتي", after a text handed over.
_ALSO_I = re.compile(r"[ \t]{0,4}(?:also|and|plus|then)[ ,]{1,3}(?:i|i'm|i've|we|my)\b"
                     r"|[ \t]{0,4}(?:وبعد|وكمان|وايضا|وكذلك|وانا|وبعدين)[ ،](?!ال)", re.IGNORECASE)


def _asks_kazma(text: str) -> bool:
    return bool(_ASKS_KAZMA.search(_own._fold(text).lower().replace("’", "'")))


#: ... or about who said it: "Should I believe Omar?", "شنو يقصد عمر؟".
_ASKS_ABOUT_THEM = re.compile(
    r"\b(?:should|can|do) i (?:\w{2,10} )?(?:believe|trust|ask)\b|\bwhat (?:does|did) \w{2,20} (?:mean|want)\b"
    r"|(?<!\w)(?:اصدق|اصدقه|اصدقها|اثق)(?!\w)|(?<!\w)(?:شنو|وش|ايش|ماذا) (?:يقصد|يبي|يريد|تقصد|تبي|تريد)(?!\w)")


def _aside(line: str) -> bool:
    return _own._starts_with(line.lstrip(" \t"), (*_own._ASIDES_EN, *_MORE_ASIDES_EN),
                             (*_own._ASIDES_AR, *_MORE_ASIDES_AR))


_POSTSCRIPT = re.compile(r"(?:p\.? ?s\.?|postscript|ملاحظه|ملحوظه|تذييل|هامش)(?!\w)")


def _signature_end(msg: _Message, number: int) -> int:
    """Include a name on its own and postscripts, but no following personal aside."""
    end = number + 1
    while end < len(msg.lines):
        at = msg.next_text(end)
        if at == len(msg.lines):
            break
        line = msg.text(at).strip()
        if not _POSTSCRIPT.match(_own._fold(line)):
            if _aside(line):
                break
            if at > end and not (end == number + 1 and msg.blank(at + 1) and msg.names(at)):
                break
        end = at + 1
    return end


def _letter_end(msg: _Message, first: int) -> int:
    """Where the letter that starts at line *first* ends (a line number): after
    its sign-off and the name under it, before an aside or the paragraph that
    asks Kazma about it ("I already sold it. Help me reply."), or the end."""
    number = first
    written = False  # a line of the letter itself, past its header
    while number < len(msg.lines):
        line = msg.text(number)
        starts = number > first and msg.blank(number - 1) and bool(line.strip())
        if starts and _aside(line) and not msg.signed_after(number + 1, by_name=True):
            return number
        if starts and written and _asks_kazma(msg.text(msg.paragraph_end(number) - 1)):
            return number
        written = written or (number > first and bool(line.strip()) and not _is_header(msg, number))
        if number > first and _SIGN_OFF.fullmatch(_own._fold(line).strip().lower()):
            return _signature_end(msg, number)
        number += 1
    return number


def _code_fences(msg: _Message) -> None:
    fence = ""
    for number in range(len(msg.lines)):
        line = msg.text(number)
        mark = line.lstrip(" \t")[:3]
        if fence:
            msg.mark_lines(number, number + 1)
            if line.rstrip().endswith(fence):
                fence = ""
        elif mark in ("```", "~~~"):
            msg.mark_lines(number, number + 1)
            if mark not in line.strip().lstrip(mark[0]):  # "```npm run build```" is closed already
                fence = mark


_WHAT_AR = frozenset({"ما", "اللي", "الذي", "التي", "شنو", "وش", "ايش", "شو", "ماذا"})


def _wrote_it_themself(head: str) -> bool:
    """Whether *head* hands over what the user said: "what I told Omar", "the
    message I sent", "ما كتبته لعمر" -- never "ما كتبته سهى", which is hers."""
    said = _I_SAID_EN.search(head.lower().replace("’", "'"))
    if said:
        return bool({*_own._words(head[:said.start()])[-1:]} & (_TEXT_NOUNS_EN | {"what", "that", "note"}))
    folded = _own._ar_words(head)
    for at, word in enumerate(folded[1:], 1):
        if folded[at - 1] in _WHAT_AR and _of_mine(word):
            whose = "".join(folded[at + 1:at + 2])
            return whose not in _TO_ME_AR and (whose[:1] == "ل" or not _somebody(whose))
    return False


def _keeps_quote(head: str, *, inline: bool = False) -> bool:
    """A personal reminder, unless the request names someone else's text."""
    from kazma_core.memory.remember_request import asks_to_remember

    if _wrote_it_themself(head):
        return True
    if asks_to_remember(head):
        words = _own._words(head)
        folded = _own._ar_words(head)
        # Read the object of the request, without its polite lead-in. The
        # existing readers recognise up to six English or four Arabic words.
        if (any(_own._names_someones_text_en(words[-n:]) for n in range(1, min(7, len(words))))
                or any(_own._names_someones_text_ar(folded[-n:]) for n in range(1, min(5, len(folded))))
                or _own._remembers_pasted_text_en(words) or _own._remembers_pasted_text_ar(folded)):
            return False
        # "ما كتبته هدى": the object is attached to the reporting verb.
        for at, verb in enumerate(folded[1:-1], 1):
            if (folded[at - 1] in {"ما", "اللي", "الذي"} and verb.endswith("ه")
                    and verb[:-1] in _own.REPORTING_AR and _somebody(folded[at + 1])):
                return False
        if not _own._reports(head):
            return True
    return inline and _says_so_themself(head)


def _quote_lines(msg: _Message) -> None:
    keeps = False
    for number in range(len(msg.lines)):
        line = msg.text(number)
        if _own._QUOTE_LINE_RE.match(line):
            if not keeps:
                msg.mark_lines(number, number + 1)
        elif line.strip():
            keeps = _keeps_quote(line)


def _is_forward(line: str) -> bool:
    bare = line[:120].lstrip(" \t>-*_")
    if not bare or len(bare.split()) > _FORWARD_WORDS_MAX and not bare.lower().startswith("fwd:"):
        return False
    return _own._starts_with(bare, _own._FORWARD_EN[:5], _own._FORWARD_AR)


def _is_header(msg: _Message, number: int) -> bool:
    """Whether line *number* is a mail header's ("Subject: ..."); read once."""
    if number >= len(msg.lines):
        return False
    if number not in msg.headers:
        msg.headers[number] = bool(_MAIL_HEADER.match(_own._fold(msg.text(number)).lstrip(" \t>-*_")))
    return msg.headers[number]


_FROM = re.compile(r"(?:from|من)[ \t]*:", re.IGNORECASE)
_SUBJECT = re.compile(r"(?:subject|الموضوع)[ \t]*:", re.IGNORECASE)


def _mail_header(msg: _Message, number: int) -> bool:
    """Whether a mail's header starts at line *number*: "From:" with an
    address; "From:" and "Subject:"; or a "Subject:" over a letter (its
    greeting or its sign-off). "From: Kuwait / To: Dubai" is a journey,
    "Date: 30 May / To: my diary" the user's own page."""
    if not _is_header(msg, number) or (number and _is_header(msg, number - 1)):
        return False  # read from the run's first line
    end = number
    while _is_header(msg, end):
        end += 1
    heads = [_own._fold(msg.text(n)).lstrip(" \t>-*_") for n in range(number, end)]
    sent = any(_FROM.match(h) for h in heads)
    if sent and any("@" in h for h in heads):
        return True
    if not any(_SUBJECT.match(h) for h in heads):
        return False
    if sent and len(heads) > 1:
        return True
    first = msg.next_text(end)
    return end < len(msg.lines) and msg.blank(end) and (
        bool(_LETTER_OPENS.fullmatch(_own._fold(msg.text(first)) if first < len(msg.lines) else ""))
        or msg.signed_after(first))


def _mails(msg: _Message) -> None:
    for number in range(len(msg.lines)):
        if msg.taken(number):
            continue
        line = msg.text(number)
        if not line.strip():
            continue
        if _is_forward(line) or _mail_header(msg, number) or _own._from_someone(line.lstrip(" \t>-*_")):
            msg.mark_lines(number, _letter_end(msg, number))
        elif _own._is_wrote_line(line):
            after = msg.next_text(number + 1)
            msg.mark_lines(number, number + 1)
            if after < len(msg.lines) and msg.taken(after):
                continue  # what they wrote is the ``>`` lines under it
            dated = any(ch.isdigit() for ch in line) or "@" in line
            msg.mark_lines(number, _letter_end(msg, number) if dated else msg.paragraph_end(after))


def _copy_header(msg: _Message, number: int) -> bool:
    line = msg.text(number)
    if _own._TELEGRAM_HEADER_RE.match(line) or _own._DISCORD_HEADER_RE.match(line):
        return True
    if _own._CLOCK_LINE_RE.match(line):  # Slack's, under the name
        return number > 0 and not msg.blank(number - 1) and _somebody(msg.text(number - 1))
    if _own._SLACK_HEADER_RE.match(line):
        return _somebody(re.split(r"[ \t]{2,}", line.strip())[0])
    header = _own._HEADER_RE.match(line)
    return header is not None and _somebody(header.group("name"))


def _chats(msg: _Message) -> None:
    """Exports, copied chats and transcripts."""
    number = 0
    while number < len(msg.lines):
        line = msg.text(number)
        if not msg.taken(number) and line.strip():
            # Exports have speaker labels too, including "Me:".
            if not _own._EXPORT_LINE_RE.match(line) and _copy_header(msg, number):
                end = msg.paragraph_end(msg.next_text(number + 1))
                msg.mark_lines(number, end)
                number = end
                continue
        number += 1
    _speaker_lines(msg)


_BULLET = re.compile(r"[ \t]{0,8}[*•\-–][ \t]")


def _speaker_line(line: str) -> tuple[str, str, bool] | None:
    """The label, message and whether the format alone proves this is a chat."""
    from kazma_core.memory.name_alphabets import is_a_name

    export = _own._EXPORT_LINE_RE.match(line)
    if export:
        # The export reader has already checked the timestamp and colon.
        label = export[0][:-1].rsplit("]", 1)[-1].lstrip(" \t-–—")
        label = re.split(r"[ \t][-–—][ \t]?", label, maxsplit=1)[-1]
        return label.strip(), line[export.end():], True
    if _BULLET.match(line):
        return None  # a list's field ("* Type: Boots"), never a chat's line
    lead = _own._LABEL_LEAD_RE.match(line.lstrip(" \t"))
    bare = line.lstrip(" \t")[lead.end():] if lead else line
    match = _own._SPEAKER_LINE_RE.match(bare)
    if match:
        label, rest = match.group(2), bare[match.end():]
        certain = _own._copied_label(match) or _certain_speaker(label)
    elif angle := _own._ANGLE_LINE_RE.match(line):
        label, rest, certain = angle.group(1), line[angle.end():], False
    else:
        return None
    # A name can look like a heading with a suffix ("ليلى" folds to "ليلي").
    if certain or _own._fold(label) in _ME or _somebody(label) or is_a_name(label):
        return label, rest, certain
    return None


def _speaker_lines(msg: _Message) -> None:
    spoken: list[tuple[int, str, str, bool]] = []  # line, label, what follows, certain
    own_lines: set[int] = set()
    mine = False
    for number in range(len(msg.lines)):
        line = msg.text(number)
        if msg.taken(number) or not line.strip():
            continue
        speaker = _speaker_line(line)
        if speaker is None:
            continue
        label, rest, certain = speaker
        if _own._fold(label) in _ME:
            mine = mine or bool(spoken)  # "Omar: ... / Me: ...", not "Me: tired / Toyota: ..."
            own_lines.add(number)
        else:
            spoken.append((number, label, rest, certain))
    if not spoken:
        return
    labels = [_own._fold(label).strip().lower() for _n, label, _r, _c in spoken]
    chat = mine or _comes_back(labels) or (
        len(set(labels)) > 1 and any(_ANSWERS.match(_own._fold(rest)) for _n, _l, rest, _c in spoken))
    lines = {number for number, *_rest in spoken}
    asked = set() if chat else _asked_about(msg, lines)
    # Only what stands between two speakers is surely the first one's. What
    # follows the last is the user's ("Omar: great / / I sold my car today").
    speakers = sorted(lines | own_lines)
    following = dict(zip(speakers, speakers[1:], strict=False))
    for (number, label, rest, certain), name in zip(spoken, labels, strict=True):
        if chat or certain or (asked and (asked & set(_own._WORD_RE.findall(name))
                                          or _my_person(_own._WORD_RE.findall(_own._fold(label).lower())))):
            end = following.get(number, number + 1)
            if not chat and _own._CLOCK_RE.match(msg.text(number).lstrip()):
                end = number + 1  # "10:30 Dentist: fine": the user's own log
            if number not in following and not rest.strip():
                end = msg.paragraph_end(number + 1)  # "Omar:" over what he said
            msg.mark_lines(number, end)


def _comes_back(labels: list[str]) -> bool:
    """A, B, A: one label speaks again after another one."""
    seen: set[str] = set()
    for at, label in enumerate(labels):
        if label in seen and labels[at - 1] != label:
            return True
        seen.add(label)
    return False


def _asked_about(msg: _Message, spoken: set[int]) -> set[str]:
    """The words of the lines that ask Kazma what to say ("What should I tell
    Omar?"; "What should I do in London?" asks of no one): who a labelled line
    is by, when nothing else says so."""
    out: set[str] = set()
    for number in range(len(msg.lines)):
        if number in spoken:
            continue
        line = _own._fold(msg.text(number)).lower()
        says = any(not m[0].endswith((" do", "اسوي", "افعل")) for m in _ASKS_KAZMA.finditer(line))
        if says or _ASKS_ABOUT_THEM.search(line):
            words = _own._WORD_RE.findall(line)
            out.update(words, (w[1:] for w in words if len(w) > 3 and w[0] in "لوب"))  # "لعمر"
    return out


# ── Heads: an instruction's text, someone's words ────────────────────────


def _hands_over(words: list[str], folded: list[str]) -> bool:
    return any(w in _TEXT_NOUNS_EN for w in words) or any(w in _TEXT_NOUNS_AR for w in folded)


def _of_their_own(words: list[str], folded: list[str]) -> bool:
    """"Write my story in an engaging way: I started ...", "a story of mine",
    "رتب قصتي: ...": a text to work on that tells the user's own doings."""
    if {"my", "mine", "our"} & set(words) and _OWN_TELLING_EN & set(words):
        return True
    return bool(_OWN_TELLING_AR & set(folded))


def _starts(plain: str, verbs: tuple[str, ...], ends: str = " ") -> bool:
    return any(plain == v or plain.startswith(tuple(v + end for end in ends)) for v in verbs)


def _clear_reported(words: list[str], folded: list[str]) -> bool:
    """Whether a head ``own_words`` reads as someone's reporting ("My sister
    said:") clearly is: not "كتبت لأخوي:" (I wrote), "الكل يقول إني مجنون:"
    (as "Everyone says I'm crazy:"), "You won't believe it:"."""
    said = [w for w in folded if w in _own.REPORTING_AR]
    said_en = {w for w in words if w in _own.REPORTING_EN}
    if said == folded[:1] and said[0] in _I_OR_SHE_AR and not said_en:
        return bool(_TO_ME_AR & set(folded))  # "كتبت لي:" is she; "دانة كتبت:" names who
    if (_own.THAT_I_AR | _own._I_AR | _OF_YOU_AR) & set(folded):
        return False
    of_you = {"you", "you'll", "you'd"} & set(words)
    return not (said_en and not said and of_you and not said_en - _own._MORE_THINKING_EN)


def _speaks_a_part(words: list[str], folded: list[str]) -> bool:
    """A part to play that says something: "a rich man who says ..."."""
    return bool({"say", "says", "saying", "speak", "speaks", "tells", "telling"} & set(words)
                or {"يقول", "تقول", "قل", "قول", "يحكي"} & set(folded))


#: "Write a tweet about this: ...": a subject, not a text.
_ABOUT_EN = re.compile(r"(?:write|draft|compose|make|create|post)\b.{0,60}\b(?:about|on)\b")
_ABOUT_AR = frozenset({"عن", "حول"})


def _clear_instruction(head: str, plain: str, folded: list[str], mark: str, inline: bool) -> bool:
    """Whether a head ``own_words`` reads as an instruction clearly works on
    the text after it."""
    words, bare = _own._words(head), _own._words(plain)
    colon = mark in (":", "：")
    first = _own._ar_verb_forms(folded[0]) if folded else ()
    transform = _starts(plain, _TRANSFORM_EN) or any(v in _TRANSFORM_AR for v in first)
    mine = bool({"my", "our"} & set(words) or _MY_TEXT_AR & set(folded))
    if _of_their_own(words, folded) or (mark and _the_users_own(head)) or _OF_YOU_AR & set(folded) or (
            "your" in words and {"question", "message", "reply", "answer"} & set(words)):
        return False
    if _starts(plain, _ROLES_PLAYED_EN) or any(v in _ROLES_PLAYED_AR for v in first):
        return _speaks_a_part(words, folded)
    if plain.startswith(("summary", "quick summary", "in summary", "short summary")):
        return False  # a heading, as "ملخص:" is
    if _ABOUT_EN.match(plain) or (_ABOUT_AR & set(folded) and folded[:1] and folded[0] in _COMPOSE_AR):
        return False
    if not mark:
        return transform and not mine
    if colon and transform:
        return True
    if plain.startswith(_own._HANDS_OVER_EN) or folded[:1] and folded[0] in _own._HANDS_OVER_AR:
        return _hands_over(words, folded)
    if _starts(" ".join(folded), _own._EXAMPLE_HEADS_AR) or plain.rstrip(" .,").startswith(_own._EXAMPLE_HEADS_EN):
        return False
    if (bare[:1] == ["write"] and "note" in bare) or "ملاحظه" in folded:
        return False  # "Write a note: I paid the rent on 28 May"
    asks = bool(set(bare[:1]) & _own._ASKS_ABOUT_EN or set(folded[:1]) & _own._ASKS_ABOUT_AR)
    if (asks or _starts(plain, _LOOKS_EN)) and not (set(bare) | set(folded)) & (
            _TEXT_NOUNS_EN | _TEXT_NOUNS_AR | _OF_A_TEXT):
        return False
    if colon:
        # "Summary of my day:" is the user's own, "Summarize:" an instruction.
        return not (mine and _own._TEXT_WORK_EN & set(bare) and not _own._head_kind(head, colon=False))
    # "Can you review my CV? I finished my degree yesterday" is the user's.
    return not mine and (transform or not inline)


def _clear_kind(head: str, mark: str, inline: bool) -> str | None:
    """``own_words``'s kind of a head, where it is clear that what follows is
    not the user telling. *mark* ends the head (":", "?", a line break, or ""
    for none) and *inline* says text follows it on its line."""
    colon = mark in (":", "：")
    question = mark in ("?", "؟")
    plain = _own._strip_polite_en(head.lower().replace("’", "'").strip())
    folded = _own._ar_words(head)
    first = _own._ar_verb_forms(folded[0]) if folded else ()
    if _starts(plain, _SUPPOSING_EN, " ,!") or any(v in _SUPPOSING_AR for v in first):
        return None
    if any(v in _REPLY_AR for v in first) and folded[1:2] == ["علي"] and any(
            w in _POINTS_AR or w in _TEXT_NOUNS_AR for w in folded[2:5]) and not _OF_YOU_AR & set(folded):
        return None if inline and not colon else _own._INSTRUCTION  # "رد على هذا:"
    kind = _own._head_kind(head, colon=colon or question, question=question)
    if kind == _own._REPORTED:
        lowered = head.lower().replace("’", "'")
        if _YOU_SAID_EN.search(lowered) or _SAID_YES_NO.search(_own._fold(lowered)):
            return None
        return kind if colon and _clear_reported(_own._words(head), folded) else None
    if kind is None or not _clear_instruction(head, plain, folded, mark, inline):
        return None
    return kind


def _heads(msg: _Message) -> None:
    body = msg.body
    done = 0
    for start in _own._head_starts(body):
        if start < done or start >= len(body) or msg.pasted[start]:
            continue
        window = _own._without_addresses(body[start:start + _own._HEAD_MAX + 1])
        stops = [p for p in map(window.find, (":", "：", "\n", "?", "؟")) if p > 0]
        if not stops:
            done = max(done, _open_instruction(msg, start, window))
            continue
        stop = min(stops)
        head = window[:stop]
        if any(head[i] in _own._SENTENCE_ENDS and head[i + 1] in " \t" for i in range(len(head) - 1)):
            continue  # the sentence after this one starts a head of its own
        after = start + stop + 1
        number = msg.line_of(start + stop)
        inline = bool(body[after:msg.lines[number][1]].strip())
        kind = _clear_kind(head, window[stop], inline)
        if kind is None:
            continue
        end = _text_end(msg, number, after, inline, kind, head)
        msg.mark(after, end)
        done = max(done, end)


def _open_instruction(msg: _Message, start: int, window: str) -> int:
    """"Translate to French I bought a Rolex yesterday.": no colon, the text
    is the sentence (an address: the address alone)."""
    if _clear_kind(window, "", True) is None or not _own._starts_with_text_verb(window):
        return start
    end = _own._sentence_end(msg.body, start)
    if _own._URL_RE.search(msg.body, start, min(end, start + _own._HEAD_MAX + 1)):
        return start
    msg.mark(start, end)
    return end


_TWO_LINES = frozenset({"سطرين", "سطران", "السطرين", "السطران", "جملتين", "جملتان", "الجملتين", "الجملتان"})
_MANY_LINES = frozenset({"lines", "sentences", "اسطر", "الاسطر", "سطور", "السطور", "جمل", "الجمل"})
_SENTENCES = frozenset({"sentences", "جمل", "الجمل", "جملتين", "جملتان", "الجملتين", "الجملتان"})


def _line_count(head: str) -> int | None:
    """A single line by default. Only an explicit plural extends an inline instruction."""
    words = set(_own._ar_words(head))
    if words & _TWO_LINES or (words & _MANY_LINES and (words & {"two", "both"} or "2" in _own._fold(head).split())):
        return 2
    return None if words & _MANY_LINES else 1


def _text_end(msg: _Message, number: int, after: int, inline: bool, kind: str, head: str) -> int:
    """Where the text a head introduces ends (a place in the body)."""
    body = msg.body
    if inline and kind == _own._REPORTED:
        return _own._sentence_end(body, after)
    if inline:
        end = msg.lines[number][1]
        for place in _own._head_starts(body[after:end])[1:]:
            if _own._is_aside(body, after + place) or _aside(body[after + place:after + place + 40]) \
                    or _ALSO_I.match(_own._fold(body[after + place:after + place + 40]).replace("’", "'")):
                return after + place
        count = _line_count(head)
        if count == 1 or msg.blank(number + 1) or (
                _SENTENCES & set(_own._ar_words(head)) and len(_own._sentences(body[after:end])) > 1):
            return end
        first = number
    else:
        first = msg.next_text(number + 1)
        count = None
    if first >= len(msg.lines) or msg.taken(first):
        return after  # the text is the quote under it, marked already
    if not inline and _aside(msg.text(first)):
        return after
    if not inline and _LETTER_OPENS.fullmatch(_own._fold(msg.text(first))):
        last = _letter_end(msg, first)
    else:
        last = first + count if count else msg.paragraph_end(first)
        for n in range(first + 1, last):
            if _aside(msg.text(n)) or _own._is_aside(body, msg.lines[n][0]):
                last = n
                break
    return msg.lines[last - 1][1]


# ── Quotations ───────────────────────────────────────────────────────────

#: Arabic verbs of "I" and "we" that begin a sentence ("فتحنا فرع", "شريت
#: رولكس"); a few nouns end alike.
_VERB_OF_I_AR = re.compile(r"\w{2,}(?:نا|ت)")
_NOUNS_IN_T = frozenset({"بنت", "بيت", "وقت", "صوت", "موت", "تحت", "زيت", "اخت", "حوت", "توت", "كنت", "ليت", "بنات",
                         "بيوت", "ذكريات", "حكايات", "سنوات", "ايات", "كلمات", "صمت", "الوقت", "البيت", "البنت"})


def _whole_sentence(span: str) -> bool:
    """Whether a quoted *span* is a sentence someone says of themself, never a
    title ("I Will Survive", «بيت من ورق»)."""
    words = _own._WORD_RE.findall(span)
    if len(words) < 2:
        return False
    if words[0].isascii():
        if len(words) < 3:
            return False
        long = [w for w in words[1:] if len(w) > 3]
        titled = bool(long) and sum(w[0].isupper() for w in long) * 2 > len(long)
        return not titled and _own.speaks_in_first_person(span)
    folded = _own._WORD_RE.findall(_own._fold(span))
    first = folded[0] if folded else ""
    if first in {"قد", "لقد"} and len(folded) >= 3:
        first = folded[1]
    return _own.speaks_in_first_person(span) or (
        bool(_VERB_OF_I_AR.fullmatch(first)) and first not in _NOUNS_IN_T and not first.startswith("ال"))


#: What the user calls their own words: "My answer was "...", «جوابي كان»".
_MY_WORDS_EN = re.compile(r"\b(?:my|our)(?: [a-z]{2,12}){1,4}(?: (?:is|was|were|says|said|reads|read)[ :,]{0,3}| ?:)$")


def _says_so_themself(before: str) -> bool:
    lowered = before.lower().replace("’", "'")
    if _I_SAID_EN.search(lowered):
        return True
    if _MY_WORDS_EN.search(lowered.rstrip("\"'“”«( ")):
        return not _my_person(re.findall(r"[a-z']+", lowered))
    folded = _own._WORD_RE.findall(_own._fold(before))
    if any(_of_mine(w) and not set(folded[k + 1:k + 2]) & {"لي", "لنا"} for k, w in enumerate(folded)):
        return True
    last = [w for w in before.split() if not w.isascii()][-4:]
    said = {_own._fold(w).strip(" :،") for w in last}
    return bool(last) and not said & {"قال", "قالت", "قالوا", "كتب", "كتبوا", "ارسل", "طرش"} and _the_users_own(" ".join(last))


def _of_mine(word: str) -> bool:
    """"قلت", "كتبنا", with a pronoun or not ("أجبتهم", "قلتله")."""
    if word[:1] in "وف" and word[1:] in _I_SAID_AR:
        return True
    return word in _I_SAID_AR or any(
        word[:-len(x)] in _I_SAID_AR for x in ("ه", "ها", "هم", "ك", "له", "لها", "لهم") if word.endswith(x))


def _quotations(msg: _Message) -> None:
    body = msg.body
    for match in _own._QUOTED_SPAN_RE.finditer(body):
        if msg.pasted[match.start()] or not _whole_sentence(match.group(0)):
            continue
        before = body[max(0, match.start() - 2 * _own._HEAD_MAX):match.start()]
        cut = max((m.end() for m in re.finditer(r"[.!?؟]\s|\n", before)), default=0)
        before = before[cut:]
        if _keeps_quote(before, inline=True):
            continue
        msg.mark(match.start(), match.end())


#: A sentence that ends by naming who says it, and nothing more: "..., he
#: says.", "..., says the mayor", "..., قالت أختي".
_SAYS_WHO_EN = re.compile(r"(?:he|she|they) (?:says|said|writes|wrote|adds|added)|(?:says|said) (?:the|his|her) [\w-]+")
_SAYS_WHO_AR = re.compile(r"(قال|قالت|يقول|تقول|كتب|كتبت|يكتب|تكتب) (.+)")
_SAYERS_AR = frozenset({"المدير", "المديره", "الدكتور", "الدكتوره", "الطبيب", "العمده", "المحافظ", "الوزير", "الرئيس", "الرييس",
                        "الرجل", "المراه", "الولد", "البنت", "الكاتب", "المتحدث", "الممثل", "اللاعب", "المحامي"})


def _names_who_spoke(tail: str) -> bool:
    """Keep case for names. A lower-case object in 'wrote poetry' is no speaker.
    Arabic marks the subject on the verb. كتبت can mean 'I wrote' too.
    """
    from kazma_core.memory.name_alphabets import is_a_name

    if _SAYS_WHO_EN.fullmatch(tail.lower()):
        return True
    parts = tail.split(maxsplit=1)
    if len(parts) == 2 and parts[0].lower() in {"said", "says", "wrote", "writes"}:
        return (parts[1][0].isupper() and _somebody(parts[1])) or (
            parts[0].lower() in {"said", "says"} and _own._names_a_role(parts[1].split()))
    who = _SAYS_WHO_AR.fullmatch(_own._fold(tail))
    if not who:
        return False
    # Arabic has no capitals: "قال أكيد" and "قالت مبروك" tell what was said.
    # So a name is one Kazma knows, with a family name or without.
    name, kin = who[2].split(), {"بن", "بنت", "ابو", "بو", "ام"}
    return who[2] in _SAYERS_AR or _my_person([who[2]]) or (
        (is_a_name(name[0]) or (name[0] in kin and any(map(is_a_name, name)))) and len(name) <= 4
        and all(is_a_name(w) or w in kin or (w.startswith("ال") and w.endswith("ي")) for w in name[1:]))


def _direct_speech(msg: _Message) -> None:
    at = 0
    for sentence in _own._sentences(msg.body):
        start, at = at, at + len(sentence)
        comma = max(sentence.rfind(","), sentence.rfind("،"))
        if comma <= 0 or msg.pasted[start]:
            continue
        tail = sentence[comma + 1:].strip().rstrip(".!؟?")
        if _names_who_spoke(tail):
            msg.mark(start, at)


@lru_cache(maxsize=64)
def told_and_pasted(text: str) -> tuple[str, str]:
    """*text* parted: what the user may be telling, and what is clearly pasted
    or another person's. Each keeps its place (the other part is blank)."""
    from kazma_core.safety.prompt_fence import outside_fences

    whole = str(text or "")
    body = outside_fences(whole)
    fenced = whole[: 4 * _READ_MAX] if body != whole else ""
    stub = body.find(_own._WEB_FILE_STUB)
    attached = body[stub:stub + _READ_MAX] if stub >= 0 else ""
    msg = _Message((body[:stub] if stub >= 0 else body)[:_READ_MAX])
    for match in _own._STUB_RE.finditer(msg.body):
        msg.mark(match.start(), match.end())
    _code_fences(msg)
    _quote_lines(msg)
    _mails(msg)
    _chats(msg)
    _heads(msg)
    _quotations(msg)
    _direct_speech(msg)
    told, pasted = msg.parted()
    return told, "\n".join(x for x in (pasted, attached, fenced) if x.strip())
