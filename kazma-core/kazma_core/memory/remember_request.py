"""Is the user asking Kazma to remember something? In English or in Arabic.

A turn that says "remember this" goes straight to the recall tier
(``dual_write.episode_row``) and counts as a durable cue for fact extraction
(``belief_extractor.is_filler_turn``); a ``memory_store`` note is the user's
own (``user_explicit``) only when the user's words ask for it
(``provenance.agent_write_source``). Both read only English phrases until
2026-09-27 (plan W4): "تذكر أن اجتماعي يوم الثلاثاء" was treated like small
talk.

Arabic is compared folded (``documents.arabic.fold_for_search``: harakat,
hamza forms, taa marbuta and alef maqsura do not matter) and as whole words,
with an optional "and"/"so" prefix: "تذكرة" (a ticket) is not "تذكر".

**A request opens its clause** (2026-12). "تذكر" is also "you remember" and
"she mentions", "احفظ" also "I memorise", "لا تنسى" also "she does not
forget", and "remember" "I remember": "هل تذكر ذلك الفيلم؟", "المقالة تذكر
أن ..." and "I remember that day" were requests to remember, so a note the
model wrote from them was the user's own statement. A phrase asks only where
it opens its clause -- the text's start or after a stop, a comma, a colon or
a line, with nothing before it but a greeting, an "and", a "please" or a way
to ask ("can you", "لو سمحت") -- and a clause it opens that ends in a
question mark asks only after a way to ask ("Can you remember that ...?";
"Remember that film?" and "تذكر ذاك الفيلم؟" recall). The same rule in both
languages; the common requests it missed are heard: "ما تنسى إن ...",
"تذكّري أن ...", "حط ببالك", "سجّل:", "دوّن عندك:", "Remember I'm ...",
"Keep in mind ...".
"""

from __future__ import annotations

import re

from kazma_core.memory.own_words import THAT_I_AR, _sentences, own_words
from kazma_core.product_knowledge import FOLDED_NAME_INPUTS

__all__ = ["asks_to_remember", "is_remember_request", "statement_text"]

#: English requests, lower-cased, as whole words. "remember" takes what
#: follows it ("Remember I'm allergic to nuts", "remember: ..."), but not a
#: task or a recollection ("remember to call", "remember when we ...").
_ENGLISH = (
    r"remember(?=\s*[:,]|\s+(?!(?:to|when|how|what|who|where|why|if|whether)\b)[\w\"'“])",
    r"don't forget",
    r"do not forget",
    r"dont forget",
    r"never forget(?=\s*:|\s+(?:that\s+)?(?:i|i'm|my|we|our)\b)",
    r"note that",
    r"keep in mind",
    r"bear in mind",
    r"make a note",
)
#: Arabic requests, folded: "remember" (also feminine), "keep / save",
#: "don't forget" (MSA and Gulf), "note it down" (with "for you" or a colon),
#: "keep it in mind".
_ARABIC = (
    "تذكر", "تذكري",
    "احفظ", "احفظي",
    "لا تنس", "لا تنسي", "ما تنس", "ما تنسي",
    "لا تنسين", r"ما تنسين(?=\s*:|\s+(?:ان|اني|انني|اننا)\b)", "ما تنساش", "ما تنسيش",
    "سجل عندك", "سجلي عندك", "دون عندك", "دوني عندك",
    r"سجل(?=\s*:)", r"سجلي(?=\s*:)", r"دون(?=\s*:)", r"دوني(?=\s*:)",
    "خلك فاكر", "خليك فاكر", "خلك فاكره", "خليك فاكره",
    "خل في بالك", "خله في بالك", "خلها في بالك", "خلي في بالك", "حط في بالك", "حطي في بالك",
    "خل ببالك", "خله ببالك", "خلها ببالك", "خلي ببالك", "حط ببالك", "حطي ببالك",
    "خذ في بالك",
)

