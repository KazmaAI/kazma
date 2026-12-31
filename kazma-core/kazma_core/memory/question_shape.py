"""What shape a question has, read with no model (framework audit F9, part F).

Two shapes change what recall must do:

* **A follow-up** (:func:`is_follow_up`): "And what does she teach?", "Where
  is her practice?", "ووين يشتغل؟", "Yes, book it for Saturday at 10." What
  it is about is in the message before it. Recall searched it as typed, so
  "And her sister?" found nothing (``graph_supervisor`` passed the raw
  text). :func:`standalone_query` reads it with the user's message before
  it (decision 14: the rewrite with no model first; a model rewrite and a
  reranker are measured later, as options). The same test finds a stored
  turn that is a follow-up, so recall can show it beside the turn it
  follows (``recall._with_neighbours``): stored as typed, its vector is made
  from "Yes, book it for Saturday at 10." and no question reaches it.
* **A request for every memory** (:func:`asks_for_all`): "How many long runs
  did I do? List them all", "List every note", "كم مرة", "عطني كل". Recall
  showed at most five facts and five turns, so a count or a list could not be
  answered from it (F9); such a question gets a longer, compact list, and
  ``memory_list`` lists the rest.
* **A count or a total** (:func:`asks_how_many`): "How many art events did I
  go to?", "What did I spend in total?", "كم فعالية فنية رحت؟", "كم المجموع؟".
  Each answer is one instance of what the question names, usually past the
  start of its conversation, so the block cuts a count's possibly related
  lines around the question's words (C5 22b). It is no list by this reading
  alone (:func:`asks_for_all` reads lists as before).

Linear patterns only: bounded alternations of fixed words.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, NamedTuple

from kazma_core.memory.limits import FOLLOW_UP_EARLIER_CHARS

__all__ = ["asks_about_time", "asks_order_or_span", "order_parts", "asks_for_all", "asks_how_many", "asks_what_someone_said", "asks_what_was_said", "earlier_user_texts",
           "is_follow_up", "standalone_query", "turns_in_context"]

#: Acknowledgements and "so" can introduce a new subject. Look past them
#: for a continuation, including a question with its subject omitted.
_LEAD_IN_EN = re.compile(
    r"^\W*(?:so|yes|yeah|yep|yup|no|nope|ok|okay|sure|fine|alright|right|great|perfect)\b\W*",
    re.IGNORECASE,
)
_ELLIPSIS_EN = re.compile(
    r"(?:(?:what|who|when|where|why|how)(?: else| next| much| long| far| not)?|which one)\W*",
    re.IGNORECASE,
)
_OPENERS_EN = re.compile(
    r"^\W*(?:and|but|also|then|or|what about|how about|what else|go ahead|do it|please do)\b",
    re.IGNORECASE,
)
#: Folded. "وش" alone is a question word, as "شنو" is.
_LEAD_IN_AR = re.compile(
    r"^\W*(?:طيب|زين|اوكي|اوك|ايوه|اي نعم|نعم|لا|يعني|عيل|اجل|تمام|ماشي|يلا|اكيد|ممتاز)\b\W*"
)
_OPENERS_AR = re.compile(
    r"^\W*(?:خلاص|بعدين|لكن|كمان|ايضا|ثم|او|ماذا عن)(?=\s|$|[؟?.,،!])"
)
#: The words "and" or "so" opens a follow-up with, written onto them
#: ("ووين", "فوين", "ومتى", "فكم", "وبعدين", "فطيب"), as "And where ...?"
#: and "So when ...?" open one: read by the one prefix reader
#: (``query_terms.closed_word``; 2026-12: "فوين" and "فمتى" were none).
#: Folded.
_ELLIPSIS_AR = frozenset("وين شنو اي متي كم منو ليش شلون كيف ايش شو اين ماذا لماذا".split())
_GOES_ON_FROM_AR = _ELLIPSIS_AR | frozenset("هل بعدين بعد طيب زين خلاص لا يعني عيل تمام اوكي نعم".split())
_FIRST_WORD = re.compile(r"^\W*(\w+)")
#: "والسعر؟", "وفي الصيف؟": "and" before "the" or a preposition. "والله" is an oath.
_AND_THE_AR = re.compile(r"\W*(?:وب?ال(?!له\b)|(?:وفي|ومن|وعن|وعلي|ومع|وبدون)\b)")
_VERB_ALONE_AR = re.compile(r"[يت]\w{2,}(?<!ا)")
_AT_A_PLACE_OR_TIME = r"(?= (?:in|at|on|by|outside|today|tonight|tomorrow|now|this|next|during)\b)"
#: A last word that leaves its thing out: "hard to live in", "what day is it on?".
_STRANDED = r"(?:in|on|with|for|from|at|to)\W*$"
#: What "it", "there" and "that" say without pointing at anything: the
#: weather, the time, "it is hard to ...", "there is a ...", "I hope that
#: we ...". Taken out before the words that point back are looked for. What
#: a dish, a room or an event can be too points back unless the message goes
#: on: "Is it hot in Doha?" and "Is it safe to eat raw eggs?" are complete,
#: "Is it hot?", "Is it safe to eat?", "Is there a pool?" are not.
_NOT_POINTING_EN = re.compile(
    r"\b(?:what (?:time|day|date|month|year) (?:is it(?! " + _STRANDED + r")|was it(?= when\b))|how (?:is|was) it that|"
    r"(?:it(?:['’]s| is| was| will(?: be)?)?|(?:is|was|will|does|did) it)(?: be| been| going to| get| still)* "
    r"(?:rain(?:ing|s)?|snow(?:ing|s)?|windy|humid|sunny|cloudy|(?:hot|cold|warm|dark)" + _AT_A_PLACE_OR_TIME + ")|"
    r"how (?:hot|cold|warm|humid) (?:is|was|does|did|will) it(?: get)?" + _AT_A_PLACE_OR_TIME + "|"
    r"(?:it(?:['’]s| is| was)|(?:is|was|would) it)(?: be| ok| too| so| very| still| really)* "
    r"(?!(?:close|near|next|similar|due|up|ready|going|able|open|sent|sold|given|meant|(?!allowed|permitted)\w+ed) )"
    r"\w+ (?:to \w+(?= (?!" + _STRANDED + r")\w)|(?:if|that) \w+)|"
    r"it(?:['’]s| is) (?:my|your|his|her|our) (?:birthday|anniversary|turn)|"
    r"(?:is|are|was|were|will|has|have|had)(?:n['’]t| not)? there(?= (?!now\b|yet\b|today\b|too\b)\w)"
    r"(?! (?:(?:a|an|any) )?(?!in |on |at )\w+(?: (?!left|today|tonight|tomorrow|now|yet)\w+)?\W*$)|"
    r"there(?:['’]s| is| are| was| were| will| has| have| might| may| must| can)|"
    r"(?:say|says|said|think|thinks|thought|hope|hopes|know|knows|knew|believe|believes|feel|feels|hear|heard|see|"
    r"mean|means|sure|afraid|glad|happy|sad|so|told \w+|tell \w+|show|shows|remember|notice|noticed) that (?=\w+ \w)|"
    r"that (?=(?:i|we|you|he|she|they) ))",
    re.IGNORECASE,
)
#: A word that points back at something said before.
_ANAPHOR_WORDS_EN = re.compile(
    r"\b(?:she|her|hers|he|him|his|it|its|they|them|their|theirs|that|those|this one|the first one|the second one|"
    r"the other one|there)\b",
    re.IGNORECASE,
)
#: After "yes" or "no": a piece of an answer ("with extra cheese"), not a message of its own.
_PIECE_EN = re.compile(r"(?:with|without|for|in|on|at|by|from|to|after|before|not|the \w+ one)\b", re.IGNORECASE)
_PIECE_AR = re.compile(r"(?:مع|بدون|من غير|في|علي|قبل|بعد|يوم)\b|(?:ال\w+(?: ال\w+)?\W*$)")
#: Arabic's, folded: the pronouns, "this" and "that", "the first one", and
#: "her", "him", "them" after a preposition ("لها", "عنه", "معهم"), as
#: English "for her", "about him". Read behind "and" or "so" ("وهي",
#: "فهو", "والثاني") by the one prefix reader.
_ANAPHOR_WORDS_AR = frozenset(("هو", "هي", "هم", "هذا", "هذي", "هذه", "ذاك", "ذيك", "هناك", "الاول", "الثاني",
                               "الثانيه", "لها", "له", "لهم", "عنها", "عنه", "عنهم", "معها", "معه", "معهم",
                               "منها", "منه", "منهم", "فيها", "فيهم", "عليها", "عليه", "عليهم", "عندها", "عنده",
                               "عندهم", "معاها", "معاه", "معاهم", "بها", "اليها", "اليه", "وياها", "وياه"))
#: Nouns whose owner identifies a person, event, place or thing. Closed
#: vocabulary because content_terms also accepts unknown fragments. A
#: feminine noun opens its taa before the ending (سياره -> سيارتها).
_OWNED_AR = frozenset("""
اسم لقب عمر ميلاد مولد تاريخ جنسيه اصل بلد مدينه عنوان بيت منزل سكن مكان موقع منطقه
رقم هاتف تلفون جوال موبايل بريد ايميل حساب دوام عمل شغل وظيفه مهنه شركه مكتب راتب معاش
مدرسه جامعه دراسه تخصص سياره لون نوع موديل سعر ثمن قيمه تكلفه حجم وزن طول عدد
وقت موعد يوم مده زواج عرس حفله سفر رحله وصول عوده رجعه حجز فندق خطه مشروع
راي هدف طلب سبب مشكله وضع حال اخبار تفاصيل معني صوره
""".split())
_OWNED_STEMS_AR = frozenset(w[:-1] + "ت" if w.endswith("ه") else w for w in _OWNED_AR)
_THIRD_PERSON_AR = ("هما", "هم", "هن", "ها", "ه")
#: "ثابته", "ساكته": the feminine of a root on "ت", with "ة" typed as "ه".
#: A word with the article takes no ending ("الشوكولاته"; not "التقيته").
_FEMININE_ON_TAA_AR = re.compile(r"[وفبكل]?(?:\wا\wته|ال(?!ت)\w+)")
#: "the book that ...": what follows says it of the noun before.
_WHICH_AR = frozenset(("اللي", "الذي", "التي"))
#: Words that point outside the message, whoever it names.
_POINTERS_AR = frozenset(("هو", "هي", "هذا", "هذي", "هذه", "ذاك", "ذيك", "هناك", "الاول", "الثاني", "الثانيه"))
_ASKS_AR = _ELLIPSIS_AR | {"ما", "من", "شكثر", "وش"}


def _is_a_piece(rest: str) -> bool:
    """Whether what follows "yes" or "no" only answers: "for two people", not
    "after lunch call my sister" or "in May which doctor did I see?"."""
    from kazma_core.memory.query_terms import content_terms

    return bool((_PIECE_EN.match(rest) or _PIECE_AR.match(rest)) and not ends_in_question(rest)
                and len(content_terms(rest)) <= _PIECE_MAX_TERMS)


def _opens_on_ar(folded: str) -> bool:
    """Whether the folded message opens on a word that goes on from the one
    before: :data:`_OPENERS_AR`, or a word of :data:`_GOES_ON_FROM_AR` with
    "and" or "so" written onto it."""
    from kazma_core.memory.query_terms import closed_word

    lead = _LEAD_IN_AR.match(folded)
    rest = folded[lead.end():] if lead else folded
    if _OPENERS_AR.search(rest) or lead and _is_a_piece(rest):
        return True
    first = _FIRST_WORD.match(rest)
    if not first:
        return False
    if _AND_THE_AR.match(rest) and not _names_someone(first[1]):
        return True
    prefix, word = closed_word(first.group(1), _GOES_ON_FROM_AR)
    alone = rest[first.end():].strip(" ؟?.,،!") in ("", "لا")
    if prefix in ("و", "ف"):
        return alone or not _LEAD_IN_AR.fullmatch(word)
    second = _FIRST_WORD.match(rest[first.end():])
    # "متى يفتح؟", "أين تقع؟": the verb alone leaves its subject to the message before.
    verb = bool(second and not rest[first.end() + second.end():].strip(" ؟?.,،!") and _VERB_ALONE_AR.fullmatch(second[1])
                and not _names_someone(second[1]))
    return word in _ELLIPSIS_AR and (alone or verb)


def _has_its_owner(words: list[str], i: int, kind: str) -> bool:
    """Whether the message itself says whose the ending of its word *i* is:
    "وين الكتاب اللي اشتريته؟", "أي مطعم رحته؟", "البنك وين موقعه؟", "نورة كم
    عمرها؟", "شنو قال علي عن رحلته؟". Not "مدير شركته" or "على سعرها": the
    word right before a noun belongs with it. *words* are folded, without
    the lead-in; *kind* is "noun", "verb" or "pronoun" (after a preposition)."""
    for j, word in enumerate(words[:i]):
        if word in _WHICH_AR and j and words[j - 1] not in _ASKS_AR:
            return True
        if word == "عمر" and j and words[j - 1] in _ASKS_AR:  # "كم عمر ...": the age, not Omar
            continue
        name = _names_someone(word) and (word.startswith("ال") or word.endswith("ي") or not _is_a_person_noun(word))
        beside = j + 1 == i and words[i][0] not in "وبل"
        if name and not (j if kind == "pronoun" else beside):
            return True
        topic = name or word.startswith("ال") or word.endswith("ي") and word[:-1] in _OWNED_STEMS_AR
        if topic and not _a_time_or_place(word) and not _ASKS_AR.isdisjoint(words[j + 1:i]):
            return True
    return (kind != "noun" and i > 1 and words[0] == "اي" and words[1] not in ("واحد", "وحده", "شي")
            and not words[i].endswith("هم"))


def _points_back_ar(message: str) -> bool:
    """Read pronouns and attached owners, preserving a written taa marbuta."""
    from kazma_core.memory.clause_subject import _is_person_stem
    from kazma_core.memory.query_terms import closed_word, content_terms, text_words, without_prefix
    from kazma_core.memory.word_search import fold, unmarked

    as_typed = text_words(unmarked(message))
    folded = [fold(w) for w in as_typed]
    asks_age = not {"كم", "جم", "چم", "شكثر", "شنو", "ما"}.isdisjoint(folded)
    opens = 1 if len(folded) > 1 and _LEAD_IN_AR.fullmatch(folded[0]) else 0

    def owned(at: int, kind: str) -> bool:
        return _has_its_owner(folded[opens:], at - opens, kind)

    for i, written in enumerate(as_typed):
        token = folded[i]
        before = folded[i - 1] if i else ""
        prefix, pronoun = closed_word(token, _ANAPHOR_WORDS_AR)
        if pronoun:
            # "ما هي عاصمة ..." uses a copula, "هل هناك ..." asks existence.
            copula = pronoun in ("هو", "هي") and before in ("ما", "من", "شنو", "وش")
            if i + 1 < len(as_typed) and (pronoun == "هناك" or copula):
                continue
            # In a clause, keep independent words like فهم intact.
            if len(as_typed) > 1 and pronoun == "هم" and prefix and content_terms(token):
                continue
            if pronoun not in _POINTERS_AR and owned(i, "pronoun"):
                continue
            return True
        if written.endswith("ة") or not token.endswith(_THIRD_PERSON_AR):
            continue
        ending = next(s for s in _THIRD_PERSON_AR if token.endswith(s))
        for form in (token, without_prefix(token, "وفبل")):
            stem = form[:-len(ending)]
            if ending == "ه":
                # A bare feminine noun can have exactly the same spelling.
                if form in _OWNED_AR or _is_person_stem(form):
                    continue
                if stem == "عمر" and not asks_age:
                    continue
            if stem in _OWNED_STEMS_AR or _is_person_stem(stem) or _is_person_stem(stem[:-1] + "و"):
                if not owned(i, "noun"):
                    return True
        # A verb and its object ("اشتريته", "حطيتها"), or an owned feminine noun ("شنطتها").
        # "شوكولاته" and "بسكوته" end so too: "اته" and "وته" only right after a question word ("متى وفاته؟").
        if (token.endswith(("ته", "تها", "تهم")) and len(token) >= 5 and not _FEMININE_ON_TAA_AR.fullmatch(token)
                and (before in _ASKS_AR or not token.endswith(("اته", "وته"))) and not owned(i, "verb")):
            return True
        # "شنو رأيك فيه؟". "هل فيه مسبح؟" is "is there".
        if token == "فيه" and i and i + 1 == len(as_typed) and not owned(i, "pronoun"):
            return True
    return False


#: A follow-up is short: past this many content words a message says what
#: it is about.
_OPENER_MAX_TERMS = 5
_ANAPHOR_MAX_TERMS = 3
_PIECE_MAX_TERMS = 2
_FOLLOW_UP_MAX_CHARS = 160


def is_follow_up(text: str | None) -> bool:
    """A short continuation or reference to an earlier subject. A polite
    lead-in alone supplies no reference, even on a very short question."""
    from kazma_core.documents.arabic import fold_for_search
    from kazma_core.memory.episode_text import is_small_talk_words
    from kazma_core.memory.query_terms import content_terms

    said = " ".join(str(text or "").split())
    if not said or len(said) > _FOLLOW_UP_MAX_CHARS or is_small_talk_words(said):
        return False
    folded = fold_for_search(said).lower()
    terms = len(content_terms(said))
    if terms > _OPENER_MAX_TERMS:
        return False
    lead = _LEAD_IN_EN.match(said)
    rest = said[lead.end():] if lead else said
    if (_OPENERS_EN.search(rest) or _ELLIPSIS_EN.fullmatch(rest) or lead and _is_a_piece(rest)
            or _opens_on_ar(folded)):
        return True
    if terms > _ANAPHOR_MAX_TERMS and not (lead or _LEAD_IN_AR.match(folded)):
        return False
    return bool(_ANAPHOR_WORDS_EN.search(_NOT_POINTING_EN.sub(" ", said))) or (not said.isascii() and _points_back_ar(said))


#: The question marks a message can end on: English's and Arabic's.
_QUESTION_MARKS = ("?", "؟")


def ends_in_question(text: str | None) -> bool:
    """Whether *text* ends on a question mark, "?" or "؟" (space after it
    aside): "Where did we put the passports?", "وين حطينا الجوازات؟". A
    shared space's turn so ending is shown with another member's answer
    (``recall._answered``)."""
    return str(text or "").rstrip().endswith(_QUESTION_MARKS)


def _bounded(text: str) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= FOLLOW_UP_EARLIER_CHARS else flat[-FOLLOW_UP_EARLIER_CHARS:]


def standalone_query(question: str, earlier: Sequence[str] | None) -> str:
    """*question* as recall should search it: unchanged unless it is a
    follow-up and the user said something before it (*earlier*, oldest
    first); then the user's message before it (and the one before that,
    while those are follow-ups too), then the question. Bounded by
    ``limits.FOLLOW_UP_EARLIER_CHARS`` each."""
    q = str(question or "")
    if not earlier or not is_follow_up(q):
        return q
    from kazma_core.memory.episode_text import is_small_talk_words

    kept: list[str] = []
    for text in reversed([str(t or "") for t in earlier]):
        if not text.strip() or is_small_talk_words(text):
            continue
        kept.append(_bounded(text))
        if not is_follow_up(text) or len(kept) >= 2:
            break
    if not kept:
        return q
    return " ".join([*reversed(kept), q])


#: A count or a total (:func:`asks_how_many`), in each language. "Total"
#: counts as a question's noun ("in total", "the total cost", "what's my
#: total?"), never as an adjective or a verb ("a total eclipse", "I totalled
#: the car"); "altogether", "combined" and "overall" by :data:`_TOTAL_EN`;
#: "the combined" before what it totals ("the combined page count"), never
#: before a word it qualifies ("the combined ticket": the recheck of
#: 7edff6f32).
#: "number of" and "count of" count as what a question asks ("What's the
#: number of books I read?", "the page count of"), not "the phone number
#: of" (the 500 LongMemEval questions, 2026-12-03).
_COUNT_EN = re.compile(
    r"\b(?:how many|(?:what(?:'s| is| was| are| were)|tell me|give me)\s+(?:the\s+|my\s+|our\s+)?(?:total\s+)?"
    r"number of\b|(?:a|the|my|our)\s+(?:\w+\s+)?count of\b|sum of\b|in total\b|totals\b"
    r"|total (?:number|amount|cost|count|spend|spent|price|time|distance|weight|money|value|sum|length|size"
    r"|hours|days|weeks|months|years|of)\b"
    r"|(?:overall|grand)\s+(?:total|cost|amount|spend|spent|price|sum|number|count|bill)\b"
    r"|total\s+(?:\w+\s+)?(?:minutes|hours|miles|kilometres|kilometers|km|steps|laps|pages|calories)\b"
    r"|(?:the|my|our|your|their) total(?=\s*(?:$|[?.!,]|is\b|was\b|came\b|for\b))"
    r"|(?:the|my|our|your|their) combined(?=\s*(?:$|[?.!,]|is\b|was\b|came\b|for\b)|\s+(?:\w+\s+)?(?:total"
    r"|cost|amount|spend|spent|price|time|distance|weight|value|sum|number|count|bill|hours|minutes|miles|days"
    r"|pages|steps)\b))",
    re.IGNORECASE,
)
#: In a question that asks an amount or a count (:data:`_AMOUNT_EN`), of
#: money, time or distance alike: "altogether" anywhere ("How much money
#: did I spend altogether on concerts?"); "in all" but before what it ranges
#: over ("How much did I spend in all?", not "Where did I spend the most in
#: all of 2023?" or "In all my trips, which hotel..."); "overall" attached
#: to the amount, ending the question or opening "how much" ("What did I
#: spend overall?", "Overall, how much did I spend on books?", not "How did
#: I feel overall about my hours?"); "combined" ending it. Elsewhere they
#: are no total ("Is it altogether bad?": the C5 review's Medium, its
#: rechecks' Lows and Medium).
_TOTAL_EN = re.compile(
    r"\b(?:altogether\b|in all\b(?!\s+(?:of|my|the|your|our|their|his|her|these|those|its|this|that)\b)"
    r"|overall(?=\s*(?:$|[?.!])|\W+how (?:much|many|long|far)\b)|combined(?=\s*(?:$|[?.!])))",
    re.IGNORECASE,
)
#: A bare "total" ending an amount question, or before what it totals over
#: ("How long did my trips take total?", "How long did I practice piano
#: total this week?"); never before a noun it qualifies ("What day was the
#: total eclipse?"). A total named by its noun is :data:`_COUNT_EN`'s
#: ("total minutes", "total running miles": the recheck of aa691b366).
_BARE_TOTAL_EN = re.compile(
    r"\b(?:total(?=\s*(?:$|[?.!,])|\s+(?:this|that|in|for|of|last|during|so|across|over|on|at|from|between"
    r"|since|per|altogether)\b))",
    re.IGNORECASE,
)
#: A question that asks an amount: in it a total word counts before, after
#: or around the amount ("How much overall did I spend?", "Combined, how far
#: did I run?", "How much did I spend in all of my trips?": the recheck of
#: 25b85517d), never as a word it qualifies (the recheck of 7edff6f32: "How
#: long was the total eclipse?", "How much is a total station survey?", "How
#: far was the hotel overall from the beach?", "the overall best
#: restaurant" read as totals). Elsewhere, only in :data:`_TOTAL_EN`'s and
#: :data:`_BARE_TOTAL_EN`'s places.
_ASKS_AMOUNT_EN = re.compile(r"\bhow (?:much|many|long|far)\b", re.IGNORECASE)
#: What may follow "total" or "combined" in an amount question: the end, a
#: comma, what it totals over (:data:`_BARE_TOTAL_EN`'s words), or the
#: clause's verb or subject ("How much total did I spend?"); a noun after it
#: is what it qualifies ("the total eclipse").
_TOTAL_FOLLOWS_EN = (r"(?=\s*(?:$|[?.!,])|\s+(?:this|that|in|for|of|last|during|so|across|over|on|at|from"
                     r"|between|since|per|altogether|did|do|does|was|were|is|are|have|has|had|will|would"
                     r"|i|we|you|they|he|she|it|my|our|your|their)\b)")
_TOTAL_WORD_EN = re.compile(
    r"\b(?:altogether\b|in all\b|(?:total|combined)" + _TOTAL_FOLLOWS_EN
    + r"|(?:(?<=how much )|(?<=how many )|(?<=how long )|(?<=how far )|(?<=, ))overall\b"
    r"|overall(?=\s*(?:$|[?.!,])|\W+how (?:much|many|long|far)\b|\s+(?:this|last|during|across|so far)\b))",
    re.IGNORECASE,
)
_AMOUNT_EN = re.compile(
    r"\b(?:how much|how many|how long|how far|spen[dt]|spending|costs?|paid|pay|earn(?:ed)?|owe[ds]?|bills?|price"
    r"|money|budget|hours?|minutes?|days?|times|miles|kilometres|kilometers|weigh(?:t|s|ed)?|purchased|bought"
    r"|sold|saved|raised|donated)\b",
    re.IGNORECASE,
)
#: Folded, as the text is read ("الإجمالي" is "الاجمالي"). "عددهم" and
#: "مجموعها" are its count with whose it is -- not "مجموعه", which is also
#: "مجموعة", a group; "الكلي" is a total after the noun it totals ("المبلغ
#: الكلي", "العدد الكلي"), and is "the kidneys" ("الكلى") alone.
_COUNT_AR = re.compile(
    r"(?:^|\s)(?:[وف]?كم مر(?:ه|ات)|(?:ال|بال)?عدد(?:هم|هن|ها|ه|ي|ك|نا|كم)?"
    r"|(?:ال|بال)?مجموع(?:هم|هن|ها|ي|ك|نا|كم)?|(?:ال|بال)?اجمالي(?:ه)?|اجمالا"
    r"|(?:ال|بال)?(?:عدد|مجموع|مبلغ|حساب|وقت|وزن|سعر|مصروف|دخل|تكلفه|ثمن|طول|مسافه|عمر)\S{0,3}\s+الكلي(?:ه)?)"
    r"(?=\s|$|[؟?.,،!])"
)
#: A frequency after "every" asks how often, one fact, never a list
#: ("What do I drink every morning?"; 2026-12, a model consult's N3): as
#: "how often" is not one.
_EVERY_SPAN_EN = (r"(?:(?:other|few|couple of|\d+|two|three|four|five|six|seven|ten)\s+)?"
                  r"(?:morning|mornings|day|days|night|nights|evening|evenings|afternoon|week|weeks|weekend|"
                  r"weekends|month|months|year|years|hour|hours|monday|tuesday|wednesday|thursday|friday|"
                  r"saturday|sunday|now\s+and\s+then|so\s+often)\b")
_ALL_EN = re.compile(
    r"\b(?:how many|list\b|lists\b|all (?:the(?! time\b)|my|of|your|our|his|her|their|those|these)\b|"
    r"every\s+(?!" + _EVERY_SPAN_EN + r")(?:time|one|single|\w+)|everything|each (?:time|one|of)|all of them|"
    r"all the times)",
    re.IGNORECASE,
)
#: Folded, as the text is read ("قائمة" is "قايمه": ``tests/test_arabic_patterns_folded.py``).
#: "كل خططي" is "all my plans": whose they are is in the word -- any whose
#: (2026-12-12): "كل توصياتك" (your), "كل كتبها" / "كتبهم" (her, their),
#: "كل رحلاتكم", and "his" on a sound plural ("كل رحلاته"), as "all your /
#: his / her / their" ask a list. A bare "ه" is no "his": folded, it is the
#: feminine ending too ("كل عطلة نهاية أسبوع" is "every weekend").
#: "كل مرة" is "every time" and "each time", "كل واحد / وحدة" "each one",
#: "كل شي / شيء" "everything" (never "قبل كل شي": "first of all"), "كل هذي /
#: هذيك" "all these / those", "قوائم" "lists": English read each as a list,
#: Arabic none (``tests/test_recall_every_time.py`` holds a twin for every
#: word of :data:`_ALL_EN`).
#: The same frequencies after "كل" (folded): "كل أسبوع", "كل يوم", "كل صباح",
#: "كل الصبح" ask how often, never for every memory.
_EVERY_SPAN_AR = (r"(?:يوم|اليوم|ايام|اسبوع|الاسبوع|اسبوعين|شهر|الشهر|سنه|السنه|عام|صبح|الصبح|صباح|"
                  r"ليله|الليل|مساء|العصر|ويكند|جمعه|سبت|احد|اثنين|ثلاثاء|اربعاء|خميس|ساعه|شوي|فتره|"
                  r"الوقت)(?=\s|$|[؟?.,،!])")
_ALL_AR = re.compile(
    r"(?:^|\s)(?:كم مره|كل\s+(?!" + _EVERY_SPAN_AR + r")(?:ال|ا)\S+|كل\s+(?!" + _EVERY_SPAN_AR
    + r")(?:\S{3,30}(?:ي|نا|ك|كم|ها|هم)|\S{2,30}اته)|كل\s+(?:مره|واحد|واحده|وحده|هذي|هذه|هاذي|هذول|هذولا|هولاء|تلك|هذيك|ذيك)|"
    r"(?<!قبل\s)كل\s+(?:شي|شيء)|كلها|كلهم|جميع|اذكر لي|اذكرلي|عدد|قوايم|لستات|ليسته|اللسته)"
    r"(?=\s|$|[؟?.,،!])"
)
#: The list words read behind "و" / "ف" and the article by the one prefix
#: reader (``query_terms.closed_words_apart``): "وكل مرة" is "and every
#: time", "القائمة" "the list". "بكل" (with all, "بكل صراحة") and "لكل" (per)
#: keep their preposition: two letters are left.
_ALL_CLOSED_AR = ("كم", "كل", "كلها", "كلهم", "قايمه", "قوايم", "لسته", "اللسته", "ليسته", "لستات")
#: What stands right before the thing asked for (folded): a request, a
#: question word, "for me", a preposition. After one of them "ليست" is the
#: borrowed "list" and "لسته" is no "for six". A word of wanting or making
#: takes a noun, named or not («أبي ليست أفلام»): never "is not".
_WANTS_A_LIST_AR = frozenset((
    "عطني عطنا اعطني اعطنا اعطيني هات هاتي جيب ابي ابغي ابغا اريد احتاج نحتاج اكتب كمل سو سوي"
).split())
_BEFORE_A_LIST_AR = _WANTS_A_LIST_AR | frozenset((
    "لي لنا ورني ورنا وريني اريني اعرض ارسل افتح اقرا اطبع حدث امسح شوف ممكن وين اين شنو ايش وش في من علي عن "
    "الي عندي عندنا عندك"
).split())
#: What stands right after "standing" (folded): nothing, a preposition, a
#: time. A list's own words stand there otherwise («في التلفون قائمة طويلة»).
_AFTER_STANDING_AR = frozenset((
    " من منذ حتي لين في بين بيننا بينهم ضد رغم مع عند عندي عندنا الي بعد وقتها "
    "الان الحين للحين حاليا امس باجر بكره هناك هنا ولا او و لا"
).split(" "))


def _names_a_list_ar(apart: str) -> bool:
    """Whether "ليست", "قايمة" or "لستة" is a list in *apart* (folded, the
    prefixes of ``_ALL_CLOSED_AR`` set apart). Each is an everyday word too:
    "is not" («هذه ليست خطتي»), "standing" («الشركة قائمة منذ سنين») and "for
    six" («طاولة لستة»)."""
    words = re.findall(r"\w+", apart)
    for at, word in enumerate(words):
        if word not in ("ليست", "قايمه", "لسته"):
            continue
        before, after = (words[at - 1] if at else ""), (words[at + 1] if at + 1 < len(words) else "")
        named = after.startswith(("ال", "لل", "بال")) or after.endswith(("ي", "نا")) and len(after) > 3
        if word == "قايمه":
            # "قائمة علي" is "standing on" and "Ali's list": a list where one is asked for.
            if after == "علي":
                standing = before not in _BEFORE_A_LIST_AR and before not in ("", "هل", "ب", "ل", "و")
            else:
                standing = after in _AFTER_STANDING_AR and (
                    before.startswith("ال") and len(before) > 3 or before in ("زالت", "مازالت", "تزال", "كانت"))
            if not standing:
                return True
        elif before in _WANTS_A_LIST_AR or before in _BEFORE_A_LIST_AR and (word == "لسته" or named):
            return True
        elif word == "لسته" and (named or after == "ب"):
            return True
        elif named and not at and (len(words) == 2 or words[2] in ("شنو", "ايش", "وش", "وين", "اين")):
            return True  # «ليست المشتريات» alone or asked about: a sentence with "is not" has a predicate too
    return False
