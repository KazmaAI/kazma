"""Keep the reminder's own time separate from the errand and the reported event."""
from __future__ import annotations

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
