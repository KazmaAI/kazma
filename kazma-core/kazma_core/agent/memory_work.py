"""Read memory work requests using search-normalized words."""

from __future__ import annotations

import re

__all__ = ["memory_work"]

_STORE_HEADING = re.compile(r"(?:memor(?:y|ies)|(?:ال)?ذاكره)\s*[:–—-]\s*\S")
_OPENING = re.compile(
    r"(?:(?:now|ok|okay|hey|hi|hello|also|kazma|يا|كاظمه|كاظما|زين)[,،]? ){0,4}"
    r"(?P<ask>(?:(?:please|kindly|من فضلك|لو سمحتي?|رجاء|can you|could you|would you|will you|"
    r"i want you to|i need you to|i'd like you to|ممكن|ابيك|ابيج|ابي منك|اريدك ان|ارجو ان|هل يمكنك ان|تقدر(?:ين)?)[,،]? ){0,3})"
)
_ACCESS_CONTEXT = re.compile(
    r"^(?:i have (?:a |the )?(?:github )?(?:token|pat)|"
    r"(?:زين )?(?:انا )?(?:حافظ|عندي) (?:ال )?(?:pat |توكن )?(?:توكن |pat )?(?:لل)?(?:جيت هب|غيت هب|github))"
    r"[.,،]? "
)
_NEXT_STEP = re.compile(
    r"[,،] *(?:(?:and|then|ثم|وبعدها) )?| (?:and then|and|then|ثم|وبعدها|بعدين|وبعدين) "
    r"| و(?=احفظ|تحفظ|خزن|قارن|تقارن|ادمج|نظف)"
)
_SAVE = re.compile(r"(?:save|store|put|add|write|ingest|persist|(?:احفظ|سجل|خزن|ضع|اضف|اكتب)ي?(?:ها|هم|ه)?) ")
_PLACE = re.compile(
    r"\b(?:to|into|in) (?:(?:the|my|your) )?(?:[\w.-]+ )?memor(?:y|ies)\b(?! (?:of|card|stick|album|book)\b)"
    r"|\b(?:بال|في ال|لل|الي ال|في |الي |ب|ل)ذاكر(?:ه|تك|تج|تي)\b(?! (?:الهاتف|الجهاز|الكاميرا)\b)"
)
_CONTRAST = re.compile(r"[.!?؟:]|\b(?:not|instead|but|don't|و?ليس|و?لا|مو|بدلا?)\b")
_CLEAN = re.compile(
    r"(?:merge|align|restructure|clean ?up|clean|delete|remove|organize|organise) "
    r"(?:(?:my|your|the|these|those|all|duplicate|duplicated|related|two|old|junk|memory) ){0,4}"
    r"(?:entit(?:y|ies)|beliefs?|memory junk|memory garbage|(?P<graph>graph|nodes?))\b"
    r"|(?:ادمج|نظف|رتب|نظم|احذف|ازل)ي? (?:الذاكره من |تكرار |هذه |هذين )?"
    r"(?:ال)?(?:كيانات|كيانين|معتقدات|(?P<contract>عقد)|(?P<chart>رسم البياني|جراف))\b"
)
_READ = re.compile(
    r"(?:read|fetch|clone|pull|review) [^:!?؟]{0,80}\b(?:github|repos?|repositor(?:y|ies)|projects?|resume|cv|emails?)\b"
    r"|(?:اقرا|راجع|اجلب) [^:!?؟]{0,80}\b(?:ال)?"
    r"(?:مشاريع|مشروع|مستودعات|مستودع|جيت هب|غيت هب|سيرتي|ايميل)(?:ي|نا)?\b"
)
_COMPARE = re.compile(r"(?:compare|analy[sz]e|قارن|حلل)(?:ها|هم)?\b")
_RESEARCH = re.compile(
    r"(?:do|conduct) deep research (?:on|into) .{0,60}\b(?:jobs?|career|hiring)\b"
    r"|(?:ابحث بعمق|اجر بحثا معمقا) .{0,60}\b(?:ال)?(?:وظايف|عمل|توظيف)\b"
)


def _saves(part: str) -> bool:
    from kazma_core.memory.remember_request import is_remember_request

    # احفظ can also mean saving a file. Require a memory destination for
    # save verbs unless the object is a bare demonstrative or a statement.
    action = _SAVE.match(part)
    if action and not re.match(r"احفظي? (?:(?:هذا|هذه|ذلك|هذي)[!:.]?$|(?:ان|اني)\b)", part):
        target = _CONTRAST.split(part[action.end():], 1)[0]
        place = _PLACE.search(target)
        return place is not None and place.start() <= 80
    lead, colon, _ = part.partition(":")
    return is_remember_request(lead + colon)


