"""Which events and shared facts the turn supports, in English and Arabic."""

from __future__ import annotations

import pytest

from kazma_core.memory import belief_extractor, speakers
from kazma_core.memory.speakers import Member, Room
from tests.test_memory_event_lines_review import TOLD, at, event, mem  # noqa: F401

# ruff: noqa: F811


def _tell(mem, claim, message, reply, *, previous=None, page=False, method="llm_inferred"):
    return belief_extractor._apply_beliefs_to_v2(
        [claim], mem.db, mem.ops, tenant_id="default", session_id="chat", turn=2, now=at(TOLD),
        user_text=message, answer_text=reply, previous=previous, extraction_method=method,
        outside=["page"] if page else [], said_by="o", private=True,
    )


@pytest.fixture
def team(monkeypatch):
    people = Room("default", True, {"s": Member("s", "Sara", ("سارة", "Sally", "سوسو")),
                                   "o": Member("o", "Omar", ("عمر",))})
    monkeypatch.setattr(speakers, "room", lambda tenant: people)


@pytest.mark.parametrize(("predicate", "value", "message", "reply"), [
    ("visited", "Rome", "Where did I travel?", "You visited Rome."),
    ("visited", "روما", "وين سافرت؟", "زرت روما."),
    ("bought", "a boat", "What did I buy?", "You bought a boat."),
    ("bought", "قارب", "شنو شريت؟", "شريت قارب."),
    ("met", "Hind", "Who did I meet?", "You met Hind."),
    ("met", "هند", "من قابلت؟", "قابلت هند."),
    ("finished", "the report", "What did I finish?", "You finished the report."),
    ("finished", "التقرير", "ماذا أنهيت؟", "أنهيت التقرير."),
    ("visited", "pottery exhibition", "Any ideas?", "You could visit the pottery exhibition."),
    ("visited", "معرض الفخار", "أي اقتراح؟", "يمكنك زيارة معرض الفخار."),
])
def test_events_need_more_than_the_reply(mem, predicate, value, message, reply):
    stats = _tell(mem, event(predicate, value, None), message, reply)
    assert mem.facts() == []
    assert stats["not_the_users_words"] == stats["rejected"] == 1
    # The answer to one question is no source for the next one.
    for again in (reply, "Anything else?"):
        _tell(mem, event(predicate, value, None), message, again, previous=(message, reply))
        assert mem.facts() == []


@pytest.mark.parametrize(("claim", "message", "reply", "previous"), [
    (event("finished", "essay", None), "I did it yesterday", "You finished the essay", ("I started my essay", "")),
    (event("finished", "المقال", None), "سويته أمس", "خلصت المقال", ("بديت أكتب المقال", "")),
    (event("finished", "report", None), "Yes, yesterday", "Report done", ("", "Did you finish the report?")),
    (event("finished", "التقرير", None), "نعم أمس", "أنهيت التقرير", ("", "هل أنهيت التقرير؟")),
    (event("trips", "Rome", "2026-05-30"), "Yes, yesterday", "You saw Rome", ("", "Did you see Rome?")),
    (event("trips", "روما", "2026-05-30"), "نعم أمس", "زرت روما", ("", "هل زرت روما؟")),
    (event("ran", "a marathon", None), "I ran 42 km on Sunday", "Well done", None),
    (event("ran", "ماراثون", None), "ركضت ٤٢ كم الأحد", "أحسنت", None),
    (event("ran", "a marathon", None), "I ran 42 km on Sunday", "Finishing a marathon is a big thing!", None),
    (event("ran", "ماراثون", None), "ركضت ٤٢ كم الأحد", "إنهاء ماراثون إنجاز كبير!", None),
    (event("passed", "driving test", None), "I got my licence!", "Congratulations on your driving test!", None),
    (event("had", "عملية", None), "شالوا الزايدة أمس", "الحمد لله على سلامتك بعد عملية أمس", None),
    (event("visited", "Rome", None), "When did I visit Rome?", "You visited Rome in May", None),
    (event("visited", "روما", None), "متى زرت روما؟", "زرت روما في مايو", None),
    (event("visited", "Rome", None), "زرت روما", "جميل", None),
    (event("visited", "روما", None), "I visited Rome", "Wonderful", None),
    (event("visited", "Rome", None), "زرت روما", "Rome is lovely", None),
    (event("visited", "روما", None), "I visited Rome", "روما جميلة", None),
    (event("met", "Omar", None), "قابلت عمر", "You met Omar", None),
    (event("met", "عمر", None), "I met Omar", "قابلت عمر", None),
    (event("visited", "visited the dentist", None), "I went to the dentist", "You visited the dentist", None),
    (event("visited", "زيارة طبيب الأسنان", None), "رحت لطبيب الأسنان", "زيارة طبيب الأسنان", None),
    (event("finished", "organizing", None), "I organized it", "You finished organizing", None),
    (event("attended", "recital", "2026-06-01"), "I'll attend the recital tomorrow", "Enjoy the recital", None),
    (event("attended", "الحفل", "2026-06-01"), "راح أحضر الحفل باجر", "استمتع بالحفل", None),
])
def test_events_keep_context_and_paraphrases(mem, claim, message, reply, previous):
    stats = _tell(mem, claim, message, reply, previous=previous)
    assert stats["applied"] == 1
    assert mem.facts("extraction_method") == [("llm_inferred",)]
    if claim.get("on") == "2026-06-01":
        assert mem.days()[0][1]["planned"] == claim["on"]


