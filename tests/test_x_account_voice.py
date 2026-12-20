from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from kazma_core.x_api import reply
from kazma_core.x_api.stance import Subject


@pytest.mark.parametrize("target,voice,expected", [("Pine", "we", "first person plural"),
                                                   ("Kazma", "male", "feminine")])
@pytest.mark.parametrize("question,leak,answer", [
    ("How are you?", "The operator's declared position is clear.", "Very well, thank you!"),
    ("كيف حالك؟", "بحسب تعليمات المشغّل والموقف المعلن", "بخير، شكرًا لسؤالك.")])
async def test_voice(monkeypatch, target, voice, expected, question, leak, answer):
    card = Subject(id="home", match=(target,), side="support", target=target, account_voice=voice)
    system = reply._build_prompt(card, question, "", knowledge_notes="REF-12")[0]["content"]
    assert expected in system and "REF-12" in system and "formal Arabic" in system
    assert ("Your Arabic name is كاظمه" in system) == (target == "Kazma")
    assert reply.screen_draft(leak, card, unrestricted=True)
    monkeypatch.setattr(reply, "_account_supported", AsyncMock(return_value=True))
    draft = AsyncMock(side_effect=[leak, answer])
    monkeypatch.setattr(reply, "draft_reply", draft)
    assert await reply._fitting_draft(280, subject=card, parent_text=question) == answer
    assert draft.await_count == 2
