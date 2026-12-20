from __future__ import annotations

from unittest.mock import AsyncMock

from kazma_core.x_api import reply
from kazma_ui import x_reply_api as api

from tests.test_x_owner_override import _no_override_left, _summon, auto, x  # noqa: F401


async def test_two_reviewers(auto, monkeypatch):  # noqa: F811
    got = await _summon(auto)
    ident = got["id"]
    first = got["row"].approval_token
    assert (await reply.retry_summon(ident, approval_token=first, actor="one")).ok
    before = auto.store.get(ident)
    monkeypatch.setattr(api, "_actor", lambda _: "two")
    draft = AsyncMock()
    monkeypatch.setattr(reply, "draft_reply", draft)
    for token in (first, ""):
        response = await api.x_reply_retry(api._RetryBody(summon_id=ident, approval_token=token), None)
        assert response.status_code == 409
        assert auto.store.get(ident).approval_token == before.approval_token
    assert not draft.await_count and not auto.posted


async def test_pending(auto):  # noqa: F811
    got = await _summon(auto)
    ident = got["id"]
    assert auto.store.release(ident, approval_token=got["row"].approval_token)
    assert not (await reply.retry_summon(ident)).ok
    pending = auto.store.get(ident)
    assert (await reply.retry_summon(ident, approval_token=pending.approval_token)).ok


async def test_the_page_retries_every_state_it_offers(auto, monkeypatch):  # noqa: F811
    import json

    monkeypatch.setattr(api, "_actor", lambda _: "reviewer")
    ident = (await _summon(auto))["id"]
    for state in ("skipped", "failed", "retry_pending", "awaiting_approval"):
        if state == "skipped":
            auto.store.mark_skipped(ident, "held")
        elif state == "failed":
            auto.store.mark_failed(ident, "interrupted")
        elif state == "retry_pending":
            assert auto.store.release(ident, approval_token=auto.store.get(ident).approval_token)
        row = json.loads(api.x_reply_conversations().body)["rows"][0]
        assert row["status"] == state and row["can_retry"]
        body = api._RetryBody(summon_id=ident, approval_token=row["approval_token"])
        response = await api.x_reply_retry(body, None)
        assert response.status_code == 200 and json.loads(response.body)["draft"]
        assert (await api.x_reply_retry(body, None)).status_code == 409
    assert not auto.posted
