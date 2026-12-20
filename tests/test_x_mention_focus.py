from __future__ import annotations

import pytest
from kazma_core.x_api.reply import _asks_about_account, _build_prompt
from kazma_core.x_api.stance import objective_subject


@pytest.mark.parametrize("text", ["are you still broken?", "ليما الحين انت خربان؟ 😂", "انتي للحين خربانة؟"])
def test_focus(text):
    assert _asks_about_account(text)
    messages = _build_prompt(objective_subject(), "An earlier question", "lee", summon_text=text)
    assert "answer the mention" in messages[0]["content"].lower()
    assert "background" in messages[1]["content"].lower()
