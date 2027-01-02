"""The Read-only switch pins the lock without a question, and Arabic does too.

"review only, don't change anything" locks a turn in both languages. The
same thing-scoped exemption as English: a change that names what is outside
does not lock the whole turn.
"""

from __future__ import annotations

import asyncio

import pytest

from kazma_core.agent import plan_mode
from kazma_core.agent.task_check import _read_only_question_due
from kazma_core.agent.task_ledger import LedgerStep, TaskLedger
from kazma_core.agent.turn_input import parse_hard_constraints, pin_read_only
from tests._growth import stays_linear
from tests.test_outside_text_delegation import _chat_graph
from tests.test_outside_text_fetch import _cards, _Script, _turn, gate_on  # noqa: F401


@pytest.mark.parametrize("text", [
    "اطلاع فقط", "لِلْقِـراءَة فَقَط", "بس اقرئي", "بس راجعوا", "بس شوفي", "لا تغيري شيئًا",
    "لا تعدلين أي شي", "لا تكتبوا شيئا", "لا تحذفون الملفات", "لا تلمس الملف", "لا تعدل الكود",
    "لا تسوين اي تعديل", "لا تسوون أي تعديل", "من دون أي تغيير", "دون تعديل", "بدون أي تعديل",
    "من غير تغيير", "لا تغير أي شيء خارج هذا المجلد، للقراءة فقط", "ترجم «لا تعدل شي»، بس شوف",
    "بس اقرؤوا", "ترجم بدون تعديل", "لا تعدل الملف الآن", "لا تغيروا أي شيء", "لا تلمسن الكود",
    "Translate: don't change anything", 'Explain "read only"', "Read only is not enough",
])
def test_whole_turn_locks(text):
    assert "read_only" in parse_hard_constraints(text)


@pytest.mark.parametrize("text", [
    "ترجم: لا تغير أي شيء", "ترجمي «لا تعدلي شي»", "«لا تغير أي شيء»", "اشرح عبارة للقراءة فقط",
    "للقراءة فقط لا تكفي", "لا تلمس الملف الأول واكتب الثاني", "لا تعدل أي شي خارج المجلد",
    "لا تغير الملف a.txt وعدل الثاني", "لا تكتب الملف رقم ٢", "مثال: للمراجعة فقط",
])
def test_mentions_and_scoped_limits(text):
    assert "read_only" not in parse_hard_constraints(text)


@pytest.mark.parametrize("locked,examples", [
    (False, "ارسل الرسالة بدون تعديل|ارسلي الرسالة بدون تعديل|ارسلوا الرسالة بدون تعديل"),
    (False, "انسخ الملف كما هو بدون تغيير|انسخي الملف كما هو بدون تغيير|انسخوا الملف كما هو بدون تغيير"),
    (False, "انشر النص من دون أي تعديل|انشري النص من دون أي تعديل|انشروا النص من دون أي تعديل"),
    (False, "احفظ النص بدون تغيير في ملف جديد|ترجم الرسالة بدون تغيير المعنى|اكتب الملف بدون تغيير الاسم"),
    (False, "حول الملف الى pdf بدون تغيير التنسيق|خل الملف للقراءة فقط|اجعل الملف للقراءة فقط في ويندوز"),
    (False, "اضف مستخدم له صلاحية القراءة فقط|عطه صلاحية للاطلاع فقط|غير الالوان بدون تغيير الحجم"),
    (False, "ارسل له الملف للاطلاع فقط|اكتب تقرير للمراجعة فقط|لا تكتب شي طويل|لا تكتب الكود بالعربي"),
    (False, "لا تحذف شيئا من النص وترجمه|صحح الاملاء ولا تغير شيئا آخر|صحح الاخطاء الاملائية فقط ولا تغير شي ثاني"),
    (False, "راجعيها ثم ارسليها بدون تعديل|شوفه ودزه بدون تغيير|اقرأه بعدين احفظه بدون تغيير"),
    (True, "شوف الملف بدون ما تعدل|شوفي الملف بدون ما تعدلين|شوفوا الملف بدون ما تعدلون"),
    (True, "افحص المشروع من غير ما تغير شيء|افحصي المشروع من غير ما تغيرين شيء|افحصوا المشروع من غير ما تغيرون شيء"),
    (True, "راجعه بدون أي تعديلات|راجعيه بدون أي تعديلات|راجعوه بدون أي تعديلات"),
    (True, "لا تسوي اي تعديلات|لا تسوين اي تعديلات|لا تسوون اي تعديلات"),
    (True, "بس اقرأه|بس اقرئيه|بس اقرؤوه"),
    (True, "لا تكتب أي ملف|لا تكتبي أي ملف|لا تكتبوا أي ملف"),
    (True, "ما ابيك تعدل شي|ما ابيك تعدلين شي|ما ابيكم تعدلون شي"),
    (True, "لا ابيك تغير شي في الملف|ما ابغاك تكتب شي|ما اريدك تعدل الكود|من دون ما تغير شي بالمشروع"),
    (True, "لا تحذف أي ملف رجاء|لا تعدل أي ملف من فضلك|لا تغير شي بالكود لو سمحت|لا ترسل، عطني رايك بدون تعديل"),
    (True, "اشرح وضع السوق بدون تعديل|ترجم النص بدون تغيير|راجعها ولا ترسلها، للقراءة فقط"),
    (True, "طالع الكود بس لا تعدل عليه شي|مابي تعدل شي، بس عطني ملاحظاتك|وضع القراءة فقط من فضلك|راجع العقد. بدون تعديل"),
    (False, "ذكرني بكرة الساعة ٥ بدون أي تغيير|ابي ملف pdf للقراءة فقط|وش يعني وضع القراءة فقط|كيف اخلي الملف للقراءة فقط"),
    (False, "طلع لي نسخة pdf من العقد بدون تعديل|هل الملف للقراءة فقط؟|رد على سارة ولا تكتب شي عن السعر"),
    (False, "ركبي البرنامج بدون تعديل|نزلوا الملف للاطلاع فقط|اعطه صلاحية القراءة فقط|راجعه وخلّه للقراءة فقط"),
])
def test_arabic_review_scope(locked, examples):
    for text in examples.split("|"):
        assert ("read_only" in parse_hard_constraints(text)) is locked, text


