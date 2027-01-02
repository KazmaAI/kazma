"""Multi-label act detection — high precision, no first-match-wins."""
from __future__ import annotations

import logging
import re
from typing import Any

from kazma_core.agent.intent.types import (
    HIGH_PRECISION,
    NO_MATCH,
    ActKind,
    IntentAct,
)
from kazma_core.documents.arabic import FILE_WORD_CHARS, fold_for_search
from kazma_core.memory.query_terms import closed_word, closed_words_apart

__all__ = ["detect_acts", "has_doing_order", "has_several_asks", "only_reads", "unquoted_request"]

logger = logging.getLogger(__name__)

# ─── Several asks in one message ─────────────────────────────────────────
#
# A message that lists two or more steps, or chains its asks with "then",
# asks for more than any one shortcut does. The 2026-12-06 long task (seven
# numbered steps, the first "deep research") was answered by the research
# shortcut alone: the turn ended in 1.5 s and steps 2-7 never ran. Linear
# patterns only (§66): each is a run of bounded classes, no nesting.

# A list item at a line's start: "1." "2)" "٣-" "- " "* " "• ".
_LIST_ITEM_RE = re.compile(
    r"(?m)^[^\S\n]*(?:[0-9٠-٩۰-۹]{1,2}[.)\-:]|[-*•])[^\S\n]+\S"
)
# An item numbered inside a sentence: "do 1) research X 2) write a PDF".
_INLINE_ITEM_RE = re.compile(r"(?:^|\s)\(?[0-9٠-٩۰-۹]{1,2}\)[^\S\n]+\S")
# Asks chained in order. Arabic as a Gulf speaker says it too: ثم, بعدين,
# بعدها, بعد ذلك / بعد كذا, عقبها / عقب ما / عقب كذا, لما تخلص, وأخيراً
# (then, after that, once you finish, finally). A sentence that opens with
# "Next", "Finally" or "Lastly" starts another ask; a bare "and" does not
# ("the causes and effects" is one subject), nor "after you get a fine" or
# a bare عقب ("after the announcement"): those sit inside one question.
_THEN_RE = re.compile(
    r"\b(?:and\s+then|then|after\s+that|afterwards?|once\s+(?:it\s+is|it's|that's|that\s+is)\s+done"
    r"|once\s+you(?:'ve|\s+have)?\s+(?:finish|finished|are\s+done|done)"
    r"|once\s+you\s+have\s+the\s+(?:report|results?|research)"
    r"|after\s+(?:you|this|it)\s+(?:finish|finishes|are\s+done|is\s+done)"
    r"|when\s+(?:you(?:'re|\s+are)\s+done|you\s+finish|it(?:'s|\s+is)\s+done|done))\b"
    # The mark, then spaces but never a newline: "\n" in both the mark and
    # a \s* made a run of blank lines quadratic (the regex sweep, §66).
    r"|(?:^|[.!?;:\n])[^\S\n]*(?:next|finally|lastly)\b"
    r"|(?<![\w])(?:و?ثم|و?بعدين|و?بعدها|و?بعد\s+(?:ذلك|ذاك|كذا|هذا)|و?عقب(?:ها|\s+ما|\s+كذا|\s+ذلك)"
    r"|لما\s+تخلص|بعد\s+ما\s+تخلص|و?(?:أ|ا)خير(?:ا|ً)+)(?![\w])",
    re.IGNORECASE,
)
# A request to hand text back as it is: "Return this exact example as data:
# <text>", "Repeat this word for word: <text>", "أعد هذا المثال كما هو: <text>".
# The text after it is the person's data, not their asks: a bulleted plan
# quoted there was read as two asks, and the task runtime's no-plan bounce
# sent the model back to plan it (one more model call, the same answer).
# Both are needed: a verb that hands text back, and a word that says it goes
# back as it is ("reproduce these steps exactly" is work, so not that verb).
_HAND_BACK_RE = re.compile(
    r"\b(?:return|repeat|echo|output|give\s+(?:me\s+)?back|send\s+(?:it\s+)?back|reply\s+with|respond\s+with)\b"
    r"|(?<![\w])(?:أعد|أعِد|اعد|أرجع|ارجع|كرر|كرّر|ردد|ردّد)(?![\w])",
    re.IGNORECASE,
)
_AS_IT_IS_RE = re.compile(
    r"\b(?:as\s+(?:data|is|written|given)|verbatim|word\s+for\s+word|unchanged|exact|exactly)\b"
    r"|(?<![\w])(?:كما\s+(?:هو|هي|ورد|وردت)|حرفي(?:ا|ً)*|بالحرف|كبيانات|بنصه|بنصها"
    r"|مثل\s++ما\s*+(?:هو|هي)|(?:بدون|دون|من\s+غير)\s+تغيير)(?![\w])",
    re.IGNORECASE,
)
# "Show me this example exactly", "Copy this", "رجع لي هالنص": verbs that are
# work with any other object (files, steps, a script), so the text itself has
# to be the object. Read on the folded lead.
_HAND_THIS_BACK_RE = re.compile(
    r"\b(?:show|print|write|copy)\s++(?:me\s++)?"
    r"(?:(?:this|the\s++following)(?:\s++(?:exact\s++)?(?:text|example|message))?(?:\s++back)?|it\s++back)"
    r"(?=\s*+(?:$|[,.;!?(—–-])|\s++(?:as|verbatim|word|unchanged|exact|exactly|please|only|without)\b)"
    r"|(?<!\w)(?:ا?رجع|اطبع|انسخ)\s++(?:(?:لي|لنا)\s++)?"
    r"(?:(?:هذا|هذه|هذي)(?:\s++ال(?:نص|مثال|رساله|كلام))?|التالي"
    r"|(?:هال|ال)(?:نص|مثال|رساله|كلام)(?:\s++(?:نفسه|نفسها|التالي|التاليه))?)"
    r"(?=\s*+(?:$|[,،.؛;!?؟(])|\s++(?:كما|مثل|حرفيا|بالحرف|بنصه|بنصها|بدون|دون|من|فقط)(?!\w))",
    re.IGNORECASE,
)


def _asking_part(text: str) -> str:
    """The part of *text* that asks. For a request to hand text back as it
    is (one of the two hand-back patterns and :data:`_AS_IT_IS_RE` in its first line, up
    to its colon), the request alone: what follows is data. Else all of it."""
    cut = len(text)
    for mark in (":", "\n"):
        at = text.find(mark)
        if 0 <= at < cut:
            cut = at
    lead = text[:cut]
    if cut == len(text):
        return text
    folded = fold_for_search(lead)
    hands_back = _HAND_BACK_RE.search(lead) or _HAND_THIS_BACK_RE.search(folded)
    if hands_back and (_AS_IT_IS_RE.search(lead) or _AS_IT_IS_RE.search(folded)):
        return lead
    return text