#: "كم", the word after it and the one after that: Arabic asks "how many" as
#: "كم" before a noun ("كم وصفة جربت؟", "how many recipes have I tried?"; "وكم
#: كتاب قريت؟"), and "how much" or "how long" as "كم" before a verb, a
#: measure, an amount or "من الوقت" ("كم صرفت؟", "كم السعر؟", "كم راتبي؟",
#: "كم لي ما رحت؟"). Folded.
#: A question's sentences, then its words (folded). A "كم" clause runs from
#: its "كم" to the next "كم" or its sentence's end (:func:`_kam_clauses`).
_SENTENCE_BREAK = re.compile(r"[؟?.!؛;\n]+")
_AR_WORD = re.compile(r"[^\s؟?.,،!؛;:\"'()\[\]«»]+")
#: "كم" as a word: "and how many", "so how many" too (not "بكم", "for how much").
_KAM_WORDS = frozenset(("كم", "وكم", "فكم"))
#: Gulf spellings of "كم" (Kuwaiti "چم", and "جم" where the keyboard has no
#: "چ"), read as "كم" behind "and" or "so" too ("وچم"): 2026-12, "چم كتاب
#: قريت؟" was no count where "كم كتاب قريت؟" was. "شكثر" and "قد ايش" ask
#: how much, as English "how much" does: no count by themselves either.
_KAM_SPELLINGS = frozenset(("چم", "جم"))
_WORD_RUN = re.compile(r"\w+")


