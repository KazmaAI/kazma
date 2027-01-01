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

import errno
import logging
import os
import sqlite3
import threading
import time
from contextlib import closing, suppress
from pathlib import Path
from typing import Any

from kazma_core.memory.fts_health import INDEX, WHOLE, condition, rebuild_damaged

logger = logging.getLogger(__name__)

__all__ = ["perform_native_backups", "prune_old_backups", "backup_one", "restore_memory_backup"]

# Default retention: keep the most recent N backups per database.
_DEFAULT_RETENTION = 10

_found: dict[str, str] = {}  # the last look's answer by file name (fts_health.condition): a look reads the whole file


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
        # snapshot_to_new_file owns the temporary file. The destination
        # can be a complete snapshot made earlier in the same second.
        return False


class _BackupResult(list[Path]):
    def __init__(self) -> None:
        super().__init__()
        self.failed: list[str] = []
        self.absent: list[str] = []
        self.copied: dict[str, str] = {}

    @property
    def outcome(self) -> str:
        if "memory_state" in self.copied and not self.failed:
            return "complete"
        return "partial" if self.copied else "nothing"

    @property
    def status(self) -> str:
        if self.outcome == "complete":
            return "success"
        if not self.failed:
            return "skipped"
        return "partial" if "memory_state" in self.copied else "failed"

    @property
    def message_key(self) -> str:
        if self.status == "success":
            return "memory.page.backup_made"
        if self.status == "skipped":
            return "memory.page.backup_empty"
        if self.status == "partial":
            return "memory.page.backup_state_only"
        if "memory_ops" in self.copied:
            return "memory.page.backup_queue_only"
        if self.absent:
            return "memory.page.backup_state_failed" if "memory_state" in self.failed else "memory.page.backup_queue_failed"
        return "memory.page.backup_nothing"


def _restorable(path: Path) -> bool:
    return is_memory_backup_name(path.name) and not path.is_symlink() and bool(_memory_backup_bytes(path, whole=True))


def saved_memory_available(name: str) -> bool:
    """Check a previous attempt's restore point before finishing the job."""
    path = memory_backup_path(name)
    return path is not None and _restorable(path)


def perform_native_backups(*, retention: int = _DEFAULT_RETENTION, pending: list[str] | None = None,
                           copied: dict[str, str] | None = None) -> _BackupResult:
    """Back up both V2 memory databases to the backups directory.

    Args:
        retention: Keep this many recent backups per DB and always the newest restorable memory.
        pending: On retry, only copy the database names in the last result's failed list.
        copied: Names already saved and checked by this job.

    Returns:
        List of backup file paths actually written (empty if a DB file
        does not exist yet — e.g. before first use).
    """
    from kazma_core.paths import backups_dir, memory_ops_db, primary_memory_db

    out_dir = backups_dir()
    timestamp = int(time.time())
    written = _BackupResult()
    if pending is not None and copied:
        written.copied.update({name: file for name, file in copied.items() if name not in pending})

    for name, db_path_str in (("memory_state", primary_memory_db()), ("memory_ops", memory_ops_db())):
        if pending is not None and name not in pending:
            continue
        db_path = Path(db_path_str)
        if not db_path.exists() and not db_path.is_symlink():
            if pending is not None:
                written.failed.append(name)
            else:
                written.absent.append(name)
            logger.debug("[backup] skip %s (does not exist yet)", db_path.name)
            continue
        dest = out_dir / f"{db_path.stem}_{timestamp}.db"
        if not _backup_one(db_path, dest):
            written.failed.append(name)
        elif name == "memory_state" and not _restorable(dest):
            logger.warning("[backup] memory copy did not pass the restore check")
            written.failed.append(name)
        else:
            written.append(dest)
            written.copied[name] = dest.name
            logger.info("[backup] %s → %s", db_path.name, dest.name)
        if name == "memory_state":
            rebuild_damaged(_found.get(dest.name))  # an index that was: the job's next try makes a whole copy

    if written:
        prune_old_backups(retention=retention)
    return written


def prune_old_backups(*, retention: int = _DEFAULT_RETENTION) -> int:
    """Delete oldest backups beyond the retention cap, per database stem.

    Matches files named ``<stem>_<timestamp>.db`` in the backups dir.
    Returns the number of files deleted.
    """
    from kazma_core.paths import backups_dir, memory_ops_db

    out_dir = backups_dir()
    deleted = 0
    # Only the two memory DBs are backed up here; restrict to their stems so
    # an unrelated *_<digits>.db file in backups_dir() (e.g. an export) isn't
    # grouped and pruned if its "group" exceeded retention (audit finding).
    state = _memory_backup_prefix()
    _known_prefixes = {state, Path(memory_ops_db()).stem}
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
        protected = next((p for p in files if _found.get(p.name) != INDEX and _restorable(p)), None) if prefix == state else None
        for stale in files[retention:]:
            if stale == protected:
                continue
            try:
                stale.unlink()
                _found.pop(stale.name, None)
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


