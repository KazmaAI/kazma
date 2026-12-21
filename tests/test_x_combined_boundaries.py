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


def test_an_informative_card_with_no_library_hits_keeps_its_hard_line():
    from dataclasses import replace

    cairo = replace(CAIRO, side="informative", libraries=("city",))
    drafting = reply._position_subjects((DOHA, cairo), (cairo,), 0)
    assert cairo.id not in {item.id for item in drafting}
    prompt = reply._build_prompt(drafting[0], "Compare the two cities", "sam", subjects=drafting)[0]["content"]
    assert "No taxi quotes" in prompt and "No free entry" in prompt
    assert any("No taxi quotes" in rule for rule in drafting[0].hard_lines)
