"""Native SQLite streaming backups for the V2 memory databases.

Uses Python's built-in :meth:`sqlite3.Connection.backup` (the Online
Backup API) — no external Go binaries, no ``sqlite3`` CLI required.
This is the correct way to copy a WAL-mode database while it is in use:
the backup holds a read transaction and sees a consistent snapshot
without blocking writers.

Backups are written to :func:`kazma_core.paths.backups_dir` with a
timestamped filename and a configurable retention cap. Both the primary
(``memory_state.db``) and operational (``memory_ops.db``) databases are
backed up on each call.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

__all__ = ["perform_native_backups", "prune_old_backups", "backup_one", "restore_memory_backup"]

# Default retention: keep the most recent N backups per database.
_DEFAULT_RETENTION = 10


def backup_one(src_path: Path, dest_path: Path) -> bool:
    """Stream-copy one database via the Online Backup API.

    Returns True on success.  ``pages=100`` batches the copy to avoid
    holding a long lock; ``sleep`` yields between batches so concurrent
    writers are not starved. Reusable by callers outside the memory
    subsystem (e.g. the migration importer's pre-swap safety backup).
    """
    return _backup_one(src_path, dest_path)


def _backup_one(src_path: Path, dest_path: Path) -> bool:
    """Stream-copy one database via the Online Backup API (internal impl).

    Kept as a private alias so existing call sites (and the migration
    engine) keep working; new external callers should prefer
    :func:`backup_one`.
    """
    try:
        # One step (db/sqlite_snapshot.py, Memory audit M19): the batched copy
        # restarted on every write and finished only in a quiet window.
        from kazma_core.db.sqlite_snapshot import snapshot_to_new_file

        # Whole or absent: rehydrate reads these backups (the 294a3cf02 review).
        snapshot_to_new_file(src_path, dest_path)
        return True
    except Exception as exc:
        logger.warning("[backup] failed for %s → %s: %s", src_path, dest_path, exc)
        # Don't leave a half-written backup lying around.
        try:
            dest_path.unlink(missing_ok=True)
        except Exception:
            logger.debug("[backup] could not remove the half-written %s", dest_path, exc_info=True)
        return False


def perform_native_backups(*, retention: int = _DEFAULT_RETENTION) -> list[Path]:
    """Back up both V2 memory databases to the backups directory.

    Args:
        retention: Keep at most this many most-recent backups per DB.
            Older copies beyond the cap are pruned after a successful run.

    Returns:
        List of backup file paths actually written (empty if a DB file
        does not exist yet — e.g. before first use).
    """
    from kazma_core.paths import backups_dir, memory_ops_db, primary_memory_db

    out_dir = backups_dir()
    timestamp = int(time.time())
    written: list[Path] = []

    for db_path_str in (primary_memory_db(), memory_ops_db()):
        db_path = Path(db_path_str)
        if not db_path.exists():
            logger.debug("[backup] skip %s (does not exist yet)", db_path.name)
            continue
        dest = out_dir / f"{db_path.stem}_{timestamp}.db"
        if _backup_one(db_path, dest):
            written.append(dest)
            logger.info("[backup] %s → %s", db_path.name, dest.name)

    if written:
        prune_old_backups(retention=retention)
    return written


def prune_old_backups(*, retention: int = _DEFAULT_RETENTION) -> int:
    """Delete oldest backups beyond the retention cap, per database stem.

    Matches files named ``<stem>_<timestamp>.db`` in the backups dir.
    Returns the number of files deleted.
    """
    from kazma_core.paths import backups_dir

    out_dir = backups_dir()
    deleted = 0
    # Only the two memory DBs are backed up here; restrict to their stems so
    # an unrelated *_<digits>.db file in backups_dir() (e.g. an export) isn't
    # grouped and pruned if its "group" exceeded retention (audit finding).
    _known_prefixes = {"memory_state", "memory_ops"}
    # Group by the prefix before the final _<timestamp>.db
    groups: dict[str, list[Path]] = {}
    for f in out_dir.glob("*_*.db"):
        # stem like "memory_state_1234567890" → prefix "memory_state"
        name = f.stem  # e.g. memory_state_1234567890
        # Split off the trailing integer timestamp
        parts = name.rsplit("_", 1)
        if len(parts) != 2 or not parts[1].isdigit():
            continue
        prefix = parts[0]
        if prefix not in _known_prefixes:
            continue
        groups.setdefault(prefix, []).append(f)

    for prefix, files in groups.items():
        if len(files) <= retention:
            continue
        # Sort by mtime descending; keep newest `retention`, delete the rest
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for stale in files[retention:]:
            try:
                stale.unlink()
                deleted += 1
                logger.debug("[backup] pruned old backup %s", stale.name)
            except Exception:
                logger.warning(
                    "[backup] could not prune old backup %s; old backups will pile up", stale, exc_info=True,
                )
    return deleted


def _bring_schema_up_to_date(path: Path) -> None:
    """Give a restored copy this build's schema before anything reads it.

    A backup may come from an older build, or from before a table was first
    needed; every module that sets the schema up does it once per file per
    process (``forget._open``, ``profile``, the Memory API), so none of them
    looks again after the file under it is replaced. The memory soak's 420th
    cycle restored such a copy and the forget catch-up failed on a missing
    ``memory_forget_applied`` (2026-10-15).
    """
    import sqlite3

    from kazma_core.memory.schema_v2 import ensure_primary_schema

    conn = sqlite3.connect(str(path), timeout=30)
    try:
        ensure_primary_schema(conn)
    finally:
        conn.close()


class NotAMemoryBackup(ValueError):
    """The file named is not a copy of the memory database: restoring it
    would put another database (the operations one: its queue and audit
    log) in the memory's place, every memory gone."""


#: Tables the memory database holds and the operations database does not.
_MEMORY_TABLES = frozenset({"beliefs", "episodes", "entities"})


def _memory_backup_prefix() -> str:
    """The name every backup of the memory database starts with
    (``<stem>_<timestamp>.db``, ``perform_native_backups``)."""
    from kazma_core.paths import primary_memory_db

    return Path(primary_memory_db()).stem


def _memory_backup_stamp(name: str) -> int | None:
    """The timestamp of the memory database's backup *name*
    (``memory_state_<timestamp>.db``), or None. The stamp is ASCII digits
    as ``perform_native_backups`` writes it (``int(time.time())``): Unicode
    digits (Arabic-Indic, superscripts) answered ``isdigit()`` too."""
    stem, dot, ext = str(name or "").rpartition(".")
    prefix, _, stamp = stem.rpartition("_")
    if not (dot and ext == "db" and prefix == _memory_backup_prefix()):
        return None
    if not (stamp.isascii() and stamp.isdigit()) or len(stamp) > 20 or str(int(stamp)) != stamp:
        return None
    return int(stamp)


def is_memory_backup_name(name: str) -> bool:
    """Whether *name* is a backup of the memory database by its name:
    ``memory_state_<timestamp>.db``, never the operations database's
    ``memory_ops_<timestamp>.db`` beside it."""
    return _memory_backup_stamp(name) is not None


def memory_backup_files() -> list[Path]:
    """List and restore only regular copies found directly in the backup directory."""
    from kazma_core.paths import backups_dir

    root = Path(backups_dir()).resolve()
    return [
        p for p in root.glob("memory_*_*.db")
        if is_memory_backup_name(p.name) and not p.is_symlink()
        and p.is_file() and p.resolve().parent == root
    ]


def memory_backup_path(name: str) -> Path | None:
    """Where the memory database's backup a request names is, or None.

    The file name is made again from its timestamp (the integer's own text)
    and the memory database's name, inside ``backups_dir()``: no text the
    request sent becomes part of a path (AGENTS.md section 66, as
    ``universal._backup_dir_name`` does for the universal backups)."""
    stamp = _memory_backup_stamp(name)
    if stamp is None:
        return None
    from kazma_core.paths import backups_dir

    return Path(backups_dir()) / f"{_memory_backup_prefix()}_{stamp}.db"


def _is_memory_backup(path: Path) -> bool:
    """Whether the file at *path* holds the memory database's own tables,
    read without writing anything (``immutable=1``)."""
    import sqlite3

    try:
        from kazma_core.db.sqlite_session import connect_read_only

        conn = connect_read_only(path, snapshot=True)  # a backup file: no one writes it
    except (OSError, ValueError, sqlite3.Error):
        return False
    try:
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    except sqlite3.Error:
        return False
    finally:
        conn.close()
    return _MEMORY_TABLES <= names


class ForgetsPending(RuntimeError):
    """A private copy still holds what a forget has to take out: nothing was restored."""

    def __init__(self, pending: int) -> None:
        self.pending = pending
        super().__init__(f"Memory restore refused with {pending} forgets pending")


#: One restore at a time: they share the private copy's folder.
_restore_lock = threading.Lock()


def _private_folder(live: Path) -> Path:
    """Where a restore prepares its copy (``store_registry.DATA_DIR_ENTRIES``)."""
    return live.with_name(f".{live.name}.restore")


def _remove_private_copy(live: Path) -> None:
    from kazma_core.security.low_integrity_folders import is_reparse_point

    import shutil

    folder = _private_folder(live)
    if is_reparse_point(folder):
        raise OSError("The memory restore's folder is a link")
    if folder.exists():
        shutil.rmtree(folder)


def _drop_private_copy(live: Path) -> None:
    """Remove the copy when that works now. Another program may hold it open; memory
    doesn't depend on it, and the next pass tries again (:func:`clear_unfinished_restore`)."""
    try:
        _remove_private_copy(live)
    except OSError as exc:
        logger.warning("[memory] the restore's private copy stays until the next pass: %s", type(exc).__name__)


def clear_unfinished_restore() -> None:
    """Remove the private copy of a restore that was cut off; a running one keeps its own."""
    from kazma_core.paths import primary_memory_db

    if _restore_lock.acquire(blocking=False):
        try:
            _drop_private_copy(Path(primary_memory_db()))
        finally:
            _restore_lock.release()


def _prepare_and_copy(src: Path, live: Path) -> int:
    """Bring *src* up to date in a private copy, forgets first, then put it over *live*
    in one step. Raises :class:`ForgetsPending`, *live* untouched, while one still waits.
    The copy has a folder of its own, so that SQLite's side files are private too."""
    import sqlite3
    from contextlib import closing

    from kazma_core.config_store import apply_sqlite_pragmas
    from kazma_core.data_folder import _free_bytes
    from kazma_core.db.sqlite_snapshot import snapshot_copy
    from kazma_core.memory import forget
    from kazma_core.security.file_access import create_private, restrict_to_owner

    folder = _private_folder(live)
    stage = folder / live.name
    with _restore_lock:
        _remove_private_copy(live)
        free = _free_bytes(live.parent)
        # Room for the copy and for what SQLite writes beside the live file.
        if free is not None and free < 2 * src.stat().st_size:
            raise OSError("Insufficient space for a private memory copy")
        folder.mkdir(mode=0o700)
        try:
            if not restrict_to_owner(folder) or not create_private(stage):
                raise PermissionError("Cannot make a private memory copy")
            snapshot_copy(src, stage)
            _bring_schema_up_to_date(stage)
            with closing(sqlite3.connect(str(stage), timeout=30)) as conn:
                conn.row_factory = sqlite3.Row
                apply_sqlite_pragmas(conn)
                journal = forget.converge(conn)["journal"]
                if journal["pending"]:
                    raise ForgetsPending(journal["pending"])
            snapshot_copy(stage, live)
            return journal["applied"]
        finally:
            _drop_private_copy(live)


def restore_memory_backup(src: Path, *, reconcile_budget_s: float = 120.0) -> dict[str, Any]:
    """Restore the memory database from one of these backups, and catch up.

    Refused (``NotAMemoryBackup``) before anything is copied when *src* does
    not hold the memory database's tables: the Memory page listed the
    operations database's backups beside it, and restoring one replaced
    every memory with the task queue (2026-11-18).

    Every forget made since the backup is applied to a private copy first
    (:func:`_prepare_and_copy`); only then the copy goes over the live file, in
    one step (``db/sqlite_snapshot``). Then what a start would do, at once
    rather than at the next 15-minute pass:

    * the forget journal once more, for a forget made in the meantime;
    * turn reconcile reads the chat store from the restored copy's own
      cursor (``turn_reconcile.read_state``) and writes the turns since the
      backup back as memories. What is lost is only what never was a chat
      turn (an agent's saved note since the backup). A large gap goes on at
      the next pass (``more``);
    * the Neo4j copy of the graph, when there is one, is compared in full by
      the next graph sync pass (``graph_sync.mark_full_due``): it holds the
      facts written since the backup, and its queue knows nothing of them.

    Measured by ``tests/test_memory_restore_drill.py`` (RPO and RTO).
    """
    from kazma_core.memory import forget
    from kazma_core.memory.turn_reconcile import run_turn_reconcile_pass
    from kazma_core.paths import primary_memory_db

    from kazma_core.memory.graph_sync import mark_full_due

    if not _is_memory_backup(Path(src)):
        raise NotAMemoryBackup(f"{Path(src).name} is not a backup of the memory database")
    started = time.monotonic()
    applied = _prepare_and_copy(Path(src), Path(primary_memory_db()))
    # The Neo4j copy holds the facts written since the backup: the next graph
    # sync pass compares every fact (the queue knows nothing of them).
    mark_full_due("memory restored")
    journal = forget.converge()["journal"]
    reconcile = run_turn_reconcile_pass(time_budget_s=reconcile_budget_s)
    return {
        "forgets_applied": applied + journal["applied"],
        "forgets_pending": journal["pending"],
        "turns_rebuilt": int(reconcile.get("turns_written") or 0),
        "more": not reconcile.get("done", True),
        "seconds": round(time.monotonic() - started, 3),
    }