_MORE_ORDERS = frozenset(
    "read open summarise summarize translate explain review check edit correct rewrite print email list "
    "close sort filter extract download upload verify report describe outline publish test fix update "
    "inspect tell recommend identify improve revise shorten answer clean search count unzip call book multiply".split()
)
#: As often a thing: "the address and email of Ali", "read and write speed".
_ALSO_A_THING = frozenset("email list test report update answer review print book call count search close run copy draft set use move export".split())
#: Its Arabic twin: «وضع السوق», «تاريخ ودور الكويت», «شاي وسكر», «مطاعم وغيرها».
_AR_ALSO_A_THING = frozenset("ضع دور شغل نظم عدل سكر حمل حدث جدول غير".split())
_TAKES = re.compile(r"(?:it|them|this|that|these|those|the|an?|my|me|us|our|your|his|her|their|all|each|every|any|some|for|to|by|with|in|on)\b")
#: To look and then to say something about it is one ask: "read it and tell me the status", «افتح الملف ولخصه».
#: After such a look only an order that changes, makes or sends something is a second one.
_LOOKS = re.compile(r"(?:read|open|check|look|find|search|inspect|review)\b|(?:اقر|تقرا|[ات]?فتح|شوف|شيك|دور|[ات]?بحث|راجع|طالع|[ات]?فحص|دقق)"
                    r"|و?ا?عط[يو]?ني (?:راي|ملاحظ|ملخص|تقييم|فكره|شرح|تفاصيل)")
_DOES = re.compile(r"(?:send|e?mail|save|write|edit|fix|correct|rewrite|delete|remove|rename|move|copy|upload|download|publish|post"
                   r"|create|make|add|book|buy|order|call|close|clean|unzip|convert|turn|draft|forward|reply|set|install)\b"
                   r"|و?ت?(?:ا?رسل|دز|طرش|ا?بعث|ا?حفظ|عدل|صحح|ا?طبع|ا?مسح|ا?حذف|ا?نسخ|ا?نقل|ا?رفع|نزل|حمل|ا?كتب|سو|ا?عمل|ا?ضي?ف|ا?حجز|ا?شتر|ا?تصل|كلم|حول|قفل|سكر|شغل|ا?نشر|حط|غير"
                   r"|خل|ا?جعل|ا?عط|ركب|شارك|ا?نشي|ا?صنع|جهز|حضر|ا?ضبط|صدر|نفذ|ارشف|رتب|نظم|فعل|وزع|ضع|حدث|ارسم|ثبت|امنح"
                   r"|ذكرني|نبهني|فكرني|رد|جاوب|ا?غلق|ا?قفل|ا?صلح|ا?دمج|ا?لغ|ا?عتمد|قدم|شيل|سدد|ا?دفع|نسق|سجل|خزن|وثق|اعد|سلم|صمم|انجز|ابعت|ارفق|بدل|استبدل|انشا|اعيد|انزل|اطلق)")
_START_ORDER = re.compile(r"^(?:(?:can|could|would|will) you )?(?:(?:please|kindly|ممكن|لو سمحتي?|من فضلك) )?")
_TIME_QUESTION = re.compile(r"^(?:what|who|when|where|which|how|why|did|was|were|had|has|is|are|do (?:you|they|we|i)"
                            r"|و?(?:ما|ماذا|من|منو|هل|اين|وين|متي|كيف|ليش|لماذا|شنو|وش|شصار|شلون|ايش))\b")
_NARRATION = re.compile(r"^(?:(?:i|we|he|she|they|it) (?:(?!need)\w+ed|was|were|had|went|saw|left|did)|كنت|كنا|كان|كانت)\b")
_AFTER_MARK = re.compile(r"[ ,،]*(\w+)")


def _order(word: str) -> tuple[str, bool]:
    """Conjunction (if joined) and whether the word can open an order."""
    if word.isascii():
        return "", word in _MORE_ORDERS or word in _EN_VERBS
    joined, form = closed_word(word, _JOINED_FORMS)
    if form and joined in ("", "و") and joined + form == word:
        return joined, True
    joined, verb, _, needs = _verb(word, "")
    return joined, bool(verb) and not needs


def _names_a_thing(word: str, before: str, after: str) -> bool:
    """Whether an Arabic word that can be "and" with an order is a noun here."""
    stem = word[1:]
    if stem not in _AR_ALSO_A_THING:
        return stem.startswith(("غيره", "دوره"))
    # An order comes after a finished object: «افتح الملف وشغل البرنامج».
    told = after in ("ذلك", "كذا") or (stem == "دور" and after not in ("علي", "عن", "لي"))
    return told or not before.startswith(("ال", "هال"))


def _joined_orders(sentence: str) -> bool:
    if _TIME_QUESTION.match(sentence):
        return False
    words = re.findall(r"\w+|[,،]", _START_ORDER.sub("", sentence))
    if not words or not _order(words[0])[1]:
        return False
    aim, looked = False, _LOOKS.match(words[0])  # "how to open and close a file", "a script to fetch a page and save it": one ask
    for i, word in enumerate(words[1:], 1):
        before = words[i - 1]
        aim = aim or (before == "to" and (words[i - 2] == "how" or _order(word)[1]))
        if before not in ("and", "و") and not word.startswith("و"):
            continue
        joined, order = _order(word)
        if not order or (joined != "و" and before not in ("and", "و")):
            continue
        # "Open and close times", "copy and paste shortcut" name one thing.
        after = words[i + 1] if i + 1 < len(words) else ""
        if (joined and _names_a_thing(word, before, after)) or (before == "and" and aim):
            continue
        # So do "read and write permissions" and "the edit and delete buttons", not "Make a chart and add it".
        if (before == "and" and i > 2 and words[i - 3] not in (",", "and") and words[i - 2] not in _ALSO_A_THING
                and _order(words[i - 2])[1] and not (_TAKES.match(words[i - 3]) and _TAKES.match(after))):
            continue
        if before == "and" and (after or word in _ALSO_A_THING) and (i == 2 or word in _ALSO_A_THING) and not _TAKES.match(after):
            continue
        if not looked or _DOES.match(word):
            return True
    return False


def _sequenced(text: str) -> bool:
    # A time in a question can stand first, last or inside the event.
    # Keep ambiguous sequences, especially a second command after a question.
    about_time = _TIME_QUESTION.match(text) or _NARRATION.match(text)
    for mark in _THEN_RE.finditer(text):
        following = _AFTER_MARK.match(text, mark.end())
        if not following:
            if not about_time and mark.end() < len(text):
                return True
            continue
        if mark.start() == 0 and _TIME_QUESTION.match(following[1]):
            continue
        if about_time and not _order(following[1])[1]:
            continue
        return True
    return False


def has_several_asks(text: str) -> bool:
    """True when the message asks for more than one piece of work.

    Two list items (at a line's start or numbered inside a sentence), or
    asks chained with "then" / ثم. A false yes only sends the turn to the
    normal loop, which does every kind of work; a false no lets a shortcut
    end the turn with work undone, so the test leans to yes. Text the
    person asks to have handed back as it is is data: only the request
    itself is read (:func:`_asking_part`).
    """
    t = _asking_part((text or "").strip())
    if not t:
        return False
    # The larger count, never the sum: "1) x" at a line's start is both.
    items = max(len(_LIST_ITEM_RE.findall(t)), len(_INLINE_ITEM_RE.findall(t)))
    if items >= 2:
        return True
    body = fold_for_search(t.replace("\n", " ; "))
    for sentence in _SENTENCE.split(body):
        s = sentence.strip()
        if s and (_sequenced(s) or _joined_orders(s)):
            return True
    return False

# ─── Format tokens (whole words / extensions only — never docx?) ────────

