"""The sentence chooses the reply and both kinds of approval card."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest
from kazma_core.language_lock import detect_user_language, language_by_words
from kazma_core.safety.card_notes import card_language
from kazma_core.safety.outside_text_fetch import outside_text_scope
from kazma_core.swarm import bus, shared_approvals
from kazma_core.swarm.safety import SafetyMiddleware
from kazma_gateway.adapters.callback_store import decode_callback_data
from kazma_ui.i18n import t

from tests import test_chat_app_cards_arrive as chat
from tests.test_chat_app_approval_words import _buttons, _card, _prompt
from tests.test_paired_languages import _budget_reply

apps = chat.apps
READ = "اقرأ quarterly_financial_report_2027.docx"

# Sentence, lock on main (2027-01-02), expected lock, expected word vote.
SENTENCES = [
    (READ, "en", "ar", "ar"),
    ("لخص https://example.com/a/very/long/path", "en", "ar", "ar"),
    ("شغل `npm run build:production`", "en", "ar", "ar"),
    ("اشرح\n```python\nprint('hello world')\n```", "en", "ar", "ar"),
    ("راجع /home/project/archive", "en", "ar", "ar"),
    ("شوف C:\\reports\\quarterly", "en", "ar", "ar"),
    ("راسل accounts@example.org", "en", "ar", "ar"),
    ("كلم @customerSupport", "en", "ar", "ar"),
    ("احذف customer_records", "en", "ar", "ar"),
    ("افتح release2candidate", "en", "ar", "ar"),
    ("اقرأ annualreport.pdf", "en", "ar", "ar"),
    ("دزلي sales.xlsx وملف orders.csv", "en", "ar", "ar"),
    ("وش معنى `git push` بالضبط؟", "ar", "ar", "ar"),
    ("افتح «Quarterly Financial Report.docx»", "en", "ar", "ar"),
    ("قارن alpha.txt beta.txt customer_id v4beta x/y a\\b", "en", "ar", "ar"),
    ("قارن @analyst وراسل support@example.com", "en", "ar", "ar"),
    ("شوف \"C:\\Program Files\\Quarterly Report.docx\"", "en", "ar", "ar"),
    ("افتح report.xlsx الآن.", "en", "ar", "ar"),
    ("حلّل\n~~~sql\nSELECT name FROM customers\n~~~", "en", "ar", "ar"),
    ("اقرأ هذا التقرير", "ar", "ar", "ar"),
    ("هل يمكنك شرح GitHub؟", "ar", "ar", "ar"),
    ("أرسل الملخص إلى Alice", "ar", "ar", "ar"),
    ("هل لدى Microsoft تحديث جديد؟", "ar", "ar", "ar"),
    ("ما رأيك في تطبيق Telegram؟", "ar", "ar", "ar"),
    ("أين أجد إعدادات Slack؟", "ar", "ar", "ar"),
    ("اتصل بصديقي David", "ar", "ar", "ar"),
    ("متى سيصل Robert إلى المكتب؟", "ar", "ar", "ar"),
    ("وش رايك في Google؟", "ar", "ar", "ar"),
    ("شلون أفتح Discord؟", "ar", "ar", "ar"),
    ("وين ألقى تطبيق Zoom؟", "ar", "ar", "ar"),
    ("أبي أكلم Sarah باجر", "ar", "ar", "ar"),
    ("شخبار مشروع OpenAI؟", "ar", "ar", "ar"),
    ("عطني ملخص عن Android", "ar", "ar", "ar"),
    ("متى يداوم John اليوم؟", "ar", "ar", "ar"),
    ("دز التقرير حق Dana", "ar", "ar", "ar"),
    ("وينه الملف اللي أمس؟", "ar", "ar", "ar"),
    ("Open التقرير_المالي_السنوي.pdf", "ar", "en", "en"),
    ("Open جدول.xlsx، please.", "en", "en", "en"),
    ("Review @محاسب and مستندات/الأرشيف.", "ar", "en", "en"),
    ("Read `جهز لي التقرير`", "ar", "en", "en"),
    ("Ask علي about the meeting.", "en", "en", "en"),
    ("Please call عبدالرحمن today.", "en", "en", "en"),
    ("Where did سارة put the report?", "en", "en", "en"),
    ("Tell نورة the news", "en", "en", "en"),
    ("Can حسن read this?", "en", "en", "en"),
    ("Send the file to ريم", "en", "en", "en"),
    ("Is فاطمة available tomorrow?", "en", "en", "en"),
    ("Please thank يوسف", "en", "en", "en"),
    ("What did بدر say?", "en", "en", "en"),
    ("Show me Dana's notes.", "en", "en", "en"),
    ("Open the report.", "en", "en", "en"),
    ("Read this file for مريم please.", "en", "en", "en"),
    ("show my drafts المسودات كلها", "mixed", "mixed", "en"),
    ("read this اقرأ هذا", "mixed", "mixed", "ar"),
    ("وين الملف find file", "mixed", "mixed", "ar"),
    ("check it شوف هذا", "mixed", "mixed", "ar"),
    ("show my drafts المسودات كلها quarterly_report.pdf", "en", "mixed", "en"),
    ("report.docx", "en", "en", "en"),
    ("تقرير.pdf", "ar", "ar", "ar"),
    ("@customerSupport", "en", "en", ""),
    ("https://example.org/hello", "en", "en", ""),
    ("`npm run build`", "en", "en", "en"),
    ("👍 123", "unknown", "unknown", ""),
    ("", "unknown", "unknown", ""),
    ("I'm checking src/app.py because it's أرامكو", "en", "en", "en"),
    ("أصلح `هذا:\n```\nerror connecting to database server timeout\n```", "en", "ar", "ar"),
    ("```\nمرحبا بك يا صديقي العزيز\n````\nWhy did this fail?", "ar", "en", "en"),
]


def test_the_sentence_outvotes_the_objects_it_names():
    assert len(SENTENCES) >= 40
    errors = []
    for text, before, expected, vote in SENTENCES:
        got = detect_user_language(text), language_by_words(text)
        if got != (expected, vote):
            errors.append((text, before, got, (expected, vote)))
    assert not errors, errors


def test_the_ordinary_card_answers_the_sentence():
    out = _prompt(_card(card_language(READ), args={"path": READ.split()[1]}))
    assert out["text"].startswith(t("gateway.hitl.approval_required", "ar"))
    assert _buttons(out["markup"])[:2] == ["✅ موافقة", "❌ رفض"]


def test_the_budget_warning_answers_the_sentence():
    from kazma_core.agent.turn_token_budget import stop_text

    assert _budget_reply(READ) == _budget_reply("اقرأ هذا التقرير") != _budget_reply("Read this report")
    assert stop_text(READ, 12345, 12000).startswith("⚠️ توقفت قبل أن أنتهي")


@pytest.mark.parametrize("platform", chat.PLATFORMS)
@pytest.mark.parametrize("lang, text", [("ar", READ), ("en", "Read the report")])
@pytest.mark.parametrize("bound", [True, False], ids=["worker", "description"])
def test_worker_card_words_and_actions(apps, monkeypatch, platform, lang, text, bound):
    adapter = chat._bus(monkeypatch, platform)[platform]
    wait = AsyncMock(return_value=False)
    monkeypatch.setattr(shared_approvals, "await_card", wait)
    monkeypatch.setenv("KAZMA_PUBLIC_URL", "https://kazma.example/")
    if bound:
        with outside_text_scope(text):
            assert not asyncio.run(SafetyMiddleware()._ask_the_bus(
                bus.get_message_bus(), "file_write", "{}", None, "task", "w", 37))
    else:
        request = bus.ApprovalRequest("w", text, "path: a", "card-1", "https://kazma.example/")
        assert not asyncio.run(adapter.request_approval(request, timeout=37))
    (posted,) = apps.taken(platform)
    body = posted["body"]
    labels = chat.labelled(platform, body)
    ident = wait.await_args.args[0] if bound else "card-1"
    ids = [f"swarm_approve_{ident}", f"swarm_reject_{ident}"]
    assert [decode_callback_data(v) for v in labels.values()] == ids
    if platform == "slack":
        assert [b["action_id"] for b in body["blocks"][-1]["elements"]] == ids
    assert [s.lstrip("👍👎 ") for s in labels] == [t("gateway.hitl.btn_approve", lang), t("gateway.hitl.btn_deny", lang)]
    shown = chat.shown(platform, body).replace("*", "")
    for key in ("gateway.hitl.approval_required", "swarm.diag_worker", "swarm.task_title_prefix", "swarm.approval.arguments"):
        assert t(key, lang).strip() in shown
    if platform != "discord":
        assert t("common.open", lang) in shown
    if bound:
        assert t("gateway.hitl.card_tool", lang, tool="file_write") in shown
        assert t("gateway.hitl.request_id", lang, id=ident) in shown
    if lang == "ar":
        assert "37" in shown and "لا تعمل الأداة إلا بالموافقة" in shown and "Tool:" not in shown
    else:
        assert "times out in 37s; the tool does not run unless approved" in shown
