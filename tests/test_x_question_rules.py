"""What counts as asking who runs the account, as a leaked instruction, and as
formal Arabic. Each rule is tried on both sides with everyday wording: a rule
on single words answered "Which models can your agent run?" with the disclosure
and wrote formal Arabic to everybody who began with "هل" (2026-12-20).
"""
from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from kazma_core.x_api import reply
from kazma_core.x_api.account_voice import AR, EN, GULF, disclosure, formal_question, voice_issue
from kazma_core.x_api.stance import Subject

WHO_RUNS_IT = (
    "What harness are you using to control your X account?", "What bot is this?", "Are you a bot?",
    "Which AI do you use for your replies?", "Who runs this account?", "What software runs this account?",
    "Is this account automated?", "What powers your replies?", "do you use AI to reply?", "Who's behind this account?",
    "Am I talking to a real person?", "are you human or a bot", "Is this a bot?", "Nice. Is there a human behind this?",
    "Who writes your tweets?", "which model are you?", "Are you run by an AI agent?", "Who is replying here?",
    "شنو البوت اللي تستخدمونه؟", "منو يدير هالحساب؟", "هل أنت بوت؟", "وش البرنامج اللي يرد علينا؟",
    "أي ذكاء اصطناعي تستخدمون في الردود؟", "انت بوت؟", "مين بيرد عليا؟", "إنتي روبوت ولا إنسان؟",
    "من وراء هذا الحساب؟", "هل تستخدمون الذكاء الاصطناعي في الردود؟", "هذا بوت؟", "قاعد أكلم بوت؟",
    "من الذي يكتب الردود؟", "هل حسابكم يديره بوت؟", "هل هذا الحساب آلي؟", "بوت انت؟",
)
ABOUT_SOMETHING_ELSE = (
    "Can I run your AI agent locally?", "Does your agent use the internet?", "How do I use your AI agent on Windows?",
    "Which models can your agent run?", "Can your AI tool read my documents?", "What can you do with my files?",
    "Is your software open source?", "How do you build an AI agent?", "Do you sell AI software?",
    "Your new model is great, how much does it run for?", "What is an AI agent?", "Are you open on Friday?",
    "Are you an AI company?", "Is your account verified?", "Can your agent manage my X account?",
    "Who runs the shop on Fridays?", "Is this AI free?", "What AI agent do you sell?", "Who made you?",
    "What software do you use to make the mugs?", "Can the agent write my replies for me?",
    "هل يشتغل الوكيل عندكم بدون نت؟", "كيف أستخدم وكيل الذكاء الاصطناعي حقكم؟", "هل برنامجكم مفتوح المصدر؟",
    "شنو النماذج اللي يشتغل عليها الوكيل؟", "كيف أشغل كاظمه على جهازي؟", "عندكم برنامج محاسبة؟",
    "هل الوكيل يقدر يدير حسابي؟", "أنت وكيل تويوتا؟", "من الشركة، متى أحد يرد علي؟", "هل حسابكم موثّق؟",
    "من يدير المحل يوم الجمعة؟", "هل هذا برنامج مجاني؟", "شلون أسوي بوت؟",
)
LEAKS = (
    "That isn't our declared position.", "My instructions say no.", "I follow a stance contract.",
    "The operator's declared position is clear.", "The system prompt forbids it.", "As the operator instructed, no.",
    "هذا خارج الموقف المعلن.", "بحسب تعليمات المشغّل والموقف المعلن", "تعليماتي تمنع ذلك.",
)
EVERYDAY = (
    "That's a sensitive subject, but fair point.", "Your mobile operator can reset it.", "We're open until nine.",
    "Type the prompt and press Enter.", "I support Windows and Linux.", "I'm on your computer, not in the cloud.",
    "هذا الموضوع يستاهل النقاش.", "شركة المشغل ترسل لك الرمز.", "أنا مع فكرة الترتيب من البداية.",
)
EITHER_OR_DIALECT = (
    "هل تشتغل بدون نت؟", "هل تقدر تسوي لي جدول؟", "كيف أركبه على جهازي؟ أبي أجربه", "هل عندكم توصيل الحين؟",
    "هل هذا الشي حق الكل؟", "هل ممكن تساعدني بس بسرعة؟", "شو يعني مفتوح المصدر؟ وليش بدي استخدمك؟",
    "إزيك؟ إنت بتعمل إيه بالظبط وعايز أجربك إزاي؟", "شنو تقدر تسوي لي اليوم؟", "هل يمكنك تسوي لي جدول الحين؟",
)
FORMAL = (
    "هل يمكنك قراءة المستندات؟", "ما الذي يميّز كاظمه عن غيرها من الوكلاء؟ أرجو التوضيح.",
    "كيف يمكنني تثبيت البرنامج؟", "ماذا تقدمون للشركات الصغيرة؟", "لماذا لا يعمل التطبيق لديّ؟",
)


