"""Only positively requested work belongs in the intent plan."""
from __future__ import annotations

import pytest

from kazma_core.agent.intent import ActKind, RouteKind, classify_turn_sync, config, policy
from kazma_core.agent.intent.types import EntitySet, IntentAct

CODE, FILES, DATA, DOC = ActKind.CODE_EXEC, ActKind.FILE_MGMT, ActKind.ANALYSIS, ActKind.DOCUMENT_GENERATE
SWARM, REMIND = ActKind.SWARM, ActKind.REMIND


@pytest.fixture(autouse=True)
def _enabled(monkeypatch):
    monkeypatch.setattr(config, "intent_engine_enabled", lambda: True)
    monkeypatch.setattr(config, "intent_execute_enabled", lambda: True)


def _check(text, *expected):
    decision = classify_turn_sync(text, focus="normal")
    kinds = {a.kind for a in decision.acts if a.kind != ActKind.GENERAL}
    assert kinds == set(expected), text
    assert bool(decision.plan_note) == bool(expected), text
    assert decision.handler is None and decision.route != RouteKind.EXECUTE
    return decision.plan_note


@pytest.mark.parametrize("text", [
    "Remind me what I said on Monday", "Remind me when I went to Rome", "Remind me who called at 8", "تذكرني؟",
    "Remind me of the name we chose on Friday", "Remind me about what happened on Tuesday", "ذكرني وين كنا الساعة ٨؟",
    "ذكّرني باسم الفندق اللي حجزناه أمس", "ذكرني شنو قلت عن المسابقة؟", "ذكرني أمس وين رحنا؟", "ذكرني اسم المطعم",
    "أنا بالشغل", "مو شغلك", "نفذت التذاكر", "منو كان ينظم المباراة؟", "من هذا المحلل؟", "هل أعد خالد مستند السفر؟",
    "قلت له احذف الصور القديمة", "شفت رسالة تقول «سو لي ملف PDF»", "لا تقارن بين الناس", "بحثت عن تاريخ الحي أمس",
    "Translate 'run the code'", "Translate ‘run the code’", "Please do not delete files", "Don't create a PDF",
    "I like to chart numbers on paper", "Can I execute this file on my phone?", "The email asked us to export to Word",
    "Is a swarm of bees dangerous?", "I forgot to redact the text", "Please don't run the file yet",
    "The post on X says “run the script, then archive the file”", "Don't move and delete the files", "I am reading a survey",
    "Translate 'make a PDF', then write it in French", "They said, run the script", "اكتب تغريدة عن مستند وورد",
    "Please draft an email about the PDF", "Don't make a PDF, write it in plain text", "I need it in Excel terms",
    "Give me an Excel formula for the average", "I need a PDF reader", "I want some help with Excel", "ابي معادلة إكسل تجمع عمودين", "ابي مساعدة في وورد",
    # A verb in the middle of a sentence that tells, asks about or refuses it.
    "How can you run a script without Python?", "Before you delete a file, does Windows warn you?", "Let me run the script first",
    "He told me to delete the old files, run the script and go home", "My kids make a PowerPoint every week",
    "Run the tests and don't delete the file", "We open the folder and delete the files every Friday",
    "Do banks archive old files forever?", "The lawyer will prepare the PDF", "On Fridays we copy the files home",
    "I want that PDF gone", "Remind me what we said an hour before", "أخوي دز لي ملف PDF", "ذكرني وين كنا الساعة خمس", "ذكرني بالكلام اللي قلته الساعة تسع", "ذكرني بمكان الساعة الفضية",
    "الساعة خمس أخوي شغل السكربت", "المدير اليوم نظم الملفات", "I want that reminder gone", "Remind me of the hotel, at one point we loved it", "زميلي شغل السكربت ونظم الملفات", "السباك سوى لي فاتورة PDF", "المدير الجديد نظم الملفات", "أخاف أحذف الملف الغلط", "ممكن ما تحذف الملفات؟",
])
def test_mentions(text):
    _check(text)