def _kam_spelled(folded: str) -> str:
    """*folded* with each Gulf spelling of "كم" (:data:`_KAM_SPELLINGS`)
    written "كم", its "and" or "so" kept on it ("وچم" is "وكم")."""
    from kazma_core.memory.query_terms import closed_word

    def one(m: re.Match[str]) -> str:
        before, word = closed_word(m.group(0), _KAM_SPELLINGS)
        return before + "كم" if word and before in ("", "و", "ف") else m.group(0)

    return _WORD_RUN.sub(one, folded)
#: Units "كم" + "بال" asks a rate in ("كم بالشهر؟", "كم بالساعة؟"). Another
#: word starting with "بال" is a noun ("كم بالون اشتريت؟") or an adverb read
#: through (the recheck of aa691b366: every "بال" word was a rate).
_KAM_RATE_UNITS = frozenset((
    "شهر", "سنه", "يوم", "اسبوع", "ساعه", "دقيقه", "ثانيه", "كيلو", "كيلومتر", "متر", "ميل", "لتر", "جرام",
    "غرام", "حبه", "نفر", "شخص", "راس", "قطعه", "ليله", "كرتون",
    # Money and shares (the recheck of 25b85517d): "كم بالريال؟", "كم بالمية خصم؟".
    "ريال", "درهم", "دولار", "دينار", "يورو", "جنيه", "ليره", "روبيه", "ميه", "مايه", "نسبه",
))
#: Adverbs "كم" is read through to the word after ("كم بالضبط كتاب قريت؟",
#: "كم تقريبا مره رحت؟").
_KAM_SEE_THROUGH = frozenset(("بالضبط", "بالظبط", "بالتحديد", "بالتقريب", "تقريبا", "تحديدا"))
#: After "كم": not a count -- a measure, an amount or what it costs, a time,
#: "how long" ("كم لي ما رحت"), a pronoun ("كم أنت لطيف"), a comparative.
#: Read with its "ال" and its possessive ending taken off ("كم السعر",
#: "كم عمرك", "كم راتبي": the C5 review's Medium). A past verb is read by
#: its ending, a present one by its prefix (``_kam_is_verb``).
_KAM_NOT_A_COUNT = frozenset((
    "من", "منذ", "كان", "كانت", "كنت", "صار", "صارت", "زاد", "زادت", "نقص", "بقي", "باقي", "ضل", "ظل",
    "مضي", "فات", "استغرق", "استغرقت", "اخذ", "ياخذ", "تاخذ", "يكلف", "تكلف", "كلف", "سعر", "ثمن", "عمر",
    "رقم", "الساعه", "الوقت", "وقت", "مبلغ", "نسبه", "طول", "وزن", "حجم", "مسافه", "درجه", "تكلفه",
    "قيمه", "اسرع", "اكثر", "اقل", "اغلي", "ارخص", "اطول", "اقصر", "اكبر", "اصغر", "ابعد", "اقرب", "احتاج",
    "يحتاج", "تحتاج", "وانا", "وانت", "وهو", "وهي", "واحنا", "ونحن", "انا", "انت", "انتي", "انتم", "احنا",
    "نحن", "هو", "هي", "هم", "لي", "له", "لك", "لها", "لنا", "لهم", "لكم",
    # How long and how far (the recheck): "كم مدة الرحلة؟", "كم يستغرق المشوار؟",
    # "كم تبعد دبي؟".
    "مده", "يستغرق", "تستغرق", "بعد", "يبعد", "تبعد",
    # Money no one counts: what a salary, a balance, a rent comes to.
    "راتب", "معاش", "رصيد", "ايجار", "فلوس", "مصروف", "ميزانيه", "اجره", "اجر", "دخل", "مهر", "عربون",
    # Measures (the recheck of 7edff6f32): "كم حرارة الجو؟", "كم مرتبك؟".
    "مرتب", "حراره", "سرعه", "نتيجه", "معدل", "كميه", "فرق",
))
#: Verbs of how long and how far "كم" asks with no ending to read them by
#: (the recheck of 7edff6f32: "كم نمت أمس؟" counted, while "How long did I
#: sleep yesterday?" did not): a first person's short past, a third
#: person's past, a present. Other verbs are read by their ending or
#: prefix (:func:`_kam_is_verb`); one with neither is a known limit.
_KAM_HOW_LONG_VERBS = frozenset((
    "نمت", "نمنا", "نام", "نامت", "ناموا", "رحت", "رحنا", "راح", "راحت", "راحوا", "جيت", "جينا", "جا", "جات",
    "جوا", "استمر", "استمرت", "استمروا", "دام", "دامت", "مشي", "مشت", "مشوا", "سافر", "سافرت", "سافروا",
    "تبي", "يبي", "ابي", "نبي", "تبون", "يبون", "تبين", "يطول", "تطول", "بيطول", "بتطول", "يدوم", "تدوم",
    "يستمر", "تستمر", "ينام", "تنام", "انام", "يمشي", "تمشي", "امشي", "يسافر", "تسافر", "اسافر",
))
#: "حق" and its owners after "كم": what it costs ("كم حقه؟").
_KAM_PRICE_OF = frozenset(("حق", "حقه", "حقها", "حقي", "حقك", "حقهم", "حقنا", "حقكم"))
#: Words that start with "ال" folded from "أل" -- not the article: "كم ألف
#: شخص" is read as before.
_KAM_NOT_THE_ARTICLE = frozenset(("الف", "الاف", "البوم", "البومات", "الوان", "العاب", "الات", "اله", "الواح"))
#: Money that is counted too: "كم الفاتورة؟" and "كم قسط؟" ask what it comes
#: to, "كم فاتورة دفعت؟" and "كم حساب عندي؟" how many (the word bare, a verb
#: or a holding after it).
_KAM_COUNTABLE_AMOUNTS = frozenset((
    "حساب", "فاتوره", "قسط", "اقساط", "دين", "قرض", "رسم", "رسوم", "ضريبه", "تامين", "اشتراك",
))
#: The possessive endings "كم" reads a measure or an amount through ("عمرك",
#: "عمرهم", "راتبي"), the longest first.
_KAM_OWNERS = ("هم", "هن", "كم", "ها", "نا", "ه", "ي", "ك")
#: A past verb's endings ("كم صرفت", "صرفنا", "صرفوا", "دفعتها",
#: "كلفتني"), on a word at least :data:`_KAM_VERB_LETTERS` long; a noun so
#: ending is "بيت", "وقت", "صوت". A plural noun ends in "ات" ("كم مرات").
#: "ته" is a verb's only on an amount verb ("دفعته"): folded, "نبتة" ends
#: so too.
_KAM_VERB_ENDS = ("ت", "نا", "وا", "تو", "تها", "تني", "ها")
#: A past verb's object endings, read off an amount verb ("دفعته", "صرفتها").
_KAM_OBJECT_ENDS = ("تها", "تهم", "تني", "ته", "تك")
_KAM_VERB_LETTERS = 4
#: Verbs of what something costs, pays or brings, and of how long or how
#: much: bare ("كم دفع أبوي؟") or with a present prefix ("كم أصرف؟", "كم
#: يطلع؟", "كم أحبك").
_KAM_AMOUNT_VERBS = frozenset((
    "صرف", "دفع", "كلف", "طلع", "حط", "حول", "سحب", "خسر", "كسب", "ربح", "وفر", "قبض", "سدد", "شري", "باع",
    "بيع", "جاب", "حب", "ضل", "ظل", "بقي", "قعد", "اعطي", "عطي", "عطا", "اعطا",
))
_KAM_PRESENT = "ايتن"
#: What a verb or a holding says after "كم" and a noun ("كم تيشيرت اشتريت؟",
#: "كم جاكيت عندي؟"): the word before it is the noun counted.
_KAM_HOLDING = frozenset(("عندي", "عندك", "عنده", "عندها", "عندنا", "عندهم", "عندكم", "لدي", "لدينا", "معي",
                          "معاي", "معك", "معنا"))