_FORMAT_TOKENS = re.compile(
    r"\b(pdf|docx|xlsx|pptx|powerpoint)\b"
    r"|\.pdf\b|\.docx\b|\.xlsx\b|\.pptx\b"
    r"|\bms\s*word\b|\bword\s+(?:doc(?:ument)?|file|format)\b|(?<=\bto )word\b|(?<=\bas )word\b|(?<=\bin )word\b|(?<=\binto )word\b"
    r"|\bexcel\b|\bspreadsheet\b"
    # (?:ال)? -- the article whole: "ال?" made only its ل optional, so a bare
    # مستند or وثيقة never matched (roadmap theme 6, 2026-11). And the names
    # the formats go by in Arabic, as English has "word document" and "excel".
    r"|\b(?:مستندا?|المستند|(?:ال)?وثيقه|ملف pdf|وورد|اكسل|با?وربوينت|بي ?دي ?اف)\b",
    re.IGNORECASE,
)

_FORMAT_MAP = {
    "pdf": "pdf", ".pdf": "pdf",
    "docx": "docx", ".docx": "docx",
    "xlsx": "xlsx", ".xlsx": "xlsx",
    "pptx": "pptx", ".pptx": "pptx",
    "powerpoint": "pptx",
    "excel": "xlsx", "spreadsheet": "xlsx",
    "مستند": "docx", "المستند": "docx", "مستندا": "docx", "وثيقه": "docx", "الوثيقه": "docx", "ملف pdf": "pdf",
    "وورد": "docx", "اكسل": "xlsx",
    "بوربوينت": "pptx", "باوربوينت": "pptx",
}

_GENERATE = ("reproduce recreate create generate make convert export write draft produce prepare"
             " انشي اصنع اعد اعيد حول صدر انجز اكمل استمر تابع سو سوي سوو اكتب جهز حضر اعمل طلع")
_GENERATE_RE = re.compile(rf"^(?:{'|'.join(_GENERATE.split())})\b")
# A document can be the topic of a message or a post.
_OTHER_OUTPUT = re.compile(
    r"^(?:make sure|اعد تسميه|(?:write|draft|create|make|generate|prepare) (?:me )?(?:(?:an?|the) )?"
    r"(?:e-?mail|message|tweet|post|script|code)"
    r"|(?:اكتب|سوي?|جهز|حضر) (?:لي )?(?:رساله|ايميل|تغريده|منشور|كود|سكري?بت))\b(?!.*\b(?:as|in|into|بملف|بصيغه) )"
)
_RESEARCH_RE = re.compile(
    r"^(?:research|investigate|look up|find out|survey|compare vendors|ابحث|دور|شوف لي|تحري|استقص)\b"
    r"|^\w+ .*\b(?:market analysis|literature)\b"
)
_RESEARCH_TOPIC = re.compile(r"(?:^|[,.!؛] ?)(?:what do sources|market analysis|literature)\b")

_DOCUMENT_ATTACHMENT_RE = re.compile(
    r"\.(pdf|docx|xlsx|pptx)$",
    re.IGNORECASE,
)

_DOCUMENT_MIME_RE = re.compile(
    r"^application/(pdf|vnd\.)",
    re.IGNORECASE,
)

_SEND_AR = "ارسل دز طرش ابعت ابعث"
_CHANNELS = {
    channel: target
    for target, spellings in {
        "telegram": "تيليجرام تليجرام تلجرام تيليغرام تليغرام تلغرام تيليقرام تليقرام تلقرام",
        "discord": "ديسكورد دسكورد ديسكرد دسكرد",
        "slack": "سلاك",
        "whatsapp": "واتساب واتس وتساب",
        "email": "ايميل بريد بريدي ايميلي e-mail",
    }.items()
    for channel in (target, *spellings.split())
}
# _requests has already excluded quotations and refusals and split off joined objects.
_SEND_TO_RE = re.compile(
    r"(?:(?:send|deliver|share|share it) (?:it )?(?:to|on|via|through) (?:my |the |our |your )?"
    rf"|(?:{'|'.join(_SEND_AR.split())}) (?:ه |ها |هم )?(?:لي |لنا )?(?:الي|علي|ع|ل|ب|عبر|في) )"
    rf"({'|'.join(map(re.escape, _CHANNELS))})\b"
)


def _delivery(clauses: list[str]) -> str:
    for clause in clauses:
        if match := _SEND_TO_RE.match(closed_words_apart(clause, _CHANNELS)):
            return _CHANNELS[match[1]]
    return ""

# A quotation asks for nothing. A quoted file name keeps its ending.
_QUOTED = re.compile(
    r"```.*?```|~~~.*?~~~|`[^`]*`|\"[^\"]*\"|“[^“”]*”|«[^«»]*»|‘[^‘’]*’(?!\w)|(?<!\w)'[^']*'(?!\w)", re.DOTALL)
_QUOTED_FILE = re.compile(rf".[{FILE_WORD_CHARS} .()/-]+(\.(?:pdf|docx|xlsx|pptx|py|sh)).", re.IGNORECASE)

# A verb asks wherever it stands in its sentence, unless the words in front of
# it question, refuse, report or tell. Those words are a closed class in both
# languages; the ways to open a request are not.
_SENTENCE = re.compile(r"[؛!?؟\n…]|[.](?!\w)")
_PART = re.compile(r"[,،;]| [—–-] |\b(?:but|instead|so(?! (?:that|much|many|far|long|\w+ as)\b)|لكن|ولكن|بل|بس)\b")
_AND = frozenset("and then or و ثم او بعدين وبعدين بعدها عقبها".split())
#: "I need a …", "could I get this as …", "ابي …": a wish for a thing.
_WISH = re.compile(
    r"\b(?:(?:i|we)(?:'d| would) (?:like|love)|(?:i|we) (?:(?!never|hardly)\w+ )?(?:need|want)|(?:can|could|may) (?:i|we) (?:get|have))"
    r"(?= (?:an?|some|it|them|the|th(?:is|at|ese|ose)(?=[^.,؛]{0,60} (?:as|in|into|\w{1,12}ed to) )) )|\b(?:ابي|ابغي|اريد|اود|احتاج|نحتاج|نبي)(?:ه|ها|هم)?\b"
)
_EN_VERBS = frozenset(
    f"{_GENERATE} run execute eval organize organise move copy delete rename archive analyze analyse chart visualize"
    " visualise research investigate look find survey compare ingest index redact remind set schedule add use start"
    " launch dispatch deploy delegate activate ask have split assign let get give show calculate draw save put turn"
    " do send deliver share swarm /swarm fan spin wish".split()
)
#: As often a noun or a past tense: "the run", "a backup copy", "my wife set".
_EN_ALSO_TOLD = frozenset("run copy move chart draft export archive research survey index set put use look swarm".split())
_AR_VERBS = f"{_GENERATE.partition(' prepare ')[2]} امسح احذف انقل انسخ ارشف ارسم اعرض احفظ خل عط اعط {_SEND_AR} استخدم استعن استعمل اطلق ابحث شوف ذكرني نبهني فكرني".split()
#: Written like "he did it": "شغل" is "run it" and "he ran it".
_AR_ALSO_TOLD = frozenset(
    "شغل نفذ نظم رتب غير ارشف حلل قارن اعد حول صدر تابع جهز حضر سوي طلع حط فعل وزع كلف اضبط ضع جدول دور دز طرش".split()
)

# The imperative ending and its object can both be present (أرسليها, دزوه).
_JOINED_FORMS = {
    verb + ending + obj
    for verb in _AR_ALSO_TOLD.union(_AR_VERBS, (
        "اقرا اقري افتح لخص ترجم اشرح راجع دقق صحح اطبع حدث عدل نزل ارفع قفل سكر اختصر حمل افحص جاوب "
        "اجعل ركب شارك انشر اضف اضيف ابعث احجز اشتر اتصل كلم ثبت امنح نسق سجل خزن وثق سلم صمم ابعت ارفق بدل استبدل انشا انزل "
        "رد اغلق اقفل صلح ادمج الغ اعتمد قدم شيل سدد ادفع"
    ).split())
    for ending in ("", "ي", "وا", "و", "ا", "ن")
    for obj in ("", "ه", "ها", "هم", "هما", "هن", "ني", "نا", "لي", "له", "لها", "لهم")
}


