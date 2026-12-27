"""Automatic X replies at the fake transport."""
from __future__ import annotations

from dataclasses import asdict, replace

import pytest
from kazma_core.x_api import consent, stance

from tests._x_world import approve, at, poll
from tests.test_settings_restore import store  # noqa: F401
from tests.test_x_owner_override import _no_override_left, _turn, auto, x  # noqa: F401
from tests.test_x_unrestricted import as_it_was, opened  # noqa: F401


@pytest.mark.parametrize(("rule", "answer"), [
    ("words", "A se\u200bcret"), ("words", "هذا وبالطبع للسِّــر"),
    ("no_prices", "Just K.D.\n10"), ("no_prices", "فقط ۵ دنانير"),
    ("no_links", "See exa\u200bmple.com"), ("no_links", "هنا example.kw"),
    ("no_contacts", "Mail me@example.com"), ("no_contacts", "اتصل ٩٩٩٩ ٩٩٩٩"),
    ("no_other_accounts", "Ask @other"), ("no_other_accounts", "اسأل @other"),
])
async def test_fixed(auto, monkeypatch, rule, answer):  # noqa: F811
    _turn(True)
    notes = []

    async def writer(**kwargs):
        notes.append(kwargs.get("revision_note", ""))
        return answer

    monkeypatch.setattr("kazma_core.x_api.reply.draft_reply", writer)
    rules = {rule: ["secret", "سر"] if rule == "words" else True}
    card = dict(asdict(auto.cfg.subjects[0]), fixed_rules=rules)
    auto.cfg = replace(auto.cfg, subjects=stance._parse_subjects([card]))
    ident = auto.say(at(10), "@KazmaAI please explain Harbor")
    await poll(auto)
    assert not auto.posted
    rec = auto.store.get(ident)
    assert rec.status == "awaiting_approval" and rule in rec.reason
    assert len(notes) == 2 and rule in notes[-1]
    assert rec.reasons()[0]["ar"] and rec.reasons()[0]["en"]
    assert (await approve(auto, ident)).action == "posted"


@pytest.mark.parametrize("text", [
    "2026", "5 stars", "10:30", "Free مجاني", "#Harbor", "e.g. Node.js", "2026-12-27", "27/12/2026", "سعر الدولار اليوم",
    "secrets أسرار", "@Sam @KazmaAI", "https://a.example.com/news", "example.com/news.org",
])
def test_allowed(text):
    from kazma_core.x_api.fixed_rules import broken_rule

    rules = dict(no_contacts=True, no_prices=True, no_links=True, no_other_accounts=True,
                 words=["secret", "سر"], allowed_sites=["example.com"])
    assert not broken_rule(text, rules, recipient="@sam", own="kazmaai")


@pytest.mark.parametrize("text", [
    "10KD", "٢٣ د.ك", "€۵", "USD\n5", "3.50 ريال", "£4", "5$", "100k usd", "five dollars", "خمسة دنانير", "مئة ريال", "دينارين",
    "وَالْأَمْــل", "فالأمل", "بالامل", "كالأمل", "للأمل", "وللأمل", "2026-12-27 9999 1234", "192.0.2.1", "badexample.com", "https://example.com.evil.org", "http://example.com@bad.org",
])
def test_blocked(text):
    from kazma_core.x_api.fixed_rules import broken_rule

    rules = dict(no_prices=True, no_links=True, no_contacts=True, words=["امل"], allowed_sites=["example.com"])
    assert broken_rule(text, rules, recipient="sam")


async def test_unrestricted(opened):  # noqa: F811
    opened.cfg = replace(opened.cfg, fixed_rules={"words": ["Harbor"]})
    opened.say(at(10), "@KazmaAI please explain Harbor")
    await poll(opened)
    assert len(opened.posted) == 1 and "Harbor" in opened.posted[0]["text"]


@pytest.mark.parametrize("rules,count", [({}, 1), ({"no_prices": False}, 1), ({"no_prices": True}, 2)])
async def test_rewrite_and_live_dispatch(auto, monkeypatch, rules, count):  # noqa: F811
    _turn(True)
    auto.cfg = replace(auto.cfg, fixed_rules=rules)
    calls = []

    async def draft(**kw):
        calls.append(kw)
        return "Harbor costs $3" if len(calls) == 1 else "Harbor is open"

    monkeypatch.setattr("kazma_core.x_api.reply.draft_reply", draft)
    ident = auto.say(at(10), "@KazmaAI please explain Harbor")
    await poll(auto)
    assert len(calls) == count and len(auto.posted) == 1
    rec = auto.store.get(ident)
    assert rec.draft_text == ("Harbor costs $3" if count == 1 else "Harbor is open")
    auto.cfg = replace(auto.cfg, fixed_rules={"words": ["harbor"]})
    assert "words" in consent.dispatch_hold(rec, automatic=True)
    assert not consent.dispatch_hold(rec, automatic=False)


@pytest.mark.parametrize("rules", [{"words": "bad"}, {"no_links": 1}, {"unknown": True}])
async def test_damage(auto, rules):  # noqa: F811
    _turn(True)
    auto.cfg = replace(auto.cfg, fixed_rules=rules)
    ident = auto.say(at(10), "@KazmaAI please explain Harbor")
    await poll(auto)
    assert not auto.posted and "invalid_rules" in auto.store.get(ident).reason


def test_settings(store, monkeypatch):  # noqa: F811
    from kazma_core.settings_restore import backup_text, restore
    from kazma_core.settings_validation import SettingRejected, validate_setting
    from kazma_ui.x_reply_api import ReplyConfigBody, SubjectBody

    monkeypatch.setattr("kazma_core.config_store.get_config_store", lambda: store)
    key = "connectors.x.reply.fixed_rules"
    cards = "connectors.x.reply.subjects"
    rules = {"no_links": True, "allowed_sites": ["example.com"]}
    card = SubjectBody(id="port", match=["port"], side="support", fixed_rules={"words": ["ship"]})
    body = ReplyConfigBody(subjects=[card], fixed_rules=rules)
    for name, value in [(key, body.fixed_rules), (cards, [card.model_dump(by_alias=True)])]:
        data, category = validate_setting(name, value)
        store.set(name, data, category=category)
    text = backup_text(store)
    store.delete(key)
    store.delete(cards)
    digest = restore(text, store, dry_run=True)["plan"]["digest"]
    restore(text, store, expect=digest)
    cfg = stance.get_reply_config()
    assert cfg.fixed_rules == rules and cfg.subjects[0].fixed_rules == card.fixed_rules
    with pytest.raises(SettingRejected, match="true or false"):
        validate_setting(key, {"no_prices": "yes"})


async def test_rule_added_at_reservation(auto, monkeypatch):  # noqa: F811
    from kazma_core.x_api import booking

    _turn(True)
    publish = booking.publish_x_post

    async def changed(**kwargs):
        auto.cfg = replace(auto.cfg, fixed_rules={"words": ["release"]})
        return await publish(**kwargs)

    monkeypatch.setattr(booking, "publish_x_post", changed)
    ident = auto.say(at(10), "@KazmaAI please explain Harbor")
    await poll(auto)
    rec = auto.store.get(ident)
    assert not auto.posted and "words" in rec.reason
    assert rec.status == "awaiting_approval"
    assert (await approve(auto, ident)).action == "posted"
