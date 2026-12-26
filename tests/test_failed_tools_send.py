"""Native failure answers as the local registry records them."""

from __future__ import annotations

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
@pytest.mark.parametrize("case", ["exit", "timeout", "refusal", "missing"])
async def test_install_failure(monkeypatch, tmp_path, tool, case):
    monkeypatch.setattr("kazma_core.safety.call_preflight.call_refusal", AsyncMock(return_value=None))
    monkeypatch.setattr(setup, "_get_workspace", lambda: tmp_path)
    monkeypatch.setattr("kazma_core.safety.install_edits.refuse_install_path", Mock())
    monkeypatch.setattr("kazma_core.safety.install_edits.refuse_reached_install", Mock())
    monkeypatch.setattr("kazma_core.uv_cli.find_uv", lambda: None)
    monkeypatch.setattr("kazma_core.host_programs.shutil.which", lambda name: str(tmp_path / "npm") if name == "npm" else None)
    monkeypatch.setattr("kazma_core.security.low_integrity.low_command", lambda cmd, **kw: cmd)
    runner = AsyncMock(return_value=SimpleNamespace(returncode=1, stdout="checking demo", stderr="install failed"))
    runner.side_effect = {
        "exit": None, "timeout": TimeoutError("interrupted"),
        "refusal": RefusedBeforeEffect("Error: blocked"), "missing": FileNotFoundError("missing runner"),
    }[case]
    monkeypatch.setattr(setup, "run_off_loop", runner)
    content = await _check(monkeypatch, tool, {"packages": ["demo"]}, case == "timeout")
    runner.assert_awaited_once()
    if case == "exit":
        assert "checking demo" in content
        assert "install failed" in content
        assert "Exit code 1" in content
        assert "Some packages may be installed." in content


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
