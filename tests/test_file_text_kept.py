"""Lossy reads must never silently become writes."""

from __future__ import annotations

import asyncio
import os
from unittest.mock import Mock

import pytest

from kazma_core.agent.tool_refusal import RefusedBeforeEffect
from kazma_core.ide.service import IdeService
from kazma_core.ide.workspace_scope import workspace_path_scope
from kazma_core.tools import turn_writes
from kazma_core.tools.file_apply_patch import file_apply_patch
from kazma_core.tools.file_read import file_read
from kazma_core.tools.file_write import file_write

ORIGINAL = "مرحبا بالعالم".encode("cp1256")


async def test_lossy_save(tmp_path, monkeypatch):
    path = tmp_path / "letter.txt"
    await asyncio.to_thread(path.write_bytes, ORIGINAL)
    noted = Mock()
    monkeypatch.setattr(turn_writes, "note_written", noted)
    async with workspace_path_scope(tmp_path):
        editor = await asyncio.to_thread(IdeService)
        opened = await editor.read_file(path.name)
        assert opened["ok"] and not opened["whole"]
        text = opened["content"]
        assert "\ufffd" in text
        refused = await editor.write_file(path.name, text)
        assert not refused["ok"] and refused["error_key"] == "ide.not_utf8"
        assert await asyncio.to_thread(path.read_bytes) == ORIGINAL
        with pytest.raises(RefusedBeforeEffect, match="letter.txt.*UTF-8.*nothing") as exc:
            await file_write(path.name, text)
        assert "convert" in str(exc.value).lower() and "another name" in str(exc.value)
        noted.assert_not_called()
        assert await asyncio.to_thread(path.read_bytes) == ORIGINAL
        assert (await file_write(path.name, "مرحبا")).startswith("Wrote")
        assert await asyncio.to_thread(path.read_bytes) == "مرحبا".encode()
        for value in ("letter \ufffd", "changed \ufffd"):
            assert (await file_write(path.name, value)).startswith("Wrote")
            assert await asyncio.to_thread(path.read_bytes) == value.encode()


async def test_a_large_file_is_checked_whole(tmp_path):
    """A letter cut between two pieces is whole, and one bad byte at the end counts."""
    path = tmp_path / "large.txt"
    good = b"a" + "\u0645".encode() * (5 * 1024 * 1024)
    async with workspace_path_scope(tmp_path):
        for raw in (good + b"\xc7", good + "\u0645".encode()[:1]):
            await asyncio.to_thread(path.write_bytes, raw)
            with pytest.raises(RefusedBeforeEffect, match="UTF-8"):
                await file_write(path.name, "\ufffd")
            editor = await asyncio.to_thread(IdeService)
            answer = await editor.write_file(str(path), "\ufffd")
            assert answer["error_key"] == "ide.not_utf8" and str(tmp_path) not in answer["error"]
            assert await asyncio.to_thread(path.read_bytes) == raw
        await asyncio.to_thread(path.write_bytes, good)
        assert (await file_write(path.name, "\ufffd")).startswith("Wrote")


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("valid", [False, True])
async def test_read_warning(tmp_path, monkeypatch, stream, valid):
    path = tmp_path / "read.txt"
    monkeypatch.setattr("kazma_core.tools.file_read.MAX_READ_BUDGET", 65536)
    monkeypatch.setattr("kazma_core.tools.file_read._STREAM_CHUNK_SIZE", 5)
    line = "\ufffd".encode() if valid else ORIGINAL
    raw = b"abc\n" + line + b"\n" + (b"x" * 70000 if stream else b"")
    await asyncio.to_thread(path.write_bytes, raw)
    async with workspace_path_scope(tmp_path):
        result = await file_read(path.name, offset=2 if stream else 0, limit=2)
    assert "2|\ufffd" in result
    assert ("not UTF-8" in result) == (not valid)
    assert ("write this text back" in result) == (not valid)


@pytest.mark.parametrize("patch", [False, True])
@pytest.mark.parametrize(("text", "end"), [("a\nb\n", os.linesep), ("a\r\nb\r\n", "\r\n")])
async def test_new_file_line_ends(tmp_path, patch, text, end):
    path = tmp_path / "fresh.txt"
    async with workspace_path_scope(tmp_path):
        if patch:
            await file_apply_patch(path.name, new_string=text)
        else:
            await file_write(path.name, text)
    assert await asyncio.to_thread(path.read_bytes) == f"a{end}b{end}".encode()


async def test_before_card(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    from kazma_core.mcp.manager import UnifiedToolExecutor
    from kazma_core.safety.call_preflight import call_refusal
    from kazma_core.mcp.manager import _gate_mcp_path_access

    p = tmp_path / "old.txt"
    await asyncio.to_thread(p.write_bytes, ORIGINAL)
    async with workspace_path_scope(tmp_path):
        for name, args in [("edit_file", {"edits": [{"oldText": "1", "newText": "2"}]}),
                           ("edit_file", {"old_string": "1", "new_string": "2"}),
                           ("write_file", {"content": "\ufffd"})]:
            args["path"] = p.name
            denial = await asyncio.to_thread(_gate_mcp_path_access, name, args)
            assert denial and denial["refused"] and denial["outcome"] == "refused"
            assert await call_refusal("mcp__filesystem__" + name, args)
        assert await call_refusal("file_write", args)
        monkeypatch.setattr("kazma_core.mcp.manager._active_mcp_manager", None)
        mcp = Mock(execute_mcp_tool=AsyncMock(return_value=denial))
        mcp.get_server_trust.return_value = "trusted"
        mcp.get_server_for_tool.return_value = "filesystem"
        result = await UnifiedToolExecutor(mcp=mcp).execute("mcp__filesystem__write_file", args)
        assert result == denial and not result.get("effect_uncertain")
        assert not await asyncio.to_thread(_gate_mcp_path_access, "write_image", args)
        assert not await asyncio.to_thread(_gate_mcp_path_access, "write_file", dict(args, content="ok"))
        await asyncio.to_thread(p.write_bytes, "plain".encode("utf-16-le"))
        assert "write this text back" in await file_read(p.name)
        assert await call_refusal("file_write", args)
        editor = await asyncio.to_thread(IdeService)
        assert (await editor.write_file(p.name, "\ufffd"))["error_key"] == "ide.not_utf8"
        await asyncio.to_thread(p.write_bytes, b"ok")
        assert not await call_refusal("file_write", args)
        assert not await asyncio.to_thread(_gate_mcp_path_access, "write_file", args)


def test_unreadable(tmp_path, monkeypatch):
    from kazma_core.tools.text_newlines import save_problem

    p = tmp_path / "locked"
    p.touch()
    monkeypatch.setattr(type(p), "open", Mock(side_effect=PermissionError))
    assert save_problem(p) == "unchecked"
