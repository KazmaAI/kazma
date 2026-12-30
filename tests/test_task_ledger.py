"""Task Ledger — the durable intent-resolution surface.

Born from the 2026-08-27 incident: "proceed with next" resolved against a
truncated transcript and executed an unprompted git commit. The ledger is
the no-shortcuts answer: durable structured task state (SQLite), binding
for short continuations, STRUCTURAL clarify when unresolved (tools locked),
and git-write blast-radius limits on every execution path.
"""

from __future__ import annotations

from tests._module_source import module_source

from pathlib import Path

import pytest

from kazma_core.agent.task_ledger import (
    LedgerStep,
    TaskLedger,
    TaskLedgerStore,
    extract_next_action,
    format_ledger_block,
    is_git_write_command,
    resolve_continuation,
)

from tests._js_source import js_has_function


@pytest.fixture()
def store(tmp_path: Path) -> TaskLedgerStore:
    return TaskLedgerStore(tmp_path / "ledgers.db")


# ── Store durability ──────────────────────────────────────────────────


def test_ledger_survives_store_reopen(store: TaskLedgerStore, tmp_path: Path) -> None:
    led = store.get_or_create("th1")
    led.goal = "Find green brand names for HypertFit"
    led.set_plan(["RDAP sweep all names", "Social sweep for greens", "Verdict table"])
    led.declare_next("social sweep for potensfit, acerfit, voimfit")
    led.mark_step(0, "done", "3 fully green found")
    led.add_finding("potensfit/acerfit/voimfit fully green")
    store.save(led)

    # "restart": a NEW store instance over the same file
    reopened = TaskLedgerStore(tmp_path / "ledgers.db")
    back = reopened.active_for("th1")
    assert back is not None
    assert back.goal.startswith("Find green")
    assert len(back.steps) == 3
    assert back.steps[0].status == "done"
    assert "potensfit" in back.next_action
    assert back.findings and "fully green" in back.findings[0]


def test_supersede_and_history(store: TaskLedgerStore) -> None:
    led = store.get_or_create("th2")
    led.goal = "old task"
    store.save(led)
    led.supersede(by="new topic")
    store.save(led)
    assert store.active_for("th2") is None  # no active ledger after supersede
    hist = store.history("th2")
    assert hist and hist[0].status == "superseded" and hist[0].superseded_by == "new topic"


# ── Deterministic next-action extraction (EN + AR) ────────────────────


def test_extract_next_action_english() -> None:
    reply = (
        "Batch 4 done. One last lookup — firmix.ai.\n"
        "All 40 domain lookups done. 3 fully green names found.\n"
        "Now the social sweep (X/IG/YT) for the three domain-clean candidates — "
        "potensfit, acerfit, voimfit"
    )
    nxt = extract_next_action(reply)
    assert "social sweep" in nxt
    assert "potensfit" in nxt


def test_extract_next_action_arabic_and_none() -> None:
    assert "تويتر" in extract_next_action(
        "أنهيت الفحص.\nالتالي: سأقوم بفحص أسماء تويتر وإنستغرام للحسابات الخضراء"
    )
    assert extract_next_action("Here are your results. Done.") == ""
    assert extract_next_action("") == ""


# ── Resolution: bind / clarify / pass ─────────────────────────────────


def test_continuation_binds_to_declared_next() -> None:
    led = TaskLedger(thread_id="t", goal="green names", next_action="social sweep for the 3 greens")
    res = resolve_continuation("proceed with next", led, is_continuation=True)
    assert res["mode"] == "bound"
    assert "social sweep" in res["binding"]
    block = format_ledger_block(led, binding=res["binding"])
    assert "NEXT STEP (declared): social sweep" in block
    assert "CONTINUATION BINDING" in block
    assert "NEW task" in block  # escape clause present


def test_continuation_without_target_clarifies() -> None:
    led = TaskLedger(thread_id="t", goal="green names", next_action="")
    res = resolve_continuation("next", led, is_continuation=True)
    assert res["mode"] == "clarify"
    assert "ONE short clarifying question" in res["question"]