def _arabic_forms() -> dict[str, tuple[str, str, bool]]:
    """Every written form of an order: (its verb, the object joined to it, whether "ممكن" or
    another asking word must stand in front of it: "تحذف", "نحذف", "أحذف", "حذف")."""
    forms = {form: ("اعد", "", True) for form in ("اعاده", "اعداد")}
    for verb in dict.fromkeys((*_AR_ALSO_TOLD, *_AR_VERBS)):
        stem = verb.removeprefix("ا")
        asked = ["ت" + stem, "ن" + stem, "ا" + stem, stem, verb[:-1] + "ا" + verb[-1], verb.removesuffix("ي") + "اء",
                 "م" + verb + "ه", stem[:2] + "ا" + stem[2:] + "ه", "ت" + verb[:2] + "ي" + verb[2:].replace("ني", "ي")]
        for form in (verb, *asked):
            for tail in ("", "ه", "ها", "هم", "ي", "و", "لي", "لنا", "ني"):
                forms.setdefault(form + tail, (verb, tail if tail in ("ه", "ها", "هم") else "", form != verb))
    return forms


_AR_FORMS = _arabic_forms()
_FILLER = re.compile(
    r"\b(?:why (?:don't you|not)|please|kindly|just|now|also|first|maybe|perhaps|again|still|already|even|ever|only|always"
    r"|often|sometimes|go ahead|so|ok(?:ay)?|kazma|hi|hey|hello|thank(?:s| you)(?: a lot| so much)?|\w+ly|\d+|لو سمحتي?|من فضلك|رجاءا?|الرجاء|فضلا|يا \w+"
    r"|كاظمه|هلا|مرحبا|صباح الخير|مساء الخير|السلام عليكم|يعطيك العافيه|تكفي|طيب|خلاص|اوكي|تمام|زين|انزين|ايوه|نعم|يلا|شكرا|مشكور|الحين|الان|اول شي|كمان|رد|مره ثانيه|بسرعه|حبيبي|عزيزي)\b"
)
_QUESTION = r"(?:how|why|what(?:'s)?|who(?:'s)?|whose|which|where|whether|كيف|شلون|ليش|لماذا|شنو|وش|ايش|شو|ماذا|منو|مين|وين|اين|متي(?! ما))"
_REPORT = (
    r"(?:(?<!\bi )\b(?:said|says|told|tells|asked|asks|wrote|writes|reads|suggest(?:s|ed)|according)\b"
    r"|\b(?:قال|قالت|قالوا|قالي|يقول|تقول|يقولون|طلب(?:ت|وا)? من\w*|مكتوب|كتب|كتبت|حسب|قلت(?! لك))\b)"
)
_NOT_ASKED = re.compile(
    # A question about it, a report of it.
    rf"\b{_QUESTION}\b|{_REPORT}"
    r"|^(?:when )?(?:do (?:you|i|we|they|people|(?!this|us)\w+s)|(?:does|did|is|are|was|were|has|had)(?:n't)?)\b(?!.*\b(?:you (?:can|could|would|mind)|able|possible|way|chance)\b)"
    # A refusal, also of what follows its "and".
    r"|(?:n't|\b(?:not|never|without|dont|cannot|stop|avoid|no))(?: (?:you|we|let|\w+ (?:.* )?(?:and|or)))? $"
    r"|\b(?:لا|ما|مو|مب|مش|لم|لن|ليس|بدون|عدم|مستحيل|ممنوع)(?: ان)? $"
    # Somebody else does it, or it is told as a habit.
    r"|\b(?:i|they|who|people|every(?:one|body)|nobody|انا|احنا|نحن|هو|هي|هم)(?:'\w+)? $"
    r"|(?<!can )(?<!could )(?<!shall )\b(?:we|(?:some|any)(?:one|body)) $"
    r"|(?:^|\b(?:if|when|before|after|that|because|as|once|while|do|did|have|had|until|unless|since|whenever|and) )you $"
    r"|(?:^|(?<!you) )(?:will|would|can|could|should|must|may|might|shall|does|did) $"
    r"|\b(?:let|makes?|made|saw|watch(?:ed)?) (?:me|him|her|them|it) $"
    r"|^(?:i|we|they|he|she|it|people|(?:the|my|our|your|his|her|their|most|some|many|all) \w+)\b.* (?:and|or) $"
    r"|^(?:the|my|our|your|his|her|their|most|some|many|all) (?:(?!is|are|was|were|has|have)\w+ ){0,2}\w+s $"
)
#: "to run" belongs to a statement unless a wish or an appeal carries it.
_ASKED_TO = re.compile(
    r"\b(?:(?:need|want|like|love|told|asked) you|possible|(?:you|be) able|forget|remember|sure|free|try|(?:would|could) (?:it|you) .*"
    r"|i (?:\w+ )?(?:need|want)|you (?:need|have)|(?:'d|would) like|(?:^|you )(?:use|dispatch|start|help) (?:\w+ ){1,4}) ?to $"
)
_OBJECT = frozenset("the a an my our your this these those it them all".split())
_NOUN_HERE = re.compile(
    r"(?:^|\b(\w+) )(?:the|an?|my|our|your|his|her|their|its) (\w+ )?$"
    r"|\b(?:of|for|in|into|on|by|as|with|from|across|through|about|no|any|this|every|another|new) $")
_FRONT = re.compile(
    r"(?:in|on|at|by|for|from|with|using|after|before|once|when|if|as|since|next|until|while|during|بعد|عقب|قبل|متي|مهما"
    r"|في|فوق|تحت|مع|علي|الي|حق|كل|اذا|لما|لمن|اول|عشان|بما|نص|وانا|مثل|عن)\b|من \w+ |لل\w+ |بال\w+ |هال\w+ "
)
#: The words that turn "تحذف" (you delete) and "حذف" (deleting) into a request.
_ASKS = re.compile(
    r"\b(?<!ما )(?<!مو )(?:ممكن|(?:ت|ي)قدرين?|تقدر|يمكنك|بامكانك|بالامكان|تستطيع|ابيك|ابيج|ابغاك|اريدك|wish|ودي|بودي|يا ?ليت|لو"
    r"|ارجو|نرجو|يرجي|الرجاء|رجاءا?|اتمني|لا تنسي?|لازم|خلنا|خلينا|عليك|تكفي|جرب|حاول)\b"
)


_HE = re.compile(
    r"^هل |^(?:(?!علي |في |من |عن |مع |مثل )\w+ ){0,2}(?:ال\w{3,}|(?!ثاني|عادي|ضروري|يعني|بدري)\w{2,}(?:ي|نا|هم|ها)) $")
_TOLD = re.compile(rf"{_REPORT}(?: (?:me|us|لي|لنا))? ?$")