def _memory_backup_bytes(path: Path, *, whole: bool = False) -> int:
    """Size of the SQLite pages to copy, or zero for an unreadable or unrelated file.
    With *whole*, zero for a damaged page too (every page is read)."""
    from contextlib import closing
    from kazma_core.db.sqlite_session import connect_read_only

    if whole:
        _found.pop(path.name, None)
    try:
        with closing(connect_read_only(path, snapshot=True)) as conn:
            names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if _MEMORY_TABLES <= names and whole:
                _found[path.name] = found = condition(conn)
            if _MEMORY_TABLES <= names and (not whole or found == WHOLE):
                return conn.execute("PRAGMA page_count").fetchone()[0] * conn.execute("PRAGMA page_size").fetchone()[0]
    except (OSError, ValueError, sqlite3.Error):
        return 0
    return 0


class ForgetsPending(RuntimeError):
    """A private copy still holds what a forget has to take out: nothing was restored."""

    def __init__(self, pending: int) -> None:
        self.pending = pending
        super().__init__(f"Memory restore refused with {pending} forgets pending")


class RestoreNeedsSpace(OSError):
    """The drive has no room for the private copy: nothing was restored."""

    def __init__(self, needed: int) -> None:
        self.needed = needed
        super().__init__(errno.ENOSPC, f"Memory restore needs {needed} free bytes")


class BrokenMemoryHeld(RuntimeError):
    """SQLite can't open memory's file, and it can't be kept or replaced now: nothing was restored."""


#: One restore at a time: they share the private copy's folder.
_restore_lock = threading.Lock()


def _private_folder() -> Path:
    from kazma_core.paths import data_dir

    return data_dir() / ".memory_state.db.restore"


def _remove_private_copy(folder: Path) -> None:
    import shutil
    from kazma_core.security.low_integrity_folders import is_reparse_point

    if is_reparse_point(folder):
        raise OSError("The memory restore's folder is a link")
    if folder.exists():
        shutil.rmtree(folder)


def _drop_private_copy(folder: Path) -> None:
    """Maintenance retries if another program holds the copy open."""
    try:
        _remove_private_copy(folder)
    except OSError as exc:
        logger.warning("[memory] the restore's private copy stays until the next pass: %s", type(exc).__name__)


def clear_unfinished_restore() -> None:
    """Remove the private copy and cut-off broken copy of an unfinished restore; a running one keeps its own."""
    if _restore_lock.acquire(blocking=False):
        try:
            _drop_private_copy(_private_folder())
            from kazma_core.paths import backups_dir, primary_memory_db

            part = backups_dir() / f"{Path(primary_memory_db()).name}.broken.part"
            for left in (part, Path(f"{part}-wal")):
                try:
                    left.unlink(missing_ok=True)
                except OSError as exc:
                    logger.warning("[memory] the cut-off broken copy stays until the next pass: %s", type(exc).__name__)
        finally:
            _restore_lock.release()


def _keep_broken(live: Path, stage: Path) -> bool:
    """Keep the file SQLite can't open: the newest alone, for this account alone, under a name no list of backups takes."""
    from kazma_core.backup import data_files
    from kazma_core.data_folder import _free_bytes
    from kazma_core.paths import backups_dir
    from kazma_core.security.file_access import create_private, restrict_to_owner

    kept = backups_dir() / f"{live.name}.broken"
    part = kept.with_name(f"{kept.name}.part")
    log, kept_log = Path(f"{live}-wal"), Path(f"{kept}-wal")
    try:
        # Still to come: the copy's log and the live file's growth.
        copy, broken = stage.stat().st_size, live.stat().st_size + (log.stat().st_size if log.exists() else 0)
        if (free := _free_bytes(kept.parent)) is not None and free < copy + max(copy, broken):
            raise OSError(errno.ENOSPC, "Insufficient space beside the restore")
        part_log = Path(f"{part}-wal")
        for source, target in ((live, part), (log, part_log)):
            target.unlink(missing_ok=True)
            if source == log and not (log.exists() and log.stat().st_size):
                continue
            private = create_private(target)
            data_files._raw(source, target)  # a child process where a plain close would drop SQLite's locks
            os.chmod(target, 0o600)  # a write-protected one could not make room for the next
            if not (restrict_to_owner(target) and private):
                logger.warning("[memory] could not restrict the broken memory file to this account")
        kept_log.unlink(missing_ok=True)  # an older file's log would mix with this one
        os.replace(part, kept)
        if part_log.exists():
            os.replace(part_log, kept_log)
    except OSError as exc:
        logger.warning("[memory] the broken memory file could not be kept: %s", type(exc).__name__)
        for left in (part, Path(f"{part}-wal")):
            with suppress(OSError):
                left.unlink(missing_ok=True)
        return False
    return True


