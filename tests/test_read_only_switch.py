"""The Read-only switch pins the lock without a question, and Arabic does too.

"review only, don't change anything" locks a turn in both languages. The
same thing-scoped exemption as English: a change that names what is outside
does not lock the whole turn.
"""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from kazma_core.agent import plan_mode
from kazma_core.agent.state import SupervisorState, initial_supervisor_state
from kazma_core.agent.task_check import _read_only_question_due, _verify_pending_claims
from kazma_core.agent.task_ledger import LedgerStep, TaskLedger
from kazma_core.agent.turn_input import parse_hard_constraints, pin_read_only
from tests._growth import stays_linear
from tests.test_long_runs_stage2d_safety_and_acceptance import (
    _FakeResp, _RealPlanToolExecutor, _TC, _build_real_graph, _setup_env,
)
from tests.test_outside_text_delegation import _chat_graph
from tests.test_outside_text_fetch import _cards, _Script, _turn, gate_on  # noqa: F401
from tests.test_plan_steps_prove_and_settle import _state


@pytest.mark.parametrize("text", [
    "اطلاع فقط", "لِلْقِـراءَة فَقَط", "بس اقرئي", "بس راجعوا", "بس شوفي", "لا تغيري شيئًا",
    "لا تعدلين أي شي", "لا تكتبوا شيئا", "لا تحذفون الملفات", "لا تلمس الملف", "لا تعدل الكود",
    "لا تسوين اي تعديل", "لا تسوون أي تعديل", "من دون أي تغيير", "دون تعديل", "بدون أي تعديل",
    "من غير تغيير", "لا تغير أي شيء خارج هذا المجلد، للقراءة فقط", "ترجم «لا تعدل شي»، بس شوف",
    "اقرأ فقط", "لا تعدل شيئ", "بس اقرؤوا", "ترجم بدون تعديل", "لا تعدل الملف الآن", "لا تغيروا أي شيء", "لا تلمسن الكود",
    "Translate: don't change anything", 'Explain "read only"', "Read only is not enough",
])
def test_whole_turn_locks(text):
    assert "read_only" in parse_hard_constraints(text)


