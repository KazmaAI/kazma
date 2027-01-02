"""Keep the reminder's own time separate from the errand and the reported event."""
from __future__ import annotations

import random
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from kazma_core.safety.commitment import relative_time as rt
from tests._growth import stays_linear

ZONE = ZoneInfo("Asia/Kuwait")
NOW = datetime(2026, 12, 30, 11, tzinfo=ZONE)


def _check(text, minutes):
    result = rt.resolve_remind(text, request_at=NOW, zone=ZONE)
    expected = ("clarify", None) if minutes is None else ("allow", NOW + timedelta(minutes=minutes))
    assert (result.decision, result.fire_at) == expected, text


@pytest.mark.parametrize("minutes,en,ar", [
    (75, "remind me in 1 hour 15 minutes to leave", "ذكرني بعد ساعة ١٥ دقيقة أطلع"),
    (90, "in 1 hr 30 min", "بعد ساعة، ٣٠ دقيقة"),
    (125, "in 2 hours 5 minutes to call Ali", "بعد ساعتين ٥ دقائق أتصل بعلي"),
    (130, "in two hours, ten minutes", "ذكرني بعد ساعتين 10 دقايق"),
    (75, "in an hour and 15 minutes", "بعد ساعة و15 دقيقة"),
    (75, "in an hour, 15 minutes", "بعد ساعة وربع"),
    (3060, "in ٢ days 3 hours", "بعد يومين ٣ ساعات"),
    (120, "remind me in 2 hours, 10 minutes before the call", "ذكرني بعد ساعتين، ١٠ دقايق قبل الاتصال"),
    (4320, "remind me in 3 days 2 hours before the flight", "ذكرني بعد ٣ أيام ساعتين قبل الرحلة"),
    (60, "in 1 hour 2 people come", "بعد ساعة ٢ من الشباب يوصلون"),
    (60, "in 1 hour not 15 minutes", "بعد ساعة مو ١٥ دقيقة"),
    (120, "remind me in 2 hours to boil eggs for 10 minutes", "ذكرني بعد ساعتين أحط الدجاج 40 دقيقة بالفرن"),
    (60, "remind me in an hour 15 minutes of stretching", "ذكرني بعد ساعة 5 دقايق راحة"),
    (60, "remind me in 1 hour 15 minutes 10 minutes before the gate closes", "ذكرني بعد ساعة 10 دقايق استراحة"),
    (120, "remind me in 2 hours 10 minute walk", "ذكرني بعد ساعتين، 10 دقايق تكفيني"),
    (120, "remind me in 2 hours 10 minutes walk", "ذكرني بعد ساعتين 15 دقيقة أمي تتصل"),
    (120, "in 2 hours 15 minutes that are for me", "ذكرني بعد ساعتين 10 دقايق شان"),
    (70, "remind me in 1 hour 10 minutes so I can leave", "ذكرني بعد ساعة 10 دقايق علشان أطلع"),
    (60, "remind me in 1 hour 15 minutes 10 minutes to leave", "ذكرني بعد ساعة 15 دقيقة 10 دقايق أطلع"),
    (1440, "remind me in 1 day 2 hours, 15 minutes to leave", "ذكرني بعد يوم ساعتين، 15 دقيقة أطلع"),
    (1575, "in 1 day, 2 hours, 15 minutes", "بعد يوم، ساعتين، 15 دقيقة"),
    (60, "remind me in 1 hour 1 minute walk", "ذكرني بعد ساعة 30 دقيقة أحمد يتصل"),
    (60, "remind me in 1 hour 15 minutes or at half past 8", "ذكرني بعد ساعة 15 دقيقة أو بعد ساعتين"),
    (1575, "in 1 day 2 hours 15 minutes to leave", "بعد يوم وساعتين 15 دقيقة أطلع"),
    (120, "remind me in 2 hours, 30 minutes meeting with Ali", "ذكرني بعد ساعتين، ٣٠ دقيقة اجتماع مع علي"),
    (105, "in 1 hour 45 minutes remind me to leave", "بعد ساعة 45 دقيقة ذكرني أطلع"),
    (1290, "remind me tomorrow at half past 8 to call Ali", "ذكرني باجر الساعة ٨ ونص أكلم علي"),
    (1305, "tomorrow at quarter to 9", "باجر الساعة ٩ إلا ربع"),
    (1335, "tomorrow at a quarter past 9", "غداً الساعة ٩ وربع"),
    (1320, "call Ali at half past 8, remind me tomorrow at 9", "ذكرني باجر الساعة ٩"),
    (1350, "tomorrow at half past 9", "ذكرني باجر الساعة ٩ ونص دقيقة أطلع"),
    (1330, "tomorrow at 9:10am", "ذكرني باجر الساعة 9 و 10 دقايق الصبح أكلم علي"),
    (2050, "tomorrow at 9:10pm", "ذكرني غداً الساعة ٩ و١٠ دقائق مساءً"),
    (1320, "remind me tomorrow at 9 to book a table for half past 8", "ذكرني باجر الساعة 9 أكلم محمد عن يوم 2 يناير"),
    (1320, "tomorrow at 9 not at half past 8", "باجر الساعة ٩ مو الساعة ٨ و١٠ دقايق"),
    (None, "tomorrow at half past 8 or 9", "باجر الساعة ٩ و٦٥ دقيقة الصبح"),
    (None, "remind me tomorrow not at half past 8", "ذكرني باجر مو الساعة ٩ و١٠ دقايق"),
    (None, "on January 2 at 9am", "ذكرني يوم ٢ الشهر"),
    (None, "in 1.5 hours", "الساعة ثمان ونص"),
    (None, "in 1h30m", "ذكرني يوم ٣١ فبراير الساعة ٩ الصبح"),
    (None, "at noon", "يوم 2"),
    (None, "tonight at 8", "كل يوم"),
    (1320, "Tomorrow we have guests, remind me at 9am", "باجر عندنا ضيوف، ذكرني الساعة 9 الصبح"),
])
def test_reminder_time(minutes, en, ar):
    for text in (en, ar):
        _check(text, minutes)