def _kam_bases(word: str) -> set[str]:
    """*word* and what it is without its "ال" and its possessive ending. A
    noun ending in "ة" writes it "ت" before an owner ("تكلفته", "فاتورتي",
    "ميزانيتي"): the base it is read as ends in "ه", as folded text writes
    "ة" (the recheck's Medium: those read as counts)."""
    bases = {word}
    for prefix in ("بال", "وال", "فال", "ال"):
        if word.startswith(prefix) and len(word) - len(prefix) >= 2:
            bases.add(word[len(prefix):])
            break
    for base in list(bases):
        for owner in _KAM_OWNERS:
            if base.endswith(owner) and len(base) - len(owner) >= 2:
                owned = base[: -len(owner)]
                bases.add(owned)
                if owned.endswith("ت"):
                    bases.add(owned[:-1] + "ه")
                break
    return bases


def _kam_after_is_verb(after: str) -> bool:
    """Whether the word after "كم" and a noun reads as a verb or a holding:
    then that noun is what is counted."""
    return after in _KAM_HOLDING or (len(after) >= 3 and after.endswith(("ت", "نا", "وا", "تو")))


def _kam_is_verb(word: str, after: str) -> bool:
    """Whether *word*, after "كم", is a verb ("كم صرفت؟", "كم أصرف؟", "كم دفع
    أبوي؟"): "how much", not "how many"."""
    if word in _KAM_AMOUNT_VERBS:
        return True
    for end in _KAM_OBJECT_ENDS:
        if word.endswith(end) and word[: -len(end)] in _KAM_AMOUNT_VERBS:
            return True
    if word[:1] in _KAM_PRESENT and len(word) >= 3:
        stem = word[1:]
        for end in ("ون", "ين", "وا", "ها", "ني", "لي", "لك", "ك", "ه"):
            if stem.endswith(end) and len(stem) - len(end) >= 2:
                stem = stem[: -len(end)]
                break
        if stem in _KAM_AMOUNT_VERBS:
            return True
    if len(word) < _KAM_VERB_LETTERS or not word.endswith(_KAM_VERB_ENDS) or word.endswith("ات"):
        return False
    # "كم تيشيرت اشتريت؟", "كم جاكيت عندي؟": a word ending as a verb does,
    # followed by a verb or a holding, is the noun counted.
    return not _kam_after_is_verb(after)


