"""What a turn's file is when it is sent: the turn's own, unchanged, in the asker's own chat, and said when it stays."""

from __future__ import annotations

import hashlib
import re
import shutil
from types import SimpleNamespace as NS
from unittest.mock import Mock

import httpx
import pytest

from kazma_core.agent import made_files
from kazma_core.agent.tool_builtins.filesystem import register_filesystem_tools
from kazma_core.agent.tool_registry import LocalToolRegistry
from kazma_core.safety import file_task, hitl
from kazma_core.spaces import chat_links, identity, scope, threads
from kazma_core.tools import send_message
from kazma_core.tools.file_apply_patch import file_apply_patch
from kazma_core.tools.file_write import file_write
from kazma_core.workspace.binding import resolve_active_root
from kazma_gateway.adapters.telegram import TelegramAdapter
from kazma_gateway.agent_handler.graph import make_gateway_send_handler
from kazma_gateway.gateway import GatewayManager
from kazma_skills.native.document_generator.tools import generate_docx, generate_pdf
from kazma_skills.native.document_processor import tools as processor
from tests.test_chat_apps_switch import _link, _person, _switch, dana, enforced, store  # noqa: F401
from tests.test_data_folder_links import _link as link_folder
from tests.test_made_files_reach_the_chat import PNG, _answer, _state, _turn, _write, sent  # noqa: F401


def _noted(notes: list[dict], **other) -> dict:
    """The state of a turn whose one call made *notes*."""
    made = [{**note, "turn": "u1"} for note in notes]
    return {"thread_id": "t-1", "turn_uid": "u1", "tool_results": {"c1": {"made_files": made}},
            "_gateway": {"platform": "telegram", "delivery_target": "telegram:42"}, **other}


def _file_tool(name: str):
    registry = LocalToolRegistry(include_builtins=False)
    register_filesystem_tools(registry)
    return registry._tools[name].func


@pytest.mark.real_features
async def test_with_spaces_on_only_the_askers_own_chat_gets_it(sent, dana, tmp_path):  # noqa: F811
    omar = _person("omar")
    _switch(omar, True)
    _link(omar, "telegram", "888", "telegram:888")
    hers, his = (next(key for key, space in identity.read_registry()["spaces"].items()
                      if space.get("personal_of") == person) for person in (dana.id, omar["id"]))
    threads.record_thread("t-1", hers, dana.id)
    threads.record_thread("t-omar", his, omar["id"])
    path = _write(tmp_path / "plan.pdf")

    def chat(target: str, platform: str = "telegram", thread: str = "t-1") -> bool:
        return made_files._chat({**_state(path, platform, target), "thread_id": thread}) is not None

    with scope.bind_scope(hers, dana.id):
        for target in ("telegram:888", "telegram:777101"):  # Omar's chat, then her own.
            await _answer("Here is plan.pdf", _state(path, "telegram", target))
        assert [s["target"] for s in sent] == ["telegram:777101"]
        assert chat("telegram:777101") and chat(dana.chats["slack"], "slack") and chat("", "web")
        assert not chat("telegram:777101", thread="t-omar") and not chat("telegram:777101", "slack")
        _switch(dana.person, False)
        assert not chat("telegram:777101"), "her chat apps are off"
        _switch(dana.person, True)
        chat_links.unlink(dana.id, "telegram", "777101", by=dana.id)
        assert not chat("telegram:777101"), "not linked any more"


async def test_a_file_that_moved_behind_a_link_stays(sent, tmp_path):  # noqa: F811
    state = _state(_write(tmp_path / "out" / "plan.pdf"))
    shutil.rmtree(tmp_path / "out")
    link_folder(tmp_path / "out", tmp_path / "elsewhere")
    _write(tmp_path / "elsewhere" / "plan.pdf")
    assert "Not sent" in await _answer("Here is plan.pdf", state) and not sent


async def test_the_web_chat_holds_the_bytes_that_were_checked(monkeypatch, tmp_path):
    share = made_files.share_file
    monkeypatch.setattr(made_files, "share_file", lambda path, **kw: share(_write(path, b"something else"), **kw))
    text = await _answer("Here is plan.pdf", _state(_write(tmp_path / "plan.pdf"), "web"))
    shared, blob = made_files.load_shared(re.search(r"/api/chat/files/(\w+)", text).group(1))
    assert blob.read_bytes() == b"made" and shared.size == 4


