from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from kazma_gateway.adapters import markup
from kazma_gateway.adapters.platform_callbacks import parse_callback_data


from tests._x_world import at, poll
from tests.test_x_owner_override import _no_override_left, auto, x  # noqa: F401


@pytest.mark.parametrize("platform", ["telegram", "discord", "whatsapp", "slack"])
def test_x_buttons(platform):
    token = "a" * 64
    buttons = markup.x_reply_markup(platform, "123", token)
    assert buttons
    if platform == "telegram":
        values = [b["callback_data"] for b in buttons["inline_keyboard"][0]]
    elif platform == "discord":
        values = [b["custom_id"] for b in buttons[0]["components"]]
    elif platform == "slack":
        values = [b["value"] for b in buttons[-1]["elements"]]
    else:
        values = [b[0] for b in buttons["buttons"]]
    assert len(values) == 3
    for action, value in zip(("approve", "deny", "retry"), values):
        assert len(value.encode()) <= 64
        assert parse_callback_data(value).text == f"/x {action} 123 {token}"
        assert parse_callback_data(value[:-1]).kind == "unknown"


@pytest.mark.parametrize("action", ["approve", "deny", "retry"])
async def test_card_once(auto, monkeypatch, action):  # noqa: F811
    from kazma_gateway.agent_handler.commands import _try_x_command
    from kazma_gateway.gateway import IncomingMessage

    monkeypatch.setenv("KAZMA_GATEWAY_ADMINS", "telegram:42")
    ident = auto.say(at(10), "@KazmaAI please explain Harbor")
    await poll(auto)
    msg = IncomingMessage(platform="telegram", sender_id="telegram:42", text="/x list", context_metadata={"chat_id": 42})
    store = SimpleNamespace(get=AsyncMock(return_value={"chat_id": 42}))
    adapter = SimpleNamespace(plan_edit=AsyncMock(return_value=True))
    manager = SimpleNamespace(send=AsyncMock(return_value=True), adapters=[], adapter_named=lambda _: adapter)
    assert await _try_x_command(msg, store, manager, "gw-tg-42")
    card = manager.send.await_args_list[0].args[0]
    keys = card.context_metadata["reply_markup"]["inline_keyboard"][0]
    command = next(c for c in (parse_callback_data(b["callback_data"]).text for b in keys)
                   if c.startswith("/x " + action))
    msg.text = command
    msg.context_metadata["x_card_id"] = "7"
    msg.sender_id = "telegram:87"
    before = auto.store.get(ident).approval_token
    assert await _try_x_command(msg, store, manager, "gw-tg-87")
    assert before == auto.store.get(ident).approval_token
    msg.sender_id = "telegram:42"
    assert await _try_x_command(msg, store, manager, "gw-tg-42")
    assert adapter.plan_edit.await_count == 1
    after = auto.store.get(ident).approval_token
    assert before != after
    assert await _try_x_command(msg, store, manager, "gw-tg-42")
    assert after == auto.store.get(ident).approval_token and len(auto.posted) == int(action == "approve")


async def test_notice_carries_only_the_current_revision(auto, monkeypatch):  # noqa: F811
    from kazma_core.x_api.notifications import _drain_store
    from kazma_core.x_api.review_card import notice_markup

    ident = auto.say(at(10), "@KazmaAI please explain Harbor")
    await poll(auto)

    async def receive(message):
        button = notice_markup("telegram", message)["inline_keyboard"][0][0]
        assert parse_callback_data(button["callback_data"]).text == f"/x approve {ident} {auto.store.get(ident).approval_token}"
        return True

    monkeypatch.setattr("kazma_core.observability.ops_alerts.deliver_acknowledged", receive)
    assert await _drain_store(auto.store) == 1
    assert notice_markup("telegram", "unrelated") is None
