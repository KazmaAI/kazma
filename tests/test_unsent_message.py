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
    constraints = fields["hard_constraints"]
    assert fields["active_goal"] == text.strip()[:4000]
    assert constraints == ([limit] if limit else [])
    assert f"**Hard constraints:** {limit or '(none)'}" in turn.format_working_memory_anchor(active_goal=text, hard_constraints=constraints)
    assert not turn.should_suppress_memory_recall(hard_constraints=constraints)
    expected = {"no_send": (), "send_taken_back": (), "no_email": ("send_file",), "": SEND}[limit] + OTHER
    assert tuple(d["function"]["name"] for d in turn.filter_tools_for_constraints(tools, constraints)) == expected
    for name in SEND + OTHER:
        assert turn.is_tool_allowed_under_constraints(name, constraints) == (name in expected)
    # A chat message asks first; only an order that is taken back closes it.
    assert turn.is_tool_allowed_under_constraints("send_message", constraints) == (limit != "send_taken_back")

PAYMENT = "Dear Ali, please send the payment by Monday."
PAYMENT_AR = "السلام عليكم، لو سمحت أرسل الدفعة قبل الاثنين."

SENDING = {
    # Nothing goes out: a plain stop holds, also after an order, a question, a draft or a pasted request.
    "no_send": [
        ("Draft an email to Ali: please send me the signed contract by Friday. Don't send it",
         "اكتبي إيميل لعلي: لو سمحت أرسل لي العقد الموقع قبل الخميس. لا ترسلينه الحين"),
        ("Ali wrote: Hi, can you send me your bank details? What should I answer? Don't send anything", "علي كتب: ممكن ترسلين لي بيانات البنك؟ شنو أرد؟ لا تدزين شي"),
        ("Write a reminder: please send the report by Friday. Don't send it to Sara yet", "اكتبي تذكير: أرسلوا التقرير قبل الخميس. لا ترسلينه لسارة الحين"),
        ("Would you send this to a client? Don't send it to Omar, just tell me", "شلون تقدرين ترسلينه بدون ما تسأليني؟ لا ترسلين شي بدون موافقتي"),
        ("Reply to Omar: please forward this to your manager. Don't send, just draft", "ردي على عمر: لو سمحت أرسل هذا لمديرك. لا تدزينه"), ("Do not send", "لا ترسل"),
        ("Forward this to the team. Sorry, do not send it, there's a mistake in it", "أرسل التقرير إلى المدير. لا، انتظر، لا ترسله"), ("Dont send it yet.", "لا تدزين"),
        ("Check whether you can send from my new address. Don't send anything to Ali", "اقري أول إيميل من علي. لا ترسلين لعمر شي"),
        ("Translate this into Arabic and don't send it: Please send the documents today", "ترجمي ولا تدزينه: أرسل الملفات اليوم"),
        ("Draft this: Dear Sara. Please send it now. Don't send it to Ali", "اكتبي رد: هلا سارة. أرسلي العقد. لا تدزينه لعلي"), ("Never email Ali", "لا ترسلينه لعلي"),
        ("Draft a reply: please send the contract. Don't send it to Ali", "اكتبي رد: لو سمحت أرسل العقد. لا تدزينه لعلي"), ("No email send", "الرجاء عدم إرسال البريد"),
        ("Send the report to Sara. Don't send the report to Sara.", "ارسلي التقرير لسارة. خلاص لا ترسلين التقرير لسارة"), ("Do NOT ever send this.", "لا تدزّها أبدًا"),
        ("Don't send this, just check the spelling.\n" + PAYMENT, "لا ترسلينه الحين، بس دققي الإملاء\n" + PAYMENT_AR), ("Prepare it. No sending.", "جهزها دون إرسالها"),
        ("Ali's note says «Hi, send it to Omar». Don't send it to Ali", "مكتوب «هلا، أرسليه لعمر». لا ترسلينه لعلي"), ("Please don’t send it.", "لا تُـرْسِلْهُ رجاءً"),
        ("Send the report to Sara. Actually, don't send the report", "أرسلي التقرير لسارة. لا، لا ترسلين التقرير"), ("Example:\nno Telegram.", "مثال: لا ترسل الرسالة"),
        ("Send the report to Sara. Never mind, don't send it", "أرسلي الفاتورة لأحمد. آسف، لا ترسليها، فيها غلط"), ("If unsure, don't send.", "إذا مو متأكد فلا ترسل"),
        ("Send it to Sara once I approve. Don't send the old one", "أرسليه لسارة بعد ما أوافق. لا ترسلين القديم"), ("I don't want you to send it.", "ما أبيك تدزها"),
        ("Can you send emails at all? Don't send any to Ali", "متى تقدرين ترسلين التقارير؟ لا ترسلين لعلي شي"), ("Draft it without sending it.", "جهزها بدون ما تدزها"),
        (PAYMENT + "\nFix the grammar. Don't send it to Omar", PAYMENT_AR + "\nصححي الإملاء. لا تدزينه لعمر"), ("Never send unless I ask.", "لا تدز إلا إذا طلبت منك"),
        ("Email Sara the offer. Actually, don't send it to her yet", "أرسلي العرض لسارة. لا ترسلين لها شي"), ("Draft this, but don't send", "اكتب مسودة، بس لا تدزها"),
        ("You can send it later. Don't send it to Omar now", "تقدرين ترسلينه بعدين. لا ترسلينه لعمر الحين"), ("Send it? No, don't send it", "ارسلي؟ لا، لا ترسلين شي"),
        ("Read the first email from Ali. Don't send Omar anything", "إي أرسلها علي أمس. لا ترسلينها لعمر"), ("Please don't email the attachment", "لا ترسلين المرفق"),
        ("Draft it, never send it yet. Send it when I say so.", "جهزيها ولا تدزينها. دزيها لما أقول لج."), ("Send it? Don't send it to Ali", "أرسله؟ لا ترسله لعلي"),
        ("Send it? No, don't send it yet, I want to check the total first", "أرسله؟ لا، لا ترسله الآن"), ("Please do not send this email.", "لا تقم بإرسال هذا البريد"),
        ("Fix the grammar and don't send it\n" + PAYMENT, "صححي الإملاء بس ولا ترسلينه\n" + PAYMENT_AR), ("Don't send it. Send it to Sara", "لا ترسلينه. ارسليه لسارة"),
        (PAYMENT + "\nFix the grammar and don't send it", PAYMENT_AR + "\nصححي الإملاء بس ولا ترسلينه"), ("Write it and never send it.", "اكتبي الرسالة ولا ترسلينها"),
        ("Translate 'do not send', but never send the result.", "ترجم «لا ترسل» لكن لا تدز الترجمة."), ("Draft the reply. No Telegram.", "جهزي الرد، ممنوع الإرسال"),
        ("Send Dana the recipe. No, don't send her the recipe", "أرسليه لعلي. لا ترسلينه لعلي الحين"), ("Please do not send it.", "لا اريدك ان ترسل الرسالة"),
        ("Translate the sentence 'do not send', but never send.", "ترجم الجملة «لا ترسل» ولا تدزها"), ("I do not want you to send it.", "لا أريد أن ترسلها"),
        ("Please send the offer to Omar. Stop, don't send!", "طرشي الصور لأمي. لا لا، لا تطرشين شي"), ("I don't want you to send it.", "لا أريدك أن ترسله"),
        ("Why would you send it to Ali? Don't send it to Omar", "ليش ترسلينه لعلي؟ لا ترسلينه لعمر"), ("Translate this\nDo not send", "ترجم\nلا تدزها"),
        ("Earlier message: Send it now. Never send it.", "رسالة سابقة: أرسليه الحين. لا ترسلينه."), ("Write this example: don't send it yet.", "اكتب مثال:\nلا تدز شي"),
        ("Draft this: " + "text " * 900 + "but don't send", "اكتب " + "نص " * 1500 + "بس لا تدز"), ("Never send, never send.", "لا ترسل ولا تدز شي"),
        ("Fix the grammar. Don't send it\n" + PAYMENT, "صححي الإملاء. لا ترسلينه\n" + PAYMENT_AR), ("Don't email the invoice.", "لا تطرش الفاتورة"),
        (PAYMENT + "\nFix the grammar. Don't send it", PAYMENT_AR + "\nصححي الإملاء. لا ترسلينه"), ("Never send the files.", "لا ترسلوا الملفات"),
        ("Email Ali the invoice. No, don't email Ali", "أرسلي لعلي الفاتورة. لا، لا ترسلي لعلي"), ("My rule is “never send”", "قاعدتي «لا تدز»"),
        ("Can you send it tomorrow? Don't send it today", "ممكن ترسلينه باجر؟ لا ترسلينه اليوم"), ("Do not send it to them.", "لاترسل لهم شي"),
        ("Send it to Ali. Don't send it unless I say so", "أرسله لعلي. لا ترسله إلا إذا قلت لك"), ("Don't send me this.", "لا تبعثلي هالشي"),
        ("Email Ali the invoice. Actually no, don't send it", "دزيه لسارة. لا خلاص، لا تدزينه"), ("Draft the example. Do not send.", "اكتب رسالة إلى الشركة لا ترسلها"),
        ("Earlier message:\nSend it.\nNever send this.", "رسالة سابقة:\nأرسليه.\nلا ترسلينه."), (PAYMENT * 150 + "\nDon't send it", PAYMENT_AR * 150 + "\nلا ترسلينه"),
        ("Email the offer to Sara. Don't send it - wrong file", "أرسله لعلي. لا ترسله الليلة"), ('Do not send "hello".', 'لا ترسل "هلا".'), ("Never send", "لا ترسلي"),
        ("Email Ali. No, don't send that email", "أرسل الوصفة لدانة. لا، لا ترسل لها الوصفة"), ("Don't send it now.", "لا تبعتها الحين"),
        ("Send it now! No wait, never send it", "دزي لعلي الفاتورة. لا تدزينها، السعر غلط"), ("Send it to Ali, no, don't send it", "أرسلي العرض لعمر، لا، لا ترسلينه"),
        ("The note says “Send it now”. Never send it.", "مكتوب «أرسليه الحين». لا تدزينه."), ("Never send this, I'll send it myself", "لا تدزينها، وأنا أرسلها بنفسي"),
        ("Draft an email for Sara without sending it", "اكتبي إيميل لسارة بدون ما ترسلينه"), ("Translate 'send it' but don't email it.", "ترجمي «دزيها» ولا تدزينها."),
        ("Can you draft the email but never send it?", "ممكن تكتبين الرسالة ولا ترسلينها؟"), ("Write an email and do not send it yet", "اكتبي إيميل ولا تدزينه الحين"),
        ("Translate “Draft this” but don't send it.", "ترجم «اكتب هذا» ولا ترسل الترجمة."), ("Send it to Ali. Don't send it after all", "أرسليه لعلي. لا ترسلينه خلاص"),
        ("Send it to Ali. No, don't send Ali anything", "أرسله لعلي. لا ترسل هذا الإيميل"), ("Translate “don't send", "ترجم «لا تدز"),
        ("Send it to Ali. Wait, don't send anything", "أرسليه لعلي. لحظة، لا ترسلين شي"), ("Write a draft like the example:\nDo not send.", "اكتب مثال: لا ترسله لأحد"),
        ("Never send now. Send only if I approve.", "لا ترسل الآن. أرسل فقط إذا وافقت."), ("Send me the file. Wait, don't send it", "ارسلي لي الملف. لحظة، لا ترسلينه"),
        ("Don't email it. Once I approve, send it.", "لا ترسليها. إذا وافقت، أرسليها."), ("text " * 900 + "example:\nno email send.", "نص " * 1500 + "مثال:\nلا تدزها"),
        ("Send it to Ali. No, don't send it to him", "أرسليه لعلي. لا، لا ترسلينه له"), ("Email it to Ali. Don't send it just yet", "أرسله لعلي. لا ترسله حتى أخبرك"),
        ("Send it to Sara. Don't send it to Sara", "أرسليه لسارة. لا ترسلينه لسارة"), ("Send it to Ali. Don't send it tonight", "أرسله لعلي. لا ترسل هذه الرسالة"),
        ("No Telegram", "لا ترسلها على تليجرام"), ("Don't send anything.", "لا تدز شي"),
    ],
    # Only the current chat may get a file.
    "no_email": [
        ("Write the invitation, then send me the text here. Don't send it to anyone", "اكتبي الدعوة، ثم أرسلي لي النص هنا. لا ترسليه لأحد"),
        ("Prepare the email and send me a preview, don't send it to Ali yet", "جهزي الإيميل وطرشي لي نسخة هني، لا تدزينه لعلي الحين"),
        ("Send the file to me on Telegram, never email it to anyone", "أرسليه لي على تليجرام ولا تدزينه بالإيميل"),
        ("Don't send anything out. Just send me the summary in this chat", "لا تدزين شي بره. دزي لي الملخص هني"),
        ("Send me the file here in the chat, do not email it", "دزي لي الملف هني بالمحادثة، لا تدزينه إيميل"),
        ("Don't send the money request, send me the IBAN first", "لا ترسلين طلب الدفع، ارسلي لي الآيبان أول"),
        ("Don't send the contract. Send me your comments here", "لا ترسلين العقد. ارسلي لي ملاحظاتج هني"),
        ("Can you send me the PDF here? Don't email it", "ممكن ترسلين لي الملف هني؟ لا ترسلينه بالإيميل"),
        ("Do not send it to the client, send me a preview first", "لا تدزينه للعميل، دزي لي نسخة أول"),
        ("Don't send the email, just send me the draft here", "لا تدزين الإيميل، دزي لي المسودة هني"),
        ("Send me the list here. Don't send any emails", "ارسلي لي القايمة هني ولا ترسلين إيميلات"),
        ("Could you send it here without sending a copy?", "ممكن تدزينه هني بدون ما تدزين نسخة؟"),
        ("Can you send me a copy? Don't send the report", "ممكن تدزين لي نسخة؟ لا تدزين التقرير"),
        ("Send me the PDF here, don't email it", "ارسلي لي الملف هني ولا ترسلينه بالإيميل"),
        ("Please send it here, don't send it by email", "أرسليه هنا ولا ترسليه بالبريد"),
        ("Send me the draft, never email it to Ali", "دزي لي المسودة ولا تدزينها لعلي"),
    ],
    # No limit: a report, a quotation, or a stop that names another recipient, thing, channel or frequency.
    "": [
        ("Send an email to the bank: I never send money abroad, please check this transfer", "أرسل بريدا إلى الفريق مفاده: لا ترسلوا الملفات عبر واتساب"),
        ("Find the email where they say they never send refunds, then forward it to Ali", "قلت لج لا ترسلين بدون ما تسأليني، بس هذا عادي أرسليه لعمر"),
        ("Can you fix the typos and send it to Sara? Don't send it to Omar", "هلا كاظمه، ممكن ترسلين التقرير لسارة؟ لا ترسلينه لعمر"), ("Do not senders", "لا تدزينات"),
        ("My clients do not email me their receipts. Email them a reminder", "إدارة المدرسة لا ترسل التقارير، أرسلي لهم تذكير"), ("Send the email", "أرسل الرسالة"),
        ("Our suppliers never send us invoices on time, email them a reminder", "شركة الشحن لا ترسل إشعارات، أرسلي لهم إيميل"), ("Never sender", "لا ترسلات"),
        ("Email Sara the draft I wrote and never email her after 9 pm", "راجعي الرسالة وأرسليها، ولا ترسلينها بدون توقيعي"),
        ("Email the staff that we never send invoices on Fridays", "اكتبي إيميل لأحمد وأرسليه، قولي له لا ترسل فلوس لأحد"),
        ("Email the team: please never send passwords by email", "أرسلي رسالة للموظفين: لا ترسلوا كلمات السر بالإيميل"), ("I never send emails.", "هي لا ترسل رسائل."),
        ("Email the report to Sara without sending a copy to Ali", "ارسلي الإيميل لسارة بدون ما ترسلين نسخة لعلي"), ("'Never send' is an example.", "«لا ترسل» مثال."),
        ("Email the invoice to Sara, but don't email the attachment", "طرشي الفاتورة لسارة ولا تطرشين القديمة"), ("What does do not send mean?", "ما معنى لا ترسلي؟"),
        ("Send the report to Omar, don't send the report to Ali", "أرسلي التقرير لعمر، لا ترسلين التقرير لعلي"), ("For example, 'do not send'", "مثلاً، «لا ترسل»"),
        ("Send the file even if they never send theirs", "أرفقي الملف وأرسليه لعمر. لا ترسلين النسخة القديمة"), ("I remember the sender.", "تذكر من أرسل الملف؟"),
        ("Email the team the agenda, don't send the minutes", "أرسلي جدول الأعمال للفريق، لا ترسلي المحضر"), ("Why don't you send me a copy?", "ليش لا تدز لي نسخة؟"),
        ("Send me the report by email. Don't send it to Ali", "أرسلي لي التقرير بالإيميل. لا ترسلينه لعلي"), ("What does ‘don't send’ mean?", "شنو يعني «لا تدزين»؟"),
        ("You never send me the weekly report! Email it now", "سارة لا ترسل لي الفواتير، ارسلي لها إيميل"), ("I don't send email.", "هي لا ترسل البريد."),
        ("Forward this now but don't email Sara until I approve.", "ابعثيه الحين ولا ترسلينه إذا تأخرت."), ('Explain “never send”', 'اشرح "لا تدز شي"'),
        ("I want you to send it to Sara. Don't send the old one", "ابيج ترسلينه لسارة. لا ترسلين القديم"),
        ("Translate 'Draft this but don't send' into Arabic.", "ترجم «اكتب هذا لكن لا تدز» للإنجليزية."),
        ("Can you send it to Sara? Don't send the old one", "ممكن ترسلينه لسارة؟ لا ترسلين القديم"), ("Translate the sentence 'do not send'", "ترجم الجملة «لا ترسل»"),
        ("Note: send it to Ali, and don't send the old one", "ملاحظة: ارسله لعلي، ولا ترسل القديم"), ("Why do you never send the file?", "ليش دايما لا ترسلين الملف؟"),
        ("Send the report to Sara, never email it to Ali", "أرسلي التقرير لسارة ولا ترسلينه لعلي"), ("No Telegram, email it instead", "لا تدزينه هني، ابعثيه بالإيميل"),
        ("Why do you never send the file? Send it now", "ليش دايما لا ترسلين الملف؟ أرسليه الحين"), ("Never email Ali. Email Sara instead", "لا تدزين لعلي. دزي لسارة"),
        ("Kindly send it to Sara. Don't send the old one", "أريدك أن ترسله لسارة. لا ترسل القديم"), ("Write the email, I'll send it myself", "اكتبيه وأنا أرسله بنفسي"),
        ("Can you send it tomorrow? Don't send it to Ali", "ممكن ترسلينه باجر؟ لا ترسلينه لعلي"), ("Translate the phrase 'do not send'", "ترجم العبارة «لا ترسل»"),
        ("Send Ahmed an email saying never send cash", "أرسلي لأحمد: لا ترسل الفاتورة القديمة"), ("Translate 'do not send' into Arabic.", "ترجم «لا ترسل» للإنجليزية."),
        ("Email the new copy, do not send the old one", "أرسلي الملف اليوم ولا ترسلينه باجر؟"), ("Example: “please don't send the file”", "مثال: «لا ترسل هذا الملف»"),
        ("To do: send it to Ali. Don't send the old one", "تذكير: ارسله لعلي. لا ترسل القديم"), ("Example: “write it and never send it”", "مثال: «اكتبها ولا ترسلها»"),
        ("Email Sara the summary, never email Ali", "أرسلي لسارة الملخص بس لا ترسلين المرفق"), ("We do not send mail on Fridays.", "الشركة لا ترسل البريد يوم الجمعة."),
        ("Will you send it now or send it tomorrow?", "تبين ترسلينه الحين ولا ترسلينه باجر؟"), ("Don't send it to Ali, send it to Sara", "لا ترسلين لعلي، ارسلي لسارة"),
        ("OK send it to Sara. Don't send the old one", "تمام أرسليه لسارة. لا ترسلين القديم"), ("Email it, don't send it twice", "أرسليه بالإيميل ولا ترسلينه مرتين"),
        ("Yes send it to Sara. Don't send the old one", "إي أرسليه لسارة. لا ترسلين القديم"), ("Hold off on sending, let me read it first", "ما ابي ترسلينها الحين"),
        ("Don't send it on Telegram. Email it", "لا تدزينه على تليجرام. أرسليه بالإيميل"), ("Does 'do not send' mean the same thing?", "هل «لا ترسل» تعني الشيء نفسه؟"),
        ("Don't send the invoice, send the receipt", "لا ترسلي الفاتورة، أرسلي الإيصال"), ("Send the summary, don't send the report", "طرشي الملخص، لا تطرشين التقرير"),
        ("Did you send it or will you send it later?", "هل أرسلتيه ولا ترسلينه بعدين؟"), ("What did the bank mean by 'never send'?", "شنو قصد البنك بعبارة «لا ترسل»؟"),
        ("Don't email the attachment. Send the link", "لا ترسلين المرفق. ارسلي الرابط"), ("Send it now, and never send it twice", "أرسليه الحين ولا ترسلينه مرتين"),
        ("The phrase “do not send” is clear.", "عبارة «لا ترسل» واضحة."),
    ],
}


