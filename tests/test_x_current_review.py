from __future__ import annotations

from kazma_core.x_api import review_card

from tests.test_x_owner_override import _no_override_left, _summon, auto, x  # noqa: F401


async def test_only_current_bound_draft(auto, monkeypatch):  # noqa: F811
    rec = (await _summon(auto))["row"]
    assert review_card.actions(rec)["approve"]
    rec.decision["approval_basis"]["expires_at"] = 0
    assert not review_card.actions(rec)["approve"]
    assert review_card.actions(rec)["retry"]
    rec.decision["escalation"] = {"state":"open"}
    assert not review_card.actions(rec)["retry"]


async def test_large_card_opens_inbox(auto):  # noqa: F811
    rec = (await _summon(auto))["row"]
    rec.draft_text = "Long text " * 500
    card, review = review_card.presentation(rec)
    assert review is None and "/x?tab=conversations&summon=" + rec.summon_id in card
    assert "/x approve" not in card and len(card) < 1900
