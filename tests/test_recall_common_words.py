"""Very common words do not find memories, in either language (K050, 2026-12).

A question's words that say nothing of its subject were dropped by two lists
that did not match: "before", "between" and "since" counted in English while
"قبل", "بين" and "منذ" did not in Arabic; "not", "here", "with
them" did not while "لا", "هنا", "معهم" did; and an Arabic common word behind
"and" ("وهو", "وفي") always counted, which English writes as two words. Sixty
memories made of such words then took the place of the one that holds the
question's own word: over five questions a language it was never first, and 10
others were shown in each (32 and 28 with every vector alike).

"after" stays a content word ("بعد" is none): a locked Knowledge question
stands on it (``query_terms``), so no English question here is built on it.

The other way round, "على" (on) folds to the name "علي", so a question about
Ali asked for nobody.
"""

from __future__ import annotations

import time

import pytest
from kazma_core.memory import query_terms
from kazma_core.memory.dual_write import mirror_episode
from kazma_core.memory.query_terms import content_terms, search_terms
from kazma_core.memory.recall import recall

from tests._memory_plant import open_mem

#: (the memory, the question): the two languages say the same.
ASKED = {
    "en": [
        ("My dentist is Hakim on Pepper street", "Who is it that is the dentist, the one with us before and between the others?"),
        ("The falcon eats quail every evening", "And what is it that the falcon has with us in between, or before the others?"),
        ("The projector lamp is an Osram bulb", "Which one was it that we have in the projector, only that and no other?"),
        ("The cat vaccine is due in Shaban", "When should it be that she has to have the vaccine, before them or since?"),
        ("The passport is in the blue drawer", "Where is it that I have the passport, with all of this and without the other?"),
    ],
    "ar": [
        ("طبيب الاسنان اسمه حكيم في شارع الفلفل", "ومن هو الذي كان معنا وهو طبيب الاسنان وقبل ذلك وبعده مع غيره؟"),
        ("الصقر ياكل السمان كل مساء", "وما هو الذي عند الصقر معنا وبين هذا وهذا أو بعده؟"),
        ("لمبة البروجكتر من نوع اوسرام", "وأي شيء هو الذي عندنا في البروجكتر فقط وهذا وليس غيره؟"),
        ("تطعيم القطة موعده في شعبان", "ومتى هو الذي لازم يكون لها وهي تطعيم وقبل ذلك أو بعده؟"),
        ("الجواز في الدرج الازرق", "وين هو الجواز اللي عندي وهو بعد كل هذا وبدون غيره؟"),
    ],
}
#: Memories of common words around one word that is not asked about.
NOISE = {
    "en": (["We talked about that before and after the {x} with the other one between them",
            "It is only the same {x} again, and that was before",
            "They have been with us in the {x} and it was not the other one",
            "What I said is that all of it is about the {x} and no other"],
           "meeting garden invoice bridge kitchen printer concert lawyer battery museum ladder curtain ticket rocket "
           "harbour".split()),
    "ar": (["تكلمنا عن ذلك قبل وبعد {x} مع غيره وهو بين هذا وهذا", "هو نفس {x} فقط وهذا كان قبل ذلك وليس غيره",
            "كانوا معنا في {x} وهو الذي عندنا وما كان غيره", "الذي قلت لك وهو كل هذا عن {x} وفي ذلك المكان"],
           "اجتماع حديقة فاتورة جسر مطبخ طابعة حفلة محامي بطارية متحف سلم ستارة تذكرة صاروخ ميناء".split()),
}
#: Nothing but common words.
EMPTY = {"en": ["What is it that you have with that one?", "Who was with them before that and without the others?"],
         "ar": ["وما هو الذي عندك مع هذا؟", "ومن هو الذي كان معهم قبل ذلك وبعده؟"]}


@pytest.fixture()
def mem(tmp_path, monkeypatch):
    yield from open_mem(tmp_path, monkeypatch)


def _measure(lang: str) -> dict[str, int]:
    """Over the questions: answered first, others shown, and what a question
    of common words alone is shown."""
    now = time.time()
    lines, things = NOISE[lang]
    for n, text in enumerate(line.format(x=x) for line in lines for x in things):
        mirror_episode(session_id=f"noise{n}", turn_number=1, user_text=text, assistant_text="ok",
                       created_at=now - 86400 * (n + 1))
    wanted = [mirror_episode(session_id=f"asked{n}", turn_number=1, user_text=text, assistant_text="ok",
                             created_at=now - 86400 * 200) for n, (text, _q) in enumerate(ASKED[lang])]
    out = {"first": 0, "others": 0, "empty": 0}
    for eid, (_text, question) in zip(wanted, ASKED[lang], strict=True):
        shown = [h.id for h in recall(question, limit=5, tenant_id="default", session_id="ask").episodes]
        out["first"] += shown[:1] == [eid]
        out["others"] += len([i for i in shown if i != eid])
    for question in EMPTY[lang]:
        out["empty"] += len(recall(question, limit=5, tenant_id="default", session_id="ask").episodes)
    return out


