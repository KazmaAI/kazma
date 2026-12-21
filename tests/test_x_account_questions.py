from __future__ import annotations

from dataclasses import replace

import pytest
from kazma_core.x_api.stance import Subject

from tests._x_world import ACCOUNT, at, poll
from tests.test_x_owner_override import _library, _no_override_left, _turn, as_it_was, auto, x  # noqa: F401


@pytest.mark.parametrize(("question", "about"), [
    ("Could you store PDFs offline?", True), ("Where are your docs on indexing?", True),
    ("How do you remember a project?", True), ("Who are you exactly?", True),
    ("تقدرين تحفظين الصور؟", True), ("وين دليلك عن البحث؟", True),
    ("شنو مميزاتك الجديدة؟", True), ("منو انتي بالضبط؟", True),
    ("Really?", False), ("What is this claim about?", False), ("صج؟", False), ("شنو يقصد؟", False),
])
async def test_question_under_another_post(as_it_was, monkeypatch, question, about):  # noqa: F811
    import json
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    async def careful(_messages):
        # A courtesy question under another post is not a listed name. The model says whose it is.
        body = {"cards": ["self"] if about else [], "continues": not about, "sure": True}
        return SimpleNamespace(content=json.dumps(body), finish_reason="stop")

    monkeypatch.setattr("kazma_core.x_api.subject_choice._model_call", careful)
    monkeypatch.setattr("kazma_core.x_api.reply._account_supported", AsyncMock(return_value=True))
    _turn(True)
    asked = _library(monkeypatch, judged=["Memory"], nearest=[])
    card = Subject(id="self", account_voice="we", match=("Kazma",), side="informative", libraries=("site",))
    as_it_was.cfg = replace(as_it_was.cfg, subjects=(card, *as_it_was.cfg.subjects))
    parent = as_it_was.say(at(3), "Harbor news", author=ACCOUNT)
    ident = as_it_was.say(at(8), "@KazmaAI " + question, conversation_id=parent,
                          referenced_tweets=[{"type": "replied_to", "id": parent}])
    await poll(as_it_was)
    assert as_it_was.store.get(ident).decision["subject_ids"] == (["self"] if about else ["harbor"])
    assert bool(asked) == about