def test_action_beyond_the_preview():
    preview = "راجع الملف، بدون تعديل"
    assert "read_only" not in parse_hard_constraints(preview, full_message=preview + "، ثم أرسله")


@pytest.mark.parametrize("text,planning,card", [
    ("راجع الملف، للقراءة فقط", False, False), ("Review the file, read only", False, False),
    ("راجع الملف", False, True), ("نفّذي الخطة", True, True), ("لا تنفذ الخطة", True, False),
    ("ارسل الرسالة بدون تعديل", False, True), ("شوف الملف بدون ما تعدل", False, False),
])
def test_write_proposed_in_compiled_graph(gate_on, text, planning, card):
    from kazma_core.agent.tool_registry import LocalToolRegistry

    ran = []

    async def write(path: str, content: str) -> str:
        ran.append(path)
        return "ok"

    async def send(target_id: str, text: str) -> str:
        ran.append(target_id)
        return "ok"

    offered = set()

    class Model(_Script):
        async def chat(self, *, tools=None, **kwargs):
            offered.update(t["function"]["name"] for t in tools or [])
            return await super().chat(tools=tools, **kwargs)

    registry = LocalToolRegistry(include_builtins=False)
    registry.register_function("file_write", write, description="Write a file")
    registry.register_function("send_message", send, description="Send a message")
    call = ("send_message", {"target_id": "telegram:123", "text": "hi"}) if text.startswith("ارسل") else (
        "file_write", {"path": "note.txt", "content": "hi"})
    script = Model([[call]])
    if planning:
        plan_mode.enable_plan_mode("t-fetch")
    try:
        snap = asyncio.run(_turn(_chat_graph(script, registry), script, text))
        assert script.step == 1 and not ran
        assert [c["tool"] for c in _cards(snap)] == ([call[0]] if card else [])
        assert call[0] in offered if card else not offered.intersection({"file_write", "send_message"})
        assert ("read_only" in snap.values["hard_constraints"]) is not card
        assert plan_mode.is_plan_mode("t-fetch") == (planning and not card)
    finally:
        plan_mode.disable_plan_mode("t-fetch")


def test_arabic_review_only_locks_the_turn() -> None:
    locked = parse_hard_constraints("مراجعة فقط، لا تغيّر أي شيء")
    assert "read_only" in locked
    plain = parse_hard_constraints("لا تغيّر شيئاً")
    assert "read_only" in plain


def test_arabic_change_outside_does_not_lock() -> None:
    """Negative control: the exemption, same as "don't change anything outside"."""
    assert "read_only" not in parse_hard_constraints("لا تغيّر أي شيء خارج هذا المجلد")
    assert "read_only" not in parse_hard_constraints("don't change anything outside this folder")
    assert "read_only" in parse_hard_constraints("don't change anything")


def test_the_switch_pins_the_lock_and_does_not_ask() -> None:
    state: dict = {"hard_constraints": []}
    pin_read_only(state)
    assert state["read_only_pinned"] is True
    assert "read_only" in state["hard_constraints"]
    ledger = TaskLedger(
        thread_id="t",
        steps=[LedgerStep(text="Write the file", status="pending", id="s1", kind="write")],
    )
    assert _read_only_question_due(state, ledger) is False
    # The phrase lock, with no switch, still asks.
    asked = {"hard_constraints": ["read_only"]}
    assert _read_only_question_due(asked, ledger) is True


def test_the_audit_pattern_stays_linear() -> None:
    from kazma_core.agent.turn_input import _AR_AUDIT_ONLY_RE, _AUDIT_ONLY_RE

    assert stays_linear(_AUDIT_ONLY_RE.search, lambda n: "don't change " * n, 80, 4)
    assert stays_linear(_AR_AUDIT_ONLY_RE.search, lambda n: "لا تغير " * n, 80, 4)


def test_a_read_only_turn_keeps_the_plan_tool_and_drops_writes() -> None:
    """Spec section 13: under the read-only lock the model gets the read tools
    plus ``task_plan``. Its "write" tier made the strict allowlist drop it, so
    a read-only long task never started (live burn-in, 2026-12-08). The
    control: a real write stays out."""
    from kazma_core.agent.turn_input import filter_tools_for_constraints

    def _tool(name: str) -> dict:
        return {"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}

    locked = parse_hard_constraints("Read only: change nothing.")
    assert "read_only" in locked
    kept = filter_tools_for_constraints(
        [_tool("task_plan"), _tool("file_write"), _tool("web_search")], locked
    )
    names = [t["function"]["name"] for t in kept]
    assert "task_plan" in names and "web_search" in names
    assert "file_write" not in names
