"""Exercise the received-file contract with generated documents and local graph tools."""
from __future__ import annotations

import asyncio
import hashlib
import os
from uuid import uuid4

import pymupdf as fitz
import pytest
from langgraph.types import Command

from kazma_core.agent.state import initial_supervisor_state
from kazma_core.safety import file_task
from kazma_core.safety.card_notes import note_lines
from tests.test_approval_card_says_why import _cards, _graph, _registry, _Script, gate_on  # noqa: F401
from tests.test_approvals_reach_the_asker import team  # noqa: F401

LANGS = [("en", "Check this worksheet", "Also read notes.pdf"),
         ("ar", "راجعي ورقة الأسئلة", "اقرئي أيضًا notes.pdf")]


def _pdf(path, text):
    path.parent.mkdir(exist_ok=True)
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_htmlbox(fitz.Rect(20, 20, 460, 100), text)
        doc.set_metadata({"title": text})
        doc.save(path)
    return str(path), path.name, hashlib.sha256(path.read_bytes()).hexdigest()


def _start(thread, platform, goal, records):
    state = initial_supervisor_state(thread_id=thread, max_iterations=15)
    state.update(messages=[{"role": "user", "content": goal}], turn_uid=uuid4().hex,
                 _gateway={"platform": platform, "delivery_target": f"{platform}:123"})
    file_task.receive(state, records, goal, "sender")
    file_task.opened(thread, state)
    return state


