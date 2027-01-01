"""A file a turn's tool made reaches the person who asked, in their own chat, without ``send_file``."""

from __future__ import annotations

import asyncio
import hashlib
import re
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from kazma_core.agent import made_files
from kazma_core.agent.state import initial_supervisor_state
from kazma_core.agent.tool_registry import LocalToolRegistry
from kazma_core.chat_files import plain_name
from kazma_core.paths import data_dir
from kazma_core.spaces import files as space_files, identity, scope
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
    made = Path(results[0]["made_files"][0]["path"])
    got = [(s["target"], s["data"], s["kind"] == "image") for s in sent]
    assert got == [("telegram:42", made.read_bytes(), made.suffix == ".png")]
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


async def _answer(said: str, state: dict) -> str:
    return (await made_files.add_made_files([{"role": "assistant", "content": said}], state, said))[-1]["content"]


@pytest.mark.parametrize("case, other", [
    ("own", {}), ("changed", {}), ("store", {}), (".env", {}), ("third", {"how": "written", "wrote": 3}),
    ("fourth", {"how": "written", "wrote": 4}), ("not made", {"tool_results": {}}), ("edited", {"how": "edited"}),
    ("next", {"how": "written", "turn_wrote": {"turn": "u0", "files": 9}}),
    ("old", {"turn_uid": "u2"}), ("group", {"target": "telegram:-42"}), ("no send", {"hard_constraints": ["no_send"]}),
    ("guild", {"platform": "discord", "target": "discord:4"}), ("DM", {"platform": "discord", "target": "discord:5"})])
async def test_only_the_turns_own_file_goes_to_a_private_chat(sent, case, other, tmp_path):
    path = _write({"store": data_dir() / "a.pdf", ".env": tmp_path / ".env"}.get(case, tmp_path / "plan.pdf"))
    state = _state(path, **other)
    for chat, server in (("4", "7"), ("5", "")):
        made_files.note_chat(f"discord:{chat}", "discord", {"channel_id": chat, "guild_id": server})
    if case == "changed":
        _write(path, b"something else")
    text = await _answer(f"Here: {path} and {path.name}", state)
    assert (len(sent), "Not" in text) == (case in {"own", "third", "next", "DM"}, case in {"changed", "store", ".env"})


async def test_another_persons_file_stays(monkeypatch):
    monkeypatch.setattr(identity, "read_registry", lambda: {"spaces": {"ann-s": {"personal_of": "ann"}, "team": {}}})
    with scope.as_if_enforced():
        for bound, owner, shown in (("ann-s", "ann-s", True), ("ann-s", "bob-s", False), ("team", "team", False)):
            path = _write(space_files.space_dir(owner) / "files" / "plan.pdf")
            with scope.bind_scope(bound, "ann"):  # Twice: a file the answer shows already stays once.
                text = await _answer(await _answer(f"Here: {path}", state := _state(path, "web")), state)
            assert text.count("/api/chat/files/") == shown, (bound, owner)


async def test_ten_files_go_at_most(sent, tmp_path):
    made = [_state(_write(tmp_path / f"p{n}.pdf"))["tool_results"]["c1"]["made_files"][0] for n in range(11)]
    text = await _answer(" ".join(n["path"] for n in made),
                         _state(tmp_path / "p0.pdf", tool_results={"c1": {"made_files": made}}))
    assert len(sent) == 10 and text.endswith("Not sent to this chat: `p10.pdf`.")


@pytest.mark.parametrize("outcome, said, words", [
    ("sent:telegram:42", "Here", "Here"), ("Error: refused", "Here", "Not sent to this chat: `plan.pdf`."),
    ("Error: refused", "تفضل", "لم يُرسل إلى هذه المحادثة: `plan.pdf`."),
    *((unsure, "Here", "I could not confirm that this arrived: `plan.pdf`. Check the chat before asking again.")
      for unsure in ("Error: [partial] x", OSError(), asyncio.CancelledError()))])
