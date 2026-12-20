from __future__ import annotations

import pytest

from kazma_core.safety.call_preflight import call_refusal
from kazma_core.tools import code_exec


@pytest.mark.asyncio
@pytest.mark.parametrize("tool,args", [
    ("document_import", {"path": "missing-b6.pdf"}),
    ("convert_document", {"file_path": "exam.pdf", "target_format": "PDF"}),
    ("convert_document", {"file_path": "missing-b6.docx", "target_format": "pdf"}),
    ("mcp__filesystem__read_file", {"path": "missing-b6.pdf"}),
    ("python_exec", {"code": r"import fitz; fitz.open(r'G:\attachments\exam.pdf')"}),
    ("python_exec", {"code": "import os; print(list(os.walk('/mnt/data')))"}),
])
async def test_bad_step_gets_no_card(tool, args, monkeypatch):
    monkeypatch.setattr(code_exec, "use_docker_jail", lambda: True)
    assert await call_refusal(tool, args, user_text="reduce this pdf")


@pytest.mark.asyncio
async def test_sandbox_calculation_still_runs(monkeypatch):
    monkeypatch.setattr(code_exec, "use_docker_jail", lambda: True)
    assert not await call_refusal("python_exec", {"code": "print('/mnt/data')"})
    assert "host files" in code_exec.PYTHON_EXEC_DESCRIPTION
    note = "This runs in Docker after Approve (no network)."
    assert "شبكة" in code_exec.localize_jail_note(note, "ar")
    assert code_exec.localize_jail_note(note, "en") == note
