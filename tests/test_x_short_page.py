from __future__ import annotations

from dataclasses import replace

import pytest

from tests._x_world import at, poll, suppressed
from tests.test_x_owner_override import _no_override_left, _turn, as_it_was, auto, x  # noqa: F401


@pytest.mark.parametrize("older", ["", "hello", "STOP"])
async def test_short_page_token(as_it_was, monkeypatch, older, tmp_path):  # noqa: F811
    from kazma_core.x_api import ledger

    # Backfill must see only this page sequence, even when cases reuse the same words.
    monkeypatch.setattr(ledger, "_ledger", ledger.XPostLedger(tmp_path / "posts.db"))
    world = as_it_was
    _turn(True)
    world.cfg = replace(world.cfg, max_replies_per_target_per_day=9)
    original = world._page
    ident = world.say(at(10), "@KazmaAI what now?")

    def page(query):
        result = original(query)
        if query.get("pagination_token"):
            result["data"] = [{"id": at(9), "text": "@KazmaAI " + older, "author_id": world.mentions[0]["author_id"]}] if older else []
        else:
            result["meta"]["next_token"] = "1"
        return result

    monkeypatch.setattr(world, "_page", page)
    await poll(world)
    await poll(world, ignore_cursor=True)
    await poll(world, ignore_cursor=True)
    row = world.store.get(ident)
    if older == "STOP":
        assert suppressed(world) and row is None
    else:
        assert row.status == "posted", row.reason
    assert len(world.posted) == {"STOP": 0, "hello": 2, "": 1}[older]


async def test_waiting_always_says_why(auto):  # noqa: F811
    auto.cfg = replace(auto.cfg, mode="draft")
    ident = auto.say(at(10), "@KazmaAI please explain Harbor")
    await poll(auto)
    row = auto.store.get(ident)
    assert row.reason and row.reason == row.decision["auto_hold"]


def test_all_awaiting_writes_have_a_reason(x):  # noqa: F811
    from kazma_core.x_api.governance import REASONS

    for given in ("", "   ", "manual hold"):
        ident = str(len(given))
        assert x.store.claim(summon_id=ident, parent_id=ident, summoner="sam", target_handle="sam")
        x.store.mark_awaiting(ident, draft="candidate", subject_id="", reason=given)
        row = x.store.get(ident)
        assert row.reason == row.decision["auto_hold"] == (given.strip() or REASONS["draft_mode"])
