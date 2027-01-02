"""The statement and its value can use different scripts."""

from __future__ import annotations

import pytest

from kazma_core.memory import provenance
from kazma_core.memory.belief_extractor import extract_beliefs_heuristic
from kazma_core.memory.recall import recall
from kazma_core.safety.prompt_fence import fence_untrusted
from tests._no_models import keep_models_out
from tests.test_memory_provenance import _call, _user_says, mem  # noqa: F401


def test_statement_and_value_in_either_script():
    pairs = [
        ("name_is", "My name is علي", "علي", "اسمي Ali", "Ali"),
        ("name_is", "Call me عبد الله!", "عبد الله", "ناديني Abdullah!", "Abdullah"),
        ("name_is", "I'm called مَريم now", "مَريم", "اسمي Maryam الحين", "Maryam"),
        ("name_is", "I am named سارة وأدرس", "سارة", "اسمي Sara اليوم", "Sara"),
        ("lives_in", "I live in دبي الحين", "دبي", "أنا ساكن في Dubai الحين", "Dubai"),
        ("lives_in", "I live in دبي and work at Zain", "دبي", "أسكن في Dubai وأدرس", "Dubai"),
        ("lives_in", "I live at أبو ظبي، حاليا", "أبو ظبي", "أسكن في Abu Dhabi، حاليا", "Abu Dhabi"),
        ("lives_in", "I live in صلالة هالأيام", "صلالة", "أنا ساكن في Salalah هالأيام", "Salalah"),
        ("lives_in", "I moved home to جدة", "جدة", "سكنت في Jeddah", "Jeddah"),
        ("lives_in", "We relocated to the city of مسقط.", "مسقط", "سكنا في Muscat.", "Muscat"),
        ("works_at", "I work for زين these days", "زين", "أعمل لدى Zain", "Zain"),
        ("works_at", "I work at بنك الكويت الوطني الحين", "بنك الكويت الوطني", "أعمل في NBK", "NBK"),
        ("works_at", "I work at أرامكو وأدرس", "أرامكو", "أشتغل عند Aramco وأدرس", "Aramco"),
        ("allergic_to", "I'm allergic to الفول السوداني now", "الفول السوداني", "عندي حساسية من peanuts", "peanuts"),
        ("allergic_to", "I am allergic to البيض حاليا", "البيض", "لدي حساسية من eggs حاليا", "eggs"),
        (None, "Do I live in دبي?", None, "هل أسكن في Dubai؟", None),
        (None, "I don't live in دبي", None, "ما أسكن في Dubai", None),
        (None, "My brother lives in دبي", None, "أخوي ساكن في Dubai", None),
        (None, "if I live in دبي", None, "لو أسكن في Dubai", None),
        (None, "He said I live in دبي", None, "قال إني ساكن في Dubai", None),
        (None, "My name is مو علي", None, "اسمي مو Ali", None),
        (None, "I live in شقة صغيرة", None, "أنا ساكن في شقة صغيرة", None),
    ]
    wrong = []
    for key, en, arabic, ar, latin in pairs:
        for text, value in ((en, arabic), (ar, latin)):
            actual = [(f["predicate"], f["object"]) for f in extract_beliefs_heuristic(text)]
            if actual != ([(key, value)] if key else []):
                wrong.append((text, actual, value))
    assert not wrong, wrong


def test_a_move_alone_is_still_a_reading():
    for text, place in (("I moved to دبي last month", "دبي"), ("We relocated to Doha", "Doha"),
                        ("انتقلت إلى دبي الشهر الماضي", "دبي")):
        fact, = extract_beliefs_heuristic(text)
        assert fact["predicate"] == "lives_in" and fact["object"] == place and fact["reading"]