@pytest.mark.parametrize("hour", range(1, 13))
def test_spoken_clock_follows_numeric_clock(hour):
    word = next(w for w, n in rt.EN.items() if n == hour)
    for phrase, h, minute in (("half past", hour, 30), ("quarter past", hour, 15), ("quarter to", hour - 1 or 12, 45)):
        for name in (str(hour), word):
            numeric = rt.resolve_remind(f"tomorrow at {h}:{minute}", request_at=NOW, zone=ZONE)
            spoken = rt.resolve_remind(f"tomorrow at {phrase} {name}", request_at=NOW, zone=ZONE)
            assert (spoken.decision, spoken.fire_at) == (numeric.decision, numeric.fire_at), (phrase, name)


@pytest.mark.parametrize("text,minutes", [
    ("ذكرني يوم 2 يناير الساعة 9 الصبح أجدد الإقامة", 4200),
    ("ذكرني يوم ٢ الساعة ٩ الصبح", 4200),
    ("ذكرني يوم ٣١ الساعة ٤ العصر", 1740),
    ("ذكرني يوم ٣٠ ديسمبر الساعة ١٢ الظهر", 60),
    ("ذكرني بعد يوم", 1440), ("ذكرني خلال يوم", 1440), ("ذكرني يوم واحد", 1440),
    ("يومين", 2880),
])
def test_numbered_date_or_length(text, minutes):
    _check(text, minutes)


@pytest.mark.parametrize("who", ["عندي", "عندنا", "عنده", "عندها", "عندهم", "عندج", "وعندنا"])
def test_reported_clock(who):
    request = who + " اجتماع بكرة الساعة 2 الظهر، ذكريني الساعة "
    _check(request + "9 الصبح", 1320)
    _check(request + "3 العصر", None)


