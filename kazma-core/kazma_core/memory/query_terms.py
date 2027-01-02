"""The content words of a question, for memory's keyword search (Stage 2, R2).

Memory's keyword channel ORed every token of two or more characters,
stopwords included, and fell back to substring LIKE when that found nothing.
So "What is my dog's name?" matched every memory containing "what", "is" or
"my", and "run out" matched "about". Those hits took ranks in the fusion and
outvoted the memory whose meaning matched the question (measured on the
retrieval benchmark, ``memory/benchmark.py``: 25% of paraphrased questions
found their answer).

:func:`content_terms` keeps the words that carry the question: English and
Gulf/Modern-Standard Arabic stopwords dropped, Arabic folded with
``documents.arabic.fold_for_search`` (the one home of Arabic search policy),
possessive "'s", a light English plural and the Arabic definite article
stripped. :func:`coverage` is the share of a question's content words (by
rarity) that a memory's text contains; a question's Arabic word also meets
the memory's word without the preposition or the "my" it was asked with
(:func:`_asked_forms`) -- in the keyword index's words (:func:`search_terms`)
and the words a long memory is cut around (:func:`word_spans`) as well.
"""

from __future__ import annotations

import contextlib
import contextvars
import functools
import math
import os
import re
from collections.abc import Collection, Iterable, Iterator, Mapping
from types import MappingProxyType

from kazma_core.documents.arabic import fold_for_search

__all__ = ["PREFIX_LEAVES", "any_word_match", "asked_forms", "closed_word", "closed_words_apart", "content_terms",
           "coverage", "prefix_forms", "mentions", "normalised_once", "normalised_word", "search_terms", "without_prefix",
           "text_words", "word_term", "mention_start", "whole_mention", "person_terms", "transcript_terms"]

#: A word: letters and digits, hyphen-joined ("wi-fi", "zx4-91q") -- an
#: underscore separates, as it does in the full-text index, so a slug like
#: "platform_team" is the words "platform" and "team".
_TOKEN = re.compile(r"[^\W_]+(?:-[^\W_]+)*", re.UNICODE)
#: An English contraction, written apart before a text is split (2026-12):
#: its ending after a letter and an apostrophe -- straight, curly or the
#: modifier letter -- comes off ("I've", "you're", "we'll", "she'd", "I'm",
#: "Sara's"), and "n't" is "not" beside its word ("didn't" is "did not";
#: "can't", "won't", "shan't", "ain't" their verb's). The token rule splits
#: at the apostrophe, so "List every flight number I've given you." asked
#: for "ve", and "didn", "don", "haven" were a question's words (an outside
#: review). Never in the token rule itself: an earlier fix joined a word
#: across its apostrophe there -- "O'Brien" one word, two in the keyword
#: index -- and a locked row fell and the question bounds broke.
_CLITIC = re.compile(r"(?<=[A-Za-z])['’ʼ](?:ve|re|ll|d|m|s)\b", re.IGNORECASE)
_NOT = re.compile(r"\b([A-Za-z]+?)n['’ʼ]t\b", re.IGNORECASE)
_NOT_VERBS = MappingProxyType({"ca": "can", "wo": "will", "sha": "shall", "ai": "is"})


def _not_apart(m: re.Match[str]) -> str:
    stem = m.group(1)
    return f"{_NOT_VERBS.get(stem.lower(), stem)} not"


def text_words(text: str) -> list[str]:
    """The words of *text* by the token rule (:data:`_TOKEN`), an English
    contraction written apart first (:data:`_CLITIC`, :data:`_NOT`): "I've
    read" is "I", "read"; "didn't" is "did", "not". The one split of a text
    into words -- the keyword index's words, the words a long memory is cut
    around, the list tools' asked words (``word_search``) and an event's
    forms -- but for :func:`content_terms`, recall's evidence share, which
    keeps the token rule as it was (see there;
    ``tests/test_memory_contractions.py`` finds every other). A text with no
    apostrophe reads exactly as the token rule reads it, at its cost."""
    if "'" in text or "’" in text or "ʼ" in text:
        text = _CLITIC.sub("", _NOT.sub(_not_apart, text))
    return _TOKEN.findall(text)

