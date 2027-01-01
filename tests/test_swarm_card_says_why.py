"""The worker's own reason travels from the bus to each web view."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from kazma_core.safety import bus_bridge, hitl_gates, yolo
from kazma_core.safety.card_notes import note_lines
from kazma_core.safety.outside_text_fetch import outside_text_scope
from kazma_core.swarm import safety, shared_approvals, single_operator
from kazma_core.swarm.bus import NullBusAdapter
from kazma_core.swarm.safety import SafetyMiddleware
from kazma_ui.gate_view import resolve_gate_views, worker_outcome
from kazma_ui.hitl_gate_bridge import gate_row_to_pending_item
from tests import test_approval_card_says_why as cards
from tests.test_outside_text_fetch import _registry
from tests.test_swarm_bus_approvals import _Card, _middleware, _until

HOST = {"code": "outside_fetch", "host": "source.invalid"}
TASK = {"ar": "لخّصي هذه الصفحة من فضلك", "en": "Please summarize this page."}


@pytest.fixture(autouse=True)
def _local(tmp_path, monkeypatch):
    monkeypatch.setattr(hitl_gates, "_db_path_override", str(tmp_path / "gates.db"))
    monkeypatch.setattr(yolo, "yolo_allowed", lambda: True)
    monkeypatch.setattr(single_operator, "swarm_refusal", lambda: None)


def _ask(tool, args, notes, lang="en", *, always=False):
    captured = {}

    def read(gate_id):
        captured["swarm"] = shared_approvals.describe(gate_id)
        row = hitl_gates.gate_for(gate_id)
        if row:
            captured["row"] = row
            captured["dashboard"] = gate_row_to_pending_item(row)
            view, = resolve_gate_views([], [worker_outcome(row)], authoritative=True)
            captured["chat"] = view["payload"]
        assert shared_approvals.resolve(gate_id, False, actor="test")

    async def post(*, task_id, proposed_output, **_):
        captured["posted"] = proposed_output
        await asyncio.to_thread(read, task_id)

    adapter = SimpleNamespace(adapter=object(), request_approval=post)
    with outside_text_scope(TASK[lang]):
        assert not asyncio.run(SafetyMiddleware()._ask_the_bus(
            adapter, tool, json.dumps(args), "chat", "task", "worker", 30,
            card_notes=notes, always_ask=always))
    return captured


def _swarm_html(view, lang):
    source = (cards.JS / "swarm.js").read_text(encoding="utf-8")
    panel = cards._slice(source, "  var approvalPoll", "  function loadApproval(")
    escape = cards.js_function_body(source, "esc")
    return cards._node(f"""
        const window = {{KazmaBidi: {{markHidden: text => [text, false]}}}};
        const words = {json.dumps(cards._bridge(lang))};
        const t = key => words[key.slice(5)] || key;
        const body = {{querySelector: () => null}};
        const $ = id => id === 'swarm-approval-body' ? body : null;
        {escape}
        {panel}
        renderApproval({json.dumps(view)});
        console.log(JSON.stringify(body.innerHTML));
    """)


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_same_reason_on_each_page_and_after_a_decision(lang):
    result = _ask("read_url", {"url": "https://source.invalid/path"}, [HOST], lang)
    row = result["row"]
    assert row.payload()["card_notes"] == [HOST]
    assert row.payload()["card_lang"] == lang
    assert note_lines([HOST], lang)[0] in result["posted"]
    settled = shared_approvals.describe(row.gate_id)
    assert settled["status"] == "denied"
    for page in (result["chat"], result["dashboard"]):
        assert page["always_ask"] and not page["yolo_allowed"]
        assert "/yolo" in page["worker_tip"]
    for current in ("en", "ar"):
        reason, = note_lines([HOST], current)
        for html in (cards._chat_notes(result["chat"]["card_notes"], current)["all"],
                     cards._panel_notes(result["dashboard"], current),
                     _swarm_html(result["swarm"], current), _swarm_html(settled, current)):
            assert cards._text(html).count(reason) == 1


def test_a_one_time_card_leaves_the_value_out():
    notes = [{"code": "outside_memory"}, {"code": "set_to_ask"}]
    result = _ask("vault_store", {"name": "work", "value": "fake-private-value"}, notes, always=True)
    for page in ("chat", "dashboard", "swarm"):
        assert result[page]["card_notes"] == [*notes, {"code": "hidden_parts", "count": 1}]
        assert not result[page].get("worker_tip")
    assert "fake-private-value" not in str(result)
    assert "args" not in result["row"].payload()
    assert "arguments" not in result["row"].payload()


def test_direct_worker_uses_the_existing_reason():
    result = _ask("request_path_access", {"path": "/example"}, None)
    assert result["swarm"]["card_notes"] == [{"code": "always_ask"}]
    assert not result["dashboard"]["worker_tip"]


def _deny_pending(monkeypatch, request, telegram=None):
    worker = _middleware(monkeypatch, telegram.adapter if telegram else NullBusAdapter())
    monkeypatch.setattr(safety, "get_safety", lambda: worker)
    monkeypatch.setattr(bus_bridge, "_POLL_INTERVAL_SECONDS", 0.01)
    bus_bridge.record_watcher()

    async def deny():
        if telegram:
            await _until(lambda: telegram.buttons)
        while not (rows := await hitl_gates.pending_gates_async()):
            await asyncio.sleep(0.01)
        row, = rows
        if telegram:
            telegram.click(telegram.reject_button())
        else:
            await hitl_gates.claim_gate_async(row.gate_id, "deny", "test")
        return row

    async def run():
        return await asyncio.wait_for(asyncio.gather(request(worker), deny()), 10)

    result, row = asyncio.run(run())
    assert row.mechanism == ("swarm_bus" if telegram else "bus_bridge")
    return result, row


@pytest.mark.parametrize("lang", ["en", "ar"])
@pytest.mark.parametrize("connected", [False, True], ids=["web", "telegram"])
def test_worker_fetch_after_outside_text(monkeypatch, lang, connected):
    telegram = _Card("telegram", monkeypatch) if connected else None
    args = {"url": "https://source.invalid/path"}
    fetched = []
    registry = _registry(fetched)
    with outside_text_scope(TASK[lang], inherited={"read": True}):
        result, row = _deny_pending(monkeypatch, lambda _: registry.execute("read_url", args), telegram)
    assert result["refused"] and not fetched
    assert row.payload().get("card_notes", []) == [HOST]
    assert row.payload()["card_lang"] == lang
    dashboard = gate_row_to_pending_item(row)
    chat = resolve_gate_views([], [row], authoritative=True)[0]["payload"]
    assert chat["args"] == dashboard["arguments"] == args
    reason, = note_lines([HOST], lang)
    assert reason in cards._text(cards._chat_notes(chat["card_notes"], lang)["all"])
    assert reason in cards._text(cards._panel_notes(dashboard, lang))
    if telegram:
        assert reason in telegram.posts[0]


@pytest.mark.parametrize("cut", [False, True])
def test_bridge_card_keeps_the_call_or_warns_alongside_the_reason(cut):
    args = {"url": "https://source.invalid/path"}
    row = hitl_gates.GateRow("gate", "chat", "read_url", mechanism="bus_bridge",
                             args_json='{"url":' if cut else json.dumps(args),
                             payload_json=json.dumps({"card_notes": [HOST]}))
    dashboard = gate_row_to_pending_item(row)
    chat = resolve_gate_views([], [row], authoritative=True)[0]["payload"]
    expected = [HOST, {"code": "text_missing"}] if cut else [HOST]
    assert dashboard["card_notes"] == expected
    assert chat.get("args") == dashboard["arguments"] == ({} if cut else args)
    assert chat["card_notes"] == expected
    for card in (chat, dashboard):  # one call, one decision: no button that promises more
        assert card["always_ask"] and not card["yolo_allowed"]


def test_direct_mcp_without_notes_uses_the_approval_floor(monkeypatch):
    approved, row = _deny_pending(monkeypatch, lambda worker: worker.check(
        "mcp__files__write_file", '{"path":"one.txt"}', force_danger=True))
    assert not approved
    assert row.payload().get("card_notes", []) == [{"code": "mcp_not_allowlisted"}]


def test_swarm_escapes_values_and_accepts_an_old_record():
    notes = [HOST, {"code": "git_programs", "items": ["one", "<b>two</b>"]}]
    html = _swarm_html({"card_notes": notes}, "ar")
    assert "<b>" not in html
    for line in note_lines(notes, "ar"):
        assert line in cards._text(html)
    assert HOST["host"] not in _swarm_html({}, "ar")


def test_an_open_request_without_a_registry_keeps_the_note(monkeypatch):
    monkeypatch.setattr(hitl_gates, "gate_registry_enabled", lambda: False)
    result = _ask("read_url", {"url": "https://source.invalid"}, [HOST])
    assert "row" not in result
    assert result["swarm"]["card_notes"] == [HOST]
    assert result["swarm"]["arguments"] is None


def test_a_cut_call_keeps_both_the_reason_and_the_warning(monkeypatch):
    monkeypatch.setattr(hitl_gates, "_ARGS_MAX", 10)
    result = _ask("read_url", {"url": "https://source.invalid"}, [HOST])
    for page in ("chat", "dashboard"):
        assert result[page]["card_notes"] == [HOST, {"code": "text_missing"}]
        assert not result[page]["worker_tip"]
    assert result["row"].text_missing()


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_invisible_characters_in_reasons_are_marked(lang):
    notes = [dict(HOST, host="sou\u200brce.invalid"),
             {"code": "git_programs", "items": ["gi\u200bt", "ordinary"]}]
    result = _ask("read_url", {"url": "https://source.invalid"}, notes, lang)
    expected = [dict(HOST, host="sou⟨U+200B⟩rce.invalid"),
                {"code": "git_programs", "items": ["gi⟨U+200B⟩t", "ordinary"]}]
    for page in ("chat", "dashboard", "swarm"):
        assert result[page]["card_notes"] == expected
    for line in note_lines(expected, lang):
        assert line in result["posted"]


def test_open_reason_survives_a_temporarily_unavailable_record(monkeypatch):
    describe = shared_approvals.describe

    def while_unavailable(gate_id):
        with monkeypatch.context() as patch:
            patch.setattr(hitl_gates, "gate_for", lambda *args, **kwargs: None)
            return describe(gate_id)

    monkeypatch.setattr(shared_approvals, "describe", while_unavailable)
    result = _ask("read_url", {"url": "https://source.invalid/path"}, [HOST])
    assert result["row"].payload()["card_notes"] == [HOST]
    assert result["swarm"]["arguments"] is None
    assert result["swarm"]["card_notes"] == [HOST]


def test_only_display_fields_go_on_the_card():
    notes = [dict(HOST, extra="fake-private-value"),
             {"code": "git_programs", "items": ["https://test:fake-private-value@source.invalid"]}]
    result = _ask("read_url", {"url": "https://source.invalid"}, notes)
    assert "fake-private-value" not in str(result)
    assert result["row"].payload()["card_notes"][0] == HOST
    assert "source.invalid" in result["swarm"]["card_notes"][1]["items"][0]
