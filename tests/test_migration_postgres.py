"""A migration must carry the source Postgres database."""
from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
import sys
import zipfile
from contextlib import closing
from unittest.mock import Mock, patch
from urllib.parse import unquote

import pytest

from kazma_cli import migrate
from kazma_core import config_store, logging_config, paths
from kazma_core.db import backend
from kazma_core.migration import KazmaBundle, exporter, import_bundle, pg_bridge
from kazma_core.migration.bundle import BUNDLE_VERSION, Manifest
from tests.test_file_moves import _junction

_DSN = "postgresql://user:fakepassword@private.invalid/example"
_documents = exporter._export_document_store


@pytest.fixture
def machine(tmp_path, monkeypatch):
    monkeypatch.setattr(logging_config, "_logging_configured", False)
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("KAZMA_VAULT_KEY", "fake")
    monkeypatch.setattr(paths, "data_dir", lambda **kw: data)
    monkeypatch.setattr(exporter, "_DATA_DBS", ())
    monkeypatch.setattr(exporter, "_installation_problem", lambda *_: None)
    monkeypatch.setattr(exporter, "_export_workspaces", lambda *_: None)
    monkeypatch.setattr(exporter, "_detect_active_workspace_root", lambda: "")
    monkeypatch.setattr(exporter, "_export_document_store", lambda *_: None)
    store = Mock()
    store.export_yaml.return_value = "{}"
    store.get_all.return_value = {"app": {"test": True}}
    monkeypatch.setattr(config_store, "get_config_store", lambda: store)
    monkeypatch.setattr(backend, "is_postgres", lambda: True)
    monkeypatch.setattr(backend, "get_database_url", lambda: _DSN)
    return tmp_path / "move.zip"


def _refused(command, *args):
    with patch.object(logging.getLogger(), "handlers", []), pytest.raises(SystemExit) as stop:
        command([str(arg) for arg in args])
    assert stop.value.code


@pytest.mark.parametrize("case,reason", [
    ("missing", "pg_dump not found"), ("failed", "pg_dump failed"), ("address", "KAZMA_DATABASE_URL"),
    ("empty", "invalid"), ("short", "invalid"),
])
def test_incomplete_export(machine, monkeypatch, capfd, case, reason):
    def dump(dsn, dest):
        if case == "missing":
            raise pg_bridge.PgToolNotFound("container unreachable " + dsn)
        dest.write_bytes(b"" if case == "empty" else b"PGDMP")
        if case == "failed":
            raise RuntimeError("client too old " + dsn)
        return dest

    if case == "failed":
        lost = type("OperationalError", (Exception,), {"__module__": "psycopg"})
        monkeypatch.setenv("KAZMA_VERBOSE_ERRORS", "1")
        offline = Mock(side_effect=RuntimeError("settings offline " + _DSN))
        monkeypatch.setattr(config_store, "get_config_store", offline)
        monkeypatch.setattr(exporter, "_export_workspaces", offline)
        monkeypatch.setattr(exporter, "_export_document_store", Mock(side_effect=lost(_DSN)))
    if case == "address":
        monkeypatch.setattr(backend, "get_database_url", lambda: "")
    monkeypatch.setattr(pg_bridge, "dump_database", dump)
    _refused(migrate._cmd_export, "--out", machine)
    output, log = capfd.readouterr()
    assert reason in output and "KAZMA_DB_CONTAINER" in output and "export again" in output
    assert "Bundle written" not in output and "done" not in output.lower()
    assert "fakepassword" not in log and (case != "missing" or "container unreachable" in log)
    assert "data/postgres.dump" not in (bundle := KazmaBundle(machine)).manifest.file_hashes
    for result in (bundle.verify(), import_bundle(machine, server_stopped=True)):
        assert not result.ok and any("Postgres" in e and reason in e for e in result.errors)
    assert not re.search("private.invalid|fakepassword|too old", output + bundle.manifest.to_json())
    if case == "failed":
        ref = re.search(r"pg_dump failed.*ref: ([a-f0-9]{8})", output)
        assert ref and all(word in log for word in (ref[1], "client too old", "****"))
        assert log.count("settings offline") == 3 and "Document database unavailable" in output.split("[REFUSED]")[1]


def _good_dump(dsn, dest):
    dest.write_bytes(b"PGDMP" + bytes(2048))
    return dest


@pytest.mark.parametrize("postgres", [False, True])
def test_complete_export(machine, monkeypatch, postgres):
    monkeypatch.setattr(backend, "is_postgres", lambda: postgres)
    monkeypatch.setattr(pg_bridge, "dump_database", _good_dump if postgres else pytest.fail)
    migrate._cmd_export(["--out", str(machine)])
    bundle = KazmaBundle(machine)
    assert ("data/postgres.dump" in bundle.manifest.file_hashes) == postgres
    monkeypatch.setattr("kazma_core.security.file_access.create_private", lambda path: False)
    assert bundle.verify().ok


