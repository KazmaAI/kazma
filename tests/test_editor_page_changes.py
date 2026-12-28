"""The editor page's changes to the owner's files (a patch, several at once, a deletion, running a file), and the
Test button of a tool in Settings.

What can go wrong for the owner: a file is changed or deleted without his yes, or another file than the one he was
asked about; half of a change is made and the page says it failed, or none and it says it was made; a member of the
house runs a tool from Settings. The files are real ones in a folder of the test; only the owner's answer is played.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from fastapi.testclient import TestClient
from kazma_core.agent.tool_registry import get_tool_registry
from kazma_core.ide.service import IdeService
from kazma_core.safety.hitl import CANONICAL_DANGER_TOOLS
from kazma_core.security.web_sessions import SESSION_COOKIE, create_session

from tests._secured_app import SECRET, secured_app

LETTER, NOTE = "الموعد يوم الأحد.\nإلى اللقاء.\n", "print('not run')\n"
PATCH = {"path": "رسالة.txt", "old_string": "الأحد", "new_string": "الاثنين"}
CHANGES = {
    "delete": {"path": "رسالة.txt"}, "apply_patch": PATCH, "runfile": {"path": "note.py"},
    "apply_patch_set": {"patches": [PATCH, {"path": "note.py", "old_string": "not run", "new_string": "run"}]},
}


@pytest.fixture
def editor(tmp_path, monkeypatch):
    """The real app over a folder of the test; ``.safety.check`` is where the owner is asked, and he says no."""
    folder = tmp_path / "workspace"
    folder.mkdir()
    (folder / "رسالة.txt").write_bytes(LETTER.encode())
    (folder / "note.py").write_bytes(NOTE.encode())
    (tmp_path / "outside.txt").write_bytes(b"not in the folder")
    monkeypatch.setenv("KAZMA_WORKSPACE", str(folder))
    monkeypatch.setenv("KAZMA_FILE_CHECKPOINTS_DB", str(tmp_path / "checkpoints.db"))
    monkeypatch.setattr("kazma_core.workspace.binding._WORKSPACE_ROOT", folder)
    monkeypatch.setattr("kazma_core.stores.get_workspace_store", lambda: Mock(get_active_workspace=lambda: None))
    safety = SimpleNamespace(enabled=True, is_danger_tool=lambda name: name != "file_read",
                             check=AsyncMock(return_value=False))
    monkeypatch.setattr("kazma_core.swarm.safety.get_safety", lambda: safety)
    client = TestClient(secured_app(monkeypatch), base_url="http://127.0.0.1", raise_server_exceptions=False,
                        headers={"x-kazma-secret": SECRET})
    service = IdeService()
    monkeypatch.setattr("kazma_core.ide.get_ide_service", lambda: service)
    client.safety, client.folder = safety, folder
    return client


def _files(editor) -> dict[str, str]:
    return {p.name: p.read_bytes().decode() for p in (*editor.folder.iterdir(), editor.folder.parent / "outside.txt")}


def _ask(editor, what: str, body: dict) -> dict:
    answer = editor.post(f"/api/ide/{what}", json=body)
    assert answer.status_code == 200, answer.text
    return answer.json()


@pytest.mark.parametrize("what", CHANGES)
def test_after_a_no_nothing_is_changed_and_nothing_is_run(editor, what) -> None:
    before = _files(editor)
    answer = _ask(editor, what, CHANGES[what])
    assert answer["ok"] is False and "denied" in answer["error"], answer
    assert _files(editor) == before
    editor.safety.check.assert_awaited_once()


def test_after_a_yes_the_named_file_and_only_that_one_is_changed(editor) -> None:
    editor.safety.check.return_value = True
    before = _files(editor)
    assert _ask(editor, "apply_patch", PATCH)["ok"] is True
    assert _files(editor) == {**before, "رسالة.txt": LETTER.replace("الأحد", "الاثنين")}
    assert "الاثنين" in editor.safety.check.await_args.kwargs["tool_args"].encode().decode("unicode_escape")
    assert _ask(editor, "delete", CHANGES["delete"])["ok"] is True
    del before["رسالة.txt"]
    assert _files(editor) == before


@pytest.mark.parametrize("path", ["../outside.txt", "folder/../../outside.txt", "nothing.txt", ".", " "])
@pytest.mark.parametrize("what", ["delete", "apply_patch", "runfile"])
def test_a_file_that_is_not_in_the_folder_is_refused_in_words(editor, what, path) -> None:
    editor.safety.check.return_value = True
    before = _files(editor)
    answer = _ask(editor, what, {**PATCH, "path": path})
    assert answer["ok"] is False and "internal_error" not in answer["error"] and answer["error"], answer
    assert _files(editor) == before


def test_a_file_that_could_not_be_deleted_is_not_called_deleted(editor, monkeypatch) -> None:
    """Another program held it open: the page was told "ok" and took it off its list."""
    editor.safety.check.return_value = True
    with monkeypatch.context() as held:
        held.setattr("pathlib.Path.unlink", Mock(side_effect=PermissionError(13, "in use")))
        answer = _ask(editor, "delete", CHANGES["delete"])
    assert answer["ok"] is False and "in use" in answer["error"], answer


def test_several_patches_are_all_made_or_none_is(editor) -> None:
    """The page says "failed" to a set whose second patch does not fit: the first must not be there."""
    editor.safety.check.return_value = True
    before = _files(editor)
    first, second = CHANGES["apply_patch_set"]["patches"]
    for wrong in ({**second, "old_string": "ليس هنا"}, {**second, "path": "../outside.txt"}):
        answer = _ask(editor, "apply_patch_set", {"patches": [first, wrong]})
        assert answer["ok"] is False and answer["error"], answer
        assert _files(editor) == before, "half of the set was written"
    assert _ask(editor, "apply_patch_set", {"patches": []})["error"] == "Missing 'patches'"
    assert _ask(editor, "apply_patch_set", CHANGES["apply_patch_set"])["ok"] is True
    assert _files(editor)["note.py"] == "print('run')\n" and "الاثنين" in _files(editor)["رسالة.txt"]


def test_the_test_button_of_a_tool_asks_like_every_other_way(editor) -> None:
    """Settings runs a tool with what is typed there: a dangerous one needs the owner's yes, whatever is typed."""
    before, button = _files(editor), "/api/settings/tools/{}/test"
    letter = {"path": str(editor.folder / "رسالة.txt")}
    refused = editor.post(button.format("file_delete"), json={"arguments": {**letter, "_hitl_approved": True}}).json()
    assert refused["is_error"] is True and "denied" in refused["content"], refused
    assert _files(editor) == before
    read = editor.post(button.format("file_read"), json={"arguments": letter}).json()
    assert read["is_error"] is False and "الموعد يوم الأحد" in read["content"], read
    editor.safety.check.return_value = True
    member = TestClient(editor.app, base_url="http://127.0.0.1", cookies={
        SESSION_COOKIE: create_session(role="operator", actor="login", username="layla@example.com")})
    assert member.post(button.format("file_delete"), json={"arguments": letter}).status_code == 403
    assert _files(editor) == before