@pytest.mark.parametrize("who", ["we've got", "they’ve got", "Ali has", "I have"])
def test_reported_clock_english(who):
    request = who + " a meeting tomorrow at 2pm, remind me at "
    _check(request + "9am", 1320)
    _check(request + "3pm", None)


def test_spoken_clock_patterns_stay_linear():
    assert stays_linear(lambda s: rt._RE_CLOCK_PART_EN.search(s), lambda n: "at half past" + " " * n + "x", 128)
    assert stays_linear(lambda s: rt._RE_CLOCK_MINUTES_AR.search(s), lambda n: "الساعه 9 و" + " " * n + "x", 128)
    for make in (lambda n: " " + "ا" * n, lambda n: " " + "ات" * n + "x", lambda n: " " * n + "x"):
        assert stays_linear(lambda s: rt._bare_minutes("5", s), make, 128)


@pytest.mark.parametrize("minutes,en,ar", [
    (1680, "we've got guests tomorrow, at 3pm remind me to call Ali", "باجر عندنا ضيوف، الساعة ٣ العصر ذكرني أجهز"),
    (None, "tomorrow at 9 or at half past 8", "باجر الساعة ٩ أو الساعة ٨ و١٠ دقايق"),
    (120, "remind me in 2 hours to book a table at half past 8 or 9", "ذكرني بعد ساعتين أحجز طاولة الساعة ٨ و١٠ دقائق أو ٩"),
    (None, "tomorrow at half past eight thirty", "باجر الساعة ٩ و١٠ دقايق أو ٢٠"),
    (None, "tomorrow at half past 8 and 10 minutes", "ذكرني يوم ٢ يناير الساعة ٩ الصبح أو ١٠"),
    (1320, "we've got a meeting tomorrow at half past 8, remind me at 9am", "عندنا اجتماع باجر الساعة ٨ ونص، ذكرني الساعة ٩ الصبح"),
    (1330, "tomorrow at 9:10", "ذكرني باجر الساعة ٩ وعشر دقائق الصبح"),
    (1485, "tomorrow at quarter to 12 pm", "باجر الساعة ١١:٤٥ الصبح"),
    (75, "in 1 hour, and 15 minutes", "بعد ساعة، و١٥ دقيقة"),
])
def test_second_time(minutes, en, ar):
    for text in (en, ar):
        _check(text, minutes)


