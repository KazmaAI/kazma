"""``documents.retention.original_days`` and ``documents.retention.artifact_days`` did nothing.

Clean-up never deleted an original or a result by age. A stored copy, an older
``kazma.yaml`` and a settings bundle that still name them load, and nothing reads them.
"""

from __future__ import annotations

import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from kazma_core.config_store import get_config_store
from kazma_core.documents.config import get_document_config

_GONE = ("retention_original_days", "retention_artifact_days")


def _gone(config) -> None:
    fields = config.__dataclass_fields__
    assert _GONE[0] not in fields and _GONE[1] not in fields


def test_the_retention_answer_omits_the_unused_day_counts():
    app = FastAPI()

    class _Service:
        config = get_document_config()

    app.state.documents = _Service()
    from kazma_ui.documents_api import create_documents_router

    app.include_router(create_documents_router())
    retention = TestClient(app).get("/api/documents/ops/retention").json()["retention"]
    assert retention["rejected_days"] == 7 and retention["dead_letter_days"] == 14
    assert retention["tombstone_days"] == 30 and retention["quarantine_days"] == 3
    assert retention["audit_days"] == 365
    assert "original_days" not in retention and "artifact_days" not in retention


def test_a_stored_value_is_ignored():
    store = get_config_store()
    store.set("documents.retention.original_days", 1)
    store.set("documents.retention.artifact_days", 2)
    config = get_document_config()
    assert config.retention_rejected_days == 7 and config.retention_audit_days == 365
    _gone(config)


def test_an_older_kazma_yaml_is_ignored(tmp_path):
    (tmp_path / "kazma.yaml").write_text(
        "documents:\n  retention:\n    original_days: 9\n    artifact_days: 11\n    rejected_days: 4\n",
        encoding="utf-8",
    )
    get_config_store().invalidate_yaml_cache()
    config = get_document_config()
    assert config.retention_rejected_days == 4
    _gone(config)


def test_a_settings_backup_with_them_still_restores_the_rest():
    from kazma_core.settings_restore import restore

    text = (
        "kazma_settings_backup: 1\nsettings:\n"
        "  documents.retention.original_days: 9\n  documents.retention.artifact_days: 11\n"
        "  documents.retention.rejected_days: 4\n"
    )
    result = restore(text, get_config_store())
    assert set(result["plan"]["refused"]) == {"documents.retention.original_days", "documents.retention.artifact_days"}
    assert get_config_store().get("documents.retention.original_days") is None
    assert get_document_config().retention_rejected_days == 4
    _gone(get_document_config())


def test_a_settings_bundle_with_them_still_imports(tmp_path):
    from kazma_core.migration import importer

    rows = [
        {"key": "documents.retention.original_days", "value": 9, "category": "documents"},
        {"key": "documents.retention.artifact_days", "value": 11, "category": "documents"},
    ]
    (tmp_path / "settings_rows.json").write_text(json.dumps(rows), encoding="utf-8")

    class _Bundle:
        def has_file(self, _name: str) -> bool:
            return False

    report = importer.ImportReport()
    importer._restore_settings(tmp_path, _Bundle(), report, lambda _message: None)
    assert report.errors == []
    assert get_config_store().get("documents.retention.artifact_days") == 11
    _gone(get_document_config())
