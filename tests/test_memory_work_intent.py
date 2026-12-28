"""Only requests for memory work should steer the latest turn."""

from __future__ import annotations

import pytest

from kazma_core.agent import turn_input as turn

_HEADER = "ShipX memory:\nOverview of ShipX\n" + "payload " * 200
_AR_HEADER = "الذاكرة:\nمشروع السفينة\n" + "بيانات " * 200


@pytest.mark.parametrize(
    "text",
    [
        "Don't remember this address", "Do not remember this address",
        "Do you remember this restaurant?", "Remember this?",
        "Do not merge any entities", "The graph is messy. Are there duplicate entities?",
        "How do I save this in memory?", "I remember that day",
        'Explain "remember this address"', '"Merge duplicate entities"',
        "Translate:\nSave this to memory\n" + "payload " * 200,
        "Do not read my projects and save them in memory",
        "Great job!", "What's my job?", "My CV is on GitHub", "Read my GitHub repos",
        "لا تحفظ هذا في الذاكرة", "لا تحفظ في الذاكرة", "هل تذكر هذا العنوان؟",
        "شنو كان إيميل الطبيب؟", "تقرأ عربي؟", "الكيانات مكررة", "لا تدمج الكيانات",
        "اشرح «احفظ هذا في الذاكرة»", "«ادمج الكيانات»", "أكيد احفظ هالكذبة في الذاكرة، أمزح",
        "ترجم:\nاحفظ هذا في الذاكرة\n" + "بيانات " * 200,
        "Explain memory:\n" + "payload " * 200,
        "Remember this, just kidding!", "احفظ هذا في الذاكرة، أمزح",
        "Read my projects, save them in memory?", "اقرأ مشاريعي، احفظها في الذاكرة؟",
        "Merge the branches. Are there entities?", "ادمج الملفات التي تصف الكيانات",
        "Merge the changes into a file on entities", "Read my repos and don't save them to memory",
        "Read my repo called 'Alpha and save this to memory'", "احفظ هذا الملف على الجهاز",
        "انا ما ابيك تحفظ هذا في الذاكرة", "انا لا ابيك تقرا مشاريعي وتحفظها في الذاكرة",
        "أنا عندي توكن جيت هب وما أبيك تحفظ هذا في الذاكرة",
        "Remember this and that?", "تذكر هذا وذاك؟", "The graph is messy. Delete duplicates?",
        "Save the file but not in memory.", "Save the draft locally instead of in memory.",
        "احفظ هذا في الملف وليس في الذاكرة", "احفظ هذا الملف ولا تحفظه في الذاكرة",
        "Save this not in memory", "احفظ عنواني في الملف وليس في الذاكرة",
        "Read my repo called ‘Alpha and save this to memory’",
        "Read my repo called `Alpha and save this to memory`",
        "اقرأ مشروعي المسمى `ألف واحفظ هذا في الذاكرة`",
        "EXPLAIN memory:\n" + "payload " * 200, "TRANSLATE memory:\n" + "payload " * 200,
    ],
)
def test_ordinary_turn_does_not_start_memory_work(text):
    assert turn.classify_turn_intent(text, use_embedding_drift=False) == "normal"
    assert not turn.is_memory_store_intent(text)
    assert not turn.is_memory_graph_cleanup_intent(text)
    assert not turn.is_multi_part_memory_work(text)


@pytest.mark.parametrize(
    ("text", "mode"),
    [
        ("resume", "continue"), ("كمّل", "continue"),
        ("Please remember this address", "store"), ("تذكّر أن اسمي عمر", "store"),
        ("Could you save this to memory?", "store"), ("ممكن تحفظ هذا في الذاكرة؟", "store"),
        ("احفظ هذا في الذاكرة", "store"), (_AR_HEADER, "store"),
        ("Merge duplicate entities", "cleanup"), ("نظّف الرسم البياني", "cleanup"),
        ("Read my projects and save them to memory", "multi_part"),
        ("اقرأ مشاريعي واحفظ الجديد في الذاكرة ثم قارنها", "multi_part"),
        ("Read the GitHub repos and compare them", "multi_part"),
        ("اقرأ مشاريعي ثم قارنها", "multi_part"),
        ("Read my projects. Save them in memory.", "multi_part"),
        ("Read and compare my projects", "multi_part"), ("اقرأ وقارن مشاريعي", "multi_part"),
        ("Read my resume and compare it to the job posting", "multi_part"),
        ("اقرأ سيرتي الذاتية وقارنها بالوظيفة", "multi_part"),
        ("Read my GitHub projects, then save new facts to memory and compare them", "multi_part"),
        ("احفظ في الذاكرة أن اسمي عمر", "store"),
        ("نظف الذاكرة من الكيانات المتكررة", "cleanup"),
        ("اكتب هذا في الذاكرة", "store"), ("ابي منك تحفظ هذا في الذاكرة", "store"),
        ("احفظ هذا في الذاكرة، وبعدها قارن المشاريع", "multi_part"),
        ("I have a GitHub token. Read my repos and save the results in memory", "multi_part"),
        ("KCA memory:\n" + "payload " * 200, "store"),
        ("Save this address in memory", "store"), ("احفظ عنواني في الذاكرة", "store"),
        ("Read my projects\nSave them to memory", "multi_part"),
        ("اقرأ مشاريعي\nاحفظها في الذاكرة", "multi_part"),
    ],
)
def test_real_request_keeps_its_mode(text, mode):
    assert turn.classify_turn_intent(text, use_embedding_drift=False) == mode


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "mode", "label"),
    [
        ("Do you remember this?", "normal", ""),
        ("لا تحفظ هذا في الذاكرة", "normal", ""),
        (_HEADER, "store", "MEMORY STORE TASK"),
        ("ادمج الكيانات المتكررة في الذاكرة", "cleanup", "MEMORY GRAPH CLEANUP TASK"),
        ("Read my GitHub projects and compare them", "multi_part", "MULTI-PART TASK"),
        ("Save the draft locally instead of in memory.", "normal", ""),
        ("احفظ هذا الملف ولا تحفظه في الذاكرة", "normal", ""),
        ("اقرأ مشروعي المسمى `ألف واحفظ هذا في الذاكرة`", "normal", ""),
        ("EXPLAIN memory:\n" + "payload " * 200, "normal", ""),
        ("Read my projects\nSave them to memory", "multi_part", "MULTI-PART TASK"),
        ("اقرأ مشاريعي\nاحفظها في الذاكرة", "multi_part", "MULTI-PART TASK"),
    ],
)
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
        assert not focus
        assert note == priority()
        return
    assert label in note
    assert focus == state["task_goal_summary"] and focus in note
    assert 0 < len(focus) <= 240
    if mode == "store":
        assert "ShipX" in focus and "payload" not in focus
    else:
        assert "memory_store" not in note and "PAT/token" not in note