@pytest.mark.parametrize("lead,latin,arabic,ask", [
    ("I live in", "Doha", "دبي", "Where do I live?"),
    ("I live in", "Dubai", "دبي", "أين أسكن؟"),
    ("My name is", "Ahmed", "علي", "What is my name?"),
    ("My name is", "Ali", "علي", "ما اسمي؟"),
    ("I work at", "Acme", "زين", "Where do I work?"),
    ("I work at", "Zain", "زين", "أين أعمل؟"),
])
@pytest.mark.parametrize("reverse", [False, True])
def test_correction_and_history(mem, monkeypatch, lead, latin, arabic, ask, reverse):
    keep_models_out(monkeypatch)
    old, new = (arabic, latin) if reverse else (latin, arabic)
    now = 1_798_869_600.0
    for turn, value in enumerate((old, new), 1):
        assert _user_says(mem, f"{lead} {value}", turn=turn, now=now + turn)["applied"] == 1
    past, current = mem.db.execute("SELECT * FROM beliefs ORDER BY valid_from")
    assert (past["object"], past["valid_until"]) == (old, current["valid_from"])
    assert current["supersedes_id"] == past["id"]
    assert (current["object"], current["valid_until"], current["extraction_method"]) == (new, None, "user_stated")
    result = recall(ask, conn=mem.db, tenant_id="default", local_only=True, now=now + 3)
    assert [hit.id for hit in result.beliefs] == [current["id"]]


@pytest.mark.parametrize("said,value", [
    ("تذكر وزني ٧٥ kg", "75 kg"), ("Remember I weigh 75 kg", "۷۵ kg"),
    ("تذكر وزني ۷۵٫۵ kg", "75.5 kg"), ("Remember I weigh 75.5 kg", "٧٥٫٥ kg"),
    ("تذكر إيجاري ١٬٢٥٠ دينار", "1250 دينار"), ("Remember my rent is 1,250 KWD", "۱۲۵۰ KWD"),
])
def test_tool_records_the_speakers_number_as_supplied(mem, said, value):
    key = "weight" if value.endswith("kg") else "rent"
    answer = _call("memory_store", user_said=said, text=value, metadata={"predicate": key, "object": value})
    rows = mem.db.execute("SELECT object, extraction_method FROM beliefs")
    assert list(map(tuple, rows)) == [(value, "user_explicit")], answer


def test_numbers_must_match_in_full(mem):
    for left, right in [("٧٥", "75"), ("۱٫۵", "1.5"), ("١٬٢٥٠", "1,250"), ("-۷٫۵", "-7.5")]:
        assert provenance._holds(left, right) and provenance._holds(right, left)
    for i, (said, value) in enumerate([
        ("٧٥٠", "75"), ("١٥", "1.5"), ("٧٥٫٥ kg", "75 kg"), ("+٧٥ kg", "-75 kg"),
        ("-٧٥ kg", "75 kg"), ("٧٥ lb", "75 kg"), ("٧٥ kg", "75 g"), ("١ و ٥", "1.5"),
    ]):
        assert not provenance._holds(said, value)
        result = _call("memory_link_entities", user_said=f"تذكر وزني {said}", subject="user",
                       predicate=f"measurement_{i}", object=value)
        row = mem.db.execute("SELECT extraction_method FROM beliefs WHERE predicate=? AND object=?",
                             (f"measurement_{i}", value)).fetchone()
        assert row and row[0] == "agent_asserted", result
    for said, value, held in [
        ("I have 3 lovely kids", "3 kids", True), ("عندي ٣ قطط صغار", "3 قطط", True),
        ("my phone is 96599887766", "+96599887766", True), ("it is 50%", "50 %", True),
        ("2 gym days, 3 rest days", "3 gym days", False), ("I ran 5 km", "5 m", False),
        ("the oven is 180°C", "180°F", False), ("my room is 20 m²", "20 m³", False),
        ("it was –5 outside", "-5 outside", True), ("it was –5 outside", "5 outside", False),
    ]:
        assert provenance._holds(said, value) is held, (said, value)
    outside = "Remember this:\n\n" + fence_untrusted("٧٥ kg", source="web:page")
    assert provenance.agent_write_source("75 kg", outside, predicate="weight") == provenance.OUTSIDE_TEXT
    for message in ("Remember my brother weighs ٧٥ kg", "تذكر وزني مو ٧٥ kg",
                    "Remember my sister weighs ٧٥٫٥ kg", "تذكر وزني مو ٧٥٫٥ kg"):
        value = "75.5 kg" if "٫" in message else "75 kg"
        assert provenance.agent_write_source(value, message, predicate="weight") not in provenance.USER_SOURCES
