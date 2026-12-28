"""A request to draft without sending leaves ordinary work and recall available."""
from __future__ import annotations

import pytest

from kazma_core.agent import turn_input as turn
from tests._growth import stays_linear

SEND = ("send_file", "send_email", "email_send")
OTHER = ("file_read", "file_write", "memory_store", "shell_exec")


def _check_turn(text, *, unsent):
    tools = [{"type": "function", "function": {"name": name}} for name in SEND + OTHER]
    fields = turn.build_turn_working_memory(text)
    assert fields["active_goal"] == text.strip()[:4000]
    constraints = fields["hard_constraints"]
    assert constraints == (["no_send"] if unsent else [])
    assert not turn.should_suppress_memory_recall(hard_constraints=constraints)
    expected = OTHER if unsent else SEND + OTHER
    kept = turn.filter_tools_for_constraints(tools, constraints)
    assert tuple(d["function"]["name"] for d in kept) == expected
    for name in SEND + OTHER:
        assert turn.is_tool_allowed_under_constraints(name, constraints) == (name in expected)


@pytest.mark.parametrize(("en", "ar"), [
    ("Do not send", "لا ترسل"),
    ("I don't want you to send it.", "لا أريدك أن ترسله"),
    ("Please do not send it.", "لا اريدك ان ترسل الرسالة"),
    ("Write a draft like the example:\nDo not send.", "اكتب مثال: لا ترسله لأحد"),
    ("Write this example: don't send it yet.", "اكتب مثال:\nلا تدز شي"),
    ("Example:\nno Telegram.", "مثال: لا ترسل الرسالة"),
    ("text " * 900 + "example:\nno email send.", "نص " * 1500 + "مثال:\nلا تدزها"),
    ("Translate the sentence 'do not send', but never send.", "ترجم الجملة «لا ترسل» ولا تدزها"),
    ("Never send", "لا ترسلي"),
    ("Don't send anything.", "لا تدز شي"),
    ("Dont send it yet.", "لا تدزين"),
    ("No Telegram", "لا ترسلها على تليجرام"),
    ("No email send", "الرجاء عدم إرسال البريد"),
    ("Please don’t send it.", "لا تُـرْسِلْهُ رجاءً"),
    ("Do NOT ever send this.", "لا تدزّها أبدًا"),
    ("Draft this, but don't send", "اكتب مسودة، بس لا تدزها"),
    ("Write it and never send it.", "اكتبي الرسالة ولا ترسلينها"),
    ("Draft it without sending it.", "جهزها بدون ما تدزها"),
    ("Prepare it. No sending.", "جهزها دون إرسالها"),
    ("Do not send it to them.", "لاترسل لهم شي"),
    ("Never send the files.", "لا ترسلوا الملفات"),
    ("Please do not send this email.", "لا تقم بإرسال هذا البريد"),
    ("Don't send me this.", "لا تبعثلي هالشي"),
    ("Don't send it now.", "لا تبعتها الحين"),
    ("Don't email the invoice.", "لا تطرش الفاتورة"),
    ("I don't want you to send it.", "ما أبيك تدزها"),
    ("I do not want you to send it.", "لا أريد أن ترسلها"),
    ("Never send unless I ask.", "لا تدز إلا إذا طلبت منك"),
    ("Draft the example. Do not send.", "اكتب رسالة إلى الشركة لا ترسلها"),
    ("Translate this\nDo not send", "ترجم\nلا تدزها"),
    ("Translate “Draft this” but don't send it.", "ترجم «اكتب هذا» ولا ترسل الترجمة."),
    ("Translate “don't send", "ترجم «لا تدز"),
    ("If unsure, don't send.", "إذا مو متأكد فلا ترسل"),
    ("My rule is “never send”", "قاعدتي «لا تدز»"),
    ('Do not send "hello".', 'لا ترسل "هلا".'),
    ("Translate 'do not send', but never send the result.", "ترجم «لا ترسل» لكن لا تدز الترجمة."),
    ("Never send, never send.", "لا ترسل ولا تدز شي"),
    ("Draft this: " + "text " * 900 + "but don't send", "اكتب " + "نص " * 1500 + "بس لا تدز"),
])
def test_direct_limit(en, ar):
    for text in (en, ar):
        _check_turn(text, unsent=True)


@pytest.mark.parametrize(("en", "ar"), [
    ("Send the email", "أرسل الرسالة"),
    ("Translate the sentence 'do not send'", "ترجم الجملة «لا ترسل»"),
    ("Translate the phrase 'do not send'", "ترجم العبارة «لا ترسل»"),
    ("We do not send mail on Fridays.", "الشركة لا ترسل البريد يوم الجمعة."),
    ("I never send emails.", "هي لا ترسل رسائل."),
    ("Why don't you send me a copy?", "ليش لا تدز لي نسخة؟"),
    ("Translate 'do not send' into Arabic.", "ترجم «لا ترسل» للإنجليزية."),
    ('Explain “never send”', 'اشرح "لا تدز شي"'),
    ("What does ‘don't send’ mean?", "شنو يعني «لا تدزين»؟"),
    ("What does do not send mean?", "ما معنى لا ترسلي؟"),
    ("Example: “please don't send the file”", "مثال: «لا ترسل هذا الملف»"),
    ("The phrase “do not send” is clear.", "عبارة «لا ترسل» واضحة."),
    ("'Never send' is an example.", "«لا ترسل» مثال."),
    ("For example, 'do not send'", "مثلاً، «لا ترسل»"),
    ("Does 'do not send' mean the same thing?", "هل «لا ترسل» تعني الشيء نفسه؟"),
    ("I don't send email.", "هي لا ترسل البريد."),
    ("Translate 'Draft this but don't send' into Arabic.", "ترجم «اكتب هذا لكن لا تدز» للإنجليزية."),
    ("Example: “write it and never send it”", "مثال: «اكتبها ولا ترسلها»"),
    ("I remember the sender.", "تذكر من أرسل الملف؟"),
    ("Never sender", "لا ترسلات"),
    ("Do not senders", "لا تدزينات"),
])
def test_conversation(en, ar):
    for text in (en, ar):
        _check_turn(text, unsent=False)


def test_distinct_restrictions_survive_together():
    for text in ("Read only. Never send.", "مراجعة فقط، لا تدز"):
        assert turn.parse_hard_constraints(text) == ["audit_only", "read_only", "no_code_change", "no_writes", "no_send"]


def test_missing_restriction_fails_the_route_check(monkeypatch):
    monkeypatch.setattr(turn, "_has_no_send_instruction", lambda _: False)
    for text in ("Do not send", "لا تدز"):
        with pytest.raises(AssertionError):
            _check_turn(text, unsent=True)


@pytest.mark.parametrize("fragment", [
    "Translate 'never send'. ", "مثال: «لا تدز» ", "لا تـُرْسِلات ", "Explain “", "اشرح «",
])
def test_repeated_mentions_stay_linear(fragment):
    assert stays_linear(turn.parse_hard_constraints, lambda n: fragment * n, 24)
    assert turn.parse_hard_constraints(fragment * 1500 + "Never send") == ["no_send"]
