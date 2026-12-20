from __future__ import annotations

import json

from kazma_core.x_api import reply_store
from kazma_ui import x_reply_api


def _store(tmp_path, monkeypatch):
    store = reply_store.XReplyStore(tmp_path / "inbox.db")
    monkeypatch.setattr(reply_store, "get_reply_store", lambda: store)
    return store


def test_writing_is_a_live_revision(tmp_path, monkeypatch):
    store = _store(tmp_path, monkeypatch)
    claim = dict(summon_id="73", parent_id="52", target_handle="bay", summoner="sami")
    assert store.claim(**claim)
    store.mark_awaiting("73", draft="Hours", subject_id="subject_missing")
    first = store.get("73")
    assert store.release("73", approval_token=first.approval_token)
    assert store.claim(**claim)
    row = json.loads(x_reply_api.x_reply_conversations().body)["rows"][0]
    assert row["writing"] and not row["can_approve"]
    store.mark_failed("73", "draft unavailable")
    row = json.loads(x_reply_api.x_reply_conversations().body)["rows"][0]
    assert not row["writing"] and row["previous_reply"] == "Hours"
    assert not row["can_approve"]
