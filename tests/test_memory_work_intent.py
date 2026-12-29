"""Only requests for memory work should steer the latest turn."""

from __future__ import annotations

import pytest

from kazma_core.agent import turn_input as turn

_PAYLOAD = "payload " * 200
_HEADER = "ShipX memory:\nOverview of ShipX\n" + _PAYLOAD

# (turn mode, includes a save)
_REQUESTS = {
    ("continue", False): ["resume", "كمّل"],
    ("store", True): ["My new address is Block 4 Salmiya, save it to memory", "I moved to Salmiya, please remember that", "This is important, save it to your memory",
        "عنواني الجديد السالمية قطعة ٤، احفظه في الذاكرة", "رقم سيارتي ١٢٣٤٥، احفظيه بالذاكرة", "Yes, save it to memory", "Sure, save this to memory", "Please, remember this?",
        "ممكن، تتذكر إني في زين؟", "Good morning, save this to memory: ...", "Great, remember that I like it short.", "السلام عليكم، احفظ هذا في الذاكرة: ...",
        "مرحبا، احفظ هذا في الذاكرة", "صباح الخير، احفظ هذا في الذاكرة", "نعم، احفظه في الذاكرة", "تمام، احفظه في الذاكرة", "شكرا، احفظه في الذاكرة",
        "Good morning save this to memory", "Hi Kazma,\n\nRemember that we are meeting tomorrow.", "هلا كاظمه،\n\nتذكر إني في زين الحين", "صباح الخير احفظه بالذاكرة",
        "Block 4, Salmiya, could you save it to memory?", "غيرت شغلي، ممكن تحفظ هذا بالذاكرة؟", "نص\n\nتذكر إني في زين الحين", "Text\n\nRemember I work at Zain now.",
        "Text\n\nRemember that.", "نص\n\nتذكر هذا", "احفظ هذا", "My email is me@example.org\n\nSave this to memory", "حطه في الذاكرة", "حط هذا في الذاكرة",
        "حطي هالمعلومة بالذاكرة", "ضيف هذا للذاكرة", "أضيفي هذه المعلومة إلى الذاكرة", "ممكن تتذكر هذا العنوان؟", "هل يمكنك حفظ هذا في الذاكرة؟",
        "أريدك أن تتذكر أن مكتبي في السالمية", "أبيك تتذكر إني ما أحب البصل", "Memory:\n" + _PAYLOAD, "Can you remember that I don't eat meat?",
        "Could you remember this address?", "Please remember this address?", "Can you please remember this for me?",
        "I'd like you to remember that my office is on the 5th floor.", "Hey Kazma, remember that I moved to Salmiya.", "Kazma, save this to memory: I moved to Salmiya.",
        "Ok remember this for next time: no onions.", "Add my new phone number to memory: 555 0100", "Save what we discussed today to memory", "Save this recipe to memory",
        "Save my wife's birthday to memory, it's 12 May", "Also remember that he's vegetarian.", "Thanks! Now remember that the invoice is paid.",
        "Store everything I told you about the trip in memory", "My sister's name is Noura. Remember that.", "My new address is Block 4, Salmiya. Save it to memory.",
        "I changed jobs, I work at Zain now. Please remember this.", "text\n\nSave this to memory.", "Read this article and save the key points to memory",
        "Summarize this and save it to memory", "Check my calendar for tomorrow and save it to memory", "Keep in mind I'm vegetarian.", "يا كاظمه احفظي هذا في الذاكرة",
        "احفظ هذا في ذاكرتك", "احفظي هذا في ذاكرتج", "حط ببالك إني نباتي", "ممكن تحفظ هالعنوان في الذاكرة؟", "ممكن تحفظين هذا في الذاكرة؟", "تقدرين تحفظين رقمي بالذاكرة؟",
        "هل يمكنك أن تحفظ هذا في الذاكرة؟", "أرجو أن تحفظ هذا في الذاكرة", "أبيج تحفظين هذا في الذاكرة", "لو سمحتي احفظي هذا في الذاكرة", "احفظ هالكلام في الذاكرة",
        "احفظ هالرقم بالذاكرة", "احفظ المعلومات هذي في الذاكرة", "احفظ رقم سيارتي في الذاكرة: ١٢٣٤٥", "احفظ عيد ميلاد زوجتي في الذاكرة، ١٢ مايو",
        "احفظ كل اللي قلته لك عن السفرة في الذاكرة", "عنواني الجديد السالمية قطعة ٤. احفظه في الذاكرة", "غيرت شغلي، أشتغل في زين الحين. احفظها بالذاكرة.",
        "نص\n\nاحفظ هذا في الذاكرة", "اقرأ هذا الملف واحفظه في الذاكرة", "لخص هذا واحفظه في الذاكرة", "Forget the old address. Remember that I moved to Salmiya.",
        "Please remember this address", "تذكّر أن اسمي عمر", "Could you save this to memory?", "ممكن تحفظ هذا في الذاكرة؟", "احفظ هذا في الذاكرة",
        "الذاكرة:\nمشروع السفينة\n" + "بيانات " * 200, "احفظ في الذاكرة أن اسمي عمر", "اكتب هذا في الذاكرة", "ابي منك تحفظ هذا في الذاكرة", "KCA memory:\n" + _PAYLOAD,
        "Save this address in memory", "احفظ عنواني في الذاكرة", "The gym opens at 6:30, remember that", "الباص رقم ١٢ يجي الساعة 7:40، احفظ هذا في الذاكرة",
        "The doctor said no salt for a month, save that to memory", "الدكتور قال ممنوع الملح شهر، احفظ هذا في الذاكرة", "My wife said she prefers tea, remember that",
        "My address: Block 4 Salmiya, save it to memory", "العنوان: السالمية قطعة ٤، احفظه في الذاكرة",
        "I have to reply to the landlord today.\n\nSave this to memory: the rent is 350 KD.", "لازم أكتب رد لدانة بكرة.\n\nتذكر إني فاضي بعد الخامسة",
        "Hi Claude,\n\nsave this to memory: I'm vegetarian", "Summarize this article and save the summary to memory", "Translate my address into Arabic and save it to memory",
        "Reply to Omar that I'll come. Save to memory that the dinner is on Friday.", "Proofread this paragraph, then save it to memory",
        "Could you summarize this contract and save the end date to memory?", "لخص هالمقال واحفظ الملخص في الذاكرة", "ترجم عنواني للإنجليزي واحفظه في الذاكرة",
        "رد على عمر إني بجي، واحفظ في الذاكرة إن العشاء يوم الجمعة", "اكتب رد لدانة بالموافقة. بعدين احفظ في الذاكرة إنها تبيع سيارتها", "احفظ هذا في الذاكرة، لا أمزح"],
    ("cleanup", False): ["Clean up your memory graph", "My memory graph is messy, clean it up", "Delete the junk nodes from the graph",
        "There are duplicate entities in the graph, please merge them", "Delete the nodes from memory", "احذف العقد من الذاكرة", "Merge duplicate entities", "نظّف الرسم البياني",
        "نظف الذاكرة من الكيانات المتكررة"],
    ("multi_part", True): ["Read my GitHub repos and save a summary to memory", "Read my projects and save them to memory", "اقرأ مشاريعي واحفظ الجديد في الذاكرة ثم قارنها",
        "Read my projects. Save them in memory.", "Read my GitHub projects, then save new facts to memory and compare them", "احفظ هذا في الذاكرة، وبعدها قارن المشاريع",
        "I have a GitHub token. Read my repos and save the results in memory", "Read my projects\nSave them to memory", "اقرأ مشاريعي\nاحفظها في الذاكرة"],
    ("multi_part", False): ["Read the GitHub repos and compare them", "اقرأ مشاريعي ثم قارنها", "Read and compare my projects", "اقرأ وقارن مشاريعي",
        "Read my resume and compare it to the job posting", "اقرأ سيرتي الذاتية وقارنها بالوظيفة"],
    ("normal", False): ["نظف الرسم البياني في الشريحة الرابعة", "ادمج الرسم البياني مع الجدول", "Clean up the graph on slide 4", "Merge the graph with the table",
        "تذكر المقالة أن الاجتماع غدا", "Save this to memory, no wait, don't.", "احفظ هذا الملف", "احفظ هذه الصورة", "احفظ هذا كملف وورد", "احفظ هذا على سطح المكتب", "Save this",
        "Memory management in Linux\n" + _PAYLOAD, "She told me, save this to memory", "Write a story about Ali, remember that he lives in Kuwait",
        "قالت لي، احفظ هذا في الذاكرة", "اكتب قصة عن عمر، تذكر أنه يحب السفر", "رد على رسالة دانة\n\nلا تنسى أن الاجتماع صار الساعة ٣",
        "شنو رايك بهالرسالة\n\nلا تنسى أن الاجتماع صار الساعة ٣", "هلا عمر،\n\nلا تنسى أن الفاتورة مستحقة غدا. اكتب رد مهذب.",
        "Hi Omar,\n\nRemember that we are meeting tomorrow.", "هلا عمر،\n\nتذكر إني في زين الحين", "Hi Omar,\n\nRemember that the invoice is due tomorrow. Write a polite reply.",
        "Hi Omar,\n\nRemember that my invoice is due. Write a polite reply.", "What do you think of this message\n\nRemember that my invoice is due",
        "رد على رسالة دانة\n\nتذكر إني في زين الحين", "Text\n\nRemember that the invoice is due", "نص\n\nلا تنسى أن الاجتماع صار الساعة ٣", "احذف عقد الإيجار القديم من المجلد",
        "احذف العقد القديم", "رتب عقد العمل في ملف وورد", "نظم العقد على شكل جدول", "احذف الرسم البياني من الصفحة الثالثة", "رتب الرسم البياني في العرض", "Delete the nodes",
        "Delete the nodes from the cluster", "Remove the graph from page 3 of the report", "Delete the graph on the second slide.", "Put the results in the graph",
        "Add the new sales to the graph.", "Save this to memory. Actually no, don't save it.", "احفظ هذا في الذاكرة. لا، لا تحفظه.", "Save this to memory and do not save it.",
        "احفظ هذا في الذاكرة ولا تحفظه.", "Save this to the memory card", "احفظ هذا على بطاقة الذاكرة", "Save this in memory of Dana", "Summarize this:\n\nSave it to memory",
        "لخص هذا:\n\nاحفظه في الذاكرة", "Hey, remember that film?", "يا كاظمه، تذكر هذا الفيلم؟", "احفظ هذا في ذاكرة الهاتف", "Read the note: remember this address",
        "Read this note:\n\nSave this to memory", "Don't remember this address", "Do not remember this address", "Do you remember this restaurant?", "Remember this?",
        "Do not merge any entities", "The graph is messy. Are there duplicate entities?", "How do I save this in memory?", "I remember that day",
        'Explain "remember this address"', '"Merge duplicate entities"', "Translate:\nSave this to memory\n" + _PAYLOAD, "Do not read my projects and save them in memory",
        "Great job!", "What's my job?", "My CV is on GitHub", "Read my GitHub repos", "لا تحفظ هذا في الذاكرة", "لا تحفظ في الذاكرة", "هل تذكر هذا العنوان؟",
        "شنو كان إيميل الطبيب؟", "تقرأ عربي؟", "الكيانات مكررة", "لا تدمج الكيانات", "اشرح «احفظ هذا في الذاكرة»", "«ادمج الكيانات»", "أكيد احفظ هالكذبة في الذاكرة، أمزح",
        "ترجم:\nاحفظ هذا في الذاكرة\n" + "بيانات " * 200, "Explain memory:\n" + _PAYLOAD, "Remember this, just kidding!", "احفظ هذا في الذاكرة، أمزح",
        "Read my projects, save them in memory?", "اقرأ مشاريعي، احفظها في الذاكرة؟", "Merge the branches. Are there entities?", "ادمج الملفات التي تصف الكيانات",
        "Merge the changes into a file on entities", "Read my repos and don't save them to memory", "Read my repo called 'Alpha and save this to memory'",
        "احفظ هذا الملف على الجهاز", "انا ما ابيك تحفظ هذا في الذاكرة", "انا لا ابيك تقرا مشاريعي وتحفظها في الذاكرة", "أنا عندي توكن جيت هب وما أبيك تحفظ هذا في الذاكرة",
        "Remember this and that?", "تذكر هذا وذاك؟", "The graph is messy. Delete duplicates?", "Save the file but not in memory.", "Save the draft locally instead of in memory.",
        "احفظ هذا في الملف وليس في الذاكرة", "احفظ هذا الملف ولا تحفظه في الذاكرة", "Save this not in memory", "احفظ عنواني في الملف وليس في الذاكرة",
        "Read my repo called ‘Alpha and save this to memory’", "Read my repo called `Alpha and save this to memory`", "اقرأ مشروعي المسمى `ألف واحفظ هذا في الذاكرة`",
        "EXPLAIN memory:\n" + _PAYLOAD, "TRANSLATE memory:\n" + _PAYLOAD, "Save this to memory, never mind", "Save it to memory, actually no", "احفظها في الذاكرة، لا خلاص",
        "احفظ هذا في الذاكرة. لا لا، انسى الموضوع", "My boss says hi, remember to call Omar", "Dana wrote that she's late, save the file to memory card",
        "قال المدير، احفظ هذا في الذاكرة", "Translate this and don't save it to memory", "ترجم هذا ولا تحفظه في الذاكرة", "Translate: come home and save it to memory",
        "ترجم: ارجع البيت واحفظه في الذاكرة", "Reply to Omar that he should save it to memory", "Fix the bug and save it to the memory card",
        "Shorten this text and save it to memory, never mind"],
}


