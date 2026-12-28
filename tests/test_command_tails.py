"""Fixed slash forms must consume the entire message before acting."""

from __future__ import annotations

import re
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_core.agent import command_catalog, plan_mode
from kazma_core.agent.capacity_commands import apply_capacity_command, capacity_command_enables_yolo
from kazma_core.agent.task_preset import chat_preset
from kazma_core.memory import forget
from kazma_core.safety.yolo import is_yolo_active
from kazma_gateway.slash_commands import resolve_slash_command
from tests.test_kb_gateway_commands import _say, kb  # noqa: F401 (fixture)
from tests.test_memory_changes import _changes, _current, _fact, _turn
from tests.test_memory_forget import WORK_Q, _chat, _live_turn, _texts
from tests.test_memory_forget import mem  # noqa: F401 (fixture)
from tests.test_no_card_no_approve import _card, _typed

TAILS = (" لا تحذف", " لا", " هونت", " ألغِ الطلب", " do not do it",
         " I withdraw my confirmation", "?", "؟", ", no, don't", "\nno")


def _send(text):
    return resolve_slash_command(text, {"memory_tenant": "default", "thread_id": "th1"})


@pytest.mark.parametrize("command", [
    "/memory off confirm", "/MEMORY OFF CONFIRM", "/memory@KazmaBot off confirm",
    "/memory off confirm.", "/memory off confirm!`\u200f\n",
])
def test_chat_memory(mem, command):
    _chat(mem)
    _live_turn()
    before = _texts(mem, WORK_Q)
    assert before
    for tail in TAILS:
        reply = _send("/memory off confirm" + tail)
        assert forget.chat_remembered("s1", tenant_id="default")
        assert _texts(mem, WORK_Q) == before
        assert "Nothing changed" in reply and "/memory off confirm" in reply and tail not in reply
        assert "for good" in reply
    for word in ("no", "لا", "please", "confrm", "?"):  # any other word in place of the last one
        reply = _send("/memory off " + word)
        assert forget.chat_remembered("s1", tenant_id="default") and _texts(mem, WORK_Q) == before
        assert "Nothing changed" in reply and "for good" in reply and "/memory off confirm" in reply
    assert "Forgot 1 memory" in _send(command)
    for tail in TAILS:
        reply = _send("/memory on" + tail)
        assert not forget.chat_remembered("s1", tenant_id="default")
        assert "Nothing changed" in reply and "/memory on" in reply and tail not in reply
    assert "remembers this chat again" in _send("/memory on")


@pytest.mark.parametrize("action", ["confirm", "dismiss", "undo"])
def test_decision(mem, monkeypatch, action):
    _turn(mem, monkeypatch, first="Paris", then="Moved to Rotterdam last month.",
          model=[_fact("lives_in", "rotterdam")])
    listing = _send("/memory changes")
    if action == "undo":
        listing = _send(re.search(r"/memory confirm mc_[0-9a-f]+", listing)[0])
    command = re.search(rf"/memory {action} mc_[0-9a-f]+", listing)[0]
    before = _current(mem), _changes(mem)
    for tail in TAILS:
        reply = _send(command + tail)
        assert (_current(mem), _changes(mem)) == before
        assert "Nothing changed" in reply and command in reply and tail not in reply
    _send(command + ".")
    assert _changes(mem) != before[1]


@pytest.mark.parametrize("word", sorted(plan_mode._EXECUTE | plan_mode._OFF))
def test_plan(word, monkeypatch):
    monkeypatch.delenv("KAZMA_PLAN_MODE", raising=False)
    tid = "tails-" + word
    command = "/plan " + word
    plan_mode.enable_plan_mode(tid)
    try:
        for tail in (" لا تنفذ", " don't", " now", "?", "؟"):
            result = plan_mode.apply_plan_command(tid, command + tail)
            assert plan_mode.is_plan_mode(tid)
            assert result.handled and not result.rewrite_user_text and result.plan_active
            assert not plan_mode.consume_pending_execute(tid)
            assert command in result.reply and tail not in result.reply
            assert "/plan on <task>" in result.reply
        result = plan_mode.apply_plan_command(tid, command)
        assert bool(result.rewrite_user_text) == (word in plan_mode._EXECUTE)
        assert not plan_mode.is_plan_mode(tid)
    finally:
        plan_mode.disable_plan_mode(tid)