def _run(editor, tool: str, **arguments) -> dict:
    """The tool as an agent calls it, after the owner's yes: a failure whose effects are unknown stops the chat."""
    editor.safety.check.return_value = True
    return asyncio.run(get_tool_registry().execute(tool, arguments))


def test_a_long_text_is_added_whole_and_what_is_no_text_is_refused(editor) -> None:
    before, path, text = _files(editor), str(editor.folder / "note.py"), "سطر طويل\n" * 4000
    for tool in ("file_append", "file_write"):
        for answer in [_run(editor, tool, path=path, content=wrong) for wrong in ({"a": 1}, ["x"], 5, None)]:
            assert answer.get("refused") and "must be text" in answer["content"], answer
            assert _files(editor) == before and not answer.get("effect_uncertain")
    assert _run(editor, "file_append", path=path, content=text)["is_error"] is False
    assert _files(editor) == {**before, "note.py": NOTE + text}


@pytest.mark.parametrize("platform,step", [("telegram", "tools.send_message.send_file_message"), ("web", "chat_files.share_file")])
def test_a_file_that_was_not_sent_is_a_failure_to_the_agent(editor, monkeypatch, platform, step) -> None:
    monkeypatch.setattr("kazma_core.tools.send_message.get_current_platform", lambda: platform)
    monkeypatch.setattr("kazma_core.tools.send_message.get_current_delivery_target", lambda: "telegram:1")
    monkeypatch.setattr("kazma_core.chat_files.web_chat_thread", lambda: "web-1")
    monkeypatch.setattr(f"kazma_core.{step}", Mock(side_effect=OSError("the network is away")))
    answer = _run(editor, "send_file", file_path=str(editor.folder / "note.py"))
    assert answer["is_error"] is True and "network is away" in answer["content"], answer