@pytest.mark.parametrize("lang,goal,more", LANGS)
@pytest.mark.parametrize("case", [
    "two", "same_name", "replaced", "link", "extra_input", "extra_output", "other_chat",
    "other_person", "other_space", "new_message", "parallel", "steer", "stop", "restart",
    "text", "name", "metadata", "answer", "ordinary",
])
async def test_step_after_file_approval(gate_on, tmp_path, monkeypatch, lang, goal, more, case):
    from kazma_core.agent import steer, task_stop

    thread = f"files-{uuid4().hex}"
    first = tmp_path / "received" / (more + ".pdf" if case == "name" else "exam.pdf")
    other = tmp_path / "second" / ("exam.pdf" if case in {"same_name", "link"} else "notes.pdf")
    one = _pdf(first, more if case in {"text", "metadata"} else goal)
    two = _pdf(other, "Second")
    state = _start(thread, "web", goal, [one, two] if case == "two" else [one])
    nonce = file_task.active(thread)
    ran = []
    registry = _registry(ran, outside=False, lang=lang)

    entered = asyncio.Event()
    release = asyncio.Event()

    async def inspect(file_path, **kwargs):
        copy = file_task.input_path(file_path)
        assert copy and str(copy) != file_path
        ran.append((file_path, hashlib.sha256(copy.read_bytes()).hexdigest()))
        if case in {"metadata", "text"}:
            with fitz.open(copy) as doc:
                return doc.metadata["title"] if case == "metadata" else doc[0].get_text()
        if case == "other_person":
            monkeypatch.setattr(file_task, "bound_asker", lambda: "other")
        elif case == "other_space":
            monkeypatch.setattr(file_task, "space_of_state", lambda _: "other")
        elif case == "new_message":
            file_task.opened(thread, {"turn_uid": "next"})
        elif case == "parallel":
            entered.set()
            await asyncio.wait_for(release.wait(), 10)
        elif case == "steer":
            steer.push_soft_steer(thread, more)
        elif case == "stop":
            await task_stop.stop_task_and_children(thread, settle_gates=False)
        elif case == "restart":
            # A checkpoint survives, the process-local task table does not.
            file_task.finish(thread, nonce)
        return more if case == "answer" else "OK"

    async def read(file_path, **kwargs):
        ran.append(("next", file_path, kwargs))
        return "OK"

    registry.register_function("pdf_info", inspect, description="inspect")
    registry.register_function("pdf_split", read, description="split")
    if case == "other_chat":
        _start(thread + "-other", "web", goal, [two])
    args = {"file_path": str(first)}
    if case in {"two", "same_name", "other_chat", "text", "name", "metadata", "answer"}:
        args["file_path"] = str(other)
    elif case == "extra_input":
        args["other_path"] = str(other)
    elif case == "extra_output":
        args["output_name"] = str(other)
    script = _Script([[("pdf_info", {"file_path": str(first)}), ("pdf_split", args)]])
    script.next_turn()
    graph = _graph(script, registry)
    cfg = {"configurable": {"thread_id": thread}}

    async def invoke(value):
        await graph.ainvoke(value, cfg)
        return _cards(await graph.aget_state(cfg))

    try:
        card, = await invoke(state)
        assert first.name in " ".join(note_lines(card["card_notes"], lang))
        assert not ran
        junction = None
        if case == "replaced":
            first.write_bytes(other.read_bytes())
        elif case == "link":
            first.parent.rename(tmp_path / "original")
            if os.name == "nt":
                import _winapi

                _winapi.CreateJunction(str(other.parent), str(first.parent))
                junction = first.parent
            else:
                first.parent.symlink_to(other.parent, target_is_directory=True)
            assert first.samefile(other)
        try:
            answer = Command(resume={"approved": True, "scope": "task"})
            if case == "parallel":
                async def overlap():
                    await asyncio.wait_for(entered.wait(), 10)
                    _start(thread, "web", goal, [two])
                    file_task.finish(thread, nonce)
                    assert file_task.active(thread) and file_task.active(thread) != nonce
                    release.set()

                cards, _ = await asyncio.gather(invoke(answer), overlap())
            else:
                cards = await invoke(answer)
        finally:
            if junction:
                junction.rmdir()
        if case in {"link", "replaced"}:
            assert not ran
            messages = (await graph.aget_state(cfg)).values["messages"]
            assert any("new attachment" in str(m.get("content")) for m in messages if m["role"] == "tool")
            return
        assert ran[0] == (str(first), one[2])
        if case == "ordinary":
            assert not cards and ran[1:] == [("next", str(first), {})]
            return
        assert len(ran) == 1
        if case == "stop":
            assert not file_task.active(thread)
            return
        second, = cards
        assert second["always_ask"] and second["tool"] == "pdf_split"
        if case == "two":
            assert other.name in " ".join(note_lines(second["card_notes"], lang))
            assert not await invoke(Command(resume={"approved": True}))
            assert ran[1:] == [("next", str(other), {})]
        else:
            assert "outside_file_task" in {n["code"] for n in second["card_notes"]}
    finally:
        steer.clear_all_steers(thread)
        for tid in (thread, thread + "-other"):
            file_task.finish(tid, file_task.active(tid))