#: What may stand before a request in its clause: a greeting, an "and", a
#: "please", the assistant's name (lower-cased / folded).
_ENGLISH_OPENERS = frozenset({
    "please", "pls", "plz", "and", "so", "also", "oh", "ok", "okay", "hey", "hi", "hello", "just", "now",
    "btw", "kazma", "yes", "yeah", "sure", "alright", "but", "then", "oh,",
})
_ARABIC_OPENERS = frozenset({
    "و", "ف", "طيب", "اوكي", "اوك", "تمام", "زين", "بس", "عاد", *FOLDED_NAME_INPUTS, "يا", "تكفي", "تكفين", "بليز", "رجاء",
    "رجاءا", "ارجوك", "ارجوكي", "ارجو", "مرحبا", "هلا", "اهلا", "ايضا", "كمان", "وكمان", "بعد",
})
#: A way to ask: the request is one in a question too ("Can you remember
#: that my meeting is Tuesday?", "ممكن تحفظ رقمي؟").
_ENGLISH_ASKING = (
    "can you", "could you", "would you", "will you", "can u", "could u", "would you please",
    "i want you to", "i need you to", "i'd like you to", "i would like you to", "make sure you",
    "make sure to", "please can you", "please could you",
)
_ARABIC_ASKING = (
    "لو سمحت", "لو سمحتي", "من فضلك", "اذا سمحت", "اذا ممكن", "ممكن", "تقدر", "تقدرين", "ابيك", "ابغاك",
    "اريدك ان", "ارجو ان",
)

_ENGLISH_RE = re.compile(r"(?<![\w'])(?:" + "|".join(_ENGLISH) + r")(?![\w'])")
#: "ممكن تتذكر أني ساكن ...؟" asks to remember; "تتذكر اسم المطعم؟" asks what is remembered.
_DIRECTED = r"(?P<directed>تتذكر(?:ين)?(?=\s*:|\s+(?:ان|اني|انني|اننا)\b))"
_ARABIC_RE = re.compile(r"(?<!\w)[وف]?(?:" + "|".join(_ARABIC) + "|" + _DIRECTED + r")(?!\w)")

#: Where a clause starts, and ends.
_CLAUSE_START = re.compile(r"[.!?؟;:\n,،؛()\"“”«»\-–—]")
_CLAUSE_END = re.compile(r"[.!?؟;:\n,،؛]")


def is_remember_request(text: str | None) -> bool:
    """True when the user's own words in *text* ask Kazma to remember
    something: never a "remember" inside an attached document, a quote or a
    text the user asked Kazma to translate (``memory.own_words``)."""
    return asks_to_remember(own_words(text))


def asks_to_remember(text: str | None, *, heading: bool = False) -> bool:
    """Whether *text*, as it stands, asks Kazma to remember something.
    With *heading*, allow a greeting and a polite request ending at a colon.
    ``own_words`` asks it of the words before a quote ("remember this:
    "..."": the quote is then the user's own statement); everything else
    asks :func:`is_remember_request`."""
    if not text:
        return False
    return _request(text, heading=heading) is not None


def _request(text: str, *, heading: bool = False) -> tuple[int, re.Match[str], bool] | None:
    if heading:
        text = text.replace(",", " ").replace("،", " ")
    lowered = " ".join(text.strip().lower().replace("’", "'").split())
    if found := _asks(lowered, _ENGLISH_RE, _ENGLISH_OPENERS, _ENGLISH_ASKING, heading):
        return found
    from kazma_core.documents.arabic import fold_for_search

    return _asks(" ".join(fold_for_search(text).split()), _ARABIC_RE, _ARABIC_OPENERS, _ARABIC_ASKING, heading)


def _asks(text: str, phrases: re.Pattern[str], openers: frozenset[str], asking: tuple[str, ...],
          heading: bool = False) -> tuple[int, re.Match[str], bool] | None:
    """The clause start, request and whether it has an explicit asking form."""
    start = scanned = 0
    for found in phrases.finditer(text):
        for mark in _CLAUSE_START.finditer(text, scanned, found.start()):
            start = mark.end()
        # A second phrase in the same clause cannot open it.
        previous, scanned = scanned, found.end()
        if start < previous:
            continue
        if heading and (start or text[found.end():].strip() not in {
            ":", "this:", "this please:", "هذا:", "هذا لو سمحت:", "هذا لو سمحتي:", "هذا من فضلك:",
        }):
            continue
        lead = text[start:found.start()].split()
        asked = _opens(lead, openers, asking)
        if asked is None or (found.lastgroup == "directed" and not asked):
            continue
        end = _CLAUSE_END.search(text, found.end())
        if end is not None and end.group() in "?؟" and not asked:
            continue  # a question about remembering: "Remember that film?"
        return start, found, asked
    return None