def _is_asked(front: str, near: str, verb: str, thing: bool, needs: bool) -> bool | None:
    """Whether the words in *front* of a verb (*near*: since the last "and") leave it a request.
    None: no order here, a noun or a past tense with its subject."""
    if needs and not _ASKS.search(front):
        return None
    near = _BOOKING_TIME_RE.sub("", near)  # "الساعة خمس أخوي شغل", "أخوي الساعة خمس شغل": the subject stands without its time
    front, near = (re.sub(" +", " ", _FILLER.sub(" ", words)).lstrip() for words in (front, near))
    noun = verb in _EN_ALSO_TOLD and _NOUN_HERE.search(near)
    if noun and not thing and not (noun[2] and _FRONT.match(noun[1] or "")):
        return None
    # "tell me what it says and make a PDF": the question ends at its "and".
    front = re.sub(rf"(?<=\w ){_QUESTION}\b.* (?:and|then|و|ثم) ", "", front)
    if _NOT_ASKED.search(front) or (front.endswith("to ") and not _ASKED_TO.search(front)):
        return False
    if verb in _AR_ALSO_TOLD and not (needs or thing):  # "هالملف حوله" names the thing first
        # Its subject stands right in front of it ("زميلي شغل", "المدير اليديد نظم"), unless
        # that ends a place or a sentence of the writer's ("خلصت التعديل").
        told = _HE.search(near) and not (_FRONT.match(near) or re.match(r"(?!ال)\w{2,}[^ا\W]ت\b", near))
        return None if told else True
    # "أخاف أحذف", "نسيت أكتب": the writer speaks of their own doing.
    own = verb.startswith("ا") and not (needs or _FRONT.match(near))
    return not (own and re.search(r"\b(?:ا(?!ل|سمع|فتح)\w{3,}|(?!ال)\w{2,}[^ا\W]ت|كنت|لازم|عشان|قبل|يوم) $", near))


def _verb(word: str, before: str) -> tuple[str, str, str, bool]:
    """(a joined "و", the verb, its joined object, whether it must be asked for)."""
    if before == "mind" and word.endswith("ing"):
        word = next((w for w in (word[:-3], word[:-3] + "e", word[:-4]) if w in _EN_VERBS), word)
    if word.isascii():
        return "", word if word in _EN_VERBS else "", "", False
    joined, form = closed_word(word, _AR_FORMS)
    return (joined, *_AR_FORMS[form]) if joined in ("", "و", "ف") and joined + form == word else ("", "", "", False)


def _requests(body: str) -> tuple[list[tuple[str, str]], str]:
    """Each request as (its words from the verb on, its sentence without what is refused
    in it), and the whole text without what is refused."""
    asks: list[tuple[str, str]] = []
    kept: list[str] = []
    for sentence in _SENTENCE.split(body):
        found: list[list[str]] = []
        open_parts: list[str] = []
        told = False  # "he told me to open it, delete the files": the comma goes on telling
        for part in _PART.split(sentence):
            words = re.findall(r"[\w./][^\s:()\[\]{}|*]*", part)
            clause: list[str] = []
            refused = did = False  # did: "he ran it and sorted …"
            near = 0
            for i, word in enumerate(words):
                joined, verb, thing, needs = _verb(word, words[i - 1] if i else "")
                after = bool(joined) or (i > 0 and words[i - 1] in _AND)
                near = i if after else max(near, i - 16)
                if verb:
                    front = " ".join((*words[max(0, i - 16):i], *filter(None, [joined]), ""))
                    # "a moment use the swarm": a verb has its object after it, a noun has not.
                    takes = thing or (verb not in ("set", "put") and " ".join(words[i + 1:i + 2]) in _OBJECT)
                    asked = _is_asked(front, " ".join((*words[near:i], "")), verb, bool(takes), needs)
                    if asked and verb in _AR_ALSO_TOLD and after and did:
                        asked = None
                    if asked and told and not i:
                        asked = False
                    did = asked is None and verb in _AR_ALSO_TOLD
                    refused |= asked is False and verb not in ("have", "do", "get")  # "I have to leave at 5"
                    if asked:
                        found.append(clause := [verb, *filter(None, [thing])])
                        continue
                    if asked is False and words[i - 1] != "to":
                        clause = []
                if len(clause) < 40:
                    clause.append(word)
            told = bool(_TOLD.search(part)) or (refused and (told or bool(re.search(_REPORT, part))))
            if not refused:
                open_parts.append(part)
        kept.append(" , ".join(open_parts))
        asks += [(" ".join(clause), kept[-1]) for clause in found]
    return asks, " . ".join(kept)


_SWARM = r"(?:swarm(?! of (?!workers|agents))|multi[- ]?agents?|parallel workers|السرب|سرب|جواق|عده وكلاء)"
_SWARM_RE = re.compile(
    rf"^(?:/swarm|swarm (?:\w+(?<!s) )?(?:it|this|these|them|the)|delegate to (?:workers|agents)|fan[. ]?out|(?:use|start|launch|run|dispatch|deploy|spin|activate"
    rf"|create|ask|have|let|wish|split|assign|استخدم|شغل|فعل|استعن|وزع|اطلق|استعمل|كلف|خل)\b.*\b{_SWARM}"
    rf"|\w+ .*\b(?:(?:with|by|via|using|through|to|عن طريق|مع|علي) (?:(?:the|a|my) )?{_SWARM}|بالسرب))\b"
)
_CODE = re.compile(
    r"\b(?:script|code|file|python|(?:ال|هال)?(?:كود|برنامج|امر|اوامر|ملف|سكري?بت|شفره)|النص البرمجي|بايثون)\b|\.(?:py|sh)\b")
_FILES = re.compile(r"\b(?:files?|folders?|photos?|pictures?|(?:ال|هال)?(?:ملفات|ملف|مجلد|مجلدات|صور|صوره|نسخه)|ملفاتي|ملفاته|ملفا)\b")
_DATA = re.compile(r"\b(?:data(?:set)?|csv|xlsx|numbers|results?|statistics|(?:ال|هال)?(?:بيانات|ارقام|نتايج))\b")
_CODE_VERB = re.compile(r"^(?:run|execute|eval|شغل|نفذ)\b")
_FILE_VERB = re.compile(r"^(?:organi[sz]e|move|copy|delete|rename|archive|نظم|انقل|احذف|امسح|انسخ|رتب|اعي?د تسمي(?:ه|ته|تها|تهم)|غير (?:اسم|اسماء|اسامي)|ارشف)\b")
_DATA_VERB = re.compile(r"^(?:analy[sz]e|chart|visuali[sz]e|(?:give|show|calculate) (?:me )?statistics|ارسم)\b")
_ANALYSIS_RE = re.compile(
    r"^(?:حلل|قارن) .+"
    r"|^(?:do|make|draw|create|show|generate|give|prepare|wish|get) (?:me |us )?(?:an? |some )?(?:\w+ ){0,2}(?:chart|graph|statistics)\b"
    r"|^(?:ارسم|اعرض|اعمل|سوي?|عط|wish|طلع|حط|انشي|جهز) (?:لي )?(?:الرسم البياني|رسما? بيانيا?|احصاييات)\b"
)
_DOC_INTEL_RE = re.compile(r"^(?:ingest|index this (?:document|pdf)|redact)\b")
_LIBRARY_RE = re.compile(r"\b(?:document search|document library)\b|/documents|/docs", re.IGNORECASE)
_THIS = re.compile(r"^\w+ (?:it|them|this|that|these|those|ه|ها|هم|هذا|هذي|هذه|تسمي(?:ته|تها|تهم))\b")
#: "save it as docx", "put them in an Excel sheet", "خله ملف وورد": a document
#: is asked for by the form the thing is to get. "An Excel formula", "a PDF reader", "help with
#: Excel" and "معادلة اكسل" are other things: only these words follow the format or stand before it.
_ITSELF = (
    r"(?! (?!(?:files?|documents?|docs?|sheets?|spreadsheet|workbook|reports?|tables?|presentation|deck|slides?|version|copy|format"
    r"|of|for|with|about|from|in|on|at|that|which|to|by|and|or|so|as|if|when|because|before|after|i|we|you|it|the|my|an?|please"
    r"|now|again|too|instead|today|tonight|tomorrow|named|called|titled|\w+ing|\w+ly)\b)[a-z])")