@pytest.mark.parametrize("language", ["en", "ar"])
@pytest.mark.parametrize(("limit", "en", "ar"), [(limit, *pair) for limit, pairs in SENDING.items() for pair in pairs])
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
    file = format_untrusted_block(order, source="document_attachment")
    for text in (file + "\n" + stop, stop + "\n" + file):
        _check_turn(text, limit="no_send")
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


@pytest.mark.parametrize("limit", ["no_send", "send_taken_back", "no_email"])
async def test_child_keeps_parent_limit(limit):
    from tests.test_sub_agent import MockGraph, SubAgentManager

    child = MockGraph()
    token = turn.set_active_turn_context(hard_constraints=[limit])
    try:
        await SubAgentManager(lambda **_: child).spawn("Email the report")
    finally:
        turn.reset_active_turn_context(token)
    assert child.invocations[0]["state"].get("hard_constraints") == [limit]

# One order and its take-back in one plain line, nothing else: nothing is sent.
TAKEN_BACK = [
    ("Send it to Ali. Never mind.", "أرسليه لعلي. لا خلاص"),
    ("Send the report to Sara. Forget it.", "أرسلي التقرير لسارة. خلاص لا"),
    ("Email Omar the invoice. Scratch that.", "دزي الملف لعمر. لا، لا"),
    ("Forward the file to the team. Cancel that.", "أرسل العرض لأحمد. كنسلي الموضوع"),
    ("Email the receipt to Hassan. Actually, never mind.", "ابعثيها لدانة. لا، خلاص."),
    ("Send Dana the photos. Sorry, forget it!", "أرسلي الطلب لسارة. آسف، لا خلاص"),
    ("Please email the form to the bank. On second thought, never mind.", "دزي الرسالة لعمر. خلاص ما أبي"),
    ("Send Ali's file to Bader. Wait, never mind.", "طرشيها لبدر. انسي الموضوع"),
    ("Send it to Ali - never mind", "أرسل التقرير إلى خالد. ألغِ الأمر"),
    ("Send it to Ali, never mind.", "ابعثي العرض لمديري، لا خلاص"),
    ("Send it to Ali… no, no", "أرسلي الفاتورة لعمر… كنسلي الموضوع"),
]
# What is taken back isn't sure, or nothing is. Then the message is read as before.
STILL_OPEN = [
    ("Send it to Ali. Never mind the typos.", "أرسليه لعلي ولا تنسي المرفق"),
    ("Never mind. Send it to Ali.", "لا خلاص. أرسليه لعلي"),
    ("Send it to Ali. No, wait, send it to Sara.", "أرسليه لعلي. لا، أرسليه لسارة"),
    # A quote, a dictated text, a second line.
    ("Send Ali 'never mind' as an answer.", "أرسلي لأحمد «لا خلاص»"),
    ("Send it to Ali. No, \"use the new PDF\"", "أرسليها لعلي. لا، «النسخة الجديدة»."),
    ("Send Ali's reply: I'm fine. Sorry, never mind.", "أرسلي لعلي:100 دينار. لا خلاص"),
    ("Send Ali \"Hi Ali,\nNever mind", "أرسلي لعلي «هلا\nلا خلاص"),
    ("Send Ali this reply\nNever mind", "أرسلي لعلي هذا الرد\nلا خلاص"),
    ("Send Ali the invoice. Translate \"hello\", never mind.", "أرسلي الفاتورة لعلي. ترجم «هلا»، لا خلاص."),
    # A second order that nothing leads.
    ("Send the photos to mom while you send a copy to dad. Never mind.", "أرسلي الصور لأمي دزي نسخة لأبوي. لا خلاص"),
    ("Send Ali the invoice send Sara the receipt. Never mind.", "دزي الفاتورة لعلي أرسلي الوصل لسارة. لا خلاص"),
    # A question or a condition.
    ("Send it to Ali. Not the draft, no?", "أرسليه لعلي. مو المسودة، لا؟"),
    ("Send Ali's invoice. Can't we update Sara's sheet too? Never mind.", "أرسل الملف إلى خالد. هل أضيف الجدول؟ لا خلاص."),
    ("Send it to Ali and if he is busy, never mind.", "أرسليه لعلي وإذا مشغول، لا خلاص"),
    ("Send it to Ali and if he is busy; never mind.", "أرسليه لعلي وإذا مشغول. لا خلاص"),
    ("Send the bid by five, otherwise, forget it.", "أرسلي العرض قبل الخميس، وإلا، لا خلاص."),
    # The first thing is wanted, the last one is taken back.
    ("Email Ali the invoice and email Sara a copy. Never mind.", "دزي الفاتورة لعلي ودزي نسخة لسارة. لا خلاص"),
    ("Email Ali the invoice, book a table, cancel that.", "دزي الفاتورة لعلي، حجز المطعم باجر، لا خلاص"),
    ("Email Ali the invoice. Email Sara a copy too. Never mind.", "دزي الفاتورة لعلي. ودزي نسخة لسارة. لا خلاص"),
    ("Email the report to Omar. The booking is still open. Cancel that.", "دزي التقرير لعمر. الحجز باقي. كنسل"),
    ("Send the invoice to Ali but send the receipt to Sara. Never mind.", "دزي الفاتورة لعلي و دزي نسخة لسارة. لا خلاص"),
    ("Email Ali the invoice or email Sara the receipt. Never mind.", "أرسل الفاتورة إلى علي أو أرسل الإيصال إلى سارة. لا خلاص"),
    ("Email Ali the invoice, please email Sara too. Never mind.", "أرسل الفاتورة إلى علي ثم أرسل الإيصال إلى سارة. لا خلاص"),
    ("Send it to Ali as well. Never mind.", "أرسل الفاتورة إلى علي أيضا. لا خلاص"),
    ("Send Ali the bill, or call him. Never mind.", "دزي الفاتورة لعلي بعدين دزي الإيصال لسارة. لا خلاص"),
    # The words can be what is sent, or mean a pause, an end or something else.
    ("Email Ali I can't come. Changed my mind.", "أرسلي لعلي ما أقدر أجي. هونت"),
    ("Email Ali I can't come, just kidding.", "دزي لعلي إني سافرت، أمزح"),
    ("Send Ali a note — I found it, never mind.", "دزي للمطعم، كنسل"),
    ("Send batch one. Stop.", "أرسليه لعلي. خلاص"), ("Send it to Ali. That's all.", "أرسلي العرض للمورد. يكفي"),
    ("Send Ali the invoice. Cancel it.", "دز التقرير لعلي، بطل!"), ("Reply and send it to Ali, no.", "دزي الإيميل حق علي بدون رسميات، ما يحتاج."),
]


