"""Native tool errors must survive the local registry as failures."""

from __future__ import annotations

import ast
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_core.agent.tool_refusal import RefusedBeforeEffect
from kazma_core.agent.tool_registry import LocalToolRegistry
from kazma_core.cron.scheduler import CronLimitError
from kazma_core.cron.timing import TimingError
from kazma_core.db.sqlite_session import write_transaction
from kazma_core.safety import side_effects
from kazma_core.spaces.identity import IdentityUnavailable
from kazma_skills.native.task_scheduler_cron import tools as cron
from kazma_skills.native.visual_interpreter_generator import tools as visual


def _bad_answers(source):
    tree = ast.parse(source)
    logged = {
        arg for call in ast.walk(tree) if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name)
        and call.func.value.id == "logger"
        for arg in (*call.args, *(kw.value for kw in call.keywords))
    }
    logged.update(part for arg in list(logged) if isinstance(arg, ast.JoinedStr) for part in arg.values)
    return sorted({node.lineno for node in ast.walk(tree) if isinstance(node, ast.Constant)
                   and isinstance(node.value, str) and node.value.startswith("Error ") and node not in logged})


def test_native_error_prefix():
    for planted in ('message = "Error doing work"', 'MESSAGE = "Error doing work"',
                    'answer = lambda: "Error doing work"', 'answer = ("Error "\n "doing work")',
                    'try: work()\nexcept Exception: message = f"Error doing {work}"'):
        assert _bad_answers(planted), planted
    assert not _bad_answers('logger.error("Error doing work")')
    assert _bad_answers('def planted():\n    return f"Error doing {work}"') == [2]
    root = Path(__file__).resolve().parents[1] / "kazma-skills/kazma_skills/native"
    files = sorted(root.rglob("*.py"))
    assert any(p.name != "tools.py" for p in files)
    assert not {str(p.relative_to(root)): lines for p in files
                if (lines := _bad_answers(p.read_text(encoding="utf-8")))}


async def _check(monkeypatch, tool, args, uncertain, success=False):
    monkeypatch.setattr("kazma_core.swarm.safety.get_safety", lambda: SimpleNamespace(enabled=False))
    registry = LocalToolRegistry(include_builtins=False)
    registry.register()(tool)
    result = await registry.execute(tool.__name__, args)
    if success:
        assert not result["is_error"] and not result.get("effect_uncertain"), result
        return result["content"]
    assert result["is_error"] is True, result
    assert result["content"].startswith("Error:"), result
    assert result.get("effect_uncertain", False) is uncertain, result
    return result["content"]


_CONTEXT = {"context": RuntimeError, "os": OSError, "value": ValueError, "sqlite": sqlite3.Error, "other": KeyError}
_STORE = ["locked", "readonly", "full", "closed", "commit", "after"]
_COMMON = ["timeout", "refused", *_CONTEXT]
_BOOK = {"timing": "1h", "prompt": "tea"}


@pytest.mark.parametrize(("tool", "args", "method", "case"), [
    *[(cron.schedule_task, _BOOK, "schedule", c)
      for c in [*_COMMON, *_STORE, "identity", "invalid_request", "invalid_timing", "tenant_job_limit"]],
    *[(cron.list_scheduled, {}, "list_jobs", c) for c in _COMMON],
    *[(cron.edit_scheduled, {"job_id": "demo", "prompt": "tea"}, "reschedule", c)
      for c in [*_COMMON, *_STORE, "error", "not_yours", "edit_pending"]],
    *[(cron.cancel_scheduled, {"job_id": "demo"}, "cancel", c)
      for c in [*_COMMON, *_STORE, "not_found", "cancel_pending"]],
])
async def test_schedule_failure(monkeypatch, tool, args, method, case):
    data = {"status": case, "job_id": "demo"}
    call = AsyncMock(return_value=data)
    scheduler = SimpleNamespace(**{method: call})
    monkeypatch.setattr("kazma_core.cron.scheduler.get_cron_scheduler", lambda: scheduler)
    monkeypatch.setattr("kazma_core.tools.send_message.resolve_delivery_target", lambda: "telegram:5")
    monkeypatch.setattr(cron, "_refused", AsyncMock(return_value=None))
    context = Mock(return_value=dict(tenant=None, thread="t", zone=None, zone_name="UTC", actor="a", source="chat"))
    monkeypatch.setattr(cron, "_context", context)
    if case == "commit":
        db = AsyncMock(in_transaction=False)
        db.commit.side_effect = sqlite3.OperationalError("private commit failed")

        async def write(*args, **kwargs):
            async with write_transaction(db):
                await db.execute("fake change")

        call.side_effect = write
    elif case in _CONTEXT:
        monkeypatch.setattr("kazma_core.errors.verbose_errors", lambda: True)
        context.side_effect = _CONTEXT[case]("private context")
    elif case == "invalid_request":
        args = dict(args, kind="odd")
    elif case == "after":
        monkeypatch.setattr(cron, "_out", Mock(side_effect=sqlite3.Error("private after write")))
        data["status"] = {"schedule": "scheduled", "cancel": "cancelled", "reschedule": "rescheduled"}[method]
    else:
        call.side_effect = {
            "timeout": TimeoutError("private lost receipt"), "refused": RefusedBeforeEffect("Error: blocked"),
            "identity": IdentityUnavailable("private identity"), "closed": RuntimeError("CronStore DB not initialized"),
            "invalid_timing": TimingError("in the past"),
            "tenant_job_limit": CronLimitError("at capacity", code="tenant_job_limit", limit=1),
            "locked": sqlite3.OperationalError("database is locked"),
            "readonly": sqlite3.OperationalError("attempt to write a readonly database"),
            "full": sqlite3.OperationalError("database or disk is full"),
        }.get(case)
    pending = case.endswith("_pending")
    unknown = case == "after" or (case == "timeout" and method != "list_jobs")
    content = await _check(monkeypatch, tool, args, unknown, pending)
    if case in _CONTEXT or case == "invalid_request":
        call.assert_not_awaited()
        if case in _CONTEXT:
            context.assert_called_once()
    else:
        call.assert_awaited_once()
    if case == "commit":
        db.rollback.assert_awaited_once()
    if case == "refused":
        assert content == "Error: blocked"
    elif pending:
        assert json.loads(content) == data
    elif case in ("error", "not_found", "not_yours", "invalid_request", "invalid_timing", "tenant_job_limit"):
        verb = {"schedule": "scheduled", "cancel": "cancelled", "reschedule": "changed"}[method]
        title, payload = content.split("\n", 1)
        assert title == f"Error: The job was not {verb} ({case})."
        detail = json.loads(payload)
        assert detail["code" if method == "schedule" else "status"] == case
        if case == "tenant_job_limit":
            assert detail["limit"] == 1 and detail["ok"] is False
    else:
        assert "private" not in content and "ref:" in content, content