_ONE = r"(?:(?!(?:of|the|with|about|for|on|from|in|th(?:at|is|ese|ose)) |[ء-ي])\w+ )"
_PAPER = r"(?:ملف|ملفات|تقرير|كشف|قايمه|ملخص|فاتوره|رساله|خطاب|نموذج|ورقه|شيت|خطه|عقد) (?:\w+ ){0,2}"
_AS_DOCUMENT = re.compile(
    rf"^(?:save|put|turn|give|get|send|wish) (?:.*\b(?:as|in|into|to) (?:an? )?(?:\w+ )?|(?:me )?(?:an?|some) {_ONE}{{0,2}})"
    rf"(?:{_FORMAT_TOKENS.pattern}){_ITSELF}"
    rf"|^(?:احفظ|حط|خل|عط|اعط|ارسل|دز|طرش|wish) (?:(?!مساعده|شرح|دوره|كورس|درس|نصايح).*\b(?:في|الي|بصيغه|صيغه|شكل|بملف|كملف) (?:ملف )?|(?:(?:ه|ها|هم) )?(?:لي )?(?:ملف )?)"
    rf"(?:{_FORMAT_TOKENS.pattern})|^wish (?:{_ONE}{{0,3}}|{_PAPER})(?:{_FORMAT_TOKENS.pattern}){_ITSELF}"
)

# A question word introduces the thing to recall. A time inside that
# question belongs to the past event, even when it looks like a booking.
_RECALL_ASK_RE = re.compile(
    r"^(?:(?:about|of) )?(?:what|who|whom|whose|where|when|which|how|why|whether|if"
    r"|شنو|وش|ايش|اش|شو|ماذا|ما|مين|من|منو|وين|اين|كيف|شلون|ليش|لماذا|هل|اذا|اي|متي|كم|اسم|اسمي)\b"
)
_BOOKING_TIME_RE = re.compile(
    r"\b(?:tomorrow|tonight|later|every \w+|daily|weekly"
    r"|next (?:week|month|year)|(?:next |on )?(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
    r"|in (?:\d{1,3}|an?|one|two|three|half an) ?(?:min(?:ute)?s?|hours?|days?|weeks?)|(?:min(?:ute)?s?|hours?|days?|weeks?|months?) (?:before|earlier)"
    r"|(?:on|by) (?:the )?\d{1,2}(?:st|nd|rd|th)?|at (?:\d{1,2}(?::\d{2})?|noon|midnight|one(?! (?:point|time|of)\b)|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)|\d{1,2}(?::\d{2})? ?(?:am|pm)"
    r"|بكره|با[جچ]ر|غدا?|اليوم|الليله|الساعه ?(?:\d{1,2}|(?:ال)?(?:وا?حد|ا?ثن|ثان|ثا?لا?ث|ا?ر[اب]+ع|خا?مس|ست|سا?دس|سا?بع|ثا?من|ثمان|تا?سع|عا?شر|ا?حد|حادي)\w{0,4})|قبله?ا? (?:\w+ ){0,2}ب(?:\w+ )?(?:ساع|دق|يوم|ايام|اسبوع|اسابيع|شهر|ليل|شوي|ربع|نص|ثلث)\w*|كل \w+|الاسبوع (?:الجاي|الياي|القادم|المقبل)|الفجر|الصبح|الظهر|العصر|المغرب|المسا|المساء|العشا"
    r"|بعد (?:\d+|ساعه|ساعتين|شوي|يوم|يومين|اسبوع|دقيقه|دقايق|نص|ربع ساعه)"
    r"|(?:يوم )?(?:الاحد|الاثنين|الثلاثاء|الاربعاء|الخميس|الجمعه|السبت)(?: (?:الجاي|الياي|القادم|المقبل))?|الشهر القادم)\b"
)
_SET_REMINDER = re.compile(
    r"^(?:(?:schedule|set(?: up)?|create|make|add|put|give|wish) (?:me )?(?:an? )?(?:\w+ )?reminder|schedule a task"
    r"|(?:حط|اضبط|ضع|سوي?|اعمل|انشي|جدول|wish) (?:لي )?(?:تذكير|تذكيرا|تنبيه))\b"
)


def _books_a_reminder(text: str) -> bool:
    """An explicit booking, a time, or a task whose time we need to ask for."""
    if _SET_REMINDER.match(text):
        return True
    ask = re.match(r"^(?:remind me (?:again )?|(?:ذكر|نبه|فكر)ني (?:مره ثانيه )?)", text)
    if not ask:
        return False
    tail, _, front = text[ask.end():].partition(" | ")
    if _RECALL_ASK_RE.match(tail):
        return False
    if re.match(r"(?:to|that) \w", tail):
        return True
    if re.search(r"\b(?:yesterday|last|ago|was|were|did|امس|الماضي|اللي فات|كان|كنا)\b"
                 r"|^(?:about|of) .*\b(?:i|we|you|they|he|she)\b|^ب\w+ .*\b(?:اللي|الذي|التي) \w+(?:نا|ت)(?:ه|ها|هم)?\b", tail):
        return False
    # In Arabic the first-person action follows directly ("ذكرني أتصل"). A noun needs a time.
    return bool(re.match(r"(?:ان )?ا(?!ل)\w{2,}\b", tail) or _BOOKING_TIME_RE.search(f"{tail} {front}"))


#: Words that say "a document" without naming its format: a format named
#: anywhere in the message wins over them ("مستند PDF" is a PDF; in English
#: the format comes first, in Arabic it follows the noun).
_GENERIC_DOCUMENT_TOKENS = frozenset({"مستند", "المستند", "مستندا", "وثيقه", "الوثيقه"})


def _format_of(token: str) -> str:
    if re.fullmatch(r"بي ?دي ?اف", token):
        return "pdf"
    return "docx" if "word" in token else _FORMAT_MAP.get(token, "")


# Keep the stricter stand-alone test for "Word". In a conversion it can
# also stand alone on either side, as in "a Word copy of the PDF".
_CONVERSION_FORMAT = re.compile(_FORMAT_TOKENS.pattern + r"|\bword\b")
_FORMAT_WORDS = frozenset((*_FORMAT_MAP, "word", "بيدياف"))
_FILE_ENDING = re.compile(r"\.(?:pdf|docx|xlsx|pptx)\b")
_NAME_CHAR = rf"[{FILE_WORD_CHARS}.-]"
_NAME_RUN = re.compile(rf"(?:(?<!{_NAME_CHAR})_ (?={_FILE_ENDING.pattern}))?{_NAME_CHAR}++")
# "Convert the PDF to summary.docx": this name says what is wanted.
_OUTPUT_NAME = re.compile(
    r"^((?:convert|turn|export|save|write|حول|صدر|احفظ|اكتب) .*\b(?:to|into|as|الي)) "
    rf"(?:{_NAME_CHAR}+|_ )\.(pdf|docx|xlsx|pptx)\b")