@pytest.mark.parametrize(("text", "kind"), [
    ("Remind me on Monday to call Sara", REMIND), ("Remind me to call Sara", REMIND), ("ذكّرني باجر أتصل", REMIND),
    ("ذكرني باجر أتصل", REMIND), ("أبيك تذكّرني أدق على الوالدة", REMIND), ("ذكرني باجتماعي يوم الخميس", REMIND),
    ("My rent is due soon. Please remind me tomorrow.", REMIND), ("لا تنسى تذكرني بعد ربع ساعة", REMIND),
    ("Don't delete the file, just rename it", FILES), ("Don't run this script, just copy the file", FILES),
    ("When you get a moment use the swarm", SWARM), ("In the evening run backup.py", CODE), ("لما تفضى شغل السكربت", CODE),
    ("قبل لا أنسى احذف الملفات القديمة", FILES), ("ممكن تحط الجدول في ملف اكسل؟", DOC),
    ("لا تشغل البرنامج، بس احذف الملف", FILES), ("لا تحذف الملف بل أعد تسميته", FILES), ("استخدم السرب", SWARM),
    ("Don't forget to create the PDF", DOC), ("لا تنسى تسوي ملف PDF", DOC), ('Reproduce "minutes.pdf"', DOC),
    ("Would you mind running this script?", CODE), ("هلا، شغل السكربت مرة ثانية", CODE), ("يا كاظمه لو سمحتي شغلي الكود", CODE),
    ("Hello, I need you to analyze the sales numbers", DATA), ("الميزانية جاهزة، حلل البيانات الحين", DATA),
    ("سو لي رسم بياني للنتائج", DATA), ("Please make a chart of the results", DATA), ("Could you prepare an Excel sheet?", DOC),
    ("ممكن تجهّز لي ملف إكسل؟", DOC), ("لو سمحت، أنشئ وثيقة عن السفر", DOC),
    # A time, a lead-in or a wish in front of the verb, and the format beside it.
    ("In the evening run the backup script", CODE), ("I have to leave at 5, remind me earlier", REMIND), ("At noon remind me to move the car", REMIND),
    ("باچر الصبح ذكرني أشتري خبز", REMIND), ("My flight is on Friday at 9, remind me an hour before", REMIND),
    ("بعد ما تخلص نفذ السكربت", CODE), ("باچر الصبح شغل السكربت", CODE), ("خلصت التعديل شغل السكربت", CODE), ("التقرير جاهز حلل البيانات", DATA),
    ("I have a call, remind me ten minutes before", REMIND), ("ذكرني قبل الاجتماع بربع ساعة", REMIND), ("ذكرني بالموعد الساعة تسع", REMIND),
    ("Could I get those numbers in a spreadsheet?", DOC), ("دز لي الوصفة بصيغة PDF", DOC), ("دز لي ملف وورد عن الصقور", DOC), ("ذكرني بالدوا الساعة التاسعة", REMIND),
    ("Remind me a month before the passport runs out", REMIND), ("يوم الخميس الجاي شغل السكربت", CODE), ("الصبح بدري شغل السكربت", CODE), ("ارسم لي هالأرقام", DATA),
    ("Tell me what it says and make a PDF", DOC), ("My teacher wants a PDF, so convert the essay", DOC),
    ("The bank wants a PDF. Can you make it?", DOC), ("Write a short story and save it as docx", DOC),
    ("I need a PDF with the prices", DOC), ("Get me a PDF of the map by Friday", DOC), ("ابي تقرير مفصل PDF عن الأسعار", DOC), ("Set a reminder to call Sara", REMIND), ("طيب الحين شغل السكربت", CODE),
    ("التقرير حوله PDF", DOC), ("خذ الجدول اللي فوق وصدره اكسل", DOC), ("ابي تقرير وورد", DOC),
])
def test_requests(text, kind):
    note = _check(text, kind)
    assert kind != REMIND or ("schedule_task" in note and "Confirm the date/time" in note)


def test_whole_request():
    assert "several things" in _check("Run the script, then analyze the results", CODE, DATA)
    _check("حَلِّل النتائج وشغّل البرنامج", DATA, CODE)
    for text in ("Please write the file", "Create the file src/app.py", "Make the file", "اكتب الملف", "لا تنسى تسوي الملف"):
        _check(text)  # a file is no document until its format is named
    for text in ("Create a PDF, don't send it to email", "Create a PDF titled 'send to Slack'"):
        assert classify_turn_sync(text, focus="normal").primary.slots == {"format": "pdf"}


def test_refinement_neither_adds_refused_work_nor_forgets_the_format():
    first = (IntentAct(ActKind.CODE_EXEC, 0.7), IntentAct(DOC, 0.9, {"format": "docx"}))
    refined = tuple(IntentAct(kind, 0.9, source="llm") for kind in (CODE, DOC, REMIND))
    *_, note = policy.decide(focus="normal", request="Run it, make a Word document, don't remind me", registry=None,
                             acts=refined, first_pass_acts=first, entities=EntitySet())
    assert "code_exec" in note and "generate_docx" in note and "remind" not in note
