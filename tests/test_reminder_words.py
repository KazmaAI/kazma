"""Word counts take the same reminder path as digit counts."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from importlib import import_module

import pytest

from kazma_core.safety.commitment import authorize_effect
from kazma_core.safety.commitment.relative_time import resolve_remind, validate_timing_against_memory

NOW = datetime(2026, 12, 28, 10, tzinfo=timezone.utc)
EN = """
twenty-five minutes=25 minutes|two days=2 days|two months=2 months|one hour=1 hour|three hours=3 hours|four weeks=4 weeks|five minutes=5 minutes|six days=6 days
seven hours=7 hours|eight weeks=8 weeks|nine minutes=9 minutes|ten days=10 days|eleven minutes=11 minutes|twelve hours=12 hours
fifteen minutes=15 minutes|twenty minutes=20 minutes|thirty minutes=30 minutes|forty minutes=40 minutes|forty-five minutes=45 minutes
fifty minutes=50 minutes|sixty minutes=60 minutes|ninety minutes=90 minutes|a day=1 day|an hour=1 hour|half an hour=30 minutes|a couple of days=2 days
an hour and a half=90 minutes|a week and a half=252 hours
"""
AR = """
يومين=2 أيام|ساعتين=2 ساعات|أسبوعين=2 أسابيع|شهرين=2 أشهر|ثلاث ساعات=3 ساعات|ثلاثة أيام=3 أيام|ثلاث ايام=3 ايام|أَرْبَع سَاعَات=4 ساعات
خمسة أسابيع=5 أسابيع|ست دقائق=6 دقائق|سبعة أشهر=7 أشهر|ثمان ساعات=8 ساعات|تسعة أيام=9 أيام|عشر دقائق=10 دقائق|أحد عشر يوم=11 يوم
اثنتا عشرة ساعة=12 ساعة|خمسة عشر يوم=15 يوم|خمسطعشر دقيقة=15 دقيقة|عشرين دقيقة=20 دقيقة|خمس وأربعين دقيقة=45 دقيقة|واحد و عشرون يوم=21 يوم
إحدى وعشرين دقيقة=21 دقيقة|إحدى وثلاثين ساعة=31 ساعة|أحد وعشرون يوم=21 يوم|تسعين دقيقة=90 دقيقة|نص ساعة=30 دقيقة|نصف ساعة=30 دقيقة|ربع ساعة=15 دقيقة
ساعة ونص=90 دقيقة|يوم ونصف=36 ساعة|أسبوع ونص=252 ساعة|ثلاثين دقيقة=30 دقيقة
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


