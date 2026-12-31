from __future__ import annotations

import ast
import copy
import inspect
import logging
from dataclasses import replace
from pathlib import Path

import pytest
import yaml
from kazma_core.agent_runner import AgentConfig, load_config
from kazma_core.config_defaults import RETIRED_DEFAULTS
from kazma_core.config_schema import SwarmConfig
from kazma_core.config_store import ConfigStore
from kazma_core.memory import config, health
from kazma_core.settings_restore import BACKUP_MARKER, backup_text, restore
from kazma_core.settings_validation import shipped_values

OLD = {
    "storage.engine": "sqlite",
    "storage.path": "kazma-data/checkpoints.db",
    "storage.vector_dim": 384,
    "ui.title": "Kazma Dashboard",
    "ui.rtl": True,
    "swarm.default_pattern": "dispatch",
    "swarm.auto_route": True,
    "memory.consolidation.skip_llm_in_demo": True,
}
#: What the tests below put in an older kazma.yaml: no code reads these.
REMOVED = {
    **OLD,
    "mcp.ide_server.enabled": True,
    "mcp.ide_server.root": ".",
    "mcp.ide_server.max_file_size": 1048576,
}
REPO = Path(__file__).resolve().parents[1]


def test_unused_settings_are_gone():
    assert not OLD.keys() & shipped_values().keys()
    assert not {"storage_path", "vector_dim"} & vars(AgentConfig()).keys()
    assert not {"default_pattern", "auto_route"} & SwarmConfig.model_fields.keys()
    assert "skip_llm_in_demo" not in config.DEFAULT_MEMORY_CFG["consolidation"]
    for module in (config, health):
        assert "skip_llm_in_demo" not in inspect.getsource(module)
    removed = {e.key: e.old for e in RETIRED_DEFAULTS if e.removed}
    for key, value in OLD.items():
        assert value in removed[key]
    assert "sqlite-vec" in removed["storage.engine"]
    assert "data/kazma.db" in removed["storage.path"]
    assert 1536 in removed["storage.vector_dim"]


def test_legacy_settings_round_trip(tmp_path):
    data = {
        "storage": {"engine": "custom-db", "path": "mine.db", "vector_dim": 768},
        "ui": {"title": "Personal", "rtl": False},
        "swarm": {"default_pattern": "custom", "auto_route": False},
        "memory": {"consolidation": {"skip_llm_in_demo": False}},
    }
    SwarmConfig.model_validate(data["swarm"])
    path = tmp_path / "kazma.yaml"
    raw = yaml.safe_dump(data)
    path.write_text(raw, encoding="utf-8")
    store = ConfigStore(db_path=str(tmp_path / "test.db"), yaml_path=str(path))
    try:
        store.reconcile_from_yaml()
        expected = {key: store.get(key) for key in OLD}
        assert list(expected.values()) == ["custom-db", "mine.db", 768, "Personal", False, "custom", False, False]
        store.batch_set([(k, v, k.split(".")[0]) for k, v in expected.items()])
        store.reconcile_from_yaml()
        backup = backup_text(store, "json")
        path.write_text("{}", encoding="utf-8")
        store.close()
        for key in OLD:
            store.delete(key)
            assert store.get(key) is None
        defaults = yaml.safe_dump({BACKUP_MARKER: 1, "settings": OLD})
        plan = restore(defaults, store, dry_run=True)["plan"]
        assert plan["kept"]["retired_defaults"] == len(OLD)
        preview = restore(backup, store, dry_run=True)
        restore(backup, store, expect=preview["plan"]["digest"])
        assert {key: store.get(key) for key in OLD} == expected
        for key in OLD:
            store.delete(key)
        store.import_yaml(raw)
        assert {key: store.get(key) for key in OLD} == expected
    finally:
        store.close()


def _older(shipped: dict, keys: dict) -> dict:
    """*shipped* as an older kazma.yaml: with *keys* (dotted) in their blocks."""
    data = copy.deepcopy(shipped)
    for key, value in keys.items():
        *blocks, name = key.split(".")
        block = data
        for part in blocks:
            block = block.setdefault(part, {})
        block[name] = value
    return data


def _start(folder: Path, data: dict, monkeypatch) -> tuple:
    """What a start takes from the settings file *data*, and the rows it stores."""
    from kazma_core.mcp_servers_store import _read_yaml_servers
    from kazma_core.memory.backends import pgvector_table
    from kazma_core.swarm.config import SwarmConfig as Swarm

    folder.mkdir()
    path = folder / "kazma.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    monkeypatch.setattr(config, "_read_yaml_memory", lambda: copy.deepcopy(data["memory"]))
    memory = config.read_memory_cfg()
    memory["consolidation"].pop("skip_llm_in_demo", None)  # carried along, never read
    store = ConfigStore(db_path=str(folder / "settings.db"), yaml_path=str(path))
    try:
        for _boot in range(2):
            store.reconcile_from_yaml()
        rows = {key: value for group in store.get_all().values() for key, value in group.items()}
    finally:
        store.close()
    vectors = pgvector_table({"vector": {"provider": "pgvector", "url": "postgresql://db.test/kazma"}})
    read = (replace(load_config(path), raw={}), Swarm.from_yaml(path), _read_yaml_servers(path), memory, vectors)
    return read, rows


