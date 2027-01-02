"""Two writers, one clock tick. Check what each caller actually receives."""
from __future__ import annotations

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from threading import Barrier, local
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
from urllib.parse import quote

import pytest

from kazma_core.agent.intent.handlers import document
from kazma_core.agent.tool_refusal import RefusedBeforeEffect
from kazma_core.ide.workspace_scope import workspace_path_scope
from kazma_core.support import problem_report
from kazma_core.tools import image_download, image_gen, research_pipeline as research
from kazma_core.tools.file_write import file_write
from tests.test_document_handler_execute import _decision
from tests.test_made_files_reach_the_chat import PNG, _turn, sent as sent
from tests.test_research_pipeline_recovery import OPTIONS, journal as journal, stages
from tests.test_web_chat_files import _shared_id, client as client, send_file as send_file, turn

def _race(save):
    gate = Barrier(2, timeout=20)

    def worker(i):
        gate.wait()
        return save(i)

    with ThreadPoolExecutor(2) as pool:
        paths = list(pool.map(worker, (0, 1)))
    assert paths[0] != paths[1]
    return paths

@pytest.mark.parametrize("prompts", [("منارة", "جبل"), ("بحر", "بحر"), ("blue sky",) * 2, ("🌊",) * 2])
def test_pictures(monkeypatch, tmp_path, prompts):
    monkeypatch.setattr(image_gen, "time", NS(time=lambda: 42))
    monkeypatch.setattr(image_gen, "IMAGE_DIR", tmp_path)

    def make(i):
        answer = asyncio.run(image_gen.generate_image(prompts[i], width=64 + i))
        return Path(answer.split("Saved to:")[-1].strip())

    draw = AsyncMock(side_effect=lambda prompt, width, height: PNG + bytes([width]))
    monkeypatch.setattr("kazma_core.tools.image_backends.router.get_backend", lambda _: NS(generate=draw))
    paths = _race(make)
    assert [p.read_bytes() for p in paths] == [PNG + b"@", PNG + b"A"]
    if prompts[0] == prompts[1]:
        base = "42_" + image_gen._slugify(prompts[0])
        assert {p.stem for p in paths} == {base, base + "-2"}
    assert all(s in p.name for s, p in zip(prompts, paths) if s.isalpha())

def test_names():
    assert image_gen._slugify("قَمر\u202e/\x00星. ") == "قَمر-星"
    assert image_gen._slugify("🌊") == "image"
    assert image_download._file_stem("my_banner.png", "") == "my_banner"
    assert 0 < len(image_gen._slugify("星" * 500).encode()) <= 60
    for name in ("CON", "aux", "LPT9", "COM¹", "nul"):
        assert image_download._file_stem(name, "").lower() != name.lower()

def test_titles():
    for name in ("ملخص شهري", "Monthly summary", "Plan"):
        assert document._derive_title(name + "\nSecond longer line") == name
    assert document._derive_title("---\nDraft\n# خطة المشروع\n") == "خطة المشروع"

@pytest.mark.parametrize("kind", ["download", "report", "research"])
def test_other_outputs(kind, tmp_path, monkeypatch):
    monkeypatch.setattr("kazma_core.workspace.binding.resolve_active_root", lambda: tmp_path)
    monkeypatch.setattr(research, "_get_ws_root", lambda: tmp_path)
    monkeypatch.setattr("kazma_core.paths.data_dir", lambda **_: tmp_path)
    monkeypatch.setattr(problem_report, "time", NS(strftime=lambda _: "now"))
    old = tmp_path / "downloads/images/بحر.png.partial"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"old")

    def save(i):
        data = str(i).encode()
        if kind == "download":
            return image_download._save(data, "بحر", "png")
        if kind == "report":
            return Path(problem_report._save({"n": i}, "offline").saved)
        path = research._workspace_research_dir("بحر") / "report.md"
        assert "بحر" in path.parent.name
        path.write_bytes(data)
        return path

    paths = _race(save)
    assert old.read_bytes() == b"old"
    assert [json.loads(p.read_bytes())["n"] if kind == "report" else int(p.read_bytes()) for p in paths] == [0, 1]

