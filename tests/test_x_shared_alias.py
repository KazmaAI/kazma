from __future__ import annotations

from kazma_core.x_api.subject_policy import normalize_cards

from tests.test_x_subject_policy import card


def test_only_an_opposite_side_conflicts():
    for alias in ("ولي العهد", "crown prince"):
        first = card(id="kw", match=[alias], side="support")
        other = card(id="sa", match=[alias], side="full_support")
        assert not normalize_cards([first, other])[1]
        assert normalize_cards([other, {**first, "side": "against"}])[1]