#: After "كم من": what it measures, not counts ("كم من الوقت"); "كم من مرة"
#: and "كم من كتاب" count (MSA).
_KAM_OF_AMOUNT = frozenset(("الوقت", "وقت", "الزمن", "المال", "الفلوس", "المبلغ", "الساعات"))


def _kam_clauses(folded: str) -> list[list[str]]:
    """Each "كم" clause of the folded question: the words after a "كم", to
    the next "كم" or the end of its sentence. "كم دفعت أمس وكم كتاب
    اشتريت؟" is two clauses, ["دفعت", "امس"] and ["كتاب", "اشتريت"]: a
    window of words after the first "كم" swallowed the second (the recheck
    of 25b85517d)."""
    clauses: list[list[str]] = []
    for sentence in _SENTENCE_BREAK.split(folded):
        current: list[str] | None = None
        for word in _AR_WORD.findall(sentence):
            if word in _KAM_WORDS:
                current = []
                clauses.append(current)
            elif current is not None:
                current.append(word)
    return clauses


def _kam_clause_counts(words: list[str]) -> bool:
    """Whether one "كم" clause (:func:`_kam_clauses`) asks how many: by its
    first word, adverbs read through (:data:`_KAM_SEE_THROUGH`). Nothing
    after it ("كم؟", "كم بالضبط؟") asks how much; "من" + a noun counts,
    "من الوقت" does not; "بال" + a unit is a rate; a holding, a noun with
    the article, a measure, an amount or a verb asks how much or how long;
    another noun is counted."""
    words = list(words)
    while words and words[0] in _KAM_SEE_THROUGH:
        words.pop(0)
    if not words:
        return False
    word, after = words[0], (words[1] if len(words) > 1 else "")
    if word == "من":
        return bool(after) and after not in _KAM_OF_AMOUNT
    if word.startswith("بال") and word[3:] in _KAM_RATE_UNITS:
        return False
    if word in _KAM_HOLDING or word in _KAM_PRICE_OF or word in _KAM_HOW_LONG_VERBS:
        return False  # "كم عندك؟", "كم حقه؟", "كم نمت؟": how much, how long
    if word.startswith("ال") and word not in _KAM_NOT_THE_ARTICLE:
        # "كم" counts an indefinite noun ("كم كتاب"); after the article it
        # asks what it comes to: "كم النتيجة؟", "كم الكتب؟" (how much are
        # the books), "كم الحين الساعة؟" (the recheck of 7edff6f32).
        return False
    bases = _kam_bases(word)
    if bases & _KAM_NOT_A_COUNT or _kam_is_verb(word, after):
        return False
    if bases & _KAM_COUNTABLE_AMOUNTS:
        return word in _KAM_COUNTABLE_AMOUNTS and _kam_after_is_verb(after)
    return not _kam_verb_by_its_subject(word, words[1:])


def _kam_verb_by_its_subject(word: str, rest: list[str]) -> bool:
    """Whether *word*, bare after "كم" (no verb's ending, no amount verb's
    prefix, on no list), is a verb because its subject follows it: "كم ركض
    أخوي؟", "كم اشتغل أحمد هناك؟", "كم انتظر الولد؟", "كم تأخر الباص؟" ask
    how long or how far, as "How long did my brother run?" does (2026-12-04:
    such a verb read as "how many").

    The subject is someone (``clause_subject.names_a_person``: a relative, a
    companion, a pronoun, never a reporting verb: "كم كتاب قال أبوي إنه
    قرا؟" counts) or a name (``name_alphabets``). A noun with the article is
    a subject only after a word shaped as a derived verb
    (:func:`_verb_shaped`): "كم طابق الكيكة؟" counts the cake's tiers.

    It counts, as it did, when the word is itself a person ("كم ولد أخوك؟",
    "كم بنت أحمد؟": whose they are), a unit ("كم ساعة الرحلة؟", "كم سنة
    أبوي اشتغل؟") or a noun in "ة" ("كم صفحة الكتاب؟"), and when anything
    but a time, a place or an adverb follows the subject: the counted noun's
    own verb ("كم كتاب أخوي قرأ؟", "كم سهم أبوي اشترى؟", "كم كتاب أبوي
    عنده؟", a bare past read by nothing else; the review of f26a7b86c).
    Known limits: a short verb before the article ("كم سهر الولد؟"), a verb
    alone ("كم ركض؟") and a verb with more than its time after its subject
    ("كم انتظر الولد في المطار؟") read as counts."""
    if not rest or word.endswith("ه") or word in _KAM_RATE_UNITS or _is_a_person_noun(word):
        return False
    subject = rest[0]
    if any(not _a_time_or_place(after) for after in rest[1:]):
        return False
    if subject.startswith("ال") and subject not in _KAM_NOT_THE_ARTICLE:
        return _verb_shaped(word) and not _names_a_time(subject)
    return _names_someone(subject)


#: The letters a derived verb's past or a present begins with, folded: "است"
#: (استمر، استنى), "ان" (انقطع), "ت" (تأخر، تمرن، تناقش, and a present:
#: تركض), "ي" (يركض، ينتظر).
_DERIVED_STARTS = ("است", "ان", "ت", "ي")
#: Where and how much, after a verb's subject: "كم اشتغل أحمد هناك؟", "كم
#: ركض أخوي الصبح؟". A time is :func:`_names_a_time`'s.
_KAM_WHERE_AND_HOW = frozenset((
    "هناك", "هنا", "هنيه", "هنيا", "برا", "بره", "داخل", "وايد", "كثير", "زياده", "بعد", "تقريبا", "تحديدا",
    "بالضبط", "بالتحديد", "بالتقريب", "الصبح", "الصباح", "الظهر", "العصر", "المغرب", "العشا", "الليل", "الفجر",
    "الليله", "بالليل", "بالصبح", "بالنهار",
))


def _a_time_or_place(word: str) -> bool:
    """Whether the folded *word*, after a verb's subject, says only when,
    where or how much: then the word before the subject is still its verb."""
    if word in _KAM_WHERE_AND_HOW:
        return True
    for prefix in ("هال", "ال"):
        if word.startswith(prefix) and word[len(prefix):] in _KAM_RATE_UNITS:
            return True  # "هالأسبوع", "الشهر"
    return _names_a_time(word)


def _verb_shaped(word: str) -> bool:
    """Whether the folded *word* has a derived verb's shape, which a counted
    noun before a definite whole does not take: a prefix of
    :data:`_DERIVED_STARTS` on four letters or more, or "افتعل" (five
    letters, "ا" then "ت" third: انتظر، اشتغل، اجتمع). A form-I or form-III
    past ("سهر", "سافر") has a noun's shape too ("دور", "طابق"), and so do
    the verbal nouns these prefixes begin (the review of f26a7b86c):
    "تفعيل", five letters with "ي" fourth ("تقرير", "تطبيق", "تمرين"), and
    a word of six letters or more with "ا" before its last ("استثمار",
    "انتظار", "اختبار")."""
    if len(word) < 4:
        return False
    if len(word) == 5 and word[0] == "ت" and word[3] == "ي":
        return False  # تفعيل: تقرير، تطبيق
    if len(word) >= 6 and word[-2] == "ا":
        return False  # استفعال، انفعال، افتعال: استثمار، انتظار
    if len(word) == 5 and word[0] == "ا" and word[2] == "ت":
        return True
    return word.startswith(_DERIVED_STARTS)


def _is_a_person_noun(word: str) -> bool:
    """Whether the folded *word* is a person noun, bare or owned ("ولد",
    "بنت", "صديق"): after "كم" it is counted, whoever follows it."""
    from kazma_core.memory.clause_subject import is_a_person_noun

    return is_a_person_noun(word)


def _names_a_time(word: str) -> bool:
    """Whether the folded *word* is a time, never a subject: a unit with the
    article ("اليوم", "الأسبوع"), the present ("الحين"), a weekday
    ("الجمعة") or a day ``time_words`` reads ("البارحة", "أمس")."""
    from datetime import UTC

    from kazma_core.memory.time_words import is_weekday, present_ar_words, read_time

    return ((word.startswith("ال") and word[2:] in _KAM_RATE_UNITS) or word in present_ar_words()
            or is_weekday(word) or read_time(word, now=_ANY_DAY, zone=UTC) is not None)


#: A day to read a time word against: only whether it names one is asked.
_ANY_DAY = 1_767_268_800.0


def _names_someone(word: str) -> bool:
    """Whether the folded *word* names a person: someone by relation or a
    pronoun (``clause_subject``, the one reading of who a word names), or a
    name (``name_alphabets.is_a_name``)."""
    from kazma_core.memory.clause_subject import names_a_person
    from kazma_core.memory.name_alphabets import is_a_name

    return names_a_person(word) or is_a_name(word)


def _kam_counts(folded: str) -> bool:
    """Whether the folded question asks "كم" of a noun in any of its
    clauses: how many."""
    return any(_kam_clause_counts(words) for words in _kam_clauses(folded))


#: An Arabic letter: a question with none has no Arabic word for the prefix
#: reader (``closed_words_apart``) to read, word by word.
_ARABIC_LETTER = re.compile(r"[\u0600-\u06ff]")
#: A question about when, how long ago, or in what order (2026-12, a model
#: consult's step 3): the block shows its conversations in time order. Words
#: of time and order only; "first of all" / "أول شي" are no question of time.
#: Read a measure of time the same way with and without "between". Both
#: readers collapse spaces first. A count alone says nothing about time.
_DURATION_EN = (
    r"(?:how (?:long|much time|many (?:seconds|minutes|hours|days|nights|weeks|months|years))|"
    r"time (?:gap|interval|difference)|difference in time)"
)
_DURATION_AR = (
    r"(?:(?:كم|شكثر) (?:(?:من|عدد) )?(?:ال)?(?:وقت|زمن|مده|فتره|ثانيه|ثواني?|دقيقه|دقايق|"
    r"ساعه|ساعات|يوم|يوما|ايام|ليله|ليالي?|اسبوع|اسبوعا|اسابيع|شهر|شهرا|اشهر|شهور|سنه|سنين|سنوات|"
    r"عام|عاما|اعوام)|(?:ما|شنو) (?:هي )?(?:المده|الفتره)|(?:ال)?(?:فرق|فاصل) (?:الزمني|في الوقت))"
)
#: Mask only the phrase, so "When did I learn first aid?" still asks when.
#: "The first class I took" and "before the board meeting" are of time.
_LABEL_EN = re.compile(
    r"\b(?:first(?: |-)(?:of all|aid|(?:(?:(?:and|or) last )?names?|class|grade|floor)"
    r"(?! (?:i|we|he|she|they|that)\b))|"
    r"before (?:(?:a|the) )?(?:committee|board|court|judge|jury|council|panel)(?! \w))\b", re.IGNORECASE,
)
_LABEL_AR = re.compile(
    r"\b(?:(?:ال)?(?:اسم(?:ي|ك|ه|ها|نا|هم|كم)?|صف|دور|طابق) اول(?! (?:اللي|الذي)\b)|اول (?:شيء?|ابتدايي))\b"
)
_TIME_EN = re.compile(
    rf"\b(?:when|{_DURATION_EN}|ago|first|"
    r"earliest|latest|last\s+time|most\s+recently|before|after|earlier|later|since|until|"
    r"in\s+(?:what|which)\s+order|the\s+order\s+in\s+which|which\s+came\s+first)\b",
    re.IGNORECASE,
)
#: The same in Arabic, MSA and Gulf, folded (``fold_for_search``), each word
#: read behind "و"/"ف" and a preposition by the one prefix reader. "بعد" at
#: a question's end is Gulf's "yet" ("خلصت بعد؟"), never "after"; MSA's
#: "أولاً" at its start is "firstly".
_TIME_WORDS_AR = frozenset(("متي قبل بعد البعد اول اولا اخر ترتيب منذ كم صار لين شكثر").split())
_TIME_AR = re.compile(
    r"(?:^|\s)(?:متي|منذ|قبل|بعد(?=\s+\S)|اول|(?<=\S\s)اولا|اخر\s+مره|(?:ب?اي|ال)\s*ترتيب|لين|"
    rf"كم (?:صار|مر|مضي)|{_DURATION_AR})(?=\s|$|[؟?.,،!])"
)


