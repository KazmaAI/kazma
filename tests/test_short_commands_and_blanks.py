"""Everyday turns, including similar words used for a different purpose."""
from __future__ import annotations

import pytest
from kazma_core.agent.intent.heuristics import has_several_asks
from kazma_core.agent.task_check import should_request_plan
from kazma_core.agent.turn_input import (
    classify_turn_intent,
    is_short_continuation,
    latest_turn_priority_note,
    prior_substantive_user_texts,
    unfilled_blanks,
)


def _cases(yes: str, no: str):
    return [(text, expected) for group, expected in ((yes, True), (no, False)) for text in group.split("|")]


@pytest.mark.parametrize("text, expected", _cases(
    "Continue.|go on!|Carry on…|keep going!!|continue please|continue the report|proceed with cleanup|"
    "Please resume the draft.|yes|retry now|Continue with the other step|go ahead|"
    "كمل!|كملي|كمّلوا…|اكمل|أكملي|استمر|استمري.|تابع|واصل|كمل لو سمحت|كملي الباقي|تابعوا الشرح،",
    "continue is a Python keyword|Should I continue?|don't continue|Continue, but use Python 3|"
    "next|Continue means go on|Resume is a noun|continue and email me|"
    "كلمة continue شنو معناها|هل أستمر؟|لا تكمل|كمل بس غير العنوان|"
    "تابع تعني شنو|واصل ثم اكتب ملخص|أكمل هذا المستند PDF|كمل ولا أوقف؟",
))
def test_continuation(text, expected):
    assert is_short_continuation(text) is expected, text


@pytest.mark.parametrize("text, expected", _cases(
    "Read it and save it|Open the file and edit it.|Save and share the notes|Read it, summarise it and save it|"
    "Check the date then call me|Can you read it then email me?|1) Find a cafe 2) book it|"
    "Compare them. Next, explain your choice.|Draft it, then revise it|Look at the logs, tell me what failed and fix it|"
    "Find the invoice and send it|"
    "لخصه وترجمه|افتح الملف وعدله|اقرأها ولخّصها وأرسلها|انسخهم واحفظهم|راجع العقد وبعدين دزه لي|"
    "دور على كتاب بعدها حطه بالسلة|١. رتب\n٢. اطبع|قارن ثم اختر|ترجم الرسالة وأرسلها|اكتبه وراجعه",
    "What happened then?|Where did you live then?|Who was in charge after that?|What then happened to her?|"
    "the causes and effects of inflation|Read the terms and conditions|Did you read and save it?|"
    "I read and translate books|What did the team do afterwards?|Then what happened?|Read and summarize this|"
    "Read status.txt and tell me the release status.|Open the file and translate it.|Check my mail and tell me what's new|"
    "شنو صار بعدها؟|وين كنت بعدين؟|ماذا حدث بعد ذلك؟|ومن وصل بعدها؟|شنو صار بعدها بالدوام؟|"
    "بعدين شصار؟|اشرح الأسباب والنتائج|افتح الملف والصورة|هو لخصه وترجمه|من كان الرئيس حينها؟|افتح الملف ولخصه|افحص العقد واشرحه لي|"
    "Review my draft and recommend changes|Open the file and check the date|اقرا الملف وقولي شنو الحالة|ممكن تفتح الملف وتلخصه",
))
def test_several_asks(text, expected):
    assert has_several_asks(text) is expected, text


