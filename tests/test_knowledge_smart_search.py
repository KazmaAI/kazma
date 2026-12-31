"""Offline library selection. The retrieval benchmark opts every library in."""

from __future__ import annotations

import pytest

from kazma_core.memory.federated_search import resolve_kb_library_ids
from kazma_core.stores import knowledge_index

# Technical? English, Arabic (Gulf, Standard and mixed).
QUESTIONS = [
    (True, "how install?", "شلون أثبت البرنامج؟"),
    (True, "How do I configure the REST API endpoint?", "كيف أضبط الـAPI؟"),
    (True, "API?", "API؟"),
    (True, "What causes error 404?", "ليش يطلع لي خطأ ٤٠٤؟"),
    (True, "my build keeps failing", "يفشل البناء عند التجميع"),
    (True, "docker won't start", "دوكر ما يشتغل"),
    (True, "what does this parameter do?", "ما وظيفة هذا البارامتر؟"),
    (True, "How do I use an API?", "شلون اضبط API؟"),
    (True, "Can I debug this?", "كيف أصحح الأخطاء في الكود؟"),
    (True, "What's a webhook?", "وش يعني ويب هوك؟"),
    (True, "Where are the SDK docs?", "وين توثيق الـSDK؟"),
    (True, "How to enable OAuth?", "كيف أفعل المصادقة؟"),
    (True, "JWT expired", "انتهت صلاحية الرمز المميز"),
    (True, "HTTP 502", "ماذا يعني رمز الحالة ٥٠٢؟"),
    (True, "Why is the payload empty?", "ليش ما يوصل الطلب للسيرفر؟"),
    (True, "Do we support GraphQL?", "وبالـGraphQL شلون؟"),
    (True, "What's the rate limit?", "ما حد الطلبات في الدقيقة؟"),
    (True, "Explain database schemas", "كيف أنشئ قاعدة بيانات؟"),
    (True, "How can I restore a backup?", "شلون أسترجع النسخة الاحتياطية؟"),
    (True, "Why is my app crashing?", "التطبيق يعلق كل شوي"),
    (True, "Can I reinstall the program?", "شلون أنزّل البرنامج؟"),
    (True, "How do I connect to Wi-Fi?", "ما أقدر أتصل بالواي فاي"),
    (True, "Is DNS down?", "الـDNS خربان"),
    (True, "Set up the router", "أبي أضبط الراوتر"),
    (True, "How to run a script?", "شلون أشغّل السكربت؟"),
    (True, "Can I install Python?", "كيف أثبّت بايثون؟"),
    (True, "Show me a SQL query", "اشرح لي استعلام SQL"),
    (True, "Git?", "والـGit؟"),
    (True, "Which config file?", "وين ملف الإعدادات؟"),
    (True, "Where can I get the driver?", "شلون أركب تعريف الطابعة؟"),
    (True, "The server is down", "ليش الخادم متوقف؟"),
    (True, "How to authenticate requests?", "شلون أوثق الطلبات البرمجية؟"),
    (True, "Why does login fail?", "فشل تسجيل الدخول"),
    (True, "How can I reset my password?", "نسيت كلمة المرور"),
    (True, "What does this command do?", "ماذا يفعل هذا الأمر البرمجي؟"),
    (True, "How can I upgrade the package?", "طريقة تحديث الحزمة"),
    (True, "Show me the documentation", "أبي دليل الاستخدام"),
    (True, "Syntax error on line 6", "خطأ في السطر ٦"),
    (True, "How do I parse JSON?", "كيف أقرأ ملف JSON؟"),
    (True, "My laptop won't boot", "جهازي ما يشتغل"),
    (False, "I need some rest tonight", "أحتاج أرتاح الليلة"),
    (False, "how do I cook rice?", "شلون أطبخ العيش؟"),
    (False, "how do I get to the airport?", "وين أركب الباص؟"),
    (False, "there was an error in my bill", "في خطأ بالفاتورة"),
    (False, "install the shelf in the kitchen", "ركب الرف في المطبخ"),
    (False, "the schema of the family tree", "مخطط شجرة العائلة"),
    (False, "Confirm the appointment", "ثبت الموعد"),
    (False, "What time is the TV program?", "متى يعرض البرنامج على التلفزيون؟"),
    (False, "How do I install the curtains?", "كيف أثبت الستائر؟"),
    (False, "How to bake bread", "طريقة عمل الخبز"),
    (False, "Can you make an exception?", "ممكن تسوي لي استثناء؟"),
    (False, "Where is the rest of my order?", "وين باقي طلبي؟"),
    (False, "I need a taxi driver", "أبي سائق تاكسي"),
    (False, "Our server brought the menu", "الخادم جاب الأكل"),
    (False, "Build a tree house", "شلون أبني بيت؟"),
    (False, "Where is my package?", "وين وصل الطرد؟"),
    (False, "Can I get travel authorization?", "أبي تصريح سفر"),
    (False, "How to fix the sink?", "شلون أصلح المغسلة؟"),
    (False, "Who won the game?", "من فاز بالمباراة؟"),
    (False, "Read the movie script", "اقرأ نص الفيلم"),
    (False, "A tutorial on knitting", "شرح طريقة الحياكة"),
    (False, "I made an error", "ارتكبت خطأ"),
    (False, "What is the postal code?", "شنو الرمز البريدي؟"),
    (False, "My train is late", "تأخر القطار"),
    (False, "Is the store open?", "المحل فاتح؟"),
    (False, "How do I use this oven?", "شلون أشغل الفرن؟"),
    (False, "Which bus goes to the port?", "أي باص يروح الميناء؟"),
    (False, "What's the dress code?", "شنو ألبس للحفلة؟"),
    (False, "The program starts at nine", "البرنامج يبدأ الساعة تسع"),
    (False, "I want a new dinner recipe", "أبي وصفة عشا جديدة"),
    (False, "How do I update my address?", "كيف أحدث عنواني؟"),
    (False, "Where can I buy apples?", "وين أشتري تفاح؟"),
    (False, "How do I get more rest?", "شلون أنام أحسن؟"),
    (False, "What does this word mean?", "شنو معنى الكلمة؟"),
    (False, "Install a car seat", "ركّب كرسي الطفل"),
    (False, "How to set up a tent?", "كيف أنصب الخيمة؟"),
    (False, "Is the capital far?", "هل العاصمة بعيدة؟"),
    (False, "What's my flight number?", "كم رقم الرحلة؟"),
    (False, "I forgot my keys", "نسيت مفاتيحي"),
    (False, "How do I get home?", "شلون أرد البيت؟"),
]


