"""Bundle exporter — read a live Kazma install, write a portable .zip bundle.

Entry point: :func:`export_bundle`. Reads the source installation through
Kazma's backend-agnostic data-access layer (so it works whether the source
is SQLite or Postgres) and writes a :mod:`kazma_core.migration.bundle` zip.

Strategy (v1, "SQLite-portable"):

  * **Config**: read via ``ConfigStore.export_yaml()`` (handles either backend,
    resolves vault refs to their ``cfg:`` pointers, NOT plaintext). The
    matching ``vault.db`` travels separately + encrypted.
  * **SQLite data files** (memory_state, memory_ops, cron,
    sessions, swarm_tasks, sandbox_emails, research_sessions, pipeline_logs,
    knowledge_graph, workspaces): copied via the WAL-safe online-backup API
    (:func:`kazma_core.memory.backup._backup_one`). These are the portable
    SQLite files, copied as-is regardless of source backend.
  * **Postgres shared-state** (settings, chat_sessions, checkpoints): when
    the source backend is Postgres, a custom-format dump carries these tables.
  * **The data dir's other entries** (``assets/``): everything
    :func:`kazma_core.store_registry.carried_in_bundle` says travels --
    the swarm's worker registry and templates, attachments, documents,
    exports, images, the default workspace and the operator's own files --
    copied verbatim, never path-rewritten (they are the operator's files).
    Machine-only entries (the install id, backups, logs) and rebuilt ones
    (vectors, code indexes) stay behind.
  * **meta.env**: the source's ``KAZMA_VAULT_KEY`` to decrypt vault.db on
    the target and ``KAZMA_DB_BACKEND_SOURCE`` to identify the backend.

The manifest records per-file sha256, the vault-key fingerprint, table row
counts, the source workspace root + data dir (for path translation), and
the detected source backend.
"""

from __future__ import annotations

import logging
import os
import platform
import shutil
import sqlite3
import time
import zipfile
from pathlib import Path
from typing import Callable
from uuid import uuid4

from kazma_core.errors import described_error
from kazma_core.migration.bundle import (
    BUNDLE_VERSION,
    _PG_FAILURES,
    Manifest,
    incomplete_parts,
    render_meta_env,
    sha256_file,
    sweep_working_folders,
    vault_key_fingerprint,
)
from kazma_core.migration.path_rewrite import PathMap
from kazma_core.atomic_files import atomic_write_text

logger = logging.getLogger(__name__)

__all__ = ["ExportRefused", "export_bundle"]


class ExportRefused(RuntimeError):
    """No usable export was made. An incomplete archive may remain."""


def _installation_problem(data_dir: Path, backend: str) -> str | None:
    """Why *data_dir* is not an installation to export, or None when it is.

    An install holds at least one of the stores ``store_registry`` declares
    (a vault, a settings store, memory, ...) in its data folder; on
    Postgres too, where the vault, memory and Knowledge are still files
    there. Run from the wrong folder, the export made an empty
    ``kazma-data`` there, read it, and wrote a 1 KB bundle reported as
    written -- one an owner may move and then delete the source of (FA-252).
    """
    if not data_dir.is_dir():
        return f"There is no Kazma data folder at {data_dir}."
    from kazma_core.env_files import env_file_ladder
    from kazma_core.store_registry import STORES

    if any((data_dir / name).is_file() for name in STORES):
        env = data_dir.parent / ".env"
        if (env.is_file() and env.resolve() not in [read.resolve() for read in env_file_ladder()]
                and any(f"KAZMA_{key}" in env.read_text(encoding="utf-8", errors="replace") for key in ("SECRET", "VAULT_KEY", "DATABASE_URL"))):
            return f"The settings file {env} was not read: it names the database and holds the vault's key."
        return None
    return (f"{data_dir} holds no Kazma installation: none of Kazma's stores is there "
            f"(settings backend {backend}).")

# SQLite data files to copy as-is when they exist on disk (WAL-safe copy).
# Path is the kazma_core.paths resolver function name; archive name is the
# filename to use inside the bundle's data/ dir.
#: snapshots.db is not carried (store_registry: a 30-day view of this
#: machine's chats, Time Travel audit TT-05).
_DATA_DBS: list[tuple[str, str]] = [
    ("primary_memory_db", "memory_state.db"),
    ("memory_ops_db", "memory_ops.db"),
    ("swarm_tasks_db", "swarm_tasks.db"),
    ("checkpoints_db", "checkpoints.db"),
    ("knowledge_graph_db", "knowledge_graph.db"),
    ("vault_db_path", "vault.db"),
]