@pytest.mark.parametrize("text, expected", _cases(
    "Find cafes in {{area}}|Send this to <your name>|Write an ad for [FILL IN]|Scope: <enter city>|"
    "Who lives in {{city}}?|Any questions?\nSearch {{area}} for shops|Name: [TODO]\nWhen can we meet?|"
    "Use this template: Dear {{name}}|Compare {{a}} with {{b}}|Book a room for [TBD]|"
    "دور لي مطاعم في {{المنطقة}}|راسل <أدخل الاسم>|سو إعلان عن [اكتب المنتج]|النطاق: <اكتب هنا>|"
    "وين أحصل {{المنتج}}؟|جاهز؟\nاجمع أسعار {{السلعة}}|الاسم: [اكتب]\nمتى نبدأ؟|"
    "عبّي النموذج: عزيزي {{الاسم}}|قارن {{الأول}} مع {{الثاني}}|احجز لي في <املأ الفندق>",
    "What does {{area}} mean?|Explain this tag: <your name>|Translate [FILL IN] into French|"
    "Please rewrite this: Hello {{name}}|Correct this line: Dear {{name}}|Show me `{{name}}`|"
    "```js\nconst t = '{{value}}';\n```|How do I use {{name}}?|Is {{city}} a placeholder?|"
    "Could you translate this template?\nName: {{name}}|"
    "شنو معنى {{المنطقة}}؟|اشرح لي <اكتب هنا>|ترجم لي [اكتب]|أعد صياغة: أهلا {{الاسم}}|"
    "صحّح الجملة: مرحبا {{اسم}}|هذي `[اكتب]` في الكود|~~~html\n{{عنوان}}\n~~~|"
    "شلون أستخدم {{اسم}}؟|{{الاسم}} شنو يعني؟|ممكن تترجم النص؟\nالاسم: {{اسم}}",
))
def test_blanks(text, expected):
    assert bool(unfilled_blanks(text)) is expected, text


@pytest.mark.parametrize("text, expected", _cases(
    "continue from step 3|proceed with option B|continue where you left off|continue in Arabic|continue and finish|"
    "yes, continue|ok go on|good, continue|continue and let me know when done|continue and don't stop|"
    "continue writing the story|go on with the story|retry without the cache|"
    "نعم كمل|يلا كمل|كمل من وين وقفت|كمل الخطوة ٢|كمل على نفس الطريقة|استمر في العمل|كمل بالعربي|كمل واخلص|"
    "ايه كمل|ماشي، كمل|كمل شغلك|كمل باقي الخطوات|تابع المهمه|واصل البحث",
    "go on vacation ideas|carry on luggage size|resume template for a nurse|continue vs break in C|continue?|"
    "go on to a new topic|كمل في موضوع ثاني|yes please|Yes.|OK!|ok same|thanks again|continue the essay about the old ships of Kuwait|"
    "كمل من هنا ولا أوقف|واصل المطار|تابع أسعار الذهب|تابع أخبار الكويت|تابع حسابي على تويتر|كمل الجملة: الصبر مفتاح|استمر المطر يومين",
))
def test_a_continuation_leads_on_and_names_nothing_new(text, expected):
    assert is_short_continuation(text) is expected, text


@pytest.mark.parametrize("text", (
    "Explain {{topic}} to a child|Translate {{text}} to Arabic|Rewrite <insert text here> in formal tone|"
    "Explain the history of {{city}}|Why is {{city}} famous?|What does <enter company> do?|Edit the file {{path}}|"
    "Proofread the following: [FILL IN]|اشرح {{الموضوع}} لطفل|ترجم {{النص}} للإنجليزي|صحح النص: <أدخل النص>|"
    "اشرح تاريخ {{المدينة}}|ليش {{المدينة}} مشهورة؟|عدل الملف <اكتب المسار>|"
    "Edit my CV:\nJob: {{job}}\nCompany: {{company}}|Rewrite my bio.\nName: {{name}}\nTone: friendly|"
    "Rewrite this message:\nShop: <your shop>\nTone: friendly|Find the meaning of {{word}}|Explain the text below.\n\nText: {{text}}\nLevel: easy|"
    "Edit the photo as follows: background {{color}}|What does {{word}} mean in {{language}}?|Explain it.\n1. Area: `[TODO]`|"
    "عدل سيرتي:\nالوظيفة: {{الوظيفة}}\nاللغة: العربية|صحح الخطة كالتالي: المدينة {{المدينة}} واليوم الأحد|"
    "عيد صياغة الإعلان:\nالمحل: <اكتب اسم المحل>\nاللغة: العربية|شنو معنى {{الكلمة}} باللغة {{اللغة}}؟"
).split("|"))
def test_a_template_with_an_editing_verb_still_waits_for_its_values(text):
    assert unfilled_blanks(text), text


