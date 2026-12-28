"""Linux process parser budgets with a fake process, engine and resource module."""
from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock
import pytest

from kazma_core.documents import parser_worker, service, worker_process
from kazma_core.documents.config import DocumentConfig
from kazma_core.documents.errors import DocumentSandboxError
from kazma_core.documents.models import (
    BlockType, DocumentBlock, DocumentIR, DocumentPage, Provenance, new_document_id, new_version_id,
)
from kazma_core.documents.ocr import neural, pipeline
from kazma_core.documents.ocr.base import OcrPageResult, OcrReadiness
from kazma_core.documents.ocr.neural_models import ModelStatus
from kazma_core.documents.sandbox import SandboxResult

PDF, PNG, DOCX = b"%PDF-1.7", b"\x89PNG\r\n\x1a\n", b"PK\x03\x04"
MIB = 1024**2

@pytest.fixture
def machine(tmp_path, monkeypatch):
    state = NS(runs=[], reads=[], limit=1024, problem=None, now=0)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setitem(sys.modules, "resource", NS(
        RLIMIT_AS=9, RLIM_INFINITY=-1, getrlimit=lambda kind: (state.limit * MIB, 0)))
    monkeypatch.setattr(service, "worker_isolation_mode", lambda: "process")
    monkeypatch.setattr(service, "process_profile_refusal", lambda: None)
    monkeypatch.setattr(neural, "_runtime_problem", lambda: None)
    monkeypatch.setattr(neural, "verify_model_directory", lambda path: ModelStatus(
        not state.problem, str(path), "fake", state.problem))
    def recognize(self, image, *, page_number, language, dpi, **kwargs):
        state.reads.append(page_number)
        block = DocumentBlock(f"read-{page_number}", BlockType.TEXT, "Scanned text")
        return OcrPageResult(page_number, (block,), language, neural.ENGINE, "fake", dpi, 1.0)
    monkeypatch.setattr(neural.NeuralOcrProvider, "recognize", recognize)
    render = Mock(return_value=tmp_path / "render.png")
    monkeypatch.setattr(pipeline, "render_image_page", render)
    monkeypatch.setattr(pipeline, "get_image_parser_health", lambda: NS(readiness=OcrReadiness.READY))
    monkeypatch.setattr(pipeline, "get_pdf_rasterizer", lambda: (NS(render_page=render), None))
    return state

def result(code, timeout=False, overflow=False):
    return SandboxResult((), code, b"", b"x" * 600 + b"last line", 0, timeout, overflow, True, None)

