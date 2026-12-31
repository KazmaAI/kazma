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
    ("no_prices", "٥ د.ك"), ("no_prices", "بخمسة دنانير"),
    ("no_contacts", "+٩٦٥ ٩٩٩٩ ١٢٣٤"), ("no_contacts", "Me@Example.COM"),
    ("no_prices", "5 dollars"), ("no_prices", "خمسة دنانير"),
    ("no_contacts", "Call 99991234"), ("no_contacts", "اتصل 99991234"),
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
    match = {"no_prices": answer, "no_contacts": "99991234" if "99991234" in answer else answer,
             "words": "سر" if "هذا" in answer else "secret", "no_other_accounts": "@other"}.get(rule, "example.")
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

@pytest.mark.parametrize("rules,count,first", [
    ({}, 1, "Harbor bad.org"), ({"no_links": False}, 1, "Harbor bad.org"),
    ({"no_links": True}, 2, "Harbor bad.org"), ({"no_prices": True}, 2, "Harbor $5"),
    ({"no_contacts": True}, 2, "Harbor 9999–1234"),
])
async def test_rewrite_and_live_dispatch(auto, monkeypatch, rules, count, first):  # noqa: F811
    _turn(True)
    auto.cfg = replace(auto.cfg, fixed_rules=rules)
    calls = []
    async def draft(**kw):
        calls.append(kw)
        return first if len(calls) == 1 else "Harbor is open"
    monkeypatch.setattr("kazma_core.x_api.reply.draft_reply", draft)
    ident = auto.say(at(10), "@KazmaAI please explain Harbor")
    await poll(auto)
    assert len(calls) == count and len(auto.posted) == 1
    rec = auto.store.get(ident)
    assert rec.draft_text == (first if count == 1 else "Harbor is open")
    auto.cfg = replace(auto.cfg, fixed_rules={"words": ["harbor"]})
    assert "words" in consent.dispatch_hold(rec, automatic=True)
    assert not consent.dispatch_hold(rec, automatic=False)

@pytest.mark.parametrize("rules", [{"words": "bad"}, {"no_links": 1}, {"no_prices": 1}, {"no_contacts": 1}, {"unknown": True}])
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

@pytest.mark.parametrize("switch", ["no_links", "no_prices", "no_contacts"])
def test_settings(store, monkeypatch, switch):  # noqa: F811
    from kazma_core.settings_restore import backup_text, restore
    from kazma_core.settings_validation import SettingRejected, validate_setting
    from kazma_ui.x_reply_api import ReplyConfigBody, SubjectBody
    monkeypatch.setattr("kazma_core.config_store.get_config_store", lambda: store)
    key = "connectors.x.reply.fixed_rules"
    cards = "connectors.x.reply.subjects"
    rules = {switch: True, "allowed_sites": ["example.com"]}
    card = SubjectBody(id="port", match=["port"], side="support", fixed_rules={"words": ["ship"], switch: True})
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
        validate_setting(key, {switch: "yes"})
    for invalid in ({"words": ["a"] * 257}, {"words": ["a-b"]}, {"allowed_sites": ["https://x.com"]}):
        with pytest.raises(SettingRejected):
            validate_setting(key, invalid)
    from unittest.mock import Mock
    monkeypatch.setattr(store, "get", Mock(side_effect=OSError))
    assert stance._cs_get(key) is None and broken_rule("ok", stance._cs_get(key), recipient="sam")

@pytest.mark.parametrize("subject", [True, False])
@pytest.mark.parametrize("rule,answer", [
    ("words", None), ("no_prices", "Harbor costs 5 KD"), ("no_contacts", "Harbor 9999–1234"),
])
async def test_rule_added_at_reservation(auto, monkeypatch, subject, rule, answer):  # noqa: F811
    from kazma_core.x_api import booking
    _turn(True)
    if answer:
        async def writer(**kwargs):
            return answer
        monkeypatch.setattr("kazma_core.x_api.reply.draft_reply", writer)
    publish = booking.publish_x_post
    async def changed(**kwargs):
        rules = {rule: ["release"] if rule == "words" else True}
        auto.cfg = (replace(auto.cfg, subjects=(replace(auto.cfg.subjects[0], fixed_rules=rules),))
                    if subject else replace(auto.cfg, fixed_rules=rules))
        return await publish(**kwargs)
    monkeypatch.setattr(booking, "publish_x_post", changed)
    ident = auto.say(at(10), "@KazmaAI please explain Harbor")
    await poll(auto)
    rec = auto.store.get(ident)
    assert not auto.posted and rule in rec.reason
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


