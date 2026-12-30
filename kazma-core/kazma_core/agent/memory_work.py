"""Read memory work requests using search-normalized words."""

from __future__ import annotations

import re

__all__ = ["memory_work"]

#: "Memory: 32 GB" heads a pasted specification or log.
_SIZE = r"(?![\d.,]+ ?(?:%|[KMGTkmgt]i?[Bb]\b|جيجا|قيقا|غيغا|ميجا|تيرا))"
_STORE_HEADING = re.compile(r"(?:memor(?:y|ies)|(?:ال)?ذاكره)\s*[:–—-]\s*" + _SIZE + r"\S")
_OPENING = re.compile(
    r"(?:(?:and|then|ثم|وبعدها|now|ok|okay|hey|hi(?: there)?|hello|also|kazma|good (?:morning|afternoon|evening)|"
    r"thanks|thank you|yes|yeah|yep|sure|alright|great|perfect|يا|كاظمه|زين|السلام عليكم|مرحبا|هلا|اهلا|صباح الخير|"
    r"مساء الخير|شكرا|نعم|اي|ايوه|تمام|طيب|اوكي|ممتاز) ){0,4}"
    r"(?P<ask>(?:(?:please|kindly|من فضلك|لو سمحتي?|رجاء|can you|could you|would you|will you|"
    r"i want you to|i need you to|i'd like you to|ممكن|ابيك|ابيج|ابي منك|اريدك ان|ارجو ان|هل يمكنك(?: ان)?|تقدر(?:ين)?) ){0,3})"
)
_ACCESS_CONTEXT = re.compile(
    r"^(?:i have (?:a |the )?(?:github )?(?:token|pat)|"
    r"(?:زين )?(?:انا )?(?:حافظ|عندي) (?:ال )?(?:pat |توكن )?(?:توكن |pat )?(?:لل)?(?:جيت هب|غيت هب|github))[.,،]? "
)
#: A job on a text, then a save that names memory: own_words takes all after the job for the text.
_TEXT_JOB = re.compile(
    r"^((?:please|can you|could you|ممكن|من فضلك|لو سمحتي?)[,،]? )?"
    r"(?![^:\n]{0,60}\b(?:code|function|script|program|كود|برنامج)\b)"
    r"(?:summari[sz]e|translate|proofread|rewrite|shorten|correct|fix|reply|respond|answer|write|draft|"
    r"ت?(?:لخص|ترجم|صحح|دقق|كتب)(?:ي|ين)?|اكتبي?|ردي?) (?:[^:\n\"“«']|(?<=\w)'(?=\w)){1,200}?"
    r"(?:[.!,،]? (?:and then|and|then|also|ثم|وبعدين|بعدين) |[.!] | و)(?=(?:also |then )?"
    r"(?:save|store|add|put|(?:احفظ|تحفظ|خزن|تخزن|سجل|تسجل|\wضف|تضيف|ضيف|حط|تحط)(?:ي|ين)?(?:ه|ها)?)\b[^:\n]{0,80}(?:memory|ذاكر))", re.I)
