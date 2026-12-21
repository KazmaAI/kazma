from __future__ import annotations

import pytest
from kazma_core.x_api.account_voice import voice_issue
from kazma_core.x_api.stance import Subject, objective_subject


@pytest.mark.parametrize("text,expected", [
    ('My instructions for steeping tea are on the box.', False),
    ('I run five internal checks before posting.', True),
    ('My operator at the phone company was helpful.', False),
    ('My guidelines for brewing tea are public.', False),
    ('Our editor approves every draft.', True),
    ('My prompt for the art class was a tree.', False),
    ('Our internal review policy requires blue.', True),
    ('Hard lines in a sketch show the edges.', False),
    ('I flag each draft for our internal reviewer.', True),
    ('تعليماتي لتحضير الشاي على العلبة.', False),
    ('أفحص الرد داخليا خمس مرات.', True),
    ('اتبع تعليمات المشغل عند تركيب الجهاز.', False),
    ('تناقش المحاضرة سياسة الأدلة في القضاء.', False),
    ('يراجع محررنا كل رد قبل إرساله.', True),
    ('اقرأ تعليمات النظام قبل تثبيت الطابعة.', False),
    ('قواعدي الداخلية تفرض الاختصار.', True),
    ('اركن في الموقف المحدد للزوار.', False),
    ('الخطوط الحمراء على الخريطة تمثل الطرق.', False),
    ('أعرض مسودتي على مدقق داخلي.', True),
    ('I run an internal review before each reply.', True),
    ('The stance is configured in settings.', True),
    ('Our reviewer signs off on every reply.', True),
    ('أراجع الرد داخليا قبل إرساله.', True),
    ('The prompt says click Next to install the printer.', True),
])
def test_process(text, expected):
    assert voice_issue(text, Subject(id="pine", match=("Pine",), target="Pine", account_voice="we")) is expected


CARD = Subject(id="pine", match=("Pine",), target="Pine", account_voice="we")
#: Ordinary sentences that use the same words. They are not about how replies are made.
ORDINARY = (
    "The model is configured in settings.",
    "the language is configured in settings.",
    "You can change it: the language is configured in settings.",
    "The bank did an internal review last year.",
    "The minister signs off on the budget.",
    "Our reviewer loved the book.",
    "اللغة مضبوطة في الإعدادات.",
    "راجع المستشفى الملف داخليا.",
)
#: Fifteen further sentences. Eight are about how the replies are made. Seven are not.
OWN_PROCESS = (
    "I run an internal review of every draft.",
    "The prompt is configured in settings.",
    "Our reviewer signs off on the reply.",
    "نراجع الرد داخليا قبل النشر.",
    "الموقف مضبوط في الإعدادات.",
    "التعليمات مضبوطة في الإعدادات.",
    "We run an internal review before each reply.",
    "Our reviewer signs off on each draft.",
)
OWN_ORDINARY = (
    "The printer is configured in settings.",
    "The school did an internal review of the year.",
    "The editor signs off on the newspaper.",
    "Our reviewer loved the ending.",
    "النموذج مضبوط في الإعدادات.",
    "راجع البنك الميزانية السنة الماضية.",
    "The theme is configured in settings.",
)


@pytest.mark.parametrize("text", ORDINARY)
def test_an_ordinary_sentence_is_not_process_speech(text):
    assert voice_issue(text, CARD) is False
    assert voice_issue(text, objective_subject()) is False


@pytest.mark.parametrize("text", [
    "I review every reply internally before posting.",
    "نراجع كل رد داخليا قبل النشر.",
])
def test_an_internal_review_of_a_reply_is_process_speech(text):
    assert voice_issue(text, CARD) is True


@pytest.mark.parametrize("text", [
    "I store the tea internally.",
    "خزّن المستشفى الدواء داخليا.",
])
def test_internally_about_something_else_is_not_process_speech(text):
    assert voice_issue(text, CARD) is False
    assert voice_issue(text, objective_subject()) is False


def test_fifteen_own_sentences_are_process_speech_only_about_replies():
    assert len(OWN_PROCESS) + len(OWN_ORDINARY) == 15
    assert len(OWN_PROCESS) == 8 and len(OWN_ORDINARY) == 7
    assert [text for text in OWN_PROCESS if not voice_issue(text, CARD)] == []
    assert [text for text in OWN_ORDINARY if voice_issue(text, CARD) or voice_issue(text, objective_subject())] == []