def _data_dir_dbs() -> tuple[str, ...]:
    """Every store the registry says a bundle carries, minus the resolver ones.

    This was a hand-kept tuple of seven names. It had never been told about
    agent_artifacts.db (saved drafts), x_scheduled.db (booked posts would
    never fire on the new machine), x_posts.db (the 30-day duplicate rule
    and post caps would reset), task_ledgers.db, hitl_gates.db, rbac.db,
    audit.db or llm_calls.db — so a migration silently left all of them
    behind. ``kazma_core.store_registry.STORES`` decides now, and
    ``tests/test_store_registry.py`` fails on an undeclared store.
    """
    from kazma_core.store_registry import bundle_store_names

    by_resolver = {arc for _, arc in _DATA_DBS}
    return tuple(n for n in bundle_store_names() if n not in by_resolver)


# SQLite data files resolved by a plain data_dir() join (no dedicated resolver).
_DATA_DIR_DBS = _data_dir_dbs()

# workspaces.db is actually a *table* inside settings.db (per
# stores/workspaces.py). We export it as its own file for path-rewrite
# clarity, by copying settings.db into workspaces.db in the bundle — BUT
# settings.db also holds the ConfigStore settings table. To keep config
# and workspaces path-rewrite concerns separate, we emit a dedicated
# workspaces.db containing ONLY the workspaces table.
_WORKSPACES_BUNDLE_NAME = "workspaces.db"

#: The settings rows, whole, as stored (FA-255); ``importer`` reads the same name.
_SETTINGS_ROWS = "settings_rows.json"

#: Never copied out of a carried folder: Python's caches, and the packages a
#: project installs again from its own lock file.
_SKIP_INSIDE = frozenset({"__pycache__", "node_modules"})


def _database_error(message: str, exc: Exception) -> str:
    # The manifest travels: plain words and a reference, never the diagnostics.
    info = described_error(message, exc, level=logging.WARNING)
    return f"{message} ({info.code}, ref: {info.ref})."


