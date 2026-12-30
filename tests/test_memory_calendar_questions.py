"""Calendar windows in English, Gulf Arabic and standard Arabic."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from kazma_core.memory.time_words import read_time

KUWAIT = ZoneInfo("Asia/Kuwait")
NOW = datetime(2026, 12, 30, 12, tzinfo=KUWAIT).timestamp()


def _window(question, zone=KUWAIT):
    ask = read_time(question, now=NOW, zone=zone)
    return (ask.start, ask.end) if ask and ask.period else None


def _at(day, zone=KUWAIT):
    return datetime.fromisoformat(day).replace(tzinfo=zone).timestamp()


@pytest.mark.parametrize("first,last,english,arabic", [
    ("20240303", "20240303", "What did I buy on March 3, 2024?", "وين كنت يوم ٣ مارس ٢٠٢٤؟"),
    ("20240303", "20240303", "What did I buy on 3 March 2024?", "ماذا اشتريت في 3 مارس 2024؟"),
    ("20240303", "20240303", "Where was I on 3rd of March 2024?", "وين رحت ٣ من شهر مارس ٢٠٢٤؟"),
    ("20240303", "20240303", "Who did I meet on March 3rd 2024?", "من قابلت يوم 3 مارس ٢٠٢٤؟"),
    ("20240303", "20240303", "What did I buy March 3rd of 2024?", "شنو شريت يوم ٣ مارس، ٢٠٢٤؟"),
    ("20240303", "20240303", "What did I buy on March 3,2024?", "وين كنت في ٣ مارس عام ٢٠٢٤؟"),
    ("20240303", "20240303", "What did I say on 3 March 2024 about 5 April?", "شنو قلت يوم ٣ مارس ٢٠٢٤ عن ٥ أبريل؟"),
    ("20240303", "20240303", "What did I say on 2024-03-03?", "ماذا قلت في ٢٠٢٤-٠٣-٠٣؟"),
    ("20240303", "20240303", "What did I buy on 3/3/2024?", "شنو شريت يوم ٣/٣/٢٠٢٤؟"),
    ("20260303", "20260303", "Where was I on March 3rd?", "وين كنت ٣ مارس؟"),
    ("20260303", "20260303", "What did I buy on the 3rd of March?", "ماذا اشتريت يوم 3 مارس؟"),
    ("20260303", "20260303", "Where was I on 3 March?", "أين كنت في ٣ آذار؟"),
    ("20260303", "20260303", "What did I buy on Mar 3?", "شنو شريت يوم ٣/٣؟"),
    ("20251231", "20251231", "What did I buy on December 31?", "شنو شريت في ٣١ ديسمبر؟"),
    ("20240229", "20240229", "What did I say on February 29?", "ماذا قلت في ٢٩ فبراير؟"),
    ("20240413", "20240413", "Who did I meet on 13/4/2024?", "وين كنت في ١٣/٤/٢٠٢٤؟"),
    ("20240413", "20240413", "Who did I meet on 4/13/2024?", "وين كنت في 13/4/2024؟"),
    ("20240403", "20240403", "What did I buy on April 3, 2024?", "وين كنت في ٣/٤/٢٠٢٤؟"),
    ("20240403", "20240403", "What did I buy on 3rd April 2024?", "أين كنت يوم 3/4/2024؟"),
    ("20261230", "20261230", "Where was I on December 30?", "وين كنت يوم ٣٠ ديسمبر؟"),
    ("20261227", "20261227", "Where was I on December 27?", "وين كنت يوم ٢٧ ديسمبر؟"),
    ("20261101", "20261130", "List all the places I visited in November", "عطني كل رحلاتي في نوفمبر"),
    ("20261101", "20261130", "List all the places I went to in November", "ما الأماكن التي زرت في نوفمبر؟"),
    ("20261101", "20261130", "List the things I bought in November", "ما مشترياتي في نوفمبر؟"),
    ("20261101", "20261130", "List the people I met in November", "من قابلت في نوفمبر؟"),
    ("20261101", "20261130", "List my trips in November", "وين رحت في نوفمبر؟"),
    ("20261101", "20261130", "List my purchases in November", "ماذا اشتريت في نوفمبر؟"),
    ("20260801", "now", "What did I buy since August?", "شنو قلت من أغسطس لليوم؟"),
    ("20260801", "now", "Since August, what have I spent?", "شنو صرفت من أغسطس لليوم؟"),
    ("20260801", "now", "What did I buy from August until today?", "شنو شريت من أغسطس؟"),
    ("20260801", "now", "What have I bought since August?", "ماذا اشتريت منذ أغسطس؟"),
    ("20240801", "now", "What did I say since August 2024?", "ماذا قلت منذ شهر أغسطس ٢٠٢٤؟"),
    ("20260303", "now", "What did I buy since March 3rd?", "شنو شريت من ٣ مارس؟"),
    ("20240303", "now", "What did I buy from 3 March 2024 to today?", "شنو شريت من ٣ مارس ٢٠٢٤ لليوم؟"),
    ("20240303", "now", "What did I say since 2024-03-03?", "ماذا قلت منذ ٣/٣/٢٠٢٤؟"),
    ("20240101", "now", "Where have I lived since 2024?", "وين كنت ساكن منذ ٢٠٢٤؟"),
    ("20240303", "now", "What did I buy since 3 March 2024?", "ماذا اشتريت منذ يوم ٣ مارس ٢٠٢٤؟"),
    ("20261229", "now", "What did I buy since yesterday?", "شنو قلت من أمس لليوم؟"),
    ("20261101", "now", "What did I buy from last month until today?", "شنو شريت من الشهر اللي راح لليوم؟"),
    ("20250101", "now", "What did I buy since last year?", "شنو قلت من السنة اللي طافت؟"),
    (None, None, "What did I buy on 3/4/2024?", "وين كنت يوم ٣١/٤/٢٠٢٤؟"),
    (None, None, "What do I have on 3 March?", "شنو عندي يوم ٣ مارس؟"),
    (None, None, "Where do I need to be on 3 March?", "وين لازم أكون يوم ٣ مارس؟"),
    (None, None, "What will I buy on March 3?", "شنو راح أشتري ٣ مارس؟"),
    (None, None, "What did I do on March 3, 2027?", "ماذا قلت في ٣ مارس ٢٠٢٧؟"),
    (None, None, "When did I install Windows 11?", "متى شريت ويندوز ١١؟"),
    (None, None, "What did I call project 2024?", "شنو قلت عن مشروع ٢٠٢٤؟"),
    (None, None, "List my trips for project 2024", "عطني رحلاتي لمشروع ٢٠٢٤"),
    (None, None, "List my trips for 2024", "عطني رحلاتي بـ٢٠٢٤"),
    ("20250101", "20251231", "What did I buy on 2/3 last year?", "شنو شريت يوم ٣١/٤ السنة الماضية؟"),
    ("20260303", "20260310", "What did I buy on March 3, March 10?", "شنو شريت يوم ٣ مارس، ١٠ مارس؟"),
    ("20260303", "20260310", "What did I buy on March 3 or March 10?", "شنو شريت يوم ٣ مارس أو ١٠ مارس؟"),
    ("20260303", "20260310", "Where was I on 3-10 March?", "وين كنت يوم ٣-١٠ مارس؟"),
    ("20240801", "20240831", "What did I say in August 2024 about my call on March 3?", "شنو قلت في أغسطس ٢٠٢٤ عن مكالمتي يوم ٣ مارس؟"),
    ("20240229", "20240301", "Where was I from Feb 29 to March 1?", "وين كنت من ٢٩ فبراير لي ١ مارس؟"),
    (None, None, "Who did I meet on 13/4/24?", "من قابلت في ١٣/٤/٢٤؟"),
    (None, None, "What did I write in part 3 of March's plan?", "شنو كتبت في الجزء ٣ من خطة مارس؟"),
    (None, None, "What did I buy for $3.03?", "شنو شريت بسعر ٣.٠٣ دنانير؟"),
    (None, None, "Who did I call at 555-03-03-2024?", "من قابلت على رقم ٥٥٥-٠٣-٠٣-٢٠٢٤؟"),
    (None, None, "Who said I may leave?", "من قال لي يمكن أطلع؟"),
    (None, None, "What did I say about March 3, 2024?", "شنو قلت عن يوم ٣ مارس ٢٠٢٤؟"),
    (None, None, "What did I say about 3 March?", "ماذا قلت عن ٣ مارس؟"),
    (None, None, "When did I install version 3.3.2024?", "متى شريت النسخة ٣.٣.٢٠٢٤؟"),
    (None, None, "What did I say about March 2024?", "شنو قلت عن شهر مارس ٢٠٢٤؟"),
    (None, None, "What did I buy since 3/4/2024?", "ماذا اشتريت منذ ٣١ فبراير؟"),
    (None, None, "What did I pay for 3.03 kg?", "شنو شريت بقيمة ٣.٠٣؟"),
    (None, None, "What will my trips in March include?", "شنو رحلاتي الجاية في مارس؟"),
    (None, None, "Check my CV? I visited Rome in May.", "ممكن تراجع سيرتي الذاتية؟ شريت Sandals في مايو."),
    ("20250303", "20250303", "what happened on the 3rd of March last year?", "يوم ٣ مارس السنة اللي طافت"),
    ("20260303", "20260303", "on March 3 this year", "وين كنت يوم ٣ مارس هالسنة؟"),
    ("20261103", "20261103", "on the 3rd of last month", "يوم 3 الشهر اللي راح"),
    ("20261122", "20261122", "Who did I meet on the 22nd last month?", "ماذا اشتريت في ٢٢ من الشهر الماضي؟"),
    ("20261208", "20261208", "What did I do on the 8th of this month?", "وين رحت يوم ٨ هالشهر؟"),
    ("20250516", "20250516", "Where was I May 16 last year?", "من قابلت ١٦ مايو العام الماضي؟"),
    ("20250413", "20250413", "What did I buy on 13/4 last year?", "شنو شريت يوم ١٣/٤ السنة الماضية؟"),
    ("20260303", "20260310", "what did I do from March 3 to March 10?", "من ٣ مارس لـ ١٠ مارس"),
    ("20260303", "20260310", "what did I do between March 3 and March 10?", "بين ٣ مارس و١٠ مارس"),
    ("20260303", "20260310", "Where was I from 3 to 10 March?", "من 3 إلى 10 مارس"),
    ("20261224", "20261225", "what did I eat on 24 December and 25 December?", "شنو أكلت يوم ٢٤ ديسمبر و٢٥ ديسمبر؟"),
    ("20260303", "20260307", "What did I buy between March 3 and March 7?", "شنو شريت بين ٣ مارس و٧ مارس؟"),
    ("20260303", "20260310", "What did I do from March 10 to March 3?", "شنو سويت من ١٠ مارس إلى ٣ مارس؟"),
    ("20250303", "20250310", "Where was I March 3 to 10, 2025?", "وين كنت من ٣ إلى ١٠ مارس ٢٠٢٥؟"),
    ("20250303", "20250310", "Where was I from March 3 to March 10 last year?", "وين كنت بين ٣ و١٠ مارس العام الماضي؟"),
    ("20240229", "20240302", "Where was I between Feb 29 and Mar 2, 2024?", "وين كنت من ٢٩ فبراير إلى ٢ مارس ٢٠٢٤؟"),
    ("20240205", "20250610", "Where was I June 10, 2025 and Feb 5, 2024?", "وين كنت ١٠ يونيو ٢٠٢٥ و٥ فبراير ٢٠٢٤؟"),
    ("20261201", "20261212", "What did I buy from 2026-12-01 to 2026-12-12?", "شنو شريت من ١/١٢ إلى ١٢/١٢؟"),
    ("20260501", "20260731", "from May to July", "كنت في لندن من مايو إلى يوليو، وين سكنت؟"),
    ("20260801", "20261031", "What did I do from August through October?", "شنو سويت من أغسطس لأكتوبر؟"),
    ("20250501", "20250731", "between May and July 2025", "وين كنت بين مايو ويوليو ٢٠٢٥؟"),
    ("20251101", "20260131", "from November to January", "وين كنت من نوفمبر إلى يناير؟"),
    ("20241101", "20250131", "Where was I from Nov 2024 to Jan 2025?", "وين كنت من نوفمبر ٢٠٢٤ إلى يناير ٢٠٢٥؟"),
    ("20240101", "20240229", "What did I do from January to February 2024?", "ماذا فعلت من يناير حتى فبراير ٢٠٢٤؟"),
    ("20250101", "20251231", "list my trips in 2025", "منو قابلت في ٢٠٢٥؟"),
    ("20230101", "20241231", "Where did I travel in 2023 and 2024?", "وين سافرت في ٢٠٢٣ و٢٠٢٤؟"),
    ("20230101", "20251231", "What did I buy between 2023 and 2025?", "شنو شريت بين ٢٠٢٣ و٢٠٢٥؟"),
    ("20261224", "now", "What did I do after 24 December?", "شنو سويت بعد يوم ٢٤ ديسمبر؟"),
    ("20240303", "now", "What did I buy after the 3rd of March 2024?", "ماذا اشتريت بعد ٣ مارس ٢٠٢٤؟"),
    (None, None, "What did you tell me before March 3?", "شنو قلت لي قبل ٣ مارس؟"),
    (None, None, "What had I paid by March 3?", "كم صرفت لين يوم ٣ مارس؟"),
    (None, None, "What did I say about my 2023 and 2024 taxes?", "شنو قلت عن ضرايب ٢٠٢٣ و٢٠٢٤؟"),
    ("20240101", "20241231", "List my purchases during 2024", "منو قابلت في 2024؟"),
    ("20240101", "20241231", "List my visits in the year 2024", "عطني رحلاتي في سنة 2024"),
    ("20240101", "20241231", "List the people I met in 2024", "ماذا اشتريت خلال عام ٢٠٢٤؟"),
    ("20231201", "20231231", "Where was I in December 2023?", "من قابلت في ديسمبر ٢٠٢٣؟"),
    ("20261229", "20261229", "What did I say yesterday at 3/4?", "شنو قلت أمس الساعة 3/4؟"),
    ("20261223", "20261229", "What did I score last week, 13/14?", "شنو قلت الأسبوع اللي طاف عن ٣/٤؟"),
    ("20261228", "20261228", "What did I say the day before yesterday at 4/4?", "ماذا قلت أول أمس الساعة ٤/٤؟"),
    ("20240201", "20240229", "What did I buy on 31 February 2024?", "شنو شريت يوم ٣١ فبراير ٢٠٢٤؟"),
    ("20240101", "20241231", "What did I buy in 2024-02-31?", "ماذا اشتريت في ٢٠٢٤-٠٢-٣١؟"),
    ("20250303", "20250303", "What did I say last year on March 3?", "السنة اللي راحت شنو قلت يوم ٣ مارس؟"),
    ("20240303", "20240303", "What did I say in 2024 on March 3?", "شنو قلت في ٢٠٢٤ يوم ٣ مارس؟"),
    ("20260303", "20260303", "What did I say about Pixel on March 3?", "شنو قلت عن بكسل يوم ٣ مارس؟"),
    ("20260303", "20260310", "What did I buy on March 3 and on March 10?", "شنو شريت يوم ٣ مارس ويوم ١٠ مارس؟"),
    ("20251231", "20260102", "Where was I from Dec 31 to Jan 2?", "وين كنت من ٣١ ديسمبر إلى ٢ يناير؟"),
    ("20260303", "20260410", "Where was I from April 10 to March 3?", "وين كنت من ١٠ أبريل لي ٣ مارس؟"),
    ("20260501", "20260731", "What did I do from May till July?", "شنو شريت من مايو لي يوليو؟"),
    ("20261223", "20261229", "What did I say last week about X on March 3?", "شنو قلت الأسبوع الماضي عن طلب يوم ٣ مارس؟"),
])
def test_calendar_range(first, last, english, arabic):
    """Both days inclusive in Kuwait, or through the question's timestamp."""
    expected = None
    if first:
        expected = _at(first), NOW + 1 if last == "now" else _at(last) + 86400
    for question in (english, arabic):
        assert _window(question) == expected, question


