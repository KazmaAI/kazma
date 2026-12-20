"""A conversation can move on without taking its last position with it."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from kazma_core.x_api import reply
from kazma_core.x_api.account_voice import voice_issue
from kazma_core.x_api.stance import Subject
from tests.test_x_owner_override import _cfg


@pytest.mark.parametrize("questions", [
    ("شكلي بسافر السعودية… شرايك؟", "وين افضل اماكن ممكن نزورها؟", "ممتاز توني راد الكويت",
     "شرايك بايران؟", "وانت على شنو شغال؟", "وين افضل اماكن؟"),
    ("Thinking of traveling to Saudi Arabia. Thoughts?", "What are the best places to visit?",
     "Great, just got back to Kuwait", "What do you think of Iran?", "What are you working on?",
     "Where should we visit?"),
])
def test_latest_question(questions):
    account = SimpleNamespace(verified_username="bot")
    cfg = _cfg(subjects=(
        Subject(id="ksa", match=("السعودية", "Saudi Arabia"), side="support", target="Saudi Arabia"),
        Subject(id="kw", match=("الكويت", "Kuwait"), side="full_support", target="Kuwait"),
        Subject(id="own", match=("OurBrand",), side="support", target="OurBrand", account_voice="we"),
    ))
    parent = ""
    for text, expected in zip(questions[:5] + (questions[0], questions[2], questions[5], "@bot"),
                              ("ksa", "ksa", "kw", "", "own", "ksa", "kw", "kw", "kw"), strict=True):
        decision, cards = reply._account_route(parent, reply._without_handle(text, "bot"), cfg, account)
        assert reply._shown_subject_id(cards) == expected, (parent, text, decision)
        parent = f"On {expected}: {text}" if expected != "kw" else "Kuwait الكويت"


@pytest.mark.parametrize("side", ["support", "full_support", "against"])
def test_answer_without_a_slogan(side):
    card = Subject(id="kw", target="Kuwait", match=("الكويت", "Kuwait"), side=side,
                   hard_lines=("Never insult residents",))
    for text in ("أنا مع الكويت وبكل وضوح", "أنا ضد الكويت", "I stand with Kuwait.", "I oppose Kuwait."):
        assert voice_issue(text, card)
    assert not voice_issue("The museum opens at nine.", card)
    assert not voice_issue("جرّب زيارة المتحف.", card)
    prompt = reply._build_prompt(card, "What about Kuwait?", "sam", summon_text="Where should we visit?")[0]["content"]
    assert "practical" in prompt and "Never insult residents" in prompt
    policy = reply._build_prompt(card, "What is your position on Kuwait?", "sam")[0]["content"]
    assert ("AGAINST" if side == "against" else "FOR") in policy and "Never insult residents" in policy
