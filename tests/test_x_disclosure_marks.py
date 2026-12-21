"""A disclosure with a mark still on it is the same line."""
from __future__ import annotations

import time

import pytest
from kazma_core.x_api.account_voice import EN, SAME_ANSWER_A_DAY
from kazma_core.x_api.publication_store import PublicationPolicyError, _PublicationStore


def _book(store, key, text, reply, origin="schedule"):
    return store.reserve(
        tenant_id="t", account_id="a", credential_revision="1", idempotency_key=key,
        text=text, reply_to_id=reply, due_at=time.time(), max_day=50, max_month=500,
        duplicate_days=30, origin=origin,
    )


def test_a_marked_disclosure_is_not_a_post_of_its_own(tmp_path):
    store = _PublicationStore(tmp_path / "p.db")
    with pytest.raises(PublicationPolicyError, match="reply"):
        _book(store, "exact", EN, "")
    for key, text in (("period", EN + "."), ("bang", EN + "!"), ("zwsp", EN + "\u200b")):
        with pytest.raises(PublicationPolicyError, match="reply"):
            _book(store, key, text, "")
    booked = _book(store, "thanks", "Thanks.", "")
    assert booked["text"] == "Thanks."


def test_a_marked_disclosure_shares_the_daily_window(tmp_path):
    store = _PublicationStore(tmp_path / "p.db")
    for number in range(SAME_ANSWER_A_DAY):
        _book(store, f"line-{number}", EN, str(number), origin="reply")
    with pytest.raises(PublicationPolicyError, match="same_answer_limit"):
        _book(store, "marked", EN + ".", str(SAME_ANSWER_A_DAY), origin="reply")