# Minutes from 10:00, or ? when the request needs a time.
REQUESTS = """
?|remind me that my flight is tomorrow at 7pm|ذكرني إن رحلتي باچر الساعة 7 المسا|remind me my flight is in three days
2880|remind me in two days that the flight leaves at 7pm|ذكرني بعد يومين إن رحلتي الساعة 7 المسا
?|remind me to call once a week|My flight is tomorrow at 7pm, please remind me to check in|رحلتي باچر الساعة 7 المسا، ذكرني أسوي تشيك إن
10080|remind me next week to buy a day pass|remind me next week to book a day trip|remind me next week to watch an hour long movie
1.5|in a minute and a half|بعد دقيقة ونص  15|remind me in a quarter of an hour  45|remind me in three quarters of an hour  144000|remind me in a hundred days|ذكرني بعد مية يوم
?|remind me an hour before the meeting|remind me half an hour before the match|remind me two days before the exam|remind me an hour after the meeting|remind me to ask my boss for two days off|remind me to walk for thirty minutes|remind me to buy a one week pass|remind me that the meeting takes two hours|remind me to take the pill an hour before breakfast|remind me to take the medicine two hours after eating|remind me in one hundred and twenty minutes to stretch|remind me on Friday to ask for two days off|remind me at 5pm to walk for thirty minutes|remind me on Thursday to take the pill an hour before breakfast|remind me tonight to sleep eight hours|ذكرني بعد الدوام بعشر دقايق|remind me tomorrow at eight to call mom|remind me in two days at five to pick up the suit|remind me in two days in the evening to call dad|remind me tomorrow evening to call dad|remind me tomorrow at 5 to pick up the cake|remind me in two days at quarter past five
?|ذكرني أطلب إجازة ثلاث أيام|ذكرني أمشي عشر دقايق|ذكرني إن الاجتماع مدته ثلاث ساعات|ذكرني بعد الدوام أطلب إجازة ثلاث أيام|ذكرني بعد الصلاة أمشي عشر دقايق|ذكرني الأحد الساعة 9 الصبح أطلب إجازة أربعة أيام|ذكرني الساعة 5 العصر أمشي عشر دقايق|ذكرني بعد كم يوم أكلم البنك|ذكرني بعد الاجتماع بنص ساعة|ذكرني يوم الجمعة أطلب إجازة ثلاث أيام|ذكرني الليلة أنام ثمان ساعات|remind me to ask for 2 days off|ذكرني بعد ثلاثة أيام العصر آخذ البدلة|ذكرني باچر المسا أكلم أبوي|ذكرني بكرة ثمان الصبح آخذ أمي|ذكرني بكرة الساعة 5 آخذ الكيكة
?|ذكرني أطلب إجازة 3 أيام|the exam is in two weeks, remind me to study|remind me that the exam is in two weeks|الاجتماع بعد ساعة، ذكرني أجهز|ذكرني إن الامتحان بعد ثلاث أيام|ذكرني ان امتحاني بعد يومين|ذكرني ان اختي توصل بعد ساعتين|My flight is in three days, please remind me to check in online
?|I have a meeting in two hours, can you remind me to bring the file?|the rent is due in three days so remind me to pay|in three hours we fly to Cairo, remind me to pack|In three days I'm meeting Omar, remind me to bring the file|I have a call now and in three hours a dentist appointment so remind me to leave early|remind me that we need to be at the airport in three hours|remind me we have to leave in three hours|remind me I'm seeing the doctor in three days|remind me we're leaving in three hours
?|رحلتي بعد ثلاث أيام. ذكرني أسوي تشيك إن|عندي اجتماع بعد ثلاث ساعات، ممكن تذكرني أجيب الملف؟|الضيوف يوصلون بعد أربع ساعات فذكرني أطلع الكيكة|بعد ثلاث ساعات المباراة، ذكرني أشتري عصير|بعد ثلاث ساعات بنطلع للمطار، ذكرني آخذ الجوازات|عندي شغل وبعد ثلاث ساعات موعد الدكتور فذكرني أطلع|ذكرني ان أخت زوجتي جاية بعد ثلاث ساعات|ذكرني ان أمها جاية بعد ثلاث ساعات|ذكرني ان اخر موعد للتسجيل بعد ثلاث أيام|ذكرني أن أمينة جاية بعد ثلاث ساعات|ذكرني أجهز القهوة، الضيوف بعد ثلاث ساعات|ذكريني أشتري هدية، عيد ميلاد سارة بعد عشر أيام|ذكّرني بأن الاجتماع بعد ثلاثة أيام|ذكّرني أن الاجتماع بعد ثلاثة أيام|ذكرني إني بسافر بعد ثلاث أيام|remind me to pack, flight in three hours|remind me to cancel my free trial, it renews in three days|remind me to clean the house before my mom gets home in two hours|remind me to call dad because he travels in two days|remind me to finish the report, the boss wants it in two hours|remind me to call the clinic, they close in two hours|ذكرني أروح المطار أخوي بيوصل بعد ثلاث ساعات|ذكرني ألغي الاشتراك قبل لا يتجدد بعد ثلاث أيام|ذكرني أسقي الزرع قبل لا نسافر بعد يومين|ذكرني أشحن اللابتوب لأني طالع بعد ساعتين|ذكرني أشتري هدية لسارة عيد ميلادها بعد عشر أيام|ذكرني أسلم المشروع، آخر موعد بعد ثلاث أيام|ذكرني أجهز بنطلع بعد ساعتين
?|remind me to return the shoes within two weeks|ذكرني أجدد الجواز خلال ثلاث شهور|remind me in less than an hour to call the bank|My exam is tomorrow, remind me on Friday at 9am to call the school|عندي اختبار باجر، ذكريني يوم الجمعة الساعة 9 الصبح أكلم المدرسة|Tomorrow is my day off, remind me at 10 to go to the bank|remind me to tell Ali the meeting is tomorrow in 2 hours|remind me to tell Dana I can't come tomorrow in 45 minutes please|ذكريني أسأل عمر إذا بيجي باجر بعد ساعتين
?|remind me about the dentist, it's in two hours|in two weeks it's mom's birthday, remind me to order a cake|remind me tomorrow an hour before the meeting|ذكرني بكرة قبل الاجتماع بساعة|ذكرني ان احمد مسافر بعد ثلاث أيام|ذكرني أن أبونا راجع بعد ثلاث ساعات|remind me that I must be in Dubai in three days|remind me to pack, we have to leave in three hours|remind me to dress, we should be there in two hours|remind me to buy milk but the shop closes in two hours|don't remind me in two hours|لا تذكرني بعد ثلاث ساعات|ذكرني ان الموعد بعد ثلاث ساعات|remind me in two days at five pm|remind me in two days at noon|ذكرني بعد ثلاث أيام الساعة خمس العصر
1440|One more thing: tomorrow after work remind me to buy a cake for the party in two days|remind me tomorrow to take the pill an hour before breakfast|remind me tomorrow to take the pill half an hour before breakfast|remind me tomorrow to take the medicine two hours after eating|remind me tomorrow to be at the airport three hours before the flight|remind me tomorrow to cancel within two days|remind me tomorrow to book the hotel a week ahead|remind me tomorrow that the meeting was moved two days later|remind me tomorrow that the exam is in two weeks|the exam is in two weeks, remind me tomorrow to study|remind me tomorrow to take the pill 1 hour before breakfast|ذكرني بكرة بعد الدوام أطلب إجازة ثلاث أيام|ذكرني باچر بعد الصلاة أمشي عشر دقايق|ذكرني بكرة إن الامتحان بعد ثلاث أيام|ذكرني بكرة قبل النوم أشحن الجوال ثلاث ساعات|ذكرني غداً قبل النوم أن أقرأ عشر دقائق|ذكرني بكرة أكون بالمطار قبل الرحلة بثلاث ساعات|ذكرني بكرة بعد الدوام أطلب إجازة يومين|ذكرني بكرة إن الامتحان بعد أسبوعين|ذكرني بكرة آخذ الدوا قبل الأكل بنص ساعة|ذكريني باچر بعد الدوام أطلب إجازة ثلاث أيام|ذكرني بكرة بعد الصلاة أمشي عشر دقايق|ذكرني بكرة قبل النوم أقرأ عشر دقايق|remind me tomorrow morning to pay the rent|remind me tomorrow to take my morning pills|remind me tomorrow to buy tickets for the evening show|ذكرني بكرة الصبح أدفع الإيجار|ذكرني بكرة أصلي العصر بالمسجد|ذكرني بكرة آخذ دوا الصبح
1440|ذكرني غداً أطلب إجازة لمدة شهرين|ذكرني بكرة أحجز قاعة لمدة ساعه|ذكرني غداً أستقبل ضيوفي لمدة ثلاثة أيام|ذكرني غداً بعد الاجتماع أستأجر سيارة لمدة ثلاثة أيام  1320|remind me tomorrow at 8am to take the medicine half an hour after eating
1380|Set a reminder for tomorrow at 9am to confirm the appointment in two days|Good idea. Tomorrow at 9 am remind me to confirm my appointment in two days|Set an alarm for tomorrow at 9am to call Dana in two days|Early tomorrow at 9am remind me to call Dana about the trip in two days|حطي لي تذكير حق باجر الساعة 9 الصبح أأكد الموعد بعد يومين|شي ثاني: باجر الساعة 9 الصبح ممكن تذكريني أأكد الموعد بعد يومين|remind me tomorrow at 9am that the visa expires in two weeks|remind me tomorrow at 9am to take two days off|remind me tomorrow 9am to pay the rent|9am tomorrow remind me to call the bank|ذكرني بكرة 9 الصبح أكلم البنك|remind me tomorrow at 9 to buy snacks for tomorrow night|for tomorrow night's dinner remind me tomorrow at 9 to buy meat|for tomorrow night's dinner remind me at 9 tomorrow to buy meat|I'm cooking tomorrow evening, remind me at 9 tomorrow morning to buy meat|party tomorrow night so wake me up at 9 tomorrow|عندنا ضيوف باچر بالليل ذكريني الساعة 9 باچر أشتري لحم|ذكرني غداً الساعة 9 أن أؤكد حجز غداً مساءً|عندنا ضيوف باچر بالليل ذكرني باچر الساعة 9 أشتري لحم  1020|remind me tomorrow morning at 3 to leave for the airport|remind me at 3 tomorrow morning to leave|ذكرني باچر الفجر الساعة 3 أطلع المطار  1200|I'm off tomorrow, remind me at 6 tomorrow morning to go fishing|wake me up early tomorrow at 6|remind me in the morning tomorrow at 6 to run|ذكريني باچر من بدري الساعة 6 أطلع|الصبح باچر الساعة 6 ذكريني أصحي العيال|ذكرني غداً في الصباح الساعة 6 أن آخذ الدواء|remind me tomorrow early in the morning at 6 to run|remind me tomorrow morning on my day off at 6 to run|ذكرني باچر الصبح يوم الجمعة الساعة 6 أمشي|remind me tomorrow morning at 6 to go to the gym|remind me at 6 tomorrow morning to take the bus|remind me tomorrow at 6 o'clock in the morning to feed the cat|ذكرني باچر الصبح الساعة 6 أروح النادي|ذكرني غداً الساعة 6 ص أن آخذ الدواء|ذكرني غداً الساعة 6 في الصباح أن أستيقظ  1140|wake me up at 5 tomorrow morning|remind me tomorrow early morning at 5 to pray|ذكرني باچر الساعة 5 الفجر أصحى|ذكريني باچر الفجر الساعة 5 أصلي|ذكرني غداً الساعة 5 فجراً أن أستيقظ  1920|remind me tomorrow at 6 p.m to feed the cat  1170|remind me 30 minutes before my flight tomorrow morning at 6  2040|remind me tomorrow night at 8 to call my sister|ذكرني باچر المسا الساعة 8 أكلم أمي|ذكرني غداً في المساء الساعة 8 أن أتصل بأحمد|remind me tomorrow night to take my pill at 8|tomorrow evening after I get back from work remind me at 8 to call mom|ممكن باچر المسا تذكريني الساعة 8 أكلم أمي  ?|I'm cooking tomorrow evening, remind me at 10 to take the meat out|عندنا ضيوف باچر بالليل ذكرني الساعة 10 أشتري لحم|هلا والله الضيوف بعد ساعتين ذكريني أطبخ|remind me tomorrow morning to pick up the kids at 3|ذكرني باچر الصبح آخذ العيال الساعة 1  1740|remind me tomorrow afternoon at 3 to call the school  120|in 2 hours remind me to buy milk for tomorrow|remind me to iron my shirt for tomorrow in 2 hours|بعد ساعتين ذكريني أجهز الشنطة حق باجر|ذكريني أشتري حليب حق باجر بعد ساعتين|one more thing: in 2 hours remind me to call Dana|I need milk for tomorrow, remind me to buy it in 2 hours|باجر نسافر ذكريني أجهز الشنطة بعد ساعتين
10080|remind me next week to arrive two hours before the flight|ذكرني الأسبوع الجاي أجدد الإقامة قبل ما تخلص بعشر أيام|أسبوع|remind me next week to request two days off|ذكرني الأسبوع القادم أطلب إجازة ثلاث أيام|ذكرني الأسبوع المقبل أطلب إجازة ثلاث أيام|ذكرني الأسبوع القادم أطلب إجازة شهرين  150|remind me in two hours and thirty minutes to call the bank
150|remind me in two and a half hours to pick up the kids|remind me in two hours and thirty minutes|remind me in 2 hours and 30 minutes  75|remind me in an hour and fifteen minutes to call the bank|ذكرني بعد ساعة وربع أجيب العيال|remind me in an hour and a quarter  10|the meeting is in an hour, remind me in ten minutes|الاجتماع بعد ساعة، ذكرني بعد عشر دقايق|snooze 10 minutes|timer 10 minutes|set a timer for 10 minutes
1680|remind me an hour before the meeting tomorrow at 3pm|ذكرني قبل الاجتماع بساعة بكرة الساعة 3 العصر  20|ذكرني بعد ثلث ساعة أطلع  70|ذكرني بعد ساعة وعشر دقايق أجيب العيال  45|ذكرني بعد ساعة إلا ربع  2880|ذكرني عقب باچر أكلم دانا|remind me a day after tomorrow  2880|ذكرني بعد غد أطلب إجازة ثلاثة أيام|ذكرني بعد باچر أطلب إجازة ثلاث أيام|remind me in two days to book next week
129600|ذكرني بعد ثلاث شهور أغير الزيت  21600|ذكرني بعد خمسة عشر يوما أن أدفع الفاتورة  105|remind me in an hour and three quarters
105|ذكرني بعد ساعتين إلا ربع  60|remind me in one hour and two hours to drink water|ذكرني بعد ساعة وساعتين أشرب ماي
3360|remind me in two days at 6 in the evening  4800|ذكرني بعد ثلاث أيام الساعة 6 المسا|ذكرني بعد ثلاث أيام الساعة 6 المغرب
1980|ذكرني باچر الساعة 7 المسا  120|remind me in about 2 hours|remind me in less than 2 hours  30|yes, 30 minutes|خلها 30 دقيقة  3300|بعد يومين الساعة 5 العصر ذكريني أكلم البنك  1380|Tomorrow is Ali's birthday, remind me at 9am to call him|عندي عرس باجر بالليل ذكريني الساعة 9 الصبح أمر الصالون
30|remind me to leave, 30 minutes  180|ذكرني بعد حوالي 3 ساعات|ذكرني في غضون 3 ساعات أكلم دانا|ذكرني بأقل من 3 ساعات أكلم دانا  20160|أسبوعين
5760|٤ أيام  12960|ذكرني بعد أسبوع ويومين  80|ذكرني بعد ساعة وثلث  40|ذكرني بعد ساعة إلا ثلث  50|ذكرني بعد ساعة إلا عشر دقايق  86400|ذكرني بعد شهرين
4320|ذكرني بعد ثلاث أيام أحجز للأسبوع القادم|remind me not in two days but in three days|ذكرني إن شاء الله بعد 3 أيام أدفع|ذكرني ان ادفع الإيجار بعد 3 أيام  120|not now, remind me in 2 hours|remind me to leave in 2 hours|remind me to call that guy in two hours|مو الحين، ذكرني بعد ساعتين|I have a headache, in 2 hours remind me to rest|The baby is asleep so in 2 hours remind me to feed him|My meeting is tomorrow but in 2 hours remind me to print it|ok but in 2 hours remind me|مو الحين بعد ساعتين ذكرني|زين بعد ساعتين ذكريني|بس بعد ساعتين ذكريني أدفع|تمام، ساعتين|remind me that I've got to call mum in 2 hours|ذكرني أن آخذ الدواء بعد ساعتين|ذكرني أن أعطي أمي الدواء بعد ساعتين|ذكرني أن نروح السوق بعد ساعتين|الاجتماع باچر وبعد ساعتين ذكرني أجهز|عندي شغل وبعد ساعتين ذكرني أطلع|in two hours or so could you please remind me to call dad|in two hours if I'm still up, remind me to sleep|remind me to be ready in two hours|بعد ساعتين لو سمحتي ممكن تذكريني أكلم أبوي|بعد ساعتين من الحين أبيك تذكرني أكلم أبوي|بعد ساعتين إذا كنت صاحي ذكرني أنام|يا كاظمه بعد ساعتين ذكريني أكلم أبوي|مساء الخير بعد ساعتين ذكريني أكلم أبوي|هلا والله بعد ساعتين ذكريني أكلم أبوي|الله يعطيج العافية بعد ساعتين ذكريني أكلم أبوي|بعد ساعتين من فضلج ذكريني أكلم أبوي|بعد ساعتين أبي منج تذكريني أكلم أبوي|تكفين بعد ساعتين ذكريني أكلم أبوي|السلام عليكم بعد ساعتين ذكرني أكلم أبوي|ذكرني بأن أتصل بأمي بعد ساعتين|ذكرني إني لازم أكلم أبوي بعد ساعتين|in two hours be sure to remind me to call dad|Hi Kazma in two hours remind me to call dad|remind me to buy milk, eggs and bread in two hours|ذكرني أشتري الحليب، والخبز بعد ساعتين|remind me to check if Ali is awake in 2 hours|remind me to make sure that the oven is off in 2 hours|remind me to call mom, dad and my sister in two hours|remind me in two hours because I travel tonight|ذكرني أتأكد إن الباب مقفول بعد ساعتين|ذكرني أشتري بيض، تمر وخبز بعد ساعتين|ذكرني بعد ساعتين لأني بسافر الليلة  1440|remind me to pay that bill tomorrow|remind me that I have to pay the rent tomorrow|عندي شغل اليوم، باچر ذكرني أروح البنك  1380|ذكرني بكرة إن شاء الله الساعة 9 الصبح أكلم البنك
"""


