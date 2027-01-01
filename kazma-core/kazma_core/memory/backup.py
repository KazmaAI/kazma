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

from kazma_core.db.sqlite_snapshot import PinnedSource
from kazma_core.memory.fts_health import DAMAGED, INDEX, WHOLE, condition

logger = logging.getLogger(__name__)

__all__ = ["perform_native_backups", "prune_old_backups", "backup_one", "restore_memory_backup"]

# Default retention: keep the most recent N backups per database.
_DEFAULT_RETENTION = 10

UNREAD = "unread"  # beside fts_health's three answers: this copy can't be read at the moment
_found: dict[str, str] = {}  # the last look's answer by file name: a look reads the whole file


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
        self.found: str | None = None  # WHOLE, INDEX or DAMAGED: the live memory; None: it could not tell
        self.index_rebuilt: bool | None = False
        self.last_whole = ""  # when the copy was made that cures what is damaged
        self.untold = False  # no such copy was found, and not every copy could be judged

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
        if self.found == DAMAGED:
            if self.untold:
                return "memory.page.backup_file_untold"
            return "memory.page.backup_file_damaged" if self.last_whole else "memory.page.backup_none_whole"
        if self.found == INDEX:
            if self.index_rebuilt:
                return "memory.page.backup_index_rebuilt"
            if self.untold:
                return "memory.page.backup_index_untold"
            return "memory.page.backup_index_damaged" if self.last_whole else "memory.page.backup_index_none_whole"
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


def known_damaged(name: str) -> bool:
    """Whether the last look at the copy *name* found damaged memories. Reads no file."""
    return _found.get(name) == DAMAGED


def _copies() -> list[Path]:
    """Memory's copies, the newest first."""
    from kazma_core.paths import backups_dir

    copies = [path for path in backups_dir().glob("*_*.db") if is_memory_backup_name(path.name)]
    return sorted(copies, key=lambda path: _memory_backup_stamp(path.name) or 0, reverse=True)


def _keepers(copies: list[Path]) -> tuple[Path | None, Path | None, list[Path]]:
    """Of *copies*, the newest first: the newest that restores, the newest WHOLE one (a memory with a damaged index may
    take nothing new) and, before that one, what can't be read now: it may be it. A known INDEX isn't read again."""
    first, unread = None, []
    for path in copies:
        damaged = known_damaged(path.name)
        if _found.get(path.name) == INDEX or _restorable(path):
            first = first or path
            if _found.get(path.name) != INDEX:
                return first, path, unread
        elif damaged:
            _found[path.name] = DAMAGED  # also when it can't be read now
        elif _found.get(path.name) == UNREAD:
            unread.append(path)
    return first, None, unread


def _made(copy: Path | None) -> str:
    """The day and time the page shows for *copy*."""
    from datetime import datetime

    from kazma_core.cron.scheduler import resolve_cron_zone

    return f"{datetime.fromtimestamp(copy.stat().st_mtime, resolve_cron_zone()[0]):%Y-%m-%d %H:%M}" if copy else ""


def _remove_backup(path: Path) -> None:
    path.unlink(missing_ok=True)
    _found.pop(path.name, None)
    for end in ("-wal", "-shm"):
        try:
            Path(f"{path}{end}").unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("[backup] could not remove %s%s: %s", path.name, end, type(exc).__name__)


def _after_a_bad_copy(dest: Path, written: _BackupResult) -> None:
    """Look at the live memory too, and when it is damaged at the newest whole copy. A damaged *dest* goes once the
    live memory was read, older damaged copies only when a whole one is there. What can't be read now stays."""
    from kazma_core.paths import primary_memory_db

    live, gone = Path(primary_memory_db()), [dest]
    readable = _memory_backup_bytes(live, whole=known_damaged(dest.name), live=True)
    if known_damaged(live.name):
        written.found = DAMAGED
        copies = _copies()
        good = _keepers([copy for copy in copies if not known_damaged(copy.name)])[1]
        written.last_whole = _made(good)
        if good:
            gone = copies[:copies.index(good)]
    elif not readable:
        return
    for path in [p for p in gone if known_damaged(p.name)]:
        try:
            _remove_backup(path)
        except OSError as exc:
            logger.warning("[backup] a damaged memory copy stays, marked on the Memory page: %s", type(exc).__name__)


def saved_memory_available(name: str) -> bool:
    """Check a previous attempt's restore point before finishing the job."""
    path = memory_backup_path(name)
    return path is not None and _restorable(path)