@pytest.mark.parametrize("task", ["go.mod upgrade", "0.9 release notes", "run/debug profile", "Go's garbage collector",
                                  "off-site backup", "تشغيل الاختبارات كل ليلة"])
def test_a_longer_word_begins_a_task(task, monkeypatch):
    monkeypatch.delenv("KAZMA_PLAN_MODE", raising=False)
    try:
        result = plan_mode.apply_plan_command("tails-task", "/plan " + task)
        assert result.plan_active and task in result.rewrite_user_text
        assert not plan_mode.consume_pending_execute("tails-task")
    finally:
        plan_mode.disable_plan_mode("tails-task")


def test_delete_library(kb):
    for library in ("garden-1", "library"):
        kb.store.create_library(library, library)
    for ending in (*TAILS, ". لا", "؟!"):
        assert _say("/kb delete garden-1" + ending)
        assert kb.store.library_exists("garden-1")
        assert "Nothing changed" in kb.replies[-1] and "/kb delete" in kb.replies[-1]
    for token in ("لا", "?", "!!!"):
        assert _say("/kb delete " + token)
        assert kb.store.library_exists("library")
    assert _say("/kb delete garden-1!\u200f") and not kb.store.library_exists("garden-1")


def test_listed_library_id(kb, monkeypatch):
    from kazma_core.stores import knowledge_lifecycle

    listed = "garden-1.ac84be19"
    delete = Mock(return_value={"deleted": True, "documents": 0})
    monkeypatch.setattr(kb.store, "library_id_for", lambda name: listed)
    monkeypatch.setattr(kb.store, "get_library", lambda name: {"id": listed})
    monkeypatch.setattr(knowledge_lifecycle, "delete_library", delete)
    for name in (listed + "?", listed + " لا", "garden-1.foo", "garden-1؟"):
        assert _say("/kb delete " + name)
    delete.assert_not_called()
    for name in (listed, "garden-1"):
        assert _say("/kb delete " + name)
        delete.assert_called_once_with(listed)
        delete.reset_mock()


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_clear_steps(monkeypatch, lang):
    from kazma_core import time_travel, time_travel_audit
    from kazma_gateway import slash_commands
    from kazma_ui.sse_chat._time_travel import time_travel_reply

    recorder = Mock()
    recorder.list_snapshots.return_value = []
    clear = Mock(return_value=1)
    monkeypatch.setattr(time_travel, "forget_thread_snapshots", clear)
    monkeypatch.setattr(time_travel_audit, "write_audit_row", Mock())
    monkeypatch.setattr(slash_commands, "_get_replay_components", lambda: (recorder, object()))
    for send in (_send, lambda command: time_travel_reply(command, "th1", recorder, lang)):
        for tail in TAILS:
            reply = send("/replay clear" + tail)
            clear.assert_not_called()
            assert "/replay clear" in reply and tail not in reply
        send("/replay clear. !\u200e")
        clear.assert_called_once()
        clear.reset_mock()


async def test_terminal_clear_steps():
    from kazma_tui.chat import ChatPanel

    panel = ChatPanel()
    panel._session_id = panel._thread_id = "garden"
    panel._api = AsyncMock(return_value={"ok": True, "cleared": 1})
    panel.write = Mock()
    for tail in TAILS:
        await panel._cmd_replay("/replay clear" + tail)
        panel._api.assert_not_awaited()
        assert "/replay clear" in panel.write.call_args.args[1]
    await panel._cmd_replay("/replay clear!")
    panel._api.assert_awaited_once_with("DELETE", "/api/replay/threads/garden")