async def test_research_job(journal):
    async with stages.pipeline_job("بحر", research._get_ws_root(), OPTIONS) as job:
        assert "بحر" in job.directory.name

def test_document(tmp_path, monkeypatch):
    monkeypatch.setattr(document, "_can_auto_execute", lambda _: True)
    monkeypatch.setattr(document, "time", NS(time=lambda: 42))
    old = tmp_path / "document_output_42.md"
    old.write_bytes(b"old")

    async def make(i):
        async def execute(name, args):
            if name == "file_write":
                try:
                    return {"content": await file_write(**args)}
                except RefusedBeforeEffect as exc:
                    return {"content": exc.content(), "is_error": True, "refused": True}
            used.append(tmp_path / args["markdown_path"])
            return {"is_error": True}

        used = []
        async with workspace_path_scope(tmp_path):
            state = {"messages": [{"role": "user", "content": f"ملخص {i}"}]}
            await document.run_document(_decision(inline=True), state, tool_executor=NS(execute=execute))
        return used[0]

    paths = _race(lambda i: asyncio.run(make(i)))
    assert old.read_bytes() == b"old" and {p.stem[-2:] for p in paths} == {"-2", "-3"}
    assert [p.read_text("utf8") for p in paths] == [document._basic_structure(f"ملخص {i}") for i in (0, 1)]

async def test_chat(sent, client, send_file, tmp_path, monkeypatch):
    monkeypatch.setattr(image_gen, "time", NS(time=lambda: 42))
    _, results = await _turn("telegram", [("generate_image", {"prompt": "بحر"})])
    made = Path(results[0]["made_files"][0]["path"])
    assert sent[0]["filename"] == made.name == "42_بحر.png" and sent[0]["data"] == PNG
    web = NS(generate=AsyncMock(return_value=PNG + b"web"))
    monkeypatch.setattr("kazma_core.tools.image_backends.router.get_backend", lambda _: web)
    with turn("web", "mine", "telegram:42"):
        shown = await image_gen.generate_image("بحر")
        async with workspace_path_scope(tmp_path):
            again = await send_file("42_بحر-2.png")
    for answer in (shown, again):
        assert "42_بحر-2.png" in answer
        response = client.get(f"/api/chat/files/{_shared_id(answer)}?download=1")
        assert response.content == PNG + b"web" and quote("42_بحر-2.png") in response.headers["content-disposition"]

def test_chat_exports(tmp_path, monkeypatch):
    from kazma_tui import chat

    monkeypatch.setattr(chat, "datetime", NS(now=lambda: datetime(2027, 1, 2)))
    monkeypatch.setattr("kazma_core.paths.exports_dir", lambda: tmp_path)
    paths = _race(lambda i: Path(chat.ChatPanel._export_files(str(i), [], 0, 0)))
    for i, p in enumerate(paths):
        assert json.loads(p.with_suffix(".json").read_bytes())["session_id"] == str(i)
        assert p.with_suffix(".md").read_text("utf8").splitlines()[0].endswith(str(i))

def test_default_bundle(tmp_path, monkeypatch):
    from kazma_cli import migrate

    worker = local()
    def export(path, **kwargs):
        worker.path = Path(path)
        worker.path.write_bytes(worker.data)
        return worker.path
    def make(i):
        worker.data = bytes([i])
        migrate._cmd_export([])
        return worker.path
    monkeypatch.setattr(migrate, "_default_bundle_dir", lambda: tmp_path)
    monkeypatch.setattr("kazma_core.migration.export_bundle", export)
    monkeypatch.setattr("datetime.datetime", NS(now=lambda: datetime(2027, 1, 2)))
    assert [p.read_bytes() for p in _race(make)] == [b"\0", b"\1"]
