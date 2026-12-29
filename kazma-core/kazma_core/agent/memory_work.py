"""Read memory work requests using search-normalized words."""

from __future__ import annotations

import re

__all__ = ["memory_work"]

# A memory task needs a request at the head of the turn. A word in the
# payload, a reported request or a second verb under a refusal cannot start one.
_STORE_HEADING = re.compile(r"(?:memor(?:y|ies)|(?:ال)?ذاكره)\s*[:–—-]\s*\S")
_OPENING = re.compile(
    r"(?:(?:please|now|kindly|من فضلك|لو سمحت|رجاء|زين)[,،]? ){0,2}"
    r"(?:(?:can you|could you|would you|i want you to|i need you to|ممكن|ابيك|ابي منك|اريدك ان|تقدر) )?"
    r"(?:please )?"
)
_ACCESS_CONTEXT = re.compile(
    r"^(?:i have (?:a |the )?(?:github )?(?:token|pat)|"
    r"(?:زين )?(?:انا )?(?:حافظ|عندي) (?:ال )?(?:pat |توكن )?(?:توكن |pat )?(?:لل)?(?:جيت هب|غيت هب|github))"
    r"[.,،]? "
)
_NEXT_STEP = re.compile(
    r"[,،;؛] *(?:(?:and|then|ثم|وبعدها) )?|[.!] | (?:and then|and|then|ثم|وبعدها|بعدين|وبعدين) "
    r"| و(?=احفظ|تحفظ|خزن|قارن|تقارن|ادمج|نظف)"
)
# Match a direct object followed immediately by the destination. A later
# mention of memory can contrast with where the user actually wants a save.
_SAVE = re.compile(
    r"(?:save|store|put|add|write|ingest|persist) "
    r"(?:(?:it|them|this|that|these|those|…|what is new|(?:the|my|our|your) (?:new )?[\w.-]+"
    r"|(?:(?:this|these|new) )?(?:address|facts?|files?|notes?|info|details|results?)) )?"
    r"(?:to|into|in) (?:(?:the|my|your) )?(?:[\w.-]+ )?"
    r"(?:memor(?:y|ies)|(?:memory )?graph)\b(?! of\b)"
    r"|remember (?:this|that|the following|my|i)\b|remember:"
    r"|تذكري? (?:هذا|هذه|ذلك|هذي|هال\w+)\b"
    r"|احفظي? (?:هذا|هذه|ذلك|هذي)[!:.]?$"
    r"|(?:تذكري?|احفظي?) (?:ان|اني)\b|تذكري? (?:اسمي|رقمي|عنواني)\b"
    r"|(?:احفظ|سجل|خزن|ضع|اضف|اكتب)(?:ها|هم|ه|ي)? (?:او تحف[ظض] )?"
    r"(?:(?:هذا|هذه|ذلك|…|\w+ي|(?:(?:هذا|هذه) )?ال\w+(?: الجديد)?) )?"
    r"(?:بال|في ال|لل|الي ال)ذاكره\b"
)
_CLEAN = re.compile(
    r"(?:merge|align|restructure|clean ?up|clean|delete|remove|organize|organise) "
    r"(?:(?:my|the|these|those|all|duplicate|duplicated|related|two|old|junk|memory) ){0,4}"
    r"(?:entit(?:y|ies)|beliefs?|graph|nodes?|memory junk|memory garbage)\b"
    r"|(?:ادمج|نظف|رتب|نظم|احذف|ازل) (?:الذاكره من |تكرار |هذه |هذين )?"
    r"(?:ال)?(?:كيانات|كيانين|عقد|رسم البياني|جراف|معتقدات)\b"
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


def _request_steps(words: str, *, graph_context: bool) -> set[str]:
    """Read coordinated instructions only after an explicit first action."""
    opening = _OPENING.match(words)
    assert opening is not None
    request = words[opening.end():]
    directed = bool(opening.end())
    # A conjunction inside a title or example does not join two requests.
    request = re.sub(
        r"(?<!\w)(?:'[^']+'|\"[^\"]+\"|«[^«»]+»|“[^“”]+”|‘[^‘’]+’|`[^`]+`)", "…", request
    )
    if re.search(r"[,،.!] (?:just kidding|امزح)[.!]*$", request):
        return set()
    first = re.split(r"[.!:]", request, maxsplit=1)[0]
    if "?" in first or "؟" in first:
        if not directed or first.startswith(("remember ", "تذكر ")):
            return set()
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
            part = re.sub(r"^ت(قرا|حفظ|دمج)(?=(?:ها|هم|ه)?\b)", r"ا\1", part)
            part = re.sub(r"^ت(قارن|حلل|نظف)\b", r"\1", part)
        if _SAVE.match(part):
            steps.add("store")
        elif _CLEAN.match(part) or (
            graph_context and re.match(r"(?:clean|delete|remove) (?:junk|duplicates)\b", part)
        ):
            steps.add("cleanup")
        elif _READ.match(part):
            steps.add("read")
        elif _COMPARE.match(part):
            steps.add("compare")
        elif _RESEARCH.match(part):
            steps.add("research")
        elif part in {"read this", "read it", "اقرا هذا", "اقرا هذه"}:
            # Reading the supplied paste is part of saving it.
            continue
        else:
            break
    return steps


def memory_work(text: str, *, bulk: bool) -> tuple[str, bool]:
    """Focused turn mode and whether the request actually includes a save."""
    from kazma_core.documents.arabic import fold_for_search
    from kazma_core.memory.own_words import own_words

    t = (text or "").strip()
    head = t[:800].replace("\r\n", "\n")
    if bulk and (
        _STORE_HEADING.match(fold_for_search(head))
        # Short initials, mixed case or a digit (KCA, ShipX, project2).
        or re.match(r"(?:[A-Z]{2,3}|[\w.-]{0,38}(?:[a-z][A-Z]|\d)[\w.-]{0,38}) [Mm]emory:\s*\S", head)
    ):
        return "store", True

    # Do not search pasted material for its own instructions.
    passage = own_words(head.split("\n\n", 1)[0], questions=True)
    # Folding collapses whitespace. Keep the boundary between instructions.
    words = fold_for_search(passage.replace("\n", "; "))
    if not words:
        return "", False
    # Allow a document introduction, a graph complaint with a specific
    # requested alignment, or a speaker addressing Kazma after giving context.
    words = re.sub(r"^here(?: is|'s) the (?:doc|document|text), ", "", words)
    words = _ACCESS_CONTEXT.sub("", words)
    graph_context = words.startswith(("entities ", "the graph ", "the entities "))
    if graph_context:
        words = words.partition(". ")[2] or words
        if re.search(r"\bi want (?:the |my )?\w+ (?:parts )?aligned [^?؟]{1,80}\bentities\b", words):
            return "cleanup", False
    steps = _request_steps(words, graph_context=graph_context)
    if len(steps) > 1 or "research" in steps:
        return "multi_part", "store" in steps
    if "cleanup" in steps:
        return "cleanup", False
    if "store" in steps:
        return "store", True
    return "", False
