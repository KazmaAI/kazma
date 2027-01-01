"""An import keeps the destination's engine and folders when the source's cannot be used."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest
import yaml
from kazma_core import config_store, docker_cli, paths, settings_restore, settings_validation
from kazma_core.db import backend
from kazma_core.documents import backup, config
from kazma_core.documents.storage import legacy_blob_rel
from kazma_core.migration import exporter, importer, pg_bridge
from kazma_core.stores import workspaces
from tests.test_document_backup_digests import _manifest
from tests.test_document_operations_phase9 import _make_referenced_blob, _sqlite_document_store, _store
from tests.test_importer_failure_paths import _bundle, _sqlite_bytes

ROOT = "documents.storage_root"
FOREIGN = "/home/x/docs" if os.name == "nt" else r"C:\Users\x\docs"
OTHER = {"agent.language": "ar", "agent.max_iterations": 23}


def _archive(tmp_path, values, *, legacy=False):
    files = {"meta.env": "", "pathmap.json": "{}", "config.yaml": yaml.safe_dump(values),
             "data/cron.db": _sqlite_bytes(tmp_path, "cron", "old")}
    if not legacy:
        files["settings_rows.json"] = json.dumps([dict(key=k, value=v) for k, v in values.items()])
    return _bundle(tmp_path / "move.zip", files)


@pytest.fixture
def machine(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path / "target"))
    monkeypatch.delenv("KAZMA_VAULT_KEY", raising=False)
    monkeypatch.setattr(backend, "is_postgres", lambda: False)
    _sqlite_document_store(monkeypatch)
    store = config_store._InMemoryStore(writable=True)
    monkeypatch.setattr(config_store, "_config_store", store)
    make = importer._make_folder

    def inside_test(folder, report):
        assert folder.is_relative_to(tmp_path), f"Import tried to write outside the test at {folder}"
        make(folder, report)

    monkeypatch.setattr(importer, "_make_folder", inside_test)
    return store


@pytest.mark.parametrize("engine,label", [("kazma", "Kazma's engine"), ("desktop", "Docker Desktop")])
@pytest.mark.parametrize("key", ["containers.engine", "tenant.a.containers.engine"])
def test_missing_engine(tmp_path, monkeypatch, machine, key, engine, label):
    monkeypatch.setattr(docker_cli, "engine_installed", lambda _: False)
    kept = "desktop" if engine == "kazma" else "kazma"
    machine.set(key, kept)
    with pytest.raises(settings_validation.SettingRejected, match="not set up"):
        settings_validation.validate_setting(key, engine)
    assert machine.import_yaml(yaml.safe_dump({key: engine})) == 0
    if key == "containers.engine":
        saved = json.dumps({settings_restore.BACKUP_MARKER: 1, "settings": {key: engine}})
        assert "not set up" in settings_restore._plan_restore(saved, machine).refused[key]
    archive = _archive(tmp_path, {key: engine, **OTHER})
    report = importer.import_bundle(archive, server_stopped=True)
    assert report.ok, report.errors
    assert machine.get_all()["general"] == {key: kept, **OTHER}
    (warning,) = report.warnings
    assert all(word in warning for word in (key, label, "Set it up", "choose it in Settings"))


@pytest.mark.parametrize("engine", ["kazma", "desktop", "", "podman"])
def test_engine_choices(tmp_path, monkeypatch, machine, engine):
    monkeypatch.setattr(docker_cli, "engine_installed", lambda name: name in ("kazma", "desktop"))
    key = "containers.engine"
    archive = _archive(tmp_path, {key: engine, **OTHER})
    report = importer.import_bundle(archive, server_stopped=True)
    assert not report.warnings
    if engine == "podman":
        assert not report.ok and any(key in error for error in report.errors)
    else:
        assert report.ok and machine.get_all()["general"] == {key: engine, **OTHER}


@pytest.mark.parametrize("system,old", [(PurePosixPath, r"C:\Users\x\docs"), (PureWindowsPath, "/home/x/docs")])
def test_legacy_folders_and_engine(tmp_path, monkeypatch, machine, system, old):
    monkeypatch.setattr(settings_validation, "Path", system)
    monkeypatch.setattr(docker_cli, "engine_installed", lambda _: False)
    data = {"tenant": {"a": {"documents": {"storage_root": old}}},
            "containers": {"engine": "desktop"}, "agent": {"language": "ar"}}
    archive = _archive(tmp_path, data, legacy=True)
    report = importer.import_bundle(archive, server_stopped=True)
    assert report.ok, report.errors
    assert machine.get_all()["general"] == {"agent.language": "ar"}
    assert len(report.warnings) == 2
    assert any("tenant.a." + ROOT in w and old in w and "this computer's folder" in w for w in report.warnings)
    assert any("Docker Desktop" in w for w in report.warnings)


@pytest.mark.parametrize("foreign", [True, False])
def test_documents_round_trip(tmp_path, monkeypatch, machine, foreign):
    destination = tmp_path / "new-documents"
    old = FOREIGN if foreign else str(destination)
    machine.set(ROOT, str(destination if foreign else tmp_path / "previous"))
    with monkeypatch.context() as source:
        source.setenv("KAZMA_DATA_DIR", str(tmp_path / "source"))
        source.setenv("KAZMA_WORKSPACE", str(tmp_path))
        source.setattr(workspaces, "_DEFAULT_DB", paths.settings_db())
        (paths.data_dir() / "settings.db").touch()
        store = config_store._InMemoryStore(writable=True)
        source.setattr(config_store, "_config_store", store)
        cfg, repo, _, storage, _ = _store(tmp_path)
        try:
            doc, ver, sha = _make_referenced_blob(repo, storage)
            storage.for_space("t1").write_manifest(document_id=doc.id, version_id=ver.id,
                                                  manifest=_manifest(str(doc.id), str(ver.id), "body"))
        finally:
            repo.close()
        source.setattr(config, "get_document_storage_root", lambda: cfg.storage_root)
        store.batch_set([(k, v, "general") for k, v in {ROOT: old, **OTHER}.items()])
        archive = exporter.export_bundle(tmp_path / "move.zip")
    assert not destination.exists()
    report = importer.import_bundle(archive, server_stopped=True)
    assert report.ok, report.errors
    assert machine.get_all()["general"] == {ROOT: str(destination), **OTHER}
    assert (destination / "documents.db").is_file()
    assert any(p.read_bytes() == b"referenced" for p in destination.rglob(sha))
    assert len([line for line in report.files_restored if str(destination) in line]) == 1
    assert len(report.warnings) == int(foreign)
    if foreign:
        assert ROOT in report.warnings[0] and old in report.warnings[0]


def test_whole_dump_keeps_settings_but_the_old_systems_folder(tmp_path, monkeypatch, machine):
    data = b"document"
    rel = legacy_blob_rel("originals", hashlib.sha256(data).hexdigest())
    archive = _bundle(tmp_path / "pg.zip", {
        "meta.env": "", "pathmap.json": "{}", "config.yaml": "{}", "data/postgres.dump": b"incoming",
        "document-store/" + rel: data, "settings_rows.json": "[]",
    })
    settings = {ROOT: FOREIGN, "containers.engine": "desktop", **OTHER}

    def dump(_dsn, path):
        path.write_bytes(b"PGDMP" + bytes(2048))
        return path

    def restore(_path, _dsn, **kwargs):
        machine.batch_set([(k, v, "general") for k, v in settings.items()])
        return 0

    monkeypatch.setattr(backend, "is_postgres", lambda: True)
    monkeypatch.setattr(backend, "get_database_url", lambda: "postgresql://test")
    monkeypatch.setattr(pg_bridge, "dump_database", dump)
    monkeypatch.setattr(pg_bridge, "restore_database", restore)
    monkeypatch.setattr(backup, "installed_document_backends", lambda: ("postgres", "postgres"))
    monkeypatch.setattr(importer, "_guard_restored_x", lambda *a, **kw: True)
    stayed: list[str] = []

    def keep_rows(_dsn, carried):
        stayed.extend(key for key in settings if not carried(key))
        return len(stayed)

    monkeypatch.setattr(config_store, "keep_rows_of_a_dump", keep_rows)
    report = importer.import_bundle(archive, server_stopped=True)
    assert report.ok, report.errors
    assert not stayed
    del settings[ROOT]
    assert machine.get_all()["general"] == settings
    folder = paths.data_dir() / "document-store"
    assert (folder / rel).read_bytes() == data
    assert len([line for line in report.files_restored if str(folder) in line]) == 1
    (warning,) = report.warnings
    assert all(word in warning for word in (ROOT, FOREIGN, str(folder), "it was removed"))
    assert config.get_document_storage_root() == folder


def test_runtime_still_resolves_a_rooted_path(machine):
    machine.set(ROOT, "/docs")
    assert config.get_document_storage_root() == Path(Path.cwd().anchor) / "docs"
