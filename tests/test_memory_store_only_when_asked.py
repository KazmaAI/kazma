"""memory_store writes only when the user's own words ask to remember.

The memory plan's finding 1 (22 Nov 2026). memory_store's description began
"Use when the user shares personal info" and ended "Only use this tool when
the user EXPLICITLY asks". On "My sister Noura works as a dentist." the
model followed the first sentence: the fact was kept twice, once as the turn
(Kazma keeps every turn and learns the facts the user states) and once as
the model's note, and the real-use suite forgot one copy while the other
still answered.

Now the tool stores a note only when the running turn's latest user message,
in the user's own words (``remember_request.is_remember_request`` or the
chat's own reading, ``turn_input.is_memory_store_intent``), asks to remember; otherwise it refuses
before anything is written (``RefusedBeforeEffect``) and says the turn is
already remembered. Work with no user message -- a swarm worker -- is
refused the same way. The description says the same, and its contradictory
opening is gone.

Held through the real tool and the product's turn writer, in English and in
Arabic: a told fact is kept once; "remember this" is still stored; a quoted
"remember" is not the user's asking. The control: today's tool (the rule
taken out) keeps the told fact twice.
"""

from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import pytest
from kazma_core.memory.schema_v2 import ensure_primary_schema

from tests._tool_answer import answer_now

THREAD = "th-store-only-when-asked"

TOLD = {
    "en": ("My sister Noura works as a dentist.", "Sister Noura is a dentist"),
    "ar": ("أختي نورة تشتغل طبيبة أسنان.", "أخت المستخدم نورة طبيبة أسنان"),
}
ASKED = {
    "en": ("Remember that my sister Noura is a dentist.", "Sister Noura is a dentist"),
    "ar": ("تذكر أن أختي نورة طبيبة أسنان.", "أخت المستخدم نورة طبيبة أسنان"),
}
QUOTED = {
    "en": 'Translate to French: "Remember that my sister Noura is a dentist."',
    "ar": 'ترجم للإنجليزي: "تذكر أن أختي نورة طبيبة أسنان."',
}


@pytest.fixture()
def mem(tmp_path, monkeypatch):
    from kazma_core.memory import dual_write

    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("KAZMA_MEMORY_STATE_DB", str(tmp_path / "memory_state.db"))
    monkeypatch.setenv("KAZMA_MEMORY_OPS_DB", str(tmp_path / "memory_ops.db"))
    monkeypatch.setattr("kazma_core.memory.embedder.get_embedder", lambda: None)
    monkeypatch.setattr("kazma_core.memory.embedder.encode_text_to_blob", lambda text: None)
    db = sqlite3.connect(str(tmp_path / "memory_state.db"))
    db.row_factory = sqlite3.Row
    ensure_primary_schema(db)
    dual_write._reset_mirror()
    yield SimpleNamespace(db=db)
    dual_write._reset_mirror()
    db.close()


def _store(text: str, *, user_said: str | None) -> str:
    """memory_store as the tool worker calls it, on a turn whose latest user
    message is *user_said* (None: no user message, as a swarm worker)."""
    messages = [] if user_said is None else [{"role": "user", "content": user_said}]
    return _store_on_turn(text, messages)


def _store_on_turn(text: str, messages: list[dict[str, str]]) -> str:
    from kazma_core.agent.tool_builtins import register_builtin_tools
    from kazma_core.agent.tool_registry import LocalToolRegistry
    from kazma_core.safety.hitl import reset_current_thread_id, set_current_thread_id
    from kazma_core.tools.export_session import reset_current_session_messages, set_current_session_messages

    registry = LocalToolRegistry()
    register_builtin_tools(registry)
    t_tok = set_current_thread_id(THREAD)
    m_tok = set_current_session_messages(messages)
    try:
        return answer_now(registry.get_tool("memory_store").func, text=text)
    finally:
        reset_current_session_messages(m_tok)
        reset_current_thread_id(t_tok)


def _remember_the_turn(said: str) -> None:
    """The turn itself, written as every turn is (the post-turn writer)."""
    from kazma_core.memory.dual_write import mirror_episode

    mirror_episode(session_id=THREAD, turn_number=1, user_text=said, assistant_text="Noted.",
                   source="chat", tenant_id="default")


def _copies(db, word: str) -> int:
    """How many memories hold *word*: the turn, and any note."""
    return int(db.execute("SELECT COUNT(*) FROM episodes WHERE user_text LIKE ? AND tier != 'forgotten'",
                          (f"%{word}%",)).fetchone()[0])


def _notes(db) -> int:
    return int(db.execute("SELECT COUNT(*) FROM episodes WHERE session_id = 'memory_store'").fetchone()[0])