async def test_a_continued_turn_sends_nothing_again(sent, monkeypatch, tmp_path, outcome, said, words):
    monkeypatch.setitem(send_message._message_backends, "telegram", app := AsyncMock(side_effect=[outcome]))
    state = _state(_write(tmp_path / "plan.pdf"))
    first, again = [(await asyncio.gather(_answer(said, state), return_exceptions=True))[0] for _ in range(2)]
    assert again.removeprefix(f"{said}\n\n⚠️ ") == words and str(first) in (again, "") and app.await_count == 1


@pytest.mark.parametrize("said, named", [
    ("C:\\Data\\img\\ny_1.png", True), ("saved as img/ny_1.png.", True), ("**ny\\_1.png**", True),
    ("الملف ny_1.png جاهز", True), ("other/ny_1.png", False), ("funny_1.png", False), ("ny_1.png.exe", False)])
def test_how_an_answer_names_a_file(said, named):
    assert made_files._named(said, r"C:\data\img\ny_1.png", True) is named
    assert not made_files._named("ny_1.png", r"C:\data\img\ny_1.png", False), "two files of one name: neither"


IDS = "3f2b8a54-1c1e-4f6e-9a55-0d5f4c1b2a33-9b1deb4d3b7d4bad9bdd2b0d7b3dcb6d"


async def test_a_document_arrives_under_its_plain_name(sent, tmp_path):
    def docs(paths, uid, platform="telegram"):
        notes = [{**_state(p)["tool_results"]["c1"]["made_files"][0], "turn": uid} for p in paths]
        return _state(paths[0], platform, turn_uid=uid, tool_results={"c1": {"made_files": notes}})
    other = IDS.replace("3f2b", "4f2b", 1)
    first = _write(tmp_path / f"New-Year-{IDS}.pdf", b"%PDF-1.7 first")
    second = _write(tmp_path / f"Other-{other}.pdf", b"%PDF-1.7 second")
    same = _write(tmp_path / f"New-Year-{other}.pdf", b"%PDF-1.7 same")
    await _answer("Here", docs([first], "u1"))
    web = await _answer("Here", docs([first], "u2", "web"))
    assert made_files.load_shared(re.search(r"/api/chat/files/(att_\w+)", web).group(1))[0].name == "New-Year.pdf"
    await _answer("Here is New-Year.pdf", docs([first, second], "u3"))
    assert [s["filename"] for s in sent] == ["New-Year.pdf", "New-Year.pdf"]
    sent.clear()
    await _answer("Here is New-Year.pdf", docs([first, same], "u4"))
    assert sent == []
    await _answer(f"Here is {first.name}", docs([first, same], "u5"))
    assert [s["filename"] for s in sent] == ["New-Year.pdf"]


def test_the_model_hears_the_name_the_person_sees(sent, tmp_path):
    def line(path):
        return made_files.result_line(_state(_write(path)), [{"path": str(path), "how": "finished"}], "made", 0)
    assert "It arrives as New-Year.pdf: call it that" in line(tmp_path / f"New-Year-{IDS}.pdf")
    assert "no send_file" in (own := line(tmp_path / "plan.pdf")) and "arrives as" not in own


@pytest.mark.parametrize("name, expected", [
    (f"New-Year-{IDS}.pdf", "New-Year.pdf"),
    (f"راس-السنة-{IDS}.pdf", "راس-السنة.pdf"),
    ("New-Year-3f2b8a54-1c1e-4f6e-9a55-0d5f4c1b2a33.pdf", "New-Year-3f2b8a54-1c1e-4f6e-9a55-0d5f4c1b2a33.pdf"),
    (f"New-Year-{IDS[:-1]}.pdf", f"New-Year-{IDS[:-1]}.pdf"), (f"-{IDS}.pdf", f"-{IDS}.pdf"),
    (f"New-Year-{IDS.upper()}.pdf", f"New-Year-{IDS.upper()}.pdf"),
    (f"New-Year-{IDS}", "New-Year"),
])
def test_plain_name(name, expected):
    assert plain_name(Path(name)) == expected
