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
from kazma_core.documents.arabic import fold_for_search
from kazma_core.memory.query_terms import closed_word

__all__ = ["detect_acts", "has_several_asks"]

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
    r"|(?:بدون|دون|من\s+غير)\s+تغيير)(?![\w])",
    re.IGNORECASE,
)


def _asking_part(text: str) -> str:
    """The part of *text* that asks. For a request to hand text back as it
    is (:data:`_HAND_BACK_RE` and :data:`_AS_IT_IS_RE` in its first line, up
    to its colon), the request alone: what follows is data. Else all of it."""
    cut = len(text)
    for mark in (":", "\n"):
        at = text.find(mark)
        if 0 <= at < cut:
            cut = at
    lead = text[:cut]
    if cut < len(text) and _HAND_BACK_RE.search(lead) and _AS_IT_IS_RE.search(lead):
        return lead
    return text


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
    return items >= 2 or bool(_THEN_RE.search(t))

# ─── Format tokens (whole words / extensions only — never docx?) ────────

_FORMAT_TOKENS = re.compile(
    r"\b(pdf|docx|xlsx|pptx|powerpoint)\b"
    r"|\.pdf\b|\.docx\b|\.xlsx\b|\.pptx\b"
    r"|\bms\s*word\b|\bword\s+doc\b|\bword\s+document\b|\bto\s+word\b"
    r"|\bexcel\b|\bspreadsheet\b"
    # (?:ال)? -- the article whole: "ال?" made only its ل optional, so a bare
    # مستند or وثيقة never matched (roadmap theme 6, 2026-11). And the names
    # the formats go by in Arabic, as English has "word document" and "excel".
    r"|\b(?:(?:ال)?(?:مستند|وثيقه)ا?|ملف pdf|وورد|اكسل|با?وربوينت|بي ?دي ?اف)\b",
    re.IGNORECASE,
)

_FORMAT_MAP = {
    "pdf": "pdf", ".pdf": "pdf",
    "docx": "docx", ".docx": "docx",
    "xlsx": "xlsx", ".xlsx": "xlsx",
    "pptx": "pptx", ".pptx": "pptx",
    "powerpoint": "pptx",
    "ms word": "docx", "msword": "docx", "word doc": "docx",
    "word document": "docx", "to word": "docx",
    "excel": "xlsx", "spreadsheet": "xlsx",
    "مستند": "docx", "المستند": "docx", "وثيقه": "docx", "الوثيقه": "docx", "ملف pdf": "pdf",
    "وورد": "docx", "اكسل": "xlsx",
    "بوربوينت": "pptx", "باوربوينت": "pptx",
}

_GENERATE_VERBS = re.compile(
    r"^(?:dispatch a worker to )?(?:reproduce|recreate|create|generate|make|convert|export|write|draft|produce|prepare"
    r"|انشي|اصنع|اعد|اعيد|حول|صدر|انجز|اكمل|استمر|تابع|سوي?(?:لي)?|سوو"
    r"|(?:اكتب|جهز|حضر|اعمل|طلع)(?:ي|لي)?)\b"
)


# A document can be the topic of a message or a post.
_OTHER_OUTPUT = re.compile(
    r"^(?:اعد تسميه|(?:write|draft|create|make|generate|prepare) (?:me )?(?:(?:an?|the) )?"
    r"(?:e-?mail|message|tweet|post|script|code)"
    r"|(?:اكتب|سوي?|جهز|حضر) (?:لي )?(?:رساله|ايميل|تغريده|منشور|كود|سكري?بت))\b"
)
_RESEARCH_ORDER = re.compile(
    r"^(?:research|investigate|look up|find out|survey|compare vendors|what do sources"
    r"|ابحثي?|دور|شوف لي|تحري|استقص)(?! (?:is|was|has|shows|says)\b)\b"
)

_DOCUMENT_ATTACHMENT_RE = re.compile(
    r"\.(pdf|docx|xlsx|pptx)$",
    re.IGNORECASE,
)

_DOCUMENT_MIME_RE = re.compile(
    r"^application/(pdf|vnd\.)",
    re.IGNORECASE,
)

_SEND_TO_RE = re.compile(
    r"\b(?:send|deliver|share|share\s+it)\s+(?:it\s+)?(?:to|on|via|through)\s+"
    r"(?:my\s+|the\s+|our\s+|your\s+)?(telegram|discord|slack|whatsapp|email)",
    re.IGNORECASE,
)

