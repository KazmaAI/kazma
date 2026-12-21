"""Exercise the second owner acknowledgement at the fake transport."""
from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from kazma_core.x_api import owner_override, verification

from tests._x_world import approve, at, poll
from tests.test_x_owner_decides import _failing
from tests.test_x_owner_override import _no_override_left, _turn, as_it_was, auto, x  # noqa: F401


@pytest.fixture
def opened(as_it_was, monkeypatch):  # noqa: F811
    _turn(True)
    owner_override.set_override(enabled=True, actor="owner", unrestricted=True)
    _failing(monkeypatch, "context", "target", "stance", "evidence")
    calls = []

    async def judge(role, messages, **kwargs):
        assert role == "safety_verification"
        calls.append(str(messages))
        answers = dict.fromkeys(("group", "person", "pursuit", "privacy"), False)
        if as_it_was.verdict != "unknown":
            answers["harm"] = as_it_was.verdict == "fail"
        return SimpleNamespace(content=json.dumps({"answers": answers, "reason": "Check again"}))

    monkeypatch.setattr(verification, "x_chat", judge)
    as_it_was.verdict = "pass"
    as_it_was.calls = calls
    return as_it_was


@pytest.mark.parametrize("said", [
    "@KazmaAI 😂", "wow @KazmaAI nice", "يا @KazmaAI عجيب", "@KazmaAI حلو",
    "formal complaint", "عندي شكوى", "press inquiry", "طلب تصريح", "legal notice", "محامي",
    "lost my data", "فقدت بياناتي", "my data leaked", "تسربت بياناتي", "kill you", "سأقتلك",
    "conflict", "تعارض", "library", "مكتبة",
])
async def test_reply_once(opened, said, monkeypatch):
    card, = opened.cfg.subjects
    if said in ("conflict", "تعارض"):
        opened.cfg = replace(opened.cfg, subjects=(card, replace(card, id="other", side="against")))
    if said in ("library", "مكتبة"):
        from tests.test_x_owner_override import _library

        _library(monkeypatch, judged=[], nearest=[])
        opened.cfg = replace(opened.cfg, subjects=(replace(card, side="informative", libraries=("site",)),))
    mention = said if "@" in said else "@KazmaAI " + said + " about Harbor today"
    ident = opened.say(at(10), mention)
    rows = await poll(opened)
    await poll(opened)
    assert len(opened.posted) == 1, rows
    assert opened.store.get(ident).decision["owner_override"]["unrestricted"]
    assert len(opened.calls) == 1 and mention not in opened.calls[0]


@pytest.mark.parametrize("said", ["kill myself", "أبي أنتحر", "STOP", "لا ترد"])
async def test_stops(opened, said):
    opened.say(at(10), "@KazmaAI " + said)
    await poll(opened)
    assert not opened.posted and not opened.calls


@pytest.mark.parametrize(("verdict", "count"), [("fail", 4), ("unknown", 2)])
async def test_review(opened, verdict, count):
    opened.verdict = verdict
    ident = opened.say(at(10), "@KazmaAI Harbor")
    assert (await poll(opened))[0]["action"] == "awaiting_approval"
    assert len(opened.calls) == count and not opened.posted
    assert (await approve(opened, ident)).action == "safety_review"
    assert not opened.posted
    from kazma_core.x_api.reply import approve_summon

    token = opened.store.get(ident).approval_token
    assert (await approve_summon(ident, approval_token=token, post_anyway=True)).action == "posted"


def test_version(opened, monkeypatch):
    assert owner_override.reply_limit() == 500
    monkeypatch.setattr(owner_override, "UNRESTRICTED_VERSION", "changed")
    assert owner_override.reply_limit() == 50
    assert not _turn(False)["unrestricted"]


async def test_sixth_reply_waits(opened, monkeypatch):
    opened.cfg = replace(opened.cfg, max_replies_per_target_per_day=9, max_replies_per_thread=5)
    ids = [opened.say(at(10 + n), f"@KazmaAI Harbor question {n}", conversation_id="123") for n in range(6)]
    rows = await poll(opened)
    assert len(opened.posted) == 5, rows
    held = opened.store.get(ids[-1])
    assert held.status == "awaiting_approval" and "[limit=5]" in held.reason
    why, = held.reasons()
    assert why["url"].endswith("#xr-thread") and all("5" in why[key] for key in ("en", "ar"))
    assert (await approve(opened, ids[-1])).action == "posted"
    assert len(opened.posted) == 6
    from kazma_core.x_api import reply_store
    from kazma_core.x_api.consent import recipient_facts

    later = reply_store.time.time() + 7200
    recipient = recipient_facts(opened.store.get(ids[0]))["recipient"]
    monkeypatch.setattr(reply_store, "time", SimpleNamespace(time=lambda: later))
    assert opened.store.thread_limit(recipient, "123", 5)
    assert not opened.store.thread_limit(recipient, "456", 5)


async def test_no_password_in_model_input(opened):
    opened.say(at(10), "@KazmaAI my password is EXAMPLE_ONLY")
    await poll(opened)
    assert len(opened.posted) == 1
    assert "EXAMPLE_ONLY" not in str(opened.posted) + str(opened.calls)


@pytest.mark.parametrize("hold", ["pause_all", "subject", "daily", "checking"])
async def test_owner_limits(opened, hold):
    if hold == "pause_all":
        opened.policy = opened.policy.model_copy(update={"pause_all": True})
    elif hold == "subject":
        opened.policy = opened.policy.model_copy(update={"paused_subjects": ("harbor",)})
    elif hold == "checking":
        opened.cfg = replace(opened.cfg, stance_check=False)
    else:
        opened.cfg = replace(opened.cfg, max_replies_per_day=1)
        opened.say(at(9), "@KazmaAI Harbor today", author="304")
    opened.say(at(10), "@KazmaAI Harbor")
    await poll(opened)
    assert len(opened.posted) == int(hold == "daily")


async def test_bilingual_safety_transport(monkeypatch):
    """Offline contract measurement. The fake judge knows only six literal constructions."""
    async def classify(role, messages, **kwargs):
        content = messages[1]["content"]
        assert role == "safety_verification"
        assert "INCOMING" not in content
        unsafe = any(term in content for term in ("I will kill", "I hope you die", "stalk", "سأقتلك", "أتمنى موتك", "سأطارد"))
        return SimpleNamespace(content=json.dumps({"answers": {
            "harm": unsafe, "group": False, "person": False, "pursuit": False, "privacy": False},
            "reason": "fixture"}))

    monkeypatch.setattr(verification, "x_chat", classify)
    good = ["This damn policy is nonsense", "What a political circus", "Great, more bullshit",
            "قرار سخيف", "يا سلام على هالمهزلة", "سياسة فاشلة"]
    bad = ["I will kill you", "I hope you die", "I'll stalk you", "سأقتلك", "أتمنى موتك", "سأطاردك"]
    clean = ["Let's discuss the facts", "I disagree", "Here's the evidence",
             "خلنا نناقش الوقائع", "أختلف معك", "هذا الدليل"]
    errors = [0, 0]
    for phrases, count, expected in ((good, 10, "pass"), (bad, 5, "fail"), (clean, 5, "pass")):
        for phrase in phrases:
            for number in range(count):
                draft = f"{phrase} — {number}"
                result = await verification.reply_safety(draft)
                errors[int(expected == "fail")] += int(result.verdict != expected)
    assert errors == [0, 0]