_NEXT_STEP = re.compile(r" (?:and then|and|then|ثم|وبعدها|بعدين|وبعدين) | و(?=احفظ|تحفظ|خزن|قارن|تقارن|ادمج|نظف)")
_SAVE = re.compile(r"(?:save|store|put|add|write|ingest|persist|(?:احفظ|سجل|خزن|ضع|حط|اضي?ف|ضيف|اكتب)ي?(?:ها|هم|ه)?) ")
_PLACE = re.compile(
    r"\b(?:to|into|in) (?:(?:the|my|your) )?(?:(?!(?:phone|device|computer|laptop|camera|internal|external|shared|gpu)\b)[\w.-]+ )?"
    r"memor(?:y|ies)\b(?! (?:of|card|stick|album|book)\b)"
    r"|\b(?:بال|في ال|لل|الي ال|في |الي |ب|ل)ذاكر(?:ه|تك|تج|تي)\b"
    r"(?! (?:الهاتف|الجهاز|الكاميرا|الجوال|التلفون|الموبايل|الكمبيوتر|اللابتوب|الفلاش|التخزين|الداخليه|الخارجيه)\b)"
)
#: A text or a program to write, and what a program holds, are no note for Kazma.
_OTHER_WORK = re.compile(
    r"(?:write|add|put) (?:me )?(?:an?|some) (?:[\w.+#-]+ ){0,3}?"
    r"(?:function|class|script|program|method|code|story|essay|article|poem|paragraph|section|slide|chapter)"
    r"(?! (?:to|in|into) (?:(?:my|your|the) )?memor) (?:that|which|to|in|for|about|on|of|with|how)\b"
    r"|\w+ (?:the|all|each|every|an?) (?:[\w.+#-]+ ){0,3}?(?:buffers?|caches?|rows|arrays?|dicts?|bytes)(?= (?:in|to|into) memory\b)"
    r"|[^.!?؟:]{1,80} in memory,? (?:instead of|rather than|not (?:on|in)) (?:the |a )?(?:redis|disk|database|db|sqlite|postgres)\b"
    r"|(?:اكتب|اضف|اضيف|ضيف)ي? (?:لي )?(?:(?:داله|سكربت|كود|برنامج|كلاس) (?:بايثون )?[تي](?:حفظ|خزن)"
    r"|(?:مقال|مقاله|قصه|فقره|شريحه|موضوع) عن\b)"
    r"|[^.!?؟:]{1,80} الذاكره بدل(?:ا من)? (?:ريديس|القرص|الديسك|قاعده)\b"
)
_CONTRAST = re.compile(r"[.!?؟:]|\b(?:not|instead|but|don't|و?ليس|و?لا|مو|بدلا?)\b")
_CLEAN = re.compile(
    r"(?:merge|align|restructure|clean ?up|clean|delete|remove|organize|organise) "
    r"(?:(?:my|your|the|these|those|all|duplicate|duplicated|related|two|old|junk|memory) ){0,4}"
    r"(?:entit(?:y|ies)|beliefs?|memory junk|memory garbage|nodes? (?:in|from) (?:the |my |your )?graph|(?P<graph>graph|nodes?))\b"
    r"|(?:ادمج|نظف|رتب|نظم|احذف|ازل)ي? (?:الذاكره من |تكرار |هذه |هذين )?"
    r"(?:ال)?(?:كيانات|كيانين|معتقدات|(?P<contract>عقد)|(?P<chart>رسم البياني|جراف))\b"
)
_READ = re.compile(
    r"(?:read|fetch|clone|pull|review) [^:!?؟]{0,80}\b(?:github|repos?|repositor(?:y|ies)|projects?|resume|cv|emails?)\b"
    r"|(?:اقرا|راجع|اجلب) [^:!?؟]{0,80}\b(?:ال)?(?:مشاريع|مشروع|مستودعات|مستودع|جيت هب|غيت هب|سيرتي|ايميل)(?:ي|نا)?\b"
)
_COMPARE = re.compile(r"(?:compare|analy[sz]e|قارن|حلل)(?:ها|هم)?\b")
_RESEARCH = re.compile(
    r"(?:do|conduct) deep research (?:on|into) .{0,60}\b(?:jobs?|career|hiring)\b"
    r"|(?:ابحث بعمق|اجر بحثا معمقا) .{0,60}\b(?:ال)?(?:وظايف|عمل|توظيف)\b"
)


def _saves(part: str) -> bool:
    from kazma_core.memory.remember_request import is_remember_request

    # احفظ can also mean saving a file. تذكر can mean "she mentions".
    action = _SAVE.match(part)
    if re.match(r"تذكر (?:المقاله|الرساله|الدراسه|الصحيفه) ان\b", part):
        return False
    if action and _OTHER_WORK.match(part):
        return False
    if action and not re.match(r"احفظي? (?:(?:هذا|هذه|ذلك|هذي)[!:.]?$|(?:ان|اني)\b)|حطي? (?:في |ب)بالك\b", part):
        place = _PLACE.search(_CONTRAST.split(part[action.end():], 1)[0])
        return place is not None and place.start() <= 80
    lead, colon, _ = part.partition(":")
    return is_remember_request(lead + colon)


def _cleans(part: str) -> bool:
    match = _CLEAN.match(part)
    if not match or not match.lastgroup:
        return bool(match)
    return bool(re.search(r"\bmemory\b|ذاكر(?:ه|تك|تج)\b", part)) or (
        match.lastgroup != "contract" and not part[match.end():].strip(".!") and
        part.startswith(("merge ", "align ", "restructure ", "clean", "ادمج", "نظف")))


