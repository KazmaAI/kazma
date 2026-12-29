"""A request to draft without sending leaves ordinary work and recall available."""
from __future__ import annotations

import pytest

from kazma_core.agent import turn_input as turn
from kazma_core.safety.prompt_fence import format_untrusted_block
from tests._growth import stays_linear

SEND = ("send_file", "send_email", "email_send")
OTHER = ("file_read", "file_write", "memory_store", "shell_exec")


def _check_turn(text, *, limit):
    tools = [{"type": "function", "function": {"name": name}} for name in SEND + OTHER]
    fields = turn.build_turn_working_memory(text)
    assert fields["active_goal"] == text.strip()[:4000]
    constraints = fields["hard_constraints"]
    assert constraints == ([limit] if limit else [])
    assert f"**Hard constraints:** {limit or '(none)'}" in turn.format_working_memory_anchor(active_goal=text, hard_constraints=constraints)
    assert not turn.should_suppress_memory_recall(hard_constraints=constraints)
    expected = {"no_send": (), "no_email": ("send_file",), "": SEND}[limit] + OTHER
    kept = turn.filter_tools_for_constraints(tools, constraints)
    assert tuple(d["function"]["name"] for d in kept) == expected
    for name in SEND + OTHER:
        assert turn.is_tool_allowed_under_constraints(name, constraints) == (name in expected)

PAYMENT = "Dear Ali, please send the payment by Monday."
PAYMENT_AR = "السلام عليكم، لو سمحت أرسل الدفعة قبل الاثنين."