# Read one clause at a time. Keep a placeholder for quotations so that
# removing a subject cannot turn reported speech into an imperative.
_QUOTES = {'"': '"', "'": "'", "‘": "’", "“": "”", "«": "»", "`": "`", "~~~": "~~~", "```": "```"}


def _unquoted(text: str) -> str:
    end = ""
    out = []
    start = 0
    for mark in re.finditer(r"""~~~|```|[`"“”«»‘]|(?<!\w)['’]|['’](?!\w)""", text):
        if end:
            if mark[0] == end:
                # Keep a quoted filename's extension for the existing format
                # rule without reading any part of its name as an order.
                name = text[start:mark.start()]
                if re.fullmatch(r"[\w .()/-]+\.(?:pdf|docx|xlsx|pptx|py|sh)", name, re.I):
                    out.append("." + name.rsplit(".", 1)[1] + " ")
                end = ""
                start = mark.end()
        elif mark[0] in _QUOTES:
            end = _QUOTES[mark[0]]
            out.extend((text[start:mark.start()], " _ "))
            start = mark.end()
    if not end:
        out.append(text[start:])
    return "".join(out)


_BOUNDARY = re.compile(
    r"([,،;؛!?؟\n…]|[.](?!\w)| [—–-] |\b(?:and|then|but|instead|و|ثم|وبعدين|بعدين|لكن|ولكن|بل|بس)\b)"
)
_REPORTED = re.compile(r"\b(?:said|says|told me|wrote|reads|قال|قالت|قلت|يقول|مكتوب)(?: لي)?$")
_LEAD = re.compile(
    r"(?:hi(?: there)?|hey|hello|good (?:morning|afternoon|evening)|kazma|thanks|ok(?:ay)?|please|kindly"
    r"|just|only|also|now|first|next|finally|(?:don'?t|do not) forget to|do|(?:can|could|would|will) you(?: mind| be able to)?"
    r"|i(?:'d like| would like| need| want) you to|i'd appreciate it if you could"
    r"|when you can|if possible"
    r"|السلام عليكم|صباح الخير|مساء الخير|هلا(?: والله)?|مرحبا|اهلا|(?:يا )?كاظمه|لو سمحتي?|من فضلك|رجاءا?"
    r"|الحين|يلا|اول شي|فضلا|(?P<address>لا تنسي?(?: ان)?|(?:هل )?(?:يمكنك|بامكانك|تستطيع|ممكن|تقدر(?:ين)?|ابيك|ابيج"
    r"|ابي|بغيتك|ابغي|اريدك|اريد منك|احتاجك|ودي|ياريت|يا ليت|ارجو منك)(?: ان| انك)?)) "
)
_SECOND_PERSON = {
    "تشغل": "شغل", "تنفذ": "نفذ", "تنظم": "نظم", "تنقل": "انقل", "تحذف": "احذف", "تنسخ": "انسخ",
    "ترتب": "رتب", "تحلل": "حلل", "تقارن": "قارن", "ترسم": "ارسم", "تذكرني": "ذكرني",
    "تسوي": "سوي", "تكتب": "اكتب", "تجهز": "جهز", "تحضر": "حضر", "تعمل": "اعمل", "تنشي": "انشي",
    "تستخدم": "استخدم", "تحول": "حول", "تصدر": "صدر", "تحط": "حط", "تضبط": "اضبط",
    "تذكير": "حط تذكير", "تبحث": "ابحث", "تشغيل": "شغل", "تنفيذ": "نفذ", "حذف": "احذف",
    "انشاء": "انشي", "تحليل": "حلل", "استخدام": "استخدم",
}
_GERUNDS = {
    "running": "run", "executing": "execute", "deleting": "delete", "renaming": "rename",
    "moving": "move", "copying": "copy", "analyzing": "analyze", "analysing": "analyse",
    "creating": "create", "making": "make", "drafting": "draft", "generating": "generate",
    "preparing": "prepare", "reminding": "remind", "setting": "set", "using": "use",
}


def _request(clause: str) -> str:
    """Only an imperative, or a verb addressed to the assistant, can match."""
    pos = 0
    indirect = gerund = False
    while lead := _LEAD.match(clause, pos):
        indirect |= bool(lead["address"])
        gerund |= lead[0].endswith(" mind ")
        pos = lead.end()
    verb, space, rest = clause[pos:].partition(" ")
    if indirect:
        verb = _SECOND_PERSON.get(verb, verb)
    if gerund:
        verb = _GERUNDS.get(verb, verb)
    return verb + space + rest