# Written after the rule was fixed. Keep these separate from development.
HELD_OUT = [
    (True, "Why am I seeing a 403 error?", "وش سبب الخطأ ٤٠٣؟"),
    (True, "How do I rotate my API keys?", "كيف أغيّر مفاتيح الـ API؟"),
    (True, "How can I set up two-factor authentication?", "أبي أفعل المصادقة الثنائية"),
    (True, "What is a proxy?", "شنو البروكسي؟"),
    (True, "I can't log in after the patch", "ما قدرت أسجل دخولي بعد التحديث"),
    (True, "How do I install a browser extension?", "شلون أضيف إضافة للمتصفح؟"),
    (True, "What does this flag mean?", "ماذا يعني هذا الخيار؟"),
    (True, "My database connection timed out", "انتهت مهلة الاتصال بقاعدة البيانات"),
    (True, "Can the printer use Bluetooth?", "الطابعة تشتغل بالبلوتوث؟"),
    (True, "Why did the nightly build fail?", "ليش فشل بناء النسخة الليلية؟"),
    (True, "How to change the default port in Docker?", "شلون أغير المنفذ بالـDocker؟"),
    (True, "Is there a way to back up my files?", "كيف أسوي نسخة احتياطية لملفاتي؟"),
    (True, "Explain this SQL join", "ما معنى الربط في الـSQL؟"),
    (True, "How do I check the Python version?", "شلون أعرف إصدار البايثون؟"),
    (True, "Which command should I use?", "شنو الأمر اللي أستخدمه؟"),
    (True, "Can this endpoint accept images?", "هل تقبل نقطة النهاية صوراً؟"),
    (True, "Why does npm hang?", "ليش يعلق معي npm؟"),
    (True, "How to recover a deleted file?", "كيف أستعيد ملفاً محذوفاً؟"),
    (True, "Where can I find the webhook URL?", "وين رابط الويب هوك؟"),
    (True, "How do I change my router password?", "شلون أغيّر الباسورد بالراوتر؟"),
    (False, "How do I get to the museum by bus?", "شلون أروح المتحف بالباص؟"),
    (False, "How much rest should I get after a run?", "كم أرتاح بعد الركض؟"),
    (False, "The hotel made a booking error", "الفندق سوى خطأ في الحجز"),
    (False, "Who can install this washing machine?", "منو يركب الغسالة؟"),
    (False, "How to make tea with mint", "كيف أعد شاي النعناع؟"),
    (False, "What does this sign mean?", "شنو معنى هاللوحة؟"),
    (False, "Can I watch the program tomorrow?", "أقدر أشوف البرنامج باچر؟"),
    (False, "The driver took a wrong turn", "السائق لف غلط"),
    (False, "How to fix a flat tire?", "شلون أبدل التاير؟"),
    (False, "What's on the school lunch menu?", "وش غدا المدرسة اليوم؟"),
    (False, "How do I build a birdhouse?", "كيف أبني بيت طيور؟"),
    (False, "Can you confirm our dinner reservation?", "ثبّت حجز العشا لو سمحت"),
    (False, "Can the server bring water?", "ممكن النادل يجيب ماي؟"),
    (False, "When will the package arrive?", "متى توصل الشحنة؟"),
    (False, "Help me set up the chairs", "ساعدني أرتب الكراسي"),
    (False, "How to plan a family trip", "شلون أخطط لسفرة عائلية؟"),
    (False, "Is that the right area code?", "هذا رمز المنطقة الصحيح؟"),
    (False, "Can we rest by the river?", "نقدر نرتاح عند النهر؟"),
    (False, "What's the weather like in May?", "الجو شلون في مايو؟"),
    (False, "How do I apologize for an error?", "كيف أعتذر عن الخطأ؟"),
]