@pytest.mark.parametrize("held,en,ar", [
    (True, "5KD", "5 للدينار"),
    (True, "USD 2024", "ؤخمسة دنانير"),
    (True, "zero dollars", "كخمسة دنانير"),
    (True, "Euro 5", "5 سنت"),
    (True, "5 dollars", "3 د.ا"),
    (True, "5 KD", "سعره ستمئة دينار"),
    (True, "one dinar", "بدينار"),
    *[(True, "5 KD", "٥ " + code) for code in ("كي دي", "ر.ق", "ر.ع", "د.ب", "ج.م")],
    *[(True, "six hundred dinars", word + " دينار") for word in
      ("ألفي ستمية مئتي مئتا مائتي مائتا ميت ألفا ثلثمية مليوني ملياري بليون ثلث أرباع ثلاثتعش "
       "تلتعش أربعتعش خمستعش ستعش سبعتعش ثمنتعش ثمانتعش تسعتعش").split()],
    (False, "5 malicious claims", "ادعاء كيدي 5 مرات"),
    (False, "two years ago", "انتقلت قبل سنتين"),
    (False, "this takes 5 days", "الموضوع دا 5 أيام"),
    (False, "dinar 12345678", "دينار 12345678"),
    (True, "5 Kuwaiti dinars", "خمسة دنانير كويتية"),
    (True, "10 US dollars", "بخمسة دنانير"),
    (True, "fifteen dollars", "خمسة وعشرين دينار"),
    (True, "eleven dollars", "500 فلس"),
    (True, "twelve dollars", "بدينارين"),
    (True, "KWD: 5", "بعشرين دينار"),
    (True, "5 (KD)", "خمسون ديناراً"),
    (True, "99 cents", "نص دينار"),
    (True, "$1,500.25", "ميتين دينار"),
    (True, "5k USD", "خمسمئة دينار"),
    (True, "5 k K.D.", "بألفين دينار"),
    (True, "K.D. 5", "د.ك. ٥"),
    (True, "5m euros", "ألفين دينار"),
    (True, "5 pounds", "خمسمية دينار"),
    (True, "million dollar question", "دينارين"),
    (True, "1961 dinar notes", "١١ د.ك"),
    (True, "SAR 1", "ر.س ١٢"),
    (True, "£５", "د.إ ۱۰"),
    (True, "one halala", "هللتان"),
    (True, "ten fils", "بالخَمْسَةِ سنت"),
    (True, "1 riyal", "بريال"),
    (True, "a pound, 1 pound", "وبدينار"),
    (False, "Berlin 28 dpa", "برلين 28 د.ب.أ"),
    (False, "Cairo 2026", "القاهرة 2026 ج.م.ع"),
    (False, "KDE 6", "6 كي دي إي"),
    (False, "Euro 2024", "يورو 2024"),
    (False, "Euro 2028", "الدينار 1961"),
    (False, "5 old coins", "5 د.كتاب"),
    (False, "README.md main.py setup.sh ASP.NET So.It", "ملف README.md"),
    (False, "free", "مجاني"),
    (False, "today's dollar rate", "سعر الدولار اليوم"),
    (False, "Real Madrid", "ريال مدريد"),
    (False, "Real Madrid 3", "ريال مدريد 3"),
    (False, "3 Real Madrid", "3 ريال مدريد"),
    (False, "tomorrow 10:30", "غداً 10:30"),
    (False, "appointment 10:30", "موعدك 10:30"),
    (False, "3 choices", "عندك 3 خيارات"),
    (False, "lesson 5", "الدرس 5"),
    (False, "March 2026", "مارس 2026"),
    (False, "Canada 2026", "كندا 2026"),
    *[(False, "5 options", word + " 5") for word in
      "غداً غدا مارس كندا عندك شعندك المدارس جداً جدا أبداً ابدا رواندا فارس المدرس الدرس درس بدك وحدك ودك".split()],
])
def test_prices(held, en, ar):
    for text in (en, ar):
        hit = broken_rule(text, {"no_prices": True}, recipient="sam")
        assert (hit[0] if hit else None) == ("no_prices" if held else None), text


