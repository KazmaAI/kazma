"""Ordinary decisions originate in this turn and only on explicit button presses."""
from __future__ import annotations

import json
import logging
import time
from unittest.mock import Mock

import httpx
import pytest

from kazma_tui.app import KazmaTUI
from kazma_tui.chat import ChatPanel
from kazma_tui.i18n import word
from kazma_tui.turn import Turn
from kazma_tui.widgets.hitl_modal import HitlApprovalScreen
from tests.e2e._unified_turn_harness import gate_from_frame, new_session_id

logger = logging.getLogger(__name__)


class Shell(KazmaTUI):
    def compose(self):
        yield ChatPanel()



@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["removed", "expired", "escape", "other", "danger", "deny", "approve", "timeout", "next",
                                  "mismatch", "reason", "noted"])
async def test_live_card_only(case, monkeypatch, tmp_path):
    monkeypatch.setattr("kazma_core.paths.preferences_path", lambda: tmp_path / "prefs.json")
    monkeypatch.setattr(KazmaTUI, "on_mount", lambda self: self.theme_manager.apply_theme(self))
    sid = new_session_id()
    turn = Turn(sid)
    data = {"thread_id": sid, "interrupt_id": "g"}
    turn.apply("approval_required", data)
    item = dict(data, gate_id=gate_from_frame({"data": data}), mechanism="graph",
                tool_name="file_write" if case == "danger" else "file_read", kind="security",
                arguments={"path": "sample.txt"})
    if case in ("approve", "deny", "reason"):
        from kazma_core.safety.hitl_gates import GateRow
        from kazma_ui.hitl_gate_bridge import gate_row_to_pending_item

        args = item["arguments"]
        payload = {"tools": [{"id": "call", "name": "file_read", "args": args}]}
        item = gate_row_to_pending_item(GateRow(
            gate_id="g", thread_id=sid, tool="file_read", args_json=json.dumps(args),
            payload_json=json.dumps(payload),
        ))
    if case == "other":
        item["thread_id"] = "different"
    if case == "mismatch":
        item["gate_id"] = "old"
    # Every card says why it asked (safety.card_notes): the floor's own
    # reason leaves a simple read this terminal's to answer, and says it;
    # any other note (here outside text in memory) is the web page's.
    if case == "reason":
        item.update(card_notes=[{"code": "set_to_ask"}], card_lang="en")
    if case == "noted":
        item.update(card_notes=[{"code": "set_to_ask"}, {"code": "outside_memory"}], card_lang="en")
    pending, calls = [item], []

    def server(req):
        assert req.url.host == "test"
        if req.method == "GET":
            return httpx.Response(200, json={"pending": pending})
        calls.append(json.loads(req.content))
        if case == "timeout":
            raise httpx.ReadTimeout("fixture")
        return httpx.Response(200, json={"ok": True, "approved": case == "approve"})

    app = Shell()
    app.notify = Mock()
    app.terminal_client.http = httpx.AsyncClient(base_url="http://test", transport=httpx.MockTransport(server))
    async with app.run_test(size=(140, 46)) as p:
        chat = app.query_one(ChatPanel)
        chat._turn, chat._session_id = turn, sid
        if case == "approve":
            for extra in ([*item["tools"], *item["tools"]], ["file_read"],
                          [{"name": "file_read", "args": {"path": "other"}}],
                          [dict(item["tools"][0], login_lines="unshown")]):
                assert not app._own_read(dict(item, tools=extra))
        await app._poll_approvals()
        await p.pause()
        assert isinstance(app.screen, HitlApprovalScreen)
        if case in ("removed", "expired"):
            if case == "removed":
                pending.clear()
            else:
                item["approval_deadline"] = time.time() - 1
            await app._poll_approvals()
            await p.pause()
            assert not isinstance(app.screen, HitlApprovalScreen)
        elif case == "next":
            item.update(interrupt_id="next", gate_id="next")
            turn.apply("approval_required", {"thread_id": sid, "interrupt_id": "next"})
            await app._poll_approvals()
            await p.pause()
            await app._poll_approvals()
            await p.pause()
            assert app.screen.gate_key == "next"
            assert app.screen.actionable
        elif case in ("danger", "other", "mismatch", "noted"):
            assert not app.screen.query("#hitl-btn-approve")
            if case == "noted":  # why it asked, said where the web page answers it
                assert len(app.screen.query(".hitl-reason")) == 2
            await p.press("enter")
        elif case == "escape":
            await p.press("escape")
        else:
            if case == "reason":
                from kazma_core.safety.card_notes import NOTE_TEXT

                assert app.screen.reasons == [NOTE_TEXT["set_to_ask"]["en"]]
            action = "approve" if case in ("approve", "reason") else "deny"
            await p.click("#hitl-btn-" + action)
            await p.pause()
            assert calls == [{"action": action, "gate_id": "g", "interrupt_id": "g"}]
            if case == "deny":
                app.notify.assert_called_with(word("chat.denied"))
            return
        assert not calls


