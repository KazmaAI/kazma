"""A request to draft without sending leaves ordinary work and recall available."""
from __future__ import annotations

import pytest

from kazma_core.agent import turn_input as turn
from kazma_core.safety.prompt_fence import format_untrusted_block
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


@pytest.mark.parametrize("language", ["en", "ar"])
@pytest.mark.parametrize(("unsent", "en", "ar"), [
    (False, "Send me the PDF here, don't email it", "ارسلي لي الملف هني ولا ترسلينه بالإيميل"),
    (False, "Send me the file here in the chat, do not email it", "دزي لي الملف هني بالمحادثة، لا تدزينه إيميل"),
    (False, "Send the file to me on Telegram, never email it to anyone", "أرسلي التقرير لسارة ولا ترسلينه لعلي"),
    (False, "Email the report to Sara without sending a copy to Ali", "ارسلي الإيميل لسارة بدون ما ترسلين نسخة لعلي"),
    (False, "Email Sara the summary, never email Ali", "أرسلي لسارة الملخص بس لا ترسلين المرفق"),
    (False, "Email the invoice to Sara, but don't email the attachment", "طرشي الفاتورة لسارة ولا تطرشين القديمة"),
    (False, "Send Ahmed an email saying never send cash", "أرسلي لأحمد: لا ترسل الفاتورة القديمة"),
    (False, "Email the staff that we never send invoices on Fridays", "اكتبي إيميل لأحمد وأرسليه، قولي له لا ترسل فلوس لأحد"),
    (False, "Email the team: please never send passwords by email", "أرسلي رسالة للموظفين: لا ترسلوا كلمات السر بالإيميل"),
    (False, "Send an email to the bank: I never send money abroad, please check this transfer",
     "أرسل بريدا إلى الفريق مفاده: لا ترسلوا الملفات عبر واتساب"),
    (False, "Our suppliers never send us invoices on time, email them a reminder", "شركة الشحن لا ترسل إشعارات، أرسلي لهم إيميل"),
    (False, "My clients do not email me their receipts. Email them a reminder", "إدارة المدرسة لا ترسل التقارير، أرسلي لهم تذكير"),
    (False, "You never send me the weekly report! Email it now", "سارة لا ترسل لي الفواتير، ارسلي لها إيميل"),
    (False, "Why do you never send the file? Send it now", "ليش دايما لا ترسلين الملف؟ أرسليه الحين"),
    (False, "Send it now, and never send it twice", "أرسليه الحين ولا ترسلينه مرتين"),
    (False, "Email Sara the draft I wrote and never email her after 9 pm", "راجعي الرسالة وأرسليها، ولا ترسلينها بدون توقيعي"),
    (False, "Find the email where they say they never send refunds, then forward it to Ali",
     "قلت لج لا ترسلين بدون ما تسأليني، بس هذا عادي أرسليه لعمر"),
    (False, "Send the file even if they never send theirs", "أرفقي الملف وأرسليه لعمر. لا ترسلين النسخة القديمة"),
    (False, "What did the bank mean by 'never send'?", "شنو قصد البنك بعبارة «لا ترسل»؟"),
    (False, "Send me the draft, never email it to Ali", "هل أرسلتيه ولا ترسلينه بعدين؟"),
    (False, "Please send it here, don't send it by email", "تبين ترسلينه الحين ولا ترسلينه باجر؟"),
    (False, "Email the new copy, do not send the old one", "أرسلي الملف اليوم ولا ترسلينه باجر؟"),
    (False, "No Telegram, email it instead", "لا تدزينه هني، ابعثيه بالإيميل"),
    (False, "Could you send it here without sending a copy?", "ممكن تدزينه هني بدون ما تدزين نسخة؟"),
    (False, "Why do you never send the file?", "ليش دايما لا ترسلين الملف؟"),
    # Indirect requests are outside the direct-instruction rule.
    (False, "Write the email, I'll send it myself", "اكتبيه وأنا أرسله بنفسي"),
    (False, "Hold off on sending, let me read it first", "ما ابي ترسلينها الحين"),
    (True, "Draft it, never send it yet. Send it when I say so.", "جهزيها ولا تدزينها. دزيها لما أقول لج."),
    (True, "Never send now. Send only if I approve.", "لا ترسل الآن. أرسل فقط إذا وافقت."),
    (True, "Don't email it. Once I approve, send it.", "لا ترسليها. إذا وافقت، أرسليها."),
    (True, "Never send this, I'll send it myself", "لا تدزينها، وأنا أرسلها بنفسي"),
    (True, "The note says “Send it now”. Never send it.", "مكتوب «أرسليه الحين». لا تدزينه."),
    (True, "Earlier message: Send it now. Never send it.", "رسالة سابقة: أرسليه الحين. لا ترسلينه."),
    (True, "Translate 'send it' but don't email it.", "ترجمي «دزيها» ولا تدزينها."),
    (True, "Draft an email for Sara without sending it", "اكتبي إيميل لسارة بدون ما ترسلينه"),
    (True, "Never email Ali", "لا ترسلينه لعلي"),
    (True, "Please don't email the attachment", "لا ترسلين المرفق"),
    (True, "Write an email and do not send it yet", "اكتبي إيميل ولا تدزينه الحين"),
    (True, "Draft the reply. No Telegram.", "جهزي الرد، ممنوع الإرسال"),
    (True, "Can you draft the email but never send it?", "ممكن تكتبين الرسالة ولا ترسلينها؟"),
])
def test_sending_scope(language, unsent, en, ar):
    _check_turn(en if language == "en" else ar, unsent=unsent)


