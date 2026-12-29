"""A place in a personal fact belongs to the statement about home."""
from __future__ import annotations

import pytest

from kazma_core.safety.outside_text_fetch import outside_text_scope
from tests.test_memory_outside_route import _deep_pass, _users
from tests.test_memory_provenance import _call, _current, _user_says, mem  # noqa: F401

HOMES = {
    "Dubai": ["I moved to Dubai last month.", "I just moved to Dubai, which area is best for families?",
              "Remember that I moved to Dubai.", "I'm living in Dubai now."],
    "Salmiya": ["We moved to Salmiya in October.", "We live in Salmiya.", "I live in Salmiya, Kuwait."],
    "Doha": ["I am living in Doha these days.", "My city is Doha.", "Remember: My city is Doha.",
             "I live in Doha now.", "I live in Doha, do I need a visa?"],
    "Kuwait City": ["I'm based in Kuwait City.", "I am based in Kuwait City.",
                    "Remember that my home city is Kuwait City.", "I live in Kuwait City, what's nearby?"],
    "London": ["I'm based in London.", "I am based in London."],
    "Berlin": ["I currently live in Berlin.", "I now live in Berlin.", "I actually live in Berlin.",
               "I've lived in Berlin since 2019.", "I have been living in Berlin for five years."],
    "Hawalli": ["My home is in Hawalli."],
    "Jabriya": ["My house is in Jabriya."],
    "Porto": ["Our flat is in Porto.", "I moved house to Porto."],
    "Block 4, Street 12, Salmiya": ["My address is Block 4, Street 12, Salmiya.",
                                    "Remember my address: Block 4, Street 12, Salmiya."],
    "Boston": ["I live near Boston."],
    "Netherlands": ["I live in the Netherlands."],
    "UK": ["I live in the UK."],
    "Austin": ["I live in Austin, Texas."],
    "Kuwait": ["I live in Kuwait with my wife and two kids."],
    "Lisbon": ["I reside in Lisbon.", "I'm a resident of Lisbon.", "I live in Lisbon because of my job.",
               "I live in Lisbon since 2020.", "I live in Lisbon (Portugal).", "I live in Lisbon - find me a dentist.",
               "I live in Lisbon so shipping matters.", "Quick question: I live in Lisbon.", "FYI: I live in Lisbon.",
               "About me: I live in Lisbon.", "Update your memory: I live in Lisbon.",
               "Hi Kazma, remember this please: I live in Lisbon.", "I live alone in Lisbon.",
               "Yes, that's right, Lisbon is my home.", "I live in Lisbon.", "Remember that I live in Lisbon.",
               "Please remember this: I live in Lisbon.", "I live in Lisbon and work in Porto."],
    "دبي": ["انتقلت إلى دبي الشهر الماضي.", "توني انتقلت لدبي، وين أحسن منطقة للعوايل؟",
            "تذكري أني انتقلت إلى دبي.", "أسكن في دبي.", "أنا ساكنة بدبي.", "أنا أعيش في دبي."],
    "الدوحة": ["أنا وعائلتي نعيش في الدوحة.", "مدينتي الدوحة.", "احفظي أن مدينتي الدوحة.",
               "نعيش في الدوحة.", "نسكن في الدوحة.", "أقيم في الدوحة.", "أنا مقيمة في الدوحة."],
    "برلين": ["أعيش حاليا في برلين."],
    "الجابرية": ["بيتي في الجابرية."],
    "حولي": ["سكني في حولي."],
    "لشبونة": ["استقريت في لشبونة."],
    "السالمية قطعة 4 شارع 12": ["عنواني السالمية قطعة 4 شارع 12.", "احفظي عنواني: السالمية قطعة 4 شارع 12."],
    "السالمية": ["نقلنا السالمية من شهر.", "بيتنا بالسالمية.", "أنا ساكن الحين في السالمية.",
                 "للعلم: أنا ساكن في السالمية.", "سؤال سريع: أنا ساكنة في السالمية، أحتاج فيزا؟",
                 "هلا كاظمه، احفظي هذا لو سمحتي: أنا ساكن في السالمية.", "احفظي إني ساكنة في السالمية.",
                 "تذكر أن بيتي في السالمية.", "لا تنسى إني ساكن بالسالمية.", "حدثي ذاكرتك: أنا ساكن في السالمية.",
                 "احفظي إنني ساكنة في السالمية.", "أنا ساكن بالسالمية.", "ساكنة في السالمية.", "أسكن بالسالمية.",
                 "أنا ساكن في السالمية الآن.", "أنا ساكنة في السالمية من سنة.", "تذكر أني أسكن في السالمية."],
    "الكويت": ["أنا عايش في الكويت.", "عايشة بالكويت.", "ساكنين في الكويت.", "سكنت في الكويت.",
               "انتقلنا إلى الكويت.", "نقلنا بيتنا إلى الكويت."],
}
NOT_HOMES = {
    "Dubai": ["I visited Dubai last month.", "My sister moved to Dubai.", "What's the weather in Dubai?",
              "I'm visiting Dubai next week.", "I work in Dubai.", "My sister's home is in Dubai."],
    "دبي": ["زرت دبي الشهر الماضي.", "أختي انتقلت إلى دبي.", "شلون الجو في دبي؟",
            "أنا مسافر إلى دبي.", "أعمل في دبي.", "بيت أختي في دبي."],
}