_EN_STOPWORDS = frozenset(
    """a an the and or but if then so of to in on at by for from with about as into over under
    is are was were be been being am do does did done doing have has had having i me my mine we us
    our ours you your yours he him his she her hers it its they them their theirs this that these
    those there here what which who whom whose when where why how can could should would will
    shall may might must not no yes any some all each every just also too very really much many
    more most less least than please tell know say said get got go going gone let now still yet
    ever again one ones thing things something anything nothing way it's i'm i've i'd isn't don't
    doesn't didn't won't can't what's where's when's who's
    while during because until though although whether upon onto via
    before between since only other another others same such both few without""".split()
)
_AR_STOPWORDS_RAW = """في من على الى إلى عن مع هذا هذه ذلك تلك التي الذي اللي هو هي هم انا أنا انت أنت
نحن و او أو ثم شنو وش ايش إيش شلون كيف متى وين أين اين ليش لماذا هل ما ماذا كم حق حقي حقك يا لي
لك له لها عند عندي كان كانت يكون تكون بين قبل بعد كل بس شي شيء فيه فيها منه منها اي أي
يمكن يمكنني يمكنك يمكنه يمكننا بامكاني بامكانك قمت قام قامت بما عليه عليها عليهم عنه عنها عنهم
معه معها معهم لدي لديك لديه لديها لدينا كنت كنا كانوا انك انه انها انني انهم ان حيث
ذو ذات منذ مجرد قد لقد سوف أيضا ايضا تقدر شو
خلال أثناء عشان علشان لأن لكن ولكن حتى كذا يعني هذي هاذي هذول هذولا ولا لما بينما عندما لدى
لا لم لن ليس ليست مو مش هنا هناك فقط غير غيره غيرها دون بعض جدا كثير اني بهذا بهذه لهذا لهذه كهذا كهذه لازم واحد
معي معنا معك معكم عني عنك منا منك منكم فيك فيكم فيهم بك بهم لنا لكم لهم إليها اليها إليك اليك إليهم اليهم عليك عليكم علينا
عندك عندنا عندكم عندهم عنده عندها قبلها بعده بعدها بينهم بينها للذي للتي بالذي بالتي أولئك اوليك هؤلاء هولاء لو"""
#: The last three lines (C3 of the recall fixes plan, 2026-12-02): Modern
#: Standard Arabic's function words -- "can you", "did" (قمتُ بـ), "with
#: what", a preposition with its pronoun, "have" (لدي, the twin of عندي),
#: "was", "that", "since", "just" -- and Gulf's "can you" and "what".
#: They counted as content words, so an MSA question had more
#: words to hold than its English twin (18 against 11) and a lower
#: coverage for the same memory. Measured on the parallel set and left out:
#: "عدد" ("كم عدد إخوتي" finds a memory that says "عدد إخوتي"), "به" and
#: "بها" (the memory says them too), and "إذا" (the Knowledge benchmark's
#: words-only lane showed one more chunk for "متى يذكّر النظام العميل إذا ما
#: دفع؟"). Written folded where the fold changes a word ("ان" is أن and إن).
#: The last line of each list (2026-12): conjunctions and the words that
#: join a clause -- "while", "during", "because", "until"; "خلال", "أثناء",
#: "عشان", "لأن", "لكن", "حتى", "يعني", "هذي", "ولا", "لما" -- counted as
#: content words, so a long question's common words held as much of it as
#: the rare name it asked about, and a memory holding only that name fell
#: under the half a words-only search needs.
#: The line of each list after those (K050, 2026-12-22): the words one list
#: held and its twin did not. "قبل", "بين", "منذ" were dropped and "before",
#: "between", "since" were not; "not", "here", "with them", "very" were
#: dropped and "لا", "هنا", "معهم", "جدا" were not. A memory of nothing but
#: such words took the place of the one that holds the question's own.
#: "على" (on) is not in it: folded, it is the name "علي", which counted as
#: nothing in "وين يسكن علي؟" where "Where does Ali live?" asks for Ali. The
#: preposition is read as written (:data:`_ON`), before the fold. "قبله" and
#: "إليه" are left out for the same fold: "القبلة" (the qibla), "آلية" (a
#: mechanism). So is "بدون": "البدون" are Kuwait's stateless. "قال", "قالت", "قلت" are left out though "said" is in: without
#: "قالت" the locked speakers' "شنو قالت ليلى عن الحفلة؟" showed a thank-you
#: to ليلى above the turn about the party (Arabic mrr 1.0 -> 0.95). "after"
#: is left out though "بعد" is in: the locked Knowledge question "How do I get
#: my objects into cheaper storage automatically after a month?" needs it.
_AR_STOPWORDS = frozenset(fold_for_search(w) for w in _AR_STOPWORDS_RAW.split()) - {fold_for_search("على")}
_MARKS = "[\u064b-\u0652]*"
_ON = re.compile(rf"(?<!\w)(?:[وف]{_MARKS})?ع{_MARKS}ل{_MARKS}ى(?!\w)")
#: Words that only look like one of the list behind "and"/"so" or a
#: preposition, folded: understanding, a film, a guardian, an illusion, a
#: governor, my son ("ولدي", not "و" + "لدي") and his forms, a municipality,
#: our two countries, actual, astronomy, a villa, so-and-so, lost, a van,
#: Wi-Fi's "فاي", "fine". Read off every reading the lists allow (K050): a
#: word added to a list is looked for here behind each prefix.
_AR_OWN_WORDS = frozenset("""فهم فلم ولي وهم والي ولدي ولديك ولدينا ولديه ولديها بلديه بلديك بلدينا بلديها
فعليه فلك فله فلان فقد فان فاي فاين""".split())


@functools.lru_cache(maxsize=8192)
def _common(word: str) -> bool:
    """Whether *word* (folded) says nothing of what a question is about: a
    word of either list, or an Arabic one behind the prefixes written onto it
    ("وهو" is "and he", "لهذا" "for this"), which English writes apart
    (:func:`closed_word`, the one reader)."""
    if word in _EN_STOPWORDS or word in _AR_STOPWORDS:
        return True
    if word.isascii() or closed_word(word, _AR_OWN_WORDS)[1]:
        return False
    return bool(closed_word(word, _AR_STOPWORDS)[1])


def only_as_written(word: str) -> bool:
    """Whether the name *word* (folded) is a small word too, in either
    language: "will", "علي" (:data:`_ON`). Its spelling in the text tells which."""
    return word == fold_for_search("على") or not content_terms(word, digits=True)


#: Arabic writes the article onto the word, and a conjunction (و ف) and a
#: preposition (ب ك ل) onto that: "وبالقهوة" is "and with the coffee". The
#: article forms are stripped when what is left is still a word; a bare
#: one-letter prefix is not (many words begin with those letters), but
#: :func:`mentions` lets one precede a word the one rule lets it come off
#: (:func:`proclitic`).
_AR_ARTICLES = tuple(
    sorted(
        {c + p + "ال" for c in ("", "و", "ف") for p in ("", "ب", "ك")}
        | {c + "لل" for c in ("", "و", "ف")},
        key=len,
        reverse=True,
    )
)


#: The letters an Arabic article form begins with (:data:`_AR_ARTICLES`): a
#: word that begins with none of them has none to take off.
_AR_ARTICLE_FIRST = frozenset(article[0] for article in _AR_ARTICLES)

#: What one recall has normalised (:func:`normalised_once`): each distinct
#: text's content words and each distinct word's normal form, by what was
#: asked. None outside such a block: every call works it out again.
_NORMALISED: contextvars.ContextVar[dict[str, dict[object, object]] | None] = contextvars.ContextVar(
    "kazma_normalised_once", default=None)


@contextlib.contextmanager
def normalised_once() -> Iterator[None]:
    """Within the block, each distinct text's content words
    (:func:`content_terms`) and each distinct word's normal form
    (:func:`normalised_word`) are worked out once (C4 of the recall fixes
    plan, 2026-12-03). At ten times the store one recall normalised 44,090
    words, the same few thousand over and over, in every lane that reads a
    candidate and again for the block's cut (finding 25). Held for the block
    alone and dropped when it ends: nothing outlives a recall, a forgotten
    memory's words included. Both are pure functions of what they are given,
    so a result read from the memo is the one worked out
    (``tests/test_recall_statement_count.py`` runs every benchmark store
    with it and without it)."""
    token = _NORMALISED.set({"words": {}, "texts": {}})
    try:
        yield
    finally:
        _NORMALISED.reset(token)