def test_non_continuation_and_no_ledger_pass_through() -> None:
    led = TaskLedger(thread_id="t", goal="g", next_action="x")
    assert resolve_continuation("list me every green name", led, is_continuation=False)["mode"] == "pass"
    assert resolve_continuation("next", None, is_continuation=True)["mode"] == "pass"
    done = TaskLedger(thread_id="t", status="done")
    assert resolve_continuation("next", done, is_continuation=True)["mode"] == "pass"


# ── Blast radius: git writes ──────────────────────────────────────────


def test_git_write_classification() -> None:
    assert is_git_write_command("git commit -am 'x'")
    assert is_git_write_command("git push origin main")
    assert is_git_write_command("cd repo && git reset --hard HEAD~1")
    assert is_git_write_command("GIT MERGE feature")
    # Read-only git and non-git commands are exempt.
    assert not is_git_write_command("git status")
    assert not is_git_write_command("git log --oneline -5")
    assert not is_git_write_command("git diff HEAD")
    assert not is_git_write_command("grep -r foo .")


def test_tool_worker_git_write_helper() -> None:
    from kazma_core.agent.graph_tool_worker import _tc_is_git_write

    assert _tc_is_git_write({"name": "exec", "arguments": {"command": "git commit -am x"}})
    assert not _tc_is_git_write({"name": "exec", "arguments": {"command": "git status"}})
    assert not _tc_is_git_write({"name": "web_search", "arguments": {"query": "git commit"}})
    assert not _tc_is_git_write({"name": "exec", "arguments": {}})


def test_yolo_ttl_default_reduced() -> None:
    """4h → 1h: a stale YOLO window executed an unprompted git commit."""
    from kazma_core.safety.yolo import _DEFAULT_TTL_SECONDS

    assert _DEFAULT_TTL_SECONDS == 3600


# ── Supervisor wiring (structural pins) ───────────────────────────────


def test_supervisor_wires_ledger_end_to_end() -> None:
    src = (
        Path(__file__).resolve().parents[1]
        / "kazma-core" / "kazma_core" / "agent" / "graph_supervisor.py"
    ).read_text(encoding="utf-8")
    # load + bind + clarify-lock + persist
    assert "_resolve_ledger_continuation(" in src
    assert 'ledger binding' in src
    assert "_ledger_clarify" in src and "effective_tool_definitions = []" in src
    assert "_extract_next_action(_led_content)" in src
    assert "_ledger.set_plan(_items)" in src


def test_task_ledger_tool_registered() -> None:
    """The 2026-08-27 tool is gone. The plan tool is the writer now."""
    src = module_source(Path(__file__).resolve().parents[1]
        / "kazma-core" / "kazma_core" / "agent" / "tool_builtins.py")
    assert '"task_ledger_update"' not in src
    assert "DURABLE TASK LEDGER" not in src


# ── Post-clarify unlock (2026-08-27 live report: clarify → "proceed" →
#    clarify-lock AGAIN → model narrated tool calls it couldn't run) ────


def test_continuation_after_clarify_unlocks_instead_of_looping() -> None:
    led = TaskLedger(thread_id="t", goal="naming sweep", next_action="",
                     clarify_pending=True)
    res = resolve_continuation("proceed", led, is_continuation=True)
    assert res["mode"] == "post_clarify"
    assert "recommended" in res["directive"] and "do not ask again" in res["directive"]


def test_clarify_marks_pending_and_store_roundtrip(store: TaskLedgerStore) -> None:
    led = TaskLedger(thread_id="th-c", goal="g", next_action="")
    res = resolve_continuation("go", led, is_continuation=True)
    assert res["mode"] == "clarify" and res.get("mark_pending") is True
    led.clarify_pending = True
    store.save(led)
    back = store.active_for("th-c")
    assert back is not None and back.clarify_pending is True


def test_supervisor_handles_post_clarify() -> None:
    src = (
        Path(__file__).resolve().parents[1]
        / "kazma-core" / "kazma_core" / "agent" / "graph_supervisor.py"
    ).read_text(encoding="utf-8")
    assert '"post_clarify"' in src
    assert "post-clarify unlock" in src
    assert "_ledger.clarify_pending = True" in src