async def test_the_result_of_a_received_document_goes_once(sent, tmp_path):  # noqa: F811
    """``send_file`` sends its private copy of the file the task names."""
    received, result = _write(tmp_path / "exam.pdf", b"original"), _write(tmp_path / "exam-print.pdf", b"result")
    state = _noted([])
    file_task.receive(state, [(str(received), received.name, hashlib.sha256(b"original").hexdigest())], "print", "ann")
    file_task.opened("t-1", state)
    hitl.set_current_thread_id("t-1")
    send_message.set_current_platform("telegram")
    send_message.set_current_delivery_target("telegram:42")

    def step(name: str, path) -> file_task.Step:
        call = {"name": name, "arguments": {"file_path": str(path)}}
        return file_task.match(state, [call])[id(call)]

    notes = made_files.start_notes()
    async with file_task.scope(step("pdf_optimize", received), True):
        manifest = NS(output_sha256=hashlib.sha256(b"result").hexdigest())
        await file_task.produced(NS(export_path=result, manifest=manifest), tmp_path)
        made_files.note_made(result, "finished")
    async with file_task.scope(step("send_file", result), False):
        assert "File sent" in await _file_tool("send_file")(file_path=str(result))
    await _answer(f"Here it is: {result.name}", _noted(notes))
    assert [s["filename"] for s in sent] == ["exam-print.pdf"]


@pytest.mark.parametrize("edit", [
    lambda path: file_write(path, "mine again\n"), lambda path: _file_tool("file_append")(path=path, content="more\n"),
    lambda path: file_apply_patch(path, old_string="words", new_string="text")])
@pytest.mark.parametrize("other_hand", [False, True])
async def test_a_file_another_hand_changed_before_an_edit_stays(sent, edit, other_hand):  # noqa: F811
    path = resolve_active_root() / "notes.md"
    path.unlink(missing_ok=True)
    notes = made_files.start_notes()
    await file_write(str(path), "my words\n")
    if other_hand:
        _write(path, b"another's words\n")
    await edit(str(path))
    text = await _answer("See notes.md", _noted(notes))
    assert (len(sent), "Not sent" in text) == ((0, True) if other_hand else (1, False))


async def test_a_file_the_model_was_told_goes_is_said_when_it_stays(sent, monkeypatch):  # noqa: F811
    monkeypatch.setattr(made_files, "_chat", Mock(side_effect=[("telegram", "telegram:42"), None]))
    text, _ = await _turn("telegram", [("file_write", {"path": "told/done", "content": "2027"})])
    assert text.endswith("Not sent to this chat: `done`.") and not sent


async def test_a_file_the_app_refuses_leaves_nothing_in_the_chat(sent, monkeypatch, tmp_path):  # noqa: F811
    calls = []

    def answer(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path.rsplit("/", 1)[-1])
        return httpx.Response(413 if calls[-1] == "sendDocument" else 200, json={"ok": False, "description": "Big"})

    adapter, manager = TelegramAdapter(token="1:x"), GatewayManager()
    adapter._http = httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="https://example.invalid/bot")
    manager.add_adapter(adapter)
    monkeypatch.setitem(send_message._message_backends, "telegram", make_gateway_send_handler(manager, None))
    text = await _answer("Here is plan.pdf", _state(_write(tmp_path / "plan.pdf")))
    assert calls == ["sendDocument"] and text.endswith("Not sent to this chat: `plan.pdf`.")


async def _in_two_steps(page: str, _logo: str) -> None:
    answer = await processor.pdf_split(page, output_name="plan")
    await processor.pdf_optimize(answer.rpartition("Saved to: ")[2], output_name="plan")


@pytest.mark.parametrize("make", [
    _in_two_steps,
    lambda page, _logo: generate_pdf("plan", markdown_path=page),
    lambda _page, logo: generate_docx("plan", [{"heading": "Plan", "body": f"![logo]({logo})"}]),
    lambda _page, logo: processor.generate_pptx("plan", [{"heading": "Plan", "image": logo}]),
    lambda page, _logo: processor.convert_document(page, "pdf", "plan"),
    lambda page, _logo: processor.pdf_merge([page], "plan"),
    lambda page, _logo: processor.pdf_optimize(page, output_name="plan"),
    lambda page, _logo: processor.pdf_split(page, output_name="plan"),
    lambda page, _logo: processor.pdf_fill_form(page, {"name": "Ann"}, "plan"),
    lambda page, _logo: processor.pdf_redact(page, ["Ann"], "plan")])
@pytest.mark.parametrize("ours, said, goes", [(False, "Here", 0), (False, "Here is plan", 1), (True, "Here", 1)])
async def test_a_document_of_an_older_file_goes_only_when_named(  # noqa: F811
        sent, monkeypatch, tmp_path, make, ours, said, goes):
    async def work(self, *_a, output_name, **_kw):
        report = NS(provenance={"report": {"before_bytes": 2, "after_bytes": 1}})
        made = NS(export_path=_write(tmp_path / output_name), manifest=report)
        return NS(ok=True, artifact_id="a1", warnings=[], data=made)

    for name in ("generate", "convert", "pdf_merge", "pdf_optimize", "pdf_split", "pdf_fill_form", "redact"):
        monkeypatch.setattr(f"kazma_core.documents.service.DocumentService.{name}", work)
    page, logo = _write(resolve_active_root() / "page.md", b"# Plan"), _write(resolve_active_root() / "logo.png", PNG)
    notes = made_files.start_notes()
    if ours:
        made_files.note_made(page)
        made_files.note_made(logo)
    await make(str(page), str(logo))
    await _answer(said, _noted(notes))
    assert [s["filename"] for s in sent] == ["plan"] * goes
