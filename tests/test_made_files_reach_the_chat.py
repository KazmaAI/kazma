"""A file a turn's tool made reaches the person who asked, in their own chat, without ``send_file``."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from kazma_core.agent import made_files
from kazma_core.agent.state import initial_supervisor_state
from kazma_core.agent.tool_registry import LocalToolRegistry
from kazma_core.paths import data_dir
from kazma_core.spaces import identity, scope
from kazma_core.spaces.files import space_dir
from kazma_core.tools import image_download, image_gen, send_message
from kazma_core.tools.file_write import file_write
from kazma_skills.native.document_generator import tools as generator
from kazma_skills.native.document_processor import tools as processor
from tests._no_models import keep_models_out
from tests.test_answered_card_decides_its_calls import _Script
from tests.test_approval_card_says_why import _graph

PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x02\x00\x00\x00\x02\x00" + b"\x00" * 64
PAGE = {"title": "Plan", "sections": [{"heading": "Plan", "body": "Text"}]}
MAKERS = {
    "generate_image": (image_gen.generate_image, {"prompt": "happy new year"}),
    "download_image": (image_download.download_image, {"url": "https://example.com/ny.png", "name": "ny"}),
    **{name: (getattr(generator, name), PAGE) for name in ("generate_pdf", "generate_docx")},
    "generate_xlsx": (generator.generate_xlsx, {"sheets": [], "filename": "Plan"}),
    "generate_pptx": (processor.generate_pptx, {"title": "Plan", "slides": []}),
    "file_write": (file_write, {"path": "done", "content": "2027"}),  # The model's answer, "Done.", names it.
}


def _write(path: Path, data: bytes = b"made") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


@pytest.fixture
def sent(monkeypatch, tmp_path):
    """The makers' outside parts and the chat app, stubbed; what was sent."""
    out: list[dict] = []

    async def backend(target, text, *, attachments, **_kw):
        out.append({"target": target, **attachments[0]})
        return f"sent:{target}"

    async def generate(self, kind, payload, *, output_name, **_kw):
        path = _write(tmp_path / f"{output_name}.{kind}", f"a {kind}".encode())
        return NS(ok=True, artifact_id="a1", warnings=[], data=NS(export_path=path))

    page = NS(url="https://example.com/ny.png", truncated=False, response=NS(status_code=200, content=PNG, headers={}))
    keep_models_out(monkeypatch, llm=False)
    monkeypatch.setattr(send_message, "_message_backends", {"telegram": backend, "discord": backend})
    monkeypatch.setattr(image_gen, "IMAGE_DIR", tmp_path)
    monkeypatch.setattr("kazma_core.tools.image_backends.router.get_backend",
                        lambda _p: NS(generate=AsyncMock(return_value=PNG)))
    monkeypatch.setattr("kazma_core.web_acquire.http.fetch_public", AsyncMock(return_value=page))
    monkeypatch.setattr(image_download, "_save", lambda data, stem, kind: _write(tmp_path / f"{stem}.{kind}", data))
    monkeypatch.setattr("kazma_core.documents.service.DocumentService.generate", generate)
    monkeypatch.setattr(generator, "_verify_pdf_content", lambda *_a: None)
    monkeypatch.setattr("kazma_core.safety.yolo.is_yolo_active", lambda *_a, **_kw: True)
    return out


async def _turn(platform: str, *plan: list[tuple[str, dict]]) -> tuple[str, list[dict]]:
    registry = LocalToolRegistry(include_builtins=False)
    for name, (function, _) in MAKERS.items():
        registry.register_function(name, function, description="Make a file")
    state = {**initial_supervisor_state(thread_id="t-1"), "messages": [{"role": "user", "content": "Go"}],
             "turn_uid": "u1", "_gateway": {"platform": platform, "delivery_target": "telegram:42"}}
    after = await _graph(_Script(list(plan)), registry).ainvoke(state, {"configurable": {"thread_id": "t-1"}})
    return after["messages"][-1]["content"], list(after["tool_results"].values())


@pytest.mark.parametrize("tool", MAKERS)
async def test_a_made_file_arrives_without_send_file(sent, tool):
    _, results = await _turn("telegram", [(tool, MAKERS[tool][1])])
    assert results[0]["made_files"][-1]["how"] == "sent" and [s["target"] for s in sent] == ["telegram:42"]
    made = Path(results[0]["made_files"][0]["path"])
    assert sent[0]["data"] == made.read_bytes() and (sent[0]["kind"] == "image") == (made.suffix == ".png")
    made.unlink()
    link = re.search(r"/api/chat/files/(att_\w+)", (await _turn("web", [(tool, MAKERS[tool][1])]))[0])
    shared, blob = made_files.load_shared(link.group(1))
    assert len(sent) == 1 and shared.thread_id == "t-1" and blob.read_bytes() == sent[0]["data"]