def normalised_word(token: str) -> str:
    """*token* (folded) without a possessive, the Arabic article and what is
    written before it, or a light English plural. Once per word inside
    :func:`normalised_once`."""
    memo = _NORMALISED.get()
    if memo is None:
        return _normalised_word(token)
    words = memo["words"]
    held = words.get(token)
    if held is None:
        held = words[token] = _normalised_word(token)
    return str(held)


def _normalised_word(token: str) -> str:
    t = token.strip("-_")
    if t.endswith("'s"):
        t = t[:-2]
    if t and t[0] in _AR_ARTICLE_FIRST:  # only an Arabic word can begin with an article form
        for article in _AR_ARTICLES:
            if t.startswith(article) and len(t) - len(article) >= 3:
                t = t[len(article):]  # "القهوة" and "والقهوة" are "قهوة"
                break
    if t.isascii() and len(t) > 3 and t.endswith("s") and not t.endswith(("ss", "us", "is")):
        t = t[:-1]  # a light plural: "vaccines" is "vaccine"
    return t


def content_terms(text: str, *, digits: bool = False) -> list[str]:
    """The question's content words, folded and de-duplicated, in order.

    *digits*: keep a number of one digit too ("week 4", "room 7"): among
    near-identical memories it is the word that tells them apart (recall's
    evidence ranking, part F). Off for every other reader: a lone digit is
    noise to a keyword index and a summary's grouping. Once per text inside
    :func:`normalised_once`."""
    memo = _NORMALISED.get()
    if memo is None:
        return _content_terms(text, digits)
    texts = memo["texts"]
    key = (text, digits)
    held = texts.get(key)
    if held is None:
        held = texts[key] = tuple(_content_terms(text, digits))
    return list(held)  # type: ignore[arg-type]


def _content_terms(text: str, digits: bool) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    # The token rule as it was, a contraction's fragment and all (declared in
    # ``tests/test_memory_contractions.py``): these words are recall's
    # evidence share (``coverage``), and without the fragment the scale
    # lock's list questions each showed one more weak line ("...books
    # you've recommended": a turn holding only "book"; "List everything I've
    # told you...": one holding only "list"), precision 0.4384 -> 0.4378.
    # The fragment raised the bar it should not; lowering it is a measured
    # change of its own (2026-12-12), never a side effect of this split.
    for raw in _TOKEN.findall(fold_for_search(_ON.sub(" ", text or ""))):
        if _common(raw):
            continue
        term = normalised_word(raw)
        short = len(term) < 2 and not (digits and term.isdigit())
        if short or term in _EN_STOPWORDS or term in _AR_STOPWORDS or term in seen:
            continue
        seen.add(term)
        out.append(term)
    return out


def search_terms(text: str, *, asked: str = "", names: Collection[str] = ()) -> list[str]:
    """The words a keyword index should be asked for, per content word.

    The question's own spelling (lower-cased), plus its folded and
    normalised form when that differs: memory's full-text index holds the
    text as written, so a folded form alone would miss an unfolded Arabic
    word, and a raw form alone would miss the plural or the article.

    *asked*: the question as written, when *text* holds its words: after
    them, the forms the question asked its Arabic words with
    (:func:`_asked_forms`, the rule :func:`coverage` reads) -- "كلبي" is
    also "كلب", "لمتحف" also "متحف" -- each in the question's own spelling
    and folded, as a word is (:func:`_as_written`). After every word, never
    in a word's place: a reader that keeps the first few (the mirror keeps
    eight) keeps the words it kept before. Without them the index held no
    "كلب" for "ما اسم كلبي؟" where "What is my dog's name?" asks "dog" (C3
    of the recall fixes plan, 2026-12-03). "" (the default): the
    words alone -- an operator's search box, or words that already hold a
    question's forms; every caller says which
    (``tests/test_memory_asked_word_forms.py``). *names*: the space's
    people's names, as :func:`coverage` reads them.
    """
    forms = _asked_forms(asked, frozenset(names)) if asked else {}
    spelled: list[str] = []
    then_forms: list[str] = []
    for raw in text_words(_ON.sub(" ", text or "").lower()):
        folded = fold_for_search(raw)
        if _common(folded):
            continue
        term = normalised_word(folded)
        if len(term) < 2 or term in _EN_STOPWORDS or term in _AR_STOPWORDS:
            continue
        spelled += (raw.strip("-_"), term)
        then_forms += (variant for form in sorted(forms.get(term, ())) for variant in (_as_written(raw, form), form))
    return [spelling for spelling in dict.fromkeys((*spelled, *then_forms)) if len(spelling) >= 2]


def any_word_match(text: str, *, together: bool = True) -> str:
    """An FTS5 expression for a search box that lists what holds ANY word of
    *text*: its content words (:func:`search_terms`: the stopwords of both
    languages dropped), each in its spellings, OR-joined (a word of letters
    and digits bare, any other quoted); "" when it holds none (the caller
    then reads what was typed as written).

    2026-12 (found on the live install): the Memory page's facts and things
    ORed every typed word, "by", "the", "في" and "من" too, so a search for
    "the book by Tolkien" listed every fact that says "the" and the one
    about Tolkien was lost among them. The words typed as an operator wrote
    them, no question's forms (``asked=""``). Words typed as one
    ("user_memory_system", an id) are one thing: a phrase of all of them, as
    ``word_search.Asked`` reads them, never each word alone ("user" is the
    subject of every fact) -- the facts search. *together* False: each word
    of an id is a word of its own, so a search for "kazma_ai_admin" lists
    "grok_admin" too, the named id first (the things search, 2026-10-03)."""
    words: list[str] = []
    for piece in (text or "").split():
        joined = text_words(piece.lower())
        if together and "_" in piece and len(joined) > 1:
            words.append(" ".join(joined))
        else:
            words += search_terms(piece, asked="")
    return " OR ".join(w if w.isalnum() else f'"{w}"'
                       for w in dict.fromkeys(w.replace('"', "") for w in words) if w)


