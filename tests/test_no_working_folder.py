"""A missing install folder is not replaced by the folder Kazma was started in."""
from __future__ import annotations

import logging
import threading
from unittest.mock import Mock

import pytest


@pytest.fixture(autouse=True)
def _said_again():
    from kazma_cli import update
    from kazma_core.observability import loop_stall
    from kazma_core.system import installer

    said = [module._say_home_unknown for module in (update, loop_stall, installer)]
    for one in said:
        one.cache_clear()
    yield
    for one in said:
        one.cache_clear()


def _no_home() -> None:
    raise RuntimeError("no install")


def _warnings(caplog):
    return [r for r in caplog.records if r.levelname == "WARNING" and "cannot be found out" in r.getMessage()]


def test_a_stall_with_no_install_folder_is_logged(tmp_path, monkeypatch, caplog) -> None:
    monkeypatch.chdir(tmp_path)
    from kazma_core.observability import loop_stall

    monkeypatch.setattr("kazma_core.paths.user_home", _no_home)
    caplog.set_level(logging.INFO)
    assert loop_stall._write_dump(12.5, "one", threading.get_ident()) == "this log"
    loop_stall._write_dump(13.0, "two", None)
    assert not (tmp_path / ".kazma").exists() and "unresponsive for 12.5s" in caplog.text
    assert "in test_a_stall_with_no_install_folder" in caplog.text
    assert len(_warnings(caplog)) == 1 and issubclass(loop_stall._NoInstallHome, OSError)


def test_installed_parts_stay_in_settings_when_the_folder_is_unknown(tmp_path, monkeypatch, caplog) -> None:
    monkeypatch.chdir(tmp_path)
    from kazma_core.system import installer

    monkeypatch.setattr("kazma_core.paths.installed_extras_path", _no_home)
    kept: dict = {}
    monkeypatch.setattr(installer, "get_config_store", lambda: Mock(get=kept.get, set=lambda k, v, **_: kept.update({k: v})))
    installer._record_installed_extra("rag", None)
    installer._record_installed_extra("web", None)
    assert "rag" in kept["system.installed_extras"]
    assert not (tmp_path / ".kazma").exists() and len(_warnings(caplog)) == 1


def test_update_leaves_the_working_folder_alone(tmp_path, monkeypatch, caplog) -> None:
    monkeypatch.chdir(tmp_path)
    planted = tmp_path / ".kazma" / "installed_extras.json"
    planted.parent.mkdir()
    planted.write_text('{"extras": ["neo4j"]}\n', encoding="utf-8")
    from kazma_cli import update as upd

    monkeypatch.setattr("kazma_core.paths.installed_extras_path", _no_home)
    saved: dict = {}
    monkeypatch.setattr(upd, "_settings", lambda *_a, **k: saved.update(extras=k.get("extras")) or {})
    assert upd._recorded_extras_file() == []
    upd.persist_extras(["rag"])
    upd.persist_extras(["web"])
    assert planted.read_text(encoding="utf-8") == '{"extras": ["neo4j"]}\n' and saved["extras"] == ["web"]
    assert len(_warnings(caplog)) == 1