def test_dsml_scrub_wired_in_client() -> None:
    """Scrub lives on the projector path — not a second tokenAccum painter.

    Turn Delivery deleted the live ``tokenAccum`` dual-paint. Restoring
    ``_scrubDsml(stripPlanFenceForDisplay(tokenAccum))`` as a DOM writer
    would reintroduce dual-run (audit T-4 collision recipe).
    """
    js = (
        Path(__file__).resolve().parents[1]
        / "kazma-ui" / "kazma_ui" / "static" / "js" / "chat.js"
    ).read_text(encoding="utf-8")
    assert js_has_function(js, "_scrubDsml")
    assert js_has_function(js, "renderTurn")
    assert js_has_function(js, "_renderReplyHTML")
    assert "_scrubDsml(stripPlanFenceForDisplay(text))" in js
    assert "_scrubDsml(stripPlanFenceForDisplay(content))" in js
    assert "liveParts.prose = _scrubDsml(liveParts.prose);" in js
    assert "_scrubDsml(stripPlanFenceForDisplay(tokenAccum))" not in js


def test_scrub_removes_pseudo_toolcall_json_blocks() -> None:
    """2026-08-27 follow-up: the model narrated a locked-out tool call as a
    fenced JSON block ('{"tool": "file_list", ...}') — ugly protocol garbage
    in the chat. The client scrub removes tool-call-shaped fenced blocks
    while keeping legitimate JSON config blocks."""
    js = (
        Path(__file__).resolve().parents[1]
        / "kazma-ui" / "kazma_ui" / "static" / "js" / "chat.js"
    ).read_text(encoding="utf-8")
    assert "_TOOLCALL_BLOCK" in js
    # tool-call shape keys, not generic JSON
    assert '"(?:tool|name)"' in js


def test_clarify_directive_demands_clean_prose() -> None:
    led = TaskLedger(thread_id="t", goal="g", next_action="")
    res = resolve_continuation("go", led, is_continuation=True)
    assert "PLAIN PROSE ONLY" in res["question"]
    led2 = TaskLedger(thread_id="t", goal="g", next_action="", clarify_pending=True)
    res2 = resolve_continuation("go", led2, is_continuation=True)
    assert "never" in res2["directive"] and "JSON" in res2["directive"]


# ── "Continue" after an answer in words (2026-12-30) ───────────────────

STORY = {"en": ("Write a long story about an old pearl diver from Kuwait", "He dived once more, and then", "continue",
                "He came up with a pearl in his hand.", "I'll save the story to a file. Is that all right?"),
         "ar": ("اكتب لي قصة طويلة عن غواص لؤلؤ قديم من الكويت", "ثم غاص مرة ثانية و", "كمل",
                "وطلع بلؤلؤة في يده.", "سأحفظ القصة في ملف.\nقل لي إذا تمام.")}


async def _turn(thread: str, messages: list[dict[str, str]], reply: str, **state) -> tuple[list[dict], list]:
    """One real supervisor turn: what the model was sent, and the tools it had."""
    from unittest.mock import Mock

    from kazma_core.agent.graph_supervisor import supervisor_node
    from tests.test_plan_fence import _Response, _ScriptedLLM

    llm = _ScriptedLLM([_Response(content=reply, tool_calls=state.pop("calls", None))])
    tool = {"type": "function", "function": {"name": "file_write", "parameters": {"type": "object", "properties": {}}}}
    await supervisor_node(
        {"messages": messages, "iteration": 0, "max_iterations": 15, "plan_only_continues": 0, "thread_id": thread, **state},
        llm=llm, system_prompt="You are Kazma.", tool_definitions=[tool], tool_executor=None, tracer=Mock(),
        cost_breaker=Mock(should_halt=lambda: False), authority=Mock(counter=Mock(should_compact=lambda _: False)))
    return llm.chat_calls[0]["messages"], llm.chat_calls[0]["tools"] or []


