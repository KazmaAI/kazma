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


async def test_unchecked_large_file(tmp_path):
    path = tmp_path / "large.txt"
    raw = b"a" * (8 * 1024 * 1024 + 1)
    await asyncio.to_thread(path.write_bytes, raw)
    async with workspace_path_scope(tmp_path):
        with pytest.raises(RefusedBeforeEffect, match="8 MB"):
            await file_write(path.name, "\ufffd")
    assert await asyncio.to_thread(path.read_bytes) == raw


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