def export_bundle(
    out_path: str | Path,
    *,
    include_assets: bool = True,
    progress: Callable[[str], None] | None = None,
) -> Path:
    """Export the current Kazma installation into a portable bundle.

    Args:
        out_path: destination .zip path (created/overwritten).
        include_assets: include binary asset subdirs (set False for a lean
            config+data-only bundle).
        progress: optional callback receiving human-readable step messages.

    Returns:
        The Path to the written bundle.
    """
    out_path = Path(out_path)
    _log = lambda msg: (logger.info("[migrate:export] %s", msg), progress(msg) if progress else None)  # noqa: E731

    from kazma_core import paths
    from kazma_core.db.backend import is_postgres

    # Before anything that resolves a store path: importing the settings
    # store makes the data folder (its default path is computed at import).
    data_dir = paths.data_dir(create=False)
    source_backend = "postgres" if is_postgres() else "sqlite"
    problem = _installation_problem(data_dir, source_backend)
    if problem:
        raise ExportRefused(
            f"{problem} Run `kazma migrate export` from the install's folder, or set "
            "KAZMA_DATA_DIR to its kazma-data folder and KAZMA_ENV_FILE to its .env. Nothing was written."
        )
    _log(f"Source: data folder {data_dir}, settings backend {source_backend}")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    from kazma_core.config_store import get_config_store
    manifest = Manifest(
        bundle_version=BUNDLE_VERSION,
        source_os=f"{platform.system()} {platform.release()}",
        source_backend=source_backend,
    )

    # ── Build a staging dir, then zip it at the end ────────────────────
    # Sweep any staging dir left behind by a previously-crashed export (the
    # success-path rmtree at the end doesn't run if export raises mid-way, and
    # each run mints a unique timestamp so orphans would otherwise accumulate)
    # (audit finding).
    # Every one of them: an export runs once at a time. The vault key in a
    # leftover's meta.env went into the plain offsite backup (audit
    # 2026-11-10); ``sweep_working_folders`` takes it out first and says so.
    sweep_working_folders(data_dir, ".migrate-export-", max_age_s=-1.0)
    staging = data_dir / f".migrate-export-{int(time.time())}"
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)
    (staging / "data").mkdir(parents=True)

    failures: list[str] = []
    # 1. config.yaml — full settings (vault refs preserved, not plaintext).
    _log("Exporting config (ConfigStore.export_yaml)…")
    try:
        config_yaml = get_config_store().export_yaml()
        (staging / "config.yaml").write_text(config_yaml, encoding="utf-8")
    except Exception as exc:
        failures.append("config could not be exported")
        logger.warning("[migrate:export] config export failed: %s", exc)
    # 1b. The settings ROWS, each whole, as stored (vault pointers, never
    #     plaintext). config.yaml merges every row into one nested document
    #     and the import flattened it back one row per leaf: a revoked grant
    #     or a signed-out session lived on in its leaves (FA-255). The
    #     importer writes these rows, by class, and reads config.yaml only
    #     from an older bundle.
    _log("Exporting settings rows…")
    try:
        import json as _json

        rows = [{"key": key, "value": value, "category": category}
                for category, values in (get_config_store().get_all() or {}).items()
                for key, value in (values or {}).items()]
        (staging / _SETTINGS_ROWS).write_text(_json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    except Exception as exc:
        failures.append("settings rows could not be exported")
        logger.warning("[migrate:export] settings rows export failed: %s", exc)

    # 2. workspaces.db — dedicated file holding ONLY the workspaces table,
    #    so path-rewrite has one clean target.
    _log("Exporting workspaces…")
    try:
        manifest.source_workspace_root = _export_workspaces(staging / "data" / _WORKSPACES_BUNDLE_NAME)
    except Exception as exc:
        failures.append("workspaces could not be exported")
        logger.warning("[migrate:export] workspaces export failed: %s", exc)

    # 2b. The Knowledge Library is its own store, knowledge.db (Knowledge
    #     audit KB-E10), carried with the other data-dir databases below
    #     (``store_registry`` declares it ``bundle``). It used to be copied
    #     out of settings.db into a KB-only settings.db that the importer
    #     could not read (KB-E01).

    manifest.source_data_dir = str(data_dir)

    # 3. SQLite data files — WAL-safe online copy.
    #    One that is a link leading nowhere (its disk is away) is not in the
    #    bundle, and the bundle is not whole.
    away: list[str] = []
    for resolver_name, arc_name in _DATA_DBS:
        try:
            src = Path(getattr(paths, resolver_name)())
        except Exception:
            failures.append(f"{arc_name} could not be located")
            continue
        if not src.exists():
            if src.is_symlink() or not src.parent.exists():
                away.append(src.name)
            continue
        _log(f"Copying {src.name}…")
        if _safe_copy(src, staging / "data" / arc_name):
            manifest.table_counts[arc_name] = _count_tables(src)
        else:
            failures.append(f"{arc_name} could not be copied")

    # 4. Data-dir DBs (no dedicated resolver), then declared families whose
    #    file names are built at runtime (per-tenant checkpoints).
    from kazma_core.store_registry import bundle_family_patterns

    family_files = sorted(
        {p.name for pattern in bundle_family_patterns() for p in data_dir.glob(pattern)}
    )
    for name in (*_DATA_DIR_DBS, *family_files):
        src = data_dir / name
        if src.is_symlink() and not src.exists():
            away.append(name)
        if src.exists():
            _log(f"Copying {name}…")
            if _safe_copy(src, staging / "data" / name):
                manifest.table_counts[name] = _count_tables(src)
            else:
                failures.append(f"{name} could not be copied")

    if manifest.table_counts.get("vault.db", {}).get("secrets") and not (os.environ.get("KAZMA_VAULT_KEY") or "").strip():
        failures.append("the vault's key (set KAZMA_VAULT_KEY)")

    # 5. The shared tables live only in the source database.
    if source_backend == "postgres":
        _dump_postgres_shared_state(staging, manifest, _log)

    # 6. The data dir's other entries, verbatim under assets/: the swarm's
    #    worker registry and templates always; attachments, documents,
    #    exports, images, the default workspace and whatever else the
    #    operator or the agent keeps there unless lean. The store registry
    #    decides (carried_in_bundle); this was a hand-kept list of five
    #    folders, and everything else stayed behind.
    _export_data_dir_files(
        data_dir, staging / "assets", manifest, _log,
        lean=not include_assets, skip=out_path.resolve(), away=sorted(set(away)), failures=failures,
    )

    # 6b. Document store — documents.db (consistent snapshot) + the immutable
    #     content-addressed tree (quarantine/originals/artifacts/manifests).
    #     The tree is content-addressed (no embedded paths), so it is copied
    #     verbatim and restored to the target's document-store root on import.
    _log("Exporting document store…")
    try:
        _export_document_store(staging, manifest, _log)
    except Exception as exc:  # noqa: BLE001 - keep the rest of the bundle
        # A missing quarantine blob used to be logged and then forgotten.
        # verify() treated the zip as valid because the absent file was
        # never hashed. Record the failure so verify refuses the bundle.
        # The document catalog may have failed on the same database connection.
        lost = type(exc).__module__.startswith("psycopg")
        detail = _database_error("Document database unavailable", exc) if lost else str(exc)
        logger.warning("[migrate:export] document store export failed: %s", detail)
        titles = getattr(exc, "titles", "")  # for the person, never for the log
        manifest.table_counts["_document_store"] = {"error": (detail + titles)[:600]}
        _log(f"  ⚠ document store incomplete: {detail}")

    # 7. The target has its own public address.
    if (os.environ.get("KAZMA_PUBLIC_URL") or "").strip():
        _log("The public address stays on this machine. Set KAZMA_PUBLIC_URL separately on the target.")
    meta = {
        "KAZMA_VAULT_KEY": (os.environ.get("KAZMA_VAULT_KEY") or "").strip(),
        "KAZMA_DB_BACKEND_SOURCE": source_backend,
    }
    # From here to the end the staging folder holds the vault key in clear:
    # it is removed whatever happens (audit 2026-11-10: a failed export left
    # it, and the universal backup copied it offsite), and readable by this
    # account only while it is there (the one env-file writer).
    from kazma_core.env_files import write_env_text

    problems = incomplete_parts(manifest.table_counts)
    if problems and out_path.exists():
        out_path = out_path.with_name(f"{out_path.stem}.incomplete-{uuid4().hex[:8]}{out_path.suffix}")
    write_env_text(staging / "meta.env", render_meta_env(meta))
    try:
        _finish_bundle(staging, out_path, manifest, meta, _log)
    finally:
        (staging / "meta.env").unlink(missing_ok=True)

    shutil.rmtree(staging, ignore_errors=True)
    if problems:
        advice = "Fix the reported problems"
        if manifest.table_counts.get("_postgres_dump", {}).get("error"):
            advice = ("Check the database connection and client version, install compatible "
                      "Postgres client tools or set KAZMA_DB_CONTAINER (PATH takes precedence)")
        raise ExportRefused("\n".join(problems) + f"\nYou can delete the incomplete bundle at {out_path}. "
                            f"Keep the source installation. {advice}, then export again.")
    _log(f"Bundle written: {out_path} ({out_path.stat().st_size // 1024} KB)")
    return out_path


def _finish_bundle(staging: Path, out_path: Path, manifest: Manifest,
                   meta: dict[str, str], _log: Callable[[str], object]) -> None:
    """Steps 8-10 of :func:`export_bundle`: path map, manifest, the zip."""
    manifest.vault_key_fingerprint = vault_key_fingerprint(meta["KAZMA_VAULT_KEY"])

    # 8. pathmap.json — source root/data dir for import-time translation.
    pm = PathMap()
    if manifest.source_workspace_root:
        pm.add(manifest.source_workspace_root, manifest.source_workspace_root)  # target filled on import
    (staging / "pathmap.json").write_text(pm.to_json(), encoding="utf-8")

    # 9. manifest.json — hash every staged file, then write the manifest last.
    _log("Hashing files for manifest…")
    for fpath in staging.rglob("*"):
        if fpath.is_file():
            rel = fpath.relative_to(staging).as_posix()
            manifest.file_hashes[rel] = sha256_file(fpath)
    atomic_write_text(staging / "manifest.json", manifest.to_json())

    # 10. Zip the staging dir → final bundle. It holds the vault AND its key
    #     (meta.env, by design: §18A), so it is readable by this account
    #     only from its first byte -- an empty file restricted, then filled,
    #     then renamed into place -- or it is not written at all.
    from kazma_core.security.file_access import create_private

    _log(f"Compressing bundle → {out_path.name}…")
    partial = out_path.with_name(f".{out_path.name}.partial")
    partial.unlink(missing_ok=True)
    try:
        if not create_private(partial):
            raise ExportRefused(
                f"The bundle holds the vault key, and {out_path.parent} does not let Kazma make "
                "a file only this account can read. Export to a folder on a local disk "
                "(--out). Nothing was written."
            )
        with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for fpath in sorted(staging.rglob("*")):
                if fpath.is_file():
                    zf.write(fpath, fpath.relative_to(staging).as_posix())
        os.replace(partial, out_path)
    finally:
        partial.unlink(missing_ok=True)

    # Re-hash manifest.json after writing it (it wasn't in file_hashes yet).
    # Append-correction: write manifest hashes inclusively by re-zipping is
    # wasteful; instead, include manifest's own hash via a second pass only
    # if strict integrity demands it. For v1 the importer verifies every
    # *data* file's hash; manifest self-hash is a known small gap.


# ── Helpers ───────────────────────────────────────────────────────────────


def _export_data_dir_files(
    data_dir: Path,
    dest: Path,
    manifest: Manifest,
    log: Callable[[str], object],
    *,
    lean: bool,
    skip: Path,
    away: list[str] | None = None,
    failures: list[str] | None = None,
) -> None:
    """Copy every data-dir entry a bundle carries into *dest* (``assets/``).

    A file that cannot be read is recorded in the manifest, and ``verify``
    then refuses the bundle: a migration that leaves a file behind without a
    word is what this replaced. A file that vanished between the listing and
    the copy was not there to carry. A link directly in the data dir is the
    install's own layout and what it leads to is carried; below, links are
    never followed (one in the workspace can point anywhere on the machine)
    and each one is named (``links_left_out``), special files are not
    data, and *skip* -- the bundle being written, should the operator put it
    inside the data dir -- is never copied into itself. *away* are the
    databases the bundle should hold whose link leads nowhere.
    """
    from kazma_core.backup.data_files import NAMED, named
    from kazma_core.store_registry import carried_in_bundle
    from kazma_core.workspace.real_paths import inside, is_linked

    failures = list(failures or ())
    links: list[str] = list(away or ())
    failures += [f"{name} (a link that leads nowhere: is its disk away?)" for name in away or ()]
    root = data_dir.resolve()
    for item in sorted(root.iterdir()):
        if not carried_in_bundle(item.name, lean=lean):
            continue
        if is_linked(item) and (not item.exists() or inside(root, item)):
            links.append(item.name)  # it leads nowhere, or to the folder the bundle is made in
            continue
        log(f"Copying {item.name}{'/' if item.is_dir() else ''}…")
        _copy_carried(item, dest / item.name, item.name, failures, skip, links)
    if links:
        logger.warning("[migrate:export] %d link(s) are left out: %s", len(links), named(links))
        manifest.links_left_out = links[:NAMED]
        log(f"  ⚠ {len(links)} link(s) are left out, and what they lead to is not in the bundle: {named(links, most=5)}")
    if failures:
        logger.warning(
            "[migrate:export] %d part(s) are missing: %s",
            len(failures), ", ".join(failures[:20]),
        )
        manifest.table_counts["_files"] = {
            "error": f"{len(failures)} part(s) are missing: " + ", ".join(failures[:10])
        }
        log(f"  ⚠ {len(failures)} part(s) are missing")


def _copy_carried(src: Path, dest: Path, rel: str, failures: list[str], skip: Path, links: list[str]) -> None:
    """Copy one carried file or folder; what cannot be read goes in *failures*
    and every link left out in *links*."""
    from kazma_core.backup.data_files import links_below
    from kazma_core.workspace.real_paths import own_files

    if not src.is_dir():
        _copy_file(src, dest, rel, failures, skip)
        return
    unread: list[Path] = []
    folders: list[Path] = []
    for child in own_files(src, unreadable=unread, folders_seen=folders, keep=lambda p: p.name not in _SKIP_INSIDE):
        inside = child.relative_to(src)
        _copy_file(child, dest / inside, f"{rel}/{inside.as_posix()}", failures, skip)
    for folder in folders:
        (dest / folder.relative_to(src)).mkdir(parents=True, exist_ok=True)
    links += [f"{rel}/{link.relative_to(src).as_posix()}"
              for link in links_below(folders, keep=lambda p: p.name not in _SKIP_INSIDE)]
    failures += [f"{rel}/{folder.relative_to(src).as_posix()}/ (it could not be read)"
                 for folder in unread if os.path.lexists(folder)]


def _copy_file(src: Path, dest: Path, rel: str, failures: list[str], skip: Path) -> None:
    if not src.is_file() or src == skip:
        return
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        from kazma_core.backup.data_files import copy_asset

        copy_asset(src, dest)
    except OSError as exc:
        if src.exists():
            failures.append(f"{rel} ({exc.strerror or exc})")


def _safe_copy(src: Path, dest: Path) -> bool:
    """WAL-safe online copy of a SQLite DB (reuses the memory backup primitive)."""
    from kazma_core.memory.backup import _backup_one

    dest.parent.mkdir(parents=True, exist_ok=True)
    return _backup_one(src, dest)


def _count_tables(db_path: Path) -> dict[str, int]:
    """Row counts per table in a SQLite DB (for the manifest's verify report)."""
    counts: dict[str, int] = {}
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
            # A table name holding ``"`` closed the quoting early: the count
            # failed (-1, which ``verify`` then reports) or ran other SQL. One
            # quoting rule with the importer (audit 2026-10-26 AUD-095, the
            # AUD-028 sibling).
            from kazma_core.migration.path_rewrite import _quote_ident

            for (name,) in rows:
                try:
                    counts[name] = conn.execute(f"SELECT COUNT(*) FROM {_quote_ident(name)}").fetchone()[0]
                except sqlite3.OperationalError:
                    counts[name] = -1
        finally:
            conn.close()
    except sqlite3.DatabaseError as exc:
        logger.warning("[migrate:export] count failed for %s: %s", db_path.name, exc)
    return counts


def _export_workspaces(dest: Path) -> str:
    """Write a SQLite file containing only the ``workspaces`` table, each row with its
    space. Returns the folder in use, with Spaces on the owner's ("" for none).

    Reads via WorkspaceStore (backend-agnostic) so it works under Postgres too.
    """
    from kazma_core.spaces.scope import OWNER_ACCOUNT_ID, OWNER_SPACE_ID, bind_scope
    from kazma_core.stores.workspaces import WorkspaceStore

    store = WorkspaceStore()
    workspaces = store.rows_of_every_space()
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    conn = sqlite3.connect(str(dest))
    try:
        conn.execute(
            """
            CREATE TABLE workspaces (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, root_path TEXT NOT NULL,
                created_at TEXT NOT NULL, is_active INTEGER NOT NULL DEFAULT 0,
                repo_url TEXT, owner TEXT, repo TEXT, default_branch TEXT, is_github INTEGER,
                space_id TEXT NOT NULL DEFAULT 'default'
            )
            """
        )
        for w in workspaces:
            conn.execute(
                "INSERT INTO workspaces "
                "(id,name,root_path,created_at,is_active,repo_url,owner,repo,default_branch,is_github,space_id) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    w["id"], w["name"], w["root_path"], w["created_at"],
                    1 if w.get("is_active") else 0,
                    w.get("repo_url"), w.get("owner"), w.get("repo"),
                    w.get("default_branch"), 1 if w.get("is_github") else (None if w.get("is_github") is None else 0),
                    w["space_id"],
                ),
            )
        conn.commit()
    finally:
        conn.close()
    with bind_scope(OWNER_SPACE_ID, OWNER_ACCOUNT_ID):
        return (store.get_active_workspace() or {}).get("root_path") or ""


