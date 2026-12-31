"""Tests for scripts/verify_documents.py and scripts/mcp_probe.py."""

from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from kazma_core.documents import style_theme

REPO = Path(__file__).resolve().parents[1]


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, REPO / rel)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_verify_documents_reads_theme_tokens_case_insensitively(tmp_path, monkeypatch):
    src = (REPO / "scripts" / "verify_documents.py").read_text(encoding="utf-8").lower()
    assert "1e3a5f" not in src and "0f172a" not in src
    mod = _load("verify_documents_test", "scripts/verify_documents.py")
    for theme in ({}, {"heading": "#2233AA", "heading_fill": "#4455BB"}):
        for key, value in theme.items():
            monkeypatch.setitem(style_theme.THEME, key, value)
        assert mod.verify_html(tmp_path) is True
        assert mod.verify_xlsx(tmp_path) is True
        assert mod.verify_pptx(tmp_path) is True


def test_mcp_probe_says_it_did_not_test_approval(monkeypatch, capsys):
    responses = [
        {"jsonrpc": "2.0", "id": 1, "result": {"serverInfo": {"name": "kazma-mcp"}}},
        {"jsonrpc": "2.0", "id": 2, "result": {"tools": [
            {"name": "shell_exec", "annotations": {"destructiveHint": True}},
            {"name": "file_read", "annotations": {"readOnlyHint": True}},
        ]}},
    ]
    fake = SimpleNamespace(stdin=io.StringIO(), stderr=io.StringIO("[kazma mcp] ok\n"),
                           stdout=io.StringIO("".join(json.dumps(r) + "\n" for r in responses)),
                           wait=lambda timeout=5: 0, kill=lambda: None)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: fake)
    monkeypatch.setattr(sys, "argv", ["mcp_probe.py", "fake-kazma"])
    _load("mcp_probe_test", "scripts/mcp_probe.py")
    out = capsys.readouterr().out
    assert "will queue" not in out and "danger tools are published" in out
    assert "calls none of them" in out and "does not show" in out and "approval" in out
