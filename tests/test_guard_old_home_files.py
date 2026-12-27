"""A home shared by installs cannot identify which guard owns live state."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.fixture
def guard(tmp_path, monkeypatch):
    for key in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(key, str(tmp_path))
    monkeypatch.setenv("KAZMA_USER_HOME", str(tmp_path / "install" / ".kazma"))
    for key in ("STATE", "PAUSE_FILE", "RELOAD_FILE", "BOOT_STATUS", "LOG"):
        monkeypatch.delenv("KAZMA_GUARD_" + key, raising=False)
    (tmp_path / ".kazma").mkdir()
    path = Path(__file__).resolve().parents[1] / "scripts/service/kazma_guard.py"
    spec = importlib.util.spec_from_file_location("guard_old_home", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_resume_stays_resumed(guard):
    old = guard._legacy_home() / "guard.paused"
    old.write_bytes(b'{"reason":"old"}')
    guard.write_pause("local", 0)
    assert guard.read_pause()["reason"] == "local"
    assert guard._cmd_resume() == 0
    assert guard.read_pause() is None
    assert old.read_bytes() == b'{"reason":"old"}'


def test_foreign_pid_never_checked(guard, monkeypatch):
    old = guard._legacy_home() / "guard.state.json"
    old.write_bytes(b'{"child_pid":1234567}')
    alive = Mock(return_value=False)
    monkeypatch.setattr(guard, "_pid_alive", alive)
    guard.reap_orphan(Mock())
    alive.assert_not_called()
    assert guard._read_state() == {}
    assert old.read_bytes() == b'{"child_pid":1234567}'


@pytest.mark.parametrize("name", ["guard.reload", "boot_status.json", "guard.state.lock", "unknown"])
def test_no_live_import(guard, name):
    old = guard._legacy_home() / name
    old.write_bytes(b"old")
    assert not guard._guard_file(name).exists()
    assert old.read_bytes() == b"old"


def test_log_history_preserves_local_writes(guard):
    old = guard._legacy_home() / "guard.log"
    old.write_bytes(b"history")
    assert guard._default_log_path().read_bytes() == b"history"
    guard._default_log_path().write_bytes(b"local")
    assert guard._default_log_path().read_bytes() == b"local"
    assert old.read_bytes() == b"history"


def test_old_pause_warning_once_per_start(guard):
    old = guard._legacy_home() / "guard.paused"
    old.write_bytes(b"{}")
    for _ in range(2):
        fake = Mock(_stop=True, cmd=["fake"])
        assert guard.Guard.run(fake) == 0
        guard.read_pause()
        guard.read_pause()
        events = [call.args[1] for call in fake.log.call_args_list]
        assert events.count("guard.legacy_pause_ignored") == 1


def test_unavailable_home(guard, monkeypatch):
    monkeypatch.setattr(guard, "_legacy_home", Mock(side_effect=PermissionError))
    assert guard._default_log_path().parent == guard._kazma_home()
    assert guard.Guard.run(Mock(_stop=True, cmd=["fake"])) == 0
    assert guard.read_pause() is None