@pytest.mark.real_features
@pytest.mark.parametrize("lang,goal,more", LANGS)
@pytest.mark.parametrize("platform", ["web", "telegram", "discord", "whatsapp", "slack"])
async def test_only_one_answer_to_the_live_file_card(gate_on, team, tmp_path, monkeypatch,
                                                    lang, goal, more, platform):
    """Real interrupts and durable decisions. No bot or HTTP client."""
    from kazma_core.safety import hitl_gates
    from kazma_core.spaces import threads
    from kazma_core.spaces.scope import bind_scope
    from kazma_gateway.agent_handler.hitl import _approval_card_is_stale
    from kazma_gateway.gateway import IncomingMessage
    from kazma_ui.hitl_decision import GateNotYours, record_gate_decision
    from kazma_ui.hitl_gate_bridge import gate_names_interrupt, gate_pending_from_payload
    from tests.test_approval_card_says_why import _markup

    monkeypatch.setattr(hitl_gates, "_db_path_override", str(tmp_path / "gates.db"))
    monkeypatch.setattr(hitl_gates, "_schema_ready", False)
    thread = "card-" + uuid4().hex
    files = [_pdf(tmp_path / name, goal) for name in ("one.pdf", "two.pdf")]
    asker, other = team.accounts["reem"], team.accounts["omar"]
    ran = []
    registry = _registry(ran, outside=False, lang=lang)

    async def inspect(file_path):
        ran.append(file_path)
        return "OK"

    registry.register_function("pdf_info", inspect, description="inspect")
    script = _Script([[("pdf_info", {"file_path": record[0]}) for record in files]])
    script.next_turn()
    graph = _graph(script, registry)
    cfg = {"configurable": {"thread_id": thread}}

    async def pause(value):
        await graph.ainvoke(value, cfg)
        snapshot = await graph.aget_state(cfg)
        interrupt, = [intr for task in snapshot.tasks for intr in task.interrupts]
        card = dict(interrupt.value, interrupt_id=interrupt.id, thread_id=thread)
        assert card["asker"] == asker and card["tool"] == "pdf_info"
        await gate_pending_from_payload(card)
        if platform != "web":
            assert "hitl:approve:t~" + interrupt.id in _markup(card, platform)
        return card

    async def press(card, who):
        return await record_gate_decision(thread, decision="approved", actor=who, payload=card,
                                          interrupt_id=card["interrupt_id"], require_durable=True)

    try:
        with bind_scope(team.space, asker):
            threads.record_thread(thread, team.space, asker)
            first = await pause(_start(thread, platform, goal, files))
            old = first["interrupt_id"]
            assert not ran
        with bind_scope(team.space, other), pytest.raises(GateNotYours):
            await press(first, other)
        with bind_scope(team.space, asker):
            assert (await hitl_gates.gate_for_async(old)).state == "pending"
            assert await press(first, asker) == old
            with pytest.raises(hitl_gates.TransitionConflict):
                await press(first, asker)
            second = await pause(Command(resume={old: {"approved": True}}))
            live = second["interrupt_id"]
            assert live != old and ran == [files[0][0]]
            if platform == "web":
                assert not await gate_names_interrupt(thread, old, live, second)
                assert await gate_names_interrupt(thread, live, live, second)
            else:
                msg = IncomingMessage(platform, "sender", "approve", context_metadata={"interaction": True})
                assert _approval_card_is_stale(msg, old, second)
                assert not _approval_card_is_stale(msg, live, second)
            assert (await hitl_gates.gate_for_async(live)).state == "pending"
            assert await press(second, asker) == live
            await graph.ainvoke(Command(resume={live: {"approved": True}}), cfg)
            assert ran == [record[0] for record in files]
    finally:
        file_task.finish(thread, file_task.active(thread))


@pytest.mark.parametrize("lang,goal,more", LANGS)
def test_only_a_taken_steer_ends_a_file_grant(tmp_path, monkeypatch, lang, goal, more):
    from kazma_core.agent import steer
    from tests.test_steer_reaches_a_turn import _steer, _task, _world

    config, ledger = _world(tmp_path, monkeypatch)
    thread = f"steer-{lang}"
    one = _pdf(tmp_path / "worksheet.pdf", goal)
    try:
        _start(thread, "web", goal, [one])
        assert not _steer(thread, more)
        assert file_task.active(thread)
        _task(ledger, thread)
        assert _steer(thread, more)
        assert not file_task.active(thread)
        _start(thread, "web", goal, [one])
        steer.push_hard_steer(thread, more)
        assert not file_task.active(thread)
    finally:
        steer.clear_all_steers(thread)
        file_task.revoke(thread)
        ledger.reset_ledger_store()
        config.reset_config_store()


def test_every_covered_document_tool_has_only_reviewed_arguments():
    import inspect

    from kazma_skills.native.document_processor import tools

    for name in file_task.DOCUMENTS:
        assert file_task._INPUTS[name] == set(inspect.signature(getattr(tools, name)).parameters)
        assert not file_task._in_scope(name, {"additional_file": "another.pdf"})
    for filename in ("../other.pdf", r"folder\other.pdf", "C:other.pdf", "other:stream", ".."):
        assert not file_task._in_scope("pdf_split", {"output_name": filename})
    assert file_task._in_scope("pdf_split", {"output_name": "worksheet.pdf", "end_page": 2})