def test_text_refused_before_it_is_written_lets_the_chat_go_on(editor, monkeypatch) -> None:
    before, note = _files(editor), editor.folder / "note.py"
    note.chmod(0o444)
    for path, encoding in ((editor.folder, "utf-8"), (note, "utf-8"), (editor.folder / "new.txt", "ascii"), (note, "no such")):
        answer = _run(editor, "file_append", path=str(path), content="سلام", encoding=encoding)
        assert answer["is_error"] and answer.get("refused") and not answer.get("effect_uncertain"), answer
        assert "could not append" in answer["content"] and _files(editor) == before
    note.chmod(0o644)
    full = MagicMock(**{"__exit__.side_effect": OSError(28, "No space left on device")})
    monkeypatch.setattr("kazma_core.agent.tool_builtins.filesystem.open", lambda *_a, **_k: full, raising=False)
    answer = _run(editor, "file_append", path=str(note), content="سلام")
    assert "No space left" in answer["content"] and answer["effect_uncertain"] and not answer.get("refused"), answer


def test_a_folder_half_deleted_is_not_called_untouched(editor, monkeypatch) -> None:
    (editor.folder / "papers").mkdir()
    for held, path, untouched in (("shutil.rmtree", "papers", False), ("pathlib.Path.unlink", "note.py", True)):
        with monkeypatch.context() as patch:
            patch.setattr(held, Mock(side_effect=PermissionError(13, "in use")))
            answer = _run(editor, "file_delete", path=str(editor.folder / path))
        assert answer["is_error"] is True and "in use" in answer["content"], answer
        assert (bool(answer.get("refused")), bool(answer.get("effect_uncertain"))) == (untouched, not untouched), answer


def test_the_real_list_of_dangerous_tools_names_what_the_editor_calls() -> None:
    """The owner's part above says yes to every name but one, so it proves nothing about the real list."""
    assert {"file_delete", "file_apply_patch", "file_apply_patch_set"} <= set(CANONICAL_DANGER_TOOLS)


def test_only_readable_workspace_files_get_approval_marks(editor, monkeypatch):
    from kazma_core.tools.file_write import file_mark

    folder = editor.folder
    assert file_mark("missing") == "gone"
    assert file_mark("../outside.txt") is None
    with monkeypatch.context() as granted:
        granted.setattr("kazma_core.tools.file_write.check_path_access", lambda *a: SimpleNamespace(allowed=True))
        assert file_mark("../outside.txt") is None
    assert file_mark(".") is None
    with (folder / "large").open("wb") as stream:
        stream.truncate(8 * 1024 * 1024 + 1)
    assert file_mark("large") is None
    assert file_mark("note.py")
    original = type(folder).open

    def unreadable(path, *args, **kwargs):
        if path == folder / "note.py":
            raise PermissionError
        return original(path, *args, **kwargs)

    monkeypatch.setattr(type(folder), "open", unreadable)
    assert file_mark("note.py") is None


@pytest.mark.parametrize("content", ["mine", "نصي"])
def test_save_over_changed_file(editor, content):
    from kazma_ui.i18n import t

    warning = t("ide.save_changed", "ar" if content == "نصي" else "en", path="draft.txt")
    said = ("احفظ مرة أخرى", "أغلق الملف") if content == "نصي" else ("save again", "close the file")
    assert all(word in warning for word in said)
    editor.safety.check.return_value = True
    target = editor.folder / "draft.txt"
    body = {"path": target.name, "content": content}
    assert _ask(editor, "write", body)["ok"]
    read = "/api/ide/read?path=draft.txt"
    original = editor.get(read).json()["mark"]
    target.write_bytes(b"other")
    editor.safety.check.reset_mock()
    refused = _ask(editor, "write", dict(body, over=original))
    editor.safety.check.assert_not_awaited()
    assert not refused["ok"] and target.read_bytes() == b"other"
    assert refused["changed"] == editor.get(read).json()["mark"] and refused["error"]
    saved = _ask(editor, "write", dict(body, over=refused["changed"]))
    assert saved["ok"] and saved["mark"] == original
    target.unlink()
    assert _ask(editor, "write", dict(body, over=original))["changed"] == "gone"
    assert _ask(editor, "write", dict(body, over="gone"))["ok"]