def _cleans(part: str) -> bool:
    match = _CLEAN.match(part)
    if not match or not match.lastgroup:
        return bool(match)
    if match.lastgroup != "contract" and part.startswith(("merge ", "align ", "restructure ", "clean", "ادمج", "نظف")):
        return True
    return bool(re.search(r"\bmemory\b|ذاكر(?:ه|تك|تج)\b", part))


def _request_steps(words: str, *, graph_context: bool) -> set[str]:
    """Read coordinated instructions only after an explicit first action."""
    opening = _OPENING.match(words)
    assert opening is not None
    request = words[opening.end():]
    directed = bool(opening["ask"])
    if request.endswith(("?", "؟")):
        if not directed:
            return set()
        request = request[:-1]
    steps: set[str] = set()
    parts = _NEXT_STEP.split(request)
    for i, part in enumerate(parts):
        part = part.strip().removeprefix("then ").removeprefix("please ")
        if not part:
            continue
        if i and not directed and ("?" in part or "؟" in part):
            break
        # Two verbs sharing a single object, as in "read and compare my repos".
        if part in {"read", "اقرا"} and i + 1 < len(parts) and _COMPARE.match(parts[i + 1]):
            part += " " + parts[i + 1]
        if directed:
            # Gulf "ابيك تقرأ ... وتحفظ ..." uses second-person verbs.
            part = re.sub(r"^ت(قرا|حفظ|دمج)(?:ين)?(?=(?:ها|هم|ه)?\b)", r"ا\1", part)
            part = re.sub(r"^ت(قارن|حلل|نظف)\b", r"\1", part)
        if _saves(part):
            steps.add("store")
        elif _cleans(part) or (
            graph_context and re.match(r"(?:clean|delete|remove) (?:junk|duplicates)\b", part)
        ):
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
            break
    return steps


def memory_work(text: str, *, bulk: bool) -> tuple[str, bool]:
    """Focused turn mode and whether the request actually includes a save."""
    from kazma_core.documents.arabic import fold_for_search
    from kazma_core.memory.forget_request import is_forget_request
    from kazma_core.memory.own_words import own_words

    t = (text or "").strip()
    head = t[:800].replace("\r\n", "\n")
    if bulk and (
        _STORE_HEADING.match(fold_for_search(head))
        # Short initials, mixed case or a digit (KCA, ShipX, project2).
        or re.match(r"(?:[A-Z]{2,3}|[\w.-]{0,38}(?:[a-z][A-Z]|\d)[\w.-]{0,38}) [Mm]emory:\s*\S", head)
    ):
        return "store", True

    # A coordinated command has no summary payload between its verbs.
    head = re.sub(r"^(?:summari[sz]e this and |لخص هذا و)(?=save |احفظ)", "", head, flags=re.I)
    passage = own_words(re.split(r"(?<=:)\n", head, 1)[0], questions=True)
    # Mask titles before splitting sentences or coordinated requests.
    words = re.sub(
        r"(?<!\w)(?:'[^']+'|\"[^\"]+\"|«[^«»]+»|“[^“”]+”|‘[^‘’]+’|`[^`]+`)", "quoted",
        fold_for_search(passage.replace("\n", "; ")),
    ).replace("’", "'")
    if re.search(r"[,،.!] (?:just kidding|امزح)[.!]*$", words):
        return "", False
    words = re.sub(r"^here(?: is|'s) the (?:doc|document|text), ", "", words)
    words = _ACCESS_CONTEXT.sub("", words)
    graph_context = words.startswith(("entities ", "the graph ", "the entities "))
    if graph_context and re.search(r"\bi want (?:the |my )?\w+ (?:parts )?aligned [^?؟]{1,80}\bentities\b", words):
        return "cleanup", False
    steps: set[str] = set()
    for sentence in re.split(r"(?<=[.!?؟]) |[;؛] *", words):
        if re.match(r"(?:my|your|the) memory graph is messy, (?:please )?clean it up[.!]?$", sentence):
            steps.add("cleanup")
        steps.update(_request_steps(sentence, graph_context=graph_context))
        if "store" in steps and is_forget_request(sentence):
            steps.remove("store")
    if len(steps) > 1 or "research" in steps:
        return "multi_part", "store" in steps
    if "cleanup" in steps:
        return "cleanup", False
    if "store" in steps:
        return "store", True
    return "", False
