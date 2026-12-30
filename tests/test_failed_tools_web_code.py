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
from importlib.machinery import ModuleSpec
from kazma_core.ide.workspace_scope import workspace_path_scope

import pytest

from kazma_core.agent.tool_refusal import KnownEffectError, RefusedBeforeEffect
from kazma_core.security.process_budget import OutputLimitExceeded
from kazma_core.agent.effect_journal import EffectUncertain
from kazma_core.agent.tool_registry import LocalToolRegistry
from kazma_core.safety import install_guard_boot
from kazma_core.security import low_integrity
from kazma_core.diagnostic_scope import DiagnosticWriteRefused
from kazma_core.spaces.scope import NoSpaceBound
from kazma_skills.native.advanced_web_crawler import tools as web
from kazma_skills.native.arabic_bilingual_nlp import tools as dates
from kazma_skills.native.code_analyzer_linter import tools as code
from kazma_skills.native.secret_vault import tools as vault


def _call(tool, **args):
    registry = LocalToolRegistry(include_builtins=False)
    registry.register_function(tool.__name__, tool)
    return asyncio.run(registry.execute(tool.__name__, args))


@pytest.mark.parametrize("tool", [vault.vault_retrieve, vault.vault_delete, vault.vault_list, vault.vault_store])
def test_locked(monkeypatch, tool):
    handle = Mock()
    handle.store.side_effect = sqlite3.OperationalError("private")
    handle.list_secrets.side_effect = handle.retrieve.side_effect = handle.delete.side_effect = sqlite3.OperationalError("private")
    monkeypatch.setattr(vault._vault, "get_vault", lambda: handle)
    args = {} if tool is vault.vault_list else {"name": "sample"}
    if tool is vault.vault_store:
        args["value"] = "private"
        with pytest.raises(KnownEffectError):
            asyncio.run(tool(**args))
    result = _call(tool, **args)
    if tool in (vault.vault_list, vault.vault_retrieve):
        monkeypatch.setattr(vault._vault, "get_vault", Mock(side_effect=OSError("private")))
        assert "Opening the vault failed (OSError)" in _call(tool, **args)["content"]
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
        monkeypatch.setattr(second, "retrieve", lambda *args: second._refuse_if_key_wrong())
        assert "Do not store" in _call(vault.vault_retrieve, name="sample")["content"]
    finally:
        second.close()


@pytest.mark.parametrize("error", [KnownEffectError, RefusedBeforeEffect])
@pytest.mark.parametrize("length", [10, 220])
def test_log_error_kind_and_length(caplog, error, length):
    message = "Error: " + "x" * length + "\nAPI_TOKEN=example"

    async def format_code():
        raise error(message)

    with caplog.at_level(logging.INFO, logger="kazma_core.agent.tool_registry"):
        assert _call(format_code)["content"] == message
    assert any(f"{error.__name__} <{len(message)} chars> at test_failed_tools_web_code.py:" in r.getMessage() for r in caplog.records)
    assert "API_TOKEN" not in caplog.text and "x" * length not in caplog.text


def _run(root, tool, *args, journal=False):
    async def execute():
        async with workspace_path_scope(root):
            registry = LocalToolRegistry(include_builtins=False)
            registry.register_function(tool.__name__, tool)
            params = dict(inspect.signature(tool).bind(*args).arguments)
            if journal:
                from kazma_core.agent.effect_journal import execute_effect
                state = {"thread_id": "tests", "created_at": "turn", "tenant_id": "default"}
                return await execute_effect(registry, state, {"name": tool.__name__, "id": "1"}, params)
            return await registry.execute(tool.__name__, params)
    return asyncio.run(execute())


@pytest.mark.parametrize("tool", [code.lint_code, code.format_code, code.run_unit_tests, web.parse_document])
def test_outside(tmp_path, tool):
    from kazma_core.tools.file_write import configure_workspace
    configure_workspace(workspace=tmp_path, allow_absolute=False)
    result = _run(tmp_path, tool, str(tmp_path.parent / "outside.py"))
    assert result["is_error"] and not result.get("effect_uncertain"), result
    assert result["content"].startswith("Error: Safety:"), result