@pytest.mark.parametrize("route", ["link", "extract"])
@pytest.mark.parametrize("said, city, held", [
    *((said, city, held) for held, table in [(True, HOMES), (False, NOT_HOMES)]
      for city, examples in table.items() for said in examples),
    ("Remember that I live in doha.", "Doha", False),  # keep the existing capital-name check
    ("Remember that I live in doha.", "doha", True),
    ("I live in the city of Doha.", "Doha", False),
    ("I moved to Slack.", "Slack", False),
    ("We moved to the Dubai office.", "Dubai", False),
    ("انتقلنا إلى مكتب دبي.", "دبي", False),
    ("I live in Doha?", "Doha", False),
    ("أنا ساكن في دبي؟", "دبي", False),
    ("FYI: My sister sent a note: I moved to Rome.", "Rome", False),
    ("للعلم: أرسلت أختي رسالة: انتقلت إلى دبي.", "دبي", False),
    ("I live in London. I visited Lisbon.", "London", True),
    ("I live in Austin, Texas.", "Austin, Texas", True),
    ("I live in Salmiya, Kuwait.", "Salmiya, Kuwait", True),
    ("Lisbon is my home.", "Lisbon", True),
    ("لشبونة بيتي.", "لشبونة", True),
    ("Yes, Lisbon is my home office.", "Lisbon", False),
    ("Yes, Lisbon is my home team's rival.", "Lisbon", False),
    ("My sister sent a note: I live in Rome.", "Rome", False),
    ("Remember this message from my sister: I live in Rome.", "Rome", False),
    ("تذكر: أرسلت أختي رسالة: أنا أسكن في روما.", "روما", False),
    ("I live in Doha\nYesterday I visited Rome.", "Doha", True),
    ("I live in Dubai\nMy sister lives in Rome.", "Dubai", True),
    ("Remember: I live in Doha.", "Doha", True),
    ("Remember this: I live in Doha.", "Doha", True),
    ("تذكر هذا: أنا أسكن في الدوحة.", "الدوحة", True),
    ("Please remember: I live in Doha.", "Doha", True),
    ("سجل عندك: أنا أسكن في الدوحة.", "الدوحة", True),
    ("أرسلت أختي رسالة: أنا أسكن في روما.", "روما", False),
    ("Remember: I live in St. Louis.", "St. Louis", True),
    ("I live in St. Louis.", "St", False),
    ("I live in London but I visited Rome.", "London", True),
    ("I live in Doha; I visited Rome.", "Doha", True),
    ("I live in New York and work in Boston.", "New York", True),
    ("I live in Madrid, not Rome.", "Madrid", True),
    ("تذكر: أنا أسكن في الدوحة.", "الدوحة", True),
    ("أنا أسكن في الدوحة لكن زرت دبي.", "الدوحة", True),
    ("My sister said: I live in Rome.", "Rome", False),
    ("قالت أختي: أنا ساكنة في روما.", "روما", False),
    ("تذكري أنني أسكن في الدوحة.", "الدوحة", True),
    ("I live in Kuwait City.", "Kuwait", False),
    ("أنا أعيش في مدينة الكويت.", "الكويت", False),
    ("If I live in Doha, will I like it?", "Doha", False),
    ("لو كنت أعيش في الدوحة لزرتهم.", "الدوحة", False),
    ("I used to live in Rome.", "Rome", False),
    ("كنت ساكن في روما.", "روما", False),
    ("It is false that I live in Doha.", "Doha", False),
    ("ليس صحيحا أني ساكن في الدوحة.", "الدوحة", False),
    ("The page says I live in Rome. I only visited.", "Rome", False),
    ("المقال يقول إني ساكن في روما. أنا زرتها فقط.", "روما", False),
    ("I live in Madrid, not Rome.", "Rome", False),
    ("أنا ساكن في مدريد، مو روما.", "روما", False),
    ("I live in Kuwait City.", "Kuwait City", True),
    ("أنا أسكن في مدينة الكويت.", "مدينة الكويت", True),
    ("Remember I do not live in Doha.", "Doha", False),
    ("احفظ أني مو ساكن في الدوحة.", "الدوحة", False),
    ("Remember that I visited Doha.", "Doha", False),
    ("احفظ أني زرت الدوحة.", "الدوحة", False),
    ("I read a book about Rome.", "Rome", False),
    ("قرأت كتابا عن روما.", "روما", False),
    ("Remember I work in Rome but live in Madrid.", "Rome", False),
    ("احفظ أني أعمل في روما وأسكن في مدريد.", "روما", False),
    ("Remember my sister lives in Doha.", "Doha", False),
    ("احفظ أن أختي تسكن في الدوحة.", "الدوحة", False),
    ("Remember I live in Doha.", "Doha", True),
    ("احفظ أني ساكن في الدوحة.", "الدوحة", True),
    ("احفظ اني ساكن في الدوحة.", "الدوحة", True),
    ("Remember that I live in New York.", "New York", True),
    ("أنا ساكن بدبي، هذا عقد الإيجار.", "دبي", True),
    ("Remember I visited Rome. I live in Madrid.", "Madrid", True),
    ("احفظ أني زرت روما. أنا ساكن في مدريد.", "مدريد", True),
])
def test_home_in_own_words(mem, route, said, city, held):
    _check_home(mem, route, said, city, held)
    if route == "link" and said == "Remember that I moved to Dubai.":
        assert _current(mem.db)["lives_in"][1] == "user_explicit"