def _export_document_store(
    staging: Path, manifest: Manifest, _log: Callable[[str], None]
) -> None:
    """Copy documents.db (consistent snapshot) + the content tree into the bundle.

    documents.db is snapshotted FIRST (read lock → point-in-time), then the
    referenced content-addressed files are copied — every blob a snapshot row
    references already exists on disk (files precede rows), so the pair is
    consistent. The tree carries no embedded paths, so it needs no rewrite.
    """
    from kazma_core.documents.backup import UNSUPPORTED_SHAPE, installed_document_backends
    from kazma_core.documents.config import get_document_storage_root

    # Where the catalog is decides what travels (DOC-A7, 2026-10-13). The
    # CLI has no running service, and the old check asked only the service:
    # a Postgres store exported as its empty local documents.db, and the
    # bundle carried none of its files.
    metadata, jobs = installed_document_backends()
    if metadata == "postgres" and jobs != "postgres":
        raise RuntimeError(UNSUPPORTED_SHAPE)
    root = Path(get_document_storage_root())
    dsn = ""
    if "postgres" in (metadata, jobs):
        from kazma_core.db.backend import get_database_url

        dsn = get_database_url() or ""
        if not dsn:
            raise RuntimeError(
                "document_backup_backend_unsupported: the document store is on Postgres "
                "but no database URL is set"
            )
    if metadata == "postgres":
        _export_postgres_document_content(dsn, root, staging, manifest, _log)
        return
    db_src = root / "documents.db"
    if not root.exists() and (os.path.lexists(root) or not root.parent.exists()):
        raise RuntimeError("its folder is not there: is its disk away?")
    if not db_src.exists():
        _log("  (no documents.db — skipping document store)")
        return

    dest_root = staging / "document-store"
    dest_root.mkdir(parents=True, exist_ok=True)
    # 1) Consistent DB snapshot into the bundle's data/ dir.
    db_dest = staging / "data" / "documents.db"
    if not _safe_copy(db_src, db_dest):
        # A bundle without its catalog is not the store (recheck 9, the
        # failure matrix): the export went on, said it was done, and the
        # import restored files no catalog named.
        raise RuntimeError("the document catalog could not be copied into the bundle")
    manifest.table_counts["documents.db"] = _count_tables(db_src)

    # 2) Copy referenced content + manifests verbatim (hashed by the manifest
    #    pass, so integrity is verified on import).
    try:
        from kazma_core.documents.backup import (
            _read_references,
            copy_object,
            object_places,
            promoted_versions_from_postgres,
            say_left_out,
            unresolved_versions,
        )
        from kazma_core.documents.storage import blob_rels, first_present, manifest_rels

        # A Postgres queue beside the SQLite catalog holds the promotions
        # (read after the snapshot: a superset). The queue itself travels in
        # data/postgres.dump.
        promoted = promoted_versions_from_postgres(dsn) if jobs == "postgres" else None
        # The bundle's copy is a snapshot (opened immutable, AUD-116); the
        # live database, read when the copy failed, is not.
        refs, versions = _read_references(
            db_dest if db_dest.exists() else db_src, promoted_versions=promoted,
            snapshot=db_dest.exists(),
        )
        blob_count = 0
        missing_blobs: list[str] = []
        damaged: list[str] = []
        # Each file goes into the bundle where the live store keeps it (Spaces
        # S1-12): the root, for every tenant before Spaces is enforced; a
        # space's folder after. Each is checked against its digest as it is
        # copied (``copy_object``): the bundle's own hashes are of the copy.
        for tenant, sha, kind in refs:
            places = object_places(blob_rels, tenant, kind, sha)
            if places is None:
                continue
            rel = first_present(root, places)
            src = root / rel
            if not src.is_file():
                missing_blobs.append(rel)
                continue
            # A damaged copy never stands at its name in a bundle (recheck 9).
            if not copy_object(src, dest_root / rel, rel, keep_damaged=False, roots=(root, dest_root))[1]:
                damaged.append(rel)
            blob_count += 1
        if missing_blobs:
            from contextlib import closing
            from kazma_core.documents.backup import _open_snapshot
            with closing(_open_snapshot(db_dest)) as catalog:
                _missing_documents(catalog, set(missing_blobs))
        manifest_count = 0
        # Settled as needing reprocessing, a version requires no parse: a
        # damaged one is left out of the bundle (recheck 7, B2).
        unresolved = unresolved_versions(db_dest if db_dest.exists() else db_src, snapshot=db_dest.exists(),
                                         dsn=dsn if jobs == "postgres" else "")
        left_out: list[str] = []
        for tenant, doc_id, ver_id in versions:
            places = object_places(manifest_rels, tenant, doc_id, ver_id)
            if places is None:
                continue
            rel = first_present(root, places)
            src = root / rel
            if not src.is_file():
                continue
            if not copy_object(src, dest_root / rel, rel, keep_damaged=False, roots=(root, dest_root))[1]:
                if (str(tenant), str(doc_id), str(ver_id)) in unresolved:
                    left_out.append(rel)  # never put in place: nothing to take out
                    continue
                damaged.append(rel)
            manifest_count += 1
        say_left_out("migrate:export", left_out)
        if damaged:
            raise RuntimeError(
                "document store has damaged file(s) that do not match their digest: "
                + ", ".join(damaged[:3])
            )
        manifest.table_counts["_document_store"] = {
            "blobs": blob_count,
            "manifests": manifest_count,
        }
        _log(f"  document store: {blob_count} blob(s), {manifest_count} manifest(s)")
    except Exception as exc:
        logger.warning("[migrate:export] document content copy failed: %s", exc)
        raise