def _as_written(word: str, form: str) -> str:
    """*form* -- folded, a form :func:`_asked_forms` found for *word* -- in
    *word*'s own spelling: the full-text index holds a memory as it was
    written and folds no Arabic letter, so "اطروحه" finds no "أطروحة"
    (measured on SQLite's index, 2026-12-03). The closed taa a "my" opened
    is written closed again ("أطروحتي" is "أطروحة"), and an alef before "my"
    is the alef maqsura it was ("مستشفاي" is "مستشفى"). *form* itself when
    *word* does not fold letter for letter, or holds no such stretch."""
    from kazma_core.memory.word_search import unmarked

    plain = unmarked(word)
    folded = fold_for_search(plain)
    if len(folded) != len(plain):
        return form
    at = folded.find(form)
    if at != -1:
        return plain[at:at + len(form)]
    for folded_end, opened, written_end in (("ه", "ت", "ة"), ("ي", "ا", "ى")):
        at = folded.find(form[:-1] + opened) if form.endswith(folded_end) else -1
        if at != -1:
            return plain[at:at + len(form) - 1] + written_end
    return form


def mentions(text: str, words: Iterable[str]) -> bool:
    """Whether *text* contains one of *words* at the start of a word.

    SQL ``LIKE '%w%'`` is a substring test ("out" is in "about"): keyword
    fallbacks prefilter with it and confirm here. Prefix-of-word, like the
    FTS query, so "vaccine" still finds "vaccines"; an Arabic word may carry
    the article or a one-letter conjunction or preposition ("اسماء" finds
    "الأسماء", and "وبالقهوة" holds "قهوة").
    """
    words = list(words)
    short_words = [re.escape(w) for w in words if 0 < len(w) < 3]
    branches = [before + "(?:" + "|".join(group) + ")" for before, group in _by_proclitic(words).items()]
    if short_words:
        branches.append("(?:" + "|".join(short_words) + ")")
    if not branches:
        return False
    pattern = re.compile(r"(?<!\w)(?:" + "|".join(branches) + ")", re.UNICODE)
    raw = (text or "").replace("_", " ")  # a slug's words are words (see _TOKEN)
    return bool(pattern.search(fold_for_search(raw)) or pattern.search(raw.lower()))


# Names also used as everyday words. Without a person cue, keep the
# ordinary reading as well as the name (including a short name's prefix).
_ALSO_WORDS = frozenset("""
عمر عامر عماد عمران امير اميره امين امنه اماني ايمان ايمن محمود حسام محسن احسان خالد خالده خلود خليل خليفه خلف
سالم سليم سلطان هند سماح سعد سعيد مساعد ناصر نصر منصور فهد فيصل فرح فريد فريده فجر فارس نور نادر هبه هادي اسماء
اسرار اشواق احلام اكرم بدر باسم باسل بشير بشري بيان جمال جميل جميله جابر جواد جواهر جلال جهاد حبيب حكيم حنان
حنين حصه دلال دعاء راشد رشيد رايد رامي رحمه رضا زين زينه زياد سيف شهد شوق شريف صالح صلاح صباح صقر صفاء
طارق طاهر عادل عاصم عاطف عزيز عزيزه عهود عواطف غازي غدير قاسم كريم كمال لطيف لطيفه منير منيره منال مشعل
مبارك مراد مرام مالك نعيم نضال وليد وفاء وسام ياسر ياسمين يحيي يزيد يزن
""".split())

# Other words that only look like a word with one of the endings below, and
# names no table holds. The names of name_alphabets are other words too.
_OTHER_WORDS = tuple("""
officer corner shower flower former number tower offer counter mother brother better summer ladder matter hammer
bitter copper dinner banner rubber pepper forest arrest evening news apartment department basement witness business
county country treaty brandy battery livery inventory party study belly bully pasty penny panty jelly fairy wally
pony jacky billy ricky randy question important importance mineral listen chicken compassion martini nursery ready
sizeable agreeable message bandage alias victory adams williams stephens stevens edwards richards emily carly
andrei curtis hanan amani layan lucas
بابا بحرين لبنان زيتون تمرين حسنين رياضي رياضيه رياضيين رياضيات
امينه سالمه راشده صالحه عادله كريمه نجيبه زكيه وسميه بدريه شكريه
""".split())

# Forms that no ending gives, each found by a word it begins with.
_IRREGULAR = tuple("""
action actions active actor actors actress editor editors edition children eaten beaten fallen given taken mistaken
driven known grown shown thrown drawn blown heard burnt learnt dreamt meant dealt weight weights complaint complaints
growth warmth health failure failures bakery cancellation photographer photographers photography
""".split())

# Endings that build a word from another ("direct": "director"), by the
# letters it needs first.
_BUILT = {
    3: "ness ful fully less yer yers ist ists",
    4: "y ly en ish i is ian ians hood able age ages",
    5: "or ors ion ions ation ations ant ants ent ents ance ence ity ities ies al ally als ive ives ous ic ship ships"
       " ure ee ees ese ize ized",
}
# Short words of a place or a time that take the ending of belonging.
_SHORT_BELONGS = frozenset("مصر يمن قطر هند صين وطن يوم شهر".split())


def transcript_terms(question: str, limit: int) -> list[str]:
    """Retain a name's final s and distinguish asked plurals from literal
    words ending in e. Dropping s alone turns James into Jame and boxes
    into boxe, which would accept boxer as a form of boxes."""
    from kazma_core.memory import name_alphabets
    from kazma_core.memory.chat_history import LONGEST_SPELLED

    chat_terms = sorted(content_terms(question), key=len, reverse=True)[:limit]
    spellings = set(text_words(fold_for_search(question)))
    for i, term in enumerate(chat_terms):
        full = term + "s"
        if term.isascii() and len(full) <= LONGEST_SPELLED and full in spellings and (
            full.endswith(("ies", "xes", "zes", "ches", "shes", "sses", "buses")) or name_alphabets.in_arabic(full)
        ):
            chat_terms[i] = full
    return chat_terms


