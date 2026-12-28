"""Automatic X replies at the fake transport."""
from __future__ import annotations

from dataclasses import asdict, replace

import pytest
from kazma_core.x_api import consent, governance, stance
from kazma_core.x_api.fixed_rules import broken_rule

from tests._x_world import approve, at, poll
from tests.test_settings_restore import store  # noqa: F401
from tests.test_x_owner_override import _no_override_left, _turn, auto, x  # noqa: F401
from tests.test_x_unrestricted import as_it_was, opened  # noqa: F401

@pytest.mark.parametrize(("rule", "answer"), [
    ("words", "A se\u200bcret"), ("words", "هذا وبالطبع للسِّــر"),
    ("no_links", "See exa\u200bmple.com"), ("no_links", "هنا example.kw"),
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
    match = {"words": "سر" if "هذا" in answer else "secret", "no_other_accounts": "@other"}.get(rule, "example.")
    assert all(match in value for value in (notes[-1], rec.reasons()[0]["ar"], rec.reasons()[0]["en"]))
    assert (await approve(auto, ident)).action == "posted"

@pytest.mark.parametrize("text", [
    "Node.js", "e.g.", *["https://example.com" + c for c in "؟؛»\"'"],
    "secrets أسرار", "@Sam @KazmaAI", "https://a.example.com/news", "example.com/news.org",
    "www.al-ahli.com", "https://www.al-ahli.com/news", "example.com/read_me.md", "example.com/?utm=x.com", "example.com/@sam.name", "كامل", "له", "وexample.com", "example.comفي", "_www.al-ahli.com_", "وNode.js", "الإصدار1.2.3",
])
def test_allowed(text):
    rules = dict(no_links=True, no_other_accounts=True, words=["secret", "سر", "امل", "الله"], allowed_sites=["example.com", "al-ahli.com"])
    assert not broken_rule(text, rules, recipient="@sam", own="kazmaai")

@pytest.mark.parametrize("text", [
    "_bad.org_", "bad.org-now", "bad.org.Thanks", "bad.org/https://example.com", "example.com:80@bad.org", "web.archive.org/web/2024/https://example.com/news",
    "xn--bcher-kva.de", "ｂａｄ.org", "شوف وbad.org", "(وbad.org)", "بـbad.org", "bad.orgفي", "و163.com", "و1.1.1.1", "bad.org١", "וbad.org", "ݐbad.org", "bad.orgです", "!bad.org", "bad.org--2", "go--bad.org", "وbadexample.com example.com", "main.py", "README.md", "setup.sh",
    "وَالْأَمْــل", "فالأمل", "بالامل", "كالأمل", "للأمل", "وللأمل", "وبالسر", "وكالسر", "بضمان", "والله", "192.0.2.1", "badexample.com", "https://example.com.evil.org", "http://example.com@bad.org",
])
def test_blocked(text):
    assert broken_rule(text, dict(no_links=True, words=["امل", "سر", "ضمان", "الله"], allowed_sites=["example.com"]), recipient="sam")

def test_the_record_names_the_rule(monkeypatch):
    seen = []
    monkeypatch.setattr("kazma_core.x_api.audit.log_policy_hold", lambda code, *_: seen.append(code))
    governance.record_hold(governance.REASONS["words"] + " (secret)", "transport")
    assert seen == ["words"]

async def test_unrestricted(opened):  # noqa: F811
    opened.cfg = replace(opened.cfg, fixed_rules={"words": ["Harbor"]})
    opened.say(at(10), "@KazmaAI please explain Harbor")
    await poll(opened)
    assert len(opened.posted) == 1 and "Harbor" in opened.posted[0]["text"]

@pytest.mark.parametrize("rules,count", [({}, 1), ({"no_links": False}, 1), ({"no_links": True}, 2)])
async def test_rewrite_and_live_dispatch(auto, monkeypatch, rules, count):  # noqa: F811
    _turn(True)
    auto.cfg = replace(auto.cfg, fixed_rules=rules)
    calls = []
    async def draft(**kw):
        calls.append(kw)
        return "Harbor bad.org" if len(calls) == 1 else "Harbor is open"
    monkeypatch.setattr("kazma_core.x_api.reply.draft_reply", draft)
    ident = auto.say(at(10), "@KazmaAI please explain Harbor")
    await poll(auto)
    assert len(calls) == count and len(auto.posted) == 1
    rec = auto.store.get(ident)
    assert rec.draft_text == ("Harbor bad.org" if count == 1 else "Harbor is open")
    auto.cfg = replace(auto.cfg, fixed_rules={"words": ["harbor"]})
    assert "words" in consent.dispatch_hold(rec, automatic=True)
    assert not consent.dispatch_hold(rec, automatic=False)

@pytest.mark.parametrize("rules", [{"words": "bad"}, {"no_links": 1}, {"unknown": True}])
async def test_damage(auto, rules, monkeypatch):  # noqa: F811
    _turn(True)
    calls = []
    async def writer(**kw):
        calls.append(kw)
        return "Harbor is open"
    monkeypatch.setattr("kazma_core.x_api.reply.draft_reply", writer)
    auto.cfg = replace(auto.cfg, subjects=(replace(auto.cfg.subjects[0], fixed_rules=rules),)) if "words" in rules else replace(auto.cfg, fixed_rules=rules)
    ident = auto.say(at(10), "@KazmaAI please explain Harbor")
    await poll(auto)
    assert len(calls) == 1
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
    with pytest.raises(ValueError):
        SubjectBody(id="port", fixed_rules={"words": 1})
    assert cards in restore(text.replace("ship", "two words"), store, dry_run=True)["plan"]["refused"]
    store.delete(key)
    store.delete(cards)
    restore(text, store, expect=restore(text, store, dry_run=True)["plan"]["digest"])
    cfg = stance.get_reply_config()
    assert cfg.fixed_rules == rules and cfg.subjects[0].fixed_rules == card.fixed_rules
    with pytest.raises(SettingRejected, match="true or false"):
        validate_setting(key, {"no_links": "yes"})
    for invalid in ({"words": ["a"] * 257}, {"words": ["a-b"]}, {"allowed_sites": ["https://x.com"]}):
        with pytest.raises(SettingRejected):
            validate_setting(key, invalid)
    from unittest.mock import Mock
    monkeypatch.setattr(store, "get", Mock(side_effect=OSError))
    assert stance._cs_get(key) is None and broken_rule("ok", stance._cs_get(key), recipient="sam")

@pytest.mark.parametrize("subject", [True, False])
async def test_rule_added_at_reservation(auto, monkeypatch, subject):  # noqa: F811
    from kazma_core.x_api import booking
    _turn(True)
    publish = booking.publish_x_post
    async def changed(**kwargs):
        rules = {"words": ["release"]}
        auto.cfg = (replace(auto.cfg, subjects=(replace(auto.cfg.subjects[0], fixed_rules=rules),))
                    if subject else replace(auto.cfg, fixed_rules=rules))
        return await publish(**kwargs)
    monkeypatch.setattr(booking, "publish_x_post", changed)
    ident = auto.say(at(10), "@KazmaAI please explain Harbor")
    await poll(auto)
    rec = auto.store.get(ident)
    assert not auto.posted and "words" in rec.reason
    assert rec.status == "awaiting_approval"
    assert (await approve(auto, ident)).action == "posted"

async def test_unsafe_rewrite(auto, monkeypatch):  # noqa: F811
    from tests.test_x_owner_override import _checks
    _turn(True)
    auto.cfg = replace(auto.cfg, fixed_rules={"no_links": True})
    async def writer(**kw):
        if kw.get("revision_note"):
            _checks(monkeypatch, safety="fail")
            return "Second text"
        return "First bad.org"
    monkeypatch.setattr("kazma_core.x_api.reply.draft_reply", writer)
    ident = auto.say(at(10), "@KazmaAI please explain Harbor")
    await poll(auto)
    assert not auto.posted and auto.store.get(ident).draft_text == "First bad.org"
    assert auto.store.get(ident).status == "awaiting_approval"

async def test_old_page():
    from tests._x_settings_form import form
    from kazma_ui.x_reply_api import ReplyConfigBody, x_reply_save
    import json
    cards = [dict(id=i, match=[i], side="support") for i in ("tea", "milk")]
    initial = [dict(c, fixed_rules={"words": [c["id"]]}) for c in cards]
    assert (await x_reply_save(ReplyConfigBody(**form(0, subjects=initial, fixed_rules={"no_links": True})))).status_code == 200
    old = {name: value for name, value in form(1, subjects=cards).items() if name != "fixed_rules"}
    data = json.loads((await x_reply_save(ReplyConfigBody(**old))).body)
    assert data["fixed_rules"]["no_links"]
    assert [c["fixed_rules"] for c in data["subjects"]] == [c["fixed_rules"] for c in initial]