@pytest.mark.parametrize(("message", "reply", "place"), [
    ("I left yesterday", "You left Rome", "Rome"), ("غادرت أمس", "غادرت روما", "روما"),
])
def test_an_ending_closes_the_entry(mem, message, reply, place):
    claim = event("visited", place, None)
    mem.tell([claim], place, on="2026-05-28")
    assert mem.facts() == [("visited", place)]
    assert _tell(mem, dict(claim, ended=True), message, reply)["ended"] == 1
    assert mem.facts() == []


@pytest.mark.parametrize("page", [False, True])
@pytest.mark.parametrize(("subject", "predicate", "value", "message", "reply"), [
    ("Sara", "lives_in", "Doha", "Where does Sara live?", "Sara lives in Doha."),
    ("سارة", "lives_in", "الدوحة", "وين تسكن سارة؟", "سارة تسكن في الدوحة."),
    ("Sally", "visited", "Rome", "Where did she go?", "Sally visited Rome."),
    ("سوسو", "visited", "روما", "وين راحت؟", "زارت سوسو روما."),
    ("Acme", "employs", "Sara", "Who hired Sara?", "Acme employs Sara."),
    ("أكمي", "employs", "سارة", "من وظف سارة؟", "أكمي توظف سارة."),
    ("Acme", "employs", "Sally", "Who works at Acme?", "Sally."),
    ("أكمي", "employs", "سوسو", "من يعمل في أكمي؟", "سوسو."),
    ("user", "met", "Sara", "Who did I meet?", "You met Sara."),
    ("user", "met", "سارة", "من قابلت؟", "قابلت سارة."),
])
def test_members_on_either_side_need_a_source(mem, team, page, subject, predicate, value, message, reply):
    stats = _tell(mem, event(predicate, value, None, subject=subject), message, reply, page=page)
    assert mem.facts() == []
    assert stats["outside_text" if page else "not_the_users_words"] == stats["rejected"] == 1


@pytest.mark.parametrize("page", [False, True])
@pytest.mark.parametrize(("method", "label"), [("user_stated", "member_stated"), ("llm_inferred", "llm_inferred")])
@pytest.mark.parametrize(("name", "place", "written", "message"), [
    ("Sally", "doha", "Doha", "Sally lives in Doha"), ("سوسو", "الدوحة", "الدَّوحة", "سوسو تسكن في الدَّوحة"),
])
def test_members_keep_the_speakers_spelling_and_source(mem, team, page, method, label, name, place, written, message):
    claim = event("home_city", place, None, subject=name, predicate_type="functional")
    _tell(mem, claim, message, message, page=page, method=method)
    assert mem.facts("subject", "predicate", "object", "extraction_method") == [("member_s", "lives_in", written, label)]


@pytest.mark.parametrize(("subject", "predicate", "value", "message", "reply", "page"), [
    ("Sara", "has_condition", "diabetes", "Sara is diabetic", "Noted: Sara has diabetes.", False),
    ("سارة", "has_condition", "السكري", "سارة مريضة سكر", "سأتذكر أن سارة عندها السكري.", False),
    ("Acme", "employs", "Sara", "My wife works at Acme", "Sara works at Acme, noted.", False),
    ("Acme", "employs", "Omar", "Acme hired me", "Congratulations, Omar!", False),
    ("Sara", "lives_in", "Doha", "سارة ساكنة في الدوحة", "تمام", True),
    ("Acme", "employs", "Sara", "سارة تشتغل في أكمي", "تمام", True),
])
def test_what_a_member_tells_is_kept(mem, team, subject, predicate, value, message, reply, page):
    stats = _tell(mem, event(predicate, value, None, subject=subject), message, reply, page=page)
    assert mem.facts("object", "extraction_method") == [(value, "outside_text" if page else "llm_inferred")]
    assert "outside_text" not in stats  # counted only when dropped


@pytest.mark.parametrize("page", [False, True])
@pytest.mark.parametrize(("company", "name", "message"), [
    ("Acme", "Sara", "Acme employs Sara"), ("أكمي", "سارة", "أكمي توظف سارة"),
])
def test_a_named_value_stays_a_name(mem, team, page, company, name, message):
    _tell(mem, event("employs", name, None, subject=company), message, message, page=page)
    assert mem.facts("object", "extraction_method") == [(name, "llm_inferred")]


@pytest.mark.parametrize("page", [False, True])
@pytest.mark.parametrize(("subject", "place", "message"), [
    ("trip", "Doha", "What is the destination?"), ("مشروع", "الدوحة", "أين المشروع؟"),
    ("Acme", "Doha", "Where is it?"), ("شركة", "الدوحة", "أين الشركة؟"),
])
def test_shared_things_keep_their_source(mem, team, page, subject, place, message):
    _tell(mem, event("located_in", place, None, subject=subject), message, place, page=page)
    assert mem.facts("object", "extraction_method") == [(place, "outside_text" if page else "llm_inferred")]


@pytest.mark.parametrize("page", [False, True])
@pytest.mark.parametrize(("name", "place", "message"), [
    ("Sara", "Doha", "Where does Sara live?"), ("سارة", "الدوحة", "وين تسكن سارة؟"),
])
def test_personal_spaces_keep_named_facts(mem, page, name, place, message):
    _tell(mem, event("lives_in", place, None, subject=name), message, place, page=page)
    assert mem.facts("object", "extraction_method") == [(place, "outside_text" if page else "llm_inferred")]


def test_control_without_the_reply_check(mem, team, monkeypatch):
    monkeypatch.setattr(belief_extractor, "_said_by_the_user", lambda claim, method, *a, **kw: method)
    _tell(mem, event("visited", "Rome", None, subject="Sara"), "Where did she go?", "Sara visited Rome")
    assert mem.facts("subject", "object") == [("member_s", "Rome")]
