"""Reject leaked tool markup as final answers (2026-08-03 DSML leak)."""

from __future__ import annotations

import pytest

from kazma_core.agent.graph_builder import is_unusable_assistant_content


def test_dsml_tool_leak_is_unusable():
    junk = (
        "The kazma CLI has no memory subcommand… Let me probe whether "
        "the proper memory tooling is now exposed:\n\n"
        "<|DSML|tool_calls>\n"
        '<|DSML|invoke name="memory_list_entities">\n'
        "</|DSML|invoke>\n"
        "</|DSML|tool_calls>"
    )
    assert is_unusable_assistant_content(junk) is True


def test_real_answer_is_usable():
    text = (
        "Status: partial.\n"
        "Found: one ShipX overview belief and a separate shipx concept entity.\n"
        "Not finished: deleting junk true/false entities — ask me to continue."
    )
    assert is_unusable_assistant_content(text) is False


def test_empty_unusable():
    assert is_unusable_assistant_content("") is True
    assert is_unusable_assistant_content(None) is True


def test_short_let_me_stub():
    assert is_unusable_assistant_content(
        "Let me probe whether the proper memory tooling is now exposed:"
    ) is True


@pytest.mark.parametrize("ar,en", [
    ("دعني أتحقق.", "Let me check."),
    ("دَعْنِي أَتَحَقَّقُ من ذلك.", "Let me verify that."),
    ("دعني أتأكد من الخبر.", "Let me verify the news."),
    ("خلني أفحص الملف.", "Let me check the file."),
    ("خلّني أشيّك على السعر.", "Let me check the price."),
    ("خليني أشوف.", "Let me look."),
    ("خليني أنظر في الأمر.", "Let me look into it."),
    ("دعني ألقي نظرة.", "Let me look."),
    ("خليني ألقي النظرة على السجل.", "Let me look at the log."),
    ("خلليني اشييك.", "Let me check."),
    ("دعني أتحقّـق…", "Let me check…"),
    ("خلني أشوف:", "Let me look:"),
    ("خلني أتأكد الآن.", "Let me verify now."),
    ("سأستخدم أداة البحث.", "I'll use the search tool."),
    ("سأستدعي الأداة الآن.", "I'll now call the tool."),
    ("سأشغّل الاختبار.", "I will run the test."),
    ("سوف الآن أستخدم البحث.", "I will now use search."),
    ("سوف أستدعي الأداة.", "I will call the tool."),
    ("راح أشغل الاختبارات.", "I'll run the tests."),
    ("راح الحين أستخدم web_search.", "I'll now use web_search."),
    ("الآن سأشغّل الأداة.", "I'll now run the tool."),
    ("سأشغغل الأداة.", "I'll run the tool."),
    ("الساعة ١٠:٣٠. دعني أتحقق من التقويم.", "It's 10:30. Let me check the calendar."),
    ("حسنًا، خلني أشوف.", "OK, let me look."),
    ("لحظة.\nدعني أتحقق من الحالة.", "One moment.\nLet me check the status."),
])
def test_progress_lines(ar, en):
    assert is_unusable_assistant_content(en)
    assert is_unusable_assistant_content(ar)