def person_terms(question: str, chat_terms: Iterable[str]) -> frozenset[str]:
    """Keep the question's evidence of a person before discarding stopwords."""
    from kazma_core.memory import name_alphabets
    from kazma_core.memory.question_shape import asks_what_someone_said

    question_words = text_words(fold_for_search(question))
    named = {"هند"}.intersection(question_words)  # «الهند» is India
    introductions = {"mr", "mrs", "ms", "named", "friend", "صديقي", "صديقتي", "اسمه", "اسمها", "منو"}
    for i, candidate in enumerate(question_words):
        if i and (question_words[i - 1] in introductions
                  or question_words[max(0, i - 2):i] in (["who", "is"], ["who", "was"], ["من", "هو"], ["من", "هي"])):
            named.add(candidate)
    # A capital in mid-sentence can distinguish Mark from a mark.
    for m in name_alphabets._CAPITAL.finditer(question):
        word = m[0].lower()
        if m.start() and (word == "mark" or word in name_alphabets._ENGLISH_WORDS):
            named.add(word)
    return frozenset(t for t in chat_terms if t in named or asks_what_someone_said(question, [t]))


def _english_forms(term: str) -> tuple[str, str]:
    """A common probe and a closed set of spellings, never a bare cut stem."""
    if term.endswith("ies") and len(term) >= 4:
        return term[:-3], f"{term[:-3]}(?:y|ies?)"
    if term.endswith("es") and len(term) >= 4:
        return term[:-2], f"{term[:-2]}(?:es)?"
    forms = {term, term + "s", term + "ment", term + "ments"}
    if term.endswith("e") and not term.endswith("ee"):
        forms.update((term[:-1] + "ment", term[:-1] + "ments"))
    if term.endswith(("s", "x", "z", "ch", "sh", "o")):
        forms.add(term + "es")
    for ending in ("ed", "ing", "ings", "er", "ers", "est"):
        stem = term
        if term.endswith("e"):
            if not ending.startswith("i") or not term.endswith(("ee", "ye", "oe")):
                stem = term[:-1]
        elif term.endswith("y") and term[-2] not in "aeiou" and not ending.startswith("i"):
            stem = term[:-1] + "i"
            forms.add(stem + "es")
        elif len(term) >= 3 and term[-1] in "bcdfghklmnprstz" and term[-2] in "aeiou" and term[-3] not in "aeiou":
            forms.add(term + term[-1] + ending)
        forms.add(stem + ending)
    forms.update(term + ending for least, built in _BUILT.items() if len(term) >= least for ending in built.split())
    if term.endswith("a"):  # India: Indian
        forms.update((term + "n", term + "ns"))
    forms.update(word for word in _IRREGULAR if word.startswith(term))
    return os.path.commonprefix(list(forms)), "(?:" + "|".join(sorted(forms)) + ")"


def _arabic_forms(term: str) -> tuple[str, str]:
    """Nominal endings and verb endings, with at most one attached pronoun."""
    from kazma_core.memory import question_shape, word_search

    owner = f"(?:{word_search._WHOSE}|هن|كن|كي|ج|چ)"
    # A verb takes ني for "me", never the possessive ي. The count
    # reader's endings include some objects already attached.
    obj = f"(?:(?!ي){owner}|ني)"
    past = "|".join(e for e in question_shape._KAM_VERB_ENDS if not e.endswith(("ها", "ني")))
    verb = f"(?:{past}|تما|تم|تن|توا|تي|تا|ن|و|ون|ين|ان){obj}?"
    # "Brought me" is one word in the dialect: جابلي, قالتلي.
    verb = f"(?:{verb}|[تو]?ل(?:ي|ك|ج|نا|هم|كم|ها)|[تو]له)"
    if term not in _ALSO_WORDS:  # a bare dual alef also starts other names (نور / نورا)
        verb = f"(?:{verb}|ا{obj}?)"
    if term in _SHORT_BELONGS or (len(term) >= 4 and term not in _ALSO_WORDS):
        # كويتية, كويتيين; and a plural that lost its noon: موظفينا.
        verb = f"(?:{verb}|ي(?:ين|ون|ات|ه|ا|نا|هم|كم|ها|ك))"
    feminine = f"(?:{word_search._TAA}|{word_search._OPEN_TAA}(?:{owner}|ان|ين)|ات{owner}?)"
    body = term + f"(?:{feminine}|{owner}|ني|{verb})?"
    # A closed taa opens before a pronoun or dual, and gives way to ات
    # in the plural. Keep these three readings together in either direction.
    base = re.sub(word_search._OPEN_TAA + f"(?:{owner}|ان|ين)$", word_search._TAA, term)
    if len(base) >= 3 and base.endswith(word_search._TAA):
        start, other = base[:-1], base[:-1] + feminine
    elif singular := _one_of(term):
        start, other = singular, singular + f"{feminine}?"
    elif term.endswith(("ان", "ين", "ون")) and len(term) - 2 >= PREFIX_LEAVES:
        start, other = term[:-2], term[:-2] + "(?:ان|ين|ون)?"
    elif len(term) >= 4 and term.endswith(word_search._MY):
        start, other = term[:-1], f"{term[:-1]}ا{word_search._MY}"
    else:
        return term, body
    return start, f"(?:{other}|{body})"  # باكستان is no pair of anything, and انتبه no feminine


@functools.lru_cache(maxsize=128)
def _whole_word(term: str, person: bool = False) -> tuple[str, re.Pattern[str]]:
    """The common start to retrieve, and the whole word to confirm on folded
    text. Only for bounded content terms. A name can carry a prefix even
    when short, but takes no noun endings. This is evidence for search only."""
    from kazma_core.memory import name_alphabets, word_search

    arabic = name_alphabets.is_a_name(term)
    latin = term.isascii() and name_alphabets.in_arabic(term)
    strict = person or (arabic and term not in _ALSO_WORDS) or (latin and term not in name_alphabets._ENGLISH_WORDS)
    before = ""
    start, body = term, re.escape(term)
    if not term.isascii():
        before = f"(?:{_AR_LETTER}|{_AR_ARTICLE})?" if arabic or person else proclitic(term)
    if not strict:
        if term.isascii() and term.isalpha() and len(term) >= 3:
            start, body = _english_forms(term)
        elif term.isalpha() and "\u0600" <= term[0] <= "\u06ff" and len(term) >= 3:
            start, body = _arabic_forms(term)
        else:
            return term, word_search._word_pattern(term, [term], whole=True)
        others = [w[:-1] + "(?:y|ies)" if w.endswith("y") else w + "s?"
                  for w in (*_OTHER_WORDS, *name_alphabets._names()[0]) if w.startswith(start)]
        others = [w for w in others if not re.match(w, term)]  # the word asked is no other word
        if others:
            body = rf"(?!(?:{'|'.join(others)})(?!\w)){body}"
    return start, re.compile(rf"(?<!\w){before}{body}(?!\w)")


