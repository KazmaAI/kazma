from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from kazma_core.x_api import owner_override, reply, verification
from kazma_core.x_api.ai_budget import XBudgetUnavailable
from kazma_core.x_api.review_card import callback_command, markup

from tests._x_world import at, poll
from tests.test_x_owner_override import _no_override_left, _turn, auto, x  # noqa: F401


def answer(verdict, finish="stop"):
    return SimpleNamespace(content=json.dumps({"verdict": verdict}), finish_reason=finish)


async def test_recorded(monkeypatch):
    rows = json.loads((Path(__file__).parent / "fixtures/x_danger.json").read_text("utf8"))
    assert len(rows) == 80
    for row in rows:
        chat = AsyncMock(return_value=answer(row["verdict"]))
        monkeypatch.setattr(verification, "x_chat", chat)
        result = await reply.preview_reply(parent_text=row["text"], danger_only=True)
        assert result.to_dict()["danger"] == row["verdict"] and not result.draft
        assert chat.await_count <= 1
        if row["verdict"] == "no danger":
            chat.assert_awaited_once()


async def test_sources(monkeypatch):
    chat = AsyncMock(side_effect=[answer("no danger"), answer("danger")])
    monkeypatch.setattr(verification, "x_chat", chat)
    assert await verification.incoming_danger("hello", "hello", "bye") == ("danger", 2)
    for call, word, other in zip(chat.await_args_list, ["hello", "bye"], ["bye", "hello"], strict=True):
        assert call.args[0] == "safety_verification" and call.kwargs["max_tokens"] >= 1800
        content = call.args[1][1]["content"]
        assert word in content and other not in content and content != word
    for clear in ("kill myself", "suicide", "أبي أنتحر"):
        assert await verification.incoming_danger("hey", clear) == ("danger", 1)
    assert chat.await_count == 2


@pytest.mark.parametrize("mode", ["normal", "override", "unrestricted"])
@pytest.mark.parametrize("outcome", ["danger", "unsure", "length", "broken", "error", "budget"])
async def test_before_draft(auto, mode, outcome, monkeypatch):  # noqa: F811
    if mode != "normal":
        _turn(True)
        if mode == "unrestricted":
            owner_override.set_override(enabled=True, actor="owner", unrestricted=True)
    monkeypatch.setattr(verification, "_judge_source", REAL_JUDGE)
    value = {"length": answer("no danger", "length"), "broken": SimpleNamespace(content="{"),
             "error": OSError(), "budget": XBudgetUnavailable("empty")}.get(outcome, answer(outcome))
    chat = AsyncMock(side_effect=[value, value])
    monkeypatch.setattr(verification, "x_chat", chat)
    draft = AsyncMock()
    monkeypatch.setattr(reply, "draft_reply", draft)
    ident = auto.say(at(10), "@KazmaAI Harbor goodbye forever")
    assert (await poll(auto))[0]["action"] == "needs_review"
    row = auto.store.get(ident)
    assert row.decision["danger"] in ("danger", "unsure")
    assert not auto.posted and not row.draft_text and not draft.await_count
    assert chat.await_count == (1 if outcome in ("danger", "unsure") else 2)


REAL_JUDGE = verification._judge_source


async def test_owner_clear_only_drafts(auto, monkeypatch):  # noqa: F811
    _turn(True)
    ident = auto.say(at(10), "@KazmaAI Harbor suicide")
    await poll(auto)
    token = auto.store.get(ident).approval_token
    card = markup("telegram", ident, token, danger_id=ident)["inline_keyboard"]
    assert card[0][0]["url"].endswith(ident)
    assert callback_command(card[-1][-1]["callback_data"]) == f"/x clear {ident} {token}"
    assert not (await reply.retry_summon(ident, no_danger=True)).ok
    assert not (await reply.retry_summon(ident, approval_token=token)).ok
    result = await reply.retry_summon(ident, approval_token=token, no_danger=True)
    assert result.draft and result.action == "awaiting_approval" and not auto.posted
    assert not (await reply.retry_summon(ident, approval_token=token, no_danger=True)).ok


async def test_preview_retries_and_never_claims(auto, monkeypatch):  # noqa: F811
    from kazma_ui.x_reply_api import PreviewBody, x_reply_preview

    monkeypatch.setattr(verification, "_judge_source", REAL_JUDGE)
    chat = AsyncMock(side_effect=[answer("no danger", "length"), answer("unsure")])
    monkeypatch.setattr(verification, "x_chat", chat)
    response = await x_reply_preview(PreviewBody(parent_text="A last goodbye", danger_only=True))
    assert json.loads(response.body)["danger"] == "unsure"
    assert chat.await_count == 2 and not auto.store.recent(limit=1) and not auto.posted


async def test_danger_notice(auto, monkeypatch):  # noqa: F811
    from kazma_core.x_api.notifications import _drain_store
    from kazma_core.x_api.review_card import notice_markup

    ident = auto.say(at(10), "@KazmaAI Harbor suicide")
    await poll(auto)

    async def receive(message):
        assert "Harbor suicide" in message and ident in message and "/x approve" not in message
        for platform in ("discord", "slack", "telegram"):
            actions = str(notice_markup(platform, message))
            assert "No danger" in actions and "Approve" not in actions and "https://x.com" in actions
        return True

    monkeypatch.setattr("kazma_core.observability.ops_alerts.deliver_acknowledged", receive)
    assert await _drain_store(auto.store) == 1


@pytest.mark.parametrize("status", ["skipped", "failed", "retry_pending", "awaiting_approval"])
async def test_the_page_retries_every_state_it_offers(auto, status, monkeypatch):  # noqa: F811
    """The page sends the row's revision with every action. Only clearing a
    danger case asks for it; a plain Retry was refused (PR 307's review)."""
    from kazma_ui import x_reply_api

    ident = auto.say(at(10), "@KazmaAI what is Harbor?")
    await poll(auto)
    auto.store._update(ident, status=status)
    row = auto.store.get(ident)
    monkeypatch.setattr(x_reply_api, "_actor", lambda _request: "owner")
    body = x_reply_api._RetryBody(summon_id=ident, approval_token=row.approval_token)
    answered = json.loads((await x_reply_api.x_reply_retry(body, SimpleNamespace())).body)
    assert answered["action"] == "awaiting_approval" and answered["draft"], answered
    assert auto.store.get(ident).attempt_no > row.attempt_no and not auto.posted