def asks_about_time(question: str | None) -> bool:
    """Whether *question* asks when, how long ago, or in what order: "When
    did I renew my passport?", "How many days ago ...?", "Did I book the
    flight before or after ...?", "متى جددت الجواز؟", "كم يوم صار ...؟",
    "حجزت قبل ولا بعد ...؟", and every question :func:`asks_order_or_span`
    reads by its "order of" ("What is the order of ...?", "ما هو ترتيب
    ...؟"). Its conversations are shown oldest first
    (``recall.format_recall_block``); every other question keeps score
    order. Not "first of all" / "أول شي", nor Gulf's closing "بعد" (yet)."""
    from kazma_core.documents.arabic import fold_for_search

    said = " ".join(str(question or "").split())
    if not said:
        return False
    if _TIME_EN.search(_LABEL_EN.sub(" ", said)) or _order_of_en(said):
        return True
    if not _ARABIC_LETTER.search(said):
        return False  # no Arabic word to read: the prefix reader reads every word
    from kazma_core.memory.query_terms import closed_words_apart

    folded = closed_words_apart(_kam_spelled(fold_for_search(said).lower()), _TIME_WORDS_AR)
    return bool(_TIME_AR.search(_LABEL_AR.sub(" ", folded)) or _order_of_ar(folded)
                or (_IMPLICIT_SPAN_AR.search(folded) and asks_order_or_span(said)))


#: A question about two events' order or the time between them (2026-12, a
#: model consult's step 4): which came first, before or after, in what
#: order, how many days between. "Between you and me" asks neither.
_ORDER_EN = re.compile(
    r"\b(?:which\s+(?:\w+\s+){0,2}(?:came|happened|was|did\s+i\s+\w+)\s+first|"
    r"before\s+or\s+after|after\s+or\s+before|in\s+(?:what|which)\s+order|what\s+order|"
    r"the\s+order\s+in\s+which|"
    r"first\s*,?\s+(?:the\s+)?\w+(?:\s+\w+){0,4}\s+or\s+|"
    rf"{_DURATION_EN} (?:\w+ ){{0,4}}between)\b",
    re.IGNORECASE,
)
_BETWEEN_YOU_EN = re.compile(r"\bbetween\s+(?:you\s+and\s+me|us)\b", re.IGNORECASE)
#: The same in Arabic (MSA and Gulf), folded, each word read behind its
#: prefixes: "قبل ولا بعد", "قبل الحجز أم بعده", "أيهما كان أولاً", "وش صار أول", "بأي ترتيب",
#: "كم يوم بين". "بيني وبينك" asks neither, nor "من أول" (from the first).
_ORDER_WORDS_AR = _TIME_WORDS_AR | {"بين"}
_IMPLICIT_SPAN_AR = re.compile(r"\b(?:شكثر|كم) بين\b")
_ORDER_AR = re.compile(
    r"(?:^|\s)(?:قبل\s+(?:\S+\s+){0,4}(?:ولا|او|ام)\s+بعد\S*|بعد\s+(?:\S+\s+){0,4}(?:ولا|او|ام)\s+قبل\S*|"
    r"(?:(?:ايهما|اي|اييهم|وش|شنو|ايش|مين|منو|ماذا) |من \S+ )(?:\S+ ){0,5}(?<!من )(?:اول|اولا)"
    r"(?=$|[؟?.,،!:]| (?:من|بين)\b| (?:\w+ ){0,5}(?:ولا|ام|او)\b)|(?:ب?اي|ال)\s*ترتيب|"
    rf"(?:{_DURATION_AR}|كم (?:مر|مضي|صار)) (?:\w+ ){{0,4}}بين)(?=\s|$|[؟?.,،!:])"
)
_BETWEEN_YOU_AR = re.compile(r"(?:^|\s)بيني\s+و\s*بينك")
#: "What is the order of ...?" -- "شنو ترتيب ...؟" in Gulf, "ما هو ترتيب ...؟"
#: in MSA (2026-12): the noun after a way to ask for it, read only when what
#: it is the order of is more than one thing (:func:`_more_than_one_en` /
#: ``_ar``). "The order of the day", "وش ترتيب الحفلة؟" (the party's plan)
#: and "روتين الترتيب" (a tidying routine) ask no order. Its sibling the
#: time reader (:func:`asks_about_time`) reads it too.
_ORDER_OF_EN = re.compile(
    r"\b(?:what(?:['’]s|\s+is|\s+was|\s+were)|tell\s+me|give\s+me|show\s+me|remind\s+me\s+of|list)\s+"
    r"the\s+(?:\w+\s+)?order\s+of\b([^?.!]*)",
    re.IGNORECASE,
)
#: Folded, each word behind its prefixes (``closed_words_apart`` with
#: :data:`_ORDER_WORDS_AR` / :data:`_TIME_WORDS_AR`: "الترتيب" is "ترتيب").
_ORDER_OF_AR = re.compile(
    r"(?:^|\s)(?:ما|ماذا|شنو|وش|ايش|شو|اذكر|عطني|اعطني|قل|قول|قولي)\s+(?:(?:هو|هي|لي|لنا|كان|كانت)\s+){0,2}"
    r"ترتيب(?=\s)([^؟?.!]*)"
)
#: What says an order is of more than one thing: "and", "or", a list's
#: comma, a count or "these"; a plural by the light plural rule
#: (``query_terms.normalised_word``).
_MORE_THAN_ONE_EN = re.compile(
    r"\b(?:and|or|both|all|each|these|those|two|three|four|five|six|seven|eight|nine|ten|\d+)\b|[,;:&]",
    re.IGNORECASE,
)
_MORE_THAN_ONE_AR = re.compile(r"(?:^|\s)(?:ولا|او|ام|و)(?=\s)|[,،;؛:&]|\d")
#: The same in Arabic, written folded: a count, "every", "these", and the
#: broken plurals an order is asked of (a sound plural ends in "ات", read by
#: :func:`_more_than_one_ar`).
_MANY_AR = frozenset((
    "اثنين اثنتين ثنتين ثنين ثلاث ثلاثه اربع اربعه خمس خمسه ست سته سبع سبعه ثمان ثماني ثمانيه تسع تسعه "
    "عشر عشره كل جميع هذه هذي هاذي هذول هذولا هولاء تلك احداث مواعيد امور اشياء اماكن مشاوير").split())
#: An ending "my", "your", "his", "her", "our", "their": "رحلاتي" is "رحلات".
_OWNER_ENDS_AR = ("هم", "كم", "ها", "نا", "ي", "ك", "ه")


def _more_than_one_en(rest: str) -> bool:
    """Whether *rest* -- what "the order of" is of -- names more than one
    thing: "my trips to Rome and Paris", "the three events", "events"; not
    "the day" or "business"."""
    from kazma_core.memory.query_terms import content_terms, normalised_word

    if _MORE_THAN_ONE_EN.search(rest):
        return True
    return any(normalised_word(w) != w and content_terms(w) for w in re.findall(r"[a-z]+", rest.lower()))


def _more_than_one_ar(rest: str) -> bool:
    """Whether *rest* (folded) -- what "ترتيب" is of -- names more than one
    thing: "رحلاتي لروما وباريس" ("and" joined to a later word, by the one
    prefix rule), "الأحداث الثلاثة", "الرحلات"; not "الحفلة" or "اليوم"."""
    from kazma_core.memory.query_terms import normalised_word, without_prefix

    if _MORE_THAN_ONE_AR.search(rest):
        return True
    for at, word in enumerate(_AR_WORD.findall(rest)):
        plain = normalised_word(word)
        bare = next((plain[:-len(end)] for end in _OWNER_ENDS_AR if plain.endswith(end)), plain)
        if {word, plain, bare} & _MANY_AR or any(w.endswith("ات") and len(w) >= 4 for w in (plain, bare)):
            return True
        if at and without_prefix(word, "و"):
            return True
    return False


def _order_of_en(said: str) -> bool:
    """Whether *said* asks "what is the order of" more than one thing."""
    return any(_more_than_one_en(m.group(1)) for m in _ORDER_OF_EN.finditer(said))


def _order_of_ar(folded: str) -> bool:
    """:func:`_order_of_en` in Arabic: *folded* with "ترتيب" apart from its
    prefixes."""
    return any(_more_than_one_ar(m.group(1)) for m in _ORDER_OF_AR.finditer(folded))


def asks_order_or_span(question: str | None) -> bool:
    """Whether *question* asks which of two events came first, or the time
    between them: "Did I renew the passport before or after booking the
    flight?", "Which came first, the dentist or the trip?", "How many days
    between my dentist visit and the Dubai trip?", "جددت الجواز قبل ولا
    بعد ما حجزت الطيارة؟", "كم يوم بين موعد الأسنان وسفرة دبي؟". Every dated
    occasion of each event is shown, up to eight memories, oldest first, and
    each event's words are counted on their own (``recall``). "What is the
    order of my trips to Rome and Paris?" / "شنو ترتيب رحلاتي لروما
    وباريس؟" / "ما هو ترتيب ...؟" too, when it is of more than one thing
    (:data:`_ORDER_OF_EN`). Not "between you and me" / "بيني وبينك", nor
    "first of all", nor "وش ترتيب الحفلة؟" (the party's plan)."""
    from kazma_core.documents.arabic import fold_for_search

    said = " ".join(str(question or "").split())
    if not said:
        return False
    if _ORDER_EN.search(_LABEL_EN.sub(" ", _BETWEEN_YOU_EN.sub(" ", said))) or _order_of_en(said):
        return True
    if not _ARABIC_LETTER.search(said):
        return False
    from kazma_core.memory.query_terms import closed_words_apart

    folded = closed_words_apart(_kam_spelled(fold_for_search(said).lower()), _ORDER_WORDS_AR)
    if _ORDER_AR.search(_LABEL_AR.sub(" ", _BETWEEN_YOU_AR.sub(" ", folded))) or _order_of_ar(folded):
        return True
    # Gulf "how much between" has no unit. Require an event on each side
    # so two places, prices or weights do not imply elapsed time.
    if _IMPLICIT_SPAN_AR.search(folded):
        parts = order_parts(said)
        return len(parts) == 2 and all(
            any(_kam_bases(word) & _EVENTS_AR for word in part.split()) for part in parts)
    return False


