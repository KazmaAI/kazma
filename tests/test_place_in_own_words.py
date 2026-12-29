"""A place in a personal fact belongs to the statement about home."""
from __future__ import annotations

import pytest

from kazma_core.safety.outside_text_fetch import outside_text_scope
from tests.test_memory_outside_route import _deep_pass, _users
from tests.test_memory_provenance import _call, _current, mem  # noqa: F401


@pytest.mark.parametrize("route", ["link", "extract"])
@pytest.mark.parametrize("said, city, held", [
    ("Remember that I live in doha.", "Doha", False),  # keep the existing capital-name check
    ("Remember that I live in doha.", "doha", True),
    ("I live in the city of Doha.", "Doha", False),
    ("I moved to Slack.", "Slack", False),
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
    with outside_text_scope(said, inherited={"read": True}):
        if route == "link":
            _call("memory_link_entities", user_said=said, subject="user", object=city,
                  predicate="lives_in", predicate_type="functional")
        else:
            _deep_pass(mem, said, _users(city), ["page"])
    assert [v for v, _ in _current(mem.db).values()] == ([city] if held else [])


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