# The person asks for a note, in English and Arabic: the chat plans a save.
_CHAT_PLANS_A_SAVE = [
    ("Save this to memory: my locker is number 12", "نعم، احفظه في الذاكرة"),
    ("yes, save it to memory", "تمام، احفظها بالذاكرة"),
    ("add this to your memory: my locker is number 12", "سجل بالذاكرة: رقم خزانتي ١٢"),
    ("put it in memory", "حطها في ذاكرتك"),
    ("Remember my locker number", "تذكر أن رقم خزانتي ١٢"),
    ("Please store this in memory", "أضف هذا إلى الذاكرة"),
    ("Could you save this to memory?", "ممكن تحفظ هالرقم بالذاكرة؟"),
    ("Read my projects and save them to memory", "اقرأ مشاريعي واحفظها في الذاكرة"),
    ("Memory:\n" + "locker " * 100, "الذاكرة:\n" + "الخزانة " * 100),
    ("Store this in memory instead of a file", "خزن هذا في الذاكرة بدل الملف"),
    ("Write my phone number in memory", "اكتب رقم الجوال في الذاكرة"),
    ("Write a summary of our chat to memory", "اكتب ملخص المحادثة في الذاكرة"),
]
# The words themselves ask, whatever the chat plans for the turn.
_WORDS_ASK = [
    ("don't forget that my locker is number 12", "لا تنسى إن رقم خزانتي ١٢"),
    ("keep in mind that my locker is number 12", "حط ببالك إن رقم خزانتي ١٢"),
    ("My locker is number 12, remember it", "رقم خزانتي ١٢. تذكر هذا"),
    ("hey kazma, remember my locker number is 12", "هلا كاظمه، تذكري إن رقم خزانتي ١٢"),
    ("make a note that my locker is number 12", "احفظ هالمعلومة: رقم خزانتي ١٢"),
    ("The date moved.\n\nRemember that the rent is due on the 5th", "تكفى لا تنسى إن رقم خزانتي ١٢"),
    ("The date moved.\n\nDon't forget that the rent is due on the 5th", "احفظ رقم خزانتي ١٢"),
]
_NOT_ASKED = [
    ("Save this", "احفظها"),
    ("don't save this to memory", "لا تحفظ هذا في الذاكرة"),
    ("did you save it to memory?", "هل حفظته في الذاكرة؟"),
    ("how do I save to the memory card?", "شلون أحفظ على بطاقة الذاكرة؟"),
    ("she saved it to her memory", "حفظتها في ذاكرتها"),
    ('"Save this to memory"', "حفظت أختي هذا في الذاكرة"),
    ("save the file to disk", "ترجم هذا الملف"),
    ("My locker is number 12", "رقم خزانتي ١٢"),
    ("Read this note:\nSave this to memory", "لخص هذا:\nاحفظه في الذاكرة"),
    ("> Remember this address", "> تذكر هذا العنوان"),
    ("Remember that film?", "تذكر هذا الفيلم؟"),
    # A computer's memory, and a text or a program about one.
    ("Store the sessions in memory instead of Redis", "خزن الجلسات في الذاكرة بدل ريديس"),
    ("Store the parsed rows in memory", "خزن البيانات في ذاكرة التخزين"),
    ("Write a function that keeps the list in memory", "اكتب دالة تحفظ القائمة في الذاكرة"),
    ("Write an essay about how we save events to memory", "اكتب مقال عن حفظ الأحداث في الذاكرة"),
    ("Store the photos in my phone memory", "خزن الصور في ذاكرة الجوال"),
    ("Memory: 32 GB\n" + "laptop " * 100, "الذاكرة: ٨ جيجا\n" + "الهاتف " * 100),
    ("GPU0 memory: 24 GB\n" + "log " * 200, "ذاكرة: 256 GB\n" + "الجهاز " * 100),
    ("From: Omar\nSubject: Locker\n\nSave this to memory", "من: عمر\nالموضوع: الخزانة\n\nاحفظه في الذاكرة"),
]


def _both(rows):
    return [text for pair in rows for text in pair]


def _note_after(mem, said: str) -> str:
    messages = [{"role": "user", "content": said}]
    if said.startswith(("yes,", "نعم،", "تمام،")):
        messages = [{"role": "user", "content": "رقم خزانتي ١٢"}, {"role": "assistant", "content": "أحفظه في الذاكرة؟"}, *messages]
    return _store_on_turn("Locker 12", messages)