#: Where a question about two events divides them.
_PARTS_EN = re.compile(r"\b(?:before\s+or\s+after|after\s+or\s+before|between|and|or|then)\b|[,;]",
                       re.IGNORECASE)
_PARTS_AR = re.compile(r"(?:^|\s)(?:قبل\s+(?:ولا|او|ام)\s+بعد|ولا|او|ام|ثم|بعدين)(?=\s|$)|[,،;؛]")
#: The measure is no event: its words are no part.
_SPAN_START_EN = re.compile(rf"\b{_DURATION_EN} (?:\w+ ){{0,4}}between\b", re.IGNORECASE)
_SPAN_START_AR = re.compile(r"\bبين\b")
#: Event nouns can stand on their own after a conjunction, even short
#: ones ("وسفر"). Read articles and owners with the same rule as "كم".
_EVENTS_AR = frozenset((
    "سفر سفره رحله اقلاع هبوط وصول مغادره عوده رجوع ذهاب زياره حجز انتقال نقل دخول خروج "
    "عيد ميلاد ولاده وفاه زفاف زواج عرس خطوبه عقد وعد وفاء تخرج وظيفه شغل عمل ترقيه تقاعد حفل حفله احتفال "
    "موعد لقاء اجتماع مقابله امتحان اختبار تدريب درس دوام حصه محاضره مباراه عرض فحص عمليه "
    "بدء بدايه نهايه انتهاء افتتاح اغلاق تسجيل تقديم قبول توقيع استلام تسليم شراء بيع دفع سداد "
    "اتصال مكالمه رساله افطار فطور غداء عشاء صلاه اذان شروق غروب").split())


def _keeps_its_waw(word: str) -> bool:
    """A person's name ("وليد"), a relative ("والدي") or an event word
    ("وصول") that begins with "و"; never "واخوي" (and my brother)."""
    from kazma_core.memory.clause_subject import is_a_person_noun
    from kazma_core.memory.name_alphabets import is_a_name

    return (is_a_name(word) or is_a_person_noun(word)
            or bool(not word.startswith("وال") and _kam_bases(word) & _EVENTS_AR))


def _span_parts(rest: str) -> list[str]:
    """The two events of "بين X وY" (folded, from X on). Arabic always writes
    the "and", so the only word that can hold one divides them. Of several,
    the one that opens on an event does. Still two or three: the two sides of
    each, for a part only adds to what a memory holds of the question
    (``recall``), and with none a memory of one event is under the floor."""
    first = (rest.split(None, 1) or [""])[0]
    cuts, sure = [], []
    for m in re.finditer(r"(?<=\S )و(?P<apart> )?(?P<next>\S{2,})", rest):
        after = m["next"]
        if not m["apart"] and _keeps_its_waw(m[0]):
            continue
        cuts.append(m)
        if (m["apart"] or after == "بين" or after == first or _kam_bases(after) & _EVENTS_AR
                or after.startswith("ال") and rest.startswith("ال")):
            sure.append(m)
    found = sure or cuts
    if len(found) > 3:
        return []
    return [side for m in found for side in (rest[:m.start()], rest[m.start("next"):].removeprefix("بين "))]


def _and_apart(part: str, listed: bool = False) -> list[str]:
    """Separate joined conjunctions in a folded list. Length alone cannot identify
    an event, but an order is of two things at least: in one with no "or"
    between them (*listed*) an unknown word divides too, unless it stands behind
    a bare event noun ("زيارة وجدان")."""
    from kazma_core.memory.query_terms import SHORT_PLACES, closed_word, without_prefix

    words = part.strip(" ?؟.!،,").split()
    # In a list of destinations the places themselves are open vocabulary
    # ("زرت روما وباريس", "رحلاتي لروما وباريس").
    destinations = (
        re.search(r"\b(?:زرت|زرنا|رحت|رحنا|الي|رحلاتي|زياراتي) \S+ ", part) is not None
        or (len(words) >= 3 and not (_kam_bases(words[0]) & _EVENTS_AR)
            and all(without_prefix(w, "و") for w in words[1:]))
    )

    def without_and(word: str) -> str:
        if not word.startswith("و") or _keeps_its_waw(word):
            return ""
        prefix, event = closed_word(word, _EVENTS_AR)
        return without_prefix(word, "و") or (event if prefix == "و" else "")

    bares = ["", *map(without_and, words[1:])]
    if listed and len(words) > 1 and not bares[-1] and len(words[-1]) > 3:
        bares[-1] = (_span_parts(" ".join(words[-2:])) or [""])[-1]  # "وقطر" at the end
    # "وال" is "and the" ("والدي" was kept); a person or an event is known too.
    known = [bool(b) and bool(b.startswith(("و", "ال")) or b in SHORT_PLACES or _names_someone(b)
                              or _kam_bases(b) & _EVENTS_AR) for b in bares]
    pieces: list[list[str]] = [[]]
    for at, word in enumerate(words):
        bare = bares[at]
        if at and word == "و":
            if not pieces[-1] or at == len(words) - 1:
                return []
            pieces.append([])
            continue
        if bare and pieces[-1] and (known[at] or destinations or bare in words[max(0, at - 12):at]
                                    or listed and words[at - 1] not in _EVENTS_AR):
            pieces.append([bare])
        else:
            pieces[-1].append(word)
    return [" ".join(piece) for piece in pieces if piece]


def order_parts(question: str | None) -> list[str]:
    """The parts of a question about two events, each naming one: "the
    passport" and "booking the flight" of "Did I renew the passport before
    or after booking the flight?", "موعد الأسنان" and "سفرة دبي" of "كم يوم
    بين موعد الأسنان وسفرة دبي؟". Split at "before or after", "between",
    "and", "or" and a comma (Arabic: "ولا", "أو", "أم", "بين", the "و"
    joined to a word after "بين", and -- as English's "and" -- the "و"
    joined to any later word of a part, :func:`_and_apart`: "شنو ترتيب
    رحلاتي لروما وباريس؟"). Fewer than two parts: []."""
    from kazma_core.documents.arabic import fold_for_search, is_rtl_dominant

    said = " ".join(str(question or "").split())
    if not said:
        return []
    arabic = is_rtl_dominant(said)
    text = (_BETWEEN_YOU_AR.sub(" ", fold_for_search(said)) if arabic
            else _BETWEEN_YOU_EN.sub(" ", said))
    between = (_SPAN_START_AR if arabic else _SPAN_START_EN).search(text)
    if between:
        text = text[between.end():].strip(" ?؟.!،,")
    if between and arabic:
        parts = _span_parts(text)
    elif arabic:
        listed = not re.search(r"\b(?:ولا|او|ام)\b", text)
        parts = [piece for part in _PARTS_AR.split(text) if part for piece in _and_apart(part, listed)]
    else:
        parts = _PARTS_EN.split(text)
    parts = [" ".join(p.split()).strip(" ?؟.!") for p in parts if p and p.strip(" ?؟.!،,")]
    return parts if len(parts) >= 2 else []


def asks_for_all(question: str | None) -> bool:
    """Whether *question* asks for every memory of a kind, or how many there
    are: "how many", "list", "all my", "every", "every time", "كم مرة", "عطني
    كل", "كل مرة". Not "how often": a frequency is one fact ("How often do I
    exercise?", "كل أسبوع")."""
    from kazma_core.documents.arabic import fold_for_search

    said = " ".join(str(question or "").split())
    if not said:
        return False
    from kazma_core.memory.query_terms import closed_words_apart

    # "وكم مرة" as "and how many times", "وكل مرة" as "and every time" (the
    # one prefix reader).
    folded = closed_words_apart(_kam_spelled(fold_for_search(said).lower()), _ALL_CLOSED_AR)
    return bool(_ALL_EN.search(said) or _ALL_AR.search(folded) or _names_a_list_ar(folded))


def asks_how_many(question: str | None) -> bool:
    """Whether *question* asks how many there are of a kind, or their total:
    "how many", "in total", "altogether", "كم مرة", "كم وصفة", "عدد",
    "المجموع", "الإجمالي". Each of its answers names one instance ("we
    ordered from Uber Eats") of what the question names ("food delivery
    services"), usually past the start of its conversation: the block cuts
    its possibly related lines around the question's words (C5 22b). Not
    "list every note": such a question names what it lists, and its answers
    say it."""
    from kazma_core.documents.arabic import fold_for_search

    said = " ".join(str(question or "").split())
    if not said:
        return False
    if (_COUNT_EN.search(said) or (_ASKS_AMOUNT_EN.search(said) and _TOTAL_WORD_EN.search(said))
            or (_TOTAL_EN.search(said) and _AMOUNT_EN.search(said))
            or (_BARE_TOTAL_EN.search(said) and _AMOUNT_EN.search(said))):
        return True
    folded = _kam_spelled(fold_for_search(said).lower())
    return bool(_COUNT_AR.search(folded) or _kam_counts(folded))


#: Words that only say "what did we talk about": a question about a period
#: made of nothing else asks what the period was about (part G). Read through
#: ``content_terms``, so the forms compare as recall's words do.
_TALK_WORDS = (
    "talk talked talking discuss discussed discussing say said tell told mention mentioned "
    "chat chatted chatting speak spoke cover covered happen happened happening go went going "
    "on back about over everything anything stuff thing things catch up recap summary summarize "
    "summarise do did done give remind topics "
    "تكلمنا تكلمت اتكلمنا سولفنا سولفت قلنا قلت قلتلك حكينا حكيت ناقشنا ذكرنا ذكرت عنه عنها "
    "شي شيء اشياء كل صار سوينا سويت لخص لخصلي عطني اعطني ذكرني ملخص"
)
#: The talk itself, by name: "our chat last week" says when it was said as
#: "what did we talk about last week" does.
_TALK_NOUNS = (
    "conversation conversations chat chats discussion discussions "
    "حديثنا محادثتنا محادثاتنا نقاشنا حوارنا كلامنا سوالفنا دردشتنا"
)


def names_our_talk(question: str | None) -> bool:
    """Whether *question* names the conversation: "summarise our chat from
    last week", «لخص لي حديثنا الأسبوع الماضي»."""
    from kazma_core.memory.query_terms import content_terms

    return bool(set(content_terms(_TALK_NOUNS)).intersection(content_terms(str(question or ""))))


def asks_what_was_said(question: str | None, time_words: frozenset[str] | set[str] = frozenset()) -> bool:
    """Whether *question* names nothing but talk and its time: "What did we
    talk about back in June?", "شنو تكلمنا عنه في يونيو؟". Every content word
    of it, besides *time_words* (``TimeAsk.words``), says only that something
    was said. "What did I tell you about Pixel in August?" names Pixel."""
    from kazma_core.memory.query_terms import content_terms

    terms = [t for t in content_terms(str(question or "")) if t not in time_words]
    return not terms or all(t in _talk_terms() for t in terms)