@pytest.mark.parametrize("minutes,en,ar", [
    # "half 8" and «9 و 5» beside a clock
    (1290, "remind me tomorrow at half 8 to call Ali", "ذكرني باجر الساعة ٨ ونص أكلم علي"),
    (1290, "tomorrow half eight remind me to leave", "باجر الساعة 8 ونص ذكرني أطلع"),
    (2010, "remind me tomorrow at half 8pm to call Ali", "ذكرني باجر الساعة 8 ونص المسا أكلم علي"),
    (1325, "remind me tomorrow at 9:05am to call Ali", "ذكرني باجر الساعة 9 و 5 الصبح أكلم علي"),
    (1325, "tomorrow at 9:05", "باجر الساعة ٩ و٥"),
    (1340, "remind me tomorrow at 9:20 to call Ali", "ذكرني باجر الساعة 9 و 20 أكلم علي"),
    (2045, "tomorrow at 9:05pm remind me", "غداً الساعة ٩ وخمس مساءً ذكرني"),
    (1315, "remind me tomorrow at 8:55 to call Ali", "ذكرني باجر الساعة 9 إلا خمس أكلم علي"),
    (None, "remind me tomorrow at half 5 to call Ali", "ذكرني باجر الساعة 9 و 5 موعد الأسنان"),
    (1440, "remind me tomorrow that in half 8 people leave", "ذكرني باجر أطلب نص 8 كيلو"),
    (30, "remind me in half an hour to cut half 8 cakes", "ذكرني بعد نص ساعة أقص 8 كيكات"),
    (1305, "tomorrow at quarter to 9 remind me to be there at half 8", "ذكرني باجر الساعة 9 إلا ربع أكون هناك"),
    (1320, "remind me to be there at half 8 tomorrow at 9am", "ذكرني باجر الساعة 9 و 5 أشخاص يوصلون"),
    (1320, "remind me tomorrow at 9am to buy 5 games for the kids", "ذكرني باجر الساعة 9 و 5 ألعاب حق العيال"),
    (1335, "remind me tomorrow at quarter past 9 to call Ali", "ذكرني باجر الساعة 9 وربع و 5 أشخاص معاي"),
    # back from the event that was told
    (1260, "we have a meeting tomorrow at 9am, remind me an hour before it", "باجر الساعة 9 الصبح عندنا اجتماع، ذكرني قبله بساعة"),
    (1290, "the party is tomorrow at 9am, remind me half an hour before", "الحفلة باجر الساعة ٩ الصبح، ذكرني قبلها بنص ساعة"),
    (1290, "I have the dentist tomorrow at half 9, remind me an hour before it to leave", "عندي موعد باجر الساعة 9 ونص ذكرني أطلع قبله بساعة"),
    (1860, "my flight is tomorrow at 8pm, can you remind me 2h before it?", "رحلتي باجر الساعة ٨ المسا، ممكن تذكرني قبلها بساعتين؟"),
    (1260, "we've got guests tomorrow at 9am so remind me tomorrow an hour before it", "عندنا ضيوف باجر الساعة 9 الصبح ذكرني باجر قبلها بساعة"),
    (None, "we have a meeting tomorrow, remind me an hour before it", "عندنا اجتماع باجر، ذكرني قبله بساعة"),
    (None, "we have a meeting at 9am, remind me an hour before it", "عندنا اجتماع يوم الجمعة الساعة 9 الصبح، ذكرني قبله بساعة"),
    (None, "we have a meeting tomorrow at 9am and an exam at 11am, remind me an hour before it",
     "عندنا اجتماع باجر الساعة 9 الصبح وامتحان الساعة 11 الصبح، ذكرني قبله بساعة"),
    (None, "we have a meeting tomorrow at 9am, remind me before it", "عندنا اجتماع باجر الساعة 9 الصبح، ذكرني قبله"),
    (None, "we have a meeting tomorrow at 9am, remind me two days before it", "عندنا اجتماع باجر الساعة 9 الصبح، ذكرني قبله بيومين"),
    (1320, "tomorrow at 9am remind me to eat an hour before it", "باجر الساعة 9 الصبح ذكرني آكل قبلها بساعة"),
    (120, "in 2 hours remind me to take the pill an hour before", "بعد ساعتين ذكرني آخذ الدوا قبلها بساعة"),
    (1620, "remind me 1h before the meeting tomorrow at 3pm", "ذكرني ساعة قبل الاجتماع باجر الساعة 3 العصر"),
    (1320, "remind me tomorrow at 9am to warm it 10m before lunch", "ذكرني باجر الساعة 9 الصبح أحميه 10 دقايق قبل الغدا"),
    # a weekday is no length
    (None, "remind me on Friday to wash the car", "ذكرني يوم الجمعة أغسل السيارة"),
    (None, "on Friday", "يوم الجمعة"),
    (None, "remind me after Friday to wash the car", "ذكرني بعد يوم الجمعة أغسل السيارة"),
    (None, "remind me every Friday", "ذكرني كل يوم جمعة"),
    (1440, "remind me in a day to pack for Friday", "ذكرني بعد يوم أجهز حق يوم الجمعة"),
    # no date holds it
    (None, "remind me in 99999999999h to call Ali", "ذكرني بعد ٩٩٩٩٩٩٩٩٩٩٩ ساعة أكلم علي"),
    (None, "in 99999999999 days", "بعد 99999999999 يوم"),
    (None, "remind me in 500000 weeks", "ذكرني بعد 500000 أسبوع"),
    (None, f"in {'9' * 400} hours", f"بعد {'9' * 400} ساعة"),
    (120, "remind me in 2 hours to pay 99999999999 dinars", "ذكرني بعد ساعتين أدفع 99999999999 دينار"),
    # the part of the day behind a comma
    (1140, "remind me tomorrow, in the morning at 6 to run", "ذكرني باجر، الصبح الساعة 6 أركض"),
    (1680, "tomorrow, in the afternoon at 3 remind me to run", "غداً، العصر الساعة ٣ ذكرني أركض"),
    (1980, "tomorrow, in the evening at 8 remind me to call Ali", "باجر، المسا الساعة 8 ذكرني أكلم علي"),
    (1320, "remind me tomorrow at 9 to buy milk, in the evening guests come", "ذكرني باجر الساعة 9 أشتري حليب، المسا عندنا ضيوف"),
])
def test_everyday_time(minutes, en, ar):
    for text in (en, ar):
        _check(text, minutes)