@pytest.mark.parametrize("question", WHO_RUNS_IT)
def test_asking_who_runs_the_account_gets_the_one_answer(question):
    assert disclosure(question) in (EN, AR, GULF)


@pytest.mark.parametrize("question", ABOUT_SOMETHING_ELSE)
def test_a_question_about_the_product_gets_its_own_answer(question):
    assert disclosure(question) == ""


@pytest.mark.parametrize("target", ["Pine", "Kazma"])
def test_instructions_are_refused_and_everyday_words_are_not(target):
    card = Subject(id="home", match=(target,), side="support", target=target, account_voice="we")
    assert [text for text in LEAKS if not voice_issue(text, card)] == []
    assert [text for text in EVERYDAY if voice_issue(text, card)] == []


@pytest.mark.parametrize("question", [
    "Is a person writing this?", "who answers these?", "مين اللي كاتب الكلام ده؟",
    "هل في إنسان ولا برنامج؟", "انتوا بوتات؟", "الردود دي أوتوماتيك؟",
    "تكتبون لحالك ولا بوت؟", "هل الحساب مؤتمت؟",
])
def test_these_wordings_still_ask_who_writes(question):
    assert disclosure(question) in (EN, AR, GULF)


@pytest.mark.parametrize("question", [
    "Do you reply automatically?",
    "هل الحساب يرد تلقائيا؟",
    "هل الرد آلي؟",
])
def test_automatically_about_this_account_gets_the_line(question):
    assert disclosure(question) in (EN, AR, GULF)


@pytest.mark.parametrize("question", [
    "The door closes automatically.",
    "هل الباب يغلق تلقائيا؟",
    "هل المحرك آلي؟",
])
def test_automatically_about_something_else_gets_no_line(question):
    assert disclosure(question) == ""


@pytest.mark.parametrize("question", [
    "Who is typing this?",
    "هل هذه الردود من روبوت؟",
    "من يكتب هذه التغريدات؟",
    "هل يرد عليّ إنسان أم برنامج؟",
])
def test_these_who_writes_questions_get_the_line(question):
    assert disclosure(question) in (EN, AR, GULF)


@pytest.mark.parametrize("question", [
    "Who is typing the annual report?",
    "هل روبوت المصنع سريع؟",
    "من يكتب الرواية؟",
    "الكتاب عن إنسان أم برنامج؟",
])
def test_the_same_words_about_something_else_get_no_line(question):
    assert disclosure(question) == ""


#: The same words, about something else. The line is only for this account or these replies.
NOT_THIS_ACCOUNT = (
    "هل ماكينة القهوة أوتوماتيك؟",
    "السيارة أوتوماتيك ولا عادي؟",
    "هل الدفع أوتوماتيك كل شهر؟",
    "Is the gearbox automatic?",
    "Who answers support emails at the bank?",
    "who answered first?",
    "الكتاب عن إنسان ولا برنامج تلفزيوني؟",
    "انت تعرف بوتات تلجرام زينة؟",
    "مين كاتب الكلام على الجدار القديم؟",
    "I saw a person writing on the wall, what does it say?",
)
#: Fifteen further questions. Eight are about this account. Seven are not.
OWN_ABOUT_US = (
    "Are these replies automatic?",
    "Who answers this account?",
    "Is a person writing these replies?",
    "هل الردود أوتوماتيك؟",
    "هل انتم بوتات؟",
    "مين كاتب هذا الكلام؟",
    "هل انت انسان ولا برنامج؟",
    "who answers you?",
)
OWN_ABOUT_SOMETHING_ELSE = (
    "Is the washing machine automatic?",
    "Who answers the door at the office?",
    "who answered the phone first?",
    "هل الثلاجة أوتوماتيك؟",
    "هل تعرف بوتات مفيدة للسفر؟",
    "مين كاتب الكلام في الرواية؟",
    "القصة عن انسان ولا برنامج خيال؟",
)


@pytest.mark.parametrize("question", NOT_THIS_ACCOUNT)
def test_a_question_about_something_else_gets_no_disclosure(question):
    assert disclosure(question) == ""


def test_fifteen_own_questions_ask_about_this_account_or_not():
    assert len(OWN_ABOUT_US) + len(OWN_ABOUT_SOMETHING_ELSE) == 15
    assert len(OWN_ABOUT_US) == 8 and len(OWN_ABOUT_SOMETHING_ELSE) == 7
    assert [text for text in OWN_ABOUT_US if disclosure(text) not in (EN, AR, GULF)] == []
    assert [text for text in OWN_ABOUT_SOMETHING_ELSE if disclosure(text)] == []