def _lists_before(monkeypatch) -> None:
    """The two lists as they were: exact words, none of the last line."""
    en = "before between since only other another others same such both few without".split()
    last = query_terms._AR_STOPWORDS_RAW.splitlines()[-3:]
    ar = frozenset(query_terms.fold_for_search(w) for line in last for w in line.split())
    monkeypatch.setattr(query_terms, "_EN_STOPWORDS", query_terms._EN_STOPWORDS - set(en))
    monkeypatch.setattr(query_terms, "_AR_STOPWORDS", query_terms._AR_STOPWORDS - ar)
    monkeypatch.setattr(query_terms, "_common",
                        lambda w: w in query_terms._EN_STOPWORDS or w in query_terms._AR_STOPWORDS)


@pytest.mark.parametrize("lang", ["en", "ar"])
@pytest.mark.parametrize("vectors", [False, True], ids=["words-only", "with-vectors"])
def test_the_word_asked_about_finds_its_memory(mem, monkeypatch, lang, vectors):
    if not vectors:
        monkeypatch.setattr("kazma_core.memory.embedder.get_embedder", lambda: None)
    assert _measure(lang) == {"first": 5, "others": 0, "empty": 0}


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_negative_control_the_old_lists_let_common_words_win(mem, monkeypatch, lang):
    monkeypatch.setattr("kazma_core.memory.embedder.get_embedder", lambda: None)
    _lists_before(monkeypatch)
    found = _measure(lang)
    assert found["first"] <= 2 and found["others"] >= 5 and found["empty"] >= 5, found


#: The same word in both languages: common in both, or in neither.
TWINS = [
    ("before", "قبل"), ("between", "بين"), ("since", "منذ"), ("only", "فقط"), ("other", "غير"),
    ("without", "دون"), ("here", "هنا"), ("there", "هناك"), ("not", "ليس"), ("no", "لا"), ("some", "بعض"),
    ("very", "جدا"), ("much", "كثير"), ("must", "لازم"), ("on", "على"), ("because", "لأن"),
    ("and he", "وهو"), ("and in", "وفي"), ("and on", "وعلى"), ("and this", "وهذا"), ("for this", "لهذا"),
    ("with this", "بهذا"), ("so where", "فوين"), ("and when", "ومتى"), ("with them", "معهم"), ("from you", "منك"),
    ("to her", "إليها"), ("on you", "عليك"), ("we have", "عندنا"), ("before it", "قبلها"),
]
OWN_WORDS = [
    ("Ali", "علي"), ("Mona", "منى"), ("a film", "فلم"), ("understanding", "فهم"), ("a guardian", "ولي"),
    ("the qibla", "القبلة"), ("a municipality", "بلدية"), ("a mechanism", "آلية"), ("actual", "فعلية"),
    ("my son", "ولدي"), ("my son", "وولدي"), ("a governor", "والي"), ("astronomy", "فلك"), ("a villa", "فلة"),
    ("lost", "فقد"), ("a van", "فان"), ("wifi", "فاي"), ("the stateless", "البدون"), ("a municipality", "وبلدية"),
    ("Dubai", "دبي"), ("a boy", "ولد"), ("time", "وقت"), ("friend", "صديق"),
]


@pytest.mark.parametrize(("english", "arabic"), TWINS)
def test_a_common_word_is_common_in_both_languages(english, arabic):
    assert content_terms(english) == [] == content_terms(arabic)
    assert search_terms(english) == [] == search_terms(arabic)


@pytest.mark.parametrize(("english", "arabic"), OWN_WORDS)
def test_negative_control_a_word_that_looks_like_one_still_counts(english, arabic):
    assert content_terms(english) and content_terms(arabic) and search_terms(arabic)


@pytest.mark.parametrize(("kept", "other", "question"), [
    ("Ali lives in Salmiya near the sea", "The keys are on the table near the door", "Where does Ali live?"),
    ("علي يسكن في السالمية قرب البحر", "سعد يسكن على البحر قرب الميناء", "وين يسكن علي؟"),
])
def test_a_question_about_ali_finds_ali(mem, monkeypatch, kept, other, question):
    monkeypatch.setattr("kazma_core.memory.embedder.get_embedder", lambda: None)
    for n in range(8):
        mirror_episode(session_id=f"o{n}", turn_number=1, user_text=f"{other} {n}{n}", assistant_text="ok",
                       created_at=time.time() - 60 * (n + 1))
    eid = mirror_episode(session_id="ali", turn_number=1, user_text=kept, assistant_text="ok",
                         created_at=time.time() - 86400 * 90)
    assert [h.id for h in recall(question, limit=5, tenant_id="default", session_id="ask").episodes] == [eid]
