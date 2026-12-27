"""A failed document or database call reaches the registry as an error."""
from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_core.agent.tool_refusal import KnownEffectError, RefusedBeforeEffect
from kazma_core.agent.tool_registry import LocalToolRegistry, _graph_hitl_gate_ctx, call_authority
from kazma_skills.native.database_client import tools as db
from kazma_skills.native.document_platform import tools as platform_tools
from kazma_skills.native.document_processor import tools as processor


@pytest.mark.parametrize("case", ["platform", "processor", "schema", "query", "text"])
def test_registry_records_tool_answer(monkeypatch, caplog, case):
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
        failure = OSError("cannot open /srv/private/data/exports/archive/internal/records.db via "
                          "postgresql://reader:fixturePass@host or postgresql://fixtureUser@host token: fixtureToken "
                          "api_key=fixtureKey password=fixtureSecret")
        monkeypatch.setattr(db, "_checked_sqlite_file", lambda uri: (uri, None))
        monkeypatch.setattr(db, "_connect_sqlite", Mock(side_effect=failure))
        tool, args = db.inspect_db_schema, {"db_uri": "demo.db"}
        if case == "query":
            tool, args = db.execute_db_query, {**args, "query": "SELECT 1"}

    answer = run(tool, **args)
    if case == "text":
        assert answer["content"] == "Error handling guide"
        assert answer["is_error"] is False
    else:
        assert answer["is_error"] is True, answer
        assert answer["content"].startswith("Error:")
        if case in {"schema", "query"}:
            for text in (answer["content"], caplog.text):
                assert "cannot open records.db via" in text
                for hidden in ("reader:", "fixtureUser", "fixturePass", "fixtureKey", "fixtureSecret", "fixtureToken", "/srv/"):
                    assert hidden not in text
            return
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


def run(tool, **args):
    registry = LocalToolRegistry(include_builtins=False)
    registry.register(description="Fixture", category="test")(tool)
    with call_authority(_graph_hitl_gate_ctx, tool.__name__, args, "fixture"):
        return asyncio.run(registry.execute(tool.__name__, args))


def check(tool, words, uncertain=False, **args):
    reply = run(tool, **args)
    assert reply["is_error"] and reply["content"].startswith("Error:") and words in reply["content"], reply
    assert bool(reply.get("effect_uncertain")) == uncertain, reply
    return reply["content"]


@pytest.mark.parametrize("tool,args", [
    (processor.pdf_merge, {"file_paths": ["absent.pdf"]}), (processor.pdf_split, {"file_path": "absent.pdf"}),
    (processor.convert_document, {"file_path": "absent.txt", "target_format": "html"}),
    (platform_tools.document_import, {"path": "absent.txt"}),
])
def test_a_missing_file_is_refused_before_anything_runs(tool, args):
    with pytest.raises(RefusedBeforeEffect, match="^Error: ") as refused:
        asyncio.run(tool(**args))
    assert not isinstance(refused.value, KnownEffectError)


_DOC = {"document_id": "bad"}
_ARGS = {
    "import": {"path": "note.txt"},
    "status": {"job_id": "bad"}, "read": _DOC,
    "index": {**_DOC, "library_id": "lib"},
    "cancel": {"job_id": "bad"},
    "convert": {**_DOC, "target_format": "pdf"},
    "redact": {**_DOC, "terms": ["x"]},
}