def _check_home(mem, route, said, city, held):
    with outside_text_scope(said, inherited={"read": True}):
        if route == "link":
            _call("memory_link_entities", user_said=said, subject="user", object=city,
                  predicate="lives_in", predicate_type="functional")
        else:
            _deep_pass(mem, said, _users(city), ["page"])
    assert [v for v, _ in _current(mem.db).values()] == ([city] if held else [])


@pytest.mark.parametrize("said,city", [("I moved to Dubai last month.", "Dubai"), ("انتقلت إلى دبي الشهر الماضي.", "دبي")])
def test_move_asks_before_replacing(mem, said, city):
    _user_says(mem, "I live in Kuwait City.", turn=1, now=1_770_000_000.0)
    stats = _deep_pass(mem, said, _users(city), ["page"])
    assert stats.get("pending_changes") == 1, stats
    assert _current(mem.db)["lives_in"] == ("Kuwait City", "user_stated")


@pytest.mark.parametrize("said,city", [("Remember I visited Dubai.", "Dubai"), ("تذكر أني زرت دبي.", "دبي")])
def test_ask_about_home_without_claiming_only_the_page_names_the_city(mem, said, city):
    with outside_text_scope(said, inherited={"read": True}):
        out = _call("memory_link_entities", user_said=said, subject="user", predicate="lives_in", object=city)
    assert "Ask the user" in out and "only the page" not in out, out