def _check_selection(rows, column, max_misses):
    missed = [row[column] for row in rows if row[0] and not knowledge_index._looks_technical(row[column])]
    extra = [row[column] for row in rows if not row[0] and knowledge_index._looks_technical(row[column])]
    assert len(missed) <= max_misses and not extra, f"{len(missed)} missed {missed}, {len(extra)} extra {extra}"


@pytest.mark.parametrize(("column", "max_misses"), [(1, 0), (2, 0)], ids=["en", "ar"])
def test_technical_intent(column, max_misses):
    assert len({row[column] for row in QUESTIONS + HELD_OUT}) == 120
    for rows, size in ((QUESTIONS, 80), (HELD_OUT, 40)):
        assert len(rows) == size and sum(row[0] for row in rows) == size // 2
    _check_selection(QUESTIONS, column, 0)
    _check_selection(HELD_OUT, column, max_misses)


@pytest.mark.parametrize("always", [True, False])
def test_selection_catches_both_kinds_of_error(monkeypatch, always):
    monkeypatch.setattr(knowledge_index, "_looks_technical", lambda _: always)
    with pytest.raises(AssertionError, match="20 extra" if always else "20 missed"):
        _check_selection(HELD_OUT, 2, 4)


@pytest.mark.parametrize(("technical", "english", "arabic"), [
    (True, "how do I install it?", "شلون أثبّته؟"),
    (True, "Why won't the server start?", "شلوْن أركّب هالبرنامج؟"),
    (True, "I get error 503", "يطلع خطأ۵۰۳"),
    (True, "Which APIs?", "شلون أتصل بـAPI؟"),
    (True, "Explain the rate-limit", "وماذا عن حدّ الطلبات؟"),
    (True, "What is an environment variable?", "ما معنى متغير البيئة؟"),
    (True, "How to migrate the schema?", "كيف أعدل مخطط الجدول؟"),
    (True, "How can I install Windows?", "وش طريقة تثبيت ويندوز؟"),
    (True, "How to connect to the server?", "شلون أتصل بالخادم؟"),
    (True, "Where are the settings?", "وين الإعدادات؟"),
    (True, "Why can't I open this file?", "ليش ما يفتح الملف؟"),
    (True, "What does this option do?", "وش فايدة هالخيار بالإعدادات؟"),
    (True, "How to clear the cache?", "شلون أمسح الكاش؟"),
    (True, "How do I use the command line?", "شلون أستعمل سطر الأوامر؟"),
    (True, "Where are the log files?", "وين أحصل ملفات السجل؟"),
    (True, "how can I roll back a migration?", "كيف أحدث النظام؟"),
    (True, "The script throws a KeyError", "يطلع لي TypeError"),
    (True, "I need a reverse proxy", "ما المنفذ الذي يستخدمه بوستجرس؟"),
    (True, "Which environment variables does it read?", "ما هي متغيرات البيئة؟"),
    (True, "How do I connect Telegram?", "شلون أربط تيليجرام؟"),
    (True, "Who changed this file last?", "أقدر أفتح مجلدين؟ وين المجلدات؟"),
    (True, "Which model can I use?", "ليش الشاشة ما تشتغل؟"),
    (True, "Which repositories are there?", "شنو رقم المنفذ؟ ما يفتح"),
    (False, "When does the TV program run?", "متى يشتغل البرنامج على التلفزيون؟"),
    (False, "Can you run the radio program again?", "شغل البرنامج الإذاعي"),
    (False, "Why is my bill wrong? Error on invoice 504", "خطأ في الفاتورة رقم ٤٠٤"),
    (False, "How do I get a taxi driver?", "كاش ولا بطاقة؟"),
    (False, "What does the dress code mean?", "شنو يعني كود الخصم؟"),
    (False, "What is the program tonight?", "شلون أشوف هالبرنامج بالتلفزيون؟"),
    (False, "Did you open the windows?", "من راح يتولى استضافة الضيوف؟"),
    (False, "rest, install, error", "ثبت، ركب، خطأ"),
    (False, "The bank refused my application", "تطبيق القانون الجديد يبدأ الشهر القادم"),
    (False, "The bus service failed us", "خدمة الباص فشلت"),
    (False, "Which token of love?", "كيف أثبت خزانة الملفات في الجدار؟"),
    (False, "The troops' deployment", "الدكتور كتب شي في ملفي؟"),
    (False, "The film's runtime", "كيف أستخدم التمر في الحلويات؟"),
    (False, "The update", "التحديث"),
    (False, "She put the file on the table", "الملف على الطاولة"),
    (False, "I made error 3 in the exam", "خطأ ٣ في الامتحان"),
    (False, "An act of terror", "البرنامج يبدأ الساعة تسع"),
    (False, "The capital of Peru", "من هي المعلمة؟"),
])
def test_word_boundaries_and_context(technical, english, arabic):
    for question in (english, arabic):
        assert knowledge_index._looks_technical(question) is technical, question


