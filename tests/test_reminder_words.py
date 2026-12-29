"""Word counts take the same reminder path as digit counts."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from importlib import import_module
from unittest.mock import Mock

import pytest

from kazma_core.safety.commitment import authorize_effect
from kazma_core.safety.commitment.relative_time import resolve_remind, validate_timing_against_memory

NOW = datetime(2026, 12, 28, 10, tzinfo=timezone.utc)
EN = """
twenty-five minutes=25 minutes|two days=2 days|one hour=1 hour|three hours=3 hours|four weeks=4 weeks|five minutes=5 minutes
six days=6 days|seven hours=7 hours|eight weeks=8 weeks|nine minutes=9 minutes|ten days=10 days
eleven minutes=11 minutes|twelve hours=12 hours|fifteen minutes=15 minutes|twenty minutes=20 minutes
thirty minutes=30 minutes|forty minutes=40 minutes|forty-five minutes=45 minutes|fifty minutes=50 minutes
sixty minutes=60 minutes|ninety minutes=90 minutes|a day=1 day|an hour=1 hour|half an hour=30 minutes
a couple of days=2 days|an hour and a half=90 minutes|a week and a half=252 hours
"""
AR = """
يومين=2 أيام|ساعتين=2 ساعات|أسبوعين=2 أسابيع|شهرين=2 أشهر|ثلاث ساعات=3 ساعات|ثلاثة أيام=3 أيام
ثلاث ايام=3 ايام|أَرْبَع سَاعَات=4 ساعات|خمسة أسابيع=5 أسابيع|ست دقائق=6 دقائق|سبعة أشهر=7 أشهر
ثمان ساعات=8 ساعات|تسعة أيام=9 أيام|عشر دقائق=10 دقائق|أحد عشر يوم=11 يوم|اثنتا عشرة ساعة=12 ساعة
خمسة عشر يوم=15 يوم|خمسطعشر دقيقة=15 دقيقة|عشرين دقيقة=20 دقيقة|خمس وأربعين دقيقة=45 دقيقة|واحد و عشرون يوم=21 يوم
إحدى وعشرين دقيقة=21 دقيقة|إحدى وثلاثين ساعة=31 ساعة|أحد وعشرون يوم=21 يوم
تسعين دقيقة=90 دقيقة|نص ساعة=30 دقيقة|نصف ساعة=30 دقيقة|ربع ساعة=15 دقيقة|ساعة ونص=90 دقيقة
يوم ونصف=36 ساعة|أسبوع ونص=252 ساعة|ثلاثين دقيقة=30 دقيقة
"""


def _memory(now):
    return [{"predicate": "copilot_next_reset", "object": (now + timedelta(weeks=4)).isoformat()}]


@pytest.mark.parametrize("template,cases", [("remind me in {} to call Dana", EN), ("ذكرني بعد {} أكلم دانا", AR)])
def test_words_match_digits(template, cases):
    for pair in cases.strip().replace("\n", "|").split("|"):
        words, digits = (template.format(x) for x in pair.split("="))
        for beliefs in ([], _memory(NOW)):
            expected = resolve_remind(digits, request_at=NOW, memory_beliefs=beliefs)
            got = resolve_remind(words, request_at=NOW, memory_beliefs=beliefs)
            assert got.fire_at == expected.fire_at, words
            assert (got.decision, got.anchor, got.candidate_fire_at) == (
                expected.decision, expected.anchor, expected.candidate_fire_at)
            timing = (expected.fire_at or expected.candidate_fire_at).isoformat()
            assert validate_timing_against_memory(timing, beliefs, user_text=words, request_at=NOW) == (
                validate_timing_against_memory(timing, beliefs, user_text=digits, request_at=NOW))


@pytest.mark.parametrize("beliefs", [[], _memory(NOW)])
def test_articles_are_not_deadlines(beliefs):
    for item in ("buy a day pass", "book a day trip", "watch an hour long movie"):
        result = resolve_remind(f"remind me next week to {item}", request_at=NOW, memory_beliefs=beliefs)
        assert result.fire_at == NOW + timedelta(weeks=1)
    assert resolve_remind("remind me to call once a week", request_at=NOW, memory_beliefs=beliefs).decision == "clarify"
    for text, hours in (("an hour and a half", 1.5), ("a day before", 24), ("after an hour", 1)):
        assert resolve_remind(text, request_at=NOW).time_expressions[0].lead == timedelta(hours=hours)


@pytest.mark.parametrize("text,hours", [
    ("remind me tomorrow at 9am to take two days off", 23),
    ("remind me next week to request two days off", 168),
    ("remind me a day after tomorrow", 48),
    ("ذكرني الأسبوع القادم أطلب إجازة ثلاث أيام", 168),
    ("ذكرني الأسبوع المقبل أطلب إجازة ثلاث أيام", 168),
    ("ذكرني بعد غد أطلب إجازة ثلاثة أيام", 48),
    ("ذكرني بعد باچر أطلب إجازة ثلاث أيام", 48),
    ("ذكرني غداً أطلب إجازة لمدة شهرين", 24),
    ("ذكرني الأسبوع القادم أطلب إجازة شهرين", 168),
    ("ذكرني بكرة أحجز قاعة لمدة ساعه", 24),
    ("ذكرني بعد شهرين", 1440),
    ("ذكرني غداً أستقبل ضيوفي لمدة ثلاثة أيام", 24),
    ("ذكرني غداً بعد الاجتماع أستأجر سيارة لمدة ثلاثة أيام", 24),
    ("remind me in two days to book next week", 48),
    ("ذكرني بعد ثلاث أيام أحجز للأسبوع القادم", 72),
])
def test_calendar_and_duration(text, hours):
    for beliefs in ([], _memory(NOW)):
        result = resolve_remind(text, request_at=NOW, memory_beliefs=beliefs, zone=timezone.utc)
        assert result.fire_at == NOW + timedelta(hours=hours)


# Minutes from 10:00, or ? when the request needs a time.
REQUESTS = """
?|remind me an hour before the meeting|remind me half an hour before the match|remind me two days before the exam
?|remind me an hour after the meeting|remind me to ask my boss for two days off|remind me to walk for thirty minutes
?|remind me to buy a one week pass|remind me that the meeting takes two hours
?|remind me to take the pill an hour before breakfast|remind me to take the medicine two hours after eating
?|remind me in one hundred and twenty minutes to stretch|remind me on Friday to ask for two days off
?|remind me at 5pm to walk for thirty minutes|remind me on Thursday to take the pill an hour before breakfast
?|remind me tonight to sleep eight hours|ذكرني بعد الدوام بعشر دقايق|ذكرني أطلب إجازة ثلاث أيام|ذكرني أمشي عشر دقايق
?|ذكرني إن الاجتماع مدته ثلاث ساعات|ذكرني بعد الدوام أطلب إجازة ثلاث أيام|ذكرني بعد الصلاة أمشي عشر دقايق
?|ذكرني الأحد الساعة 9 الصبح أطلب إجازة أربعة أيام|ذكرني الساعة 5 العصر أمشي عشر دقايق|ذكرني بعد كم يوم أكلم البنك
?|ذكرني بعد الاجتماع بنص ساعة|ذكرني يوم الجمعة أطلب إجازة ثلاث أيام|ذكرني الليلة أنام ثمان ساعات
?|remind me to ask for 2 days off|ذكرني أطلب إجازة 3 أيام
?|the exam is in two weeks, remind me to study|remind me that the exam is in two weeks
?|الاجتماع بعد ساعة، ذكرني أجهز|ذكرني إن الامتحان بعد ثلاث أيام
1440|remind me tomorrow to take the pill an hour before breakfast
1440|remind me tomorrow to take the pill half an hour before breakfast
1440|remind me tomorrow to take the medicine two hours after eating
1440|remind me tomorrow to be at the airport three hours before the flight|remind me tomorrow to cancel within two days
1440|remind me tomorrow to book the hotel a week ahead|remind me tomorrow that the meeting was moved two days later
1440|remind me tomorrow that the exam is in two weeks|the exam is in two weeks, remind me tomorrow to study
1440|remind me tomorrow to take the pill 1 hour before breakfast|ذكرني بكرة بعد الدوام أطلب إجازة ثلاث أيام
1440|ذكرني باچر بعد الصلاة أمشي عشر دقايق|ذكرني بكرة إن الامتحان بعد ثلاث أيام
1440|ذكرني بكرة قبل النوم أشحن الجوال ثلاث ساعات|ذكرني غداً قبل النوم أن أقرأ عشر دقائق
1440|ذكرني بكرة أكون بالمطار قبل الرحلة بثلاث ساعات|ذكرني بكرة بعد الدوام أطلب إجازة يومين
1440|ذكرني بكرة إن الامتحان بعد أسبوعين|ذكرني بكرة آخذ الدوا قبل الأكل بنص ساعة
1440|ذكريني باچر بعد الدوام أطلب إجازة ثلاث أيام|ذكرني بكرة بعد الصلاة أمشي عشر دقايق
1440|ذكرني بكرة قبل النوم أقرأ عشر دقايق
1320|remind me tomorrow at 8am to take the medicine half an hour after eating
1380|remind me tomorrow at 9am that the visa expires in two weeks
10080|remind me next week to arrive two hours before the flight|ذكرني الأسبوع الجاي أجدد الإقامة قبل ما تخلص بعشر أيام
150|remind me in two hours and thirty minutes to call the bank|remind me in two and a half hours to pick up the kids
150|remind me in two hours and thirty minutes|remind me in 2 hours and 30 minutes
75|remind me in an hour and fifteen minutes to call the bank|ذكرني بعد ساعة وربع أجيب العيال
10|the meeting is in an hour, remind me in ten minutes|الاجتماع بعد ساعة، ذكرني بعد عشر دقايق
1680|remind me an hour before the meeting tomorrow at 3pm|ذكرني قبل الاجتماع بساعة بكرة الساعة 3 العصر
20|ذكرني بعد ثلث ساعة أطلع
70|ذكرني بعد ساعة وعشر دقايق أجيب العيال
45|ذكرني بعد ساعة إلا ربع
2880|ذكرني عقب باچر أكلم دانا
129600|ذكرني بعد ثلاث شهور أغير الزيت
21600|ذكرني بعد خمسة عشر يوما أن أدفع الفاتورة
"""


@pytest.mark.parametrize("minutes,text", [(delay, text) for row in REQUESTS.strip().splitlines()
                                          for delay, *texts in [row.split("|")] for text in texts])
def test_reminder_time(minutes, text):
    for beliefs in ([], _memory(NOW)):
        result = resolve_remind(text, request_at=NOW, memory_beliefs=beliefs, zone=timezone.utc)
        if minutes == "?":
            assert result.decision == "clarify" and result.fire_at is None, result.fire_at
        else:
            assert result.fire_at == NOW + timedelta(minutes=int(minutes)), result.reason


@pytest.mark.parametrize("prefix", ["ب", "بـ"])
@pytest.mark.parametrize("words,digits", [("ثلاث ساعات", "3 ساعات"), ("خمس وأربعين دقيقة", "45 دقيقة")])
def test_before_event_with_attached_count(prefix, words, digits):
    request = "ذكرني قبل إعادة تعيين copilot الشهرية " + prefix
    expected = resolve_remind(request + digits, request_at=NOW, memory_beliefs=_memory(NOW))
    actual = resolve_remind(request + words, request_at=NOW, memory_beliefs=_memory(NOW))
    assert expected.decision == actual.decision == "allow"
    assert actual.fire_at == expected.fire_at


def test_fractional_minutes():
    for text in ("in a minute and a half", "بعد دقيقة ونص"):
        assert resolve_remind(text, request_at=NOW).fire_at == NOW + timedelta(seconds=90)


def test_non_times():
    for text in (
        "one of the days", "the second day", "two-day trip in May", "three cats", "a couple of people",
        "after five calls", "six", "in ten places", "forty-five pages", "one daytime trip",
        "مرة ثانية", "ثلاث بنات", "عشرة كتب", "بعد خمس مكالمات", "اثنين", "عشرين شخص", "نص ريال",
        "ربع دينار", "أحد عشر بيت", "ثلاث ساعاتية",
    ):
        assert not resolve_remind(text, request_at=NOW).time_expressions, text
    for text, hours in (("for two people in 3 days", 72), ("after three hours", 3), ("يوم الاثنين", 24)):
        assert resolve_remind(text, request_at=NOW).fire_at == NOW + timedelta(hours=hours)


@pytest.mark.asyncio
@pytest.mark.parametrize("text,prompt,days", [
    ("remind me in two days to call Dana", "call Dana", 2), ("ذكرني بعد يومين أكلم دانا", "أكلم دانا", 2),
    ("remind me tomorrow to take the pill an hour before breakfast", "take the pill", 1),
    ("ذكريني باچر بعد الدوام أطلب إجازة ثلاث أيام", "أطلب إجازة", 1)])
async def test_stored_reminder(text, prompt, days, monkeypatch, tmp_path):
    from kazma_core.cron import scheduler
    from kazma_skills.native.task_scheduler_cron.tools import schedule_task

    monkeypatch.setenv("KAZMA_MEMORY_OPS_DB", str(tmp_path / "ops.db"))
    now = datetime.now(timezone.utc).replace(microsecond=0)
    due = now + timedelta(days=days)
    model = Mock(return_value={"timing": "1d" if days == 1 else due.isoformat(), "prompt": prompt})
    args = model(text)
    decision = await asyncio.to_thread(authorize_effect, "schedule_task", args, user_text=text,
                                       request_at=now, memory_beliefs=_memory(now), thread_id="t", turn_id="1")
    assert decision.decision == "allow", decision.reason
    store = scheduler.SQLiteCronStore(":memory:")
    await store.init()
    try:
        cron = scheduler.CronScheduler(store)
        monkeypatch.setattr(scheduler, "get_cron_scheduler", lambda: cron)
        monkeypatch.setattr(import_module("kazma_core.tools.send_message"), "resolve_delivery_target",
                            lambda: "telegram:123")
        await schedule_task(**(decision.rewritten_args or args))
        job, = await store.list_active()
        assert job.prompt == prompt and datetime.fromisoformat(job.next_run) == due
    finally:
        await store.close()
