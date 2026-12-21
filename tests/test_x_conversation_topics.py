from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from kazma_core.x_api import reply
from kazma_core.x_api.stance import Subject

from tests.test_x_owner_override import _cfg

#: These name no card and are not a known cue, so only a model may call them
#: objective. The lists used to guess that, and the same guess dropped real follow-ups.
_MODEL_NONE = {
    ("My next trip is Cairo.", "How does a compass work?"),
    ("رحلتي إلى القاهرة", "ليه البحر أزرق؟"),
}

DESK = Subject(id="desk", target="Travel desk", match=("Travel desk",), side="support", account_voice="we", hard_lines=("No bookings",))
DOHA = Subject(id="doha", target="Doha", match=("Doha", "الدوحة"), side="support", hard_lines=("No free entry",))
CAIRO = Subject(id="cairo", target="Cairo", match=("Cairo", "القاهرة"), side="support", hard_lines=("No taxi quotes",))


@pytest.mark.parametrize("parent,question,expected", [
    ('ناوي أزور الدوحة', 'ما افضل الاماكن للزياره؟', 'doha'),
    ('ناوي أزور الدوحة', 'ما أفضل الأماكن للزيارة؟', 'doha'),
    ('I am visiting Doha.', 'Tell me more.', 'doha'),
    ('My next trip is Cairo.', 'Is it crowded there in May?', 'cairo'),
    ('I am visiting Doha.', 'Where should we go?', 'doha'),
    ('My next trip is Cairo.', 'Which of its museums opens first?', 'cairo'),
    ('I am visiting Doha.', 'Why?', 'doha'),
    ('My next trip is Cairo.', 'How long should we stay there?', 'cairo'),
    ('I am visiting Doha.', 'What else?', 'doha'),
    ('My next trip is Cairo.', 'Could you explain that last point?', 'cairo'),
    ('I am visiting Doha.', 'Which district there is quiet?', 'doha'),
    ('My next trip is Cairo.', 'How so?', 'cairo'),
    ('I am visiting Doha.', 'Next stop Cairo.', 'cairo'),
    ('My next trip is Cairo.', 'Doha instead, any tips?', 'doha'),
    ('I am visiting Doha.', 'Can you list sights in Cairo?', 'cairo'),
    ('My next trip is Cairo.', 'Could you compare hotels in Doha?', 'doha'),
    ('I am visiting Doha.', 'What about Cairo in winter?', 'cairo'),
    ('My next trip is Cairo.', 'Thoughts on Doha?', 'doha'),
    ('I am visiting Doha.', 'What are your hours?', 'desk'),
    ('My next trip is Cairo.', 'How does a compass work?', 'objective'),
    ('I am visiting Doha.', 'Switching to Cairo, any parks?', 'cairo'),
    ('My next trip is Cairo.', 'Is Doha humid?', 'doha'),
    ('ناوي أزور الدوحة', 'وين نروح؟', 'doha'),
    ('رحلتي إلى القاهرة', 'شو فينا نعمل هنيك؟', 'cairo'),
    ('ناوي أزور الدوحة', 'شلون أوصل لها؟', 'doha'),
    ('رحلتي إلى القاهرة', 'طب ونروح فين هناك؟', 'cairo'),
    ('ناوي أزور الدوحة', 'وضح أكثر', 'doha'),
    ('رحلتي إلى القاهرة', 'هل يمكنك وصف معالمها؟', 'cairo'),
    ('ناوي أزور الدوحة', 'وش بعد؟', 'doha'),
    ('رحلتي إلى القاهرة', 'شو أحلى حي فيها؟', 'cairo'),
    ('ناوي أزور الدوحة', 'ليش؟', 'doha'),
    ('رحلتي إلى القاهرة', 'إيه أحسن وقت أزورها؟', 'cairo'),
    ('ناوي أزور الدوحة', 'الحين بسافر القاهرة', 'cairo'),
    ('رحلتي إلى القاهرة', 'شو رأيك في الدوحة؟', 'doha'),
    ('ناوي أزور الدوحة', 'ممكن أماكن في القاهرة؟', 'cairo'),
    ('رحلتي إلى القاهرة', 'هل يمكنك وصف الدوحة؟', 'doha'),
    ('ناوي أزور الدوحة', 'القاهرة غالية؟', 'cairo'),
    ('رحلتي إلى القاهرة', 'شلون الجو في الدوحة؟', 'doha'),
    ('ناوي أزور الدوحة', 'ما هي خدماتكم؟', 'desk'),
    ('رحلتي إلى القاهرة', 'ليه البحر أزرق؟', 'objective'),
    ('ناوي أزور الدوحة', 'بدي زور القاهرة', 'cairo'),
    ('رحلتي إلى القاهرة', 'ما أشهر متاحف الدوحة؟', 'doha'),
])
async def test_conversation(monkeypatch, parent, question, expected):
    async def careful(messages):
        assert (parent, question) in _MODEL_NONE, question
        assert question in messages[-1]["content"]
        return SimpleNamespace(content=json.dumps({"cards": [], "continues": False, "sure": True}))

    monkeypatch.setattr("kazma_core.x_api.subject_choice._model_call", careful)
    cfg = _cfg(subjects=(DESK, DOHA, CAIRO))
    _, cards = await reply._choose_account_route(parent, question, cfg, SimpleNamespace())
    assert [item.id for item in cards] == [expected]


@pytest.mark.parametrize("question", ["What are your hours in Cairo?", "ما هي خدماتكم في القاهرة؟"])
def test_mixed_question(question):
    cfg = _cfg(subjects=(DESK, DOHA, CAIRO))
    _, cards = reply._account_route("Doha", question, cfg, SimpleNamespace())
    assert {item.id for item in cards} == {"desk", "cairo"}
