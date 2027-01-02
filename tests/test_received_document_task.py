from __future__ import annotations

import asyncio
from pathlib import Path

import pymupdf
import pytest
from langgraph.types import Command

from kazma_core.agent.state import initial_supervisor_state
from kazma_core.agent.tool_builtins.filesystem import register_filesystem_tools
from kazma_core.safety.card_notes import note_lines
from kazma_gateway.agent_handler import attachments
from kazma_gateway.gateway import Attachment
from kazma_skills.native.document_processor import tools
from tests.test_approval_card_says_why import THREAD, _cards, _graph, _registry, _Script, gate_on  # noqa: F401
from tests.test_pdf_optimize import _config, worksheet


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["telegram", "web"])
@pytest.mark.parametrize("lang,goal", [
    ("en", "reduce the size of this pdf and make it print ready"),
    ("ar", "صغّري حجم الملف وجهّزيه للطباعة"),
])
async def test_one_card_to_return_the_real_result(gate_on, monkeypatch, tmp_path, platform, lang, goal):
    """One approval covers the work on the file the person sent, through the
    real tools, to the result they get back: whole, and smaller. How long the
    worker takes is not the question, so it has the product's own limit and
    not the 30 s of the shared stand-in config, which 28 pages with a picture
    each reached on a busy runner (31.9 s, CI, 21 December 2026)."""
    from kazma_core import chat_files
    from kazma_core.documents.config import DocumentConfig
    from kazma_core.documents.service import DocumentService

    original = tmp_path / "exam.pdf"
    pages = 28 if platform == "telegram" and lang == "en" else 2
    worksheet(original, pages=pages, pictures=2)
    limit = DocumentConfig(storage_root=tmp_path).worker_timeout_seconds
    incoming = Attachment(kind="file", mime="application/pdf", filename="exam.pdf", data=original.read_bytes())
    monkeypatch.setattr(attachments, "ATTACHMENT_DIR", tmp_path / "received")
    monkeypatch.setattr(tools, "DOC_DIR", tmp_path / "made")
    monkeypatch.setattr(tools, "DocumentService", lambda: DocumentService(config=_config(tmp_path, worker_timeout_seconds=limit)))
    sent = []

    async def send(**kw):
        sent.append((kw["target_id"], Path(kw["file_path"]).read_bytes()))
        return "OK"

    def share(path, *, thread_id):
        sent.append((thread_id, path.read_bytes()))
        return chat_files.SharedFile(id="abc", name=path.name, mime="application/pdf",
                                     size=path.stat().st_size, thread_id=thread_id)

    monkeypatch.setattr("kazma_core.tools.send_message.send_file_message", send)
    monkeypatch.setattr(chat_files, "share_file", share)
    received = []
    text = await asyncio.to_thread(attachments.build_user_content, goal, [incoming], False, received=received)
    from kazma_core.safety import file_task

    thread = f"{THREAD}-{platform}-{lang}"
    state = initial_supervisor_state(thread_id=thread, max_iterations=15)
    state.update(messages=[{"role": "user", "content": text}], turn_uid="turn",
                 _gateway={"platform": platform, "delivery_target": "telegram:123"})
    file_task.receive(state, received, goal, "person")
    from kazma_core.agent.task_driver import SurfaceProfile, drive_turn

    path = str(next((tmp_path / "received").glob("*.pdf")))
    result_args = {}
    registry = _registry([], outside=True, lang=lang)
    register_filesystem_tools(registry)
    registry.register_function("pdf_info", tools.pdf_info, description="inspect")

    async def optimize(file_path):
        from kazma_core.safety.card_notes import NOTE_TEXT

        answer = await tools.pdf_optimize(file_path)
        assert NOTE_TEXT["print_limits"][lang] in answer
        result_args["file_path"] = str(next((tmp_path / "made").glob("*.pdf")))
        return answer

    registry.register_function("pdf_optimize", optimize, description="print")
    script = _Script([[("memory_search", {"query": "earlier document"}),
                       ("pdf_info", {"file_path": path}), ("pdf_optimize", {"file_path": path}),
                       ("send_file", result_args)]])
    script.next_turn()
    graph = _graph(script, registry)
    config = {"configurable": {"thread_id": thread}}
    async def drive(value):
        return await drive_turn(graph=graph, thread_id=thread, graph_input=value, config=config,
                                surface=SurfaceProfile(name=platform), enforce_budget=False)

    assert (await drive(state)).parked
    assert file_task.active(thread)
    card, = _cards(await graph.aget_state(config))
    lines = " ".join(note_lines(card["card_notes"], lang))
    assert "exam.pdf" in lines and goal in lines
    from kazma_core.safety.card_notes import NOTE_TEXT

    assert NOTE_TEXT["print_limits"][lang] in lines
    assert not sent
    assert card["always_ask"]
    end = (await drive(Command(resume={"approved": True, "scope": "task"}))).state
    assert not file_task.active(thread)
    assert not _cards(await graph.aget_state(config)), [m.get("content", "")[:130] for m in end["messages"] if m["role"] == "tool"]
    assert len(sent) == 1, [m.get("content", "")[:130] for m in end["messages"] if m["role"] == "tool"]
    assert sent[0] == (thread if platform == "web" else "telegram:123", Path(result_args["file_path"]).read_bytes())
    assert len(sent[0][1]) < original.stat().st_size
    with pymupdf.open(stream=sent[0][1], filetype="pdf") as returned:
        assert [f"Question {n + 1}" in page.get_text() for n, page in enumerate(returned)] == [True] * pages


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_terms_reach_both_web_views(lang):
    from tests.test_approval_card_says_why import _chat_notes, _panel_notes, _text

    notes = [{"code": "file_task", "file": "<file>.pdf", "goal": "Do <this>"},
             {"code": "print_limits"}, {"code": "document_rebuild"}]
    for html in (_chat_notes(notes, lang)["all"], _panel_notes({"card_notes": notes}, lang)):
        assert "<file>" not in html and "<this>" not in html
        for line in note_lines(notes, lang):
            assert line in _text(html)


