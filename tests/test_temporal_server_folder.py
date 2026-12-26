"""Temporal's test server program has one folder for every run on Windows.

Windows Firewall asks once for each program path, and a run's private folder
is a new path.
"""
from __future__ import annotations

import ast
import os
from pathlib import Path

import pytest

from scripts import wt_pytest

ROOT = Path(__file__).resolve().parents[1]


def _starts_without_folder(source: str) -> list[int]:
    """The lines that name a start of the server without calling it with the folder."""
    tree = ast.parse(source)
    good = {
        id(node.func)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        for word in node.keywords
        if word.arg == "download_dest_dir"
        and ast.unparse(word.value) in ("temporal_server_dir()", "wt_pytest.temporal_server_dir()")
    }
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and node.attr.startswith("start_time_skipping") and id(node) not in good
    ]


def test_every_start_names_the_folder() -> None:
    files = [path for folder in ("tests", "scripts") for path in sorted((ROOT / folder).rglob("*.py"))]
    starts = {
        path.relative_to(ROOT).as_posix(): text
        for path in files
        if ".start_time_skipping" in (text := path.read_text(encoding="utf-8"))
    }
    assert "tests/test_swarm_temporal_durable.py" in starts, "this check looks at nothing"
    assert {name: lines for name, text in starts.items() if (lines := _starts_without_folder(text))} == {}


def test_a_start_without_the_folder_is_found() -> None:
    assert _starts_without_folder("E.start_time_skipping()") == [1]
    assert _starts_without_folder("E.start_time_skipping(download_dest_dir=tmp)") == [1]
    assert _starts_without_folder("E.start_time_skipping(download_dest_dir=other_temporal_server_dir())") == [1]
    assert _starts_without_folder("start = E.start_time_skipping\nstart()") == [1]
    assert _starts_without_folder("E.start_time_skipping(download_dest_dir=temporal_server_dir())") == []


@pytest.mark.skipif(os.name != "nt", reason="only Windows Firewall remembers a program by its path")
def test_two_runs_have_their_own_folders_and_one_server_folder(monkeypatch) -> None:
    servers, private = set(), set()
    for _ in range(2):
        with wt_pytest.isolated_env() as env, monkeypatch.context() as run:
            for name in wt_pytest.temp_vars(ROOT):
                run.setenv(name, env[name])
            private.add(env["TEMP"])
            servers.add(wt_pytest.temporal_server_dir())
    assert len(private) == 2 and len(servers) == 1 and not servers & private
    assert Path(servers.pop()).is_dir()
