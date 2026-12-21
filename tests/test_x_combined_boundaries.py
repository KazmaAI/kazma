from __future__ import annotations

import pytest
from kazma_core.x_api import reply
from kazma_core.x_api.stance import UNIVERSAL_HARD_LINES
from tests.test_x_conversation_topics import CAIRO, DESK, DOHA


@pytest.mark.parametrize("cards", [(CAIRO, DOHA), (DOHA, CAIRO), (DESK, CAIRO), (CAIRO, DESK)])
def test_each_boundary(cards):
    prompt = reply._build_prompt(cards[0], "Compare them", "sam", subjects=cards)[0]["content"]
    for card in cards:
        assert card.hard_lines[0] in prompt and card.target in prompt
    for line in UNIVERSAL_HARD_LINES:
        assert prompt.count(line) == 1