def test_local_midnights():
    zone = ZoneInfo("America/New_York")
    assert _window("What did I buy on March 10, 2024?", zone) == (_at("20240310", zone), _at("20240311", zone))
    assert _window("ماذا اشتريت يوم ٣ نوفمبر ٢٠٢٤؟", zone) == (_at("20241103", zone), _at("20241104", zone))


def test_day_words_leave_the_topic_searchable():
    for question, month in (("What did I say on March 3, 2024 about 2020?", "march"),
                            ("شنو قلت يوم ٣ مارس ٢٠٢٤ عن ٢٠٢٠؟", "مارس")):
        ask = read_time(question, now=NOW, zone=KUWAIT)
        assert ask and ask.said and {month, "3", "2024"} <= ask.words
        assert "2020" not in ask.words


@pytest.mark.parametrize("unit,arabic,start,end", [
    ("week", "الأسبوع", "2026-12-23", "2026-12-30"),
    ("month", "الشهر", "2026-11-01", "2026-12-01"),
    ("year", "العام", "2025-01-01", "2026-01-01"),
    ("year", "السنة", "2025-01-01", "2026-01-01"),
])
def test_last_period(unit, arabic, start, end):
    expected = _at(start), _at(end)
    assert _window(f"What did I buy last {unit}?") == expected
    endings = ["اللي طاف", "اللي راح", "اللي فات", "الماضي"]
    if arabic == "السنة":
        endings += ["اللي طافت", "اللي راحت", "اللي فاتت", "الماضية"]
    for ending in endings:
        assert _window(f"شنو شريت {arabic} {ending}؟") == expected, ending


def test_calendar_snapshot():
    assert _window("What did we talk about in June?") == (_at("2026-06-01"), _at("2026-07-01"))
    assert _window("What did I tell you about Pixel in August?") == (_at("2026-08-01"), _at("2026-09-01"))
    assert _window("وين كنت ساكن من شهر أغسطس؟") == (_at("2026-08-01"), NOW + 1)
    assert _window("شنو قلت آخر ٣ أيام من أغسطس؟") == (_at("2026-08-29"), _at("2026-09-01"))
    assert _window("What did I buy one day ago?") == (NOW - 2.5 * 86400, NOW + 0.5 * 86400)


def test_wrong_year_is_detected():
    questions = ("What did I buy on March 3, 2024?", "وين كنت يوم ٣ مارس ٢٠٢٤؟")
    test_calendar_range("20240303", "20240303", *questions)
    with pytest.raises(AssertionError):
        test_calendar_range("20260303", "20260303", *questions)