@pytest.mark.parametrize("minutes", ["bad", float("inf"), float("nan"), 1.5, -1, True, None])
async def test_bad_catchup(monkeypatch, minutes):
    scheduler = AsyncMock()
    monkeypatch.setattr("kazma_core.cron.scheduler.get_cron_scheduler", lambda: scheduler)
    monkeypatch.setattr("kazma_core.tools.send_message.resolve_delivery_target", lambda: "telegram:5")
    monkeypatch.setattr(cron, "_refused", AsyncMock(return_value=None))
    monkeypatch.setattr(cron, "_context", Mock(side_effect=AssertionError("too late")))
    if minutes is None:  # The registry drops null for defaulted arguments.
        with pytest.raises(RefusedBeforeEffect) as raised:
            await cron.schedule_task(**_BOOK, catchup_minutes=None)
        content = raised.value.content()
    else:
        content = await _check(monkeypatch, cron.schedule_task, dict(_BOOK, catchup_minutes=minutes), False)
    assert "catchup_minutes" in content and "whole number" in content
    assert "0 or more" in content and "0 for the default" in content
    scheduler.schedule.assert_not_awaited()


@pytest.mark.parametrize("minutes,expected", [(0, None), (1, 1), (30, 30)])
async def test_catchup_default_and_positive_minutes(monkeypatch, minutes, expected):
    scheduler = AsyncMock()
    scheduler.schedule.return_value = {"status": "scheduled", "job_id": "demo"}
    monkeypatch.setattr("kazma_core.cron.scheduler.get_cron_scheduler", lambda: scheduler)
    monkeypatch.setattr("kazma_core.tools.send_message.resolve_delivery_target", lambda: "telegram:5")
    monkeypatch.setattr(cron, "_refused", AsyncMock(return_value=None))
    context = dict(tenant=None, thread="t", zone=None, zone_name="UTC", actor="a", source="chat")
    monkeypatch.setattr(cron, "_context", lambda: context)
    await _check(monkeypatch, cron.schedule_task, dict(_BOOK, catchup_minutes=minutes), False, success=True)
    scheduler.schedule.assert_awaited_once()
    assert scheduler.schedule.await_args.kwargs["catchup_minutes"] == expected


@pytest.mark.parametrize("case", ["error", "refused"])
async def test_analysis_failure(monkeypatch, case):
    analyze = AsyncMock(side_effect=RuntimeError("private") if case == "error" else RefusedBeforeEffect("Error: blocked"))
    monkeypatch.setattr(visual, "analyze_image", analyze)
    content = await _check(monkeypatch, visual.analyze_local_image, {"path": "https://example.invalid/a.png"}, False)
    analyze.assert_awaited_once()
    assert "private" not in content
    if case == "refused":
        assert content == "Error: blocked"


@pytest.mark.parametrize("profile", ["native", "mutating"])
@pytest.mark.parametrize("case", ["empty", "timeout", "returned", "refused", "long", "backend", "space"])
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
    elif case == "backend":
        generate.return_value = "Error: Could not initialise image backend"
    elif case == "space":
        generate.return_value = "Error: This space's files have reached their limit"
    monkeypatch.setattr(visual, "generate_image", generate)
    args = {"prompt": " " if case == "empty" else "demo"}
    content = await _check(monkeypatch, visual.generate_ui_mockup, args, changing and case in ("timeout", "returned"))
    if case in ("returned", "long", "backend", "space"):
        assert content == generate.return_value
    if case == "empty":
        generate.assert_not_awaited()
    else:
        generate.assert_awaited_once()
    if case == "refused":
        assert content == "Error: blocked"