# A bare conjunction carries a reported subject or a refusal forward.
_JOINED_VERBS = frozenset(
    "ذكرني شغل نفذ نظم انقل احذف انسخ رتب اعد حلل قارن ارسم اكتب جهز سو سوي استخدم انشي ابحث".split()
)
_ORDER = re.compile(
    r"(?:run|execute|eval|organi[sz]e|move|copy|delete|rename|archive|analy[sz]e|chart|visuali[sz]e"
    r"|read|check|(?:deep )?research|investigate|find|use|dispatch|send|open|review|summari[sz]e"
    r"|redact|ingest|index|remind|set|schedule|look up|ابحث|اقرا|افتح|ارسل|لخص)\b"
)


def _separate_order(match: re.Match[str]) -> str:
    prefix, verb = closed_word(match[0], _JOINED_VERBS)
    if prefix in ("و", "ف") and match[0] == prefix + verb:
        return " و " + verb
    return match[0]


def _clauses(text: str) -> list[str]:
    from kazma_core.safety.prompt_fence import outside_fences

    body = _unquoted(outside_fences(_asking_part(text)))
    # Fold after preserving line breaks. A greeting or a sentence of
    # background before the request does not change its subject.
    body = fold_for_search(body.replace("\n", "؛")).replace("’", "'")
    if not body.isascii():
        body = re.sub(r"\w+", _separate_order, body)
    clauses: list[str] = []
    join = ""
    reported = ordered = False
    for piece in _BOUNDARY.split(body):
        if _BOUNDARY.fullmatch(piece):
            join = piece
            continue
        part = piece.strip()
        if not part:
            continue
        if join in (",", "،", "؛") and reported:
            continue
        if join in ("and", "و", "then", "ثم") and clauses and not ordered:
            continue
        if join in (",", "،") and clauses and _LEAD.fullmatch(clauses[-1] + " "):
            part = clauses.pop() + " " + part
        clause = _request(part)
        reported = bool(_REPORTED.search(clause))
        ordered = bool(_ORDER.match(clause) or _GENERATE_VERBS.match(clause)
                       or clause.partition(" ")[0] in _JOINED_VERBS)
        clauses.append(clause)
    return clauses


_SWARM_RE = re.compile(
    r"^(?:/swarm|swarm (?:it|this)|delegate to (?:workers|agents)|fan[. ]?out"
    r"|(?:use|start|launch|run|dispatch|deploy|spin up|activate|create|ask|have|split|assign)"
    r" .*\b(?:swarm|multi[- ]?agents?|parallel workers)"
    r"|(?:استخدم|شغل|فعل|استعن|وزع|اطلق|استعمل|كلف) .*\b(?:السرب|سرب|جواق|بعده وكلاء|عده وكلاء))\b"
)
_CODE_EXEC_RE = re.compile(
    r"^(?:run|execute|eval)\b.*(?:\b(?:script|code|file)|\.(?:py|sh))\b"
    r"|^(?:شغلي?|نفذي?) .*\b(?:الكود|هالكود|الكودات|البرنامج|الامر|الاوامر|الملف|السكري?بت|الشفره|النص البرمجي"
    r"|كود|برنامج|امر|ملف|سكري?بت|شفره|بايثون|python|script|code|py|sh)\b"
)
_FILE_MGMT_RE = re.compile(
    r"^(?:organi[sz]e|move|copy|delete|rename|archive)\b.*\b(?:files?|folders?)\b"
    r"|^(?:نظم|انقل|احذف|انسخ|رتب|اعد تسميه|غير اسم|ارشف)ي? .*\b(?:الملفات|الملف|ملفات|ملف|ملفا"
    r"|هالملف|هالملفات|ملفاتي|المجلدات|المجلد|مجلد|مجلدات|النسخه)\b"
)
_ANALYSIS_RE = re.compile(
    r"^(?:analy[sz]e|chart|visuali[sz]e|(?:give|show|calculate) (?:me )?statistics)\b"
    r".*\b(?:data(?:set)?|csv|xlsx|numbers|results?)\b"
    r"|^(?:حللي?|قارني?) .+"
    r"|^(?:make|draw|create|show|generate|give) (?:me )?(?:a )?(?:chart|graph|statistics)\b"
    r"|^(?:ارسم|اعرض|اعمل|سوي?|عطني) (?:لي )?(?:الرسم البياني|رسما? بيانيا?|احصاييات)\b"
    r"|^ارسم .*\b(?:البيانات|الارقام|النتايج)\b"
)
_DOC_INTEL_RE = re.compile(r"^(?:ingest|index this (?:document|pdf)|redact)\b")
_LIBRARY_RE = re.compile(r"\b(?:document search|document library)\b|/documents|/docs", re.IGNORECASE)

