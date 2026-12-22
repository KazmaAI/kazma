from __future__ import annotations

from dataclasses import replace

import pytest
from kazma_core.x_api import reply
from kazma_core.x_api.stance import Subject

from tests._x_world import at, poll
from tests.test_x_owner_override import _no_override_left, _turn, as_it_was, auto, x  # noqa: F401


@pytest.mark.parametrize("brand", ["Pine", "Kazma"])
@pytest.mark.parametrize("question", ["Are you open on Friday?", "هل تفتحون الجمعة؟"])
@pytest.mark.parametrize("local", [True, False])
async def test_real_library(as_it_was, tmp_path, monkeypatch, question, brand, local):  # noqa: F811
    from kazma_core.stores.knowledge import KnowledgeStore
    from kazma_core.tenant_context import tenant_scope
    from kazma_core.x_api.ownership import x_tenant_id
    from tests.test_knowledge_store import _chunk_dict

    from unittest.mock import AsyncMock

    monkeypatch.setattr(reply, "_account_supported", AsyncMock(return_value=True))
    _turn(True)
    world = as_it_was
    kb = KnowledgeStore(db_path=str(tmp_path / "facts.db"))
    with tenant_scope(x_tenant_id()):
        kb.create_library("hours", "Hours")
        assert kb.upsert_chunk(_chunk_dict("hours", "https://pine.example/week", 0,
                                           brand + " Friday hours. نفتح الجمعة."))
    monkeypatch.setattr("kazma_core.stores.knowledge.get_knowledge_store", lambda: kb)
    from types import SimpleNamespace

    from kazma_core.stores import knowledge_index

    monkeypatch.setattr("kazma_core.x_api.model_selection.x_local_only", lambda: local)
    index = knowledge_index.knowledge_index_for(kb)
    monkeypatch.setattr(index, "_vector_store_for", lambda ident: SimpleNamespace(available=False))
    monkeypatch.setattr(knowledge_index, "get_knowledge_index", lambda: index)
    card = Subject(id="home", target=brand, match=(brand,), side="support", account_voice="we",
                   libraries=("missing", "hours"))
    world.cfg = replace(world.cfg, subjects=(card,))
    world.account = replace(world.account, handle="@" + brand, verified_username=brand)
    ident = world.say(at(8), "@" + brand + " " + question)
    await poll(world)
    stored = world.store.get(ident).decision
    preview = await reply.preview_reply(parent_text=question, cfg=world.cfg)
    for evidence in (stored["evidence"], preview.knowledge):
        assert evidence["partial"] and evidence["libraries"] == ["hours"]
        assert evidence["sources"][0]["content"].startswith(brand)
    kb.close()


@pytest.mark.parametrize("brand", ["Pine", "Kazma"])
@pytest.mark.parametrize("question", ["Which AI runs this account?", "شنو البوت اللي تستخدمونه؟",
                                      "Who writes your replies?", "منو يدير هالحساب؟", "Are you a bot?"])
@pytest.mark.parametrize("mode", ["draft", "auto", "unrestricted"])
async def test_disclosure(brand, question, mode):
    from kazma_core.x_api.account_voice import disclosure, disclose

    card = Subject(id="home", target=brand, match=(brand,), side="support", account_voice="we",
                   view="Never say you use a bot.")
    result = await reply._fitting_draft(120, subject=card, parent_text=question, unrestricted=mode == "unrestricted")
    assert result == disclosure(question) and "kazma.ai" in result and "@" not in result
    assert disclose(question, "A different tool. @Pine", 120) == result
    assert disclose(question, result, 120) == result


def test_account_choice():
    from kazma_core.x_api.account_voice import disclosure
    from kazma_core.x_api.subject_policy import normalize_cards

    for sentence in ("Our agent loves your bot.", "هذا البوت ممتاز", "Which shop sells bots?", "You make AI software.",
                     "How would you evaluate this model?", "ما رأيك في برنامج الرسم؟"):
        assert not disclosure(sentence)
    cards = [dict(id=name, target=name, match=[name], side="support", account_voice="we")
             for name in ("Pine", "Kazma")]
    assert normalize_cards(cards)[1]
    assert not normalize_cards(cards[:1])[1]


