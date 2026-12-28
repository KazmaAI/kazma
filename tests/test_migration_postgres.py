"""A migration must carry the source Postgres database."""
from __future__ import annotations

import hashlib
import logging
import re
import sys
import zipfile
from unittest.mock import Mock, patch

import pytest

from kazma_cli import migrate
from kazma_core import config_store, logging_config, paths
from kazma_core.db import backend
from kazma_core.migration import KazmaBundle, exporter, import_bundle, pg_bridge

_DSN = "postgresql://user:fakepassword@private.invalid/example"
_GOOD = b"PGDMP" + bytes(2048)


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


@pytest.mark.parametrize("case,reason", [
    ("missing", "pg_dump not found"),
    ("failed", "pg_dump failed"),
    ("address", "KAZMA_DATABASE_URL"),
    ("empty", "invalid"),
    ("short", "invalid"),
])
def test_incomplete_export(machine, monkeypatch, capfd, case, reason):
    def dump(dsn, dest, progress=None):
        if progress:
            progress(dsn)
        if case == "missing":
            raise pg_bridge.PgToolNotFound("container unreachable " + dsn)
        dest.write_bytes(b"" if case == "empty" else b"PGDMP")
        if case == "failed":
            raise RuntimeError(dsn)
        return dest

    if case == "failed":
        driver = Mock(Error=ConnectionError)
        monkeypatch.setitem(sys.modules, "psycopg", driver)
        config_store.get_config_store().export_yaml.side_effect = RuntimeError(_DSN)
        monkeypatch.setattr(exporter, "_export_document_store", Mock(side_effect=ConnectionError(_DSN)))
    if case == "address":
        monkeypatch.setattr(backend, "get_database_url", lambda: "")
    monkeypatch.setattr(pg_bridge, "dump_database", dump)
    with patch.object(logging.getLogger(), "handlers", []), pytest.raises(SystemExit) as stop:
        migrate._cmd_export(["--out", str(machine)])
    assert stop.value.code != 0
    output, log = capfd.readouterr()
    assert reason in output and "KAZMA_DB_CONTAINER" in output and "export again" in output
    assert "Bundle written" not in output and "done" not in output.lower()
    assert "fakepassword" not in log and (case != "missing" or "container unreachable" in log)
    bundle = KazmaBundle(machine)
    assert "data/postgres.dump" not in bundle.manifest.file_hashes
    for result in (bundle.verify(), import_bundle(machine, server_stopped=True)):
        assert not result.ok and any("Postgres" in e and reason in e for e in result.errors)
    for secret in ("private.invalid", "fakepassword"):
        assert secret not in output + bundle.manifest.to_json()


def _good_dump(dsn, dest):
    dest.write_bytes(_GOOD)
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
    from kazma_core.migration.bundle import BUNDLE_VERSION, Manifest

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
    with patch.object(logging.getLogger(), "handlers", []), pytest.raises(SystemExit) as stop:
        migrate._cmd_verify([str(machine), "--no-hash"])
    assert stop.value.code != 0
    output = capfd.readouterr().out
    assert "Postgres" in output and "private.invalid" not in output and "fakepassword" not in output
    if note == "skipped":
        assert "pg_dump not found" in output
    assert not import_bundle(machine, dry_run=True).ok


@pytest.mark.parametrize("cause", ["server version 17.2, pg_dump version 14.9",
                                   "password authentication failed", "container refused connection"])
def test_dump_diagnosis(machine, monkeypatch, capfd, cause):
    monkeypatch.setenv("KAZMA_VERBOSE_ERRORS", "1")
    monkeypatch.setattr(pg_bridge, "dump_database", Mock(side_effect=RuntimeError(f"{cause} {_DSN}")))
    config_store.get_config_store().get_all.side_effect = RuntimeError("rows offline")
    monkeypatch.setattr(exporter, "_export_workspaces", Mock(side_effect=RuntimeError("workspaces offline")))
    with patch.object(logging.getLogger(), "handlers", []), pytest.raises(SystemExit):
        migrate._cmd_export(["--out", str(machine)])
    output, log = capfd.readouterr()
    assert cause in log and "****" in log and "fakepassword" not in log
    assert "rows offline" in log and "workspaces offline" in log
    ref = re.search(r"pg_dump failed.*ref: ([a-f0-9]{8})", output)
    assert ref and ref[1] in log
    assert "private.invalid" not in output + KazmaBundle(machine).manifest.to_json()
    assert cause not in output and "fakepassword" not in output + KazmaBundle(machine).manifest.to_json()


@pytest.mark.parametrize("part", ["documents", "files", "both"])
def test_incomplete_parts(machine, monkeypatch, capfd, part):
    monkeypatch.setattr(pg_bridge, "dump_database", _good_dump)
    migrate._cmd_export(["--out", str(machine)])
    original = machine.read_bytes()
    capfd.readouterr()
    reasons = []
    if part != "files":
        reasons.append("referenced blob missing: originals/ab")
        monkeypatch.setattr(exporter, "_export_document_store", Mock(side_effect=RuntimeError(reasons[-1])))
    if part != "documents":
        reasons.append("locked.txt")
        (paths.data_dir() / "locked.txt").write_bytes(b"x")
        monkeypatch.setattr(exporter, "_copy_carried", lambda src, dst, rel, failures, *args, **kw: failures.append(src.name))
    with patch.object(logging.getLogger(), "handlers", []), pytest.raises(SystemExit) as stop:
        migrate._cmd_export(["--out", str(machine)])
    output = capfd.readouterr().out
    assert stop.value.code and "Bundle written" not in output
    assert machine.read_bytes() == original
    saved, = machine.parent.glob("*incomplete*.zip")
    assert str(saved) in output
    report = KazmaBundle(saved).verify()
    for reason in reasons:
        assert reason in output and any(reason in error for error in report.errors)


@pytest.mark.parametrize("part", ["memory_state.db", "vault.db", "agent_artifacts.db", "workspaces", "settings"])
def test_lost_store(machine, monkeypatch, part):
    monkeypatch.setattr(backend, "is_postgres", lambda: False)
    if part == "settings":
        config_store.get_config_store().get_all.side_effect = OSError("full")
    elif part == "workspaces":
        monkeypatch.setattr(exporter, "_export_workspaces", Mock(side_effect=OSError("full")))
    else:
        (paths.data_dir() / part).write_bytes(b"broken database" * 100)
        if part == "agent_artifacts.db":
            monkeypatch.setattr("kazma_core.db.sqlite_snapshot.snapshot_to_new_file", Mock(side_effect=OSError("disk full")))
        else:
            monkeypatch.setattr(exporter, "_DATA_DBS", [("primary_memory_db", part)])
            monkeypatch.setattr(paths, "primary_memory_db", lambda: paths.data_dir() / part)
    with pytest.raises(exporter.ExportRefused, match=part):
        exporter.export_bundle(machine)
    assert not KazmaBundle(machine).verify().ok and not import_bundle(machine, dry_run=True).ok


@pytest.mark.parametrize("password", ["ab#cd", "ab?cd", "ab%23cd", "ab cd"])
@pytest.mark.parametrize("fallback", [False, True])
def test_address(password, fallback, monkeypatch):
    if fallback:
        monkeypatch.setitem(sys.modules, "psycopg.conninfo", None)
    assert pg_bridge._parse_dsn(f"postgresql://u:{password}@host/db").password == password.replace("%23", "#")
    with pytest.raises(pg_bridge.PgBridgeError, match="address") as error:
        pg_bridge._parse_dsn("postgresql://u:private@host:bad/db")
    assert "private" not in str(error.value)
