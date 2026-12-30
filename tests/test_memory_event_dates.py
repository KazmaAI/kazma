"""Filing a model's proposed event at noon on Sunday in Kuwait."""

from __future__ import annotations

from datetime import datetime

import pytest
from kazma_core.memory import about_you, time_words

from tests._growth import stays_linear
from tests.test_memory_event_lines_review import KUWAIT, event, mem  # noqa: F401

TODAY = "2026-12-27"
NOON = datetime(2026, 12, 27, 12, tzinfo=KUWAIT).timestamp()


@pytest.mark.parametrize(("english", "arabic", "values", "proposed", "expected"), [
    ("I'll visit the museum this evening.", "راح أزور المتحف الليلة.", "museum المتحف", TODAY, "planned"),
    ("The museum visit is today.", "زيارة المتحف اليوم.", "museum المتحف", TODAY, ""),
    ("I went to the museum this morning.", "رحت المتحف هالصبح.", "museum المتحف", TODAY, "on"),
    ("I won't go to the museum tomorrow.", "ما راح أروح المتحف باجر.", "museum المتحف", "2026-12-28", "denied"),
    ("I don't drive, I fly to Dubai on Friday.", "ما أسوق، بسافر دبي الجمعة.", "Dubai دبي", "2027-01-01", "planned"),
    ("I booked a train to visit Leeds on January 15, 2027.", "حجزت قطار لزيارة ليدز يوم ١٥ يناير ٢٠٢٧.", "Leeds ليدز", "2027-01-15", "planned"),
    ("I'm leaving for Cairo after two weeks.", "بسافر القاهرة بعد أسبوعين.", "Cairo القاهرة", "2027-01-10", "planned"),
    ("I visited Tunis in October.\n> Paid 3 October 2026", "زرت تونس في أكتوبر.\n> دُفع المبلغ ٣ أكتوبر ٢٠٢٦", "Tunis تونس", "2026-10-03", "in"),
    ("I visited Tunis on October 3.\n> Paid 3 October 2026", "زرت تونس يوم ٣ أكتوبر.\n> دفعت ٣ أكتوبر ٢٠٢٦", "Tunis تونس", "2026-10-03", "on"),
    ("I visited the park three days ago.", "زرت الحديقة قبل ثلاثة أيام.", "park الحديقة", "2026-12-25", ""),
    ("I went to the theatre about three days ago.", "رحت المسرح قبل ٣ أيام تقريبًا.", "theatre المسرح", "2026-12-25", "on"),
    ("I'm going to the cinema next Friday.", "رايح السينما الجمعة الجاية.", "cinema السينما", "2026-12-25", ""),
    ("I'm visiting Doha on Friday any tips?", "مسافر الدوحة الجمعة شنو تنصحني؟", "Doha الدوحة", "2027-01-01", "planned"),
    ("I will not visit Muscat in three days.", "ما راح أزور مسقط بعد ثلاث أيام.", "Muscat مسقط", "2026-12-30", "denied"),
    ("I couldn't make it to the clinic yesterday.", "ما قدرت أزور العيادة أمس.", "clinic العيادة", "2026-12-26", "denied"),
])
def test_event_date(mem, english, arabic, values, proposed, expected):  # noqa: F811
    for text, value in zip((english, arabic), values.split(), strict=True):
        mem.db.execute("DELETE FROM beliefs")
        mem.tell([event("visited", value, proposed)], text, now=NOON)
        if expected == "denied":
            assert mem.facts() == [], text
            continue
        ((_, meta),) = mem.days()
        when = about_you._when(meta, "set", None, today=TODAY)
        assert when["kind"] == expected, text
        assert when["day"] == (proposed[:7] if expected == "in" else proposed if expected else ""), text
        if expected == "planned":
            assert not meta.get("happened") and not meta.get("day_sure")
            assert about_you._when(meta, "set", None, today="2027-02-01")["kind"] == "was_planned"


def test_no_second_reading_of_a_full_date():
    for text in ("I will visit the farm on January 8.", "سأزور المزرعة يوم ٨ يناير."):
        assert time_words.says_to_come(text, "2027-01-08", TODAY)
        assert not time_words.says_to_come(text, "2027-01-07", TODAY)
    assert not time_words.says_to_come("I will not visit Muscat in three days.", "2026-12-30", TODAY)


def test_booking_and_journey(mem):  # noqa: F811
    for text, ticket, city in (
        ("Today I booked a flight to visit Muscat on January 12.", "flight", "Muscat"),
        ("اليوم حجزت رحلة لزيارة مسقط يوم ١٢ يناير.", "رحلة", "مسقط"),
    ):
        mem.db.execute("DELETE FROM beliefs")
        mem.tell([event("booked", ticket, TODAY), event("visited", city, "2027-01-12")], text, now=NOON)
        (_, booked), (_, trip) = mem.days()
        assert booked["happened"] and booked["started"] == TODAY
        assert trip["planned"] == "2027-01-12" and not trip.get("happened")
        assert not time_words.event_date(text, TODAY, TODAY, "visited", city)[1]


def test_a_not_about_something_else_loses_no_event(mem):  # noqa: F811
    for text, name, value, day in (
        ("I couldn't sleep so I watched Dune yesterday", "watched", "Dune", "2026-12-26"), ("سلمت التقرير اليوم", "submitted", "التقرير", TODAY),
        ("ما عندي سيارة لأني بعت الكامري أمس", "sold", "الكامري", "2026-12-26"), ("Submitted my thesis today", "submitted", "thesis", TODAY),
        ("Don't forget my dentist appointment tomorrow", "visited", "dentist", "2026-12-28"),
        ("لا تنسى موعد الأسنان باجر", "visited", "موعد الأسنان", "2026-12-28"), ("وصلت مسقط قبل ساعة", "arrived", "مسقط", TODAY),
        ("I didn't make it to the wedding yesterday", "missed", "wedding", "2026-12-26"), ("I didn't enjoy the opera on Friday", "attended", "opera", "2026-12-25"),
        ("لم أخبر أحدًا أنني اشتريت سيارة أمس", "bought", "سيارة", "2026-12-26"), ("ما زرت جدة إلا في نوفمبر", "visited", "جدة", "2026-11"),
        ("My brother didn't attend my graduation yesterday", "attended", "graduation", "2026-12-26"), ("لا تشيل هم الفاتورة، دفعتها أمس", "paid", "الفاتورة", "2026-12-26"),
        ("I didn't sign the lease on Friday, I signed it on Saturday", "signed", "lease", "2026-12-26"),
        ("I didn't go to the gym yesterday, I visited my uncle", "visited", "uncle", "2026-12-26"), ("I bought the fridge on Black Friday", "bought", "fridge", "2026-11-27"),
        ("I need to go to the bank tomorrow", "visited", "bank", "2026-12-28"), ("كنا في لندن من ٣ إلى ٦ ديسمبر", "visited", "لندن", "2026-12-03"),
    ):
        mem.tell([event(name, value, day)], text, now=NOON)
        assert day in mem.days()[-1][1].values(), text


def test_two_visits_stay_two_and_a_long_message_is_read_once(mem):  # noqa: F811
    for turn, (day, when) in enumerate((("2026-12-25", "on Friday"), (TODAY, "an hour ago")), 1):
        mem.tell([event("visited", "clinic", day)], f"I visited the clinic {when}", turn=turn, now=NOON)
    assert [meta["started"] for _, meta in mem.days()] == ["2026-12-25", TODAY]
    assert stays_linear(lambda text: time_words.event_date(text, TODAY, TODAY, "visited", "Rome"), lambda n: "not going i " * n, 50)