_TOWARD = (
    r"(?:to|into|(?<!well )as|in|الي|ل|ك|بصيغه|علي شكل|(?<!من )(?<!مثل )(?<!نفس )نسخه) "
    r"(?:(?:an?|(?<=to )the) (?:\w+ ){0,2}|(?:ملف|مستند|وثيقه|عرض|تقرير|جدول|شيت) )?")
_DIRECTION = re.compile(rf"\b{_TOWARD}$")
# These verbs take the source first. Behind another verb stands what is made, and the
# rest tells about it: "make a PDF as clear as the Word file", "سو PDF من نسخة الوورد".
_CONVERTS = r"(?:convert|turn|change|transform|export|save|put|حول|اقلب|صدر|احفظ|حط|خل)\b"
_MADE = re.compile(
    rf"^(?!{_CONVERTS})\w+ (?:(?!{_CONVERTS}|ال|\w+ing\b|(?:the|this|that|these|those|my|our|your|his|her|their|its|all|both|each|every"
    r"|from|of|in|into|to|as|about|for|with|on|by|and|or|not|no|من|في|الي|علي|عن|مع|ل|ك|و|او|بصيغه|هذا|هذي|هذه|مو|مب|مش|بدون)\b)\w+ ){0,5}?"
    rf"(?P<made>{_FORMAT_TOKENS.pattern}|\bword(?= (?:version|copy)\b))")
_SOURCE_WORD = re.compile(r"\b(?:from|of|on|with|using|like|من|مثل|في) (?:\w+ )?$")
_ONWARD = re.compile(rf" (?:(?:file|document|sheet|هذا|هذي|هذه|ال\w+) )?(?:{_TOWARD})?$")
_NEGATED = re.compile(
    r"\b(?:not|no|never|مو|مب|مش|ليس|لا|بدون) (?:(?:to|into|as|in|an?|the|any|want|need|بصيغه|علي|شكل|ملف|مستند|نسخه|ل|ك|ب|اريد|ابي|ابيه|ابغي) ){0,3}$")


def _format_words(text: str) -> str:
    # Read the spoken name as one word before splitting off its prefixes.
    return closed_words_apart(re.sub(r"(?:بي ?دي ?اف|pdf)\b", "بيدياف", text), _FORMAT_WORDS)


def _names_marked(text: str) -> tuple[str, int]:
    """*text* with every file name written as ``_``, and how many there were."""
    files = 0

    def _mark(run: re.Match[str]) -> str:
        nonlocal files
        ends = [e.end() for e in _FILE_ENDING.finditer(run[0]) if e.start()]
        if not ends:
            return run[0]
        files += 1
        return "_" + run[0][ends[0 if run[0].startswith("_ ") else -1]:]

    return _NAME_RUN.sub(_mark, text), files


def _conversion_target(text: str) -> str:
    """Return only a clear choice between formats, leaving lists to the original rule."""
    text, files = _names_marked(_OUTPUT_NAME.sub(r"\1 \2", text))
    arabic = bool(re.search(r"[ء-ي]", text))
    written, text = text, _format_words(text)
    matches = list(_CONVERSION_FORMAT.finditer(text))
    if len(matches) + files < 2:
        return ""
    if made := _MADE.match(written):  # as written: "الوورد" is a file that exists
        after = _format_words(written[made.end():])
        following = _CONVERSION_FORMAT.search(after)
        if not (following and _ONWARD.match(after[:following.start()])):
            return "" if re.match(r" (?:and|or|و|او) ", after) else _format_of(made["made"])
    directed = adjacent = first = ""
    previous = 0
    refused = False
    for match in matches:
        before = text[max(previous, match.start() - 64):match.start()]
        # In "إلى مستند إكسل" the noun belongs to the following format.
        if match[0] in _GENERIC_DOCUMENT_TOKENS and _CONVERSION_FORMAT.match(text, match.end() + 1):
            continue
        if _NEGATED.search(before):
            refused = True
        else:
            fmt = _format_of(match[0])
            # In "write summary.docx from the PDF" the name is the output.
            files = 0 if not first and _SOURCE_WORD.search(before) else files
            first = first or fmt
            copy = text.startswith((" version of", " copy of"), match.end()) and not _SOURCE_WORD.search(before)
            # "Export a PDF and a Word version of the report" wants both.
            if (directed or (copy and previous)) and re.search(r"\b(?:and|or|و|او) ", before):
                return ""
            toward = _DIRECTION.search(before) and (not before.endswith(" the ") or re.match(_CONVERTS, text))
            if copy or toward:
                directed = fmt
            elif previous and before == " " and arabic:
                adjacent = fmt
        previous = match.end()
    return directed or adjacent or (first if files or refused else "")


def _extract_format(text: str) -> str:
    target = _conversion_target(text)
    if target:
        return target
    generic = ""
    for m in _FORMAT_TOKENS.finditer(text):
        token = m.group(0).lower().strip()
        found = _format_of(token)
        if not found:
            continue
        if token not in _GENERIC_DOCUMENT_TOKENS:
            return found
        generic = generic or found
    return generic


def _requested_format(generation: list[tuple[str, str]], kept: str) -> str:
    # The format may stand beside the order: "I need a PDF, please prepare it".
    # Keep a correction after a comma with its request ("not as PDF, as Word").
    sentences = dict.fromkeys(rest for _, rest in generation)
    corrections = {s for s in sentences if re.search(r", +(?:not|مو|مش|مب) ", s)}
    places = (*(c for c, rest in generation if rest not in corrections), *sentences,
              *([kept] if any(_THIS.match(c) for c, _ in generation) else ()))
    return next(filter(None, map(_extract_format, places)), "")


def _as_document_format(clause: str) -> str:
    named = _AS_DOCUMENT.match(clause)
    if named:
        return _conversion_target(clause) or _extract_format(named[0])
    # Only for a pair: apply the same request check to "a Word version of"
    # and "نسخة وورد" as to "a Word file" and "ملف وورد".
    target = _conversion_target(clause)
    if target:
        # "نسخة الوورد" is a copy that exists: "send the Word copy with the PDF".
        words = _format_words(re.sub(r"\bنسخه (?!ال)", "ملف ", clause))
        if _AS_DOCUMENT.match(re.sub(r"\bword (?:version|copy) of\b", "word file of", words)):
            return target
    return ""


def _has_document_attachment(attachments: list[dict] | None) -> tuple[bool, str]:
    """Return (has_doc_attachment, format_from_attachment)."""
    if not attachments:
        return False, ""
    for att in attachments:
        mime = str(att.get("mime") or "")
        filename = str(att.get("filename") or "")
        if _DOCUMENT_MIME_RE.match(mime) or _DOCUMENT_ATTACHMENT_RE.search(filename):
            ext = ""
            m = _DOCUMENT_ATTACHMENT_RE.search(filename)
            if m:
                ext = m.group(1).lower()
            elif "pdf" in mime:
                ext = "pdf"
            elif "word" in mime or "document" in mime:
                ext = "docx"
            elif "spreadsheet" in mime or "excel" in mime:
                ext = "xlsx"
            elif "presentation" in mime or "powerpoint" in mime:
                ext = "pptx"
            return True, ext
    return False, ""