@pytest.mark.parametrize("action", ["approve", "approve_task", "allow", "yes", "y", "opt"])
def test_answer_card(monkeypatch, action):
    command = f"/hitl {action} thread~gate-1" + (" again" if action == "opt" else "")
    for lang, tail in (("ar", " لا توافق"), ("en", " do not approve"), ("en", "?"), ("ar", "؟")):
        said, recorder = _typed(monkeypatch, command + tail, _card(lang))
        recorder.assert_not_awaited()
        assert said and tail not in said[0] and ("card" if lang == "en" else "البطاقة") in said[0]
    if action != "opt":
        _, recorder = _typed(monkeypatch, command + "!", _card("en"))
        assert recorder.await_args.kwargs["decision"] == "approved"


def test_deny_stays_available(monkeypatch):
    _, recorder = _typed(monkeypatch, "/hitl deny thread~gate-1 no thanks", _card("en"))
    assert recorder.await_args.kwargs["decision"] == "denied"


def test_card_choice(monkeypatch):
    for text in ("opt thread~gate-1", "approve? thread~gate-1", "opt thread~gate-1 again لا"):
        _, recorder = _typed(monkeypatch, "/hitl " + text, _card("ar"))
        recorder.assert_not_awaited()
    for choice, expected in (("again", "approved"), ("cancel now", "denied")):
        card = dict(_card("en"), effect_card={"answers": ["again", "cancel"]})
        _, recorder = _typed(monkeypatch, "/hitl opt thread~gate-1 " + choice, card)
        assert recorder.await_args.kwargs["decision"] == expected


@pytest.mark.parametrize("repeat", [True, False])
def test_only_an_offered_id_decides_a_card(monkeypatch, repeat):
    card = dict(_card("en"), effect_card={"answers": ["again", "cancel"]}) if repeat else dict(
        _card("en"), kind="semantic_clarify", items=[{"options": [{"id": "again"}, {"id": "cancel"}]}])
    for token in ("again،لا", "again,no", "again,", "again.لا", "unknown", "cancel,no"):
        said, recorder = _typed(monkeypatch, "/hitl opt thread~gate-1 " + token, card)
        recorder.assert_not_awaited()
        assert said
    for token in ("again", "cancel"):
        _, recorder = _typed(monkeypatch, "/hitl opt thread~gate-1 " + token, card)
        recorder.assert_awaited_once()


def test_control_ignoring_the_tail_decides_the_card(monkeypatch):
    original = command_catalog.command_ending
    monkeypatch.setattr(command_catalog, "command_ending",
                        lambda parts, i, **kw: original(parts[:i + 1], i, **kw))
    _, recorder = _typed(monkeypatch, "/hitl approve thread~gate-1 no", _card("en"))
    recorder.assert_awaited_once()


@pytest.mark.parametrize("prefix", ["/unrestricted", "/long yolo", "unrestricted", "long yolo"])
def test_grant(monkeypatch, prefix):
    monkeypatch.setenv("KAZMA_ALLOW_YOLO", "1")
    tid = "tails-grant"
    for word in ("on", "enable", "1"):
        for tail in TAILS:
            command = f"{prefix} {word}{tail}"
            result = apply_capacity_command(tid, command, require_slash=False)
            assert not is_yolo_active(tid) and chat_preset(tid) == "standard"
            assert result.handled and not result.rewrite_user_text and tail not in result.reply
            assert prefix.lstrip("/") in result.reply
            assert not capacity_command_enables_yolo(command, require_slash=False)
    command = prefix + " on!\u200f"
    assert capacity_command_enables_yolo(command, require_slash=False)
    assert apply_capacity_command(tid, command, require_slash=False).yolo_active
    apply_capacity_command(tid, prefix + " off now", require_slash=False)
    assert not is_yolo_active(tid) and chat_preset(tid) == "standard"


@pytest.mark.parametrize("separator", ["\t", "\v", "\u2028", "\u2029", "\u0085"])
def test_capacity_word_separators(separator):
    for prefix in ("/long yolo", "/unrestricted"):
        command = prefix + separator + "on لا"
        assert not capacity_command_enables_yolo(command)
        result = apply_capacity_command("tails-separators", command)
        assert result.action == "error" and not result.rewrite_user_text