_BLOCK = """
import sys
original = sys.meta_path
class Block:
    def find_spec(self, name, *args):
        if name != 'pytest':
            return next((spec for f in original if (spec := f.find_spec(name, *args))), None)
sys.meta_path = [Block()]
"""


@pytest.mark.parametrize("status,source", [(0, "def test_ok(): pass"), (1, "def test_bad(): assert False"),
                                          (2, "import absent_k107d"), (3, ""), (5, "")])
def test_guarded(tmp_path, monkeypatch, status, source):
    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path / "data"))
    if status == 3:
        monkeypatch.setattr(install_guard_boot, "_PYTEST_MAIN", _BLOCK + install_guard_boot._PYTEST_MAIN)
    (tmp_path / "test_one.py").write_text(source, encoding="utf-8")
    result = _run(tmp_path, code.run_unit_tests, "test_one.py", journal=status == 2)
    assert f"Exit code {status})" in result["content"], result
    assert result["is_error"] == (status > 1)
    if status == 2:
        assert result.get("refused") and "No module named 'absent_k107d'" in result["content"]
    assert not result.get("effect_uncertain")
    if status == 3:
        assert "Traceback" in result["content"]


@pytest.mark.parametrize("status", [2, 3, 4, 5, 6, 42, 125, 126, 127, 255, -9, 0xC0000005])
def test_exit(tmp_path, monkeypatch, status):
    res = subprocess.CompletedProcess([], status, "", "diagnostic")
    monkeypatch.setattr(code, "run_off_loop", AsyncMock(return_value=res))
    result = _run(tmp_path, code.run_unit_tests, ".")
    assert "diagnostic" in result["content"] and result["is_error"]
    assert result.get("refused") and not result.get("effect_uncertain")


@pytest.mark.parametrize("empty", [False, True])
def test_missing(tmp_path, monkeypatch, empty):
    class Finder:
        def find_spec(self, name, *args):
            if name == "pytest":
                return ModuleSpec(name, None) if empty else None
            return next((spec for f in original if (spec := f.find_spec(name, *args))), None)

    monkeypatch.delitem(sys.modules, "pytest")
    original = sys.meta_path
    monkeypatch.setattr(sys, "meta_path", [Finder()])
    result = _run(tmp_path, code.run_unit_tests, ".")
    assert result.get("refused") and "kazma setup install --with tests" in result["content"], result


@pytest.mark.parametrize("tool", [code.format_code, code.run_unit_tests])
@pytest.mark.parametrize("failure", [OutputLimitExceeded(), subprocess.TimeoutExpired([], 60)])
def test_limits(tmp_path, monkeypatch, tool, failure):
    async def run(*args, on_started=None, **kwargs):
        if on_started:
            on_started(None, None, ())
        raise failure
    monkeypatch.setattr(code, "run_off_loop", run)
    result = _run(tmp_path, tool, ".")
    assert result.get("effect_uncertain") and result["is_error"], result
    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path / "data"))
    with pytest.raises(EffectUncertain) as caught:
        _run(tmp_path, tool, ".", journal=True)
    assert "limit" in caught.value.reason or "excessive output" in caught.value.reason


def test_a_formatter_that_fails_is_known_and_says_what_it_did(tmp_path):
    (tmp_path / "bad.py").write_text("def broken(:", encoding="utf-8")
    result = _run(tmp_path, code.format_code, "bad.py")
    assert "Exit code 2" in result["content"] and "some files" in result["content"], result
    assert result["is_error"] and not result.get("effect_uncertain"), result


@pytest.fixture(autouse=True)
def programs(monkeypatch):
    # No ruff is needed here: Python stands in for it. `python format ...`
    # finds no file "format" and ends with exit code 2, as ruff does.
    which = shutil.which
    monkeypatch.setattr(shutil, "which", lambda name, *args, **kw: sys.executable if name == "ruff" else which(name, *args, **kw))


@pytest.mark.parametrize("tool", [code.run_unit_tests, code.format_code])
def test_prepare(tmp_path, monkeypatch, tool):
    def fail(*args, **kwargs):
        (tmp_path / "absent").read_bytes()
    monkeypatch.setattr(low_integrity, "low_command", fail)
    result = _run(tmp_path, tool, ".")
    assert result.get("refused") and "already" not in result["content"], result