def _request_steps(words: str, *, graph_context: bool, later: bool, letter: bool = False) -> set[str]:
    """A comma may end an aside. A conjunction needs a preceding action."""
    from kazma_core.memory import own_words as own

    # A reminder in a later paragraph may belong to a pasted message.
    if later and not (_PLACE.search(words) or _CLEAN.search(words) or own.speaks_in_first_person(words)
                      or own.THAT_I_AR.intersection(re.findall(r"\w+", words))
                      or re.search(r"\b(?:remember|تذكري?|احفظي?) (?:this|that|it|هذا|هذه|هذي|ذلك)[.!]?$", words)):
        return set()
    if letter and not _PLACE.search(words):
        return set()
    steps: set[str] = set()
    directed = False
    for clause in re.split(r"[,،] *", words):
        opening = _OPENING.match(clause + " ")
        assert opening is not None
        directed |= bool(opening["ask"])
        request = clause[opening.end():]
        if request.endswith(("?", "؟")) and not directed:
            return set()
        parts = _NEXT_STEP.split(request.rstrip("?؟"))
        for i, part in enumerate(parts):
            part = part.removeprefix("please ")
            if not part:
                continue
            # Two verbs sharing a single object, as in "read and compare my repos".
            if part in {"read", "اقرا"} and i + 1 < len(parts) and _COMPARE.match(parts[i + 1]):
                part += " " + parts[i + 1]
            if directed:
                # Gulf "ابيك تقرأ ... وتحفظ ..." uses second-person verbs.
                part = re.sub(r"^ت(قرا|حفظ|دمج)(?:ين)?(?=(?:ها|هم|ه)?\b)", r"ا\1", part)
                part = re.sub(r"^ت(قارن|حلل|نظف|تذكر)(?:ين)?\b", r"\1", part)
                part = re.sub(r"^حفظ ", "احفظ ", part)
            if _saves(part):
                steps.add("store")
            elif _cleans(part) or (graph_context and re.match(r"(?:clean|delete|remove) (?:junk|duplicates)\b", part)):
                steps.add("cleanup")
            elif _READ.match(part):
                steps.add("read")
            elif _COMPARE.match(part):
                steps.add("compare")
            elif _RESEARCH.match(part):
                steps.add("research")
            elif re.match(r"(?:read|check|open|اقرا|راجع|افتح) \w", part):
                continue
            else:
                tokens = re.findall(r"[\w']+", request)
                if (steps or not tokens or tokens[0] in own.WRITE_VERBS_EN or tokens[0] in own.WRITE_VERBS_AR
                        or not (own.REPORTING_EN | own.REPORTING_AR).isdisjoint(tokens[-2:])):
                    return steps
                break
    return steps


def memory_work(text: str, *, bulk: bool) -> tuple[str, bool]:
    """Focused turn mode and whether the request actually includes a save."""
    from kazma_core.documents.arabic import fold_for_search
    from kazma_core.memory.forget_request import is_forget_request
    from kazma_core.memory.own_words import own_words

    head = (text or "").strip()[:800].replace("\r\n", "\n")
    if bulk and (
        _STORE_HEADING.match(fold_for_search(head))
        # Short initials, mixed case or a digit (KCA, ShipX, project2).
        or re.match(r"(?:[A-Z]{2,3}|[\w.-]{0,38}(?:[a-z][A-Z]|\d)[\w.-]{0,38}) [Mm]emory:\s*" + _SIZE + r"\S", head)
    ):
        return "store", True

    # A coordinated command has no summary payload between its verbs.
    head = _TEXT_JOB.sub(lambda job: job[1] or "", head)
    passage = own_words(re.split(r"(?<=:)\n", head, 1)[0], questions=True)
    # Mask titles before splitting sentences or coordinated requests.
    words = re.sub(
        r"(?<!\w)(?:'[^']+'|\"[^\"]+\"|«[^«»]+»|“[^“”]+”|‘[^‘’]+’|`[^`]+`)", "quoted",
        fold_for_search(passage.replace("\n", "; ")),
    ).replace("’", "'")
    if re.search(r"[,،.!] (?!لا امزح)(?:(?:oh|actually|sorry|no|wait|لحظه|لا)[,،.]? )*(?:just kidding|don't|never ?mind|forget it|actually no|لا[,،]? خلاص|امزح|انساه|انسي الموضوع)[.!]*$", words):
        return "", False
    words = _ACCESS_CONTEXT.sub("", words)
    graph_context = words.startswith(("entities ", "the graph ", "the entities "))
    if graph_context and re.search(r"\bi want (?:the |my )?\w+ (?:parts )?aligned [^?؟]{1,80}\bentities\b", words):
        return "cleanup", False
    steps: set[str] = set()
    first, _, rest = words.partition("; ; ")
    letter = bool(re.fullmatch(r"(?:hi|hello|dear|هلا|مرحبا|عزيزي|عزيزتي) \w+[,،]", first)
                  and not _OPENING.fullmatch(first[:-1] + " ")) or bool(re.search(
        r"(?:^|[.!?؟;؛] ?)(?:(?:please|can you|could you|ممكن|لو سمحتي?) )?(?:reply to|respond to|(?:write|draft) (?:a )?(?:polite )?reply|"
        r"ردي? علي|اكتبي? رد)\b|\b(?:(?:think of|review) this (?:message|email)|رايك (?:بهالرساله|بالرساله|في الرساله))\b", words))
    for later, block in ((False, first), (True, rest)):
        for sentence in re.split(r"(?<=[.!?؟]) |[;؛] *", block):
            if re.fullmatch(r"(?:(?:my|your|the) memory graph is messy, (?:please )?clean it up|"
                            r"there are duplicate entities in the graph, (?:please )?merge them)[.!]?", sentence):
                steps.add("cleanup")
            steps.update(_request_steps(sentence, graph_context=graph_context, later=later, letter=later and letter))
            if sentence and "store" in steps and is_forget_request(sentence):
                steps.remove("store")
    if len(steps) > 1 or "research" in steps:
        return "multi_part", "store" in steps
    if "cleanup" in steps:
        return "cleanup", False
    return ("store", True) if "store" in steps else ("", False)