_DREAM = re.compile(r"(?:i (?:dreamt|dreamed)|(?:انا )?(?:حلمت|احلم))\b")
#: One request, two statements: "تذكر أن اسمي عمر وأني ساكن في صلالة".
#: Never "وإن" or "وان" before a verb: "and if".
_AND_THAT_AR = re.compile(r"(?<=\s)و(?:[أإا]ن[\u064b-\u0652]*(ن?ي)[\u064b-\u0652]*(?=\s)|أن[\u064b-\u0652]*\s+(?=[\u0621-\u064a]))")
_WORD = re.compile(r"""[^\s.!?؟;:,،؛()"“”«»–—-]+""")


def statement_text(text: str) -> str:
    """Read each request's object as a statement, after the outside-text cut.

    Keep the original wording for values. Only the request can lose its
    negation or question mark, never a denial or question in its object.
    """
    return "".join(_statement(sentence) for sentence in _sentences(text))


def _statement(sentence: str) -> str:
    from kazma_core.documents.arabic import fold_for_search

    request = _request(sentence)
    if not request:
        return sentence
    # Locate the same words before folding (marks and spaces change offsets).
    # Where they can't be told apart for certain, nothing is cut: a word too
    # many would take the "not" of the statement along.
    start, found, asked = request
    words = list(_WORD.finditer(sentence))
    first = len(_WORD.findall(found.string[:start]))
    count = len(_WORD.findall(found.string[:found.end()]))
    if len(words) != len(_WORD.findall(found.string)) or not first < count <= len(words):
        return sentence
    cut = sentence[words[first].start():words[count - 1].end()]
    if found.string[start:found.end()].split() not in (
            cut.lower().replace("’", "'").split(), fold_for_search(cut).split()):
        return sentence
    prefix = sentence[:words[first].start()]
    rest = sentence[words[count - 1].end():].lstrip(" \t,،:")
    # Keep a colon label intact unless the whole heading asks to remember.
    # Otherwise "Remember this: ..." becomes someone else's line ("this:").
    # A colon in a later clause is the statement's own: "أني أسكن في صلالة، وعنواني: قطعة 4".
    that = fold_for_search(rest.split(maxsplit=1)[0]) in THAT_I_AR | {"ان", "that"} if rest.strip() else False
    if ":" in rest and not (that and _CLAUSE_END.search(rest.partition(":")[0])):
        label, _, body = sentence[words[first].start():].partition(":")
        if not asks_to_remember(label + ":", heading=True):
            return sentence
        rest = body.lstrip()
    if not rest.strip() or rest.lower().startswith(('"', "'", "«", "“", "to ")):
        # A task ("to call Ali") states nothing, and own_words has already
        # admitted a personal quote under this heading.
        return sentence
    if rest.rstrip().endswith(("?", "؟")):
        rest = rest.rstrip()[:-1]
        if not asked or _CLAUSE_END.search(rest):
            return sentence
        rest += "."
    head = rest.split(maxsplit=1)
    word = fold_for_search(head[0])
    if len(head) == 2 and word in THAT_I_AR | {"ان", "that"}:
        rest = head[1]
        if word in THAT_I_AR:
            rest = ("نحن " if word == "اننا" else "أنا ") + rest
        rest = _AND_THAT_AR.sub(lambda that: "وأنا" if that[1] else "و", rest)
    clause = fold_for_search(rest)
    if _DREAM.match(clause):
        return prefix + "\n"
    # The exposed clause can itself begin an "if", a report or a text job.
    return prefix + (own_words(rest) or "\n") + ("\n" if sentence.endswith("\n") else "")


def _opens(lead: list[str], openers: frozenset[str], asking: tuple[str, ...]) -> bool | None:
    """None when *lead* -- the words before a phrase in its clause -- is
    more than openers; else whether a way to ask is among them."""
    asked = False
    at = 0
    while at < len(lead):
        for way in asking:
            words = way.split()
            if lead[at:at + len(words)] == words:
                at += len(words)
                asked = True
                break
        else:
            word = lead[at].strip(",")
            if word not in openers:
                if at > 0 and lead[at - 1] == "يا":
                    at += 1  # a name called: "يا كاظمه حط ببالك"
                    continue
                return None
            at += 1
    return asked
