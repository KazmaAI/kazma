"""A failed document or database call reaches the registry as an error."""
from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_core.agent.tool_registry import LocalToolRegistry
from kazma_skills.native.database_client import tools as db
from kazma_skills.native.document_platform import tools as platform_tools
from kazma_skills.native.document_processor import tools as processor


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["platform", "processor", "schema", "query", "text"])
async def test_registry_records_tool_answer(monkeypatch, case):
    failure = OSError("fixture detail")
    if case == "platform":
        monkeypatch.setattr(platform_tools, "_ensure_service", AsyncMock(side_effect=failure))
        tool, args = platform_tools.document_status, {}
    elif case in ("processor", "text"):
        monkeypatch.setattr(processor, "_resolve_input", lambda path: (Path(path), None))
        service, result = Mock(), Mock()
        result.as_tool_output.return_value = "Error handling guide"
        service.read_with_ocr_budget = AsyncMock(return_value=(result, ""))
        monkeypatch.setattr(processor, "tool_ocr_budget", AsyncMock(return_value=1))
        if case == "processor":
            service.read_with_ocr_budget.side_effect = failure
        monkeypatch.setattr(processor, "DocumentService", lambda: service)
        tool, args = processor.read_document, {"path": "guide.txt"}
    else:
        monkeypatch.setattr(db, "_checked_sqlite_file", lambda uri: (uri, None))
        monkeypatch.setattr(db, "_connect_sqlite", Mock(side_effect=failure))
        tool, args = db.inspect_db_schema, {"db_uri": "demo.db"}
        if case == "query":
            tool, args = db.execute_db_query, {**args, "query": "SELECT 1"}

    registry = LocalToolRegistry(include_builtins=False)
    registry.register(description="Read fixture", category="test")(tool)
    answer = await registry.execute(tool.__name__, args)
    if case == "text":
        assert answer["content"] == "Error handling guide"
        assert answer["is_error"] is False
    else:
        assert answer["is_error"] is True, answer
        assert answer["content"].startswith("Error:")
        if case in ("platform", "processor"):
            assert answer["content"].endswith("OSError")
            assert "fixture detail" not in answer["content"]


def _bad_returns(source):
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Return) and node.value:
            value = node.value
            if isinstance(value, ast.JoinedStr):
                value = value.values[0]
            if isinstance(value, ast.Constant) and str(value.value).startswith(("Error ", "SQL Error:", "Failed to ")):
                yield node.lineno


def test_failure_prefixes():
    assert list(_bad_returns('def bad(): return f"Error reading: {exc}"')) == [1]
    for module in (platform_tools, processor, db):
        bad = list(_bad_returns(Path(module.__file__).read_text(encoding="utf-8")))
        assert not bad, (module.__name__, bad)


def check(tool, words, uncertain=False, **args):
    from kazma_core.agent.tool_registry import _graph_hitl_gate_ctx, call_authority

    registry = LocalToolRegistry(include_builtins=False)
    registry.register(description="Fixture", category="test")(tool)
    with call_authority(_graph_hitl_gate_ctx, tool.__name__, args, "fixture"):
        reply = asyncio.run(registry.execute(tool.__name__, args))
    assert reply["is_error"] and reply["content"].startswith("Error:") and words in reply["content"], reply
    assert bool(reply.get("effect_uncertain")) == uncertain, reply
    return reply["content"]


def test_document_results(monkeypatch, tmp_path):
    from kazma_core.documents.ingestion import JobNotFoundError

    svc = Mock()
    svc.cancel_job.side_effect = JobNotFoundError("missing")
    monkeypatch.setattr(platform_tools, "_ensure_service", AsyncMock(return_value=svc))
    monkeypatch.setattr(platform_tools, "_scope", AsyncMock(return_value=("t", "w", "a")))
    check(platform_tools.document_cancel, "job not found", job_id="missing")
    from kazma_core.documents.ingestion import DocumentIngestionError
    denied = DocumentIngestionError("document_access_denied", "Document is unavailable")
    svc.redact_document = svc.convert_document = AsyncMock(side_effect=denied)
    svc.index_document.side_effect = denied
    check(platform_tools.document_redact, "unavailable", document_id="missing", terms=["x"])
    from kazma_core.agent.tool_refusal import RefusedBeforeEffect
    for tool in (platform_tools.document_index, platform_tools.document_convert):
        with pytest.raises(RefusedBeforeEffect, match="unavailable"):
            asyncio.run(tool("missing", "target"))
    source = tmp_path / "note.txt"
    source.write_text("text")
    monkeypatch.setattr("kazma_core.safety.file_preflight.workspace_file", lambda path: (source, None))
    for state in ("dead_letter", "rejected", "cancelled"):
        svc.job_status.return_value = dict(state=state, error_message="fixture reason")
        text = check(platform_tools.document_import, "did not finish", path="note.txt")
        assert state in text and "fixture reason" in text


@pytest.mark.parametrize("tool,args", [
    (processor.pdf_merge, {"file_paths": ["absent.pdf"]}), (processor.pdf_split, {"file_path": "absent.pdf"}),
    (processor.convert_document, {"file_path": "absent.txt", "target_format": "html"}),
    (platform_tools.document_import, {"path": "absent.txt"}),
])
def test_a_missing_file_is_refused_before_anything_runs(monkeypatch, tmp_path, tool, args):
    from kazma_core.agent.tool_refusal import KnownEffectError, RefusedBeforeEffect

    monkeypatch.setattr("kazma_core.workspace.binding.get_active_workspace", lambda: tmp_path, raising=False)
    with pytest.raises(RefusedBeforeEffect, match="^Error: ") as refused:
        asyncio.run(tool(**args))
    assert not isinstance(refused.value, KnownEffectError)