@pytest.mark.parametrize("data,pages,expected", [
    (PDF, "s", [1]), (PDF, "ts", [2]), (PNG, "s", [1]), (PDF, "t", []), (DOCX, "s", []),
    (PDF, "disabled", []), (PDF, "upload:cb", []), (PDF, "upload:s", []), (PDF, "upload:ts", []), (PNG, "upload:s", []),
    (PDF, "upload:u", []), (PDF, "off", []), (PNG, "tesseract", [1]), (PNG, "container", [1]),
])
def test_parse(machine, tmp_path, monkeypatch, data, pages, expected):
    source = tmp_path / "input.blob"
    source.write_bytes(data)
    upload, pages = pages.startswith("upload:"), pages.removeprefix("upload:")
    container, tesseract = pages == "container", pages == "tesseract"
    if tesseract:
        capability = neural.NeuralOcrProvider(tmp_path).probe()
        monkeypatch.setattr(pipeline.TesseractProvider, "probe", lambda self: replace(capability, provider="tesseract"))
        monkeypatch.setattr(pipeline.TesseractProvider, "recognize", neural.NeuralOcrProvider.recognize)
    pages = "s" if container or tesseract else pages
    mime = {PDF: "application/pdf", PNG: "image/png",
            DOCX: "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}[data]
    native = DocumentBlock("a", BlockType.TEXT, "Annual report 2026")
    ir = DocumentIR(new_document_id(), new_version_id(), provenance=Provenance("fixture", "fixture"),
                    pages=tuple(DocumentPage(page_number=n, blocks=(native,) if p=="c" else (replace(native, text=native.text*15),) if p=="t" else (), metadata={} if p=="u" else {"image_count": int(p!="b")})
                                for n, p in enumerate(pages, 1)), metadata={"source_mime": mime, "source_sha256": service.sha256_path(source)})
    monkeypatch.setattr(parser_worker, "sniff_document", lambda *a: NS(mime_type=mime, extension=".bin"))
    plugin = NS(factory=lambda: NS(parse=lambda *a: ir), parser_id="test", parser_version="1")
    monkeypatch.setattr(parser_worker, "ParserRegistry", lambda: NS(resolve=lambda **kw: (plugin, None)))
    monkeypatch.setattr(worker_process, "mark", lambda: None)
    def run(req):
        machine.runs.append(req.memory_limit_bytes // MIB)
        assert len(machine.runs) <= 2
        request, output = map(Path, req.command[-2:])
        try:
            if container:
                return result(parser_worker.execute(request, output))
            monkeypatch.setattr(sys, "argv", ["parser_worker", str(request), str(output)])
            return result(parser_worker.main())
        except SystemExit as stop:
            assert stop.code == 86 and not output.exists() and not machine.reads
            return result(stop.code)
    if container:
        def broker(**kw):
            root = kw["run_dir"]
            request = root / "request.json"
            kw["request"]["source_path"] = str(source)  # emulate the container mount
            request.write_text(json.dumps(kw["request"]))
            return run(NS(command=(request, root / "result.json"), memory_limit_bytes=1024 * MIB))
        monkeypatch.setattr(service, "worker_isolation_mode", lambda: service.CONTAINER)
        monkeypatch.setattr(service, "run_container_worker", broker)
    monkeypatch.setattr(service, "run_isolated_subprocess", run)
    config = DocumentConfig(storage_root=tmp_path, ocr_enabled=not upload and pages != "off", ocr_tables=False,
                            ocr_engine="tesseract" if tesseract else "auto", security_local_salvage=False)
    svc = service.DocumentService(config=config)
    if upload:
        from kazma_core.documents.read_gaps import read_gaps, unreadable_scan
        monkeypatch.setitem(sys.modules, "kazma_ui.i18n", None)
        for force in (True, False):
            parsed = svc.parse_ingested_blob(source, force_ocr=force)
            gaps = read_gaps(parsed)
            assert not gaps["complete"] and gaps["unread_pages"] == ([1, 2] if pages=="cb" else [len(pages)])
            assert "OCR is turned off" in str(gaps["warnings"])
            assert unreadable_scan(parsed) == (svc.ocr_off_note() if pages in ("u","s") else None)
        return
    response, _ = svc._run_parser_worker(
        source, operation="parse", force_ocr=pages in ("off", "disabled"), allow_ocr=pages != "disabled")
    assert response["ok"], response
    assert machine.runs == ([1024, 2048] if expected and not (container or tesseract) else [1024])
    assert machine.reads == expected
    if expected:
        assert response["ir"]["metadata"]["ocr"]["completed_pages"] == expected
        assert response["ir"]["pages"][expected[0] - 1]["blocks"][0]["text"] == "Scanned text"

@pytest.mark.parametrize("case", [
    "pdf-name", "image-name", "off", "disabled", "tesseract", "missing", "damaged", "other",
    "crash", "timeout", "overflow", "large", "equal", "win32", "darwin", "again", "full", "inspect", "expired",
])
def test_exit(caplog, machine, tmp_path, monkeypatch, case):
    source = tmp_path / ("fake.png" if case == "image-name" else "fake.pdf")
    source.write_bytes(DOCX if case.endswith("-name") else PDF)
    machine.problem = case if case in ("missing", "damaged") else None
    monkeypatch.setattr(sys, "platform", case if case in ("win32", "darwin") else "linux")
    config = DocumentConfig(storage_root=tmp_path, ocr_enabled=case != "off",
                            worker_memory_mb={"large": 3072, "equal": 2048}.get(case, 1024),
                            ocr_engine="tesseract" if case == "tesseract" else "auto")
    probe = Mock(wraps=service.select_ocr_provider)
    monkeypatch.setattr(service, "select_ocr_provider", probe)
    monkeypatch.setattr(service, "time", NS(monotonic=lambda: machine.now))
    def run(req):
        machine.runs.append(req.memory_limit_bytes // MIB)
        assert len(machine.runs) <= 2
        if len(machine.runs) == 1:
            machine.now += config.worker_timeout_seconds if case == "expired" else 2
            if case == "again":
                (req.work_dir / "result.json").write_text("{}")
                (req.work_dir / "scratch").mkdir()
        else:
            assert [p.name for p in req.work_dir.iterdir()] == ["request.json"]
            expected = config.worker_timeout_seconds - (0 if case == "full" else 2)
            assert req.timeout_seconds == expected
            assert json.loads((req.work_dir / "request.json").read_text())["config"]["worker_timeout_seconds"] == expected
            (req.work_dir / "result.json").write_text("{}")
        return result({"other": 1, "crash": -9}.get(case, 86), case == "timeout", case == "overflow")
    monkeypatch.setattr(service, "run_isolated_subprocess", run)
    with pytest.raises(DocumentSandboxError) as error:
        service.DocumentService(config=config)._run_parser_worker(
            source, operation="inspect" if case == "inspect" else "parse",
            timeout_seconds=config.worker_timeout_seconds if case in ("expired", "again") else None,
            force_ocr=True, allow_ocr=case != "disabled")
    assert error.value.code == {"expired": "parser_timeout", "timeout": "parser_timeout",
                                "overflow": "parser_output_limit"}.get(case, "parser_result_missing")
    assert machine.runs == [config.worker_memory_mb] + ([2048] if case in ("again", "full") else [])
    assert case in ("other", "crash") or ("returncode=86" in caplog.text and "last line" in caplog.text)
    assert probe.call_count <= 1
    assert not list((tmp_path / "parser-runs").iterdir())

@pytest.mark.parametrize("platform,first,limit", [
    ("win32", True, 1024), ("darwin", True, 1024), ("linux", False, 1024),
    ("linux", True, 2048), ("linux", True, 3072), ("linux", True, -1),
])
def test_worker_keeps_reading(machine, monkeypatch, platform, first, limit):
    monkeypatch.setattr(sys, "platform", platform)
    machine.limit = limit
    pipeline._check_neural_memory(first)

@pytest.mark.parametrize("kinds", ["t", "tblscd" + "p"*6, "ss", "sss", "p"*12, "i", "on"])
@pytest.mark.parametrize("lang", ["en", "ar"])
def test_chat(tmp_path, monkeypatch, kinds, lang):
    import asyncio
    from kazma_ui import i18n
    from kazma_gateway.gateway import Attachment
    from kazma_gateway.agent_handler import attachments
    from kazma_skills.native.document_processor import tools
    from tests import test_document_read_gaps as jobs
    from contextlib import closing
    monkeypatch.setattr(i18n, "current_language", lambda: lang)
    enabled, kinds = kinds == "on", "p"*12 if kinds == "on" else kinds
    source, mime, data = (tmp_path/"a.png", "image/png", PNG) if kinds=="i" else (tmp_path/"a.pdf", "application/pdf", PDF)
    source.write_bytes(data)
    texts = dict(t="Full text "*20, l="Annual report 2026", p="Scanned with CamScanner", c="(cid:12)(cid:7)")
    pages = tuple(DocumentPage(n, (DocumentBlock(str(n), BlockType.TEXT, texts[k]),) if k in texts else (),
                  metadata={"image_count": int(k in "lspi")}) for n,k in enumerate(kinds, 1))
    doc = DocumentIR(new_document_id(), new_version_id(), pages, Provenance("test","test"), metadata={"source_mime":mime})
    svc = service.DocumentService(config=DocumentConfig(storage_root=tmp_path, ocr_enabled=enabled))
    for module in (attachments, tools):
        monkeypatch.setattr(module, "DocumentService", lambda: svc)
    monkeypatch.setattr(attachments, "_persist_attachment", lambda a: str(source))
    monkeypatch.setattr(tools, "_resolve_input", lambda *a: (source, None))
    monkeypatch.setattr(svc, "_parse_isolated", lambda *a, **kw: doc)
    monkeypatch.setattr(svc, "ocr_in_batches", Mock(return_value=NS(document=doc, remaining=tuple(range(2,13)), read=(1,))))
    att = Attachment(kind="file", mime=mime, filename=source.name, data=data)
    content, read = str(attachments.build_user_content("read", [att])), asyncio.run(tools.read_document(str(source)))
    if enabled:
        assert attachments._scanned_note(12, tuple(range(1,13))) in content and "CamScanner" not in content
        assert read.endswith(service.ocr_continuation_note(read=(1,), remaining=tuple(range(2,13)), total_pages=12))
        return
    gaps = jobs.read_gaps(svc.parse_ingested_blob(source))
    assert gaps["unread_pages"] == [n for n,k in enumerate(kinds,1) if k!="t"]
    reason = svc.ocr_off_note()
    assert ("OCR is turned off in Settings" if lang=="en" else "المستندات") in reason
    if kinds == "t":
        assert gaps["complete"] and reason not in content + read
        return
    note = gaps["warnings"][0]
    assert note in content and read.endswith(note) and note.endswith(reason)
    assert ("little or no text" if lang=="en" else "نص") in note
    if lang == "ar":
        assert {1:"هذه الصفحة", 2:"الصفحتين", 3:"3 صفحات", 12:"12 صفحة"}[len(kinds)] in note
    if kinds.startswith("t"):
        assert ("11 of 12 pages" if lang=="en" else "11 صفحة") in note and "2-12" in note
    for answer in (content, read, asyncio.run(tools.ocr_document(str(source)))):
        assert reason in answer and "ocr_document" not in answer and "time limit" not in answer
    svc.ocr_in_batches.assert_not_called()
    if kinds == "ss":
        with closing(jobs.seeded_service(tmp_path/"store")) as job_service:
            monkeypatch.setattr(job_service.service, "_parse_isolated", lambda *a, **kw: doc)
            _, job = jobs._queued(job_service, data, source.name, mime)
            jobs._drain(job_service)
            assert job_service.jobs.get(tenant_id=jobs.TENANT, job_id=job.id).error_message == reason
