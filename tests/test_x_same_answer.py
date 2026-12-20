"""The one approved answer to "who runs this account" goes to everybody who asks.

Every other text goes out once in the duplicate window, because X restricts
accounts for repeated replies. That rule gave the approved answer to one person
a month, and an approval could not send it either: each edit puts the same
sentence back (2026-12-20). It now goes out by itself a few times a day, only
as a reply, and after that a person's approval sends it.
"""
from __future__ import annotations

from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from kazma_core.x_api.account_voice import AR, EN, SAME_ANSWER_A_DAY
from kazma_core.x_api.governance import REASONS
from kazma_core.x_api.publication_store import get_publication_store
from kazma_core.x_api.stance import Subject

from tests import _x_world
from tests._x_world import LEE, SAM, approve, at, poll
from tests.test_x_owner_override import _no_override_left, _turn, auto, x  # noqa: F401


@pytest.fixture
def asked(auto, monkeypatch):  # noqa: F811
    """An account that answers by itself under its owner's override, with no model to judge the line."""
    _turn(True)
    card = Subject(id="home", target="Pine", match=("Pine",), side="support", account_voice="we", allow_auto=True)
    auto.cfg = replace(auto.cfg, subjects=(card,), max_replies_per_day=50)
    auto.account = replace(auto.account, max_posts_per_day=50, duplicate_window_days=30)
    judge = AsyncMock(side_effect=AssertionError("nothing in the approved line is for a model to judge"))
    monkeypatch.setattr("kazma_core.x_api.verification.verify_candidate", judge)
    monkeypatch.setattr("kazma_core.x_api.verification.reply_safety", judge)
    return auto


def _people(monkeypatch, count: int) -> list[str]:
    ids = [str(5000 + number) for number in range(count)]
    for ident in ids:
        monkeypatch.setitem(_x_world.NAMES, ident, "person" + ident)
    return ids


@pytest.mark.parametrize("question,line", [("are you a bot?", EN), ("هل أنت بوت؟", AR)])
async def test_everyone_who_asks_gets_the_same_answer(asked, question, line):
    first = asked.say(at(10), "@KazmaAI " + question, SAM)
    second = asked.say(at(20), "@KazmaAI " + question, LEE)
    await poll(asked)
    assert [(row.status, row.reason) for row in map(asked.store.get, (first, second))] == [("posted", "")] * 2
    assert [post["text"] for post in asked.posted] == [line, line]
    assert {post["reply"]["in_reply_to_tweet_id"] for post in asked.posted} == {first, second}


async def test_past_the_daily_count_it_waits_and_an_approval_sends_it(asked, monkeypatch):
    idents = [asked.say(at(10 + number), "@KazmaAI are you a bot?", person)
              for number, person in enumerate(_people(monkeypatch, SAME_ANSWER_A_DAY + 1))]
    await poll(asked)
    rows = [asked.store.get(ident) for ident in idents]
    held = [row for row in rows if row.status == "awaiting_approval"]
    assert len(asked.posted) == SAME_ANSWER_A_DAY and len(held) == 1
    assert held[0].draft_text == EN and REASONS["same_answer_limit"] in held[0].reason
    reason, = held[0].reasons()
    assert "last 24 hours" in reason["en"] and "24" in reason["ar"]
    assert held[0].updated_at + 86300 < reason["next"] <= held[0].updated_at + 86400
    result = await approve(asked, held[0].summon_id)
    assert result.ok, result.reason
    assert [post["text"] for post in asked.posted] == [EN] * (SAME_ANSWER_A_DAY + 1)


def test_only_this_line_and_only_as_a_reply_may_repeat(x):  # noqa: F811
    from kazma_core.x_api.ownership import x_tenant_id
    from kazma_core.x_api.publication_store import PublicationPolicyError

    store = get_publication_store()

    def book(key, text, reply_to):
        import time

        return store.reserve(tenant_id=x_tenant_id(), account_id=x.account.account_id, credential_revision="1",
                             idempotency_key=key, text=text, reply_to_id=reply_to, due_at=time.time(),
                             max_day=50, max_month=500, duplicate_days=30, origin="reply")

    book("line-1", EN, "11")
    book("line-2", EN, "12")
    assert not store.duplicate_post(EN)
    book("other-1", "Thanks, friend.", "13")
    assert store.duplicate_post("Thanks, friend.")
    for key, text, reply_to in (("other-2", "Thanks, friend.", "14"), ("post", EN, "")):
        with pytest.raises(PublicationPolicyError, match="Duplicate"):
            book(key, text, reply_to)


async def test_one_budget_across_languages(asked, monkeypatch):
    ids = [asked.say(at(n+1), "@KazmaAI " + ("Are you a bot?" if n < 5 else "هل أنت بوت؟"), who)
           for n, who in enumerate(_people(monkeypatch, 10))]
    await poll(asked)
    assert len(asked.posted) == 5
    assert all(asked.store.get(i).status == "awaiting_approval" for i in ids[5:])
    assert (await approve(asked, ids[5])).ok
    assert len(asked.posted) == 6


async def test_racing_disclosures(asked, monkeypatch):
    import asyncio
    import time
    from kazma_core.x_api.ownership import x_tenant_id
    from kazma_core.x_api.publication_store import PublicationPolicyError

    people = _people(monkeypatch, 7)
    for n in range(4):
        asked.say(at(n+1), "@KazmaAI Are you a bot?", people[n])
    await poll(asked)
    store = get_publication_store()
    tenant = x_tenant_id()

    def reserve(n):
        try:
            store.reserve(tenant_id=tenant, account_id=asked.account.account_id, credential_revision="1",
                          idempotency_key=f"race-{n}", text=EN, reply_to_id=str(n), due_at=time.time(),
                          max_day=50, max_month=500, duplicate_days=30, origin="reply")
        except PublicationPolicyError as exc:
            assert REASONS["same_answer_limit"] in str(exc)
            return False
        return True

    assert sum(await asyncio.gather(*(asyncio.to_thread(reserve, n) for n in (100, 101)))) == 1
    # Force a stale preflight. The reservation must still return the reply to review.
    monkeypatch.setattr(store, "same_answer_available_at", lambda *_: 0)
    ident = asked.say(at(10), "@KazmaAI Are you a bot?", people[6])
    await poll(asked)
    assert asked.store.get(ident).status == "awaiting_approval"
    assert (await approve(asked, ident)).ok
    assert len(asked.posted) == 5


@pytest.mark.parametrize("line", [EN, AR])
def test_first_disclosure_needs_a_parent(x, line):  # noqa: F811
    import time
    from kazma_core.x_api.ownership import x_tenant_id
    from kazma_core.x_api.publication_store import PublicationPolicyError

    with pytest.raises(PublicationPolicyError, match="reply"):
        get_publication_store().reserve(tenant_id=x_tenant_id(), account_id=x.account.account_id,
                                        credential_revision="1", idempotency_key="solo", text=line,
                                        reply_to_id="", due_at=time.time(), max_day=50, max_month=500,
                                        duplicate_days=30, origin="immediate")