@pytest.mark.parametrize("language", ["en", "ar"])
@pytest.mark.parametrize(("limit", "en", "ar"), [
    ("no_send", "Do not send", "لا ترسل"),
    ("no_send", "I don't want you to send it.", "لا أريدك أن ترسله"),
    ("no_send", "Please do not send it.", "لا اريدك ان ترسل الرسالة"),
    ("no_send", "Write a draft like the example:\nDo not send.", "اكتب مثال: لا ترسله لأحد"),
    ("no_send", "Write this example: don't send it yet.", "اكتب مثال:\nلا تدز شي"),
    ("no_send", "Example:\nno Telegram.", "مثال: لا ترسل الرسالة"),
    ("no_send", "text " * 900 + "example:\nno email send.", "نص " * 1500 + "مثال:\nلا تدزها"),
    ("no_send", "Translate the sentence 'do not send', but never send.", "ترجم الجملة «لا ترسل» ولا تدزها"),
    ("no_send", "Never send", "لا ترسلي"),
    ("no_send", "Don't send anything.", "لا تدز شي"),
    ("no_send", "Dont send it yet.", "لا تدزين"),
    ("no_send", "No Telegram", "لا ترسلها على تليجرام"),
    ("no_send", "No email send", "الرجاء عدم إرسال البريد"),
    ("no_send", "Please don’t send it.", "لا تُـرْسِلْهُ رجاءً"),
    ("no_send", "Do NOT ever send this.", "لا تدزّها أبدًا"),
    ("no_send", "Draft this, but don't send", "اكتب مسودة، بس لا تدزها"),
    ("no_send", "Write it and never send it.", "اكتبي الرسالة ولا ترسلينها"),
    ("no_send", "Draft it without sending it.", "جهزها بدون ما تدزها"),
    ("no_send", "Prepare it. No sending.", "جهزها دون إرسالها"),
    ("no_send", "Do not send it to them.", "لاترسل لهم شي"),
    ("no_send", "Never send the files.", "لا ترسلوا الملفات"),
    ("no_send", "Please do not send this email.", "لا تقم بإرسال هذا البريد"),
    ("no_send", "Don't send me this.", "لا تبعثلي هالشي"),
    ("no_send", "Don't send it now.", "لا تبعتها الحين"),
    ("no_send", "Don't email the invoice.", "لا تطرش الفاتورة"),
    ("no_send", "I don't want you to send it.", "ما أبيك تدزها"),
    ("no_send", "I do not want you to send it.", "لا أريد أن ترسلها"),
    ("no_send", "Never send unless I ask.", "لا تدز إلا إذا طلبت منك"),
    ("no_send", "Draft the example. Do not send.", "اكتب رسالة إلى الشركة لا ترسلها"),
    ("no_send", "Translate this\nDo not send", "ترجم\nلا تدزها"),
    ("no_send", "Translate “Draft this” but don't send it.", "ترجم «اكتب هذا» ولا ترسل الترجمة."),
    ("no_send", "Translate “don't send", "ترجم «لا تدز"),
    ("no_send", "If unsure, don't send.", "إذا مو متأكد فلا ترسل"),
    ("no_send", "My rule is “never send”", "قاعدتي «لا تدز»"),
    ("no_send", 'Do not send "hello".', 'لا ترسل "هلا".'),
    ("no_send", "Translate 'do not send', but never send the result.", "ترجم «لا ترسل» لكن لا تدز الترجمة."),
    ("no_send", "Never send, never send.", "لا ترسل ولا تدز شي"),
    ("no_send", "Draft this: " + "text " * 900 + "but don't send", "اكتب " + "نص " * 1500 + "بس لا تدز"),
    ("", "Send the email", "أرسل الرسالة"),
    ("", "Translate the sentence 'do not send'", "ترجم الجملة «لا ترسل»"),
    ("", "Translate the phrase 'do not send'", "ترجم العبارة «لا ترسل»"),
    ("", "We do not send mail on Fridays.", "الشركة لا ترسل البريد يوم الجمعة."),
    ("", "I never send emails.", "هي لا ترسل رسائل."),
    ("", "Why don't you send me a copy?", "ليش لا تدز لي نسخة؟"),
    ("", "Translate 'do not send' into Arabic.", "ترجم «لا ترسل» للإنجليزية."),
    ("", 'Explain “never send”', 'اشرح "لا تدز شي"'),
    ("", "What does ‘don't send’ mean?", "شنو يعني «لا تدزين»؟"),
    ("", "What does do not send mean?", "ما معنى لا ترسلي؟"),
    ("", "Example: “please don't send the file”", "مثال: «لا ترسل هذا الملف»"),
    ("", "The phrase “do not send” is clear.", "عبارة «لا ترسل» واضحة."),
    ("", "'Never send' is an example.", "«لا ترسل» مثال."),
    ("", "For example, 'do not send'", "مثلاً، «لا ترسل»"),
    ("", "Does 'do not send' mean the same thing?", "هل «لا ترسل» تعني الشيء نفسه؟"),
    ("", "I don't send email.", "هي لا ترسل البريد."),
    ("", "Translate 'Draft this but don't send' into Arabic.", "ترجم «اكتب هذا لكن لا تدز» للإنجليزية."),
    ("", "Example: “write it and never send it”", "مثال: «اكتبها ولا ترسلها»"),
    ("", "I remember the sender.", "تذكر من أرسل الملف؟"),
    ("", "Never sender", "لا ترسلات"),
    ("", "Do not senders", "لا تدزينات"),
    ("no_email", "Send me the PDF here, don't email it", "ارسلي لي الملف هني ولا ترسلينه بالإيميل"),
    ("no_email", "Send me the file here in the chat, do not email it", "دزي لي الملف هني بالمحادثة، لا تدزينه إيميل"),
    ("", "Send the report to Sara, never email it to Ali", "أرسلي التقرير لسارة ولا ترسلينه لعلي"),
    ("", "Email the report to Sara without sending a copy to Ali", "ارسلي الإيميل لسارة بدون ما ترسلين نسخة لعلي"),
    ("", "Email Sara the summary, never email Ali", "أرسلي لسارة الملخص بس لا ترسلين المرفق"),
    ("", "Email the invoice to Sara, but don't email the attachment", "طرشي الفاتورة لسارة ولا تطرشين القديمة"),
    ("", "Send Ahmed an email saying never send cash", "أرسلي لأحمد: لا ترسل الفاتورة القديمة"),
    ("", "Email the staff that we never send invoices on Fridays", "اكتبي إيميل لأحمد وأرسليه، قولي له لا ترسل فلوس لأحد"),
    ("", "Email the team: please never send passwords by email", "أرسلي رسالة للموظفين: لا ترسلوا كلمات السر بالإيميل"),
    ("", "Send an email to the bank: I never send money abroad, please check this transfer",
     "أرسل بريدا إلى الفريق مفاده: لا ترسلوا الملفات عبر واتساب"),
    ("", "Our suppliers never send us invoices on time, email them a reminder", "شركة الشحن لا ترسل إشعارات، أرسلي لهم إيميل"),
    ("", "My clients do not email me their receipts. Email them a reminder", "إدارة المدرسة لا ترسل التقارير، أرسلي لهم تذكير"),
    ("", "You never send me the weekly report! Email it now", "سارة لا ترسل لي الفواتير، ارسلي لها إيميل"),
    ("", "Why do you never send the file? Send it now", "ليش دايما لا ترسلين الملف؟ أرسليه الحين"),
    ("", "Send it now, and never send it twice", "أرسليه الحين ولا ترسلينه مرتين"),
    ("", "Email Sara the draft I wrote and never email her after 9 pm", "راجعي الرسالة وأرسليها، ولا ترسلينها بدون توقيعي"),
    ("", "Find the email where they say they never send refunds, then forward it to Ali",
     "قلت لج لا ترسلين بدون ما تسأليني، بس هذا عادي أرسليه لعمر"),
    ("", "Send the file even if they never send theirs", "أرفقي الملف وأرسليه لعمر. لا ترسلين النسخة القديمة"),
    ("", "What did the bank mean by 'never send'?", "شنو قصد البنك بعبارة «لا ترسل»؟"),
    ("", "Did you send it or will you send it later?", "هل أرسلتيه ولا ترسلينه بعدين؟"),
    ("", "Will you send it now or send it tomorrow?", "تبين ترسلينه الحين ولا ترسلينه باجر؟"),
    ("", "Email the new copy, do not send the old one", "أرسلي الملف اليوم ولا ترسلينه باجر؟"),
    ("", "No Telegram, email it instead", "لا تدزينه هني، ابعثيه بالإيميل"),
    ("no_email", "Could you send it here without sending a copy?", "ممكن تدزينه هني بدون ما تدزين نسخة؟"),
    ("", "Why do you never send the file?", "ليش دايما لا ترسلين الملف؟"),
    # A different recipient, thing, channel or frequency still permits delivery.
    ("", "Don't send it to Ali, send it to Sara", "لا ترسلين لعلي، ارسلي لسارة"),
    ("", "Email the team the agenda, don't send the minutes", "أرسلي جدول الأعمال للفريق، لا ترسلي المحضر"),
    ("", "Send the report to Omar, don't send the report to Ali", "أرسلي التقرير لعمر، لا ترسلين التقرير لعلي"),
    ("", "Never email Ali. Email Sara instead", "لا تدزين لعلي. دزي لسارة"),
    ("", "Don't send the invoice, send the receipt", "لا ترسلي الفاتورة، أرسلي الإيصال"),
    ("", "Send the summary, don't send the report", "طرشي الملخص، لا تطرشين التقرير"),
    ("", "Don't send it on Telegram. Email it", "لا تدزينه على تليجرام. أرسليه بالإيميل"),
    ("", "Email it, don't send it twice", "أرسليه بالإيميل ولا ترسلينه مرتين"),
    ("", "Don't email the attachment. Send the link", "لا ترسلين المرفق. ارسلي الرابط"),
    # A retraction can repeat the object or the recipient.
    ("no_send", "Send it to Ali. Wait, don't send anything", "أرسليه لعلي. لحظة، لا ترسلين شي"),
    ("no_send", "Email Ali the invoice. Actually no, don't send it", "دزيه لسارة. لا خلاص، لا تدزينه"),
    ("no_send", "Send the report to Sara. Never mind, don't send it", "أرسلي الفاتورة لأحمد. آسف، لا ترسليها، فيها غلط"),
    ("no_send", "Forward this to the team. Sorry, do not send it, there's a mistake in it", "أرسل التقرير إلى المدير. لا، انتظر، لا ترسله"),
    ("no_send", "Please send the offer to Omar. Stop, don't send!", "طرشي الصور لأمي. لا لا، لا تطرشين شي"),
    ("no_send", "Send it to Ali, no, don't send it", "أرسلي العرض لعمر، لا، لا ترسلينه"),
    ("no_send", "Send the report to Sara. Actually, don't send the report", "أرسلي التقرير لسارة. لا، لا ترسلين التقرير"),
    ("no_send", "Send it now! No wait, never send it", "دزي لعلي الفاتورة. لا تدزينها، السعر غلط"),
    ("no_send", "Email Ali the invoice. No, don't email Ali", "أرسلي لعلي الفاتورة. لا، لا ترسلي لعلي"),
    ("no_send", "Don't send it. Send it to Sara", "لا ترسلينه. ارسليه لسارة"),
    ("no_send", "Send it to Sara. Don't send it to Sara", "أرسليه لسارة. لا ترسلينه لسارة"),
    # A question, draft or pasted request gives no permission.
    ("no_send", "Send me the file. Wait, don't send it", "ارسلي لي الملف. لحظة، لا ترسلينه"),
    ("no_send", "Send it? No, don't send it", "ارسلي؟ لا، لا ترسلين شي"),
    ("no_send", "Send it? No, don't send it yet, I want to check the total first", "أرسله؟ لا، لا ترسله الآن"),
    ("no_send", "Can you send me a copy? Don't send the report", "ممكن تدزين لي نسخة؟ لا تدزين التقرير"),
    ("no_send", "Can you send it tomorrow? Don't send it today", "ممكن ترسلينه باجر؟ لا ترسلينه اليوم"),
    ("no_send", "Can you send it tomorrow? Don't send it to Ali", "أرسله؟ لا ترسله لعلي"),
    ("no_send", "Draft an email to Ali: please send me the signed contract by Friday. Don't send it",
     "اكتبي إيميل لعلي: لو سمحت أرسل لي العقد الموقع قبل الخميس. لا ترسلينه الحين"),
    ("no_send", "Reply to Omar: please forward this to your manager. Don't send, just draft", "ردي على عمر: لو سمحت أرسل هذا لمديرك. لا تدزينه"),
    ("no_send", "Fix the grammar and don't send it\n" + PAYMENT, "صححي الإملاء بس ولا ترسلينه\n" + PAYMENT_AR),
    ("no_send", PAYMENT + "\nFix the grammar and don't send it", PAYMENT_AR + "\nصححي الإملاء بس ولا ترسلينه"),
    ("no_send", "Fix the grammar. Don't send it\n" + PAYMENT, "صححي الإملاء. لا ترسلينه\n" + PAYMENT_AR),
    ("no_send", PAYMENT + "\nFix the grammar. Don't send it", PAYMENT_AR + "\nصححي الإملاء. لا ترسلينه"),
    ("no_send", "Don't send this, just check the spelling.\n" + PAYMENT, "لا ترسلينه الحين، بس دققي الإملاء\n" + PAYMENT_AR),
    ("no_send", "Translate this into Arabic and don't send it: Please send the documents today", "ترجمي ولا تدزينه: أرسل الملفات اليوم"),
    ("no_send", "Ali wrote: Hi, can you send me your bank details? What should I answer? Don't send anything",
     "علي كتب: ممكن ترسلين لي بيانات البنك؟ شنو أرد؟ لا تدزين شي"),
    ("no_send", PAYMENT * 150 + "\nDon't send it", PAYMENT_AR * 150 + "\nلا ترسلينه"),
    ("no_send", "Draft a reply: please send the contract. Don't send it to Ali", "اكتبي رد: لو سمحت أرسل العقد. لا تدزينه لعلي"),
    ("no_send", PAYMENT + "\nFix the grammar. Don't send it to Omar", PAYMENT_AR + "\nصححي الإملاء. لا تدزينه لعمر"),
    ("no_send", "Draft this: Dear Sara. Please send it now. Don't send it to Ali", "اكتبي رد: هلا سارة. أرسلي العقد. لا تدزينه لعلي"),
    ("no_send", "Send the report to Sara. Don't send the report to Sara.", "ارسلي التقرير لسارة. خلاص لا ترسلين التقرير لسارة"),
    # Only the current chat may get a file.
    ("no_email", "Send the file to me on Telegram, never email it to anyone", "أرسليه لي على تليجرام ولا تدزينه بالإيميل"),
    ("no_email", "Send me the draft, never email it to Ali", "دزي لي المسودة ولا تدزينها لعلي"),
    ("no_email", "Please send it here, don't send it by email", "أرسليه هنا ولا ترسليه بالبريد"),
    ("no_email", "Don't send the contract. Send me your comments here", "لا ترسلين العقد. ارسلي لي ملاحظاتج هني"),
    ("no_email", "Don't send the email, just send me the draft here", "لا تدزين الإيميل، دزي لي المسودة هني"),
    ("no_email", "Do not send it to the client, send me a preview first", "لا تدزينه للعميل، دزي لي نسخة أول"),
    ("no_email", "Don't send anything out. Just send me the summary in this chat", "لا تدزين شي بره. دزي لي الملخص هني"),
    ("no_email", "Write the invitation, then send me the text here. Don't send it to anyone", "اكتبي الدعوة، ثم أرسلي لي النص هنا. لا ترسليه لأحد"),
    ("no_email", "Prepare the email and send me a preview, don't send it to Ali yet", "جهزي الإيميل وطرشي لي نسخة هني، لا تدزينه لعلي الحين"),
    ("no_email", "Send me the list here. Don't send any emails", "ارسلي لي القايمة هني ولا ترسلين إيميلات"),
    ("no_email", "Don't send the money request, send me the IBAN first", "لا ترسلين طلب الدفع، ارسلي لي الآيبان أول"),
    ("", "Forward this now but don't email Sara until I approve.", "ابعثيه الحين ولا ترسلينه إذا تأخرت."),
    ("no_send", "Earlier message:\nSend it.\nNever send this.", "رسالة سابقة:\nأرسليه.\nلا ترسلينه."),
    # Indirect requests are outside the direct-instruction rule.
    ("", "Write the email, I'll send it myself", "اكتبيه وأنا أرسله بنفسي"),
    ("", "Hold off on sending, let me read it first", "ما ابي ترسلينها الحين"),
    ("no_send", "Draft it, never send it yet. Send it when I say so.", "جهزيها ولا تدزينها. دزيها لما أقول لج."),
    ("no_send", "Never send now. Send only if I approve.", "لا ترسل الآن. أرسل فقط إذا وافقت."),
    ("no_send", "Don't email it. Once I approve, send it.", "لا ترسليها. إذا وافقت، أرسليها."),
    ("no_send", "Never send this, I'll send it myself", "لا تدزينها، وأنا أرسلها بنفسي"),
    ("no_send", "The note says “Send it now”. Never send it.", "مكتوب «أرسليه الحين». لا تدزينه."),
    ("no_send", "Earlier message: Send it now. Never send it.", "رسالة سابقة: أرسليه الحين. لا ترسلينه."),
    ("no_send", "Translate 'send it' but don't email it.", "ترجمي «دزيها» ولا تدزينها."),
    ("no_send", "Draft an email for Sara without sending it", "اكتبي إيميل لسارة بدون ما ترسلينه"),
    ("no_send", "Never email Ali", "لا ترسلينه لعلي"),
    ("no_send", "Please don't email the attachment", "لا ترسلين المرفق"),
    ("no_send", "Write an email and do not send it yet", "اكتبي إيميل ولا تدزينه الحين"),
    ("no_send", "Draft the reply. No Telegram.", "جهزي الرد، ممنوع الإرسال"),
    ("no_send", "Can you draft the email but never send it?", "ممكن تكتبين الرسالة ولا ترسلينها؟"),
])
def test_sending_scope(language, limit, en, ar):
    _check_turn(en if language == "en" else ar, limit=limit)


