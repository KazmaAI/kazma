"""Fixed slash forms must consume the entire message before acting."""

from __future__ import annotations

import re

import pytest

from kazma_core.agent import command_catalog, plan_mode
from kazma_core.memory import forget
from kazma_gateway.slash_commands import resolve_slash_command
from tests.test_memory_changes import _changes, _current, _fact, _turn
from tests.test_memory_forget import WORK_Q, _chat, _live_turn, _texts
from tests.test_memory_forget import mem  # noqa: F401 (fixture)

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


# The catalogue has no effect flag. Classify even read-only additions explicitly.
EXCEPTIONS = {
    "display": "help sessions seasons status cost context",
    "task or full argument": "research swarm steer edit session season switch report long mission new space",
    "stop or restrict": "abort stop",
    "not yet: mixed task and permission controls": "unrestricted yolo hitl",
    "not yet: channel-specific session and history handlers": "reset compact undo fork replay",
    "not yet: account and settings selectors": "config personality model models",
    "not yet: nested actions with different argument counts": "runs ide skill documents docs kb x",
}


PROBES = {
    "memory": lambda: _send("/memory off confirm?"),
    "plan": lambda: plan_mode.apply_plan_command("tails", "/plan go now").reply,
}


def _missing(commands):
    covered = {name for group in EXCEPTIONS.values() for name in group.split()}
    return {cmd.name for cmd in commands} - covered - PROBES.keys()


def test_catalogue():
    assert not _missing(command_catalog.COMMANDS)
    assert _missing([command_catalog.Command("invented", "", "")]) == {"invented"}
    for name, probe in PROBES.items():
        assert "Nothing changed" in probe(), name
