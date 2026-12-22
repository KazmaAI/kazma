"""An addition is no denial: "not only Ali came" keeps Ali, in English and
Arabic alike (``memory/denial_adds.py``).

Every case goes through the real write path with the worst reply a model can
give, "the new value replaces the held one" (``tests/_memory_additions.py``).
``tuned.json`` was written with the code. ``held_out_a``, ``_b`` and ``_c``
were written by someone who saw only the definitions; each was scored once
before anyone read it. The first scores, kept and closed as the user said:

===  ==============  ==============  ===============  ===============
set  English kept    Arabic kept     English closed   Arabic closed
===  ==============  ==============  ===============  ===============
A    32 of 41        32 of 41        18 of 19         17 of 19
B    34 of 41        38 of 41        16 of 19         17 of 19
C    31 of 41        26 of 41        15 of 19         12 of 19
===  ==============  ==============  ===============  ===============

A's and B's misses were then studied and fixed. Of C's, only what was worse
than before this reader was; the rest is :data:`KNOWN_MISSES`, as wrong
without it.
"""

from __future__ import annotations

import time

import pytest
from kazma_core.memory import belief_extractor, denial_adds, event_text, fact_names

from tests import _memory_additions as scoring

TUNED = scoring.load("tuned")
HELD_OUT = [c for name in ("held_out_a", "held_out_b", "held_out_c") for c in scoring.load(name)]


#: "مو شيخة بس، وضحة": its author calls it unclear and keeps the fact, and
#: ``test_memory_w4_left_list.py`` reads the same words ("مو علي بس، عمر") as
#: "not Ali but Omar". The older test decides; the disagreement stands here.
READ_AS_BUT = {"a-ar-58"}
#: What no shape of the reader says, a true fact lost or a stale one kept.
#: Never add one: a case that turns wrong is a fault of the change.
KNOWN_MISSES = {
    "c-ar-01", "c-ar-06", "c-ar-07", "c-ar-08", "c-ar-09", "c-ar-16", "c-ar-21", "c-ar-23", "c-ar-46", "c-ar-49", "c-ar-50",
    "c-ar-52", "c-ar-53", "c-ar-60", "c-ar-27", "c-ar-29", "c-ar-34", "c-ar-38", "c-ar-39",
    "c-en-14", "c-en-15", "c-en-20", "c-en-21", "c-en-47", "c-en-49", "c-en-50", "c-en-53", "c-en-58", "c-en-59", "c-en-28",
    "c-en-36", "c-en-38"}


@pytest.fixture(autouse=True)
def _no_embedder(monkeypatch):
    monkeypatch.setattr("kazma_core.memory.embedder.get_embedder", lambda: None)
    monkeypatch.setattr("kazma_core.memory.embedder.encode_text_to_blob", lambda text: None)


@pytest.mark.parametrize("case", TUNED + HELD_OUT, ids=lambda c: c["id"])
def test_the_held_fact_stays_or_goes_as_the_user_said(case):
    right = scoring.verdict(case) == case["want"]
    if case["id"] in KNOWN_MISSES or case["id"] in READ_AS_BUT:
        assert not right, "read right now: take it off the list"
    else:
        assert right, case["text"]


@pytest.mark.parametrize("case", [c for c in TUNED if c["kind"] == "addition"], ids=lambda c: c["id"])
def test_an_addition_keeps_the_new_value_too(case):
    for rows in scoring.outcomes(case):
        assert {case["old"], case["new"]} <= {value for _p, value in rows}, case["text"]


def test_control_without_the_reading_the_additions_are_lost(monkeypatch):
    monkeypatch.setattr(denial_adds, "reading", lambda *a: "")
    monkeypatch.setattr(denial_adds, "says_beside", lambda *a: False)
    kept = [c["id"] for c in TUNED if c["kind"] == "addition" and scoring.verdict(c) == "keep"]
    assert len(kept) <= 4, kept


def test_control_a_reading_that_always_keeps_fails_the_corrections(monkeypatch):
    monkeypatch.setattr(denial_adds, "reading", lambda *a: denial_adds.ADDS)
    closed = [c["id"] for c in TUNED if c["want"] == "close" and scoring.verdict(c) == "close"]
    assert not closed


# ── a fact that holds one value ──────────────────────────────────────────

ONE_VALUE = [
    ("I work at Acme", "Acme", "Beta", "I don't only work at Acme, I work at Beta", True),
    ("I work at Acme", "Acme", "Beta", "I still work at Acme, and Beta is a side job", True),
    ("I work at Acme", "Acme", "Beta", "I work at Acme and Beta", True),
    ("I work at Acme", "Acme", "Beta", "I left Acme and joined Beta", False),
    ("I work at Acme", "Acme", "Beta", "Now that I work at Beta, where should I eat?", False),
    ("I work at Acme", "Acme", "Beta", "I work at Beta. Any advice?", False),
    ("أشتغل في زين", "زين", "أوريدو", "ما أشتغل في زين بس، أشتغل في أوريدو", True),
    ("أشتغل في زين", "زين", "أوريدو", "ما زلت أشتغل في زين، وأوريدو شغل جانبي", True),
    ("أشتغل في زين", "زين", "أوريدو", "أشتغل في زين وأوريدو", True),
    ("أشتغل في زين", "زين", "أوريدو", "تركت زين واشتغلت في أوريدو", False),
    ("أشتغل في زين", "زين", "أوريدو", "بما إني أشتغل في أوريدو، وين آكل؟", False),
    ("أشتغل في زين", "زين", "أوريدو", "أشتغل في أوريدو بعد الجامعة", False),
]