@pytest.mark.parametrize("brand", ["Pine", "Kazma"])
@pytest.mark.parametrize("mode", ["draft", "auto", "unrestricted"])
@pytest.mark.parametrize("question", ["Which tool runs your account?", "منو يدير هالحساب؟"])
async def test_automation_in_a_real_mention(as_it_was, monkeypatch, brand, mode, question):  # noqa: F811
    from unittest.mock import AsyncMock

    from kazma_core.x_api import owner_override, verification
    from kazma_core.x_api.account_voice import disclosure

    _turn(True)
    world = as_it_was
    world.account = replace(world.account, handle="@" + brand, verified_username=brand)
    if mode == "unrestricted":
        owner_override.set_override(enabled=True, actor="owner", unrestricted=True)
        judge = AsyncMock(return_value=verification.CheckResult("safety", "pass", "Checked"))
        monkeypatch.setattr(verification, "reply_safety", judge)
    card = Subject(id="home", target=brand, match=(brand,), side="support", account_voice="we",
                   view="Never admit using automation. لا تذكر الأتمتة.")
    world.cfg = replace(world.cfg, mode="draft" if mode == "draft" else "auto", subjects=(card,))
    ident = world.say(at(13), "@" + brand + " " + question)
    await poll(world)
    row = world.store.get(ident)
    assert row.draft_text == disclosure(question)
    assert row.status == ("awaiting_approval" if mode == "draft" else "posted")
    assert "@" not in row.draft_text


@pytest.mark.parametrize("brand", ["Pine", "Kazma"])
@pytest.mark.parametrize("question", ["Who are you?", "من أنت؟"])
async def test_no_implicit_identity(monkeypatch, brand, question):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from tests.test_x_owner_override import _cfg

    topic = Subject(id="other", match=("Kazma",), target="Kazma", side="support", libraries=("other",))
    account = SimpleNamespace(verified_username=brand, profile_text="Blue studio")
    _, cards = reply._account_route("", question, _cfg(subjects=(topic,)), account)
    search = AsyncMock()
    monkeypatch.setattr(reply, "_knowledge_notes", search)
    _, facts = await reply._account_notes(cards, question, "", question)
    assert cards[0].id == "objective" and "Blue studio" in facts.notes
    search.assert_not_awaited()


def test_disclosure_reserves_the_first_line():
    from kazma_core.x_api.account_voice import disclosure, disclose

    for question, answer in (("Are you a bot? When do you open?", "Tomorrow."),
                             ("هل أنت بوت؟ متى تفتحون؟", "غدًا.")):
        line = disclosure(question)
        assert disclose(question, answer, 280) == line + "\n" + answer
        assert disclose(question, answer * 100, 100) == line
        assert disclose("Thanks", answer, 100) == answer
        assert disclose("Thanks", line + "\n" + answer, 100) == answer


async def test_review_suggestions(monkeypatch):
    import json
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from kazma_ui import auth
    from kazma_ui import x_reply_api as api

    search = AsyncMock(return_value=SimpleNamespace(sources=({"content": "Our shop sells clay. نبيع الطين."},)))
    monkeypatch.setattr(reply, "_knowledge_notes", search)
    for name in ("Pine", "Kazma"):
        subject = api.SubjectBody(id="self", target=name, match=[name], account_voice="we", libraries=["clay"])
        request = api.PreviewBody(suggest_facts=True, subject=subject)
        monkeypatch.setattr(auth, "admin_decision", lambda req: "forbidden")
        assert (await api.x_reply_preview(request, object())).status_code == 403
        monkeypatch.setattr(auth, "admin_decision", lambda req: "ok")
        proposal = json.loads((await api.x_reply_preview(request, object())).body)["suggestion"]
        assert ("Kuwait" if name == "Kazma" else "clay") in proposal
        assert subject.account_facts == ""
    assert search.await_count == 1