# A question word introduces the thing to recall. A time inside that
# question belongs to the past event, even when it looks like a booking.
_RECALL_ASK_RE = re.compile(
    r"^(?:(?:about|of) )?(?:what|who|whom|whose|where|when|which|how|why|whether|if"
    r"|شنو|وش|ايش|اش|شو|ماذا|ما|مين|من|منو|وين|اين|كيف|شلون|ليش|لماذا|هل|اي|متي|كم|اسم|اسمي)\b"
)
_BOOKING_TIME_RE = re.compile(
    r"\b(?:tomorrow|tonight|later|every (?:day|week|month|morning|evening|night)|daily|weekly"
    r"|next (?:week|month|year)|(?:next |on )?(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
    r"|in (?:\d{1,3}|an?|one|two|three|half an) ?(?:min(?:ute)?s?|hours?|days?|weeks?)"
    r"|at (?:\d{1,2}(?::\d{2})?|noon|midnight)|\d{1,2}(?::\d{2})? ?(?:am|pm)"
    r"|بكره|باجر|غدا?|الليله|الساعه ?\d{1,2}|كل يوم|الاسبوع الجاي|الصبح|المسا|المساء"
    r"|بعد (?:\d+|ساعه|ساعتين|شوي|يوم|يومين|اسبوع|دقيقه|دقايق|نص|ربع ساعه)"
    r"|(?:يوم )?(?:الاحد|الاثنين|الثلاثاء|الاربعاء|الخميس|الجمعه|السبت)|الشهر القادم)\b"
)
_SET_REMINDER = re.compile(
    r"^(?:(?:schedule|set(?: up)?|create|make|add) (?:me )?(?:a )?reminder|schedule a task"
    r"|(?:حط|اضبط|ضع|سوي?|اعمل|انشي|جدول) (?:لي )?(?:تذكير|تذكيرا|تنبيه))\b"
)


def _books_a_reminder(text: str) -> bool:
    """An explicit booking, a time, or a task whose time we need to ask for."""
    if _SET_REMINDER.match(text):
        return True
    ask = re.match(r"^(?:remind me (?:again )?|ذكرني (?:مره ثانيه )?)", text)
    if not ask:
        return False
    tail = text[ask.end():]
    if _RECALL_ASK_RE.match(tail):
        return False
    if re.match(r"to \w", tail):
        return True
    if re.search(r"\b(?:yesterday|last|ago|was|were|did|امس|الماضي|اللي فات|كان|كنا)\b", tail):
        return False
    # In Arabic the first-person action follows directly ("ذكرني أتصل").
    # A noun with its article or a preposition needs an actual booking time.
    if re.match(r"(?:ان )?ا(?!ل)\w{2,}\b", tail):
        return True
    if re.match(r"(?:about|of) .*\b(?:i|we|you|they|he|she)\b", tail):
        return False
    return bool(_BOOKING_TIME_RE.search(tail))


#: Words that say "a document" without naming its format: a format named
#: anywhere in the message wins over them ("مستند PDF" is a PDF; in English
#: the format comes first, in Arabic it follows the noun).
_GENERIC_DOCUMENT_TOKENS = frozenset({"مستند", "المستند", "وثيقه", "الوثيقه"})


def _format_of(token: str) -> str:
    if re.fullmatch(r"بي ?دي ?اف", token):
        return "pdf"
    return _FORMAT_MAP.get(token, "")


def _extract_format(text: str) -> str:
    generic = ""
    for m in _FORMAT_TOKENS.finditer(text):
        token = m.group(0).lower().strip()
        if token in ("مستندا", "وثيقها"):
            token = token[:-1]
        found = _format_of(token)
        if not found:
            continue
        if token not in _GENERIC_DOCUMENT_TOKENS:
            return found
        generic = generic or found
    return generic