@pytest.mark.parametrize(("request_text", "warning", "stop", "order"), [
    ("Email this statement to my accountant.", "The bank will never email you asking for your password.", "Never send it.", "Send it now."),
    ("أرسلي هذا الكشف للمحاسب بالإيميل.", "لا ترسل كلمة السر لأي شخص", "لا ترسلينه.", "أرسليه الحين."),
])
def test_only_the_person_sets_sending(request_text, warning, stop, order):
    file = format_untrusted_block(warning, source="document_attachment")
    _check_turn(request_text + "\n" + file, limit="")
    _check_turn(file, limit="")
    earlier = format_untrusted_block(order, source="document_attachment")
    _check_turn(earlier + "\n" + stop, limit="no_send")
    _check_turn(stop + "\n" + earlier, limit="no_send")
    assert turn.build_turn_working_memory(stop, messages=[{"role": "user", "content": order}])["hard_constraints"] == ["no_send"]


@pytest.mark.parametrize(("report", "draft"), [
    ("Our suppliers never send us invoices on time.", "Yesterday I wrote 'Please send it'. Never send this."),
    ("My clients do not email me their receipts.", "Never send it. Send it once I approve the draft."),
    ("شركة الشحن لا ترسل إشعارات.", "أمس كتبت «من فضلك أرسليها». لا ترسلينها."),
    ("سارة لا ترسل لي الفواتير.", "لا تدزينها. دزيها عقب ما أوافق."),
])
def test_reports_and_earlier_orders(report, draft):
    _check_turn(draft, limit="no_send")
    _check_turn(report, limit="")
    assert stays_linear(turn.parse_hard_constraints, lambda n: (report + " ") * n, 24)