@pytest.mark.parametrize("minutes,text", [(delay, text) for row in REQUESTS.strip().replace("  ", "\n").splitlines()
                                          for delay, *texts in [row.split("|")] for text in texts])
def test_reminder_time(minutes, text):
    for beliefs in ([], _memory(NOW)):
        result = resolve_remind(text, request_at=NOW, memory_beliefs=beliefs, zone=timezone.utc)
        if minutes == "?":
            assert result.decision == "clarify" and result.fire_at is None, result.fire_at
        else:
            assert result.fire_at == NOW + timedelta(minutes=float(minutes)), result.reason


@pytest.mark.parametrize("prefix", ["ب", "بـ"])
@pytest.mark.parametrize("words,digits", [("ثلاث ساعات", "3 ساعات"), ("خمس وأربعين دقيقة", "45 دقيقة")])
def test_before_event_with_attached_count(prefix, words, digits):
    request = "ذكرني قبل إعادة تعيين copilot الشهرية " + prefix
    expected = resolve_remind(request + digits, request_at=NOW, memory_beliefs=_memory(NOW))
    actual = resolve_remind(request + words, request_at=NOW, memory_beliefs=_memory(NOW))
    assert expected.decision == actual.decision == "allow"
    assert actual.fire_at == expected.fire_at


