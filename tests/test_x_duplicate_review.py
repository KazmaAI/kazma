from __future__ import annotations

import json
from dataclasses import replace

import pytest
from kazma_core.x_api.reply import approve_summon
from kazma_ui.x_reply_api import x_reply_conversations

from tests._x_world import approve, at, poll
from tests.test_x_owner_override import _no_override_left, _turn, auto, x  # noqa: F401


@pytest.mark.parametrize("override", [True, False])
async def test_duplicate_before_approval(auto, monkeypatch, override, tmp_path):  # noqa: F811
    async def draft(**kwargs):
        return ("Fresh wording " if kwargs.get("revision_note") else "First wording ") + tmp_path.name

    monkeypatch.setattr("kazma_core.x_api.reply.draft_reply", draft)
    _turn(True)
    first = auto.say(at(10), "@KazmaAI explain Harbor")
    await poll(auto)
    if not override:
        _turn(False)
        auto.cfg = replace(auto.cfg, mode="draft")
    second = auto.say(at(12), "@KazmaAI explain Harbor again")
    await poll(auto)
    if not override:
        cards = json.loads(x_reply_conversations(None).body)["rows"]
        card = next(c for c in cards if c["summon_id"] == second)
        assert card["duplicate_url"].endswith("/" + auto.store.get(first).tweet_id)
        assert not (await approve(auto, second)).ok
        result = await approve_summon(second, approval_token=card["approval_token"], edited="Edited " + tmp_path.name)
        assert result.action == "posted", result
    assert len(auto.posted) == 2 and auto.posted[0]["text"] != auto.posted[1]["text"]