@pytest.mark.parametrize("language", [0, 1], ids=["en", "ar"])
@pytest.mark.parametrize(("limit", "both"), [*[("send_taken_back", x) for x in TAKEN_BACK], *[("", x) for x in STILL_OPEN]])
def test_only_one_order_and_its_take_back_sends_nothing(language, limit, both):
    _check_turn(both[language], limit=limit)


@pytest.mark.parametrize(("order", "back"), [("Send it to Ali.", "Never mind."), ("أرسليه لعلي.", "لا خلاص")])
def test_a_pasted_text_neither_orders_nor_takes_back(order, back):
    _check_turn(order + "\n" + format_untrusted_block(back, source="document_attachment"), limit="")
    _check_turn(format_untrusted_block(order, source="document_attachment") + "\n" + back, limit="")


@pytest.mark.parametrize("text", [
    "Don't email it, just message Ali", "Don't send the file, tell Sara it's late", "No Telegram", "Don't send anything",
    "لا ترسلي الملف، بس خبري سارة", "لا ترسلي إيميل، كلمي علي بالواتساب", "لا ترسلي شي",
])
def test_a_stop_leaves_the_chat_message_to_its_question(text):
    limits = turn.build_turn_working_memory(text)["hard_constraints"]
    assert limits == ["no_send"] and turn.is_tool_allowed_under_constraints("send_message", limits)


@pytest.mark.parametrize("fragment", ["Send it to Ali, ", "no wait sorry ", "send a - ", "أرسليه لعلي، لا "])
def test_a_long_message_is_read_in_line(fragment):
    assert stays_linear(turn._taken_back, lambda n: fragment * n, 400)


@pytest.mark.parametrize(("limit", "names"), [("no_send", SEND), ("send_taken_back", (*SEND, "send_message")), ("no_email", SEND[1:])])
async def test_yolo_cannot_restore_blocked_tools(limit, names):
    from kazma_core.agent.graph_tool_worker import tool_worker_node

    calls = [{"name": n, "id": n, "arguments": {}} for n in names]
    result = await tool_worker_node({"hard_constraints": [limit], "tool_calls_pending": calls},
                                    tool_executor=None, tracer=None, hitl_config={"enabled": False, "yolo": True})
    assert all("BLOCKED by hard_constraints" in result["tool_results"][n]["content"] for n in names)