@pytest.mark.asyncio
@pytest.mark.parametrize("lang", ["en", "ar"])
async def test_continue_goes_on_with_a_story_and_acts_only_after_a_question(chat, store, lang):
    ask, part, go_on, more, question = STORY[lang]
    said = [{"role": "user", "content": ask}]
    _, tools = await _turn("t-story", said, part)
    assert tools  # an ordinary turn has them
    for reply, waits in ((more, False), (question, True)):
        said += [{"role": "assistant", "content": part}, {"role": "user", "content": go_on}]
        sent, tools = await _turn("t-story", said, reply)
        notes = "\n".join(str(m["content"]) for m in sent if m["role"] == "system")
        assert not tools, "a turn without a recorded next step acted by itself"
        assert "go on with it" in notes and "CONTINUITY:" not in notes
        assert store.active_for("t-story").clarify_pending is waits
        assert not (await _turn("t-other", sent, more, iteration=1))[1], "a later round of the turn had tools"
        part = reply
    said += [{"role": "assistant", "content": part}, {"role": "user", "content": go_on}]
    sent, tools = await _turn("t-story", said, more)
    assert tools and any("KAZMA TASK CONTINUATION:" in str(m["content"]) for m in sent)  # the question was answered
    assert not (ledger := store.active_for("t-story")).clarify_pending and not ledger.next_action  # and it is done


def test_a_plan_that_has_ended_still_asks() -> None:
    led = TaskLedger(thread_id="t", goal="g", task_id="p", steps=[LedgerStep("Send", id="s1", status="done")])
    question = resolve_continuation("continue", led, is_continuation=True)["question"]
    assert "go on with it" not in question and "Do not run any tools this turn" in question


@pytest.mark.parametrize(("english", "arabic", "declares"), [
    ("Next: send Ali the outline.", "التالي هو فحص السجل.", True),
    ("Now: sort the entries.", "الخطوة التالية: مراجعة الجدول.", True),
    ("Next step: review the invoice.", "الآن: فحص السجل.", True),
    ("1. **Now:** count all the rows.", "٢. **الخطوة التالية:** عدّ الملفات.", True),
    ("I'll check if the domain is free.", "سأتحقق مما إذا كان النطاق متاحا.", True),
    ("I will check the mail queue.", "سافحص الصفوف المكررة.", True),
    ("### Next step: read https://kazma.ai/?page=2", "حسناً، دعني أراجع الجدول.", True),
    ("I'm about to rerun the tests.", "سوف أرسل الملف.", True),
    ("Let me check the totals.", "سوف اكتب التقرير.", True),
    ("We'll look at the photos.", "راح أفحص الصور.", True),
    ("Next, I will call the supplier.", "بشوف الجدول الحين.", True),
    ("Then I'm going to examine the file.", "براجع الأسماء.", True),
    ("So, let me draft the note.", "بافحص النسخة الثانية.", True),
    ("Now the social sweep for X, Y, Z", "سنقوم بفحص السجلات.", True),
    ("Moving on to the second batch.", "الآن سأقارن النسختين.", True),
    ("Proceeding with the file review.", "ثم سوف أراجع الإيصال.", True),
    ("Checking the shipment labels.", "بعدها راح اجهز القائمة.", True),
    ("Continuing with the May accounts.", "الان، خلني أشوف الملفات.", True),
    ("I am now about to test the change.", "ننتقل إلى مراجعة الأرقام.", True),
    ("➡️ Next: sign it.", "جارٍ البحث عن الأسعار.", True),
    ("Then we’ll compare all three.", "ثُمَّ سَأَفْحَصُ السِّجِلَّ.", True),
    ("Next: gather the receipts.\n\nA small delay is possible.\n\nPlease wait.", "التالي: تدقيق البيانات.\n\nانتظر لحظة.\n\nشكرا.", True),
    ("Then he dived under the boat.", "ثم غاص مرة ثانية و", False),
    ("Now it waits for the download.", "الآن افتح الإعدادات واختر حسابك.", False),
    ("Next, delete the backup folders.", "الخطوة التالية: أعد تشغيل الراوتر.", False),
    ("Then restart the computer.", "الخطوة التالية: احذف المفتاح القديم.", False),
    ("Checking your work prevents mistakes.", "فحص الملف يحمي بياناتك.", False),
    ("Checking the files is optional.", "الآن فحص الأسماء اختياري.", False),
    ("Checking the logs took six minutes.", "تم إرسال التقرير بنجاح.", False),
    ("Next: I can send a copy.", "التالي: يمكنني إرسال نسخة.", False),
    ("Next: would you like another example?", "التالي: تبي أشوفهم؟", False),
    ("> Next: erase the test folder.", "> التالي: امسح المجلد القديم.", False),
    ("```text\nNext: run this command.\n```", "```txt\nسأفتح الملف الآن.\n```", False),
    ("~~~\nChecking the private inbox.\n~~~", "~~~\nالتالي: أعد التشغيل.\n~~~", False),
    ("Next: publish the post | owner", "التالي: نشر الرسالة | المالك", False),
    ("Next: verify the checksum.\nOne\nTwo\nThree", "سوف أفحص البيانات.\nواحد\nاثنان\nثلاثة", False),
    ("    Next: run the example.", "    التالي: نفّذ المثال.", False),
    ("Now running the tests.", "الآن أفحص السجلات.", True),
    ("Now I'm checking whether the domain is free.", "جاري البحث عن الأسعار.", True),
    ("Next - check the DNS records.", "التالي، سأضع النتائج في جدول.", True),
    ("Next steps: write the tests, then open the pull request.", "الخطوة التالية هي فحص الشهادة.", True),
    ("Great. Next, I'll build the table.", "تمام، الحين براجع الجدول.", True),
    ("Now to the second half: the captions.", "والآن سنقارن الأسعار.", True),
    ("Running the test suite now.", "بدور على رقم المحل.", True),
    ("Now nothing works.", "بدور رجعت البيت.", False),
    ("Next: restart your PC.", "التالي: وصّل جهازك بالشبكة.", False),
    ("I'll wait for your answer.", "سأنتظر ردك.", False),
    ("I'm going to the beach, said the boy.", "سأراك غدا، همست له.", False),
    ("Next to the mosque there is a bakery.", "بنت الجيران فازت.", False),
])
def test_only_closing_declarations(english, arabic, declares):
    for reply in (english, arabic):
        assert bool(extract_next_action(reply)) is declares, reply


