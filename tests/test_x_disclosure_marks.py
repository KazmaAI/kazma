"""A disclosure with a mark still on it is the same line."""
from __future__ import annotations

import time

import pytest
from kazma_core.x_api.account_voice import AR, EN, GULF, SAME_ANSWER_A_DAY, disclosure_text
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
    for key, text in (("period", EN + "."), ("bang", EN + "!"), ("zwsp", EN + "\u200b"),
                      ("arabic-stop", EN + "\u06d4"), ("arabic-line", AR + "\u06d4")):
        with pytest.raises(PublicationPolicyError, match="reply"):
            _book(store, key, text, "")
    booked = _book(store, "thanks", "Thanks.", "")
    assert booked["text"] == "Thanks."


def test_a_marked_disclosure_shares_the_daily_window(tmp_path):
    store = _PublicationStore(tmp_path / "p.db")
    for number in range(SAME_ANSWER_A_DAY):
        _book(store, f"line-{number}", EN, str(number), origin="reply")
    with pytest.raises(PublicationPolicyError, match="same_answer_limit"):
        _book(store, "marked", EN + "\u06d4", str(SAME_ANSWER_A_DAY), origin="reply")


#: Eight marked copies of the line, including the Arabic full stop. Seven other sentences.
THE_LINE = (
    EN + "\u06d4",
    AR + "\u06d4",
    GULF + "\u06d4",
    EN + "\u06d4.",
    AR + "!",
    EN + "\u2026",
    AR + "؟",
    EN + "\u200b\u06d4",
)
NOT_THE_LINE = (
    "Thanks\u06d4",
    "شكرا\u06d4",
    EN + " today\u06d4",
    "See kazma.ai\u06d4",
    "\u06d4",
    AR[:-1] + "\u06d4",
    "This account uses Kazma AI Agent\u06d4",
)


@pytest.mark.parametrize("text", THE_LINE)
def test_every_trailing_mark_leaves_the_disclosure(text):
    assert disclosure_text(text) in (EN, AR, GULF)


@pytest.mark.parametrize("text", NOT_THE_LINE)
def test_a_different_sentence_with_the_same_mark_is_not_the_line(text):
    assert disclosure_text(text) == ""
    assert len(THE_LINE) + len(NOT_THE_LINE) == 15
