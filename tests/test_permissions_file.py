"""Runtime permission file failures must be safe and recoverable."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from kazma_core import division_runtime as div
from kazma_core import permissions
from kazma_core.agent import tool_registry as tr

BAD = b"users:\n  default: [sensitive-marker, }"
GOOD = b"users: {default: {allowed: [ping]}}"
MCP = "mcp__books__read"


@pytest.fixture
def policy(tmp_path, monkeypatch):
    path = tmp_path / "kazma-permissions.yaml"
    monkeypatch.delenv("KAZMA_PERMISSIONS_ENFORCE", raising=False)
    monkeypatch.setattr(permissions, "_DEFAULT_CONFIG", path)
    monkeypatch.setattr(div, "_yaml_cache", {})
    monkeypatch.setattr(div, "_rbac", SimpleNamespace(divisions={}))
    monkeypatch.setattr(div, "current_division_context", lambda: ("default", "sales"))
    monkeypatch.setattr(tr, "_PERMISSION_MANAGER", None)
    monkeypatch.setattr(tr, "_PERMISSION_MANAGER_RESOLVED", False)
    monkeypatch.setattr(
        "kazma_core.safety.commitment.authorize_effect",
        lambda *a, **k: SimpleNamespace(decision="allow", reason=""),
    )
    reg = tr.LocalToolRegistry(include_builtins=False)
    calls = []

    @reg.register(description="ping")
    def ping() -> str:
        calls.append(True)
        return "ok"

    return path, reg, calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        BAD, b"\xff", b"[]", b"text", b"users: []", b"users: {default: []}",
        b"users: {default: {allowed: ping}}", b"users: {default: {denied: 0}}",
        b"users: {default: {allowed: [ping: ]}}",
        b"users: {default: {allowed: ['ping]}}\n\n",
        None,
    ],
)
async def test_bad_policy(policy, body, caplog):
    path, reg, calls = policy
    if body is None:
        await asyncio.to_thread(path.mkdir)
    else:
        await asyncio.to_thread(path.write_bytes, body)
    for _ in range(2):
        result = await reg.execute("ping", {})
        assert calls == []
        assert result["refused"] and result["is_error"]
        message = result["content"]
        assert path.name in message and "could not" in message and "fix" in message.lower()
        if body == BAD:
            assert "line 2" in message
        elif body:
            assert any(words in message for words in ("must be a", "Unicode", "line 1."))
        assert "sensitive-marker" not in message + caplog.text
    assert len([r for r in caplog.records if r.levelno == logging.ERROR and path.name in r.message]) == 1
    if body is None:
        await asyncio.to_thread(path.rmdir)
    await asyncio.to_thread(path.write_bytes, GOOD)
    assert not (await reg.execute("ping", {}))["is_error"]
    assert calls == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [BAD, b"divisions: []", b"divisions: {sales: {denied_mcp_servers: books}}"])
async def test_division_repair(policy, body, caplog):
    path, reg, calls = policy
    await asyncio.to_thread(path.write_bytes, body)

    @reg.register(name=MCP, description="Read books")
    def read_books() -> str:
        calls.append(True)
        return "ok"

    for _ in range(2):
        assert path.name in (await div.check_division_tool(MCP) or "")
    result = await reg.execute(MCP, {})
    assert not calls and result["refused"] and result["is_error"]
    assert path.name in result["content"]
    assert await div.check_division_tool("ping") is None
    if body != BAD:
        assert not (await reg.execute("ping", {}))["is_error"]
    assert caplog.text.count(path.name) == 1
    await asyncio.to_thread(
        path.write_bytes, b"divisions: {sales: {allowed_mcp_servers: [7, books, other], denied_mcp_servers: [other]}}")
    assert await div.check_division_tool(MCP) is None
    assert [n for n in ("7", "books", "other", "third") if div._mcp_allowed(n, div._yaml_cache["sales"])] == ["7", "books"]


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [None, b"", permissions._DEFAULT_CONFIG.read_bytes(), GOOD])
async def test_good_policy(policy, body, monkeypatch):
    path, reg, calls = policy
    if body is not None:
        await asyncio.to_thread(path.write_bytes, body)
    reads = []
    load = Path.open

    def counted(self, *args, **kwargs):
        if self == path and "x" not in args:
            reads.append(threading.get_ident())
        return load(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", counted)
    for _ in range(2):
        assert not (await reg.execute("ping", {}))["is_error"]
        assert await div.check_division_tool(MCP) is None
    assert 1 <= len(reads) <= 2
    assert threading.get_ident() not in reads
    manager = await asyncio.to_thread(tr._get_permission_manager)
    assert (manager is not None) == (body == GOOD)
    assert manager is None or not manager.is_allowed("other")


@pytest.mark.asyncio
async def test_forced(policy, monkeypatch):
    path, reg, calls = policy
    monkeypatch.setenv("KAZMA_PERMISSIONS_ENFORCE", "1")
    await asyncio.to_thread(path.write_bytes, BAD)
    result = await reg.execute("ping", {})
    assert result["refused"] and not calls
    assert "line 2" in result["content"]
    await asyncio.to_thread(path.write_bytes, GOOD)
    assert not (await reg.execute("ping", {}))["is_error"]
    await asyncio.to_thread(path.unlink)
    tr.reset_permission_manager_cache()
    assert (await reg.execute("ping", {}))["refused"]


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [PermissionError, FileExistsError])
async def test_missing(policy, monkeypatch, error):
    path, reg, _ = policy
    original, writes = Path.open, []

    def guarded(self, *args, **kwargs):
        if self == path and args:
            writes.append(True)
            raise error
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded)
    for broken_link in (True, False):
        monkeypatch.setattr(Path, "is_symlink", lambda self, now=broken_link: now and self == path)
        assert (await reg.execute("ping", {}))["is_error"] == broken_link
    assert not writes
    await asyncio.to_thread(permissions.PermissionManager(path).load_permissions)
    assert writes


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        b"users: # empty\ndivisions:", b"users: {default: }\ndivisions: {sales: }",
        b"users: {default: {allowed: , denied: }}\ndivisions: {sales: {allowed_mcp_servers: , denied_mcp_servers: }}",
        b"users: {default: {allowed: [ping], denied: }}",
        b"users: {default: {allowed: [ping, 42, ], denied: [~]}, 123: {allowed: ['*']}, yes: }",
    ],
)
async def test_empty_keys(policy, body):
    path, reg, _ = policy
    await asyncio.to_thread(path.write_bytes, body)
    assert not (await reg.execute("ping", {}))["is_error"]
    assert await div.check_division_tool(MCP) is None
    assert (tr._PERMISSION_MANAGER is not None) == (b"[ping" in body)


@pytest.mark.asyncio
async def test_hot_policy(policy, monkeypatch):
    path, reg, _ = policy
    await asyncio.to_thread(path.write_bytes, GOOD)
    for name in ("sales", "other"):
        monkeypatch.setattr(div, "current_division_context", lambda name=name: ("default", name))
        assert await div.check_division_tool(MCP) is None
    assert not (await reg.execute("ping", {}))["is_error"]
    opened = Path.open

    def no_reread(self, *args, **kwargs):
        assert self != path
        return opened(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", no_reread)
    original, hops = asyncio.to_thread, []

    async def track(fn, *args, **kwargs):
        if "permission" in getattr(fn, "__name__", "") or getattr(fn, "__module__", "") == div.__name__:
            hops.append(fn)
        return await original(fn, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", track)
    monkeypatch.setattr(div, "current_division_context", lambda: ("default", "sales"))
    assert await div.check_division_tool(MCP) is None
    assert not (await reg.execute("ping", {}))["is_error"]
    assert not hops


@pytest.mark.asyncio
async def test_unexpected(policy, monkeypatch, caplog):
    path, reg, calls = policy
    await asyncio.to_thread(path.write_bytes, GOOD)

    def fail(*args, **kwargs):
        raise RuntimeError("private")

    monkeypatch.setattr(permissions.PermissionManager, "is_allowed", fail)
    result = await reg.execute("ping", {})
    monkeypatch.setattr(div, "_load_division", fail)
    said = result["content"] + (await div.check_division_tool(MCP) or "") + caplog.text
    assert result["refused"] and not calls and "private" not in said and said.count("Nothing ran") == 2
    assert "permissions" in caplog.text.lower()


def test_each_mistake_is_logged_once(policy, caplog):
    for body, logged in ((BAD, 1), (BAD, 1), (GOOD, 1), (BAD, 2), (b"users: [", 3)):
        policy[0].write_bytes(body)
        with contextlib.suppress(permissions.PermissionFileError):
            permissions.read_permission_file()
        assert len(caplog.records) == logged


def test_a_key_that_nothing_applies_is_said_once(policy, caplog):
    old = b"cross_division_rules: {notify_admins: true}\n" + GOOD
    for body, logged in ((GOOD, 0), (old, 1), (old, 1), (b"user: {sensitive-marker: 1}\n" + old, 2), (GOOD, 2)):
        policy[0].write_bytes(body)
        data = permissions.read_permission_file()
        assert data["users"]["default"]["allowed"] == ["ping"]  # what is applied still is
        assert permissions.read_permission_file(division="sales") is not None
        assert len(caplog.records) == logged, body
    first, second = (r.getMessage() for r in caplog.records)
    assert "ignores `cross_division_rules`:" in first and "`users` and `divisions`" in first
    assert "`cross_division_rules` and 1 other top-level key" in second and "sensitive-marker" not in caplog.text


def test_kazmas_own_example_holds_only_what_is_applied(caplog):
    shipped = Path(__file__).resolve().parents[1] / "kazma-permissions.yaml"
    assert set(permissions.read_permission_file(shipped)) - {"users"} == {"divisions"}
    assert not caplog.records