@pytest.mark.parametrize("text", [
    "ترجم: لا تغير أي شيء", "ترجمي «لا تعدلي شي»", "«لا تغير أي شيء»", "اشرح عبارة للقراءة فقط",
    "للقراءة فقط لا تكفي", "لا تلمس الملف الأول واكتب الثاني", "لا تعدل أي شي خارج المجلد",
    "لا تغير الملف a.txt وعدل الثاني", "لا تكتب الملف رقم ٢", "مثال: للمراجعة فقط",
    "مثال من الدرس: لا تعدل شي", "دز الملف read-only.txt لأحمد", "Save the notes to read-only.txt",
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
    (True, "ترجم النص بدون تغيير|راجعها ولا ترسلها، للقراءة فقط"),
    (True, "طالع الكود بس لا تعدل عليه شي|مابي تعدل شي، بس عطني ملاحظاتك|وضع القراءة فقط من فضلك|راجع العقد. بدون تعديل"),
    (False, "ذكرني بكرة الساعة ٥ بدون أي تغيير|ابي ملف pdf للقراءة فقط|وش يعني وضع القراءة فقط|كيف اخلي الملف للقراءة فقط"),
    (True, "لا أريدك أن تعدل شيئا، فقط اشرح|عندي مشكلة في المشروع. لا تغير أي شيء|الملف للقراءة فقط، لا تعدل شي"),
    (True, "ابي رايك بالعقد، بدون تعديل|هلا كاظمه، راجعي الملف بدون تعديل لو سمحتي|لا تلمس الكود، شنو سبب الخطأ؟"),
    (True, "خذ نظرة على الملف بدون تغيير|ابحث في الكود عن كلمة السر بدون تعديل|عطني ملخص عن المشروع بدون تعديل"),
    (False, "راجع الايميل بدون تعديل ورد عليه|اقرأ الملف بدون تعديل واغلقه|راجع الفاتورة بدون تعديل واعتمدها"),
    (False, "لا تعدل شي ورد على الايميل|لا تحذف شي، الغي الحجز|شوف الرقم بدون تعديل ودق عليه|اقرأه بدون تعديل وضع توقيعي"),
    (False, "لخص المقال بدون تغيير وجهة النظر|راجع التقرير بدون تعديل واضح في الأرقام|للقراءة فقط؟"),
    (False, "شوف الملف بدون تعديل and merge it|رد على هذا الايميل: حالة الملف: للقراءة فقط"),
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


def _input_keys(source):
    """Literal fields set by turn builders and the helpers that pin their inputs."""
    names = {"input_state", "initial_state", "graph_input", "graph_state", "_runtime_fields"}
    if any(s in source for s in ("initial_supervisor_state", "run_agent_turn(", "build_turn_working_memory")):
        names.add("state")  # In task_driver only graph_input goes in. state is the output.
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store):
            if getattr(node.value, "id", None) in names and isinstance(node.slice, ast.Constant):
                yield node.slice.value
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            target = node.targets[0] if isinstance(node, ast.Assign) else node.target
            if getattr(target, "id", None) in names and isinstance(node.value, ast.Dict):
                yield from (k.value for k in node.value.keys if isinstance(k, ast.Constant))
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "run_agent_turn":
            for kw in node.keywords:
                if kw.arg == "state" and isinstance(kw.value, ast.Dict):
                    yield from (k.value for k in kw.value.keys if isinstance(k, ast.Constant))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if getattr(node.func.value, "id", None) in names and node.func.attr in ("update", "setdefault"):
                yield from (k.arg for k in node.keywords if k.arg)
                for arg in node.args:
                    if isinstance(arg, ast.Dict):
                        yield from (k.value for k in arg.keys if isinstance(k, ast.Constant))
                    elif isinstance(arg, ast.Constant) and node.func.attr == "setdefault":
                        yield arg.value


def test_every_turn_input_has_a_graph_channel():
    from kazma_core.agent.turn_input import build_turn_working_memory

    fields = SupervisorState.__annotations__.keys()
    planted = "state = initial_supervisor_state()\nstate['lost'] = 1\ninput_state.update(extra=True)"
    assert set(_input_keys(planted)) - fields == {"lost", "extra"}
    keys = set(initial_supervisor_state()) | set(build_turn_working_memory("Read only"))
    root = Path(__file__).resolve().parents[1]
    for path in root.glob("kazma-*/kazma_*/**/*.py"):
        if path.parts[len(root.parts) + 1].endswith("_tests"):
            continue
        source = path.read_text(encoding="utf-8-sig")
        if any(s in source for s in ("initial_supervisor_state", "run_agent_turn(", "build_turn_working_memory",
                                     "graph_input[", "input_state[", "graph_input.", "input_state.")):
            keys.update(_input_keys(source))
    assert keys - fields == set()
    assert initial_supervisor_state()["read_only_pinned"] is False


class _Model:
    def __init__(self, calls, answer):
        self.calls, self.answer, self.answers = calls, answer, 0

    async def chat(self, *args, **kwargs):
        reply = self.calls.pop(0) if self.calls else self.answer
        if isinstance(reply, _TC):
            return _FakeResp(tool_calls=[reply])
        self.answers += 1
        return _FakeResp(content=reply)

    async def chat_stream(self, *args, **kwargs):
        from kazma_core.llm_stream import StreamDelta

        reply = await self.chat(*args, **kwargs)
        if reply.content:
            yield StreamDelta(content=reply.content)
        yield StreamDelta(response=reply)

    ainvoke = chat


@pytest.mark.parametrize("switch,tool,mode", [
    (True, "web_search", "claim"), (False, "web_search", "claim"),
    (True, "file_write", "answer"), (False, "file_write", "answer"),
    (True, "web_search", "answer"), (True, "web_search", "next"), (True, "web_search", "summary"),
])
def test_read_only_saved_turn(tmp_path, monkeypatch, switch, tool, mode):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from langgraph.checkpoint.memory import MemorySaver

    from kazma_ui.active_turns import reset_active_turns
    from kazma_ui.delivery import reset_turn_broker
    from kazma_ui.session_manager import reset_session_manager
    from kazma_ui.sse_chat import create_sse_chat_router
    from kazma_ui.turn_document import hydrate_message, text_of

    cs, tl = _setup_env(tmp_path, monkeypatch)
    reset_active_turns()
    reset_turn_broker()
    store = reset_session_manager()
    answer = "Login: example. Complete: true."
    steps = [{"title": f"Call {tool} once", "kind": "external"}]
    calls = [_TC("plan", "task_plan", {"action": "create", "steps": steps}),
             _TC("call", tool, {"path": "out.md"} if tool == "file_write" else {"q": "example"})]
    if mode == "claim":
        calls.append(_TC("done", "task_plan", {"action": "done", "step_id": "s1", "call_id": "call"}))
    if mode == "summary":
        answer = "The login is example, it was found in the search, and the check of the page is complete."
        steps.append({"title": "Summarize the findings", "kind": "synthesis"})
    if mode == "next":
        steps.append({"title": "Search again", "kind": "read"})
        calls.extend(["First search finished.", _TC("later", "web_search", {"q": "second"}),
                      _TC("done", "task_plan", {"action": "done", "step_id": "s2", "call_id": "later"})])

    try:
        executor = _RealPlanToolExecutor()
        executor.execute = AsyncMock(wraps=executor.execute)
        model = _Model(calls, answer)
        graph = _build_real_graph(model, executor=executor, checkpointer=MemorySaver())
        app = FastAPI()
        app.include_router(create_sse_chat_router(graph=graph, system_prompt="You are Kazma."))
        prompt = "Check the login." if switch else "Read only. Check the login."
        with TestClient(app) as client:
            resp = client.post("/api/chat/stream", json={"message": prompt, "session_id": "ro", "read_only": switch})
            assert "event: done" in resp.text, resp.text[-500:]
        session = store.get("ro")
        [row] = [hydrate_message(m) for m in session.messages if m["role"] == "assistant"]
        [plan] = tl.get_ledger_store().history(session.thread_id, limit=1)
        assert "file_write" not in [c.args[0] for c in executor.execute.await_args_list]
        assert not calls
        if mode == "claim":
            assert plan.task_state == "done" and plan.steps[0].evidence["call_id"] == "call"
        elif switch:
            assert plan.task_state == "done" and plan.steps[0].settled
            assert plan.steps[0].blocked_reason == "read-only lock kept by user"
            assert model.answers == 1 + (mode == "next")
            if mode == "summary":
                assert plan.steps[1].status == "done"
            if mode == "next":
                assert plan.steps[1].status == "done" and plan.steps[1].evidence["call_id"] == "later"
        else:
            assert plan.waiting_on == {"kind": "answer", "ref": "read_only"}
        done = next(json.loads(f.split("data: ", 1)[1]) for f in resp.text.split("\n\n") if "event: done\n" in f)
        assert not done.get("notice")
        texts = [p["text"].strip() for p in row["parts"] if p["type"] == "text"]
        assert texts == (["First search finished."] if mode == "next" else []) + [row["content"]]
        for text in (done["content"], row["content"], text_of(row["parts"])):
            assert text.count(answer) == 1, text
            assert "Task stopped before completion" not in text
            assert text.count("Keep read-only") == int(not switch and tool == "file_write"), text
            assert "Keep read-only" not in text.split(answer)[0]
    finally:
        reset_active_turns()
        reset_turn_broker()
        reset_session_manager()
        tl.reset_ledger_store()
        cs.reset_config_store()


async def test_chat_app_keeps_the_answer_before_the_question(tmp_path, monkeypatch):
    from langgraph.checkpoint.memory import MemorySaver

    from kazma_gateway.agent_handler.graph import create_graph_handler
    from kazma_gateway.gateway import IncomingMessage

    cs, tl = _setup_env(tmp_path, monkeypatch)
    answer = "وجدت ثلاثة ملفات."
    plan = {"action": "create", "steps": [{"title": "احفظ التقرير", "kind": "write"}]}

    try:
        manager = AsyncMock()
        manager.adapter_named = lambda platform: None
        model = _Model([_TC("p", "task_plan", plan)], answer)
        graph = _build_real_graph(model, checkpointer=MemorySaver())
        handler = create_graph_handler(graph=graph, manager=manager, system_prompt="You are Kazma.")
        await handler(IncomingMessage(platform="telegram", sender_id="telegram:user",
                                      text="مراجعة فقط، لا تغيّر أي شيء", context_metadata={"chat_id": "check"}))
        text = "\n".join(c.args[0].text for c in manager.send.call_args_list)
        assert text.count(answer) == text.count("هل تريد الإبقاء") == 1, text
        assert text.index(answer) < text.index("هل تريد الإبقاء")
    finally:
        tl.reset_ledger_store()
        cs.reset_config_store()


def test_only_the_named_successful_read_proves_the_step():
    for title, failed in [("Write the report", False), ("Call github_follow_back", True),
                          ("Call github_follow_back and web_search", False),
                          ("استدعِ github_follow_back", False)]:
        step = LedgerStep(title, status="running", kind="write", id="s1", pending_claim={"call_id": "c"})
        state = _state(("c", "github_follow_back", {}))
        state["hard_constraints"] = ["read_only"]
        state["tool_results"]["c"]["is_error"] = failed
        accepted, _ = _verify_pending_claims(TaskLedger(thread_id="t", steps=[step]), state)
        assert accepted == title.startswith("استدعِ")


@pytest.mark.parametrize("kind,title,tool", [
    ("write", "Save the results of web_search to report.md", "web_search"),
    ("external", "Email the output of github_get_issue to the team", "github_get_issue"),
    ("external", "Email the output of github_read to the team", "github_read"),
    ("synthesis", "Summarize the web_search findings", "web_search"),
    ("write", "احفظ نتائج web_search في report.md", "web_search"),
])
def test_a_read_is_not_a_claim(kind, title, tool, monkeypatch):
    from kazma_core.safety.hitl import TOOL_TIERS

    if tool == "github_get_issue":  # Simulate a registered reader like github_read.
        monkeypatch.setitem(TOOL_TIERS, tool, "read")
    step = LedgerStep(title, status="running", kind=kind)
    ledger = TaskLedger(thread_id="t", steps=[step], constraints={"read_only": True})
    assert _verify_pending_claims(ledger, _state(("c", tool, {}))) == (False, [])
    assert (step.status, step.kind, step.pending_claim) == ("running", kind, {})


@pytest.mark.parametrize("claim", ["c", "github_follow_back"])
@pytest.mark.parametrize("suffix", ["", " to report.md", " to team@example.org", " https://example.org"])
def test_claimed_read_needs_just_the_tool_in_the_title(claim, suffix):
    step = LedgerStep("Call github_follow_back once" + suffix, status="running", kind="external",
                      pending_claim={"call_id": claim})
    ledger = TaskLedger(thread_id="t", steps=[step], constraints={"read_only": True})
    other = [] if suffix else [("a", "web_search", {})]
    accepted, notes = _verify_pending_claims(ledger, _state(*other, ("c", "github_follow_back", {})))
    assert accepted == (not suffix) and bool(notes) == bool(suffix)
    assert (step.status, step.kind) == (("running", "external") if suffix else ("done", "read"))
