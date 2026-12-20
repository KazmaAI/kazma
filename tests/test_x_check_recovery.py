from __future__ import annotations

import json
from unittest.mock import AsyncMock

from kazma_core.x_api import reply, verification
from kazma_core.x_api.notifications import _drain_store
from kazma_ui import auth, x_reply_api

from tests._x_world import at, poll
from tests.test_x_danger import REAL_JUDGE, answer
from tests.test_x_owner_override import _no_override_left, auto, x  # noqa: F401


async def test_check_outage_is_one_notice_then_rechecked(auto, monkeypatch):  # noqa: F811
    monkeypatch.setattr(verification, "_judge_source", REAL_JUDGE)
    chat = AsyncMock(side_effect=OSError())
    monkeypatch.setattr(verification, "x_chat", chat)
    deliver = AsyncMock(return_value=True)
    monkeypatch.setattr("kazma_core.observability.ops_alerts.deliver_acknowledged", deliver)
    ids = [auto.say(at(second), "@KazmaAI Harbor hello") for second in (10, 12)]
    await poll(auto)
    for ident in ids:
        row = auto.store.get(ident)
        assert row.reasons()[0]["code"] == "unchecked" and not row.danger_id
        assert not row.draft_text
    assert await _drain_store(auto.store) == 1
    assert "/x retry" in deliver.await_args.args[0] and "No danger" not in deliver.await_args.args[0]
    await reply.recheck_incoming(auto.store, before=float("inf"))
    assert not await _drain_store(auto.store)
    chat.side_effect = None
    chat.return_value = answer("no danger")
    chat.reset_mock()
    await reply.recheck_incoming(auto.store, before=float("inf"))
    assert all(auto.store.get(ident).draft_text for ident in ids)
    assert not auto.posted and chat.await_count == 2


async def test_clear_button_follows_current_admin(auto, monkeypatch):  # noqa: F811
    auto.say(at(10), "@KazmaAI Harbor suicide")
    await poll(auto)
    monkeypatch.setattr(x_reply_api, "_may_lift", lambda _: False)
    for permission in ("forbidden", "ok"):
        monkeypatch.setattr(auth, "admin_decision", lambda _, value=permission: value)
        row = json.loads(x_reply_api.x_reply_conversations(request=object()).body)["rows"][0]
        assert row["danger_id"] and row["can_clear"] is (permission == "ok")


async def test_recovery_honors_stop_without_a_model_call(auto, monkeypatch):  # noqa: F811
    monkeypatch.setattr(verification, "_judge_source", REAL_JUDGE)
    chat = AsyncMock(side_effect=OSError())
    monkeypatch.setattr(verification, "x_chat", chat)
    ident = auto.say(at(10), "@KazmaAI Harbor hello")
    await poll(auto)
    auto.say(at(20), "@KazmaAI STOP")
    await poll(auto)
    chat.reset_mock()
    await reply.recheck_incoming(auto.store, before=float("inf"))
    assert auto.store.get(ident).status == "skipped"
    assert not chat.await_count and not auto.posted