def mention_start(term: str) -> str:
    """What every whole mention of this folded content term contains."""
    return _whole_word(term, False)[0]


def whole_mention(text: str, term: str, *, person: bool = False) -> bool:
    """Confirm a single bounded content term, including its word end.

    Unlike the keyword index's ``mentions``, a transcript hit may be the
    only evidence. Keep the preposition apart from Ali before folding.
    """
    raw = text.replace("_", " ")
    folded = raw.lower() if raw.isascii() else fold_for_search(_ON.sub(" ", raw))
    return bool(_whole_word(term, person)[1].search(folded))


@functools.lru_cache(maxsize=64)
def _word_pattern(terms: frozenset[str]) -> re.Pattern[str] | None:
    """A word that begins with one of *terms* of three letters or more, an
    Arabic word with its article or one-letter prefix first (the rule of
    :func:`mentions`); the longest term first."""
    long_words = sorted((w for w in terms if len(w) >= 3), key=lambda w: (-len(w), w))
    if not long_words:
        return None
    # One branch per proclitic, the longest term first in each and the
    # branch of the longest first: the term is the group that matched.
    return re.compile("|".join(f"{before}({'|'.join(group)})" for before, group in _by_proclitic(long_words).items()),
                      re.UNICODE)


def _by_proclitic(words: Iterable[str]) -> dict[str, list[str]]:
    """*words* of three letters or more, escaped, by what may stand before
    each (:func:`proclitic`), in their order."""
    out: dict[str, list[str]] = {}
    for word in words:
        if len(word) >= 3:
            out.setdefault(proclitic(word), []).append(re.escape(word))
    return out


def word_term(word: str, terms: frozenset[str]) -> str | None:
    """Which of *terms* (``content_terms``) the word *word* holds, or None.

    *word* is one word of a text, folded (``fold_for_search``) and read by
    the same token rule as a question. A word holds a term when it is that
    term once normalised (its article, possessive or light plural off), or,
    for a term of three letters or more, when it begins with the term after
    an Arabic article or one-letter prefix -- :func:`mentions`' rule, so a
    memory's "vaccines" and "وبالقهوة" hold the question's "vaccine" and
    "قهوه". What the recall block cuts a long memory around (W1a)."""
    term = normalised_word(word)
    if term in terms:
        return term
    pattern = _word_pattern(terms)
    if pattern is None:
        return None
    m = pattern.match(word)
    return m.group(m.lastindex or 0) if m else None


def word_spans(text: str, terms: frozenset[str],
               forms: Mapping[str, str] | None = None) -> list[tuple[int, int, str]]:
    """Where *text* holds each of *terms*: (start, end, term) per word that
    holds one (:func:`word_term`), in order, the positions those of *text*
    as written (a word is folded on its own: folding the whole text would
    move them). *forms*: a form a question's word was asked with
    (:func:`asked_forms`) and that word -- a word holding the form holds the
    question's word, so the question's word counts once whichever form the
    memory says it in (C3)."""
    if not terms:
        return []
    out: list[tuple[int, int, str]] = []
    for m in re.finditer(r"\S+", text):
        chunk = m.group()
        folded = chunk.casefold() if chunk.isascii() else fold_for_search(_ON.sub(" ", chunk))
        for token in text_words(folded):
            if _common(token):
                continue
            term = word_term(token, terms)
            if term is not None:
                out.append((m.start(), m.end(), (forms or {}).get(term, term)))
    return out


def coverage(
    question_terms: Iterable[str],
    text: str,
    *,
    doc_freq: Mapping[str, int] | None = None,
    docs: int = 0,
    digits: bool = False,
    asked: str = "",
    names: Collection[str] = (),
) -> float:
    """The share of *question_terms* that *text* contains, weighted by rarity.

    With no *doc_freq* every term weighs the same. A rare word ("TP1352",
    "passport") counts for more than a common one ("time"). *digits*: the
    text's one-digit numbers are words too (:func:`content_terms`).

    *asked*: the question as it was written. A question's Arabic word then
    also meets the memory's word without the preposition or the "my" it was
    asked with (:func:`_asked_forms`): "ما هي سلالة كلبي؟" holds the memory's
    "كلب" as "What breed is my dog?" holds "dog" (C3, 2026-12-02). One way
    only: a memory's "سيارتي" is its speaker's car, which in a shared space is
    not the asker's. Read the other way too, it showed another member's car
    for "شنو سيارة عمر؟" and lost precision on the locked sets (measured).
    *names*: the space's people's names as written (``speakers.Room
    .all_names``), which no preposition comes off.
    """
    terms = list(question_terms)
    if not terms:
        return 0.0
    present = set(content_terms(text, digits=digits))
    # A memory's word written behind "and" / "so" ("ودبي", "فالمطعم" after
    # the article) holds that word, by the one rule for a one-letter prefix
    # (2026-12, a model consult's step 6): the keyword search and the cut
    # already read it so, and the share of the question it holds did not.
    present |= {bare for word in present if (bare := without_prefix(word, _AND_SO, frozenset(names)))}

    def weight(term: str) -> float:
        if not doc_freq or docs <= 0:
            return 1.0
        return math.log((docs + 1) / (doc_freq.get(term, 0) + 1)) + 1.0

    total = sum(weight(t) for t in terms)
    forms = _asked_forms(asked, frozenset(names)) if asked else {}
    held = (t for t in terms if t in present or not present.isdisjoint(forms.get(t, ())))
    return sum(weight(t) for t in held) / total if total else 0.0