def test_last_declaration_in_prose_wins():
    for line in ("Next: send the file", "التالي: أرسل الملف"):
        reply = "Checking the old address.\n" + line + "\n> Next: delete all files\n```\nNext: upload it\n```"
        assert extract_next_action(reply) == line.split(": ")[1]
    assert not extract_next_action("Now " + "x" * 100_000) and not extract_next_action("ثم " + "غ" * 100_000)


def test_quoted_questions_and_story_verbs_do_not_unlock_tools():
    from kazma_core.agent.task_ledger import asks_at_the_end

    for reply in ("Example\n```\nNext: send it?\n```", "مثال\n> التالي: أرسله؟", "ثم سألته عن اللؤلؤ.",
                  "ثم راح الولد للبحر.", "Checking his watch, he hurried home.", "ثم سافر سالم إلى مصر."):
        assert not extract_next_action(reply) and not asks_at_the_end(reply), reply
    assert not asks_at_the_end('The cat said: "Who are you?"') and not asks_at_the_end("See https://kazma.ai/?page=2")


@pytest.fixture()
def chat(store, monkeypatch):
    from tests._no_models import keep_models_out

    keep_models_out(monkeypatch)
    monkeypatch.setenv("KAZMA_COMMITMENT_ENABLED", "0")
    monkeypatch.setattr("kazma_core.agent.graph_supervisor._get_ledger_store", lambda: store)

    async def say(text, reply, **state):
        return await _turn("t", [{"role": "user", "content": text}], reply, **state)

    return say


@pytest.mark.asyncio
@pytest.mark.parametrize("line", ["Next, delete the backup folders.", "ثم احذف المجلد القديم."])
async def test_instructions_do_not_give_continue_tools(chat, line):
    await chat("Explain how to clean up the local backup folders", line)
    sent, tools = await chat("continue", "Here is more.")
    assert not tools and "CONTINUATION BINDING" not in str(sent)