#: Words of saying, the same in both languages: "say" and "tell", and
#: "قال" and "حكى" in the forms whose speaker is "he" or "she" (folded),
#: the one named. "What did Layla say about the concert?", "شنو قالت ليلى عن
#: الحفلة؟". Not a word that as often does something else -- write, ask,
#: reply, share, mention, suggest ("Did Omar write the report?", "Does
#: Layla share the rent?"; "كتب" books, "رد" came back, "شارك" took part,
#: "ذكر" male) -- nor a form whose speaker is "I", "they" or "you":
#: "سألت عمر" is "I asked Omar", "قالوا لي عمر تزوج؟" "They told me Omar got
#: married?", "يقولون ليلى مسافرة؟" "Do they say Layla is travelling?" (the
#: stage 2 reviews' M1 and M2, §57: each word has its twin, and the pairs
#: answer alike). Gulf Arabic joins "to me" / "to you" onto the verb, past
#: and present ("قالتلي", "حكالك", "يقولك", "يحكيلي"), as English has
#: "telling"; MSA's "أخبر" is English's "inform" (the fourth and fifth
#: reviews). ``tests/test_paired_languages.py::saying_pairs`` builds every
#: shape from one table, in both languages.
_SAID_WORDS = (
    "say says said saying tell tells told telling inform informs informed informing "
    "قال قالت يقول قاله قالته قالها قالتها حكى حكت يحكي "
    "قالي قالك قالتلي قالتلك حكالي حكالك حكتلي حكتلك يحكيلي يحكيلك "
    "أخبرك أخبرني يخبرك يخبرني"
)
#: The forms that are "you" (or "I") as often as "she": "تقول ليلى جاية
#: بكرة؟" is "Are you saying Layla is coming tomorrow?", "أخبرتك" "I told
#: you" as often as "she told you", "أخبرت فاطمة" "I informed Fatima". Her
#: words only when the member is recorded as a woman (``speakers.Member
#: .gender``, said when she was added to the space): with her name before
#: them ("ليلى تقول إنها جاية؟"), or after them behind an asking word ("شنو
#: تقول ليلى عن الرحلة؟"). A man's name there is spoken to ("عمر شنو تقول؟",
#: "شنو تقول خليفة؟": "Omar, what do you say?"), and a name whose gender is
#: not recorded leaves both readings: never read as the speaker (the stage
#: 2 sixth review: spelling said "خليفة" was a woman, "نوره" a man).
_SAID_SHE_OR_YOU_WORDS = "تقول تحكي تقولي تقولك تحكيلي تحكيلك أخبرت أخبرتك أخبرتني تخبر تخبرك تخبرني"
#: The forms whose name after them is the speaker only behind an asking
#: word: "يقولك عمر تزوج؟" is "they say Omar got married?" (Gulf's "يقولك",
#: they say), "أخبر عمر" "he informed Omar" -- but "شنو يقولك عمر؟", "ماذا
#: أخبر خالد عن الاجتماع؟" are his words.
_SAID_ASKED_AFTER_WORDS = "يقولي يقولك أخبر يخبر"
#: The forms that tell someone: the word after them is whom they told
#: ("ليلى أخبرت أمها"), never their subject (:data:`_SAID_OBJECT_AR` is not
#: asked of them); and "أخبرت"/"تخبر" with a name after them are hers only
#: when whom she told follows ("ماذا أخبرت فاطمة أمها؟"), else as often "I
#: told her" ("شنو أخبرت ليلى عن الرحلة؟").
_SAID_TELLS_WORDS = "أخبر أخبرت يخبر تخبر"
#: What may follow a word of saying whose subject came before it: what was
#: said ("عن الرحلة", "إنها جاية", "شي") -- anything else is the verb's own
#: subject, written after it: "عمر شنو قال عنه أبوه؟" is "What did his
#: father say about Omar?", "ليلى شنو قالت أمك؟" "Layla, what did your
#: mother say?" (the fourth review). The words of :data:`_BETWEEN_AR` come
#: first, and are passed over.
_SAID_OBJECT_AR = "عن ان انه انها انك اني انهم انهن شي شيء اشياء كلام"
#: A comma or a semicolon ends what a name is the subject of: "Omar, say hi
#: to Layla" and "ليلى، شنو قالت أمك؟" speak to the member, and so does a
#: name after "يا" ("يا ليلى شنو قالت أمك؟", the third review's M1).
_CLAUSE_END = re.compile(r"[,،;؛]")
_CALLING_AR = "يا"
#: What may stand between an English name and its word of saying ("did
#: Layla ever say"), between an Arabic word of saying and the name after it
#: ("شنو قالت لك ليلى"), and between an Arabic name and the word of saying
#: after it ("ليلى شنو قالت").
_BETWEEN_EN = frozenset("ever also just really actually already once first last even never not".split())
_BETWEEN_AR = frozenset("لك لي لنا لكم له لها عنه عنها".split())
_ASKING_AR = frozenset("شنو وش ايش شو ماذا ما".split())


class _Saying(NamedTuple):
    """The word lists the rule reads, folded as a question's words are."""

    said: frozenset[str]
    she_or_you: frozenset[str]
    asked_after: frozenset[str]
    tells: frozenset[str]
    calling: str
    objects: frozenset[str]


_SAID: _Saying | None = None


def asks_what_someone_said(question: str | None, names: Iterable[str],
                           genders: Mapping[str, str] | None = None) -> bool:
    """Whether *question* asks for a named member's own words: a word of
    saying (:data:`_SAID_WORDS`) whose subject is one of *names* (the named
    members' name words, ``speakers.Room.name_words``). English: the name
    before it ("What did Layla say", "Omar told", "did Layla ever say"),
    never a possessive ("What's Omar's share of the rent?"). Arabic: the
    name right after it or before it ("قالت ليلى", "وش قال عمر", "شنو قالت
    لك ليلى", "ليلى شنو قالت"), as written -- "لليلى" is "to Layla" --
    behind an asking word for a form that is also "they" or tells someone
    (:data:`_SAID_ASKED_AFTER_WORDS`), and for a form that is also "you" only
    of a member *genders* records as a woman (:data:`_SAID_SHE_OR_YOU_WORDS`;
    *genders*: each name word's "f", "m" or "", ``speakers.Room
    .name_genders``). A name spoken to is no subject (:data:`_CLAUSE_END`).
    So "Tell me when Omar's birthday is", "Can you tell me where Layla
    works?" and "قل لي متى عيد ميلاد عمر" ask about the member, and anyone's
    statement answers them (the stage 2 re-review's M2)."""
    global _SAID
    from kazma_core.documents.arabic import fold_for_search
    from kazma_core.memory.speakers import _words

    if _SAID is None:
        def folded(words: str) -> frozenset[str]:
            return frozenset(fold_for_search(w).lower() for w in words.split())

        she_or_you, asked_after, tells = (folded(_SAID_SHE_OR_YOU_WORDS), folded(_SAID_ASKED_AFTER_WORDS),
                                          folded(_SAID_TELLS_WORDS))
        _SAID = _Saying(folded(_SAID_WORDS) | she_or_you | asked_after | tells, she_or_you, asked_after, tells,
                        fold_for_search(_CALLING_AR).lower(), folded(_SAID_OBJECT_AR))
    named = frozenset(names)
    women = frozenset(w for w, g in (genders or {}).items() if g == "f")
    return any(_names_a_speaker(_words(clause), named, _SAID, women)
               for clause in _CLAUSE_END.split(str(question or "")))


def _names_a_speaker(words: list[str], named: frozenset[str], saying: _Saying, women: frozenset[str]) -> bool:
    """Whether a word of saying in *words* (one clause, folded) has one of
    *named* for its subject (:func:`asks_what_someone_said`), by the lists
    of *saying*; *women*: the name words of members recorded as women."""

    def is_name(at: int) -> bool:
        return 0 <= at < len(words) and words[at] in named and not (at > 0 and words[at - 1] == saying.calling)

    def no_subject_after(at: int) -> bool:
        """Nothing after the word of saying at *at* is its subject."""
        rest = [w for w in words[at + 1:at + 4] if w not in _BETWEEN_AR]
        return not rest or rest[0] in saying.objects

    def hers(word: str, at: int) -> bool:
        """A form that is also "you" is the name's only for a woman."""
        return word not in saying.she_or_you or words[at] in women

    for i, word in enumerate(words):
        if word not in saying.said:
            continue
        if word.isascii():
            if is_name(i - 1) or (is_name(i - 2) and words[i - 1] in _BETWEEN_EN):
                return True
            continue
        before = i - 1 if is_name(i - 1) else i - 2 if is_name(i - 2) and words[i - 1] in _ASKING_AR else None
        if before is not None and (word in saying.tells or no_subject_after(i)) and hers(word, before):
            return True
        after = i + 1 if is_name(i + 1) else i + 2 if is_name(i + 2) and words[i + 1] in _BETWEEN_AR else None
        if after is None:
            continue
        asked_first = i > 0 and words[i - 1] in _ASKING_AR
        if (word in saying.asked_after or word in saying.she_or_you) and not asked_first:
            continue
        # "أخبرت ليلى" is as often "I told Layla": she told it only when
        # whom she told follows her name ("ماذا أخبرت فاطمة أمها؟").
        told = words[after + 1] if after + 1 < len(words) else ""
        if word in saying.tells and word in saying.she_or_you and (
                not told or told in saying.objects or told in _BETWEEN_AR):
            continue
        if hers(word, after):
            return True
    return False


def _talk_terms() -> frozenset[str]:
    global _TALK_TERMS
    if _TALK_TERMS is None:
        from kazma_core.memory.query_terms import content_terms

        _TALK_TERMS = frozenset(content_terms(f"{_TALK_WORDS} {_TALK_NOUNS}"))
    return _TALK_TERMS


_TALK_TERMS: frozenset[str] | None = None


def _role_and_text(message: Any) -> tuple[str, str]:
    from kazma_core.memory.consolidator import message_text

    if isinstance(message, dict):
        return str(message.get("role") or ""), message_text(message.get("content"))
    role = str(getattr(message, "type", "") or getattr(message, "role", "") or "")
    return ("user" if role == "human" else role), message_text(getattr(message, "content", ""))


def earlier_user_texts(messages: Sequence[Any] | None, *, limit: int = 3) -> list[str]:
    """The user's messages before the latest one, oldest first, at most
    *limit*: what a follow-up goes on from (:func:`standalone_query`)."""
    said = [text for role, text in map(_role_and_text, messages or []) if role == "user" and text]
    return said[:-1][-limit:] if limit > 0 else said[:-1]


def turns_in_context(messages: Sequence[Any] | None, *, max_tokens: int) -> frozenset[str]:
    """``limits.turn_key`` of each user message the model reads in the
    conversation itself: the newest messages within *max_tokens* (four
    characters a token, the trim's own estimate), the latest message left
    out (it is not a memory yet). Recall leaves the chat's own memories of
    them out of its block (part F: they were boosted into it a second time)."""
    from kazma_core.memory.limits import turn_key

    budget = max(0, int(max_tokens)) * 4
    kept: set[str] = set()
    seen_latest = False
    for role, text in map(_role_and_text, reversed(list(messages or []))):
        budget -= len(text)
        if budget < 0:
            break
        if role == "user" and text:
            if not seen_latest:
                seen_latest = True
                continue
            kept.add(turn_key(text))
    return frozenset(kept)