@pytest.mark.parametrize("text, expected", _cases(
    "Search for flights and book the cheapest|Download the file, unzip it, and count the lines|"
    "What is 5+5, and then multiply by 3|Make a chart and add it to the report|Download, unzip and count the lines|"
    "Could you find a hotel and book it?|Open sales report and send it|"
    "افتح الملف وشغل البرنامج|لخص الملف ودور على الاسم|سوي جدول وحطه في ملف",
    "Open and close times of the mall|Explain copy and paste|Find the address and email of Ali|find and replace in Word|"
    "Explain how to create and send invoices|Write a script to download a file and unzip it|Explain read and write permissions|"
    "Explain how to record and edit videos|Read and write speed of SSDs|Do you read the mail and answer it?|"
    "Show me the edit and delete buttons|Check the news and update me|افتح الملف ودور على الاسم|Check my sent and draft mails|شوف وضع الطقس اليوم|ابحث عن مطاعم وكافيهات وغيرها|"
    "اكتب عن المرأة ودورها في المجتمع|اكتب عن الأسرة ودور المدرسة|اكتب عن قراءة وكتابة الأطفال|"
    "ابحث عن دراسة وشغل في دبي|اكتب وصفة شاي وسكر|اكتب عن الرياضة وغير ذلك",
))
def test_two_verbs_can_name_one_thing(text, expected):
    assert has_several_asks(text) is expected, text


def test_recall_and_plan():
    history = [{"role": "user", "content": t} for t in ("continue is a keyword", "تابعوا الشرح!")]
    assert prior_substantive_user_texts(history) == ["continue is a keyword"]
    assert classify_turn_intent("Continue.", task_status="in_progress") == "continue"
    # After a short answered question the task is "completed": every form of the word still goes on.
    for text, mode in _cases("continue|Continue.|go on|yes, continue|كمل!|كملي|نعم كمل|استمري", "yes|ok|again"):
        assert classify_turn_intent(text, task_status="completed") == ("continue" if mode else "normal"), text
    assert should_request_plan("لخصه وترجمه") and not should_request_plan("اقرأه ولخصه")
    assert not should_request_plan("What happened then?")


def test_only_missing_values_reach_the_note():
    text = "Use `{{example}}` for {{city}}.\n```\n{{code}}\n```\n{{city}}, {{date}}, {{name}}"
    missing = unfilled_blanks(text, limit=2)
    assert missing == ["{{city}}", "{{date}}"]
    assert "UNFILLED BLANKS" in latest_turn_priority_note(blanks=missing)


def test_a_question_does_not_hide_another_task():
    assert has_several_asks("What happened then? Then identify the witnesses.")
    assert has_several_asks("وين كنت بعدها؟ وبعدين حدد لي الوقت")
    assert has_several_asks("Do deep research on this, then recommend a museum.")
    assert not has_several_asks("I lived in Spain then moved to Italy.")
    assert not has_several_asks("كنت بالبيت وبعدين رحت الدوام")
    assert not has_several_asks("Do you read and translate books?")


def test_the_subject_of_the_question_matters():
    assert unfilled_blanks("What is {{city}}? Find a hotel in {{area}}") == ["{{area}}"]
    assert unfilled_blanks("شنو {{مدينة}}؟ ابحث في {{منطقة}}") == ["{{منطقة}}"]
    assert not unfilled_blanks("Can you please explain [TODO]?")
    assert not unfilled_blanks("ما المقصود بـ {{اسم}}؟")
    assert unfilled_blanks("Translate the report into {{language}}") == ["{{language}}"]
    assert unfilled_blanks("ترجم العقد إلى {{اللغة}}") == ["{{اللغة}}"]