@pytest.mark.parametrize("opening", ["مسا الخير", "هلا وغلا", "الله يسلمج", "قواج الله", "إي والله", "انزين", "عفواً", "ممكن طلب"])
def test_opening_before_a_delay(opening):
    _check(opening + " بعد ساعتين ذكريني أكلم أمي", 120)
    _check(opening + " الضيوف بعد ساعتين ذكريني أطبخ", None)


def test_a_length_no_date_can_hold():
    west = "9999-12-31T23:59:00-12:00"
    reset = [{"predicate": "copilot_next_reset", "object": "2027-01-25 09:00"}]
    assert rt.compact_relative_delta("99999999999h") is None and rt.compact_relative_delta("10m") == timedelta(minutes=10)
    assert rt.parse_absolute_timing(west) is None and rt.parse_belief_date(west) is None
    assert rt.validate_timing_against_memory("99999999999h", reset, request_at=NOW, zone=ZONE) == ("not_absolute", None)
    assert rt.detect_conflicts(NOW, reset, matched_event_predicate="copilot_next_reset", lead=timedelta.max) == []
    for text in ("remind me 99999999999 hours before the copilot reset", "ذكرني قبل copilot reset ب 99999999999 ساعة"):
        assert rt.resolve_remind(text, request_at=NOW, zone=ZONE, memory_beliefs=reset).decision == "clarify", text


@pytest.mark.parametrize("make", [
    lambda n: "remind me tomorrow " + "at half " * n,
    lambda n: "remind me tomorrow to go " + "at half 8 " * n,
    lambda n: "we meet tomorrow at 9am, remind me " + "an hour before it " * n,
    lambda n: "tomorrow " * n + "at 9am we meet, remind me an hour before it",
    lambda n: "عندنا اجتماع " + "بعد يوم " * n + "الساعة 9 الصبح ذكرني قبله بساعة",
    lambda n: "remind me tomorrow" + ", in the morning" * n + " at 6",
    lambda n: "بعد ساعتين " + "مساج الله بالخير " * n + "ذكريني",
])
def test_everyday_times_stay_linear(make):
    assert stays_linear(lambda s: rt.resolve_remind(s, request_at=NOW, zone=ZONE), make, 64)


START = datetime(2027, 1, 2, 9, tzinfo=ZONE)
DAYS = [(1, "tomorrow", "غدًا"), (1, "tomorrow", "باجر"), (1, "tomorrow", "بكرة"),
        (1, "tomorrow", "باچر"), (2, "day after tomorrow", "بعد غد")]


