"""Only positively requested work belongs in the intent plan."""
from __future__ import annotations

import pytest

from kazma_core.agent.intent import ActKind, RouteKind, classify_turn_sync
from kazma_core.agent.intent import config, policy
from kazma_core.agent.intent.types import EntitySet, IntentAct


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


def test_recall():
    for text in (
        "Remind me what I said on Monday", "Remind me when I went to Rome",
        "Remind me who called at 8", "Remind me of the name we chose on Friday",
        "تذكرني؟", "ذكرني شنو قلت عن المسابقة؟", "ذكرني وين كنا الساعة ٨؟",
        "ذكّرني باسم الفندق اللي حجزناه أمس",
    ):
        _check(text)


def test_booking():
    for text in (
        "Remind me on Monday to call Sara", "Remind me to call Sara",
        "ذكّرني باجر أتصل", "ذكرني باجر أتصل", "أبيك تذكّرني أدق على الوالدة",
        "My rent is due soon. Please remind me tomorrow.",
    ):
        note = _check(text, ActKind.REMIND)
        assert "schedule_task" in note and "Confirm the date/time" in note


def test_mentions():
    for text in (
        "أنا بالشغل", "مو شغلك", "نفذت التذاكر", "منو كان ينظم المباراة؟", "من هذا المحلل؟",
        "هل أعد خالد مستند السفر؟", "قلت له احذف الصور القديمة", "شفت رسالة تقول «سو لي ملف PDF»",
        "Translate 'run the code'", "Translate ‘run the code’", "Please do not delete files",
        "Don't create a PDF", "I like to chart numbers on paper", "Can I execute this file on my phone?",
        "The email asked us to export to Word", "Is a swarm of bees dangerous?",
        "I forgot to redact the text", "The post on X says “run the script, then archive the file”",
        "لا تقارن بين الناس", "Please don't run the file yet", "Don't move and delete the files",
    ):
        _check(text)


def test_positive_clauses():
    for text, kind in (
        ("Don't delete the file, just rename it", ActKind.FILE_MGMT),
        ("Don't run this script, just copy the file", ActKind.FILE_MGMT),
        ("لا تشغل البرنامج، بس احذف الملف", ActKind.FILE_MGMT),
        ("Don't forget to create the PDF", ActKind.DOCUMENT_GENERATE),
        ("لا تنسى تسوي الملف", ActKind.DOCUMENT_GENERATE),
        ("استخدم السرب", ActKind.SWARM),
        ("Would you mind running this script?", ActKind.CODE_EXEC),
        ("هلا، شغل السكربت مرة ثانية", ActKind.CODE_EXEC),
        ("Hello, I need you to analyze the sales numbers", ActKind.ANALYSIS),
        ("الميزانية جاهزة، حلل البيانات الحين", ActKind.ANALYSIS),
        ("Could you prepare an Excel sheet?", ActKind.DOCUMENT_GENERATE),
        ("ممكن تجهّز لي ملف إكسل؟", ActKind.DOCUMENT_GENERATE),
        ("لو سمحت، أنشئ وثيقة عن السفر", ActKind.DOCUMENT_GENERATE),
    ):
        _check(text, kind)


def test_whole_request():
    note = _check("Run the script, then analyze the results", ActKind.CODE_EXEC, ActKind.ANALYSIS)
    assert "several things" in note


def test_arguments_belong_to_the_request():
    for text in ("Make the file", "لا تنسى تسوي الملف"):
        assert "format" in _check(text, ActKind.DOCUMENT_GENERATE)
    for text in ("Create a PDF, don't send it to email", "Create a PDF titled 'send to Slack'"):
        decision = classify_turn_sync(text, focus="normal")
        assert decision.primary.slots == {"format": "pdf"}
    _check('Reproduce "minutes.pdf"', ActKind.DOCUMENT_GENERATE)
    _check("Translate 'make a PDF', then write it in French")
    _check("They said, run the script")
    _check("Please draft an email about the PDF")
    _check("اكتب تغريدة عن مستند وورد")
    _check("Don't make a PDF, write it in plain text")
    _check("I am reading a survey")
    _check("بحثت عن تاريخ الحي أمس")
    _check("ذكرني باجتماعي يوم الخميس", ActKind.REMIND)
    _check("لا تنسى تذكرني بعد ربع ساعة", ActKind.REMIND)
    _check("يا كاظمه لو سمحتي شغلي الكود", ActKind.CODE_EXEC)
    _check("سو لي رسم بياني للنتائج", ActKind.ANALYSIS)
    _check("Please make a chart of the results", ActKind.ANALYSIS)
    _check("ذكرني أمس وين رحنا؟")
    _check("ذكرني اسم المطعم")
    _check("Remind me about what happened on Tuesday")
    _check("حَلِّل النتائج وشغّل البرنامج", ActKind.ANALYSIS, ActKind.CODE_EXEC)
    _check("لا تحذف الملف بل أعد تسميته", ActKind.FILE_MGMT)


def test_refinement_cannot_prescribe_refused_work():
    requested = IntentAct(ActKind.CODE_EXEC, 0.7)
    refused = IntentAct(ActKind.REMIND, 0.9, source="llm")
    *_, note = policy.decide(
        focus="normal", request="Run the script, don't remind me later", registry=None,
        acts=(requested, refused), first_pass_acts=(requested,), entities=EntitySet(),
    )
    assert "file_apply_patch" in note and "remind" not in note
