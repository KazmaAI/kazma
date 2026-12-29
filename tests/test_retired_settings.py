from __future__ import annotations

import inspect

import pytest
import yaml
from kazma_core.config_defaults import RETIRED_DEFAULTS
from kazma_core.config_schema import SwarmConfig
from kazma_core.config_store import ConfigStore
from kazma_core.memory import config, health
from kazma_core.settings_restore import BACKUP_MARKER, backup_text, restore
from kazma_core.settings_validation import shipped_values

OLD = {
    "ui.title": "Kazma Dashboard",
    "ui.rtl": True,
    "swarm.default_pattern": "dispatch",
    "swarm.auto_route": True,
    "memory.consolidation.skip_llm_in_demo": True,
}


def test_unused_settings_are_gone():
    assert not OLD.keys() & shipped_values().keys()
    assert not {"default_pattern", "auto_route"} & SwarmConfig.model_fields.keys()
    assert "skip_llm_in_demo" not in config.DEFAULT_MEMORY_CFG["consolidation"]
    for module in (config, health):
        assert "skip_llm_in_demo" not in inspect.getsource(module)
    removed = {e.key: e.old for e in RETIRED_DEFAULTS if e.removed}
    for key, value in OLD.items():
        assert value in removed[key]


def test_legacy_settings_round_trip(tmp_path):
    data = {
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
        assert list(expected.values()) == ["Personal", False, "custom", False, False]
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
