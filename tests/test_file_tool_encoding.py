from __future__ import annotations

import os
from pathlib import Path

import pytest
from kazma_core.safety.file_preflight import file_refusal
from kazma_core.tools.file_write import configure_workspace

from tests._tool_answer import answer
from tests.test_file_tools import _allow_tmp_workspace  # noqa: F401


def _tools(folder: Path):
    configure_workspace(workspace=str(folder))
    from kazma_core.agent.tool_builtins.filesystem import register_filesystem_tools
    from kazma_core.agent.tool_registry import LocalToolRegistry

    registry = LocalToolRegistry(include_builtins=False)
    register_filesystem_tools(registry)
    return registry._tools["file_read"].func, registry._tools["file_write"].func


@pytest.mark.asyncio
async def test_the_named_encoding_is_what_is_read_and_written(tmp_path: Path) -> None:
    read, write = _tools(tmp_path)
    target = tmp_path / "note.txt"
    assert "Wrote" in await write(str(target), "café\n", encoding="latin-1")
    assert target.read_bytes() == "café\n".replace("\n", os.linesep).encode("latin-1")
    text = await read(str(target), encoding="latin-1")
    assert "café" in text and "not UTF-8" not in text and "not UTF-8" in await read(str(target))


@pytest.mark.asyncio
async def test_a_refusal_leaves_the_existing_file_unchanged(tmp_path: Path) -> None:
    read, write = _tools(tmp_path)
    target = tmp_path / "note.txt"
    target.write_bytes(b"hello\n")
    outside = await answer(write(str(tmp_path / ".." / ".." / "escaped.txt"), "héllo", encoding="no-such-encoding"))
    refused = await answer(write(str(target), "héllo\n", encoding="ascii"))
    assert "Safety" in outside and "not an encoding" not in outside
    assert "cannot be written" in refused
    for name in ("no-such-encoding", "hex", "a\0b", "idna", "UTF-7", "unicode_escape", "undefined"):
        assert "not an encoding" in await read(str(target), encoding=name)
        assert "not an encoding" in await answer(write(str(target), "hello\n", encoding=name))
        assert file_refusal("file_write", {"path": str(target), "content": "x", "encoding": name}).startswith(name + " is not an")
    for name in ("", None, "UTF8"):
        assert "hello" in await read(str(target), encoding=name)
        assert file_refusal("file_write", {"path": str(target), "content": "é", "encoding": name}) is None
    assert target.read_bytes() == b"hello\n"
    await answer(write(str(tmp_path / "fresh" / "new.txt"), "héllo\n", encoding="ascii"))
    assert not (tmp_path / "fresh").exists()


@pytest.mark.asyncio
async def test_a_utf16_file_keeps_its_line_endings_and_its_fence(tmp_path: Path) -> None:
    from kazma_core.tools.research_files import SAVED_FROM_WEB_FIRST_LINES

    read, write = _tools(tmp_path)
    target = tmp_path / "page.txt"
    for ending in ("\r\n", "\n"):
        target.write_bytes(f"old{ending}text{ending}".encode("utf-16"))
        await write(str(target), f"{SAVED_FROM_WEB_FIRST_LINES[0]}\nمرحبا\n", encoding="utf-16")
        assert target.read_bytes().decode("utf-16").endswith(f"{ending}مرحبا{ending}")
    target.write_text(f"{SAVED_FROM_WEB_FIRST_LINES[0]}\nhello\n", encoding="utf-8")
    fenced = await read(str(target))
    target.write_text(f"{SAVED_FROM_WEB_FIRST_LINES[0]}\nhello\n", encoding="utf-16")
    fence = fenced.split(SAVED_FROM_WEB_FIRST_LINES[0])[0][:20]
    assert fence and (await read(str(target), encoding="utf-16")).startswith(fence)