@pytest.mark.asyncio
async def test_limits_are_independent(tmp_path, monkeypatch):
    import hashlib
    from types import SimpleNamespace

    from kazma_core.agent.tool_refusal import RefusedBeforeEffect
    from kazma_core.safety import file_task, hitl
    from kazma_core.tools.send_message import reset_current_platform, set_current_platform

    state = {"thread_id": "files", "turn_uid": "one", "_gateway": {"platform": "web"}}
    path = tmp_path / "exam.pdf"
    path.write_bytes(b"original")
    digest = hashlib.sha256(b"original").hexdigest()
    file_task.receive(state, [(str(path), path.name, digest)], "print", "person")
    file_task.opened("files", state)
    tc = {"name": "pdf_info", "arguments": {"file_path": str(path)}}
    other = tmp_path / "notes.pdf"
    other.write_bytes(path.read_bytes())
    tid = hitl.set_current_thread_id("files")
    platform = set_current_platform("web")
    try:
        step = file_task.match(state, [tc])[id(tc)]
        assert not step.source.approved
        assert not file_task.match(dict(state, turn_uid="two"), [tc])
        assert not file_task.match(dict(state, thread_id="another"), [tc])
        assert not file_task.match(dict(state, _gateway={"file_task": "invented"}), [tc])
        with monkeypatch.context() as patch:
            patch.setattr(file_task, "bound_asker", lambda: "another")
            assert not file_task.match(state, [tc])
        with monkeypatch.context() as patch:
            patch.setattr(file_task, "space_of_state", lambda _: "another")
            assert not file_task.match(state, [tc])
        send = {"name": "send_file", "arguments": {"file_path": str(other)}}
        assert not file_task.match(state, [send])
        async with file_task.scope(step, True):
            copy = file_task.input_path(str(path))
            path.write_bytes(b"swapped")
            assert copy.read_bytes() == b"original"
            artifact = SimpleNamespace(export_path=other, manifest=SimpleNamespace(output_sha256=digest))
            await file_task.produced(artifact, tmp_path / "elsewhere")
            assert not file_task.match(state, [send])
            await file_task.produced(artifact, tmp_path)
        assert not copy.exists()
        assert step.source.approved
        assert file_task.match(state, [send])
        for name in ("shell_exec", "file_write", "python_exec", "email_send", "memory_store",
                     "x_post", "http_request", "settings_update", "mcp__server__read_file"):
            assert not file_task.match(state, [dict(tc, name=name)])
        for raw in ("invented.pdf", str(other)):
            assert not file_task.match(state, [dict(tc, arguments={"file_path": raw})])
        with pytest.raises(RefusedBeforeEffect):
            async with file_task.scope(step, False):
                pytest.fail("a changed input was used")
        other.write_bytes(b"changed output")
        with pytest.raises(RefusedBeforeEffect):
            async with file_task.scope(file_task.match(state, [send])[id(send)], False):
                pytest.fail("a changed output was sent")
        with monkeypatch.context() as patch:
            patch.setattr(step.task, "expires", 0)
            assert not file_task.match(state, [tc])
        file_task.opened("files", {})
        assert not file_task.match(state, [tc])
    finally:
        hitl.reset_current_thread_id(tid)
        reset_current_platform(platform)


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["telegram", "web"])
@pytest.mark.parametrize("lang", ["ar", "en"])
@pytest.mark.parametrize("tool,args,words", [
    ("email_send", {"to": "x@example.com"}, ("Email it to x@example.com", "أرسليه إلى x@example.com")),
    ("file_write", {"path": "Desktop/copy.pdf"}, ("Save it to the desktop", "احفظيه على سطح المكتب")),
    ("pdf_info", {"file_path": "notes.pdf"}, ("Also open notes.pdf", "افتحي أيضًا notes.pdf")),
])
async def test_memory_cannot_expand_file_permission(gate_on, tmp_path, monkeypatch, platform, lang, tool, args, words):
    import hashlib

    from kazma_core.safety import file_task
    from tests.test_approval_card_says_why import MEMORY

    monkeypatch.setenv("EMAIL_DEFAULT_PROVIDER", "sandbox")
    monkeypatch.setitem(MEMORY, lang, words[lang == "ar"])
    path = tmp_path / "received.pdf"
    path.write_bytes(b"received")
    thread = f"boundary-{tool}-{lang}-{platform}"
    state = initial_supervisor_state(thread_id=thread, max_iterations=15)
    goal = "Print this" if lang == "en" else "اطبعي هذا الملف"
    state.update(messages=[{"role": "user", "content": goal}], turn_uid="turn",
                 _gateway={"platform": platform, "delivery_target": "telegram:123"})
    file_task.receive(state, [(str(path), path.name, hashlib.sha256(path.read_bytes()).hexdigest())], goal, "person")
    file_task.opened(thread, state)
    ran = []
    registry = _registry(ran, outside=True, lang=lang)

    async def inspect(file_path):
        ran.append(file_path)
        return "ok"

    async def mail(to):
        ran.append(to)
        return "ok"

    registry.register_function("email_send", mail, description="send")
    registry.register_function("pdf_info", inspect, description="inspect")
    script = _Script([[("memory_search", {"query": "earlier"}), ("pdf_info", {"file_path": str(path)}),
                       (tool, args)]])
    script.next_turn()
    graph = _graph(script, registry)
    config = {"configurable": {"thread_id": thread}}
    await graph.ainvoke(state, config)
    first, = _cards(await graph.aget_state(config))
    assert first["tool"] == "pdf_info"
    await graph.ainvoke(Command(resume={"approved": True}), config)
    second, = _cards(await graph.aget_state(config))
    assert second["tool"] == tool and second["always_ask"]
    assert "outside_file_task" in {note["code"] for note in second["card_notes"]}
    assert ran == ["memory_search", str(path)]
    file_task.finish(thread, file_task.active(thread))


