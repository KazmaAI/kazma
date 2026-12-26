"""Plain-text failures must reach the registry as errors."""
from __future__ import annotations

import ast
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
        service = Mock()
        result = Mock()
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

@pytest.mark.asyncio
@pytest.mark.parametrize("failed_step", ["fetch", "rebase"])
async def test_push_stops_on_failed_recovery(monkeypatch, failed_step):
    from kazma_core.safety import git_tree_writes
    from kazma_core.security import git_auth

    monkeypatch.setattr(git_auth, "git_command_env", lambda env, cwd: {})
    monkeypatch.setattr(git_auth, "clone_auth_env", lambda token: {})
    monkeypatch.setattr(git_tree_writes, "switch_refusal", lambda *args, **kwargs: None)
    monkeypatch.setattr(git, "_fetched_commit", AsyncMock(return_value="a" * 40))
    steps = [Mock(returncode=1)]
    if failed_step == "rebase":
        steps.insert(0, Mock(returncode=0))
    runner = AsyncMock(side_effect=steps)
    monkeypatch.setattr(git, "run_off_loop", runner)
    reason = await git._rebase_onto_remote("fixture", "", "origin", "main")
    assert reason and failed_step in reason
    assert runner.await_count == len(steps)
