from __future__ import annotations

import json
import logging
import re
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
_MAKE = 'python -c "import secrets; print(secrets.token_hex(32))"'


def test_the_vault_asks_for_a_long_random_secret(monkeypatch, caplog, tmp_path):
    from kazma_core.security.vault import SecretVault
    from kazma_ui.app import _ensure_generated_secrets

    monkeypatch.setenv("KAZMA_SECRET", "already-set")
    monkeypatch.delenv("KAZMA_VAULT_KEY", raising=False)
    monkeypatch.setenv("KAZMA_PRODUCTION", "1")
    with caplog.at_level(logging.ERROR, logger="kazma_ui.app"):
        with pytest.raises(RuntimeError) as caught:
            _ensure_generated_secrets()
    said = str(caught.value) + caplog.text
    assert "Fernet" not in said and _MAKE in str(caught.value) and _MAKE in caplog.text
    with pytest.raises(ValueError) as missing:
        SecretVault(db_path=str(tmp_path / "vault.db"))
    assert "Fernet" not in str(missing.value) and _MAKE in str(missing.value)


def test_the_fork_menu_names_the_argument_the_handler_takes():
    from kazma_core.agent.command_catalog import BY_NAME, web_commands

    source = (REPO / "kazma-gateway/kazma_gateway/agent_handler/graph.py").read_text(encoding="utf-8")
    named = re.search(r"The step named by ``/fork (<[^>]+>)``", source)
    assert named
    argument = named.group(1)
    assert BY_NAME["fork"].arguments == argument
    assert next(row["arguments"] for row in web_commands() if row["name"] == "fork") == argument
    guide = (REPO / "docs/docs/guide/cli-reference.md").read_text(encoding="utf-8")
    assert f"/fork {argument}" in guide and "<iter>" not in guide


def test_the_ledger_off_log_names_who_is_refused(monkeypatch, caplog):
    from kazma_core.spaces import daily_limits, identity

    monkeypatch.setattr(daily_limits, "spaces_enforced", lambda: True)
    monkeypatch.setattr(daily_limits, "bound_asker", lambda: "p")
    monkeypatch.setattr(daily_limits, "_ledger_on", lambda: False)
    monkeypatch.setattr(daily_limits, "today_start", lambda: (datetime.now(UTC), "UTC"))
    monkeypatch.setattr(identity, "read_registry",
                        lambda: {"policies": {"p": {"daily_limit": {"tokens": 100, "usd": 0}}}})
    with caplog.at_level(logging.WARNING, logger="kazma_core.spaces.daily_limits"):
        assert daily_limits.verdict()["reason"] == "ledger_off"
    assert "own key" in caplog.text and "outside a turn" in caplog.text
    assert "their turns are refused until it is on" not in caplog.text


def test_update_comments_say_the_lock_is_installed_as_constraints():
    text = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    assert "does not read uv.lock" not in text and text.count("as constraints") >= 2


def _pair(monkeypatch, tmp_path, capsys, state, name):
    from kazma_cli import observer
    from kazma_core.observability import outside_watch

    home = tmp_path / name
    home.mkdir()
    monkeypatch.setenv("KAZMA_USER_HOME", str(home))
    monkeypatch.setenv("KAZMA_OBSERVER_PAIRING_TOKEN", "t" * 40)
    if state is not None:
        (home / "guard.state.json").write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(outside_watch, "pair_with_observer",
                        lambda url, token: {"install": "ab" * 8, "url": url, "path": str(home / "key")})
    monkeypatch.setattr(outside_watch, "push_watch_settings",
                        lambda: {"ok": True, "settings": {"timezone": "UTC"}})
    assert observer.run(["pair", "--url", "https://watch.example"]) == 0
    return capsys.readouterr().out


def test_pairing_with_the_guard_running_and_without(monkeypatch, tmp_path, capsys):
    running = _pair(monkeypatch, tmp_path, capsys, {"heartbeat": time.time(), "outside_watch": {"mode": "auto"}}, "run")
    assert "within a minute" in running and "outside watch is on" in running and "No guard is running" not in running
    quiet = _pair(monkeypatch, tmp_path, capsys, None, "quiet")
    assert "No guard is running" in quiet and "within a minute" not in quiet
    off = _pair(monkeypatch, tmp_path, capsys, {"heartbeat": time.time(), "outside_watch": {"mode": "off"}}, "off")
    assert "outside watch is off" in off and "within a minute" not in off
