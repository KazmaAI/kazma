"""An answer about the account that the notes do not confirm waits for a person.

A model judge says whether a reply claims anything. When it was wrong, "Is the
shop open today?" / "At noon." went out by itself, and each list of price and
hours words missed one more way to ask (checks C8 to C11, 2026-12-22). No word
decides now: the answer waits, on the whole path, with Automatic on.
"""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from kazma_core.x_api import reply
from kazma_core.x_api.governance import REASONS
from kazma_core.x_api.stance import Subject

from tests._x_world import SAM, at, poll
from tests.test_x_owner_override import _no_override_left, _turn, auto, x  # noqa: F401

NOTES = "Lima. We sell tea."


@pytest.fixture
def shop(auto, monkeypatch):  # noqa: F811
    """An account on Automatic, with a judge that is wrong: it says nothing is claimed."""
    _turn(True)
    card = Subject(id="home", target="Pine", match=("Pine",), side="support", account_voice="we", allow_auto=True,
                   account_facts=NOTES)
    auto.cfg = replace(auto.cfg, subjects=(card,), max_replies_per_day=50)
    monkeypatch.setattr(reply, "x_chat",
                        AsyncMock(return_value=SimpleNamespace(content='{"kind":"none","quotes":[]}')))
    return auto


async def _answer(shop, monkeypatch, question, draft):
    monkeypatch.setattr(reply, "draft_reply", AsyncMock(return_value=draft))
    ident = shop.say(at(10), "@KazmaAI Pine: " + question, SAM)
    await poll(shop)
    return shop.store.get(ident)


@pytest.mark.parametrize("question,draft", [
    ("Is the shop open today?", "At noon."),
    ("Hours?", "From noon."),
    ("Which one is the cheapest?", "The floral one."),
    ("بتفتحوا امتى؟", "بعد الضهر."),
    ("هل المحل مفتوح الآن؟", "بعد الظهر."),
    ("ما هي أسعار الغرف؟", "هدية."),
    ("شكد الشاي؟", "هدية."),
    # No question mark and no asking word.
    ("I'd like to order green tea", "It ships tomorrow."),
    ("Send me a kilo of tea", "It ships tomorrow."),
    ("Green tea in stock", "Yes, plenty."),
    ("Shop in Riyadh", "It moved downtown."),
    ("Thanks, green tea please", "It ships tomorrow."),
    ("ابغى اطلب شاي اخضر", "يوصل بكرة."),
    ("الشاي الأخضر متوفر", "أيوة متوفر."),
    # Only kind words in the post, a fact in the reply.
    ("How is the place today?", "It is closed today."),
    ("Is it good today?", "It is sold out."),
    ("Thanks, how is the place?", "It is open."),
    ("How are you?", "Closed today."),
    ("Good morning", "It moved downtown."),
    ("كيف المكان اليوم؟", "مغلق اليوم."),
    ("السلام عليكم", "مغلق اليوم."),
])
async def test_an_answer_the_notes_do_not_confirm_is_never_posted_by_itself(shop, monkeypatch, question, draft):
    row = await _answer(shop, monkeypatch, question, draft)
    # It waits as written, or the check refused it and the account says it does not know.
    if row.draft_text == draft:
        assert (row.status, shop.posted) == ("awaiting_approval", []) and REASONS["unproven"] in row.reason
    else:
        assert row.draft_text == reply.unknown(question)
        assert [post["text"] for post in shop.posted] in ([], [reply.unknown(question)])


async def test_the_draft_waits_as_written_and_says_why(shop, monkeypatch):
    row = await _answer(shop, monkeypatch, "Which one is the most floral?", "The green one.")
    assert row.status == "awaiting_approval" and row.draft_text == "The green one."
    assert REASONS["unproven"] in row.reason and row.decision["unproven_answer"]


@pytest.mark.parametrize("said,draft", [
    ("I love this place!", "Lovely to hear."),
    ("هذا المكان جميل!", "يسعدنا سماع ذلك."),
    ("How are you?", "Very well."),
    ("كيف حالك؟", "بخير."),
    ("السلام عليكم", "وعليكم السلام."),
])
async def test_the_control_a_kind_word_is_answered_by_itself(shop, monkeypatch, said, draft):
    row = await _answer(shop, monkeypatch, said, draft)
    assert (row.status, [post["text"] for post in shop.posted]) == ("posted", [draft])


@pytest.mark.parametrize("question,draft,waits", [
    ("What do you sell?", "We sell tea.", False),
    ("How are you?", "Very well.", False),
    ("How is the place today?", "Busy.", True),
    ("How much is it for you", "Very well.", True),
    ("كيف حالك؟", "بخير.", False),
    ("What do you sell?", "Coffee and cake.", True),
    ("ماذا تبيعون؟", "القهوة.", True),
    ("Lovely place!", "Kind of you.", False),
])
def test_what_waits(question, draft, waits):
    assert reply._unproven_answer(question, draft, NOTES) is waits


def test_palestine_and_philosophy_are_not_money():
    from kazma_core.x_api.figures import money

    assert money("فلسطين والفلسفة") == set()
    assert all(money(text) == {"فلس"} for text in ("خمسون فلسا", "الفلوس", "بالفلس", "وفلس"))