@pytest.mark.parametrize("due,en,ar", [
    ("09:00", "", ""), ("15:30", "3:30 pm", "٣:٣٠ م"), ("15:30", "3:30pm", "٣:٣٠م"),
    ("15:30", "3:30 in the afternoon", "٣:٣٠ مساءً"), ("15:30", "3:30 pm", "3:30 pm"),
    ("15:30", "at 3:30 p.m.", "الساعة ۳:۳۰ م"), ("15:30", "15:30", "15:30"),
    ("15:30", "at 15:30", "الساعة ١٥:٣٠"), ("15:30", "at half past 3pm", "الساعة ٣ ونص العصر"),
    ("00:30", "at 12:30 am", "الساعة ١٢:٣٠ صباحًا"), ("00:30", "12:30am", "۱۲:۳۰ص"),
    (None, "at 12:30 at night", "الساعة ١٢:٣٠ بالليل"), ("00:30", "at 12:30 am", "الساعة 12:30 ص"),
    (None, "at 12 at night", "الساعة ١٢ بالليل"), ("12:00", "at 12 noon", "الساعة ١٢ الظهر"),
    ("12:30", "12:30 pm", "١٢:٣٠ م"), ("12:00", "at 12pm", "الساعة ١٢ م"),
    ("00:15", "at 12:15 in the morning", "الساعة ١٢:١٥ في الصباح"),
    (None, "night at 12", "بالليل الساعة ١٢"), ("03:30", "03:30", "۰۳:۳۰"),
    (None, "after lunch", "بعد الغداء"), (None, "after the afternoon", "بعد العصر"),
    (None, "before sunset", "قبل المغرب"), (None, "3:75 pm", "٣:٧٥ م"), (None, "pm", "م"),
    (None, "3pm or 5pm", "٣ م أو ٥ م"), (None, "before 3pm", "قبل ٣ م"),
    (None, "1530", "١٥٣٠"), (None, "at 12:30 am pm", "الساعة ١٢:٣٠ ص م"),
])
def test_day_and_clock(monkeypatch, due, en, ar):
    from kazma_core.safety.commitment import authorize, store

    monkeypatch.setattr(authorize, "_operator_zone", lambda: ZONE)
    monkeypatch.setattr(store, "create_commitment", lambda *a, **kw: "test")
    for days, en_day, ar_day in DAYS:
        _check_pair(authorize, days, en_day, ar_day, due, en, ar)


def _check_pair(authorize, days, en_day, ar_day, due, en, ar):
    date = (START + timedelta(days=days)).date().isoformat()
    expected = datetime.fromisoformat(f"{date}T{due}+03:00") if due else None
    for day, clock, sentence in [(en_day, en, "remind me {} to call Dana"), (ar_day, ar, "ذكرني {} أتصل بدانة")]:
        words = f"{day} {clock}".strip()
        text = sentence.format(words)
        result = rt.resolve_remind(text, request_at=START, zone=ZONE)
        assert (result.decision, result.fire_at) == ("allow" if due else "clarify", expected), text
        for mode in ("balanced", "strict"):
            def decide(timing, user=text, policy=mode, memory=None):
                return authorize.authorize_effect("schedule_task", {"timing": timing}, user_text=user,
                                                  request_at=START, cfg={"mode": policy}, memory_beliefs=memory or [])

            exact = decide(f"{date}T{due or '17:30'}")  # the model's own reading, when Kazma has none
            assert exact.decision == "allow" and exact.rewritten_args["timing"] == f"{date}T{due or '17:30'}:00+03:00"
            for d in (decide(""), decide(words), decide(words, "yes")):
                if due:
                    assert d.decision == "allow" and datetime.fromisoformat(d.rewritten_args["timing"]) == expected, (text, d)
                else:
                    assert d.decision == "deny" and "ask" in d.reason, (text, d)
            if clock and due:
                wrong = f"{date}T17:30"
                assert decide(wrong, memory=[{"predicate": "passport_expires", "object": "2027-04-01"}]).decision == "clarify"
                assert decide(wrong).decision == ("clarify" if mode == "strict" else "allow")
            for extra in (" unparsed", " غيرمفهوم"):
                assert decide(words + extra, "yes").decision == "deny"