@pytest.mark.parametrize(("request_text", "warning", "stop", "order"), [
    ("Email this statement to my accountant.", "The bank will never email you asking for your password.",
     "Never send it.", "Send it now."),
    ("أرسلي هذا الكشف للمحاسب بالإيميل.", "لا ترسل كلمة السر لأي شخص", "لا ترسلينه.", "أرسليه الحين."),
])
def test_only_the_person_sets_sending(request_text, warning, stop, order):
    file = format_untrusted_block(warning, source="document_attachment")
    _check_turn(request_text + "\n" + file, unsent=False)
    _check_turn(file, unsent=False)
    earlier = format_untrusted_block(order, source="document_attachment")
    _check_turn(earlier + "\n" + stop, unsent=True)
    _check_turn(stop + "\n" + earlier, unsent=True)
    previous = [{"role": "user", "content": order}]
    assert turn.build_turn_working_memory(stop, messages=previous)["hard_constraints"] == ["no_send"]


@pytest.mark.parametrize(("report", "draft"), [
    ("Our suppliers never send us invoices on time.", "Yesterday I wrote 'Please send it'. Never send this."),
    ("My clients do not email me their receipts.", "Never send it. Send it once I approve the draft."),
    ("شركة الشحن لا ترسل إشعارات.", "أمس كتبت «من فضلك أرسليها». لا ترسلينها."),
    ("سارة لا ترسل لي الفواتير.", "لا تدزينها. دزيها عقب ما أوافق."),
])
def test_reports_and_earlier_orders(report, draft):
    _check_turn(draft, unsent=True)
    _check_turn(report, unsent=False)
    assert stays_linear(turn.parse_hard_constraints, lambda n: (report + " ") * n, 24)


@pytest.mark.parametrize(("limited", "unsent"), [
    ("Forward this now but don't email Sara until I approve.", "Earlier message:\nSend it.\nNever send this."),
    ("ابعثيه الحين ولا ترسلينه إذا تأخرت.", "رسالة سابقة:\nأرسليه.\nلا ترسلينه."),
])
def test_conditions_apply_to_their_own_request(limited, unsent):
    _check_turn(limited, unsent=False)
    _check_turn(unsent, unsent=True)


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