@pytest.mark.parametrize("files, pictures, arrive", [(3, 0, ["done"]), (4, 0, []), (4, 1, ["png"])])
async def test_the_files_of_a_project_stay_in_its_folder(sent, files, pictures, arrive):
    writes = [("file_write", {"path": f"project-{files}{pictures}/{name}", "content": name})
              for name in ("done", "b.py", "c.py", "d.py")[:files]]
    logo = [[("generate_image", {"prompt": "logo"})]] * pictures
    text, results = await _turn("telegram", writes[:2], writes[2:], *logo)
    assert [s["filename"].rpartition(".")[2] for s in sent] == arrive and "Not sent" not in text
    assert sum("no send_file" in result["content"] for result in results) == 3 + pictures


def _state(path: Path, platform="telegram", target="telegram:42", how="finished", wrote=0, **other) -> dict:
    note = {"path": str(path.resolve()), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "how": how}
    return {"thread_id": "t-1", "turn_uid": "u1", "_gateway": {"platform": platform, "delivery_target": target},
            "turn_wrote": {"turn": "u1", "files": wrote},
            "tool_results": {"c1": {"made_files": [{**note, "turn": "u1"}]}}, **other}


async def _answer(said: str, state: dict) -> tuple[str, dict]:
    messages, change = await made_files.add_made_files([{"role": "assistant", "content": said}], state, said)
    return messages[-1]["content"], {**state, **change}


@pytest.mark.parametrize("case, other", [
    ("own", {}), ("changed", {}), ("store", {}), (".env", {}), ("third", {"how": "written", "wrote": 3}),
    ("fourth", {"how": "written", "wrote": 4}), ("not made", {"tool_results": {}}), ("edited", {"how": "edited"}),
    ("next turn", {"how": "written", "turn_wrote": {"turn": "u0", "files": 9}}),
    ("old", {"turn_uid": "u2"}), ("group", {"target": "telegram:-42"}), ("no send", {"hard_constraints": ["no_send"]}),
    ("guild", {"platform": "discord", "target": "discord:4"}), ("DM", {"platform": "discord", "target": "discord:5"})])
async def test_only_the_turns_own_file_goes_to_a_private_chat(sent, case, other, tmp_path):
    path = _write({"store": data_dir() / "a.pdf", ".env": tmp_path / ".env"}.get(case, tmp_path / "plan.pdf"))
    state = _state(path, **other)
    for chat, server in (("4", "7"), ("5", "")):
        made_files.note_chat(f"discord:{chat}", "discord", {"channel_id": chat, "guild_id": server})
    if case == "changed":
        _write(path, b"something else")
    text, _ = await _answer(f"Here: {path} and {path.name}", state)
    assert (len(sent), "⚠️" in text) == (case in {"own", "third", "next turn", "DM"}, case in {"changed", "store", ".env"})


async def test_another_persons_file_stays(monkeypatch):
    monkeypatch.setattr(identity, "read_registry", lambda: {"spaces": {"ann-s": {"personal_of": "ann"}, "team": {}}})
    with scope.as_if_enforced():
        for bound, owner, shown in (("ann-s", "ann-s", True), ("ann-s", "bob-s", False), ("team", "team", False)):
            path = _write(space_dir(owner) / "files" / "plan.pdf")
            with scope.bind_scope(bound, "ann"):
                text, state = await _answer(f"Here: {path}", _state(path, "web"))
                text, _ = await _answer(text, state)  # A file the answer shows already stays once.
            assert text.count("/api/chat/files/") == shown, (bound, owner)


async def test_a_file_goes_once_and_a_failed_send_is_said(sent, monkeypatch, tmp_path):
    state = _state(_write(tmp_path / "plan.pdf"))
    _, after = await _answer("Here is plan.pdf", state)
    assert (await _answer("Again: plan.pdf", after))[1] and len(sent) == 1
    made = [_state(_write(tmp_path / f"p{n}.pdf"))["tool_results"]["c1"]["made_files"][0] for n in range(11)]
    text, _ = await _answer(" ".join(n["path"] for n in made), {**state, "tool_results": {"c1": {"made_files": made}}})
    assert len(sent) == 11 and text.endswith("Not sent to this chat: `p10.pdf`."), "ten files at most"
    for receipt, said, words in (("Error: refused", "Here", "Not sent to this chat: `plan.pdf`"),
                                 ("Error: refused", "تفضل", "لم يُرسل إلى هذه المحادثة: `plan.pdf`"),
                                 ("Error: [partial] x", "Here", "could not confirm that this arrived: `plan.pdf`")):
        monkeypatch.setitem(send_message._message_backends, "telegram", AsyncMock(return_value=receipt))
        assert words in (await _answer(said, state))[0]


@pytest.mark.parametrize("said, named", [
    ("C:\\Data\\img\\ny_1.png", True), ("saved as img/ny_1.png.", True), ("**ny\\_1.png**", True),
    ("الملف ny_1.png جاهز", True), ("other/ny_1.png", False), ("funny_1.png", False), ("ny_1.png.exe", False)])
def test_how_an_answer_names_a_file(said, named):
    assert made_files._named(said, r"C:\data\img\ny_1.png", True) is named
    assert not made_files._named("ny_1.png", r"C:\data\img\ny_1.png", False), "two files of one name: neither"