#: "and" and "so", written onto the word after them in Arabic.
_AND_SO = frozenset("وف")
#: The fewest letters a one-letter Arabic prefix must leave for it to be set
#: aside -- one rule for every reader that compares what is left with another
#: word (:func:`without_prefix`). Three were too few: "لطيف" (kind) is no
#: "طيف" (a spectre), "اللجنة" no "جنه", "لقمة" no "قمه", "بكرة" (tomorrow) no
#: "كرة" (a ball), "لحية" (a beard) no "حية" (a snake) (the stage 2 third
#: review's M2 and its Low). "لمتحف" is still "متحف".
PREFIX_LEAVES = 4
#: The three-letter place names a one-letter prefix may still come off, the
#: one list (the stage 2 fourth review): "ساكن بدبي" holds "دبي" as "I live
#: in Dubai" holds "Dubai". Closed and declared -- a word of three letters
#: off it keeps its prefix ("بكرة" is no "كرة"), and so does a place left
#: off because, folded, a prefix and it are as often a word: "جده" ("وجده",
#: he found it; "لجده", to his grandfather), "قطر" ("بقطر", with a
#: diameter), "مصر" ("ومصر", and insisting), "عدن" ("وعدن", they promised),
#: "حمص" (chickpeas), "صور" (pictures) (the fifth review). Folded
#: (``fold_for_search``). ``tests/test_memory_prefix_rule.py`` knows it.
SHORT_PLACES = frozenset("دبي مكه".split())  # written folded: مكة


def without_prefix(word: str, prefixes: Collection[str], names: Collection[str] = frozenset()) -> str:
    """*word* (folded) without its first letter when that letter is one of
    *prefixes* and :data:`PREFIX_LEAVES` letters or more are left, or what is
    left is one of :data:`SHORT_PLACES`; "" when it is not, and for a word
    that is one of *names* (the space's people's names: "لطيفة" is only
    Latifa, never "طيفه"). The one rule for a one-letter Arabic prefix
    (§35): a question's forms here (:func:`_asked_forms`), the user's own
    words beside outside text (``outside_source``), and a memory's words
    (:func:`proclitic`); ``tests/test_memory_prefix_rule.py`` finds every
    reader of one."""
    if not word or word in names or word[0] not in prefixes:
        return ""
    rest = word[1:]
    return rest if len(rest) >= PREFIX_LEAVES or rest in SHORT_PLACES else ""


#: What may stand before an Arabic word of a memory that a question's word
#: is found in: the article and what is written before it ("وبالقهوة"),
#: before a word of three letters or more -- the article makes a noun of it
#: -- and a bare one-letter prefix ("بقهوة", "لمتحف"), before a word that
#: :func:`without_prefix`'s rule lets one come off -- "and" and "so" alone
#: too ("ساكن بين الكويت ودبي" holds "دبي" as "and Dubai" holds "Dubai"; the
#: fifth review). A memory's "بكرة" no longer holds a question's "كرة" (the
#: fourth review).
_AR_ARTICLE = "(?:[وف]?[بك]?ال|[وف]?لل)"
_AR_LETTER = "(?:[وف]?[بكل]|[وف])"


def proclitic(word: str) -> str:
    """The pattern of what may stand before *word* (folded) in a memory's
    text, by the one rule: the article, and a one-letter prefix where
    :func:`without_prefix` would set one aside; nothing before a word of one
    or two letters. Read by :func:`mentions`, :func:`word_term` and
    ``word_search``."""
    if len(word) < 3:
        return ""
    if without_prefix("ب" + word, "ب"):
        return f"(?:{_AR_ARTICLE}|{_AR_LETTER})?"
    return f"{_AR_ARTICLE}?"


#: What a word of a closed list may be written behind, outermost first: "and"
#: or "so" (و ف), then a preposition (ب ك ل) or the article with one ("بال",
#: "كال", "لل" -- "to the" -- and "ال" itself).
_CLOSED_AND = ("و", "ف")
_CLOSED_ARTICLES = (("بال", "ب"), ("كال", "ك"), ("لل", "ل"), ("ال", ""))
_CLOSED_PREPOSITIONS = frozenset("بكل")
#: The fewest letters left after the article: the article makes a noun of a
#: word of three ("بالأمس" is "أمس"), as :func:`proclitic` reads a memory's.
_CLOSED_AFTER_ARTICLE = 3
#: A run of these before digits is written apart from them: "بـ2025",
#: "و٣" -- no Arabic word holds a digit.
_BEFORE_DIGITS = frozenset({"و", "ف", "ب", "ل", "وب", "فب", "ول", "فل"})
_LETTERS_THEN_DIGITS = re.compile(r"([^\W\d_]+)(\d+)")
_WORD_RUN = re.compile(r"\w+")


_PARTICLES = _AND_SO | _CLOSED_PREPOSITIONS | {c + p for c in _CLOSED_AND for p in _CLOSED_PREPOSITIONS}


def prefix_forms(word: str) -> set[str]:
    """Alternative folded tokens for exact-word indexes. Keep the full
    root too when the initial could be its own letter, as in كتابة.
    """
    from kazma_core.memory.name_alphabets import is_a_name

    if not word.isalpha() or not all("ء" <= c <= "ۿ" for c in word):
        return set()

    def takes_particle(root: str) -> bool:
        # Short known names take particles too, as in _whole_word.
        return bool(without_prefix("ب" + root, _CLOSED_PREPOSITIONS)) or is_a_name(root)

    stem = normalised_word(word)
    roots = {stem}
    if stem == word and not is_a_name(word):
        for prefix in _PARTICLES:
            if word.startswith(prefix) and takes_particle(rest := word[len(prefix):]):
                roots.add(rest)
    forms = set()
    for root in roots:
        forms.add(root)
        if len(root) >= _CLOSED_AFTER_ARTICLE:
            forms.update(article + root for article in _AR_ARTICLES)
        if takes_particle(root):
            forms.update(p + root for p in _PARTICLES)
    return forms - {word}


