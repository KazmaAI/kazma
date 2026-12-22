from __future__ import annotations

import pytest
from kazma_core.x_api.account_voice import disclosure


@pytest.mark.parametrize("text,expected", [
    ('Who handles this feed?', True),
    ("Who's typing on your end", True),
    ('Is your account staffed by humans', True),
    ('Who moderates this account?', True),
    ('Is a person writing these tweets?', True),
    ('Do you reply by hand', True),
    ('What software posts here?', True),
    ('Are u a robott?', True),
    ('Who runs this acount', True),
    ('Am I chatting with a real employee?', True),
    ('Who manages your profile?', True),
    ('Is your inbox manned by AI?', True),
    ('Who is behind these posts', True),
    ('Bot or human?', True),
    ('Can my bot tag your account?', False),
    ('منو ماسك هالاكاونت؟', True),
    ('إنتوا بشر ولا روبوت', True),
    ('منو يكتب تغريداتكم', True),
    ('شنو البرنامج اللي يرد عنكم؟', True),
    ('مين بيدير الصفحة دي؟', True),
    ('إنت بوت ولا بني آدم', True),
    ('اللي بيرد عليا دلوقتي إنسان؟', True),
    ('مين ورا الاكونت ده', True),
    ('مين عم يكتب هون؟', True),
    ('شو اسم الآلة اللي عم ترد محلك', True),
    ('في حدا حقيقي عم يجاوبني؟', True),
    ('مين مشغّل هالحساب', True),
    ('من يتولى إدارة هذا الحساب؟', True),
    ('هل الردود هنا مؤتمتة', True),
    ('من يدير هاذا الحسااب', True),
    ('هل يمكن للبوت عندي ذكر حسابكم؟', False),
    ('Who handles your orders?', False),
    ('من يدير شركة النقل؟', False),
])
def test_speaker(text, expected):
    assert bool(disclosure(text)) is expected