def test_an_older_settings_file_starts_the_same(tmp_path, monkeypatch, caplog):
    shipped = yaml.safe_load((REPO / "kazma.yaml").read_text(encoding="utf-8"))
    assert _older(shipped, {}) == shipped
    read, rows = _start(tmp_path / "today", shipped, monkeypatch)
    assert not REMOVED.keys() & rows.keys()
    caplog.clear()
    monkeypatch.setenv("KAZMA_VECTOR_COLLECTION", "older")
    with caplog.at_level(logging.WARNING):
        old_read, old_rows = _start(tmp_path / "older", _older(shipped, REMOVED), monkeypatch)
    assert old_read == read
    assert {key: value for key, value in old_rows.items() if key not in REMOVED} == rows
    assert {key: old_rows[key] for key in REMOVED} == REMOVED, "the file's own values stay"
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING] == []


@pytest.mark.parametrize("custom", [
    {}, {"storage.engine": "custom-db", "storage.path": "mine.db", "storage.vector_dim": 768},
])
def test_a_backup_with_removed_settings_restores_the_others(tmp_path, custom):
    store = ConfigStore(db_path=str(tmp_path / "test.db"), yaml_path=str(tmp_path / "none.yaml"))
    try:
        backup = yaml.safe_dump({BACKUP_MARKER: 1, "settings": {**REMOVED, **custom, "agent.name": "Majlis"}})
        plan = restore(backup, store, dry_run=True)["plan"]
        restore(backup, store, expect=plan["digest"])
        assert store.get("agent.name") == "Majlis"
        assert {key: store.get(key) for key in custom} == custom
    finally:
        store.close()


def test_local_example_uses_current_settings():
    text = (REPO / "kazma.local.yaml.example").read_text(encoding="utf-8")
    assert "KAZMA_PORT" in text and "KAZMA_HOST" in text
    assert "# ui:" not in text and "# gateway:" not in text
    assert "# voice:\n#   enabled: true" in text


def _names_removed(text: str) -> list[str]:
    names = [key for key in REMOVED if "ide_server" not in key]
    return [name for name in (*names, "KAZMA_VECTOR_COLLECTION", "ide_server") if name in text]


def test_no_page_or_example_offers_a_removed_setting():
    assert _names_removed("| `mcp.ide_server.*` |") == ["ide_server"]  # the check can fail
    pages = [*sorted((REPO / "docs" / "docs").rglob("*.md")), REPO / ".env.example",
             REPO / "kazma.yaml", REPO / "kazma.local.yaml.example"]
    texts = {str(page.relative_to(REPO)): page.read_text(encoding="utf-8") for page in pages}
    for module in ("kazma-gateway/kazma_gateway/mcp_server.py", "kazma-core/kazma_core/mcp/server.py"):
        texts[module] = ast.get_docstring(ast.parse((REPO / module).read_text(encoding="utf-8"))) or ""
    assert len(texts) > 50
    assert {name: found for name, text in texts.items() if (found := _names_removed(text))} == {}


@pytest.mark.parametrize(("raw", "en", "ar"), [
    ("", "Time: 1 hour.", "المدة: ساعة واحدة."), ("120", "Time: 2 minutes.", "المدة: دقيقتان."),
    ("105", "Time: 105s.", "المدة: 105 ثوانٍ."), ("119", "Time: 119s.", "المدة: 119 ثانية."),
    ("125", "Time: 125s.", "المدة: 125 ثانية."),
    ("5400", "Time: 90 minutes.", "المدة: 90 دقيقة."), ("7200", "Time: 2 hours.", "المدة: ساعتان."),
    ("0", "Time: 1 minute.", "المدة: دقيقة واحدة."), ("off", "Time: no limit.", "المدة: بلا حد."),
])
def test_the_yolo_answer_names_its_time_in_one_language(monkeypatch, raw, en, ar):
    from kazma_ui import i18n
    from kazma_ui.routes_direct import misc
    from kazma_ui.sse_chat._capacity import _yolo_confirmation

    monkeypatch.setenv("KAZMA_YOLO_TTL_SECONDS", raw)
    monkeypatch.setattr(misc, "answer_yolo_workers", lambda thread: [])
    for lang in ("en", "ar"):
        monkeypatch.setattr(i18n, "current_language", lambda: lang)
        reply = _yolo_confirmation("test", "session", "/yolo on")
        assert (en if lang == "en" else ar) in reply
        assert ("without" in reply) == (lang == "en") and ("بلا" in reply) == (lang == "ar")
        assert all(f"`{word}`" in reply for word in ("0", "off", "none", "infinite"))
        assert ("always require" if lang == "en" else "في كل مرة") in reply


@pytest.mark.parametrize(("reason", "en", "ar"), [
    ("disabled", "turned off", "معطّل"),
    ("production", "production", "الإنتاج"),
    ("approvers_decide", "approvers", "الموافقة عنك"),
    ("identity_unavailable", "try again", "حاول مرة أخرى"),
    ("no_person", "Sign in", "سجّل الدخول"),
])
def test_web_yolo_refusals(monkeypatch, reason, en, ar):
    from kazma_core.safety import yolo
    from kazma_core.spaces import approvals
    from kazma_ui import i18n
    from kazma_ui.sse_chat._capacity import _yolo_confirmation

    monkeypatch.setenv("KAZMA_PRODUCTION", "1")
    monkeypatch.setenv("KAZMA_ALLOW_YOLO", {"disabled": "0", "production": ""}.get(reason, "1"))
    monkeypatch.setattr(approvals, "standing_grant_refusal", lambda person: None if reason == "no_person" else reason)
    monkeypatch.setattr(yolo, "_yolo_key", lambda *_: "")
    for lang, expected in (("en", en), ("ar", ar)):
        monkeypatch.setattr(i18n, "current_language", lambda: lang)
        assert expected in _yolo_confirmation("here", "session", "/yolo on")