def _missing_documents(catalog, missing: set[str]) -> None:
    from kazma_core.documents.backup import object_places
    from kazma_core.documents.storage import blob_rels, manifest_rels

    rows = catalog.execute("""
        SELECT d.tenant_id,d.id,d.title,r.ver,b.storage_kind,b.sha256 FROM documents d
        JOIN (SELECT tenant_id,document_id,id AS ver,source_blob_id AS blob FROM document_versions
              UNION ALL SELECT tenant_id,document_id,NULL,blob_id FROM document_artifacts) r
          ON r.tenant_id=d.tenant_id AND r.document_id=d.id
        LEFT JOIN document_blobs b ON b.tenant_id=r.tenant_id AND b.id=r.blob
        WHERE d.deleted_at IS NULL ORDER BY d.title,d.id""")
    titles = {}
    for tenant, doc, title, ver, kind, sha in rows:
        places = set(object_places(manifest_rels, tenant, doc, ver) or ()) if ver else set()
        if sha:
            places.update(object_places(blob_rels, tenant, kind, sha) or ())
            if ver and kind == "quarantine":
                places.update(object_places(blob_rels, tenant, "originals", sha) or ())
        if places & missing:
            shown = "".join(c if c.isprintable() else " " for c in str(title))
            titles[tenant, doc] = " ".join(shown.split())[:60] or doc
    error = RuntimeError(f"document store is incomplete: {len(titles)} document(s) missing a referenced blob or "
                         "manifest. Put the files back or delete these documents and export again")
    error.titles = ": " + ", ".join(list(titles.values())[:5])
    raise error