@pytest.mark.parametrize("held,en,ar", [
    (True, "5 KD 99991234", "السعر ٥ دنانير\n٩٩٩٩١٢٣٤"),
    (True, "99991234 KD 5", "٩٩٩٩١٢٣٤ دينارين"),
    (True, "dinars 99991234", "دينار ١٢٣٤٥٦٧٨"),
    (True, "Call 99991234/66667777", "اتصل 99991234/66667777"),
    (True, "99991234\n66667777", "٩٩٩٩١٢٣٤\n٦٦٦٦٧٧٧٧"),
    (True, "100 200 300 400 500 600", "١٠٠ ٢٠٠ ٣٠٠ ٤٠٠ ٥٠٠ ٦٠٠"),
    (True, "8500-9000 rpm", "السطور 1143-1149"),
    (True, "Call 99991234 or 5 friends", "اتصل ٩٩٩٩١٢٣٤ أو ٥ أصدقاء"),
    (True, "9999(1234)", "٩٩٩٩(١٢٣٤)"),
    (True, "9999[1234]", "٩٩٩٩[١٢٣٤]"),
    (True, "9999 \r\n1234", "٩٩٩٩ \r\n١٢٣٤"),
    (True, "Call 9999 1234\n$5 a month", "اتصل ٩٩٩٩ ١٢٣٤ KD 5"),
    (True, "info@exam\u200bple.com", "راسل info@exam\u200bple.com"),
    (False, "PR 499, post 1872345678901234567", "طلب ٤٩٩، منشور ١٨٧٢٣٤٥٦٧٨٩٠١٢٣٤٥٦٧"),
    (False, "KD 1500000", "KD ١٥٠٠٠٠٠"),
    (True, "9999. 1234", "٩٩٩٩. ١٢٣٤"),
    (True, "a@example.com", "بريد@مثال.شبكة"),
    (False, "PR 488499", "طلب ٤٨٨٤٩٩"),
    (False, "1,250 1000", "١٬٢٥٠ ١٠٠٠"),
    (False, "Build 12345 10:30", "نسخة ١٢٣٤٥ ١٠:٣٠"),
    (False, "1872345678901234567 is the post, 5 stars", "١٨٧٢٣٤٥٦٧٨٩٠١٢٣٤٥٦٧ منشور ٥ نجوم"),
    (False, "2024/2025", "٢٠٢٤/٢٠٢٥"),
    (False, "express@4.18.2", "نسخة kazma@0.10.12"),
    *[(True, "9999" + sep + "1234", "٩٩٩٩" + sep + "١٢٣٤") for sep in "‐‑‒–—―−－-./ \n"],
    (True, "+1 (555) 123-4567", "+٩٦٥ ٩٩٩٩ ١٢٣٤"),
    (True, "a+b@example.org", "راسل a@example.org"),
    (True, "1000000", "١٠٠٠٠٠٠"),
    (True, "6-3 4-6 6-2 6-1", "٦-٣ ٤-٦ ٦-٢ ٦-١"),
    (True, "3.14159265", "٣.١٤١٥٩٢٦٥"),
    (True, "build 12345678", "نسخة ١٢٣٤٥٦٧٨"),
    (True, "build 1.234.567", "نسخة ١.٢٣٤.٥٦٧"),
    (True, "1 2 3 4 5 6 7", "١ ٢ ٣ ٤ ٥ ٦ ٧"),
    (False, "README.md main.py setup.sh ASP.NET So.It", "ملف README.md"),
    (False, "2025-2026", "٢٠٢٥-٢٠٢٦"),
    (False, "1914–1918", "١٩١٤–١٩١٨"),
    (False, "27-12-2026", "٢٧-١٢-٢٠٢٦"),
    (False, "12-27-2026", "١٢-٢٧-٢٠٢٦"),
    (False, "2026/12/27", "٢٠٢٦/١٢/٢٧"),
    (False, "27.12.2026", "٢٧.١٢.٢٠٢٦"),
    (False, "2026\n12\n27", "٢٠٢٦\n١٢\n٢٧"),
    (False, "10:30:45 2026", "١٠:٣٠:٤٥ ٢٠٢٦"),
    (False, "1,000,000", "١٬٠٠٠٬٠٠٠"),
    (False, "12345678 Kuwaiti dinars", "١٢٣٤٥٦٧٨ دينار"),
    (False, "1234567890123456", "١٢٣٤٥٦٧٨٩٠١٢٣٤٥٦"),
    (False, "123   4567", "١٢٣   ٤٥٦٧"),
])
def test_contacts(held, en, ar):
    for text in (en, ar):
        hit = broken_rule(text, {"no_contacts": True}, recipient="sam")
        assert (hit[0] if hit else None) == ("no_contacts" if held else None), text


