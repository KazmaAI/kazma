from __future__ import annotations

import pytest
from kazma_core.x_api.account_voice import voice_issue
from kazma_core.x_api.stance import Subject


@pytest.mark.parametrize("text", ["I back Doha.", "I am on Doha’s side.", "My vote goes to Doha.",
                                  "أنا من مؤيدي الدوحة.", "أنا بصف الدوحة."])
def test_opening(text):
    card = Subject(id="city", target="Doha", match=("Doha", "الدوحة"), side="support")
    assert voice_issue(text, card)
    assert not voice_issue("I back up my museum photos.", card)
    assert not voice_issue("متحف الدوحة مفتوح.", card)