@pytest.mark.parametrize("text", ["Tell me", "أخبرني"])
@pytest.mark.parametrize("choice", ["yes", "no", "escape", "close"])
async def test_local_memory_question(text, choice, monkeypatch, tmp_path):
    from kazma_core.agent.local_memory_consent import _card
    from kazma_core.safety.hitl_gates import GateRow
    from kazma_ui.hitl_gate_bridge import gate_row_to_pending_item

    monkeypatch.setattr("kazma_core.paths.preferences_path", lambda: tmp_path / "prefs.json")
    monkeypatch.setattr(KazmaTUI, "on_mount", lambda self: self.theme_manager.apply_theme(self))
    sid, calls = new_session_id(), []
    card = _card(text, "local_memory:person")
    question, = card["items"]
    if choice == "no":
        question["options"].reverse()
    item = gate_row_to_pending_item(GateRow(gate_id="g", thread_id=sid, tool="", kind=card["kind"],
                                            payload_json=json.dumps(card)))

    def server(req):
        if req.method == "GET":
            return httpx.Response(200, json={"pending": [item]})
        calls.append((req.url.path, json.loads(req.content)))
        return httpx.Response(200, json={"ok": True, "approved": True})

    app = Shell()
    app.notify = Mock()
    app.terminal_client.http = httpx.AsyncClient(base_url="http://test", transport=httpx.MockTransport(server))
    async with app.run_test(size=(100, 32)) as pilot:
        chat = app.query_one(ChatPanel)
        chat._turn, chat._session_id = Turn(sid), sid
        assert not app._own_read(item)
        chat._turn.apply("approval_required", {"thread_id": sid, "interrupt_id": "g"})
        chat._session_id = "different"
        assert not app._own_read(item)
        chat._session_id = sid
        times = [{"id": t, "label": t, "anchor": "choice"} for t in ("10:00", "12:00")]
        for change in (dict(thread_id="other"), dict(interrupt_id="old"), dict(gate_id="old"),
                       dict(state="approved"), dict(asker="other"), dict(kind="semantic_confirm"),
                       dict(items=[question, question]), dict(items=[dict(question, question_kind="reminder")]),
                       dict(items=[dict(question, options=times)]), dict(items=[dict(question, options=times,
                                                                                     question_kind="reminder")])):
            assert not app._own_read(dict(item, **change))
        await app._poll_approvals()
        await pilot.pause()
        assert app.screen.actionable and not app.screen.query(".hitl-meta-row, .hitl-args-title")
        assert app.screen.title == question["question"] == str(app.screen.query_one(".hitl-title").render())
        for opt in question["options"]:
            assert str(app.screen.query_one("#hitl-btn-" + opt["id"]).label) == opt["label"]
        if choice in ("escape", "close"):
            await pilot.press("escape" if choice == "escape" else "enter")
            assert not calls
            return
        await pilot.click("#hitl-btn-" + choice)
        await pilot.pause()
        assert calls == [(f"/api/approve/{sid}", {"action": "approve", "gate_id": "g", "interrupt_id": "g",
                                                  "scope": "once", "choices": {"local_memory:person": choice}})]
        app.notify.assert_called_with(word("gate.answered"))
