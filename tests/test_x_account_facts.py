from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from kazma_core.x_api import reply
from kazma_core.x_api.stance import Subject


@pytest.mark.parametrize("name", ["Pine", "Kazma"])
@pytest.mark.parametrize("question,answer,truth", [
    ("Are you open?", "We close at 8.", "We close at 6."),
    ("هل تفتحون اليوم؟", "نغلق الساعة 8.", "نغلق الساعة 6.")])
@pytest.mark.parametrize("corrected", [True, False])
async def test_own_claim(monkeypatch, name, question, answer, truth, corrected):
    from kazma_core.x_api.account_voice import unknown

    card = Subject(id="home", match=(name,), target=name, account_voice="we", side="support", account_facts=truth)
    judge = AsyncMock(return_value=SimpleNamespace(content='{"kind":"unproven","quotes":[]}'))
    monkeypatch.setattr(reply, "x_chat", judge)
    draft = AsyncMock(side_effect=[answer, truth if corrected else answer])
    monkeypatch.setattr(reply, "draft_reply", draft)
    audit = {}
    result = await reply._fitting_draft(280, subject=card, parent_text=question, knowledge_notes=truth, audit=audit)
    assert result == (truth if corrected else unknown(question))
    assert draft.await_count == 2 and audit["facts_rewritten"]
    assert not judge.called or judge.call_args.args[0] == "factual_verification"


@pytest.mark.parametrize("brand", ["Pine", "Kazma"])
@pytest.mark.parametrize("question,bad,facts", [
    ("Where are you based?", "Our home is Alder.", "We are based in Cove."),
    ("أين مقرّكم؟", "مقرّنا في الورد.", "مقرّنا في المرج.")])
async def test_verifier_requires_owner_evidence(monkeypatch, brand, question, bad, facts):
    import json

    from kazma_core.x_api.account_voice import unknown

    card = Subject(id="account", target=brand, account_voice="we", match=(brand,), account_facts=facts)
    _, grounding = await reply._account_notes((card,), question, "", question)
    assert facts in grounding.notes
    judge = AsyncMock(side_effect=[
        SimpleNamespace(content=json.dumps({"kind": "supported", "quotes": [bad]})),
        SimpleNamespace(content="{}"),
    ])
    monkeypatch.setattr(reply, "x_chat", judge)
    monkeypatch.setattr(reply, "draft_reply", AsyncMock(return_value=bad))
    audit = {}
    result = await reply._fitting_draft(280, subject=card, parent_text=question,
                                       knowledge_notes=grounding.notes, audit=audit)
    assert result == unknown(question) and audit["facts_rewritten"]
    assert judge.await_count == 2
    assert all(call.args[0] == "factual_verification" for call in judge.await_args_list)
    assert all(facts in call.args[1][1]["content"] for call in judge.await_args_list)


@pytest.mark.parametrize("brand", ["Pine", "Kazma"])
def test_cited_facts_must_still_be_confirmed(monkeypatch, brand):
    from dataclasses import replace

    from kazma_core.x_api.account_voice import fact_source
    from kazma_core.x_api.approval import evidence_binding_hold
    from tests.test_x_owner_override import _cfg

    card = Subject(id="home", target=brand, match=(brand,), account_voice="we", account_facts="In Cove. في المرج.")
    monkeypatch.setattr("kazma_core.x_api.stance.get_reply_config", lambda: _cfg(subjects=(card,)))
    source = fact_source(card.id, card.account_facts)
    claim = {"kind": "fact", "source_ids": [source["source_id"]]}
    decision = {"subject_id": "home", "checks": [{"check": "evidence", "claims": [claim]}],
                "evidence": {"sources": [source]}}
    assert not evidence_binding_hold(decision)
    card = replace(card, account_facts="In Alder. في الورد.")
    assert evidence_binding_hold(decision)
