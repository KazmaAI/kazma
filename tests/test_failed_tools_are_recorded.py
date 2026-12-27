"""Native tool errors must survive the local registry as failures."""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_core.agent.tool_refusal import RefusedBeforeEffect
from kazma_core.agent.tool_registry import LocalToolRegistry
from kazma_core.safety import side_effects
from kazma_skills.native.task_scheduler_cron import tools as cron
from kazma_skills.native.visual_interpreter_generator import tools as visual


def _bad_answers(source):
    return sorted({
        part.lineno
        for node in ast.walk(ast.parse(source))
        if isinstance(node, (ast.Return, ast.Raise))
        for part in ast.walk(node)
        if isinstance(part, ast.Constant) and isinstance(part.value, str)
        and part.value.startswith("Error ")
    })


def test_native_error_prefix():
    assert _bad_answers('def planted():\n    return f"Error doing {work}"') == [2]
    root = Path(__file__).resolve().parents[1] / "kazma-skills/kazma_skills/native"
    files = sorted(root.rglob("tools.py"))
    assert files
    assert not {str(p.relative_to(root)): lines for p in files
                if (lines := _bad_answers(p.read_text(encoding="utf-8")))}


async def _check(monkeypatch, tool, args, uncertain):
    monkeypatch.setattr("kazma_core.swarm.safety.get_safety", lambda: SimpleNamespace(enabled=False))
    registry = LocalToolRegistry(include_builtins=False)
    registry.register()(tool)
    result = await registry.execute(tool.__name__, args)
    assert result["is_error"] is True, result
    assert result["content"].startswith("Error:"), result
    assert result.get("effect_uncertain", False) is uncertain, result
    return result["content"]


@pytest.mark.parametrize(("tool", "args", "method"), [
    (cron.schedule_task, {"timing": "1h", "prompt": "tea"}, "schedule"),
    (cron.list_scheduled, {}, "list_jobs"),
    (cron.edit_scheduled, {"job_id": "demo", "prompt": "tea"}, "reschedule"),
    (cron.cancel_scheduled, {"job_id": "demo"}, "cancel"),
])
@pytest.mark.parametrize("case", ["timeout", "refused", "context"])
async def test_schedule_failure(monkeypatch, tool, args, method, case):
    call = AsyncMock(side_effect=RefusedBeforeEffect("Error: blocked") if case == "refused"
                     else TimeoutError("lost receipt"))
    scheduler = SimpleNamespace(**{method: call})
    monkeypatch.setattr("kazma_core.cron.scheduler.get_cron_scheduler", lambda: scheduler)
    monkeypatch.setattr("kazma_core.tools.send_message.resolve_delivery_target", lambda: "telegram:5")
    monkeypatch.setattr(cron, "_refused", AsyncMock(return_value=None))
    context = Mock(return_value=dict(tenant=None, thread="t", zone=None, zone_name="UTC", actor="a", source="chat"))
    if case == "context":
        context.side_effect = RuntimeError("no context")
    monkeypatch.setattr(cron, "_context", context)
    content = await _check(monkeypatch, tool, args, case == "timeout" and method != "list_jobs")
    if case == "context":
        context.assert_called_once()
        call.assert_not_awaited()
    else:
        call.assert_awaited_once()
    if case == "refused":
        assert content == "Error: blocked"


async def test_analysis_failure(monkeypatch):
    analyze = AsyncMock(side_effect=RuntimeError("unavailable"))
    monkeypatch.setattr(visual, "analyze_image", analyze)
    await _check(monkeypatch, visual.analyze_local_image, {"path": "https://example.invalid/a.png"}, False)
    analyze.assert_awaited_once()


@pytest.mark.parametrize("profile", ["native", "mutating"])
@pytest.mark.parametrize("case", ["empty", "timeout", "returned", "refused", "long"])
async def test_mockup_failure(monkeypatch, case, profile):
    # The write tier defaults to EffectKind.NONE here. Exercise the mutating
    # path too, where swallowing a refusal would end the turn.
    if profile == "mutating":
        monkeypatch.setattr(side_effects, "is_read_only", lambda name: False)
    changing = not side_effects.is_read_only("generate_ui_mockup")
    generate = AsyncMock(return_value="Error: Image generation request timed out.")
    if case == "timeout":
        generate.side_effect = TimeoutError("lost receipt")
    elif case == "refused":
        generate.side_effect = RefusedBeforeEffect("Error: blocked")
    elif case == "long":
        generate.return_value = "Error: Prompt too long (50000 chars)."
    monkeypatch.setattr(visual, "generate_image", generate)
    args = {"prompt": " " if case == "empty" else "demo"}
    content = await _check(monkeypatch, visual.generate_ui_mockup, args, changing and case in ("timeout", "returned"))
    if case in ("returned", "long"):
        assert content == generate.return_value
    if case == "empty":
        generate.assert_not_awaited()
    else:
        generate.assert_awaited_once()
    if case == "refused":
        assert content == "Error: blocked"


@pytest.mark.parametrize(("tool", "method", "args", "status"), [
    (cron.cancel_scheduled, "cancel", {"job_id": "demo"}, "not_found"),
    (cron.edit_scheduled, "reschedule", {"job_id": "demo", "timing": "bad"}, "error"),
])
async def test_job_refused(monkeypatch, tool, method, args, status):
    call = AsyncMock(return_value={"status": status, "job_id": "demo"})
    monkeypatch.setattr("kazma_core.cron.scheduler.get_cron_scheduler", lambda: SimpleNamespace(**{method: call}))
    monkeypatch.setattr(cron, "_refused", AsyncMock(return_value=None))
    monkeypatch.setattr(cron, "_context", lambda: dict(tenant=None, zone=None, zone_name="UTC", actor="a", source="chat"))
    assert status in await _check(monkeypatch, tool, args, False)
    call.assert_awaited_once()