def perform_native_backups(*, retention: int = _DEFAULT_RETENTION, pending: list[str] | None = None,
                           copied: dict[str, str] | None = None) -> _BackupResult:
    """Back up both V2 memory databases to the backups directory.

    Args:
        retention: Keep this many recent backups per DB and always what :func:`_keepers` names of memory's.
        pending: On retry, only copy the database names in the last result's failed list.
        copied: Names already saved and checked by this job.

    Returns:
        List of backup file paths actually written (empty if a DB file
        does not exist yet — e.g. before first use).
    """
    from kazma_core.memory.fts_health import rebuild_damaged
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
            if name == "memory_state":
                _after_a_bad_copy(dest, written)
        elif name == "memory_state" and not _restorable(dest):
            logger.warning("[backup] memory copy did not pass the restore check")
            written.failed.append(name)
            _after_a_bad_copy(dest, written)
        else:
            if name == "memory_state":
                written.found = _found.get(dest.name, WHOLE)
            written.append(dest)
            written.copied[name] = dest.name
            logger.info("[backup] %s → %s", db_path.name, dest.name)

    if written:
        prune_old_backups(retention=retention)
    if pending is None or "memory_state" in pending:
        written.index_rebuilt = rebuild_damaged(written.found)
    if written.found == INDEX and written.index_rebuilt is None:
        written.found = WHOLE  # the memory's own index is whole: only this copy's is damaged
    elif written.found == INDEX and not written.index_rebuilt:
        written.last_whole = _made(_keepers(_copies())[1])
    if not written.last_whole:
        written.untold = any(_found.get(copy.name) not in (INDEX, DAMAGED) for copy in _copies())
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
    for prefix in {state, Path(memory_ops_db()).stem}:
        files = [path for path in out_dir.glob("*_*.db") if _backup_stamp(path.name, prefix) is not None]
        if len(files) <= retention:
            continue
        files.sort(key=lambda p: _backup_stamp(p.name, prefix) or 0, reverse=True)
        first, whole, unread = _keepers(files) if prefix == state else (None, None, [])
        unread = [path for path in unread if path not in files[:retention]]
        if len(unread) > retention:  # the whole one may be the newest of them, or among the oldest
            unread = unread[:retention - retention // 2] + unread[len(unread) - retention // 2:]
        for stale in files[retention:]:
            if stale in (first, whole, *unread):
                continue
            try:
                _remove_backup(stale)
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
    return _backup_stamp(name, _memory_backup_prefix())


def _backup_stamp(name: str, expected: str) -> int | None:
    stem, dot, ext = str(name or "").rpartition(".")
    prefix, _, stamp = stem.rpartition("_")
    if not (dot and ext == "db" and prefix == expected):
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


def _memory_backup_bytes(path: Path, *, whole: bool = False, live: bool = False) -> int:
    """Size of the SQLite pages to copy, or zero for an unreadable or unrelated file.
    With *whole*, zero for damaged memories too (every page is read). *live*: the memory in use, writers go on."""
    from contextlib import closing
    from kazma_core.db.sqlite_session import connect_read_only

    size, found = 0, None
    try:
        with closing(connect_read_only(path, snapshot=not live)) as conn:
            names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if _MEMORY_TABLES <= names:
                found = condition(conn) if whole else None
                size = conn.execute("PRAGMA page_count").fetchone()[0] * conn.execute("PRAGMA page_size").fetchone()[0]
    except (OSError, ValueError, sqlite3.Error) as exc:
        # Locked, missing or out of reach says nothing about the file; these do (a broken schema names what is no text).
        broken = getattr(exc, "sqlite_errorcode", 0) & 0xFF in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)
        if broken or isinstance(exc, UnicodeDecodeError):
            found = DAMAGED
        elif not isinstance(exc, sqlite3.NotSupportedError):  # that SQLite can never tell: such copies would pile up
            found = UNREAD
    # In one step: another run at the same time reads the answer before or this one, never none.
    if found == DAMAGED or (found and (whole or live)):
        _found[path.name] = found
    elif whole or live:
        _found.pop(path.name, None)
    return 0 if found in (DAMAGED, UNREAD) else size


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


class DamagedMemoryBackup(RuntimeError):
    """A copy with damaged facts cannot replace readable memory."""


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


def _put_in_place(stage: Path | PinnedSource, live: Path, *, damaged: bool = False) -> bool:
    """The one step. True when it replaced a broken file, which is kept."""
    from kazma_core.db.sqlite_snapshot import snapshot_copy

    # The live file's own answer, before the first try: with a whole header SQLite writes over a broken one without an error.
    # A file that can't be kept stays: a rescue tool may still find rows in it.
    broken = _is_broken(live)
    if damaged and not broken:
        raise DamagedMemoryBackup
    if broken and not _keep_broken(live, stage.path if isinstance(stage, PinnedSource) else stage):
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


def _prepare_and_copy(src: Path, live: Path, needed: int) -> tuple[int, bool, bool]:
    """Bring *src* up to date in a private copy, forgets first, then put it over *live*
    in one step. Raises :class:`ForgetsPending`, *live* untouched, while one still waits.
    The copy has a folder of its own, so that SQLite's side files are private too."""
    from kazma_core.config_store import apply_sqlite_pragmas
    from kazma_core.data_folder import _free_bytes
    from kazma_core.db.sqlite_snapshot import snapshot_copy
    from kazma_core.memory import forget
    from kazma_core.memory.fts_health import fts_drift_check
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
            with closing(sqlite3.connect(str(stage), timeout=30)) as conn:
                try:
                    _bring_schema_up_to_date(stage)
                    conn.row_factory = sqlite3.Row
                    apply_sqlite_pragmas(conn)
                    journal = forget.converge(conn)["journal"]
                    if journal["pending"] and condition(conn) == INDEX:
                        fts_drift_check(conn, every=True)
                        applied, journal = journal["applied"], forget.converge(conn)["journal"]
                        journal["applied"] += applied
                    if journal["pending"]:
                        raise ForgetsPending(journal["pending"])
                    conn.execute("BEGIN IMMEDIATE")
                    source = PinnedSource(stage, conn)
                    damaged = condition(conn) == DAMAGED
                except sqlite3.DatabaseError as exc:
                    if getattr(exc, "sqlite_errorcode", 0) & 0xFF == sqlite3.SQLITE_CORRUPT:
                        raise DamagedMemoryBackup from exc
                    raise
                else:
                    return journal["applied"], _put_in_place(source, live, damaged=damaged), damaged
                finally:
                    with suppress(sqlite3.Error):  # an answer already found is not lost to a damaged file
                        conn.rollback()  # the reservation only holds off writers, even for a partly damaged file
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
        applied, kept, damaged = _prepare_and_copy(Path(src), Path(primary_memory_db()), needed)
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
        "copy_damaged": damaged,
        "seconds": round(time.monotonic() - started, 3),
    }