@pytest.mark.parametrize("prefix", ["/long mission", "/long yolo research", "/long yolo auto", "/long yolo ٢", "/long yolo", "/unrestricted"])
def test_pasted_task(monkeypatch, prefix):
    monkeypatch.setenv("KAZMA_ALLOW_YOLO", "1")
    for task in ("Review the notes", "راجعي الملاحظات"):
        result = apply_capacity_command("tails-paste", prefix + "\n\n" + task)
        assert result.rewrite_user_text == task
        apply_capacity_command("tails-paste", "/unrestricted off")


@pytest.mark.parametrize("word", ["٠", "０", "١", "１", "００", "2", "٨", "auto", "full", "research"])
def test_complete_yolo_controls(monkeypatch, word):
    from kazma_core.agent import capacity_commands

    enable = Mock(side_effect=AssertionError("unexpected grant"))
    monkeypatch.setattr(capacity_commands, "_enable", enable)
    for tail in (" لا", " do not", "؟", ",no"):
        command = f"/long yolo {word}{tail}"
        assert not capacity_command_enables_yolo(command)
        assert not apply_capacity_command("tails-controls", command).yolo_active
        enable.assert_not_called()


@pytest.mark.parametrize("prefix", ["/long yolo", "/unrestricted"])
def test_numeric_switches(monkeypatch, prefix):
    monkeypatch.setenv("KAZMA_ALLOW_YOLO", "1")
    for one, zero in (("١", "٠"), ("１", "０")):
        assert capacity_command_enables_yolo(f"{prefix} {one}")
        assert apply_capacity_command("tails-numbers", f"{prefix} {one}").yolo_active
        assert apply_capacity_command("tails-numbers", f"{prefix} {zero} لا").action == "off_both"
        assert not is_yolo_active("tails-numbers")


def test_unrestricted_switches(monkeypatch):
    monkeypatch.setenv("KAZMA_ALLOW_YOLO", "1")
    tid = "tails-switch"
    for suffix in (" لا", " do not", " on. no", " enable؟", " off!", " info?", " status", " ?"):
        result = apply_capacity_command(tid, "/unrestricted" + suffix)
        assert result.handled and not result.rewrite_user_text and not is_yolo_active(tid)
    assert apply_capacity_command(tid, "/unrestricted").yolo_active
    result = apply_capacity_command(tid, "/unrestricted on لا تفعلي")
    assert "لم يتغيّر" in result.reply and is_yolo_active(tid)
    assert apply_capacity_command(tid, "/unrestricted disable now").action == "off_both"
    assert not is_yolo_active(tid)


# The catalogue has no effect flag. Classify even read-only additions explicitly.
EXCEPTIONS = {
    "display": "help sessions seasons status cost context",
    "task or full argument": "research swarm steer edit session season switch report mission new space",
    "stop or restrict": "abort stop",
    "not yet: mixed task and permission controls": "yolo",
    "not yet: channel-specific session and history handlers": "reset compact undo fork",
    "not yet: account and settings selectors": "config personality model models",
    "not yet: nested actions with different argument counts": "runs ide skill documents docs x",
}


PROBES = {
    "memory": lambda: _send("/memory off confirm?"),
    "plan": lambda: plan_mode.apply_plan_command("tails", "/plan go now").reply,
    "long": lambda: apply_capacity_command("tails", "/long yolo on now").reply,
    "unrestricted": lambda: apply_capacity_command("tails", "/unrestricted on now").reply,
}

HANDLERS = {"replay": test_clear_steps, "kb": test_delete_library, "hitl": test_answer_card}


def _missing(commands, handlers=HANDLERS):
    covered = {name for group in EXCEPTIONS.values() for name in group.split()}
    return {cmd.name for cmd in commands} - covered - PROBES.keys() - handlers.keys()


def test_catalogue():
    assert not _missing(command_catalog.COMMANDS)
    assert _missing([command_catalog.Command("invented", "", "")]) == {"invented"}
    assert _missing(command_catalog.COMMANDS, {}) == set(HANDLERS)
    for name, probe in PROBES.items():
        assert "Nothing changed" in probe(), name