@pytest.mark.parametrize("name,case,words", [
    *((name, "scope", "scope denied") for name in _ARGS if name not in {"read", "status"}),
    *((name, "id", "UUID") for name in _ARGS if name != "import"),
    *((name, "access", "no such document, or") for name in _ARGS if name != "import"),
    ("cancel", "job_id", "job_id is required"),
    ("redact", "document_id", "document_id is required"), ("redact", "terms", "at least one"),
    ("cancel", "finished", "ready"), ("cancel", "unknown", "OSError"), ("cancel", "missing", "job not found"),
    *((name, "reason", "fixture.db") for name in _ARGS if name != "cancel"),
    *((name, "document_access_denied", "unavailable") for name in ("index", "convert", "redact")),
    *(("import", state, "did not finish") for state in ("dead_letter", "rejected", "cancelled")),
    ("redact", "document_operation_failed", "operation failed"),
    ("redact", "not_ready", "not ready"), ("redact", "library_not_found", "library not found"),
    ("redact", "document_access_denied", "access denied"),
    ("redact", "invalid_request", "empty"), ("redact", "long", "too long"),
    ("redact", "unsupported_document_format", "PDF required"),
    ("redact", "redaction_term_not_located", "term missing"),
    ("index", "library_id", "library_id is required"),
    ("convert", "document_id", "are required"), ("convert", "target_format", "are required"),
    ("import", "path", "cannot open fixture.db today"),
    ("import", "secret", "Reason:"), ("import", "code", "parse_failed"),
    ("database", "outside", "Safety:"), ("database", "denied", "access denied"), ("database", "missing", "not found"),
])
def test_registry_outcomes(monkeypatch, tmp_path, name, case, words):
    from kazma_core.documents.ingestion import DocumentIngestionError
    from kazma_core.documents.jobs import InvalidJobTransitionError, JobNotFoundError
    from kazma_core.documents.models import InvalidIdError
    from kazma_core.documents.repository import DocumentAccessError

    # The registry returns the same flags for both classes. Observe what it renders.
    rendered, content = [], RefusedBeforeEffect.content

    def observe(exc):
        rendered.append(type(exc))
        return content(exc)

    monkeypatch.setattr(RefusedBeforeEffect, "content", observe)
    private = "/private/fixture.db"
    if name == "database":
        from kazma_core.agent.tool_loop_breaker import ToolOutcome, classify_tool_result
        requested = "../asked.db password=fixturePass"
        denial = "Safety: outside workspace " + requested if case == "outside" else None
        monkeypatch.setattr(db, "_workspace_scope_error", lambda *a: denial)
        monkeypatch.setattr(db, "_is_path_allowed", lambda path: case == "missing")
        reply = run(db.inspect_db_schema, db_uri=requested)
        text = reply["content"]
        assert reply["is_error"] and not reply.get("effect_uncertain") and words in text
        assert "../asked.db" in text and private not in text and "fixturePass" not in text
        if denial:
            assert text.startswith("Safety: outside workspace") and classify_tool_result(reply) == ToolOutcome.POLICY
        else:
            assert text.startswith("Error:")
        return
    source = tmp_path / "note.txt"
    source.touch()
    monkeypatch.setattr("kazma_core.safety.file_preflight.workspace_file", lambda path: (source, None))
    svc = Mock()
    monkeypatch.setattr(platform_tools, "_ensure_service", AsyncMock(return_value=svc))
    scope = "Error: scope denied" if case == "scope" else ("t", "w", "a")
    monkeypatch.setattr(platform_tools, "_scope", AsyncMock(return_value=scope))
    args, expected = _ARGS[name].copy(), RefusedBeforeEffect
    secret = "fixtureSensitiveValue"
    tool = getattr(platform_tools, "document_" + name)
    reason = f"{private} password={secret}"
    states = {"dead_letter", "rejected", "cancelled"}
    if case == "reason" and name == "status":
        svc.job_status.return_value = dict(job_id="j", document_id="d", stage="x", state="rejected",
                                           attempt=1, max_attempts=1, error_message=reason, error_code=reason)
        reply = run(tool, **args)
        assert not reply["is_error"] and reply["content"].count(words) == 2
        assert private not in reply["content"] and secret not in reply["content"]
        return
    if name == "import" and case not in {"scope", "reason"}:
        message = {"path": f"cannot open {private} today", "secret": "api_key=" + secret, "code": ""}
        svc.job_status.return_value = dict(state=case if case in states else "rejected", error_code="parse_failed",
                                            error_message=message.get(case, "fixture reason"))
        expected = KnownEffectError
    elif case in args:
        args[case] = [] if case == "terms" else " "
    elif case != "scope":
        if case in {"invalid_request", "long"}:
            args["terms"] = ["" if case == "invalid_request" else "x" * 257]
        code = "invalid_request" if case == "long" else case
        failure = {
            "missing": JobNotFoundError(private),
            "finished": InvalidJobTransitionError("terminal job ready is immutable"),
            "access": DocumentAccessError(private),
            "id": InvalidIdError("JobId" if "job_id" in args else "DocumentId", private),
            "unknown": OSError(private),
        }.get(case, DocumentIngestionError(code, reason if case == "reason" else f"{words} {reason}"))
        methods = {"import": "ingest_stream", "cancel": "cancel_job", "index": "index_document",
                   "read": "get_content", "status": "job_status"}
        stub = Mock if name in methods else AsyncMock
        setattr(svc, methods.get(name, name + "_document"), stub(side_effect=failure))
        if name == "redact" and case in {"invalid_request", "long", "unsupported_document_format",
                                         "redaction_term_not_located", "reason"}:
            expected = KnownEffectError
    if case == "document_access_denied" and name != "redact":
        with pytest.raises(RefusedBeforeEffect, match=words):
            asyncio.run(tool(**args))
    unknown = case in {"unknown", "document_operation_failed"}
    answer = check(tool, words, uncertain=unknown, **args)
    if case in states:
        assert case in answer and "fixture reason" in answer
    assert private not in answer and secret not in answer
    assert rendered == ([] if unknown or (case == "reason" and name != "redact") else [expected])


def test_wrong_column(monkeypatch):
    check(db.execute_db_query, "no such column: nme", db_uri=":memory:", query="SELECT nme")
    monkeypatch.setattr(db, "_connect_sqlite", Mock(side_effect=OSError()))
    check(db.execute_db_query, "OSError", db_uri=":memory:", query="SELECT 1")


@pytest.mark.parametrize("message,expected", [
    *((x, x) for x in ("SELECT 1 / / 2", "text / integer", "input / output", "نعم / لا")),
    (r"Open \\server\share\doc.pdf", "Open doc.pdf"), ("Open /private/docs/", "Open <path>"),
    ("Unsupported input/output format", "Unsupported input/output format"),
    (r"Could not read 'C:\Private Files\docs\a.pdf' today", "Could not read 'a.pdf' today"),
    ("Could not read /srv/private/docs/a.pdf today", "Could not read a.pdf today"),
])
def test_reason_keeps_context(message, expected):
    assert platform_tools._reason(message) == expected


@pytest.mark.parametrize("name", ["convert", "redact"])
def test_full_space(monkeypatch, name):
    from kazma_core.documents.models import DocumentResult
    from tests._document_space_cases import _seed_artifact, world
    from tests._space_matrix import Matrix

    with Matrix() as matrix, world(matrix) as w, matrix.as_a():
        artifact = _seed_artifact(w, w.a, matrix.account_a, b"result")
        result = DocumentResult(True, "ok", "ready", artifact_id=artifact, document_id=w.a.document_id)
        monkeypatch.setattr(w.service.service, name, AsyncMock(return_value=result))
        full = Mock(return_value="full")
        monkeypatch.setattr("kazma_core.spaces.space_limits.disk_refusal", full)
        reply = run(getattr(platform_tools, "document_" + name), **{**_ARGS[name], "document_id": w.a.document_id})
        full.assert_called()
        assert not reply["is_error"] and artifact in reply["content"] and "No file copy" in reply["content"]