#: The openings of a part that asks for a reading or an answer in the chat, and of one that asks for nothing.
_POLITE = r"لو سمحت(?:ي|وا?)?|من فضلكم?|رجاءا?|فضلا|شكرا|فقط|طيب|تمام|هلا|مرحبا|يا|كاظمه|kazma|الان|الحين|اليوم"
_READS = re.compile(rf"(?:(?:{_POLITE}|ابيك|ابغاك|اريدك|ممكن|تقدر) )*+(?:"
                    + _LOOKS.pattern + r"|ت?(?:حلل|لخص|ا?شرح|قارن|ترجم|قيم|قول|وضح|فسر|تاكد|تحقق|ا?نظر|خبرني|ا?ذكر لي)"
                    r"|خذ(?:ي|وا)? (?:نظره|فكره)|(?:ابي|ابغي|اريد) (?:راي|ملاحظ|ملخص|شرح))")
_ASKS_NOTHING = re.compile(rf"(?:(?:{_POLITE})\b ?)*|لا ت(?!نس)\w+.*")


def only_reads(rest: str) -> bool:
    """Whether every part of *rest* asks for a reading, or for nothing. An unknown word is an action."""
    parts = (part.strip() for part in re.split(r"[^\w\s]|\s(?=و)|\b(?:ثم|بعدين|بس|لكن)\b", rest))
    return all(any(_ASKS_NOTHING.fullmatch(said) or _READS.match(said) for said in (part, part.removeprefix("و")))
               for part in parts)


def has_doing_order(body: str) -> bool:
    """A separate action makes "don't change anything" a condition on that action."""
    for match in re.finditer(r"\w+", body):
        word = match[0]
        if not _DOES.match(word) or _LOOKS.match(body, match.start()):
            continue
        front = _PART.split(_SENTENCE.split(body[max(0, match.start() - 80):match.start()])[-1])[-1]
        joined, order = _order(word)
        before = front.rstrip().rpartition(" ")[2]
        if joined and word == "وضع" and _names_a_thing(word, before, ""):
            continue
        if not joined and before not in _AND:
            if _NOT_ASKED.search(front) or before in {"ولا", "من"}:
                continue
            if word in _AR_ALSO_A_THING and before.isalpha() and not (_ASKS.search(front) or _FILLER.fullmatch(before)):
                continue
        if order or (word.startswith("ت") and _ASKS.search(front)):
            return True
    return False


def unquoted_request(text: str, *, newline: str) -> str:
    """Normalize the person's words, keeping only extensions from quoted file names."""
    from kazma_core.safety.prompt_fence import outside_fences

    body = _QUOTED.sub(lambda m: f" _ {name[1]} " if (name := _QUOTED_FILE.fullmatch(m[0])) else " _ ",
                       outside_fences(text))
    return fold_for_search(body.replace("\n", newline)).replace("’", "'")


def detect_acts(
    text: str,
    attachments: list[dict] | None = None,
) -> tuple[IntentAct, ...]:
    """Multi-label act detection. Returns all matching acts, no first-match-wins."""
    t = (text or "").strip()
    if not t:
        return (IntentAct(kind=ActKind.GENERAL, confidence=NO_MATCH),)

    acts: list[IntentAct] = []
    body = unquoted_request(_asking_part(t), newline="؛")
    asks, kept = _requests(_WISH.sub("wish", body))
    clauses = [clause for clause, _rest in asks]
    generation = [a for a in asks if _GENERATE_RE.match(a[0]) and not _OTHER_OUTPUT.match(a[0])]
    has_doc_att, att_fmt = _has_document_attachment(attachments)
    fmt = _requested_format(generation, kept)
    if not fmt:
        for clause, sentence in asks:
            # The verb reader can split "نسخة" (a copy) off as "انسخه" (copy it).
            if clause == "wish" and sentence.startswith("wish نسخه "):
                clause = sentence
            if fmt := _as_document_format(clause):
                generation.append((clause, ""))
                break

    def about(verb: re.Pattern[str], thing: re.Pattern[str]) -> bool:
        """Whether a request with *verb* names *thing*, or says "it" of one."""
        mine = [c for c in clauses if verb.match(c)]
        return any(thing.search(c) for c in mine) or (any(map(_THIS.match, mine)) and bool(thing.search(body)))

    if generation:
        effective_fmt = fmt or att_fmt or ("pdf" if has_doc_att else "")
        # No format, no document: "write the file" may mean code or notes, which the model writes as asked.
        if effective_fmt:
            slots: dict[str, Any] = {"format": effective_fmt}
            deliver = _delivery(clauses)
            if deliver:
                slots["deliver_to"] = deliver
            # Inline content: no attachment but user provided content in the message
            if not has_doc_att and len(t) > 60:
                slots["inline_content"] = True
            acts.append(IntentAct(
                kind=ActKind.DOCUMENT_GENERATE,
                confidence=HIGH_PRECISION,
                slots=slots,
            ))

    # ── research / research_deep (delegate to research_policy) ──────
    try:
        from kazma_core.agent.research_policy import (
            extract_topic_hint,
            has_extractable_topic,
            is_deep_research_intent,
            is_research_intent,
        )

        if is_deep_research_intent(t) and has_extractable_topic(t):
            # RESEARCH_DEEP is on the EXECUTE allowlist — the act fires the
            # pipeline automatically. Without an extractable SUBJECT the
            # old fallback fed the raw instruction to the web pipeline as
            # its own topic (2026-09-04 "reproduce a full report" incident);
            # no subject → no auto-execute, the normal loop handles it.
            acts.append(IntentAct(
                kind=ActKind.RESEARCH_DEEP,
                confidence=HIGH_PRECISION,
                slots={"topic": extract_topic_hint(t)},
            ))
        elif is_research_intent(t) and (is_deep_research_intent(t) or any(map(_RESEARCH_RE.match, clauses))
                                        or _RESEARCH_TOPIC.search(body)):
            acts.append(IntentAct(
                kind=ActKind.RESEARCH,
                confidence=0.70,
            ))
    except ImportError:
        logger.debug("[intent_heuristics] research_policy not available")

    # ── swarm ────────────────────────────────────────────────────────
    if any(map(_SWARM_RE.match, clauses)):
        acts.append(IntentAct(kind=ActKind.SWARM, confidence=0.80))

    # ── code_exec ────────────────────────────────────────────────────
    if about(_CODE_VERB, _CODE):
        acts.append(IntentAct(kind=ActKind.CODE_EXEC, confidence=0.70))

    # ── file_mgmt ────────────────────────────────────────────────────
    if about(_FILE_VERB, _FILES):
        acts.append(IntentAct(kind=ActKind.FILE_MGMT, confidence=0.70))

    # ── analysis ─────────────────────────────────────────────────────
    if about(_DATA_VERB, _DATA) or any(map(_ANALYSIS_RE.match, clauses)):
        acts.append(IntentAct(kind=ActKind.ANALYSIS, confidence=0.70))

    # ── document_intel ───────────────────────────────────────────────
    # "My uploaded document", "الملف اللي رفعته": the one copy of that
    # decision (documents.chat_reach), so the plan note names document_read.
    from kazma_core.documents.chat_reach import names_my_documents

    library = any(map(_DOC_INTEL_RE.match, clauses)) or _LIBRARY_RE.search(t) or names_my_documents(t)
    if library and not (generation and (fmt or att_fmt)):
        acts.append(IntentAct(kind=ActKind.DOCUMENT_INTEL, confidence=0.70))

    # ── remind ───────────────────────────────────────────────────────
    if any(_books_a_reminder(f"{clause} | {rest[:300]}") for clause, rest in asks):
        acts.append(IntentAct(kind=ActKind.REMIND, confidence=0.70))

    if not acts:
        return (IntentAct(kind=ActKind.GENERAL, confidence=NO_MATCH),)

    return tuple(acts)
