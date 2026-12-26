"""Exercise native failure answers through the registry's string classifier."""
from __future__ import annotations

import asyncio
import inspect
import logging
import secrets
import sqlite3
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_core.agent.tool_refusal import KnownEffectError, RefusedBeforeEffect
from kazma_core.security.process_budget import OutputLimitExceeded
from kazma_core.agent.tool_registry import LocalToolRegistry
from kazma_core.safety import install_guard_boot
from kazma_core.security import low_integrity
from kazma_skills.native.advanced_web_crawler import tools as web
from kazma_skills.native.arabic_bilingual_nlp import tools as dates
from kazma_skills.native.code_analyzer_linter import tools as code
from kazma_skills.native.secret_vault import tools as vault


@pytest.fixture
def command_result(tmp_path, tool, exit_code):
    sample = tmp_path / "test_sample.py"
    sample.touch()
    ruff = shutil.which("ruff", path=str(Path(sys.executable).parent)) or shutil.which("ruff")
    if tool is code.format_code and exit_code == 2 and ruff:
        sample.write_text("def broken(:", encoding="utf-8")
        cmd = [ruff, "format", "--no-cache", str(sample)]
    elif tool is code.run_unit_tests and exit_code == 2:
        sample.write_text("import missing_k107d_module", encoding="utf-8")
        cmd = [sys.executable, "-m", "pytest", "--timeout", "60", str(sample)]
    else:
        return subprocess.CompletedProcess([], exit_code, "report", "")
    result = subprocess.run(cmd, cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert result.returncode == 2, result
    assert ("parse" if tool is code.format_code else "missing_k107d_module") in (
        result.stdout + result.stderr
    ).lower()
    return result


@pytest.mark.parametrize(("tool", "args", "exit_code", "message"), [
    (web.web_search_duckduckgo, ("query",), None, "executing web search"),
    (web.crawl_page, ("https://example.invalid",), None, "crawling webpage"),
    (web.parse_document, ("sample",), None, "parsing document: RuntimeError"),
    (dates.hijri_convert, ("bad",), None, "parsing Gregorian date"),
    (dates.hijri_convert, ("xx-01-1447", False), None, "converting Hijri date"),
    (code.lint_code, ("sample",), None, "executing linter"),
    (code.format_code, ("sample",), None, "formatting code"),
    (code.run_unit_tests, ("sample",), None, "running tests"),
    (vault.vault_store, ("sample", "dummy"), None, "storing secret"),
    (code.format_code, ("sample",), 1, "Formatting failed"),
    (code.lint_code, ("sample",), 2, "Linter failed"),
    (code.format_code, ("sample",), 2, "Formatting failed"),
    *((code.run_unit_tests, ("sample",), n, "Test results") for n in (2, 3, 4, 5, 7, 3221225477)),
    (code.run_unit_tests, ("sample",), "limit", "Test run stopped"),
    (code.run_unit_tests, ("sample",), "missing", "Test results"),
    (code.run_unit_tests, ("sample",), 0, None),
    (code.lint_code, ("sample",), 1, None),
    (code.run_unit_tests, ("sample",), 1, None),
])
@pytest.mark.asyncio
async def test_failure_answer(monkeypatch, tmp_path, tool, args, exit_code, message, command_result):
    sample = tmp_path / "test_sample.py"
    failure = RuntimeError("simulated failure")
    for module in (web, code):
        monkeypatch.setattr(module, "resolve_in_scope", AsyncMock(return_value=(sample, None)))
    monkeypatch.setattr(web, "web_search", AsyncMock(side_effect=failure))
    monkeypatch.setattr(web, "read_url", AsyncMock(side_effect=failure))
    monkeypatch.setattr(web, "DocumentService", Mock(side_effect=failure))
    store = Mock(store=Mock(side_effect=RuntimeError("dummy")))
    monkeypatch.setattr(vault._vault, "get_vault", lambda: store)
    monkeypatch.setattr(code, "_get_workspace", lambda: tmp_path)
    monkeypatch.setattr(code.shutil, "which", lambda *a, **kw: "ruff")
    monkeypatch.setattr(low_integrity, "low_command", lambda cmd, **kw: cmd)
    monkeypatch.setattr(install_guard_boot, "guarded_pytest_command", lambda *a, **kw: ["pytest"])
    runner = AsyncMock(side_effect=failure) if exit_code is None else AsyncMock(
        return_value=command_result
    )
    if exit_code == "limit":
        runner.side_effect = OutputLimitExceeded("budget")
    if exit_code == "missing":
        runner.return_value = subprocess.CompletedProcess([], 1, "", "python: No module named pytest")
    monkeypatch.setattr(code, "run_off_loop", runner)

    cleanup = Mock(wraps=install_guard_boot.remove_guard_folder)
    monkeypatch.setattr(install_guard_boot, "remove_guard_folder", cleanup)
    registry = LocalToolRegistry(include_builtins=False)

    registry.register_function(tool.__name__, tool)
    arguments = dict(inspect.signature(tool).bind(*args).arguments)
    result = await registry.execute(tool.__name__, arguments)
    if tool is code.run_unit_tests:
        cleanup.assert_called_once()
    if exit_code == "limit":
        assert result.get("effect_uncertain") and result["is_error"], result
        assert "output" in result["content"] and "smaller path" in result["content"]
        return
    assert not result.get("effect_uncertain"), result
    assert "dummy" not in result["content"]
    if message is None:
        assert "report" in result["content"]
        assert result["is_error"] is False
    else:
        assert result["is_error"] is True, result["content"]
        assert result["content"].startswith("Error: " + message)
        if tool is web.parse_document:
            assert "simulated failure" not in result["content"]
        if tool in (code.format_code, code.run_unit_tests, vault.vault_store):
            assert result.get("refused"), result
        if tool is code.format_code:
            assert "some files may already be formatted" in result["content"]


def _call(tool, **args):
    registry = LocalToolRegistry(include_builtins=False)
    registry.register_function(tool.__name__, tool)
    return asyncio.run(registry.execute(tool.__name__, args))


@pytest.mark.parametrize("tool", [vault.vault_retrieve, vault.vault_delete])
def test_locked(monkeypatch, tool):
    handle = Mock()
    handle.retrieve.side_effect = handle.delete.side_effect = sqlite3.OperationalError("private")
    monkeypatch.setattr(vault._vault, "get_vault", lambda: handle)
    result = _call(tool, name="sample")
    assert result["is_error"] and not result.get("effect_uncertain"), result
    assert result["content"].startswith("Error: ")
    assert "OperationalError" in result["content"] and "private" not in result["content"]


def test_wrong_key(tmp_path, monkeypatch):
    path = str(tmp_path / "sample.db")
    monkeypatch.setenv("KAZMA_VAULT_KEY", secrets.token_hex(32))
    first = vault._vault.SecretVault(path)
    try:
        first.store("sample", "private")
    finally:
        first.close()
    monkeypatch.setenv("KAZMA_VAULT_KEY", secrets.token_hex(32))
    second = vault._vault.SecretVault(path)
    monkeypatch.setattr(vault._vault, "get_vault", lambda: second)
    try:
        assert "No secret found" in _call(vault.vault_retrieve, name="missing")["content"]
        read = _call(vault.vault_retrieve, name="sample")
        write = _call(vault.vault_store, name="sample", value="private")
        for result in (read, write):
            assert result["is_error"] and not result.get("effect_uncertain"), result
            assert "private" not in result["content"]
        assert "exists" in read["content"] and "Do not store" in read["content"]
        assert "does not match" in write["content"]
    finally:
        second.close()


@pytest.mark.parametrize("error", [KnownEffectError, RefusedBeforeEffect])
@pytest.mark.parametrize("length", [10, 220])
def test_log_preview(caplog, error, length):
    message = "Error: " + "x" * length + "\nAPI_TOKEN=example"

    async def format_code():
        raise error(message)

    with caplog.at_level(logging.INFO, logger="kazma_core.agent.tool_registry"):
        assert _call(format_code)["content"] == message
    assert any(record.getMessage().endswith(message.splitlines()[0][:200]) for record in caplog.records)
    assert "API_TOKEN" not in caplog.text


def test_store_key_message(monkeypatch):
    handle = Mock()
    handle.store.side_effect = vault._vault.VaultKeyMismatch("private")
    monkeypatch.setattr(vault._vault, "get_vault", lambda: handle)
    result = _call(vault.vault_store, name="sample", value="private")
    assert "does not match" in result["content"] and "private" not in result["content"]


def test_safety_refusal(monkeypatch):
    monkeypatch.setattr(code, "resolve_in_scope", AsyncMock(return_value=(None, "Safety: denied")))
    result = _call(code.format_code, path="sample")
    assert result["content"] == "Error: Safety: denied"
