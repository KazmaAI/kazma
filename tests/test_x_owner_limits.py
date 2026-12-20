"""Owner choices exercised through a local X transport and the publication book."""
from __future__ import annotations

import time
from dataclasses import replace

import pytest
from kazma_core.x_api.limits import capacity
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
