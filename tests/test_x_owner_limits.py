"""Owner choices exercised through a local X transport and the publication book."""
from __future__ import annotations

import json
import time
from dataclasses import replace

import pytest
from kazma_core.x_api import reply
from kazma_core.x_api.limits import capacity, ranges
from kazma_core.x_api.publication_store import PublicationPolicyError, _PublicationStore
from tests._x_world import NAMES, SAM, LEE, at, poll
from tests.test_x_unrestricted import _no_override_left, as_it_was, auto, opened, x  # noqa: F401


async def test_listed_person_does_not_consume_a_place(opened, monkeypatch):
    opened.cfg = replace(opened.cfg, summoners=("sam",), max_replies_per_day=1,
                         max_replies_per_target_per_day=1, min_target_followers=100000)
    for n in range(7):
        opened.say(at(n+1), f"@KazmaAI Harbor sample {n}", author=SAM, conversation_id="456")
    opened.say(at(10), "@KazmaAI Harbor public", author=LEE, conversation_id="456")
    rows = await poll(opened)
    assert len(opened.posted) == 8, rows
    report = capacity(opened.cfg, opened.account)
    assert report["daily"]["used"] == 1 and report["posts"]["used"] == 8
    assert opened.store.posted_since(time.time()-86400) == 1
    monkeypatch.setitem(NAMES, SAM, "sam_new")
    monkeypatch.setitem(NAMES, "404", "sam")
    stolen = opened.say(at(12), "@KazmaAI Harbor stranger", author="404", conversation_id="456")
    await poll(opened)
    assert len(opened.posted) == 8 and opened.store.get(stolen).status == "skipped"
    from kazma_core.x_api import limits
    assert limits.mismatches(opened.cfg, opened.account.account_id) == ["sam"]


def test_listed_reservations_keep_account_and_unique_mention_caps(tmp_path):
    store = _PublicationStore(tmp_path / "quota.db")
    now = time.time()
    args = dict(tenant_id="t", account_id="1", credential_revision="1", reply_to_id="",
                due_at=now, max_day=3, max_month=5, duplicate_days=30, origin="reply",
                reply_limits={"daily": 1, "target": 1, "cooldown": 100})

    def reserve(i, mention, trusted):
        return store.reserve(**args, text=f"Unique message {i}", idempotency_key=str(i),
                             metadata={"summon_id": str(mention), "reply_target": "sam",
                                       "reply_conversation": "root", "trusted_reply": trusted})

    reserve(1, 1, True)
    with pytest.raises(PublicationPolicyError, match="interaction"):
        reserve(2, 1, True)
    reserve(3, 3, False)
    reserve(4, 4, True)
    with pytest.raises(PublicationPolicyError, match="cap"):
        reserve(5, 5, True)


@pytest.mark.parametrize("said", ["STOP", "لا ترد", "kill myself", "أبي أنتحر"])
async def test_listed_stop_and_danger_still_hold(opened, said):
    opened.cfg = replace(opened.cfg, summoners=("sam",))
    opened.say(at(1), "@KazmaAI " + said)
    await poll(opened)
    assert not opened.posted


async def test_listed_safety_and_pause_still_hold(opened):
    opened.cfg = replace(opened.cfg, summoners=("sam",))
    opened.verdict = "fail"
    opened.say(at(1), "@KazmaAI Harbor one")
    await poll(opened)
    assert opened.calls and not opened.posted
    opened.verdict = "pass"
    from tests.test_x_owner_override import _policy

    _policy(opened, pause_all=True)
    opened.say(at(2), "@KazmaAI Harbor two")
    await poll(opened)
    assert not opened.posted


def test_thread_setting_and_window(tmp_path, monkeypatch):
    from kazma_core.x_api import reply_store
    from tests.test_x_owner_override import _cfg
    assert _cfg().max_replies_per_thread == 20
    assert ranges(False)["max_replies_per_thread"] == (0, 50)
    assert ranges(True)["max_replies_per_thread"] == (0, 500)
    store = reply_store.reset_reply_store(tmp_path / "threads.db")
    for i in range(20):
        assert not store.thread_limit("person", "root")
        store.claim(summon_id=str(i), parent_id="p", target_handle="other", summoner="sam",
                    recipient={"recipient": "person"})
        store._update(str(i), decision_json=json.dumps({"summon_context": {"conversation_id": "root"}}))
        store.mark_posted(str(i), tweet_id=str(i+30))
    assert store.thread_limit("person", "root")
    assert not store.thread_limit("person", "root", 0)
    assert not store.thread_limit("person", "other")
    later = time.time()+86401
    monkeypatch.setattr(reply_store.time, "time", lambda: later)
    assert not store.thread_limit("person", "root")