def _export_postgres_document_content(
    dsn: str, root: Path, staging: Path, manifest: Manifest, _log: Callable[[str], None]
) -> None:
    """The content files a Postgres document catalog references.

    The catalog itself is in ``data/postgres.dump``, taken BEFORE this step,
    so the references read now are a superset of the dump's (blobs are
    immutable and written before their rows). A referenced blob or required
    manifest that is gone fails the export (verify then refuses the bundle).
    """
    import psycopg
    from psycopg.rows import dict_row

    from kazma_core.documents.backup import copy_object, say_left_out
    from kazma_core.documents.backup_pg import _snapshot_references, held_paths

    with psycopg.connect(dsn, row_factory=dict_row) as conn, conn.cursor() as cur:
        refs = _snapshot_references(cur)
    dest_root = staging / "document-store"
    copied = 0
    missing: list[str] = []
    damaged: list[str] = []
    left_out: list[str] = []
    held = held_paths(root, refs)  # where the live store keeps each file
    for places in sorted(refs["blobs"] | refs["manifests"]):
        rel = held[places]
        src = root / rel
        if not src.is_file():
            if places in refs["blobs"] or places in refs["required_manifests"]:
                missing.append(rel)
            continue
        # Checked against its digest as it is copied (``copy_object``); a
        # damaged copy never stands at its name (recheck 9).
        if not copy_object(src, dest_root / rel, rel, keep_damaged=False, roots=(root, dest_root))[1]:
            if places in refs["unresolved_manifests"] and places not in refs["blobs"]:
                # Settled as needing reprocessing: not required, left out (recheck 7, B2).
                left_out.append(rel)
                continue
            damaged.append(rel)
        copied += 1
    say_left_out("migrate:export", left_out)
    if missing:
        with psycopg.connect(dsn) as catalog:
            _missing_documents(catalog, set(missing))
    if damaged:
        raise RuntimeError(
            "document store has damaged file(s) that do not match their digest: " + ", ".join(damaged[:3])
        )
    manifest.table_counts["_document_store"] = {"files": copied, "catalog": "postgres"}
    _log(f"  document store: {copied} file(s); the catalog is in data/postgres.dump")