@pytest.mark.parametrize("text,mode,save", [(s, *key) for key, rows in _REQUESTS.items() for s in rows])
def test_memory_request(text, mode, save):
    assert turn.classify_turn_intent(text, use_embedding_drift=False) == mode
    assert turn.is_memory_store_intent(text) == save
    assert turn.is_memory_graph_cleanup_intent(text) == (mode == "cleanup")
    assert turn.is_multi_part_memory_work(text) == (mode == "multi_part")


@pytest.mark.parametrize("request_line", ["Remember that my office is in Salmiya.", "تذكري أن مكتبي في السالمية."])
def test_remember_focus(request_line):
    assert request_line in turn.extract_store_focus_query("Thanks!\n" + request_line)


@pytest.mark.asyncio
@pytest.mark.parametrize("text,mode,label", [
    ("Do you remember this?", "normal", ""), ("لا تحفظ هذا في الذاكرة", "normal", ""),
    (_HEADER, "store", "MEMORY STORE TASK"), ("ادمج الكيانات المتكررة في الذاكرة", "cleanup", "MEMORY GRAPH CLEANUP TASK"),
    ("Read my GitHub projects and compare them", "multi_part", "MULTI-PART TASK"),
    ("Save the draft locally instead of in memory.", "normal", ""), ("احفظ هذا الملف ولا تحفظه في الذاكرة", "normal", ""),
    ("اقرأ مشروعي المسمى `ألف واحفظ هذا في الذاكرة`", "normal", ""), ("EXPLAIN memory:\n" + _PAYLOAD, "normal", ""),
    ("Read my projects\nSave them to memory", "multi_part", "MULTI-PART TASK"),
    ("اقرأ مشاريعي\nاحفظها في الذاكرة", "multi_part", "MULTI-PART TASK"),
    ("Yes, save it to memory", "store", "MEMORY STORE TASK"), ("نعم، احفظه في الذاكرة", "store", "MEMORY STORE TASK"),
    ("رد على رسالة دانة\n\nلا تنسى أن الاجتماع صار الساعة ٣", "normal", ""),
])
async def test_supervisor_focus_and_instruction(monkeypatch, text, mode, label):
    from tests._no_models import keep_models_out
    from tests.test_long_runs_stage3c_approvals_parking import _drive_supervisor

    keep_models_out(monkeypatch)
    priority = turn.latest_turn_priority_note
    seen = []

    def capture(**kwargs):
        note = priority(**kwargs)
        seen.append((kwargs["focus"], note))
        return note

    monkeypatch.setattr(turn, "latest_turn_priority_note", capture)
    state = await _drive_supervisor("synthetic-focus", text)
    assert state["intent_mode"] == mode
    [(focus, note)] = seen
    if not label:
        assert not focus and note == priority()
        return
    assert label in note
    assert focus == state["task_goal_summary"] and focus in note
    assert 0 < len(focus) <= 240
    if text == _HEADER:
        assert "ShipX" in focus and "payload" not in focus
    else:
        assert "memory_store" not in note and "PAT/token" not in note