def test_a_change_while_the_save_is_approved(editor):
    target = editor.folder / "note.py"
    over = editor.get("/api/ide/read?path=note.py").json()["mark"]

    def answer(*args, **kwargs):
        target.write_bytes(b"other")
        return True

    editor.safety.check.side_effect = answer
    refused = _ask(editor, "write", {"path": target.name, "content": "mine", "over": over})
    assert not refused["ok"] and refused["changed"] and target.read_bytes() == b"other"


def test_null_over(editor):
    editor.safety.check.return_value = True
    assert _ask(editor, "write", dict(path="note.py", content="ok", over=None))["ok"]


def test_worker_write_wait(editor):
    target = editor.folder / "note.py"

    def answer(**kwargs):
        target.write_bytes(b"other")
        return True

    editor.safety.check.side_effect = answer
    result = asyncio.run(get_tool_registry().execute("file_write", {"path": target.name, "content": "mine"}))
    assert target.read_bytes() == b"other" and result["refused"]


@pytest.mark.parametrize("case", ["changed", "created", "same", "legacy", "yolo", "delete", "twice", "outside", "again"])
def test_chat_write_card(editor, monkeypatch, case):
    from kazma_core.agent.graph_builder import build_supervisor_graph
    from kazma_core.agent.tool_registry import LocalToolRegistry
    from kazma_core.authority import create_authority
    from kazma_core.cost_breaker import create_cost_breaker
    from kazma_core.safety.commitment.resume import build_resume_command
    from kazma_core.tracing import KazmaTracer
    from langgraph.checkpoint.memory import InMemorySaver

    from tests._no_models import keep_models_out
    from tests.test_answered_card_decides_its_calls import _Script, _card, _config, _run, _tool_text, _turn

    keep_models_out(monkeypatch, llm=False)
    monkeypatch.setenv("KAZMA_COMMITMENT_ENABLED", "0")
    monkeypatch.setattr("kazma_core.safety.hitl.yolo_holds", lambda *a, **kw: case == "yolo")
    editor.safety.check.return_value = True
    target = editor.folder / "draft.txt"
    if case != "created":
        target.write_bytes(b"old")
    registry = LocalToolRegistry()
    calls = [("file_write", {"path": target.name, "content": "mine"})]
    if case == "delete":
        calls.insert(0, ("file_delete", {"path": target.name}))
    if case in ("twice", "outside"):
        calls.insert(0, ("file_write", {"path": target.name, "content": "first"}))
    graph = build_supervisor_graph(
        llm=_Script([calls]),
        system_prompt="base", tool_definitions=registry.get_tool_definitions(),
        tool_executor=registry, cost_breaker=create_cost_breaker(),
        authority=create_authority(model="test", window=128000), tracer=KazmaTracer(backend="console"),
        checkpointer=InMemorySaver(), hitl_config={"enabled": True},
    )
    thread = "write-" + case
    prompt = "احفظ مسودتي في الملف" if case == "created" else "Save my draft"
    snap = _run(_turn(graph, thread, prompt))
    if case != "yolo":
        card, iid = _run(_card(graph, thread))
        if case == "legacy":
            card = {k: v for k, v in card.items() if k != "file_marks"}
        if case == "again":
            monkeypatch.setattr("kazma_core.agent.graph_tool_worker._forget_changed", lambda *a: True)
            _run(graph.ainvoke(build_resume_command(card, approved=True, interrupt_id=iid), _config(thread)))
            repeated, iid = _run(_card(graph, thread))
            assert repeated["file_marks"] == card["file_marks"]
            card = repeated
            monkeypatch.setattr("kazma_core.agent.graph_tool_worker._forget_changed", lambda *a: False)
        if case not in ("same", "delete", "twice"):
            target.write_bytes(b"other")
        answer = build_resume_command(card, approved=True, interrupt_id=iid, extra={"file_marks": {"fake": "gone"}})
        assert answer.resume[iid].get("file_marks") == card.get("file_marks")
        _run(graph.ainvoke(answer, _config(thread)))
        snap = _run(graph.aget_state(_config(thread)))
    assert not snap.next
    result = _tool_text(snap, "file_write")
    if case == "outside":
        assert sum("nothing was written" in str(r.get("content")) for r in snap.values["tool_results"].values()) == 2
    if case in ("changed", "created", "outside", "again"):
        assert target.read_bytes() == b"other", result
        if case == "created":
            assert "تغيّر" in result and "لم يُكتب شيء" in result and "اقرأ" in result
        else:
            assert "changed" in result and "nothing was written" in result and "read" in result.lower()
    else:
        assert target.read_bytes() == b"mine", result