def _extract_delivery(clauses: list[str]) -> str:
    for clause in clauses:
        if match := _SEND_TO_RE.match(clause):
            return match[1]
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


def detect_acts(
    text: str,
    attachments: list[dict] | None = None,
) -> tuple[IntentAct, ...]:
    """Multi-label act detection. Returns all matching acts, no first-match-wins."""
    t = (text or "").strip()
    if not t:
        return (IntentAct(kind=ActKind.GENERAL, confidence=NO_MATCH),)

    acts: list[IntentAct] = []
    clauses = _clauses(t)
    generation = [c for c in clauses if _GENERATE_VERBS.match(c) and not _OTHER_OUTPUT.match(c)]
    has_doc_att, att_fmt = _has_document_attachment(attachments)
    fmt = _extract_format(" ".join(generation)) or att_fmt
    # "Don't just read this PDF, create a new one" refers to the source.
    if not fmt and any(re.match(r"\w+ (?:a new one|another one)\b", c) for c in generation):
        fmt = _extract_format(" ".join(clauses))
    generic_file = any(re.match(
        r"(?:(?:make|create|prepare|generate) (?:me )?(?:a|the) (?:file|document)"
        r"|(?:سوي?|انشي|اعمل|جهز) (?:لي )?(?:الملف|ملف))\b", c,
    ) for c in generation)
    if generation and (fmt or has_doc_att or generic_file):
        slots: dict[str, Any] = {}
        if fmt or has_doc_att:
            slots["format"] = fmt or "pdf"
        if deliver := _extract_delivery(clauses):
            slots["deliver_to"] = deliver
        if not has_doc_att and len(t) > 60:
            slots["inline_content"] = True
        acts.append(IntentAct(kind=ActKind.DOCUMENT_GENERATE, confidence=HIGH_PRECISION, slots=slots))

    # ── research / research_deep (delegate to research_policy) ──────
    try:
        from kazma_core.agent.research_policy import (
            extract_topic_hint,
            has_extractable_topic,
            is_deep_research_intent,
            is_research_intent,
        )

        deep = is_deep_research_intent(t)
        if deep and has_extractable_topic(t):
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
        elif deep or (is_research_intent(t) and any(_RESEARCH_ORDER.match(c) for c in clauses)):
            acts.append(IntentAct(
                kind=ActKind.RESEARCH,
                confidence=0.70,
            ))
    except ImportError:
        logger.debug("[intent_heuristics] research_policy not available")

    # ── swarm ────────────────────────────────────────────────────────
    if any(_SWARM_RE.match(c) for c in clauses):
        acts.append(IntentAct(kind=ActKind.SWARM, confidence=0.80))

    # ── code_exec ────────────────────────────────────────────────────
    if any(_CODE_EXEC_RE.match(c) for c in clauses):
        acts.append(IntentAct(kind=ActKind.CODE_EXEC, confidence=0.70))

    # ── file_mgmt ────────────────────────────────────────────────────
    rename = any(re.match(r"(?:rename (?:it|them)|اعد تسميته|غير اسمه)\b", c) for c in clauses)
    if any(_FILE_MGMT_RE.match(c) for c in clauses) or (
        rename and any(re.search(r"\b(?:files?|الملف|الملفات)\b", c) for c in clauses)
    ):
        acts.append(IntentAct(kind=ActKind.FILE_MGMT, confidence=0.70))

    # ── analysis ─────────────────────────────────────────────────────
    if any(_ANALYSIS_RE.match(c) for c in clauses):
        acts.append(IntentAct(kind=ActKind.ANALYSIS, confidence=0.70))

    # ── document_intel ───────────────────────────────────────────────
    # "My uploaded document", "الملف اللي رفعته": the one copy of that
    # decision (documents.chat_reach), so the plan note names document_read.
    from kazma_core.documents.chat_reach import names_my_documents

    if (any(_DOC_INTEL_RE.match(c) for c in clauses) or _LIBRARY_RE.search(t) or names_my_documents(t)) and not (
        generation and fmt
    ):
        acts.append(IntentAct(kind=ActKind.DOCUMENT_INTEL, confidence=0.70))

    # ── remind ───────────────────────────────────────────────────────
    if any(_books_a_reminder(c) for c in clauses):
        acts.append(IntentAct(kind=ActKind.REMIND, confidence=0.70))

    if not acts:
        return (IntentAct(kind=ActKind.GENERAL, confidence=NO_MATCH),)

    return tuple(acts)