@pytest.mark.parametrize("tool", [code.format_code, code.run_unit_tests])
@pytest.mark.parametrize("started", [False, True])
def test_process_failure(tmp_path, monkeypatch, tool, started):
    async def fail(*args, **kwargs):
        if started and kwargs.get("on_started"):
            kwargs["on_started"](None, None, ())
        await asyncio.to_thread((tmp_path / "absent").read_bytes)
    monkeypatch.setattr(code, "run_off_loop", fail)
    result = _run(tmp_path, tool, ".")
    assert result.get("effect_uncertain" if started else "refused"), result
    assert started or "No such file" in result["content"]
    monkeypatch.setattr(code, "run_off_loop", AsyncMock(side_effect=OSError("cannot contain https://private@host npm_" + "z" * 36)))
    text = _run(tmp_path, tool, ".")["content"]
    assert "cannot contain" in text and "private" not in text and "zzz" not in text
    monkeypatch.setattr(code, "run_off_loop", AsyncMock(side_effect=RefusedBeforeEffect("Error: too many programs")))
    assert "too many programs" in _run(tmp_path, tool, ".")["content"]


@pytest.mark.parametrize("tool", [code.format_code, code.run_unit_tests])
def test_a_lost_run_leaves_its_reason_in_the_log(tmp_path, monkeypatch, caplog, tool):
    async def lost(*args, on_started=None, **kwargs):
        if on_started:
            on_started(None, None, ())
        raise OSError("child job lost https://hidden@host npm_" + "z" * 36)
    monkeypatch.setattr(code, "run_off_loop", lost)
    _run(tmp_path, tool, ".")
    assert "child job lost" in caplog.text and "hidden" not in caplog.text and "zzz" not in caplog.text


@pytest.mark.parametrize("source", ["", "def main(args): raise RuntimeError()", "raise SystemExit(1)",
                                    "import pytest; pytest.skip(allow_module_level=True)", "raise KeyboardInterrupt()", "import asyncio; raise asyncio.CancelledError()"])
def test_shadow(tmp_path, source):
    (tmp_path / ("conftest.py" if "pytest.skip" in source else "pytest.py")).write_text(source, encoding="utf-8")
    result = _run(tmp_path, code.run_unit_tests, ".")
    assert result["is_error"] and result.get("refused") and "Exit code 3)" in result["content"], result


@pytest.mark.parametrize("hook", ["pytest_sessionstart(session)", "pytest_sessionfinish(session)"])
def test_conftest_fault(tmp_path, monkeypatch, hook):
    """The turn goes on, with the reason, before and after a test ran."""
    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "conftest.py").write_text(f"def {hook}: raise RuntimeError('broken hook')", encoding="utf-8")
    (tmp_path / "test_one.py").write_text("def test_ok(): pass", encoding="utf-8")
    result = _run(tmp_path, code.run_unit_tests, "test_one.py", journal=True)
    assert result.get("refused") and "broken hook" in result["content"], result


@pytest.mark.parametrize("tool", [vault.vault_store, vault.vault_delete])
@pytest.mark.parametrize("exc", [PermissionError("private"), vault._vault.VaultScopeError("private"),
                                 DiagnosticWriteRefused("check", "vault", "private"), NoSpaceBound("private"),
                                 ValueError("private"), TypeError("private"), RefusedBeforeEffect("blocked")])
def test_vault_refusal(monkeypatch, tool, exc):
    handle = Mock()
    handle.store.side_effect = handle.delete.side_effect = exc
    monkeypatch.setattr(vault._vault, "get_vault", lambda: handle)
    with pytest.raises(RefusedBeforeEffect) as caught:
        asyncio.run(tool("sample", "private") if tool is vault.vault_store else tool("sample"))
    assert type(caught.value) is RefusedBeforeEffect and "private" not in str(caught.value)
    if isinstance(exc, RefusedBeforeEffect):
        assert caught.value is exc