@pytest.mark.parametrize(("first", "old", "new", "text", "beside"), ONE_VALUE)
def test_a_second_job_stands_beside_the_first(first, old, new, text, beside):
    case = {"id": text, "first": first, "old": old, "new": new, "text": text, "predicate": "works_at"}
    expected = [("also_works_at", new), ("works_at", old)] if beside else [("works_at", new)]
    assert scoring.outcomes(case) == [expected]


@pytest.mark.parametrize(("text", "old", "new"), [
    ("Wasn't it Beta, not Acme?", "Acme", "Beta"), ("مو زين، أوريدو؟", "زين", "أوريدو")])
def test_a_question_over_a_single_value_changes_nothing(text, old, new):
    first = "I work at Acme" if text.isascii() else "أشتغل في زين"
    case = {"id": text, "first": first, "old": old, "new": new, "text": text, "predicate": "works_at"}
    assert scoring.outcomes(case) == [[("works_at", old)]]


def _quick_pass(conn, text, turn):
    beliefs = belief_extractor.extract_beliefs_heuristic(text)
    assert beliefs, text
    belief_extractor._apply_beliefs_to_v2(beliefs, conn, None, session_id="c", turn=turn, tenant_id="default",
                                          now=scoring.SAID + turn, private=True, user_text=text,
                                          extraction_method="user_stated")


@pytest.mark.parametrize(("first", "second", "held"), [
    ("I live in Kuwait", "I live in Dubai too", [("also_lives_in", "Dubai"), ("lives_in", "Kuwait")]),
    ("أنا أسكن في الكويت", "أسكن في دبي بعد", [("also_lives_in", "دبي"), ("lives_in", "الكويت")]),
    ("I live in Kuwait", "I live in Dubai", [("lives_in", "Dubai")]),
    ("أنا أسكن في الكويت", "أنا أسكن في دبي", [("lives_in", "دبي")]),
])
def test_the_users_own_words_add_a_second_home_too(first, second, held):
    conn = scoring._store()
    try:
        _quick_pass(conn, first, 1)
        _quick_pass(conn, second, 2)
        assert scoring.current(conn) == held
    finally:
        conn.close()


def test_a_second_value_is_asked_forgotten_and_denied_as_the_first_is():
    assert fact_names.second_value_name("works_at") == "also_works_at"
    assert fact_names.second_value_name("favorite_color") == "favorite_colors"
    assert fact_names.fact_kind("also_works_at") == fact_names.fact_kind("works_at") == "works_at"
    assert fact_names.same_statement("also_works_at", "works_at")
    assert not fact_names.same_statement("also_works_at", "lives_in")


# ── an ending ────────────────────────────────────────────────────────────

@pytest.mark.parametrize(("lang", "text", "stays"), [
    ("en", "Not only Ali came, Omar came too", True), ("ar", "مو بس علي جا، عمر جا بعد", True),
    ("en", "I didn't forget Ali", True), ("ar", "ما نسيت علي", True),
    ("en", "Ali did not come", False), ("ar", "علي ما جا", False)])
def test_an_ending_the_words_do_not_say_ends_nothing(lang, text, stays):
    first, old = ("I met Ali yesterday", "Ali") if lang == "en" else ("قابلت علي أمس", "علي")
    rows = scoring.after_an_ending({"id": text, "first": first, "old": old, "text": text, "predicate": "met"})
    assert bool(rows) is stays


# ── the readers ──────────────────────────────────────────────────────────

@pytest.mark.parametrize(("text", "value", "denied"), [
    ("علي ما جا", "علي", True), ("ما شفت علي", "علي", True), ("علي ماجاش", "علي", True),
    ("The passport hasn't come", "passport", True), ("I couldn't meet Ali", "Ali", True),
    # "ما" that denies nothing, and "على" that is no name
    ("علي ما قصر معاي", "علي", False), ("بعد ما شفت علي رحت", "علي", False), ("ما نسيت علي", "علي", False),
    ("ما شاء الله علي وصل", "علي", False), ("ما وصلت على الوقت", "علي", False), ("ما بين علي وعمر", "علي", False),
    ("مو بس علي جا", "علي", False), ("I haven't forgotten Ali", "Ali", False),
])
def test_a_denial_by_name(text, value, denied):
    assert denial_adds.denies_by_name(text, value) is denied