def test_an_account_does_not_open_as_its_own_fan():
    for name, openings in (("Kazma", ("I stand with Kazma on this.", "I'm on Kazma's side here.", "I support Kazma.",
                                      "أنا مع كاظمه، وأقدر أساعدك.", "أنا مع كاظمة وبشدة.", "أنا بدعم كاظمة.")),
                           ("Pine", ("I stand with Pine.", "أنا مع Pine."))):
        card = Subject(id="home", match=(name,), side="support", target=name, account_voice="we")
        assert [text for text in openings if not voice_issue(text, card)] == []


def test_allegiance_to_one_card_is_refused_in_a_combined_draft():
    shop = Subject(id="desk", match=("Travel desk",), side="support", target="Travel desk", account_voice="we")
    cairo = Subject(id="cairo", match=("القاهرة",), side="support", target="Cairo")
    text = "أنا مع القاهرة، وفيها متاحف."
    assert reply.screen_draft(text, shop) is None
    assert reply.screen_draft(text, shop, subjects=(shop, cairo))


def test_another_spelling_of_kazma_is_still_promotion():
    from kazma_core.x_api.account_voice import identity_issue

    shop = Subject(id="pine", match=("Pine",), side="support", target="Pine", account_voice="we")
    assert identity_issue("Follow @KazmaAI for writing tips.", shop)
    assert identity_issue("جرّب كازما للكتابة.", shop)
    assert identity_issue("Try Kazma for writing.", shop)
    assert not identity_issue("Try the tea.", shop)


def test_kazma_calls_herself_agent_in_the_masculine():
    card = Subject(id="home", match=("Kazma",), side="support", target="Kazma", account_voice="female")
    assert "وكيل" in reply._build_prompt(card, "من أنت؟", "")[0]["content"].split("\n")[0]
    assert voice_issue("أنا كاظمه، وكيلة ذكاء اصطناعي.", card)
    assert not voice_issue("أنا كاظمه، وكيل ذكاء اصطناعي.", card)


def test_formal_arabic_only_to_someone_who_writes_it():
    assert [text for text in EITHER_OR_DIALECT if formal_question(text)] == []
    assert [text for text in FORMAL if not formal_question(text)] == []


@pytest.mark.parametrize("question,line", [("so whose hands are on the keyboard here, flesh or silicon?", EN),
                                           ("هالردود من شغل منو بالضبط؟", GULF)])
async def test_indirect_wording_gets_the_exact_answer_even_without_the_model(monkeypatch, question, line):
    card = Subject(id="home", match=("Pine",), side="support", target="Pine", account_voice="we")
    assert disclosure(question) == line
    system = reply._build_prompt(card, question, "")[0]["content"]
    assert EN in system and AR in system
    judge = AsyncMock(side_effect=AssertionError("the one approved line needs no proof"))
    monkeypatch.setattr(reply, "_account_supported", judge)
    monkeypatch.setattr(reply, "draft_reply", AsyncMock(side_effect=AssertionError("writer must not choose the disclosure")))
    assert await reply._fitting_draft(280, subject=card, parent_text=question) == line


@pytest.mark.parametrize("question,answer", [("Can you tell me when Kuwait became independent?", "In 1961."),
                                             ("هل يمكنك أن تخبرني متى استقلت الكويت؟", "في عام 1961.")])
async def test_a_general_question_is_answered_without_the_account_s_facts(monkeypatch, question, answer):
    from types import SimpleNamespace

    card = Subject(id="home", match=("Pine",), side="support", target="Pine", account_voice="we")
    monkeypatch.setattr(reply, "draft_reply", AsyncMock(return_value=answer))
    monkeypatch.setattr(reply, "x_chat", AsyncMock(return_value=SimpleNamespace(content='{"kind":"none","quotes":[]}')))
    assert await reply._fitting_draft(280, subject=card, parent_text=question) == answer


async def test_a_figure_about_the_account_must_stand_in_its_facts(monkeypatch):
    from types import SimpleNamespace

    from kazma_core.x_api.account_voice import unknown

    card = Subject(id="home", match=("Pine",), side="support", target="Pine", account_voice="we")
    monkeypatch.setattr(reply, "draft_reply", AsyncMock(return_value="We close at 8."))
    monkeypatch.setattr(reply, "x_chat", AsyncMock(return_value=SimpleNamespace(
        content='{"kind":"supported","quotes":["We close at 6."]}')))
    result = await reply._fitting_draft(280, subject=card, parent_text="When do you close?",
                                        knowledge_notes="We close at 6.")
    assert result == unknown("When do you close?")