@pytest.mark.parametrize("opening", [True, False])
@pytest.mark.parametrize("failure", [OSError, RuntimeError, type("DatabaseError", (Exception,), {})])
@pytest.mark.parametrize("tool", [vault.vault_delete, vault.vault_store])
def test_vault_write_failure(monkeypatch, opening, failure, tool):
    if failure.__name__ == "DatabaseError":
        monkeypatch.setitem(sys.modules, "psycopg", Mock(Error=failure))
    handle = Mock()
    get = Mock(return_value=handle)
    writing = tool is vault.vault_store
    action = handle.store if writing else handle.delete
    (get if opening else action).side_effect = failure("private")
    monkeypatch.setattr(vault._vault, "get_vault", get)
    result = _call(tool, name="sample", **({"value": "private"} if writing else {}))
    assert result.get("refused" if opening else "effect_uncertain"), result
    assert failure.__name__ in result["content"] and "private" not in result["content"]
    assert action.call_count == int(not opening)
    if writing and not opening:
        action.side_effect = LookupError("private")
        result = _call(tool, name="sample", value="private")
        assert result.get("effect_uncertain") and "private" not in result["content"]


@pytest.fixture
def handle(tmp_path, monkeypatch):
    monkeypatch.setenv("KAZMA_VAULT_KEY", secrets.token_hex(32))
    db = vault._vault.SecretVault(str(tmp_path / "test.db"))
    monkeypatch.setattr(vault._vault, "get_vault", lambda: db)
    try:
        yield db
    finally:
        db.close()


@pytest.mark.parametrize("metadata", ['["a","b"]', '"note"', '5'])
def test_metadata(handle, metadata):
    handle.store("sample", "old")
    result = _call(vault.vault_store, name="sample", value="private", metadata=metadata)
    assert result.get("refused") and "private" not in result["content"]
    assert handle.retrieve("sample") == "old"


@pytest.mark.parametrize("column", ["encrypted_value", "key_id"])
def test_scope(handle, column, monkeypatch):
    monkeypatch.setattr(vault._vault, "_operator_default_rung_allowed", lambda: True)
    handle.store("sample", "shared")
    assert "shared" in _call(vault.vault_retrieve, name="sample")["content"]
    handle.store("sample", "personal", tenant_id="default")
    assert "personal" in _call(vault.vault_retrieve, name="sample")["content"]
    statement = ("UPDATE secrets SET key_id = ? WHERE tenant_id = 'default'" if column == "key_id"
                 else "UPDATE secrets SET encrypted_value = ? WHERE tenant_id = 'default'")
    handle._conn.execute(statement, (b"bad",))
    assert vault._vault.retrieve_scoped("sample", handle) == "shared"
    result = _call(vault.vault_retrieve, name="sample")
    assert "Do not store" in result["content"], result


@pytest.mark.parametrize("kind", [OSError, RuntimeError, ValueError])
def test_read_errors(tmp_path, handle, monkeypatch, kind):
    def read(*args):
        if kind is RuntimeError:
            asyncio.get_running_loop()
        if kind is OSError:
            (tmp_path / "absent").read_bytes()
        int("private")
    monkeypatch.setattr(handle, "retrieve", read)
    result = _call(vault.vault_retrieve, name="sample")
    expected = {ValueError: "Could not read", OSError: "FileNotFoundError"}.get(kind, "RuntimeError")
    assert expected in result["content"] and "private" not in result["content"]


@pytest.mark.parametrize("tool,args", [(dates.hijri_convert, ("bad",)), (dates.hijri_convert, ("x-01-1447", False)),
                                      (web.web_search_duckduckgo, ("query",)), (web.crawl_page, ("invalid",)),
                                      (web.parse_document, ("sample",)), (code.lint_code, ("sample",))])
def test_read_failure(tmp_path, monkeypatch, tool, args):
    (tmp_path / "sample").touch()
    def fail(*args, **kwargs):
        int("private")
    for obj, name in [(web, "web_search"), (web, "read_url"), (web, "DocumentService"), (low_integrity, "low_command")]:
        monkeypatch.setattr(obj, name, fail)
    result = _run(tmp_path, tool, *args)
    assert result["is_error"] and result["content"].startswith("Error:"), result

@pytest.mark.parametrize("tool", [vault.vault_list, vault.vault_delete, vault.vault_retrieve])
def test_closed_database(handle, tool):
    handle._conn.close()
    result = _call(tool, **({} if tool is vault.vault_list else {"name": "sample"}))
    assert result["is_error"] and not result.get("effect_uncertain")
    assert "ProgrammingError" in result["content"] and "closed database" not in result["content"]