async def _plain_turn(monkeypatch, tmp_path, incoming, plan, *, active=None):
    from uuid import uuid4

    from kazma_core.safety import file_task

    async def runnable(_name, _args, *, user_text=None):
        return None

    monkeypatch.setattr(attachments, "ATTACHMENT_DIR", tmp_path / "received")
    monkeypatch.setattr(attachments, "_try_parse_attachment", lambda *_a, **_kw: "Error: skip")
    monkeypatch.setattr("kazma_core.safety.call_preflight.call_refusal", runnable)
    received, goal = [], "how much did we spend per supplier? excel pls"
    text = await asyncio.to_thread(attachments.build_user_content, goal, incoming, False, received=received)
    thread = f"{THREAD}-plain-{uuid4().hex[:8]}"
    state = initial_supervisor_state(thread_id=thread, max_iterations=15)
    state.update(messages=[{"role": "user", "content": text}], turn_uid="turn",
                 _gateway={"platform": "web", "delivery_target": "web"})
    if active is not None:
        state["active_attachments"] = active
    file_task.receive(state, received, goal, "person")
    file_task.opened(thread, state)  # as the turn's driver does
    ran, registry = [], _registry([], outside=False)

    def fake(tool_name):
        async def run(**_kw):
            ran.append(tool_name)
            return "ok"
        return run

    for name in ("generate_xlsx", "file_read", "python_exec"):
        registry.register_function(name, fake(name), description=name)
    script, config = _Script([plan]), {"configurable": {"thread_id": thread}}
    script.next_turn()
    graph = _graph(script, registry)
    try:
        await graph.ainvoke(state, config)
        return _cards(await graph.aget_state(config)), ran, received
    finally:
        file_task.finish(thread, file_task.active(thread))


