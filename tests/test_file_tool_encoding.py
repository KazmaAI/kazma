from __future__ import annotations

import os
from pathlib import Path

import pytest
from kazma_core.tools.file_write import configure_workspace

from tests._tool_answer import answer


class _Allow:
    allowed = True


@pytest.fixture(autouse=True)
def _workspace(monkeypatch, tmp_path):
    from kazma_core.workspace import path_policy

    real = path_policy.check_path_access

    def scoped(path, mode, *args, **kwargs):
        try:
            resolved = Path(str(path)).resolve()
            if resolved == tmp_path or tmp_path in resolved.parents:
                return _Allow()
        except OSError:
            pass
        return real(path, mode, *args, **kwargs)

    monkeypatch.setattr(path_policy, "check_path_access", scoped)
    import kazma_core.tools.file_write as file_write

    monkeypatch.setattr(file_write, "check_path_access", scoped)
    configure_workspace(workspace=str(tmp_path))


def _tools():
    from kazma_core.agent.tool_builtins.filesystem import register_filesystem_tools
    from kazma_core.agent.tool_registry import LocalToolRegistry

    registry = LocalToolRegistry(include_builtins=False)
    register_filesystem_tools(registry)
    return registry._tools["file_read"].func, registry._tools["file_write"].func


@pytest.mark.asyncio
async def test_the_named_encoding_is_what_is_read_and_written(tmp_path: Path) -> None:
    read, write = _tools()
    target = tmp_path / "note.txt"
    assert "Wrote" in await write(str(target), "café\n", encoding="latin-1")
    assert target.read_bytes() == "café\n".replace("\n", os.linesep).encode("latin-1")
    text = await read(str(target), encoding="latin-1")
    assert "café" in text and "not UTF-8" not in text and "not UTF-8" in await read(str(target))


@pytest.mark.asyncio
async def test_a_refusal_leaves_the_existing_file_unchanged(tmp_path: Path) -> None:
    read, write = _tools()
    target = tmp_path / "note.txt"
    target.write_bytes(b"hello\n")
    outside = await answer(write(str(tmp_path / ".." / ".." / "escaped.txt"), "héllo", encoding="no-such-encoding"))
    refused = await answer(write(str(target), "héllo\n", encoding="ascii"))
    assert "Safety" in outside and "does not know" not in outside
    assert "cannot be written" in refused
    for name in ("no-such-encoding", "hex", "a\0b"):  # "hex" is no encoding of text
        assert "does not know" in await read(str(target), encoding=name)
        assert "does not know" in await answer(write(str(target), "hello\n", encoding=name))
    assert "hello" in await read(str(target), encoding="")
    assert target.read_bytes() == b"hello\n"
    await answer(write(str(tmp_path / "fresh" / "new.txt"), "héllo\n", encoding="ascii"))
    assert not (tmp_path / "fresh").exists()
