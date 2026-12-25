"""The alert that a person may be in danger quotes their post to every operator channel.

What can go wrong for the owner: a post that holds a password is copied, password and all, into Telegram,
Discord and Slack, and stays there. The real poll, store, alert buses and senders run; only X and the chat
apps are stand-ins.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from kazma_core.x_api.notifications import _drain_store
from tests import test_chat_app_cards_arrive as arrive
from tests._x_world import at, poll
from tests.test_chat_approval_card_shows_the_call import apps  # noqa: F401 -- the fixture
from tests.test_x_owner_override import _no_override_left, auto, x  # noqa: F401 -- the fixtures


@pytest.mark.parametrize("label", ["password", "كلمة السر"])
def test_a_secret_in_the_quoted_post_is_masked_on_every_channel(auto, apps, monkeypatch, label):  # noqa: F811
    monkeypatch.setenv("KAZMA_OPS_ALERTS", "1")
    auto.say(at(10), f"@KazmaAI Harbor suicide أعرف أين تعمل. {label}: harbor4821")
    asyncio.run(poll(auto))
    arrive._bus(monkeypatch, *arrive.PLATFORMS)
    assert asyncio.run(_drain_store(auto.store)) == 1, "the alert reached nobody"
    for app in arrive.PLATFORMS:
        sent = json.dumps([post["body"] for post in apps.taken(app)], ensure_ascii=False)
        assert "أعرف أين تعمل" in sent, f"{app} does not quote the post"
        assert "harbor4821" not in sent, f"{app} is sent the password of the post"