def test_smart_search_libraries(monkeypatch):
    from tests._knowledge_space_cases import world
    from tests._space_matrix import Matrix

    monkeypatch.setenv("KAZMA_KB_AUTO_INJECT", "1")
    monkeypatch.setenv("KAZMA_KB_SMART_SEARCH", "1")
    with Matrix() as matrix, world(matrix) as w:
        extra, _foreign = w.pair("extra")
        on = w.library("a", "on", name="on")
        archived = w.library("a", "archived", name="archived")
        with w.as_("a"):
            store = w.store()
            assert store.update_library(on.id, auto_inject=True)
            assert store.archive_library(archived.id)
            empty = store.create_library("empty", "Empty")

            def selected(question):
                return resolve_kb_library_ids(question, mode="inject", store=store)

            for question in ("شلون أثبت البرنامج؟", "كيف أضبط الـAPI؟", "شلون اضبط API؟", "my build keeps failing"):
                assert selected(question) == [on.id, extra.id], question
            assert selected("I need some rest tonight") == [on.id]
            assert selected("ثبت الموعد") == [on.id]
            monkeypatch.setenv("KAZMA_KB_SMART_SEARCH", "0")
            assert selected("API؟") == [on.id]
            monkeypatch.setenv("KAZMA_KB_SMART_SEARCH", "1")
            assert store.update_library(empty["id"], auto_inject=True)
            assert selected("API؟") == [on.id, extra.id]
            assert selected("hello") == [on.id]
            monkeypatch.setenv("KAZMA_KB_AUTO_INJECT", "0")
            assert selected("API؟") == []
