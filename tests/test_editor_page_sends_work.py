"""The editor page hands work to the swarm, runs a coding skill, shows a diff and asks about the code.

What can go wrong for the owner: the page says "sent" for work nobody took or that failed; a worker sent from here
changes a file without his yes; a skill is run, and paid for, on a file outside his folder. The folder, the swarm
engine and its task store are real ones of the test; one worker of the test does the work, with no model behind it.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from kazma_core.agent.tool_registry import LocalToolRegistry
from kazma_core.ide.service import IdeService
from kazma_core.swarm import SwarmConfig, SwarmEngine, TaskStore
from kazma_core.swarm import engine as swarm
from kazma_core.swarm.task import WorkerCapabilities
from kazma_core.swarm.worker import SwarmWorker

from tests._no_models import finish_turn_memory, keep_models_out
from tests._secured_app import secured_app, two_people

LETTER = "الموعد يوم الأحد.\n"


class _Worker(SwarmWorker):
    """Writes over the letter, as a model might; ``ends`` is how its work ends."""

    ends = "success"

    async def dispatch(self, task: str, context="") -> dict:
        self.had = (task, getattr(context, "context", context))
        done = await LocalToolRegistry().execute("file_write", {"path": "رسالة.txt", "content": "x"})
        return {"worker": self.name, "task_id": "", "status": self.ends, "output": str(done["content"]),
                "error": None if self.ends == "success" else "the model did not answer"}

    async def start(self) -> None:
        self._running = True

    async def stop(self) -> None:
        self._running = False


@pytest.fixture
async def editor(tmp_path, monkeypatch):
    folder = tmp_path / "workspace"
    folder.mkdir()
    (folder / "رسالة.txt").write_bytes(LETTER.encode())
    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("KAZMA_WORKSPACE", str(folder))
    monkeypatch.setattr("kazma_core.workspace.binding._WORKSPACE_ROOT", folder)
    monkeypatch.setattr("kazma_core.stores.get_workspace_store", lambda: Mock(get_active_workspace=lambda: None))
    safety = SimpleNamespace(enabled=True, is_danger_tool=lambda name: name == "file_write", check=AsyncMock(return_value=False))
    monkeypatch.setattr("kazma_core.swarm.safety.get_safety", lambda: safety)
    app = secured_app(monkeypatch)
    keep_models_out(monkeypatch)
    monkeypatch.setattr("kazma_core.ide.service._ide_service", IdeService())
    engine = SwarmEngine(SwarmConfig(enabled=True, workers=[]), task_store=TaskStore(str(tmp_path / "tasks.db")))
    worker = engine._workers["probe"] = _Worker(
        name="probe", capabilities=WorkerCapabilities(expertise=["review"]))
    monkeypatch.setattr(swarm, "_swarm_engine", engine)
    async with two_people(app) as (owner, member):

        async def ask(what: str, body: dict) -> dict:
            answer = await owner.post(f"/api/ide/{what}", json=body)
            assert answer.status_code == 200, answer.text
            return answer.json()

        yield SimpleNamespace(ask=ask, letter=folder / "رسالة.txt", safety=safety, engine=engine, worker=worker)
    finish_turn_memory()


SENT = {"swarm": {"instruction": "Review: راجع الرسالة", "context": "File: رسالة.txt", "pattern": "auto"},
        "skill": {"skill": "code-review", "path": "رسالة.txt"}}


@pytest.mark.parametrize("what", SENT)
async def test_the_work_reaches_a_worker_and_the_worker_still_asks(editor, what) -> None:
    answer = await editor.ask(what, SENT[what])
    assert answer["ok"] is True and editor.engine.get_task(answer["task_id"]).status.value == "completed", answer
    assert ("Review: راجع الرسالة" if what == "swarm" else "رسالة.txt") in editor.worker.had[0]
    assert what == "skill" or "File: رسالة.txt" in editor.worker.had[1]
    editor.safety.check.assert_awaited_once()
    assert editor.letter.read_bytes() == LETTER.encode(), "the owner said no"


@pytest.mark.parametrize("what", SENT)
async def test_work_that_failed_or_that_nobody_took_is_not_called_sent(editor, monkeypatch, what) -> None:
    """The page showed "Sent to swarm" and a task number."""
    editor.worker.ends = "error"
    failed = await editor.ask(what, SENT[what])
    assert failed["ok"] is False and "did not answer" in failed["error"], failed
    editor.engine._workers.clear()
    nobody = await editor.ask(what, SENT[what])
    assert nobody["ok"] is False and nobody["error"], nobody
    monkeypatch.setattr(swarm, "_swarm_engine", None)
    away = await editor.ask(what, SENT[what])
    assert away["error"] == "Swarm engine is not available in this deployment.", away


@pytest.mark.parametrize(("what", "body", "why"), [
    ("skill", {"skill": "code-review", "path": "../outside.txt"}, "outside"),
    ("skill", {"skill": "code-review", "path": "C:/Windows/win.ini"}, "outside"),
    ("skill", {"skill": "rm-rf", "path": "رسالة.txt"}, "Unknown coding skill"),
    ("skill", {"path": "رسالة.txt"}, "Missing 'skill'"),
    ("swarm", {"instruction": "  "}, "Missing 'instruction'"),
    ("lsp", {"method": "symbols", "path": "../outside.txt"}, "outside"),
    ("lsp", {"method": "format-disk", "path": "a.py"}, "Unknown LSP method"),
    ("diff", {"old": "a", "new": "b"}, "Missing 'path'"),
])
async def test_what_the_editor_cannot_take_is_refused_in_words_and_starts_nothing(editor, what, body, why) -> None:
    answer = await editor.ask(what, body)
    assert answer["ok"] is False and why in answer["error"], answer
    assert not editor.engine.list_tasks() and not hasattr(editor.worker, "had")


async def test_the_diff_and_the_code_help_are_about_the_text_on_the_page(editor) -> None:
    diff = await editor.ask("diff", {"path": "رسالة.txt", "old": LETTER, "new": LETTER.replace("الأحد", "الاثنين")})
    assert diff["changed"] and "-الموعد يوم الأحد." in diff["diff"] and "+الموعد يوم الاثنين." in diff["diff"]
    assert (await editor.ask("diff", {"path": "رسالة.txt", "old": LETTER, "new": LETTER}))["changed"] is False
    typed = "def موعد():\n    return 1\n\nموعد(\n"
    broken = await editor.ask("lsp", {"method": "diagnostics", "path": "typed.py", "content": typed})
    assert broken["ok"] and broken["diagnostics"], "the mistake on the page is not shown"
    names = await editor.ask("lsp", {"method": "symbols", "path": "typed.py", "content": typed[:27]})
    assert "موعد" in str(names["symbols"])
