"""Plain-text failures must reach the registry as errors."""
from __future__ import annotations

import ast
import asyncio
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_core.agent.tool_registry import LocalToolRegistry
from kazma_skills.native.database_client import tools as db
from kazma_skills.native.document_platform import tools as platform_tools
from kazma_skills.native.document_processor import tools as processor
from kazma_skills.native.git_github_manager import tools as git


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["status", "exit", "card", "http", "platform", "processor", "schema", "query", "text"])
async def test_registry_records_tool_answer(monkeypatch, case):
    failure = OSError("fixture detail")
    if case in ("status", "exit", "card"):
        read = AsyncMock(side_effect=failure) if case == "status" else AsyncMock(return_value=(1, "", "", ""))
        if case == "card":
            read = AsyncMock(return_value=(0, "", "", "requires approval"))
        monkeypatch.setattr(git, "_git_read", read)
        tool, args = git.git_status, {}
    elif case == "http":
        monkeypatch.setattr(git, "_token_and_owner", lambda: ("", True))
        pages = ([(403, "{}")], False, "GitHub answered HTTP 403.")
        monkeypatch.setattr(git, "_collect_pages", AsyncMock(return_value=pages))
        tool, args = git.github_read, {"path": "/users/demo"}
    elif case == "platform":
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
        if case in ("status", "platform", "processor"):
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
    for module in (git, platform_tools, processor, db):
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


def test_git_results(tmp_path, monkeypatch):
    root = tmp_path / "work"
    root.mkdir()
    monkeypatch.setattr(git, "_get_workspace", lambda: root)
    monkeypatch.setattr(git, "_git_token", AsyncMock(return_value=""))
    monkeypatch.setattr("kazma_core.git_identity.get_commit_env", lambda: {})

    def run(*args):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, timeout=10)

    run("init", "-b", "main")
    run("config", "user.name", "Test")
    run("config", "user.email", "test@example.invalid")
    file = root / "note"
    file.write_text("base")
    run("add", "note")
    run("commit", "-m", "base")
    check(git.git_commit, "nothing to commit", message="empty")
    check(git.git_commit, "pathspec", message="missing", files=["missing"])
    check(git.git_checkout, "absent", branch="absent")
    run("checkout", "-b", "other")
    file.write_text("other")
    run("commit", "-am", "other")
    run("clone", "--bare", ".", str(tmp_path / "remote"))
    run("--git-dir", str(tmp_path / "remote"), "update-ref", "refs/heads/main", "other")
    run("remote", "add", "origin", str(tmp_path / "remote"))
    check(git.git_pull, "no tracking")
    run("checkout", "main")
    file.write_text("local")
    check(git.git_checkout, "overwritten", branch="other")
    run("commit", "-am", "local")
    check(git.git_push, "rejected", branch="main")
    run("branch", "--set-upstream-to=origin/main", "main")
    assert "merge --abort" in check(git.git_pull, "CONFLICT")
    run("merge", "--abort")
    assert "merge --abort" in check(git.git_merge, "CONFLICT", source_branch="other")
    monkeypatch.setattr(git, "run_off_loop", AsyncMock(side_effect=TimeoutError()))
    check(git.git_merge, "Error:", True, source_branch="other")


@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.parametrize("code", [422, 404, 409, 408, 429, 502, 0])
@pytest.mark.parametrize("tool,args", [
    (git.github_create_pr, dict(title="pr", body="body", head="topic")),
    (git.github_merge_pr, dict(number=1)), (git.github_create_issue, dict(title="issue", body="body")),
    (git.github_comment_issue, dict(number=1, body="body")),
])
def test_github_result(monkeypatch, direct, code, tool, args):
    from kazma_gateway.routers.github_client import GitHubError

    client = AsyncMock()
    client.__aenter__.return_value = client
    client.request.side_effect = GitHubError(code, "fixture") if code else TimeoutError("fixture")
    client.post.return_value = client.put.return_value = Mock(status_code=code, text="fixture")
    if not code:
        client.post.side_effect = client.put.side_effect = TimeoutError("fixture")
    monkeypatch.setattr(git, "_resolve_owner_repo", AsyncMock(return_value=("demo", "repo")))
    monkeypatch.setattr(git, "_get_shared_client", lambda: None if direct else client)
    monkeypatch.setattr(git, "_in_the_owners_space", lambda: True)
    monkeypatch.setattr(git, "_env_token", lambda: "fake")
    monkeypatch.setattr(git.httpx, "AsyncClient", lambda **kw: client)
    check(tool, "fixture", code in (0, 502), **args)


@pytest.mark.parametrize("status", ["not found", "unknown"])
def test_receipt(monkeypatch, status):
    from kazma_core.safety import github_follow

    monkeypatch.setattr(github_follow, "linked_token", lambda: "fake")
    monkeypatch.setattr(github_follow, "permission_sentence", AsyncMock(return_value=""))
    monkeypatch.setattr(git, "_act_one", AsyncMock(side_effect=[("already", None), (status, None), ("followed", None)]))
    text = check(git.github_follow, "bob: " + status, status == "unknown", users=["ada", "bob", "cy"])
    assert "ada: already" in text and "cy: followed" in text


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