def _is_broken(live: Path) -> bool:
    """Whether SQLite itself can't read the live file: one that is locked, out of reach or without rights isn't broken."""
    from kazma_core.db.sqlite_session import connect_read_only

    try:
        with closing(connect_read_only(live)) as conn:
            conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
    except sqlite3.DatabaseError as exc:
        return getattr(exc, "sqlite_errorcode", 0) & 0xFF in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)
    return False


def _put_in_place(stage: Path, live: Path) -> bool:
    """The one step. True when it replaced a broken file, which is kept."""
    from kazma_core.db.sqlite_snapshot import snapshot_copy

    # The live file's own answer, before the first try: with a whole header SQLite writes over a broken one without an error.
    # A file that can't be kept stays: a rescue tool may still find rows in it.
    if (broken := _is_broken(live)) and not _keep_broken(live, stage):
        raise BrokenMemoryHeld
    try:
        snapshot_copy(stage, live)
        return broken
    except sqlite3.DatabaseError as exc:
        # The error may come from the private copy.
        if not broken:
            raise
        if not hasattr(sqlite3, "SQLITE_DBCONFIG_RESET_DATABASE"):  # Python 3.11
            raise BrokenMemoryHeld from exc
    try:
        snapshot_copy(stage, live, broken=True)
    except sqlite3.OperationalError as exc:
        if getattr(exc, "sqlite_errorcode", sqlite3.SQLITE_BUSY) & 0xFF not in (
            sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_READONLY,
        ):
            raise
        raise BrokenMemoryHeld from exc
    return True


def _prepare_and_copy(src: Path, live: Path, needed: int) -> tuple[int, bool]:
    """Bring *src* up to date in a private copy, forgets first, then put it over *live*
    in one step. Raises :class:`ForgetsPending`, *live* untouched, while one still waits.
    The copy has a folder of its own, so that SQLite's side files are private too."""
    from contextlib import closing

    from kazma_core.config_store import apply_sqlite_pragmas
    from kazma_core.data_folder import _free_bytes
    from kazma_core.db.sqlite_snapshot import snapshot_copy
    from kazma_core.memory import forget
    from kazma_core.security.file_access import restrict_to_owner

    folder = _private_folder()
    stage = folder / "memory_state.db"
    with _restore_lock:
        _remove_private_copy(folder)
        if any((free := _free_bytes(path)) is not None and free < needed for path in {folder.parent, live.parent}):
            raise OSError(errno.ENOSPC, "Insufficient space for a private memory copy")
        folder.mkdir(mode=0o700)
        try:
            # A mounted Windows folder or exFAT takes the file and can't make it private.
            for path in (folder, stage):
                if path == stage:
                    os.close(os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
                try:
                    restricted = restrict_to_owner(path)
                except OSError:
                    restricted = False
                if not restricted:
                    logger.warning("[memory] could not restrict the restore %s to this account",
                                   "folder" if path == folder else "file")
            snapshot_copy(src, stage)
            _bring_schema_up_to_date(stage)
            with closing(sqlite3.connect(str(stage), timeout=30)) as conn:
                conn.row_factory = sqlite3.Row
                apply_sqlite_pragmas(conn)
                journal = forget.converge(conn)["journal"]
                if journal["pending"]:
                    raise ForgetsPending(journal["pending"])
            return journal["applied"], _put_in_place(stage, live)
        finally:
            _drop_private_copy(folder)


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

    size = _memory_backup_bytes(Path(src))
    if not size:
        raise NotAMemoryBackup(f"{Path(src).name} is not a backup of the memory database")
    started = time.monotonic()
    needed = 2 * size
    try:
        applied, kept = _prepare_and_copy(Path(src), Path(primary_memory_db()), needed)
    except (OSError, sqlite3.Error) as exc:
        if not (getattr(exc, "errno", None) == errno.ENOSPC or exc.args == (errno.ENOSPC,)
                or getattr(exc, "winerror", None) in (39, 112)
                or getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL):
            raise
        raise RestoreNeedsSpace(needed) from exc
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
        "broken_file_kept": kept,
        "seconds": round(time.monotonic() - started, 3),
    }
