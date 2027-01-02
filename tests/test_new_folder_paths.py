"""A sibling writer creates the parent while Windows resolves a missing file."""

from __future__ import annotations

import ntpath
import os
from pathlib import Path

import pytest

from kazma_core import store_registry
from kazma_core.workspace.binding import tool_path_or_reason
from kazma_core.workspace.path_grants import path_under_root
from kazma_core.workspace.real_paths import real_path
from kazma_core.workspace.remote_paths import resolve_local_path

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Only Windows checks the extended path prefix.")


@pytest.mark.parametrize("judge", [
    ntpath.realpath, resolve_local_path, real_path, tool_path_or_reason, path_under_root,
    store_registry.is_kazma_install_path, store_registry.is_kazma_store,
    store_registry.is_kazma_config_file, store_registry.is_kazma_secret_file,
])
def test_parent_appears_during_resolution(tmp_path, monkeypatch, judge):
    root = tmp_path.resolve()
    target = root / "new" / "note.txt"
    original = ntpath._getfinalpathname
    errors = []

    def create_during_walk(path):
        try:
            answer = original(path)
        except FileNotFoundError as exc:
            if Path(path) == target:
                errors.append(exc.winerror)
            raise
        if errors and errors[-1] == 3 and Path(path) == root:
            target.parent.mkdir()
        return answer

    monkeypatch.setattr(ntpath, "_getfinalpathname", create_during_walk)
    result = judge(target, root) if judge is path_under_root else judge(target)
    assert errors[0] == 3 and errors[-1] == 2  # path missing, then only file missing
    if judge is ntpath.realpath:
        assert result == "\\\\?\\" + str(target)  # negative control
    elif judge in (resolve_local_path, real_path, tool_path_or_reason):
        assert result == target
    else:
        assert result is (judge is path_under_root)


@pytest.mark.parametrize("suffix", [".", " "])
def test_persistent_prefix_is_never_removed(tmp_path, monkeypatch, suffix):
    target = tmp_path / "note"
    extended = "\\\\?\\" + str(target) + suffix
    original = ntpath.realpath
    calls = []

    def redirected(path, **kwargs):
        if str(path) == str(target):
            calls.append(path)
            return extended
        return original(path, **kwargs)

    monkeypatch.setattr(ntpath, "realpath", redirected)
    with pytest.raises(PermissionError):
        resolve_local_path(target)
    assert calls == [target] * 3
    assert isinstance(tool_path_or_reason(target), str)
    assert not path_under_root(target, tmp_path)
    assert store_registry.is_kazma_install_path(target)
    assert store_registry.is_kazma_store(target)
