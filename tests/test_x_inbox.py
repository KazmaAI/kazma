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


def test_counts_ignore_paging_and_search(tmp_path, monkeypatch):
    store = _store(tmp_path, monkeypatch)
    for ident in ("1", "2", "3", "4"):
        assert store.claim(summon_id=ident, parent_id="5", target_handle="bay", summoner="salma")
        if ident in ("1", "2"):
            store.mark_awaiting(ident, draft="Reply", subject_id="")
        elif ident == "3":
            store.mark_failed(ident, "failure")
        else:
            store.mark_skipped(ident, "skipped")
    assert store.conversation_page(limit=1, query="nothing")["waiting"] == 2
    assert store.conversation_page(state="unanswered")["count"] == 2
    assert store.conversation_page(state="initial")["count"] == 2
    assert store.conversation_page(state="posted")["waiting"] == 2
    assert store.conversation_page(exact="2")["rows"][0].summon_id == "2"


def test_stale_decisions_are_conflicts():
    from kazma_core.x_api.reply import SummonResult

    for reason in ("approval already claimed or changed", "Approval revision is missing or stale.",
                   "Conversation revision changed.", "Draft revision changed."):
        outcome = "skipped" if reason.startswith("approval") else "failed"
        assert x_reply_api._review_response(SummonResult(False, outcome, reason=reason)).status_code == 409
    assert x_reply_api._review_response(SummonResult(True, "skipped", reason="operator denied")).status_code == 200


def test_review_buttons_match_the_inbox():
    from kazma_core.x_api.governance import REVIEW_ACTIONS
    from kazma_ui.i18n import TRANSLATIONS

    for name, key in (("approve", "post"), ("retry", "again"), ("deny", "deny")):
        words = TRANSLATIONS[f"x_studio.xi_{key}"]
        assert REVIEW_ACTIONS[name] == f"{words['en']} · {words['ar']}"


def test_declined_reply_speaks_both_languages():
    from kazma_core.x_api.governance import explain

    result, = explain("skipped", "operator denied", updated=1, now=2)
    assert result["code"] == "declined" and result["en"] != result["ar"]
    assert "operator" not in result["en"].lower()


def test_draft_mode_explains_the_wait_instead_of_asking_for_draft():
    from types import SimpleNamespace

    from tests.test_x_owner_override import _cfg

    account = SimpleNamespace(account_id="test", can_post=lambda: True)
    room = {key: {"next": False} for key in ("daily", "posts", "monthly", "reads", "models", "tokens")}
    for mode, expected in (("draft", "draft"), ("off", "mode")):
        cfg = _cfg(mode=mode, enabled=mode == "draft", max_replies_per_day=0)
        rows = x_reply_api._reply_holds(cfg, account, True, room)
        assert [row["key"] for row in rows if row["url"].endswith("#xr-mode")] == [
            "settings.xt.hold." + expected
        ]