def _dump_postgres_shared_state(
    staging: Path,
    manifest: Manifest,
    _log: Callable[[str], None],
) -> None:
    """Dump the Postgres DB into the bundle as a custom-format dump file.

    v2: replaces the v1 no-op stub. When the source backend is Postgres, the
    shared-state tables (kazma_settings, kazma_chat_sessions, checkpoints,
    checkpoint_blobs, checkpoint_writes, kazma_swarm_tasks, etc.) live in
    Postgres, NOT in the on-disk SQLite files. This runs ``pg_dump -Fc`` and
    writes ``data/postgres.dump`` into the bundle so the importer can
    ``pg_restore`` it into a target Postgres.

    Keep an incomplete archive for inspection, but refuse the move.
    """
    from kazma_core.db.backend import get_database_url
    from kazma_core.db.pg_backup import _is_valid_dump
    from kazma_core.migration.pg_bridge import PgToolNotFound, dump_database

    dest = staging / "data" / "postgres.dump"
    try:
        dsn = get_database_url()
        if not dsn:
            reason = _PG_FAILURES["address"]
        else:
            # Bridge progress includes the host and stderr can contain the DSN.
            _log("  Running pg_dump (this may take a minute for large DBs)...")
            written = dump_database(dsn, dest)
            if written == dest and _is_valid_dump(dest):
                size = dest.stat().st_size
                manifest.table_counts["_postgres_dump"] = {"bytes": size, "mb": round(size / (1024 * 1024), 1)}
                _log(f"  Postgres dump: {size // (1024 * 1024)} MB")
                return
            reason = _PG_FAILURES["invalid"]
    except PgToolNotFound as exc:
        logger.warning("[migrate:export] pg_dump unavailable: %s", exc)
        reason = _PG_FAILURES["missing"]
    except Exception as exc:
        reason = _database_error(_PG_FAILURES["failed"], exc)

    dest.unlink(missing_ok=True)
    manifest.table_counts["_postgres_dump"] = {"error": reason}
    logger.warning("[migrate:export] Postgres dump incomplete: %s", reason)
