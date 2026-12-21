from __future__ import annotations

import pytest
from kazma_core.x_api.account_voice import voice_issue
from kazma_core.x_api.stance import Subject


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
