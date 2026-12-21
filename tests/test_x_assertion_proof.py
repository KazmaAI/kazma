from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from kazma_core.x_api import reply
from kazma_core.x_api.account_voice import unknown
from kazma_core.x_api.stance import Subject


@pytest.mark.parametrize("verdict", ['{"kind":"none","quotes":[]}', '{"kind":"supported","quotes":["Lima"]}'])
@pytest.mark.parametrize("question,bad", [
    ("What do you charge?", "We charge 85 dollars."), ("كم سعركم؟", "سعرنا 85 دولارا."),
    ("Where are you based?", "We are based in Paris."), ("أين مقركم؟", "مقرنا في باريس."),
    ("Do you offer guarantees?", "We guarantee free repairs."), ("هل تضمنون المنتج؟", "نضمن الإصلاح مجانا."),
])
async def test_bad_judge(monkeypatch, verdict, question, bad):
    shop = Subject(id="pine", match=("Pine",), target="Pine", account_voice="we")
    monkeypatch.setattr(reply, "x_chat", AsyncMock(return_value=SimpleNamespace(content=verdict)))
    monkeypatch.setattr(reply, "draft_reply", AsyncMock(return_value=bad))
    assert await reply._fitting_draft(280, subject=shop, parent_text=question, knowledge_notes="Lima. We sell tea.") == unknown(question)


@pytest.mark.parametrize("question,answer", [("Can you date the event?", "In 1961."),
                                              ("هل يمكنك تحديد تاريخ الحدث؟", "في عام 1961.")])
async def test_other_numbers(monkeypatch, question, answer):
    shop = Subject(id="pine", match=("Pine",), target="Pine", account_voice="we")
    judge = SimpleNamespace(content='{"kind":"supported","quotes":["Lima"]}')
    monkeypatch.setattr(reply, "x_chat", AsyncMock(return_value=judge))
    monkeypatch.setattr(reply, "draft_reply", AsyncMock(return_value=answer))
    assert await reply._fitting_draft(280, subject=shop, parent_text=question, knowledge_notes="Lima") == answer


@pytest.mark.parametrize("verdict", ['{"kind":"none","quotes":[]}', '{"kind":"supported","quotes":["Lima"]}'])
@pytest.mark.parametrize("question,bad", [
    ("How much is the tea?", "85 dollars."),
    ("How much is the tea?", "The price is 85 dollars."),
])
async def test_a_figure_must_stand_as_a_sentence_in_the_notes(monkeypatch, verdict, question, bad):
    shop = Subject(id="pine", match=("Pine",), target="Pine", account_voice="we")
    monkeypatch.setattr(reply, "x_chat", AsyncMock(return_value=SimpleNamespace(content=verdict)))
    monkeypatch.setattr(reply, "draft_reply", AsyncMock(return_value=bad))
    assert await reply._fitting_draft(280, subject=shop, parent_text=question,
                                      knowledge_notes="Lima. We sell tea.") == unknown(question)


async def test_a_figure_written_in_the_notes_stands_when_the_judge_says_none(monkeypatch):
    shop = Subject(id="pine", match=("Pine",), target="Pine", account_voice="we")
    notes = "The price is 85 dollars."
    monkeypatch.setattr(reply, "x_chat", AsyncMock(return_value=SimpleNamespace(content='{"kind":"none","quotes":[]}')))
    monkeypatch.setattr(reply, "draft_reply", AsyncMock(return_value=notes))
    assert await reply._fitting_draft(280, subject=shop, parent_text="How much is the tea?",
                                      knowledge_notes=notes) == notes


@pytest.mark.parametrize("kind,quotes", [("none", []), ("supported", ["We sell tea."])])
@pytest.mark.parametrize("question,bad", [
    ("How much is your tea?", "85 dollars."), ("بكم الشاي عندكم؟", "٨٥ دولارا."),
    ("Where is your tea from?", "From Peru."), ("من وين شايكم؟", "من بيرو."),
    ("Is delivery included?", "Free nationwide."), ("هل التوصيل مجاني؟", "مجاني للجميع."),
])
async def test_short_claims(monkeypatch, question, bad, kind, quotes):
    import json

    shop = Subject(id="pine", match=("Pine",), target="Pine", account_voice="we")
    judge = SimpleNamespace(content=json.dumps({"kind": kind, "quotes": quotes}))
    monkeypatch.setattr(reply, "x_chat", AsyncMock(return_value=judge))
    monkeypatch.setattr(reply, "draft_reply", AsyncMock(return_value=bad))
    assert await reply._fitting_draft(280, subject=shop, parent_text=question,
                                      knowledge_notes="Lima. We sell tea.") == unknown(question)
