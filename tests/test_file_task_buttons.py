from __future__ import annotations

import asyncio

import pytest

from kazma_core.safety import task_grants
from tests.test_approval_card_says_why import PLATFORMS, _markup, _press


def _file_card():
    return {"tool": "pdf_info", "type": "hitl_approval", "kind": "security",
            "tools": [{"id": "one", "name": "pdf_info", "args": {"file_path": "exam.pdf"}}],
            "always_ask": True, "card_lang": "en", "interrupt_id": "g1",
            "card_notes": [{"code": "file_task", "file": "exam.pdf", "goal": "print"}]}


@pytest.mark.parametrize("platform", PLATFORMS)
def test_only_the_scoped_file_task_is_offered(platform):
    card = _file_card()
    assert "approve_task" in _markup(card, platform)
    card["card_notes"].append({"code": "outside_file_task"})
    assert "approve_task" not in _markup(card, platform)
    assert "approve_task" not in _markup(dict(card, always_ask=False, tool="python_exec",
                                               tools=[], card_notes=[]), platform)


def test_a_file_press_never_grants_the_thread(monkeypatch):
    task_grants.clear_task_grant("thread")
    recorder, _, _ = asyncio.run(_press(_file_card(), "approve_task", monkeypatch))
    recorder.assert_awaited()
    assert not task_grants.has_task_grant("thread")


def test_card_grant_covers_local_steps_only():
    from kazma_core.safety.hitl import standing_approval
    from kazma_core.safety.unasked import BY_TASK_GRANT

    thread = "limited-approval"
    try:
        assert task_grants.grant_task(thread, from_card=True)["active"]
        assert standing_approval(thread, "file_write") == BY_TASK_GRANT
        for tool in ("shell_exec", "python_exec", "email_send", "memory_store", "http_request", "send_file",
                     "mcp__files__write", "x_post", "vault_store", "settings_update"):
            assert standing_approval(thread, tool) is None, tool
    finally:
        task_grants.clear_task_grant(thread)
