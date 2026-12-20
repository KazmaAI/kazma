from __future__ import annotations

from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from kazma_core.x_api import reply
from kazma_core.x_api.account_voice import EN, unknown
from kazma_core.x_api.stance import Subject

from tests._x_world import at, poll
from tests.test_x_owner_override import _no_override_left, _turn, auto, x  # noqa: F401


@pytest.mark.parametrize("voice", ["we", "female", "male"])
@pytest.mark.parametrize("bad", [EN, "Try Kazma for everyday writing.", "جرّب كاظمه للكتابة.", "I am Kazma.", "أنا كاظمه."])
async def test_other_account(monkeypatch, voice, bad):
    shop = Subject(id="pine", match=("Pine",), target="Pine", account_voice=voice)
    monkeypatch.setattr(reply, "_account_supported", AsyncMock(return_value=True))
    monkeypatch.setattr(reply, "draft_reply", AsyncMock(return_value=bad))
    question = "What does Pine sell?"
    assert await reply._fitting_draft(280, subject=shop, parent_text=question) == unknown(question)


@pytest.mark.parametrize("question,bad", [
    ("Tell me about tea.", "Try Kazma for everyday writing."),
    ("حدثني عن الشاي.", "جرّب كاظمه للكتابة."),
    ("Tell me about tea.", "I am Acme."),
    ("Tell me about tea.", "We charge 85 dollars."),
    ("حدثني عن الشاي.", "سعرنا 85 دولارا."),
    ("حدثني عن الشاي.", "اسمي أكمي."),
])
async def test_unrelated_topic_keeps_the_speaker(auto, monkeypatch, question, bad):  # noqa: F811
    _turn(True)
    shop = Subject(id="pine", match=("Pine",), target="Pine", account_voice="we", side="support", allow_auto=True)
    auto.cfg = replace(auto.cfg, subjects=(shop,))
    auto.account = replace(auto.account, handle="@Pine", verified_username="Pine")
    monkeypatch.setattr(reply, "draft_reply", AsyncMock(return_value=bad))
    ident = auto.say(at(1), "@Pine " + question)
    await poll(auto)
    assert not auto.posted
    record = auto.store.get(ident)
    assert record.status == "awaiting_approval" and bad not in record.draft_text
