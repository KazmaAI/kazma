"""Native failure answers as the local registry records them."""

from __future__ import annotations

import logging
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_core.agent.tool_refusal import RefusedBeforeEffect
from kazma_core.agent.tool_registry import LocalToolRegistry
from kazma_core.tools.send_message import SendResult
from kazma_skills.native.chat_platform_dispatcher import tools as chat
from kazma_skills.native.environment_bootstrapper import tools as setup
from kazma_skills.native.system_health_monitor import tools as health
from kazma_skills.native.x_publisher import tools as x


async def _check(monkeypatch, tool, args, uncertain):
    monkeypatch.setattr("kazma_core.swarm.safety.get_safety", lambda: SimpleNamespace(enabled=False))
    registry = LocalToolRegistry()
    registry.register()(tool)
    if uncertain and tool.__module__ == setup.__name__:
        from kazma_core.agent.effect_journal import EffectUncertain, execute_effect
        state = {"thread_id": "install", "created_at": "turn", "tenant_id": "default"}
        async def run(name, params):
            nonlocal result
            result = await registry.execute(name, params)
            return result
        with pytest.raises(EffectUncertain) as caught:
            await execute_effect(SimpleNamespace(execute=run), state, {"name": tool.__name__, "id": "1"}, args)
        from kazma_core.agent.unknown_outcome import unknown_outcome_answer
        error = caught.value
        assert error.reason and error.reason == result["content"]
        assert error.reason.rstrip(".") in unknown_outcome_answer(error.tool, args, error.kind, reason=error.reason)
    else:
        result = await registry.execute(tool.__name__, args)
    assert result["is_error"] is True, result
    assert result["content"].startswith("Error:"), result
    assert result.get("effect_uncertain", False) is uncertain, result
    return result["content"]


@pytest.mark.parametrize(("tool", "args"), [
    (chat.dispatch_notification, dict(channel="telegram", recipient_id="telegram:5", text="hi")),
    (chat.send_approval_request, dict(title="Ready?")),
    (chat.send_message, dict(target_id="telegram:5", text="hi")),
])
@pytest.mark.parametrize("case", ["timeout", "refusal", "not_sent", "partial", "unknown"])
async def test_send_failure(monkeypatch, tool, args, case):
    monkeypatch.setattr("kazma_core.tools.send_message.get_current_delivery_target", lambda: "telegram:5")
    send = AsyncMock()
    if case == "timeout":
        send.side_effect = TimeoutError("lost receipt")
    elif case == "refusal":
        send.side_effect = RefusedBeforeEffect("Error: no destination")
    elif case == "not_sent":
        send.return_value = SendResult.refused("no backend")
    else:
        send.return_value = SendResult(f"Error: [{case}] lost receipt")
    monkeypatch.setattr(chat, "_core_send_message", send)
    await _check(monkeypatch, tool, args, case in ("timeout", "partial", "unknown"))
    send.assert_awaited_once()


@pytest.mark.parametrize("tool", [setup.install_python_packages, setup.install_npm_packages])
@pytest.mark.parametrize("case", [
    "exit", "timeout", "lost", "refusal", "missing", "denied", "folder", 267, 216, 4551, 1260, 740, "long", "late", "early", "success", "bad", "option", "masked",
])
async def test_install_failure(monkeypatch, tmp_path, tool, case, caplog):
    monkeypatch.setattr("kazma_core.safety.call_preflight.call_refusal", AsyncMock(return_value=None))
    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(setup, "_get_workspace", lambda: tmp_path)
    monkeypatch.setattr("kazma_core.safety.install_edits.refuse_install_path", Mock())
    monkeypatch.setattr("kazma_core.safety.install_edits.refuse_reached_install", Mock())
    monkeypatch.setattr("kazma_core.uv_cli.find_uv", lambda: None)
    monkeypatch.setattr("kazma_core.host_programs.shutil.which", lambda name: str(tmp_path / "npm") if name == "npm" else None)
    monkeypatch.setattr("kazma_core.security.low_integrity.low_command", lambda cmd, **kw: cmd)
    runner = AsyncMock(return_value=SimpleNamespace(returncode=1, stdout="checking demo", stderr="install failed"))
    address = "https://onlytoken@host/demo"
    if case in ("bad", "option", "masked"):
        runner.side_effect = OSError("cannot start " + address)
        monkeypatch.setattr(setup, "run_off_loop", runner)
        with pytest.raises(RefusedBeforeEffect) as caught:
            await tool([{"bad": address + ";", "option": "--url=" + address, "masked": address}[case]])
        assert "onlytoken" not in str(caught.value)
        assert {"bad": "Invalid", "option": "option", "masked": "cannot start"}[case] in str(caught.value)
        if case == "masked":
            assert caught.value.__suppress_context__ and caught.value.__cause__ is None
        return
    if case == "success":
        runner.return_value.returncode = 0
    elif isinstance(case, int):
        runner.side_effect = OSError(0, "Windows blocked launch", None, case)
        runner.side_effect.winerror = case
    elif case == "long":
        runner.return_value.stderr = "failed https://onlytoken@host password=hidden123 " + "a" * 6500
        runner.return_value.stdout = "b" * 6500 + " https://bob:private123@host api_key=secret456 end"
    else:
        runner.side_effect = {
            "exit": None, "timeout": subprocess.TimeoutExpired(["private-command", address], 90),
            "late": PermissionError("lost child"), "early": OSError("cannot launch"),
            "lost": OSError("Could not verify child job termination"),
            "refusal": RefusedBeforeEffect("Error: blocked"), "missing": FileNotFoundError("missing runner"),
            "denied": PermissionError("access denied"), "folder": NotADirectoryError("missing workspace"),
        }[case]
    async def run(*args, on_started=None, **kw):
        if on_started and case in ("late", "lost", "timeout", "exit", "long", "success"):
            on_started(None, None, ())
        return await runner(*args, **kw)
    monkeypatch.setattr(setup, "run_off_loop", run)
    if case == "success":
        answer = await tool([address])
        assert "Successfully" in answer and "onlytoken" not in answer
        return
    with caplog.at_level(logging.INFO, logger="kazma_core.agent.tool_registry"):
        content = await _check(monkeypatch, tool, {"packages": ["demo"]}, case in ("timeout", "lost", "late"))
    runner.assert_awaited_once()
    if case == "timeout":
        for message in (content, caplog.text):
            assert "onlytoken" not in message and "private-command" not in message
            assert "TimeoutExpired" in message and "stopped after 90 seconds" in message
        assert "stopped after 90 seconds" in content and "Some packages may be installed." in content
    elif case == "lost":
        assert "Could not confirm" in content and "OSError" in content
        ref = content.split("ref: ")[1][:8]
        assert f"ref={ref}" in caplog.text and "Could not verify child job termination" in caplog.text
    elif case == "refusal":
        assert "blocked" in content
    elif case == "long":
        assert len(content) < 12300 and "failed https" in content and content.endswith("end")
        assert "TRUNCATED" in content
        for private in ("onlytoken", "hidden123", "private123", "secret456"):
            assert private not in content and private not in caplog.text
    elif case == "exit":
        assert "failed with a known, repeatable effect" in caplog.text
        assert content.index("install failed") < content.index("checking demo")
        assert "checking demo" in content
        assert "install failed" in content
        assert "Exit code 1" in content
        assert "Some packages may be installed." in content
    elif case not in ("refusal", "lost", "late"):
        assert "Could not start" in content
        assert (runner.side_effect.strerror or str(runner.side_effect)) in content