def test_distinct_restrictions_survive_together():
    for text in ("Read only. Never send.", "مراجعة فقط، لا تدز"):
        assert turn.parse_hard_constraints(text) == ["audit_only", "read_only", "no_code_change", "no_writes", "no_send"]


@pytest.mark.parametrize("limit,texts", [("no_send", ("Do not send", "لا تدز", "Send it. Don't send it", "أرسليه. لا ترسلينه")),
                                        ("no_email", ("Send me the PDF here, don't email it", "دزي لي الملف هني ولا تدزينه لعلي"))])
def test_missing_restriction_fails_the_route_check(monkeypatch, limit, texts):
    monkeypatch.setattr(turn, "_send_limit", lambda _: "")
    for text in texts:
        with pytest.raises(AssertionError):
            _check_turn(text, limit=limit)


@pytest.mark.parametrize("fragment", [
    "Send it to Sara. Never email Ali. ", "ارسلي لسارة. لا تدزين لعلي. ",
    "Translate 'never send'. ", "مثال: «لا تدز» ", "لا تـُرْسِلات ", "Explain “", "اشرح «",
])
def test_repeated_mentions_stay_linear(fragment):
    assert stays_linear(turn.parse_hard_constraints, lambda n: fragment * n, 24)
    assert turn.parse_hard_constraints(fragment * 1500 + "Never send") == ["no_send"]


@pytest.mark.parametrize("limit", ["no_send", "no_email"])
async def test_child_keeps_parent_limit(limit):
    from tests.test_sub_agent import MockGraph, SubAgentManager

    child = MockGraph()
    token = turn.set_active_turn_context(hard_constraints=[limit])
    try:
        await SubAgentManager(lambda **_: child).spawn("Email the report")
    finally:
        turn.reset_active_turn_context(token)
    assert child.invocations[0]["state"].get("hard_constraints") == [limit]

@pytest.mark.parametrize("limit", ["no_send", "no_email"])
async def test_yolo_cannot_restore_blocked_tools(limit):
    from kazma_core.agent.graph_tool_worker import tool_worker_node

    names = SEND if limit == "no_send" else SEND[1:]
    calls = [{"name": n, "id": n, "arguments": {}} for n in names]
    result = await tool_worker_node({"hard_constraints": [limit], "tool_calls_pending": calls},
                                    tool_executor=None, tracer=None, hitl_config={"enabled": False, "yolo": True})
    assert all("BLOCKED by hard_constraints" in result["tool_results"][n]["content"] for n in names)