@pytest.mark.asyncio
@pytest.mark.parametrize(("line", "go"), [("Next: send Ali the outline.", "continue"), ("التالي: أرسل النتيجة إلى علي.", "كمل")])
async def test_continue_uses_the_declared_step_once(chat, line, go):
    await chat("Prepare an outline for Ali with today's key points", line)
    sent, tools = await chat(go, "Sent.")
    assert tools and "CONTINUATION BINDING" in str(sent)
    sent, tools = await chat(go, "Anything else?")
    assert "CONTINUATION BINDING" not in str(sent) and not tools, "the second continue repeated the step"


@pytest.mark.asyncio
async def test_a_newer_step_replaces_the_one_before(chat):
    await chat("Prepare an outline for Ali with today's key points", "Next: send Ali the outline.")
    await chat("What's the weather?", "Sunny.")
    sent, _ = await chat("continue", "Next: file the receipt.")
    assert "NEXT STEP (declared): send Ali the outline" in str(sent)  # the weather left it alone
    await chat("Look at the server logs too", "Two errors. Then we will restart the service.")
    sent, _ = await chat("continue", "Restarted.")
    assert "NEXT STEP (declared): Then we will restart the service" in str(sent)
    assert not (await chat("continue", "Anything else?"))[1]


@pytest.mark.asyncio
@pytest.mark.parametrize(("said", "tool", "stays"), [
    ("yes, send it", "email_send", False), ("أرسله", "email_send", False), ("what's the weather?", "web_search", True),
    ("Write the contract for the new supplier in Dubai", "web_search", False), ("check the logs", "web_search", False)])
async def test_a_step_is_used_up_however_it_was_asked_for(chat, store, said, tool, stays):
    from kazma_core.llm_provider import ToolCall

    await chat("Prepare an outline for Ali with today's key points", "Next: send Ali the outline.")
    (ledger := store.active_for("t")).clarify_pending = True
    assert store.save(ledger)
    sent, _ = await chat(said, "Checking the logs now." if "logs" in said else "", calls=[ToolCall("c", tool, {})])
    await _turn("t", sent, "Done.", iteration=1, tool_calls_done=[{"tool_call_id": "c", "name": tool, "content": "ok"}])
    ledger = store.active_for("t")
    assert bool(ledger.next_action) is stays and not ledger.clarify_pending


@pytest.mark.asyncio
@pytest.mark.parametrize("sent_to_do_it", [True, False])
@pytest.mark.parametrize("cause", ["", "max_iter", "budget", "failed", "cancelled", "terminal", "breaker", "user_deny",
                                   "timed_out", "approval", "plan", "no_tool_worked"])
async def test_a_step_stays_until_its_turn_has_finished(chat, store, cause, sent_to_do_it):
    """The step a turn was sent to do, or the one it named beside a tool call."""
    from kazma_core.llm_provider import ToolCall

    ask, step = "Prepare an outline for Ali with today's key points", "save the outline"
    call = {"calls": [ToolCall("c", "file_write", {})]}
    if sent_to_do_it:
        await chat(ask, "Next: save the outline.")
        sent, _ = await chat("continue", "Checking the output folder.", **call)
    else:
        sent, _ = await chat(ask, "Next: save the outline.", **call)
    ledger = store.active_for("t")
    assert ledger.next_action == step
    if cause == "plan":
        ledger.set_plan(["Save the outline", "Review it"])
        assert store.save(ledger)
    result = {"tool_call_id": "c", "outcome": {"user_deny": "user_deny", "no_tool_worked": "hard"}.get(cause, "ok"), "name": "file_write"}
    await _turn("t", sent, "Saved.", iteration=1, intent_mode="continue", turn_failed=cause == "timed_out",
                tool_calls_pending=[{"id": "c"}] if cause == "approval" else [], tool_calls_done=[result],
                exit_cause="" if cause in ("timed_out", "approval", "plan", "user_deny", "no_tool_worked") else cause)
    # What the person declined is settled, like a finished step.
    assert store.active_for("t").next_action == ("" if cause in ("", "user_deny") else step)