@pytest.mark.parametrize("text,due", [
    ("remind me tomorrow to pay 20.00 kd", "09:00"), ("ذكرني باجر أحول 10.00 دينار", "09:00"),
    ("remind me to pay the 8.50 invoice tomorrow at 4pm", "16:00"),
    ("ذكرني أشتري 1.50 كيلو باجر الساعة 4 العصر", "16:00"),
    ("remind me tomorrow at 8.30 to call Dana", "08:30"), ("ذكرني باجر 3.30 العصر أتصل بدانة", "15:30"),
    ("remind me to pay 20.00 tomorrow at 9am", "09:00"), ("ذكرني أحول 20.00 باجر الساعة 9 الصبح", "09:00"),
    ("remind me tomorrow around 3pm to call Dana", "15:00"), ("remind me tomorrow around 3 to call Dana", None),
    ("remind me to call Dana at 5 tomorrow at 9am", None), ("remind me between 9am and 11 tomorrow", None),
    ("ذكرني بين 3 العصر و 5 باجر", None), ("ذكرني من 9 الصبح إلى 11 باجر", None),
    ("remind me from 9am - 11 tomorrow", None), ("ذكرني 9 الصبح ولا 11 باجر", None),
    ("remind me to read chapter 7 tomorrow at 9am", "09:00"), ("remind me on 3/5 tomorrow at 9am", None), ("ذكرني باجر حوالي 3 أتصل بدانة", None),
    ("remind me tomorrow between 3pm and 5pm to call Dana", None), ("ذكرني باجر بين 3 م و5 م أتصل بدانة", None),
    ("remind me tomorrow to pay 5 at noon", None), ("remind me tomorrow to pay 10.50 at midnight", None),
    ("remind me tomorrow at 12 noon to call Dana", "12:00"), ("remind me tomorrow at lunch to call Dana", None),
    ("remind me to pay for dinner tomorrow at 7pm", "19:00"), ("remind me tomorrow at 12pm for lunch", "12:00"),
    ("remind me tomorrow at 8 for dinner", None), ("remind me tomorrow evening at 8 for dinner", "20:00"),
    ("ذكرني أدفع حق الغداء باجر الساعة 1 الظهر", "13:00"), ("ذكرني باجر الساعة 6 المسا حق الغروب", "18:00"),
])
def test_an_amount_is_no_clock(text, due):
    res = rt.resolve_remind(text, request_at=START, zone=ZONE)
    expected = datetime.fromisoformat(f"2027-01-03T{due}+03:00") if due else None
    assert (res.decision, res.fire_at) == ("allow" if due else "clarify", expected), text


def test_random_clock_is_right_or_asks():
    rng = random.Random(20270102)
    for _ in range(500):
        days, *names = rng.choice(DAYS)
        hour, minute = rng.randrange(1, 13), rng.randrange(60)
        pm = rng.randrange(2)
        period = rng.choice(("pm", "م", "مساءً") if pm else ("am", "ص", "صباحًا"))
        digits = rng.choice(("0123456789", "٠١٢٣٤٥٦٧٨٩", "۰۱۲۳۴۵۶۷۸۹"))
        clock = f"{hour}:{minute:02}".translate(str.maketrans("0123456789", digits))
        words = f"{rng.choice(names)} {rng.choice(('', 'at ', 'الساعة '))}{clock}{rng.choice(('', ' '))}{period}"
        res = rt.resolve_remind(words, request_at=START, zone=ZONE)
        expected = START.replace(hour=hour % 12 + 12 * pm, minute=minute) + timedelta(days=days)
        assert (res.decision, res.fire_at) in (("allow", expected), ("clarify", None)), words


def test_daily_clocks_agree_with_one_offs():
    from kazma_core.cron.timing import parse_recurrence

    for en, ar, expected in [("12:30am", "١٢:٣٠ ص", 0), ("12:30pm", "۱۲:۳۰ م", 12), ("15:30", "١٥:٣٠", 15)]:
        series = parse_recurrence("every day at " + en)
        assert (series.hour, series.minute) == rt._clock_in_text("باجر " + ar) == (expected, 30)