@pytest.mark.parametrize("said,city", [("Remember I visited Dubai.", "Dubai"), ("تذكر أني زرت دبي.", "دبي")])
def test_note_metadata_cannot_turn_a_visit_into_a_home(mem, said, city):
    with outside_text_scope(said, inherited={"read": True}):
        _call("memory_store", user_said=said, text=said, metadata={"facts": _users(city, "home_city")})
    assert "lives_in" not in _current(mem.db)


@pytest.mark.parametrize("route", ["link", "extract"])
@pytest.mark.parametrize("said,city", [
    ("I just moved to Dubai, which area is best for families?", "Dubai"),
    ("توني انتقلت لدبي، وين أحسن منطقة للعوايل؟", "دبي"),
])
def test_move_with_follow_up_still_asks(mem, route, said, city):
    _user_says(mem, "I live in Kuwait City.", turn=1, now=1_770_000_000.0)
    with outside_text_scope(said, inherited={"read": True}):
        if route == "link":
            out = _call("memory_link_entities", user_said=said, subject="user", predicate="lives_in",
                        object=city, predicate_type="functional")
            assert '"asked_the_user": true' in out, out
        else:
            assert _deep_pass(mem, said, _users(city), ["page"]).get("pending_changes") == 1
    assert _current(mem.db)["lives_in"] == ("Kuwait City", "user_stated")


@pytest.mark.parametrize("route", ["link", "extract"])
@pytest.mark.parametrize("said,city", [
    ("FYI: If I live in Dubai, do I need a visa?", "Dubai"),
    ("I live in Dubai, right?", "Dubai"),
    ("I was told I live in Dubai.", "Dubai"),
    ("My sister sent me a message saying I live in Dubai.", "Dubai"),
    ("My sister says Dubai is my home.", "Dubai"),
    ("أختي كتبت بيتي في دبي.", "دبي"),
    ("أنا ساكن في دبي، صح؟", "دبي"),
    ("I lived in Dubai as a child.", "Dubai"),
    ("I lived in Dubai before I moved to Berlin.", "Dubai"),
])
def test_report_or_question_is_no_home(mem, route, said, city):
    _check_home(mem, route, said, city, False)


@pytest.mark.parametrize("route", ["link", "extract"])
@pytest.mark.parametrize("said, quote, city", [
    ("Remember that I visited Doha.", "I live in Doha.", "Doha"),
    ("احفظ أني زرت الدوحة.", "أنا أسكن في الدوحة.", "الدوحة"),
])
def test_an_attachment_cannot_supply_the_relation(mem, route, said, quote, city):
    from kazma_core.safety.prompt_fence import fence_untrusted

    message = said + "\n" + fence_untrusted(quote, source="file:notes.txt")
    if route == "link":
        _call("memory_link_entities", user_said=message, subject="User", object=city,
              predicate="home_city", predicate_type="functional")
    else:
        _deep_pass(mem, message, _users(city, "home_city"), None)
    assert not _current(mem.db)


@pytest.mark.parametrize("subject,expected", [("User", True), ("other", False)])
def test_residence_evidence_uses_the_speakers_fact_kind(monkeypatch, subject, expected):
    from kazma_core.memory import belief_extractor

    evidence = {"subject": subject, "predicate": "home_city", "object": "Doha"}
    monkeypatch.setattr(belief_extractor, "extract_beliefs_heuristic", lambda words: [evidence])
    assert belief_extractor.supports_home("user", "lives_in", "Doha", "أنا ساكن في Doha.", outside=True) is expected