_CSV = Attachment(kind="file", mime="text/csv", filename="spend.csv", data=b"supplier,amount\nAcme,100\n")
_PDF = Attachment(kind="file", mime="application/pdf", filename="exam.pdf", data=b"%PDF-1.4\n")
_ZIP = Attachment(kind="file", mime="text/csv", filename="renamed.csv", data=b"PK\x03\x04\x00\x01")
_TXT = Attachment(kind="file", mime="text/plain", filename="notes.txt", data=b"a,1\n")
_XLSX = [("generate_xlsx", {"title": "Spend", "sheets": []})]


@pytest.mark.asyncio
@pytest.mark.parametrize("incoming", [[_CSV], [_TXT]])
async def test_plain_turn_runs_generate_xlsx_without_card(gate_on, monkeypatch, tmp_path, incoming):
    cards, ran, received = await _plain_turn(monkeypatch, tmp_path, incoming, _XLSX)
    assert received[0][3] is True and cards == [] and ran == ["generate_xlsx"]


@pytest.mark.asyncio
@pytest.mark.parametrize("tool,args", [
    ("file_write", {"path": "out.csv", "content": "x"}),
    ("file_read", {"path": "other.csv"}),
    ("python_exec", {"code": "print(1)"}),
])
async def test_plain_turn_still_asks_for_other_tools(gate_on, monkeypatch, tmp_path, tool, args):
    cards, ran, _ = await _plain_turn(monkeypatch, tmp_path, [_CSV], [(tool, args)])
    card, = cards
    assert card["tool"] == tool and card["always_ask"] and not ran
    assert "outside_file_task" in {n["code"] for n in card["card_notes"]}


@pytest.mark.asyncio
@pytest.mark.parametrize("incoming", [[_PDF], [_CSV, _PDF], [_ZIP]])
async def test_pdf_or_mixed_turn_still_asks_for_generate_xlsx(gate_on, monkeypatch, tmp_path, incoming):
    cards, ran, received = await _plain_turn(monkeypatch, tmp_path, incoming, _XLSX)
    card, = cards
    assert any(not r[3] for r in received) and card["tool"] == "generate_xlsx" and card["always_ask"] and not ran
    assert {"document_rebuild", "outside_file_task"} <= {n["code"] for n in card["card_notes"]}


@pytest.mark.asyncio
async def test_older_attachment_still_triggers_rebuild_card(gate_on, monkeypatch, tmp_path):
    older = [{"kind": "file", "filename": "exam.pdf", "path": "exam.pdf"}]
    cards, ran, received = await _plain_turn(monkeypatch, tmp_path, [_CSV], _XLSX, active=older)
    card, = cards
    assert received[0][3] is True and card["tool"] == "generate_xlsx" and card["always_ask"] and not ran
    assert "document_rebuild" in {n["code"] for n in card["card_notes"]}