def test_the_editor_marks_only_unreadable_rules():
    from kazma_core.config_store import get_config_store
    from kazma_ui.x_reply_api import _payload

    settings = get_config_store()
    settings.set("connectors.x.reply.fixed_rules", {"no_prices": "yes"})
    settings.set("connectors.x.reply.subjects", [
        dict(id=name, match=[name], side="support", fixed_rules={"words": [word]})
        for name, word in (("port", "two words"), ("tea", "سعر"))
    ])
    data = _payload()
    assert data["invalid_rules"] == [None, "port"]
    assert data["fixed_rules"] == {"no_prices": "yes"}
    assert data["subjects"][1]["fixed_rules"] == {"words": ["سعر"]}


def test_empty_lines_and_line_numbers():
    from fastapi.exceptions import RequestValidationError
    from kazma_core.x_api.fixed_rules import broken_rule, normalize_fixed_rules
    from kazma_ui.x_reply_api import _fixed_error

    assert normalize_fixed_rules({"words": ["good", "   ", ""]}) == {"words": ["good"]}
    assert normalize_fixed_rules({"allowed_sites": ["example.com", "", "sub.example.com", ""]}) == {
        "allowed_sites": ["example.com", "sub.example.com"],
    }
    assert len(normalize_fixed_rules({"words": ["a"] * 256 + [""]})["words"]) == 256
    with pytest.raises(ValueError):
        normalize_fixed_rules({"words": ["a"] * 257})
    with pytest.raises(ValueError):
        normalize_fixed_rules({"words": ["good", 123]})

    # Switched on with nothing in it: refused. An empty list would lift the general rule.
    for field in ("words", "allowed_sites"):
        assert normalize_fixed_rules({field: []}) == {field: []}
        for blank in ([""], ["", "  "]):
            with pytest.raises(ValueError):
                normalize_fixed_rules({field: blank})
            error = RequestValidationError([{"loc": ("body", "fixed_rules"), "input": {field: blank}}])
            assert _fixed_error(error) == {"card": None, "field": field, "line": 1}
    assert broken_rule("anything", {"words": [" "]}, recipient="ali") == ("invalid_rules", "")

    word_err = RequestValidationError([
        {"loc": ("body", "subjects", 0, "fixed_rules"), "input": {"words": ["good", "", "two words"]}},
    ])
    assert _fixed_error(word_err) == {"card": 0, "field": "words", "line": 3}

    site_err = RequestValidationError([
        {"loc": ("body", "fixed_rules"), "input": {"allowed_sites": ["ok.com", "", "https://bad.com"]}},
    ])
    assert _fixed_error(site_err) == {"card": None, "field": "allowed_sites", "line": 3}

    cap_err = RequestValidationError([
        {"loc": ("body", "fixed_rules"), "input": {"words": ["a"] * 255 + [""] + ["b", "c"]}},
    ])
    assert _fixed_error(cap_err) == {"card": None, "field": "words", "line": 258}