def closed_word(word: str, words: Collection[str]) -> tuple[str, str]:
    """*word* (folded) read as a word of the closed list *words* (folded):
    ``(the letters written before it, the word of the list)``; ``("", word)``
    when it is one as written, ``("", "")`` when it is none.

    The one reader of a closed list's word behind its prefixes (2026-12):
    the time, count, follow-up and small-talk words each held their own
    literals, so "بالأمس", "وفي أكتوبر", "فوين" and "وشكراً" read nothing
    where "أمس", "في أكتوبر", "ووين" and "شكراً" did. "and"/"so" before
    any word of the list ("وفي", "فكم"); the article with a preposition
    before one of three letters or more, the list's word with its article or
    without ("بالأسبوع" is "الأسبوع", "بالأمس" is "أمس"); a bare preposition
    by the one rule for an open word (:func:`without_prefix`: "باكتوبر" is
    "اكتوبر", "لامس" (touched) is no "امس", "باب" no "اب"). A word the list
    holds as written stays itself ("بكره" is tomorrow, never "كره")."""
    if not word or word in words:
        return ("", word) if word else ("", "")
    for conj in ("", *_CLOSED_AND):
        if not word.startswith(conj):
            continue
        rest = word[len(conj):]
        if conj and len(rest) >= 2 and rest in words:
            return conj, rest
        for article, before in _CLOSED_ARTICLES:
            stem = rest[len(article):] if rest.startswith(article) else ""
            if len(stem) >= _CLOSED_AFTER_ARTICLE:
                if "ال" + stem in words:
                    return conj + before, "ال" + stem
                if stem in words:
                    return conj + before, stem
        bare = without_prefix(rest, _CLOSED_PREPOSITIONS)
        if bare and bare in words:
            return conj + rest[:1], bare
    return "", ""


def closed_words_apart(text: str, words: Collection[str]) -> str:
    """*text* (folded) with each word that is a word of *words* behind its
    prefixes (:func:`closed_word`) written as its prefixes, each a word of
    its own, and the list's word: "بالأسبوع الماضي" is "ب الاسبوع الماضي",
    "وفي أكتوبر" is "و في اكتوبر", "بـ2025" is "ب 2025". A reader whose
    patterns look for the list's words (and "ب" as "in") then reads them
    behind any prefix -- one reader in front of the word tests, no second
    literal per prefix."""
    if not text:
        return text or ""

    def apart(m: re.Match[str]) -> str:
        token = m.group(0)
        digits = _LETTERS_THEN_DIGITS.fullmatch(token)
        if digits and digits.group(1) in _BEFORE_DIGITS:
            return " ".join((*digits.group(1), digits.group(2)))
        before, word = closed_word(token, words)
        return " ".join((*before, word)) if word and word != token else token

    return _WORD_RUN.sub(apart, text)


#: The one-letter preposition a question's Arabic word may be written with
#: -- "to": "لمتحف" is "متحف" (C3, 2026-12-02; the one MSA question of the
#: parallel set it earns, measured 2026-12-02 -- the locked sets read the
#: same without it). The article's forms are ``normalised_word``'s; a word
#: that begins with و or ك is as often its own ("وصفة", "كتاب"), and so is
#: one that begins with ب: Gulf Arabic's future "بنبات" (we will stay the
#: night) is no "نبات" (a plant) -- in the replay "وين بنبات ليلة العرس؟"
#: brought a turn about plants and lost the henna night's (the stage 2
#: second review's M2). Measured without ب: every set read exactly as with it.
_ASKED_PREPOSITIONS = frozenset("ل")


def asked_forms(question: str, names: Collection[str] = ()) -> Mapping[str, frozenset[str]]:
    """Each Arabic content word of *question* (as it was written) and the
    other forms a memory may say it as: :func:`_asked_forms`, for a reader
    outside this module (recall's block focus and its time words)."""
    return _asked_forms(question or "", frozenset(names))


def _one_of(word: str) -> str:
    """*word* (folded) without the sound feminine plural "ات" when
    :data:`PREFIX_LEAVES` letters or more are left, else ""."""
    return word[:-2] if word.endswith("ات") and len(word) - 2 >= PREFIX_LEAVES else ""


@functools.lru_cache(maxsize=256)
def _asked_forms(question: str, names: frozenset[str] = frozenset()) -> Mapping[str, frozenset[str]]:
    """Each Arabic content word of *question* (as it was written) and what else
    a memory may say it as: without the ending "my" -- "كلبي" is "كلب",
    "أطروحتي" is "أطروحة" -- by ``word_search``'s rule, the one that reads
    "my" (a name and a word whose ending is its own keep it: "سامي", "عادي";
    "مستشفى" ends in no "my"), and without the one-letter preposition before
    it (:data:`_ASKED_PREPOSITIONS`) by :func:`without_prefix`'s rule,
    counted on the word without its "my": "لحافي" (my quilt) is "لحاف",
    which leaves three letters, never "حافي" (barefoot). *names*: the
    space's people's names as written, read as a question's words are -- a
    name is only itself. :func:`coverage` reads it for the question's side
    only (C3)."""
    from kazma_core.memory.word_search import _forms as without_my
    from kazma_core.memory.word_search import unmarked

    name_terms = frozenset(term for name in names for term in content_terms(name))
    out: dict[str, frozenset[str]] = {}
    for written in text_words(unmarked(question or "")):
        for term in content_terms(written):
            if term.isascii():
                continue
            mine = without_my(written, term)
            forms = set(mine)
            rest = (without_prefix(min(mine, key=len), _ASKED_PREPOSITIONS, name_terms)
                    if term not in name_terms else "")
            if rest and content_terms(term[1:]):
                forms.update(without_my(written[1:], term[1:]))
            # A sound feminine plural meets its one (2026-12, a model
            # consult's step 6): "اشتراكات" is "اشتراك" and "اشتراكه"
            # (folded "اشتراكة"), as "subscriptions" meets "subscription".
            # The question's side only, and :data:`PREFIX_LEAVES` letters
            # left, so a word whose "ات" is its own keeps it ("بنات" is no
            # "بن", "صلات" no "صل"); never a name.
            if term not in name_terms:
                forms.update(_one_of(form) for form in {term, *forms} if _one_of(form))
                forms.update(_one_of(form) + "ه" for form in {term, *forms} if _one_of(form))
            forms.discard(term)
            if forms:
                out[term] = frozenset(forms)
    return MappingProxyType(out)