def test_non_times():
    for text in (
        "one of the days", "the second day", "two-day trip in May", "three cats", "a couple of people", "after five calls", "six",
        "in ten places", "forty-five pages", "one daytime trip",
        "مرة ثانية", "ثلاث بنات", "عشرة كتب", "بعد خمس مكالمات", "اثنين", "عشرين شخص", "نص ريال", "ربع دينار", "أحد عشر بيت", "ثلاث ساعاتية", "يوم الاثنين",
    ):
        assert not resolve_remind(text, request_at=NOW).time_expressions, text
    for text, hours in (("for two people in 3 days", 72), ("after three hours", 3), ("after an hour", 1), ("an hour and a half", 1.5), ("ذكرني يوم واحد", 24)):
        assert resolve_remind(text, request_at=NOW).fire_at == NOW + timedelta(hours=hours)
    assert resolve_remind("a day before", request_at=NOW).time_expressions[0].lead == timedelta(days=1)


@pytest.mark.asyncio
@pytest.mark.parametrize("text,prompt,days", [
    ("remind me in two days to call Dana", "call Dana", 2), ("ذكرني بعد يومين أكلم دانا", "أكلم دانا", 2),
    ("remind me tomorrow to take the pill an hour before breakfast", "take the pill", 1),
    ("ذكريني باچر بعد الدوام أطلب إجازة ثلاث أيام", "أطلب إجازة", 1),
    ("My flight is in three days, please remind me to check in online", "check", None), ("رحلتي بعد ثلاث أيام. ذكرني أسوي تشيك إن", "تذكير", None)])
async def test_stored_reminder(text, prompt, days, monkeypatch, tmp_path):
    from kazma_core.cron import scheduler
    from kazma_skills.native.task_scheduler_cron.tools import schedule_task

    monkeypatch.setenv("KAZMA_MEMORY_OPS_DB", str(tmp_path / "ops.db"))
    now = datetime.now(timezone.utc).replace(microsecond=0)
    due = now + timedelta(days=days or 2)
    args = {"timing": "1d" if days == 1 else due.isoformat(), "prompt": prompt}
    decision = await asyncio.to_thread(authorize_effect, "schedule_task", args, user_text=text,
                                       request_at=now, memory_beliefs=_memory(now), thread_id="t", turn_id="1")
    if days is None:  # An unrelated date prevents validating the model's exact time. Ask instead of substituting the flight.
        assert decision.decision in ("deny", "clarify") and not decision.rewritten_args
        return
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