@pytest.mark.parametrize(("tool", "target"), [
    (health.get_system_stats, "psutil.cpu_count"),
    (health.list_active_processes, "psutil.Process"),
    (health.read_system_logs, "kazma_skills.native.system_health_monitor.tools._tail_lines"),
    (x.x_status, "kazma_skills.native.x_publisher.tools.get_x_config"),
])
async def test_read_failure(monkeypatch, tool, target):
    monkeypatch.setattr("kazma_core.paths.log_file", lambda: Mock(is_file=lambda: True))
    failed = Mock(side_effect=OSError("unavailable"))
    monkeypatch.setattr(target, failed)
    await _check(monkeypatch, tool, {}, False)
    failed.assert_called_once()


@pytest.mark.parametrize("reason", [
    "X usage could not be verified; work is held.",
    "X AI limits are invalid; review Settings before drafting.",
])
async def test_x_budget_reason(monkeypatch, reason):
    from kazma_core.x_api.ai_budget import XBudgetUnavailable

    monkeypatch.setattr(x, "get_x_config", Mock(side_effect=XBudgetUnavailable(reason)))
    assert reason in await _check(monkeypatch, x.x_status, {}, False)


async def test_workspace_refusal(monkeypatch):
    reason = "Ask the admin to choose the folder again"
    monkeypatch.setattr(health, "_get_workspace", Mock(side_effect=RefusedBeforeEffect(reason)))
    assert reason in await _check(monkeypatch, health.get_system_stats, {}, False)


@pytest.mark.parametrize("error", [
    "internal_error", "fatal_error", "request_timeout", "service_unavailable", "invalid_auth", 42, None, "", " ", {}, {"ok": False},
])
async def test_slack_delivery(monkeypatch, error):
    from kazma_gateway import send_report
    from kazma_gateway.adapters import slack

    adapter = slack.SlackAdapter(bot_token="fake", app_token="fake")
    monkeypatch.setattr(slack, "spawn_background", lambda coro, **kw: coro.close())
    response = Mock(status_code=200)
    response.json.return_value = error if isinstance(error, dict) else {"ok": False, "error": error}
    adapter._http = SimpleNamespace(post=AsyncMock(return_value=response))

    async def deliver(target_id, text, backend):
        outbound = SimpleNamespace(target_id=target_id, text=text, context_metadata={}, attachments=[])
        with send_report.reporting() as report:
            return report.result(await adapter.send(outbound), target_id, text)

    monkeypatch.setattr(chat, "_core_send_message", deliver)
    args = dict(target_id="slack:C5", text="hi", backend="slack")
    await _check(monkeypatch, chat.send_message, args, error != "invalid_auth")
    adapter._http.post.assert_awaited_once()


@pytest.mark.parametrize("code", ["tool_off", "identity_unavailable", "npm_" + "a" * 36])
async def test_x_log(monkeypatch, code):
    payload = {"outcome": "not_sent", "error": "private words", "text": "private post", "code": code}
    monkeypatch.setattr(x, "publish_x_post", AsyncMock(return_value=(False, payload)))
    with pytest.raises(RefusedBeforeEffect) as caught:
        await x.x_post("private post")
    assert "private words" in caught.value.content()
    # The registry logs the first line of str(exc), and returns exc.content().
    preview = str(caught.value).splitlines()[0]
    assert "not_sent" in preview and "private" not in preview
    assert (code in preview) == (not code.startswith("npm_"))
