"""Calendar windows in English, Gulf Arabic and standard Arabic."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from kazma_core.memory.time_words import read_time

KUWAIT = ZoneInfo("Asia/Kuwait")
NOW = datetime(2026, 12, 27, 12, tzinfo=KUWAIT).timestamp()


def _window(question, zone=KUWAIT):
    ask = read_time(question, now=NOW, zone=zone)
    if ask and ask.period:
        return ask.start, ask.end
    return None


def _at(day, zone=KUWAIT):
    return datetime.fromisoformat(day).replace(tzinfo=zone).timestamp()


def _check_day(question, day, zone=KUWAIT):
    tomorrow = datetime.fromisoformat(day) + timedelta(days=1)
    assert _window(question, zone) == (_at(day, zone), tomorrow.replace(tzinfo=zone).timestamp()), question


@pytest.mark.parametrize("day,english,arabic", [
    ("2024-03-03", "What did I buy on March 3, 2024?", "وين كنت يوم ٣ مارس ٢٠٢٤؟"),
    ("2024-03-03", "What did I buy on 3 March 2024?", "ماذا اشتريت في 3 مارس 2024؟"),
    ("2024-03-03", "Where was I on 3rd of March 2024?", "وين رحت ٣ من شهر مارس ٢٠٢٤؟"),
    ("2024-03-03", "Who did I meet on March 3rd 2024?", "من قابلت يوم 3 مارس ٢٠٢٤؟"),
    ("2024-03-03", "What did I buy March 3rd of 2024?", "شنو شريت يوم ٣ مارس، ٢٠٢٤؟"),
    ("2024-03-03", "What did I buy on March 3,2024?", "وين كنت في ٣ مارس عام ٢٠٢٤؟"),
    ("2024-03-03", "What did I say on 3 March 2024 about 5 April?", "شنو قلت يوم ٣ مارس ٢٠٢٤ عن ٥ أبريل؟"),
    ("2024-03-03", "What did I say on 2024-03-03?", "ماذا قلت في ٢٠٢٤-٠٣-٠٣؟"),
    ("2024-03-03", "What did I buy on 3/3/2024?", "شنو شريت يوم ٣/٣/٢٠٢٤؟"),
    ("2026-03-03", "Where was I on March 3rd?", "وين كنت ٣ مارس؟"),
    ("2026-03-03", "What did I buy on the 3rd of March?", "ماذا اشتريت يوم 3 مارس؟"),
    ("2026-03-03", "Where was I on 3 March?", "أين كنت في ٣ آذار؟"),
    ("2026-03-03", "What did I buy on Mar 3?", "شنو شريت يوم ٣/٣؟"),
    ("2025-12-31", "What did I buy on December 31?", "شنو شريت في ٣١ ديسمبر؟"),
    ("2024-02-29", "What did I say on February 29?", "ماذا قلت في ٢٩ فبراير؟"),
    ("2024-04-13", "Who did I meet on 13/4/2024?", "وين كنت في ١٣/٤/٢٠٢٤؟"),
    ("2024-04-13", "Who did I meet on 4/13/2024?", "وين كنت في 13/4/2024؟"),
    ("2024-04-03", "What did I buy on April 3, 2024?", "وين كنت في ٣/٤/٢٠٢٤؟"),
    ("2024-04-03", "What did I buy on 3rd April 2024?", "أين كنت يوم 3/4/2024؟"),
    ("2026-12-27", "Where was I on December 27?", "وين كنت يوم ٢٧ ديسمبر؟"),
])
def test_exact_day(day, english, arabic):
    for question in (english, arabic):
        _check_day(question, day)


def test_local_midnights():
    zone = ZoneInfo("America/New_York")
    _check_day("What did I buy on March 10, 2024?", "2024-03-10", zone)
    _check_day("ماذا اشتريت يوم ٣ نوفمبر ٢٠٢٤؟", "2024-11-03", zone)


def test_day_words_leave_the_topic_searchable():
    for question, month in (("What did I say on March 3, 2024 about 2020?", "march"),
                            ("شنو قلت يوم ٣ مارس ٢٠٢٤ عن ٢٠٢٠؟", "مارس")):
        ask = read_time(question, now=NOW, zone=KUWAIT)
        assert ask and ask.said and {month, "3", "2024"} <= ask.words
        assert "2020" not in ask.words


@pytest.mark.parametrize("start,english,arabic", [
    ("2026-08-01", "What did I buy since August?", "شنو قلت من أغسطس لليوم؟"),
    ("2026-08-01", "Since August, what have I spent?", "شنو صرفت من أغسطس لليوم؟"),
    ("2026-08-01", "What did I buy from August until today?", "شنو شريت من أغسطس؟"),
    ("2026-08-01", "What have I bought since August?", "ماذا اشتريت منذ أغسطس؟"),
    ("2024-08-01", "What did I say since August 2024?", "ماذا قلت منذ شهر أغسطس ٢٠٢٤؟"),
    ("2026-03-03", "What did I buy since March 3rd?", "شنو شريت من ٣ مارس؟"),
    ("2024-03-03", "What did I buy from 3 March 2024 to today?", "شنو شريت من ٣ مارس ٢٠٢٤ لليوم؟"),
    ("2024-03-03", "What did I say since 2024-03-03?", "ماذا قلت منذ ٣/٣/٢٠٢٤؟"),
    ("2024-01-01", "Where have I lived since 2024?", "وين كنت ساكن منذ ٢٠٢٤؟"),
    ("2024-03-03", "What did I buy since 3 March 2024?", "ماذا اشتريت منذ يوم ٣ مارس ٢٠٢٤؟"),
    ("2026-12-26", "What did I buy since yesterday?", "شنو قلت من أمس لليوم؟"),
    ("2026-11-01", "What did I buy from last month until today?", "شنو شريت من الشهر اللي راح لليوم؟"),
    ("2025-01-01", "What did I buy since last year?", "شنو قلت من السنة اللي طافت؟"),
])
def test_open_stretch(start, english, arabic):
    for question in (english, arabic):
        assert _window(question) == (_at(start), NOW + 1), question


@pytest.mark.parametrize("english,arabic", [
    ("List all the places I visited in November", "عطني كل رحلاتي في نوفمبر"),
    ("List all the places I went to in November", "ما الأماكن التي زرت في نوفمبر؟"),
    ("List the things I bought in November", "ما مشترياتي في نوفمبر؟"),
    ("List the people I met in November", "من قابلت في نوفمبر؟"),
    ("List my trips in November", "وين رحت في نوفمبر؟"),
    ("List my purchases in November", "ماذا اشتريت في نوفمبر؟"),
])
def test_november(english, arabic):
    assert _window(english) == _window(arabic) == (_at("2026-11-01"), _at("2026-12-01"))


@pytest.mark.parametrize("unit,arabic,start,end", [
    ("week", "الأسبوع", "2026-12-20", "2026-12-27"),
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


@pytest.mark.parametrize("english,arabic", [
    ("What did I buy on 3/4/2024?", "وين كنت يوم ٣١/٤/٢٠٢٤؟"),
    ("What do I have on 3 March?", "شنو عندي يوم ٣ مارس؟"),
    ("Where do I need to be on 3 March?", "وين لازم أكون يوم ٣ مارس؟"),
    ("What will I buy on March 3?", "شنو راح أشتري ٣ مارس؟"),
    ("What did I do on March 3, 2027?", "ماذا قلت في ٣ مارس ٢٠٢٧؟"),
    ("What did I buy on 31 February 2024?", "شنو شريت يوم ٣١ فبراير ٢٠٢٤؟"),
    ("When did I install Windows 11?", "متى شريت ويندوز ١١؟"),
    ("What did I call project 2024?", "شنو قلت عن مشروع ٢٠٢٤؟"),
    ("What did I write in part 3 of March's plan?", "شنو كتبت في الجزء ٣ من خطة مارس؟"),
    ("What did I buy for $3.03?", "شنو شريت بسعر ٣.٠٣ دنانير؟"),
    ("Who did I call at 555-03-03-2024?", "من قابلت على رقم ٥٥٥-٠٣-٠٣-٢٠٢٤؟"),
    ("Who said I may leave?", "من قال لي يمكن أطلع؟"),
    ("What did I say about March 3, 2024?", "شنو قلت عن يوم ٣ مارس ٢٠٢٤؟"),
    ("What did I say about 3 March?", "ماذا قلت عن ٣ مارس؟"),
    ("What did I buy between March 3 and March 7?", "شنو شريت بين ٣ مارس و٧ مارس؟"),
    ("When did I install version 3.3.2024?", "متى شريت النسخة ٣.٣.٢٠٢٤؟"),
    ("What did I say about March 2024?", "شنو قلت عن شهر مارس ٢٠٢٤؟"),
    ("What did I buy in 2024-02-31?", "ماذا اشتريت في ٢٠٢٤-٠٢-٣١؟"),
    ("What did I buy since 3/4/2024?", "ماذا اشتريت منذ ٣١ فبراير؟"),
    ("What did I pay for 3.03 kg?", "شنو شريت بقيمة ٣.٠٣؟"),
    ("What will my trips in March include?", "شنو رحلاتي الجاية في مارس؟"),
    ("Check my CV? I visited Rome in May.", "ممكن تراجع سيرتي الذاتية؟ شريت Sandals في مايو."),
])
def test_no_window(english, arabic):
    for question in (english, arabic):
        assert _window(question) is None, question


def test_calendar_snapshot():
    assert _window("What did we talk about in June?") == (_at("2026-06-01"), _at("2026-07-01"))
    assert _window("What did I tell you about Pixel in August?") == (_at("2026-08-01"), _at("2026-09-01"))
    assert _window("وين كنت ساكن من شهر أغسطس؟") == (_at("2026-08-01"), NOW + 1)
    assert _window("شنو قلت آخر ٣ أيام من أغسطس؟") == (_at("2026-08-29"), _at("2026-09-01"))
    assert _window("What did I buy one day ago?") == (NOW - 2.5 * 86400, NOW + 0.5 * 86400)


def test_wrong_year_is_detected():
    question = "What did I buy on March 3, 2024?"
    _check_day(question, "2024-03-03")
    with pytest.raises(AssertionError):
        _check_day(question, "2026-03-03")