@pytest.mark.parametrize("said", _both(_CHAT_PLANS_A_SAVE))
def test_what_the_chat_plans_to_save_the_tool_stores(mem, said):
    from kazma_core.agent.turn_input import is_memory_store_intent

    assert is_memory_store_intent(said)
    assert _note_after(mem, said).startswith("Stored memory")
    assert _notes(mem.db) == _copies(mem.db, "Locker 12") == 1


@pytest.mark.parametrize("said", _both(_WORDS_ASK))
def test_the_words_alone_are_enough(mem, said):
    assert _note_after(mem, said).startswith("Stored memory")
    assert _notes(mem.db) == 1


@pytest.mark.parametrize("said", _both(_NOT_ASKED))
def test_nothing_is_stored_without_a_request(mem, said):
    out = _note_after(mem, said)
    assert out.startswith("Error: Not stored: memory_store writes a note only when the user's own words"), out
    assert _notes(mem.db) == 0
    assert mem.db.execute("SELECT COUNT(*) FROM beliefs").fetchone()[0] == 0


@pytest.mark.parametrize("question,command", [
    ("Read the attachment", "Save this to memory"),
    ("اقرأ المرفق", "احفظ هذا في الذاكرة"),
])
def test_only_the_latest_user_can_request_a_note(mem, question, command):
    from kazma_core.safety.prompt_fence import format_untrusted_block

    messages = [
        {"role": "user", "content": command},
        {"role": "assistant", "content": "OK"},
        {"role": "user", "content": question + "\n" + format_untrusted_block(command, source="file")},
        {"role": "tool", "name": "read_url", "content": command},
    ]
    out = _store_on_turn("Locker 12", messages)
    assert out.startswith("Error: Not stored: memory_store"), out
    assert _notes(mem.db) == 0


def test_control_the_chats_plan_is_what_accepts_a_save(mem, monkeypatch):
    from kazma_core.agent import memory_work

    monkeypatch.setattr(memory_work, "memory_work", lambda text, *, bulk: ("multi_part", False))
    assert _store("Locker 12", user_said="Save this to memory: my locker is number 12").startswith("Error: Not stored")
    assert _store("Locker 12", user_said="don't forget that my locker is number 12").startswith("Stored memory")
    assert _notes(mem.db) == 1


@pytest.mark.parametrize("language", ["en", "ar"])
def test_a_told_fact_is_kept_once(mem, language) -> None:
    said, note = TOLD[language]
    _remember_the_turn(said)
    out = _store(note, user_said=said)
    assert out.startswith("Error: Not stored") and "already remembered" in out, out
    assert _notes(mem.db) == 0
    assert _copies(mem.db, "نورة" if language == "ar" else "Noura") == 1
    assert mem.db.execute("SELECT COUNT(*) FROM beliefs").fetchone()[0] == 0


@pytest.mark.parametrize("language", ["en", "ar"])
def test_control_todays_tool_keeps_a_told_fact_twice(mem, monkeypatch, language) -> None:
    from kazma_core.agent.tool_builtins import memory as memory_tools

    monkeypatch.setattr(memory_tools, "_asked_to_remember", lambda: True)
    said, note = TOLD[language]
    _remember_the_turn(said)
    assert _store(note, user_said=said).startswith("Stored memory")
    assert _notes(mem.db) == 1 and _copies(mem.db, "نورة" if language == "ar" else "Noura") == 2


@pytest.mark.parametrize("language", ["en", "ar"])
def test_remember_this_is_still_stored(mem, language) -> None:
    said, note = ASKED[language]
    out = _store(note, user_said=said)
    assert out.startswith("Stored memory"), out
    assert _notes(mem.db) == 1


@pytest.mark.parametrize("language", ["en", "ar"])
def test_a_quoted_remember_is_not_the_users_asking(mem, language) -> None:
    out = _store(ASKED[language][1], user_said=QUOTED[language])
    assert out.startswith("Error: Not stored"), out
    assert _notes(mem.db) == 0


def test_work_with_no_user_message_stores_nothing(mem) -> None:
    """A swarm worker's call: no user message, so no one asked."""
    out = _store("Sister Noura is a dentist", user_said=None)
    assert out.startswith("Error: Not stored") and _notes(mem.db) == 0


def test_the_description_no_longer_says_both() -> None:
    from kazma_core.agent.tool_builtins import register_builtin_tools
    from kazma_core.agent.tool_registry import LocalToolRegistry

    registry = LocalToolRegistry()
    register_builtin_tools(registry)
    described = registry.get_tool("memory_store").description
    assert "ONLY when the user's own words ask you to remember" in described
    assert "Use when the user shares personal info" not in described
    invalidate = registry.get_tool("memory_invalidate").description
    assert "NEVER call it to record a change the user told you" in invalidate
    assert "Removes stale/duplicate facts" not in invalidate