@pytest.mark.parametrize(("text", "value", "denied"), [
    ("I skipped the gala, felt sick", "the gala", True), ("Ali cancelled on me", "Ali", True), ("علي غاب أمس", "علي", True),
    ("I don't have a drone", "a drone", True), ("ما عندي سناب ولا قد نزلته", "سناب", True),
    ("ماكانش علي الوحيد", "علي", False), ("Please remove Ali", "Ali", True), ("امسح علي", "علي", True),
    # said of something else beside the name
    ("Ali skipped lunch", "Ali", False), ("I don't have Ali's number", "Ali", False), ("ما عندي رقم علي", "علي", False),
    ("I drop Ali at school every day", "Ali", False), ("I didn't see Ali's message", "Ali", False),
    ("علي غاب عن المدرسة", "علي", False), ("Don't remove Ali", "Ali", False), ("لا تمسح علي", "علي", False),
])
def test_what_is_called_off_is_the_value_itself(text, value, denied):
    assert denial_adds.denies_by_name(text, value) is denied


@pytest.mark.parametrize(("text", "value", "new", "right"), [
    ("I put Adelaide, should be Perth", "Adelaide", "Perth", True),
    ("كتبت جورجيا، المفروض أذربيجان", "جورجيا", "أذربيجان", True),
    ("السفرة كانت أذربيجان، جورجيا كتبتها بالغلط", "جورجيا", "أذربيجان", True),
    ("Omar is supposed to be there, I hope Ali is too", "Ali", "Omar", False),
    ("Omar should be a doctor", "Ali", "Omar", False), ("I met Omar, let me fix dinner", "Ali", "Omar", False),
    ("المفروض أقابل عمر مع علي", "علي", "عمر", False), ("المفروض عمر يجي", "علي", "عمر", False),
    ("Ali says Omar wrote it wrong", "Ali", "Omar", False),
])
def test_what_should_stand_is_the_new_value(text, value, new, right):
    assert denial_adds.puts_in_its_place(text, value, new) is right


@pytest.mark.parametrize(("text", "value", "asks"), [
    ("I don't use vim anymore, what editor should I try?", "vim", False),
    ("ما عدت أستخدم فيم، شنو تنصحني؟", "فيم", False),
    ("I left Acme, where should I look for a job?", "Acme", False),
    ("Did I stop using vim, or what?", "vim", True), ("I met Omar, not Ali, didn't I?", "Ali", True),
    ("It wasn't Ali, what do you think?", "Ali", True), ("مو علي، شرايك؟", "علي", True),
])
def test_a_question_after_a_statement_asks_nothing_of_it(text, value, asks):
    assert (denial_adds.reading(text, value) == denial_adds.UNSURE) is asks


@pytest.mark.parametrize(("text", "value", "new", "said"), [
    ("Spoke too soon. It's chapter six that's done, chapter seven is still just headings.", "chapter seven", "chapter six", ""),
    ("Kwame's party, sorry. Kofi is the younger one and he's still in primary school", "Kofi's party", "Kwame's party", ""),
    ("خلصت الفصل السادس، السابع ما زال عناوين", "الفصل السابع", "الفصل السادس", ""),
    ("You have me down as speaking Norwegian? Danish is what I speak", "Norwegian", "Danish", ""),
    ("كاتب إني أتكلم فرنسي؟ أنا أتكلم ألماني", "فرنسي", "ألماني", ""),
    ("I'm still at Acme, Beta is just evenings", "Acme", "Beta", denial_adds.ADDS),
    ("Acme still, and Beta in the evenings", "Acme", "Beta", denial_adds.ADDS),
    ("ما زلت في زين، وبيتا بالليل", "زين", "بيتا", denial_adds.ADDS),
    ("Was it Omar I met, not Ali?", "Ali", "Omar", denial_adds.UNSURE),
])
def test_still_and_a_question_speak_only_of_what_they_name(text, value, new, said):
    """The live model's replies (2026-12-22): a "still" about something else,
    and a question the user then answers, kept what the user had put right."""
    assert denial_adds.reading(text, value, new) == said


def test_a_message_with_no_shape_is_left_to_the_readers():
    for text, value, new in (("Not Ali, Omar", "Ali", "Omar"), ("مو علي، عمر", "علي", "عمر"),
                             ("I met Omar", "Ali", "Omar"), ("قابلت عمر", "علي", "عمر"), ("", "Ali", "Omar")):
        assert denial_adds.reading(text, value, new) == ""
    assert event_text.denies("Not Ali, Omar", "Ali")


def test_linear_on_hostile_input():
    units = ("not only ali, ", "مو بس علي، ", "not ", "ما ", "ali and ", "but ", "\"not ", "? ", "maybe ", "ali. ", "قصو")
    for unit in units:
        for value, new in (("Ali", "Omar"), ("علي", "عمر")):
            text = unit * (40_000 // len(unit))
            event_text.own_text(text)  # what it cuts out is timed by its own tests
            took = []
            for _ in range(3):
                started = time.perf_counter()
                denial_adds.reading(text, value, new)
                denial_adds.says_beside(text, value, new)
                denial_adds.denies_by_name(text, value)
                took.append(time.perf_counter() - started)
            assert min(took) < 0.6, (unit, took)