@pytest.mark.parametrize("note", [None, "skipped", "error", "short"])
def test_old_bundle(machine, note, capfd):
    manifest = Manifest(bundle_version=BUNDLE_VERSION, source_backend="sqlite" if note == "skipped" else "postgres")
    if note in ("skipped", "error"):
        manifest.table_counts["_postgres_dump"] = {note: _DSN}
    files = {"config.yaml": b"{}", "meta.env": b"", "pathmap.json": b"{}", "data/cron.db": b"x"}
    if note == "short":
        files["data/postgres.dump"] = b"PGDMP"
    with zipfile.ZipFile(machine, "w") as archive:
        for name, content in files.items():
            manifest.file_hashes[name] = hashlib.sha256(content).hexdigest()
            archive.writestr(name, content)
        archive.writestr("manifest.json", manifest.to_json())
    _refused(migrate._cmd_verify, machine, "--no-hash")
    output = capfd.readouterr().out
    assert "Postgres" in output and "private.invalid" not in output and "fakepassword" not in output
    assert note != "skipped" or "pg_dump not found" in output
    assert not import_bundle(machine, dry_run=True).ok


@pytest.mark.parametrize("part", ["documents", "files"])
def test_incomplete_parts(machine, monkeypatch, capfd, part):
    monkeypatch.setattr(pg_bridge, "dump_database", _good_dump)
    migrate._cmd_export(["--out", str(machine)])
    original = machine.read_bytes()
    capfd.readouterr()
    reason = "locked.txt" if part == "files" else "referenced blob missing: originals/ab"
    if part == "documents":
        lost = type("Lost", (RuntimeError,), {"titles": ": Lease"})
        monkeypatch.setattr(exporter, "_export_document_store", Mock(side_effect=lost(reason)))
    else:
        (paths.data_dir() / "locked.txt").write_bytes(b"x")
        monkeypatch.setattr(exporter, "_copy_carried", lambda src, dst, rel, failures, *args, **kw: failures.append(src.name))
    _refused(migrate._cmd_export, "--out", machine)
    output = capfd.readouterr().out
    assert "Bundle written" not in output
    assert machine.read_bytes() == original
    saved, = machine.parent.glob("*incomplete*.zip")
    assert str(saved) in output
    assert reason + ": Lease" * (part == "documents") in output and any(reason in error for error in KazmaBundle(saved).verify().errors)


@pytest.mark.parametrize("part", ["memory_state.db", "vault.db", "agent_artifacts.db", "workspaces", "settings",
                                  "config", "located", "swarm_tasks.db", "document store", "disk away", "KAZMA_VAULT_KEY"])
def test_lost_store(machine, monkeypatch, part):
    put, full, away = monkeypatch.setattr, Mock(side_effect=OSError("disk full")), machine.parent / "away" / part
    file = paths.data_dir() / part
    put(backend, "is_postgres", lambda: False)
    if part in ("settings", "config"):
        put(config_store.get_config_store(), "get_all" if part == "settings" else "export_yaml", full)
    elif part == "workspaces":
        put(exporter, "_export_workspaces", full)
    elif part in ("document store", "disk away"):
        if part == "disk away":  # a link whose target is gone
            away, gone = machine.parent / "link", machine.parent / "gone"
            gone.mkdir()
            _junction(away, gone)
            gone.rmdir()
        put(exporter, "_export_document_store", _documents)
        put("kazma_core.documents.backup.installed_document_backends", lambda: ("sqlite", "sqlite"))
        put("kazma_core.documents.config.get_document_storage_root", lambda: away)
    elif part == "agent_artifacts.db":
        file.write_bytes(b"x")
        put("kazma_core.db.sqlite_snapshot.snapshot_to_new_file", full)
    else:
        put(exporter, "_DATA_DBS", [("nowhere" if part == "located" else "vault_db_path",
                                     "vault.db" if part == "KAZMA_VAULT_KEY" else part)])
        put(paths, "vault_db_path", lambda: away if part == "swarm_tasks.db" else file)
        if part == "KAZMA_VAULT_KEY":
            monkeypatch.delenv(part)
            with closing(sqlite3.connect(file)) as vault:
                vault.executescript("CREATE TABLE secrets (name); INSERT INTO secrets VALUES ('fake')")
        else:
            file.write_bytes(b"broken database" * 100)
    with pytest.raises(exporter.ExportRefused, match=part):
        exporter.export_bundle(machine)
    assert not KazmaBundle(machine).verify().ok and not import_bundle(machine, dry_run=True).ok


@pytest.mark.parametrize("password", ["ab#cd", "ab?cd", "ab%23cd", "ab%20cd"])
@pytest.mark.parametrize("fallback", [False, True])
def test_address(password, fallback, monkeypatch):
    if fallback:
        monkeypatch.setitem(sys.modules, "psycopg.conninfo", None)
    assert pg_bridge._parse_dsn(f"postgresql://u:{password}@host/db").password == unquote(password)
    with pytest.raises(pg_bridge.PgBridgeError, match="address") as error:
        pg_bridge._parse_dsn("postgresql://u:private%zz@host:bad/db")
    assert "private" not in str(error.value)
    assert pg_bridge._parse_dsn("postgresql://u:p@one,two/db").host == "one,two"


def test_settings_file_not_read(tmp_path, monkeypatch):
    (tmp_path / "kazma-data").mkdir()
    (tmp_path / "kazma-data/vault.db").touch()
    for text, refused in (("KAZMA_URL=another-program", False), ("KAZMA_SECRET=x", True)):
        (tmp_path / ".env").write_text(text)
        assert ("was not read" in str(exporter._installation_problem(tmp_path / "kazma-data", "sqlite"))) == refused
    monkeypatch.setenv("KAZMA_ENV_FILE", str(tmp_path / ".env"))
    assert exporter._installation_problem(tmp_path / "kazma-data", "sqlite") is None