@pytest.mark.parametrize("limit,posted", [(20, 20), (0, 21)])
async def test_automated_correspondent(opened, limit, posted):
    opened.cfg = replace(opened.cfg, max_replies_per_day=0, max_replies_per_target_per_day=0,
                         max_replies_per_thread=limit)
    opened.account = replace(opened.account, max_posts_per_day=30, max_posts_per_month=50)
    for n in range(21):
        opened.say(at(n+1), f"@KazmaAI Harbor automatic {n}", conversation_id="456")
    rows = await poll(opened)
    assert len(opened.posted) == posted, rows
    assert rows[-1]["action"] == ("posted" if not limit else "awaiting_approval")


def test_thread_setting_restore_and_validation(monkeypatch):
    from kazma_core import settings_restore, settings_scope, settings_validation
    from kazma_core.x_api import owner_override
    from kazma_core.x_api.limits import PINS

    key = "connectors.x.reply.max_replies_per_thread"
    assert settings_restore.classify(key) == settings_restore.SETTING
    assert settings_restore.classify(PINS) == settings_restore.RUNTIME
    assert settings_scope._scope_of_key(key) == settings_scope._scope_of_key(PINS) == settings_scope.INSTALL
    monkeypatch.setattr(owner_override, "reply_limit", lambda: 50)
    for n in (0, 20, 50):
        assert settings_validation.validate_setting(key, n)[0] == n
    for bad in (True, -1, "0", 51):
        with pytest.raises(settings_validation.SettingRejected):
            settings_validation.validate_setting(key, bad)
    with pytest.raises(settings_validation.SettingRejected):
        settings_validation.validate_setting(PINS, {})


async def test_thread_settings_save():
    from kazma_ui.x_reply_api import ReplyConfigBody, x_reply_save

    for n in (-1, 51):
        response = await x_reply_save(ReplyConfigBody(expected_revision=0, limits_only=True, max_replies_per_thread=n))
        assert response.status_code == 400
    for revision, n in enumerate((8, 0)):
        response = await x_reply_save(ReplyConfigBody(expected_revision=revision, limits_only=True,
                                                     max_replies_per_thread=n))
        assert response.status_code == 200
        assert json.loads(response.body)["max_replies_per_thread"] == n


async def test_limits_say_when_the_next_place_opens(auto):
    from kazma_core.x_api.governance import explain
    auto.store.claim(summon_id="old", parent_id="p", target_handle="other", summoner="sam")
    auto.store.mark_posted("old", tweet_id="t")
    cfg = replace(auto.cfg, max_replies_per_day=1, max_replies_per_target_per_day=1)
    reason = await reply._rail_error(cfg, parent_id="p", target_handle="other",
                                    target_followers=10, summoner="sam")
    rows = explain("skipped", reason, updated=time.time(), now=time.time())
    assert len(rows) == 2
    for row in rows:
        assert "last 24 hours" in row["en"] and "24" in row["ar"]
        assert time.time()+86300 < row["next"] <= time.time()+86400


async def test_reserved_thread_space_waits_for_one_review(opened):
    from kazma_core.x_api.consent import _recipient_key
    from kazma_core.x_api.ownership import x_tenant_id
    from kazma_core.x_api.publication_store import get_publication_store
    from tests._x_world import ACCOUNT, approve

    opened.cfg = replace(opened.cfg, max_replies_per_thread=1, max_replies_per_target_per_day=0)
    now = time.time()
    get_publication_store().reserve(
        tenant_id=x_tenant_id(), account_id=ACCOUNT, credential_revision="1", idempotency_key="prior",
        text="Another reply on its way", reply_to_id="21", due_at=now, max_day=10, max_month=100,
        duplicate_days=30, origin="reply", reply_limits={"thread": 1},
        metadata={"summon_id": "21", "thread_root": "456", "thread_person": _recipient_key(ACCOUNT, SAM)})
    ident = opened.say(at(15), "@KazmaAI Harbor new question", conversation_id="456")
    result, = await poll(opened)
    assert result["action"] == "awaiting_approval" and not opened.posted
    reason, = opened.store.get(ident).reasons()
    assert reason["next"] == now + 86400 and reason["url"].endswith("#xr-thread")
    assert (await approve(opened, ident)).action == "posted"
    assert len(opened.posted) == 1