# The English rule already drops some genuine answers. Pin that decision
# separately so a conservative Arabic match never widens the English rule.
@pytest.mark.parametrize("ar,en,drops_en", [
    ("سأستخدم python3.", "I will use python3.", True),
    ("سأستخدم الزيت البارد.", "I'll use cold oil.", True),
    ("سوف أستدعي الطبيب.", "I will call the doctor.", True),
    ("راح أشغل الأغنية من أولها عشانك.", "I'll play the song from the start for you.", False),
    ("راح أشغل الغسيل بعدين.", "I'll start the laundry later.", False),
    ("راح أشغل الأدوات الكهربائية بعدين.", "I'll turn on the power tools later.", False),
    ("سوف أستدعي هذا البحث لإثبات الفكرة.", "I'll cite this study to prove the point.", False),
    ("سأشغل المنصب لمدة سنة كاملة.", "I will hold the post for a full year.", False),
    ("سأتحقق.", "I'll check.", False),
    ("سأتأكد الآن.", "I'll verify now.", False),
    ("راح أشيك الحين.", "I'll check now.", False),
    ("راح الحين أشوف الموضوع.", "I'll look into this now.", False),
    ("سألقي نظرة على الملف.", "I'll look at the file.", False),
    ("سأتحقق غداً الساعة ٩ وأخبرك", "I'll check tomorrow at 9 and tell you", False),
    ("راح أشوف الموضوع إذا رديت علي", "I'll look into it if you reply", False),
    ("سأشغّل الاختبار بعد ساعة.", "I'll run the test in an hour.", True),
    ("راح أشيك بكرة.", "I'll check tomorrow.", False),
    ("سوف أتأكد لاحقاً.", "I will verify later.", False),
    ("سأفحص الملف مساءً.", "I'll check the file this evening.", False),
    ("سأستخدم الأداة يوم الأحد.", "I'll use the tool on Sunday.", True),
    ("سأتأكد عند وصولك.", "I'll verify when you arrive.", False),
    ("سأتحقق حين تصل.", "I'll check when you arrive.", False),
    ("سأشغلها إذا طلبت.", "I'll run it if you ask.", True),
    ("سوف أستدعي الأداة إن وافقت.", "I will call the tool if you agree.", True),
    ("راح أشغل البرنامج لو تبي.", "I'll run the program if you want.", True),
    ("إذا أردت، دعني أتحقق.", "If you want, let me check.", True),
    ("دعني أعرف إذا احتجت شيئاً", "Let me know if you need anything", False),
    ("خلني أعرف رأيك.", "Let me know your opinion.", False),
    ("«دعني أتحقق.»", "“Let me check.”", True),
    ('"سأستخدم الأداة."', '"I will use the tool."', True),
    ("قال سأتحقق من الأمر", "He said I'll check it", False),
    ("قالت: خلني أشوف.", "She said: let me look.", True),
    ("كتب لي:\nدعني أتحقق.", "He wrote:\nLet me check.", True),
    ("دعني أتحقق، قال خالد.", "Let me check, said Khalid.", True),
    ("هل تريد أن أتحقق؟", "Do you want me to check?", False),
    ("سأتحقق الآن؟", "I'll check now?", False),
    ("خليني أشوف؟", "Let me look?", True),
    ("التحقق من الهوية خطوتان", "Identity verification takes two steps", False),
    ("الفحص اكتمل.", "The check is complete.", False),
    ("السعر دينار، وإذا تبي خلني أشيك على السعر بعد", "It's one dinar. If you want, let me check again", True),
    ("الحالة: جاهز. دعني أتحقق.", "Status: ready. Let me check.", True),
    ("الملخص: انتهينا. خلني أشوف.", "Summary:done. Let me look.", False),
    ("النتيجة: ٥. سأشغل الاختبار.", "Result:5. I'll run the test.", False),
    ("تم الحفظ. دعني أتأكد.", "Done saving. Let me verify.", False),
    ("وجدت الملف. خليني أشوف.", "Found:one file. Let me look.", False),
    ("اكتمل الفحص. سأشغل الأداة.", "Check completed. I'll run the tool.", False),
    ("انتهى البحث. دعني أتحقق.", "Search completed. Let me check.", False),
    ("دعني أتحقق. السعر ديناران.", "Let me check. It costs two dinars.", True),
    ("سأتحقق من ذلك وأخبرك غدا.", "I'll check that and tell you tomorrow.", False),
    ("تريدني أن أتحقق.", "You want me to check.", False),
    ("لن أتحقق من الملف.", "I won't check the file.", False),
    ("سيتحقق من الطلب.", "He'll check the request.", False),
    ("خلني أشوفك.", "Let me see you.", False),
    ("دعني أستخدم حاسوبك.", "Let me use your computer.", False),
    ("دعني أتحقق من السعر إن أحببت.", "Let me check the price if you'd like.", True),
    ("سأتحقق الأسبوع المقبل.", "I'll check next week.", False),
    ("سأستخدم هذه الطريقة لأنها أسرع.", "I'll use this method because it's faster.", True),
    ("سوف أفحص السيارة كل شهر.", "I will check the car every month.", False),
    ("سأتحقق قريباً.", "I'll check soon.", False),
    ("سأتحقق متى ما رديت.", "I'll check whenever you reply.", False),
    ("سأتأكد فور وصول الرد.", "I'll verify as soon as the reply arrives.", False),
    ("سأشغّل الاختبارات بشرط الموافقة.", "I will run the tests if approved.", True),
    ("سأتحقق من السعر وأرسل لك التفاصيل.", "I'll check the price and send details.", False),
    ("الحالة: ناجح.\nدعني أتحقق.", "Status:OK.\nLet me check.", False),
    ("Done. دعني أتحقق.", "Done. Let me check.", False),
])
def test_arabic_answers(ar, en, drops_en):
    assert is_unusable_assistant_content(en) is drops_en
    assert not is_unusable_assistant_content(ar)


@pytest.mark.parametrize("lead", ["دعني أتحقق", "Let me check"])
def test_progress_limits(lead):
    for length in (399, 400):
        assert is_unusable_assistant_content((". " + lead).rjust(length, "x")) is (length == 399)
    for tail in (80, 81):
        assert is_unusable_assistant_content(lead + " " + "x" * (tail - 1)) is (tail == 80)


def test_force_synthesis_is_declared_on_supervisor_state():
    """LangGraph drops undeclared state keys — force_synthesis must be declared."""
    from kazma_core.agent.state import SupervisorState, initial_supervisor_state

    assert "force_synthesis" in SupervisorState.__annotations__
    st = initial_supervisor_state()
    assert st.get("force_synthesis") is False
