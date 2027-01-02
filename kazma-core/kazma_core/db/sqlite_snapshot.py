"""The one way to copy a live SQLite database: a single-step online backup.

SQLite's Online Backup API restarts a batched copy (``pages=N``) every time
another connection writes the source, so under continuous writes it never
finishes -- the universal backup lost two thirds of its data that way on
2026-09-13, and the native memory backup (the declared restore source) did
the same until 2026-10-13 (Memory audit M19: 778 restarts in two seconds).
One step takes a single read transaction with no restart window; in WAL mode
readers do not block writers, so the cost is a longer-held read lock.

``tests/test_sqlite_snapshot.py`` holds every copier to this helper.
"""

from __future__ import annotations

import errno
import os
import sqlite3
import stat
import time
from collections.abc import Callable
from contextlib import closing, suppress
from pathlib import Path
from urllib.parse import quote

__all__ = ["PinnedSource", "SnapshotChanged", "is_busy", "is_database",
           "snapshot_copy", "snapshot_into", "snapshot_to_new_file"]


def _source_uri(src: str | Path) -> str:
    """A name as SQLite's address. Links stay in it: SQLite follows them itself and knows where it keeps the log."""
    return "file:" + quote(os.fsencode(os.path.abspath(src)), safe=":\\") if os.name == "nt" else Path(src).absolute().as_uri()


def is_database(path: Path, *, damaged: bool = False) -> bool:
    """A plain close can drop SQLite's POSIX locks even through a hard link.
    Let SQLite identify the file without creating sidecars or reading live data.
    ``damaged``: the answer for a database SQLite knows but can't read, such as half a copy."""
    try:
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_size < 100:
            return False
        uri = _source_uri(path) + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            return conn.execute("PRAGMA schema_version").fetchone() is not None
    except sqlite3.DatabaseError as exc:
        code = damaged and getattr(exc, "sqlite_errorcode", 0) & 0xFF
        if code == sqlite3.SQLITE_NOTADB:
            # A new database's first large write has no header yet, and holds locks: its journal says so.
            if any(os.path.lexists(f"{path}{end}") for end in ("-journal", "-wal")):
                return True
            with suppress(OSError), path.open("rb") as fh:
                return fh.read(16) == b"SQLite format 3\x00"
        return code == sqlite3.SQLITE_CORRUPT
    except (OSError, sqlite3.Error):
        return False


def _open_source(src: str | Path, timeout_s: float, read_only: bool) -> sqlite3.Connection:
    """The source connection of a copy. A source that is a link leading
    nowhere (its disk is away) is refused: SQLite made a new, empty database
    where it leads, and the copy of that was a success. On Windows the name
    itself is opened: SQLite keeps the log beside the link there, and an
    address without ``//`` takes a network share and a ``\\\\?\\`` path too."""
    if Path(src).is_symlink() and not Path(src).exists():
        raise FileNotFoundError(errno.ENOENT, "the link leads nowhere", str(src))
    uri = _source_uri(src)
    return sqlite3.connect(uri + ("?mode=ro" if read_only else "?mode=rw"), uri=True, timeout=timeout_s)


def is_busy(status: int) -> bool:
    """SQLite's primary result code, including extended BUSY and LOCKED results."""
    return (status & 255) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def _busy_limit(timeout_s: float) -> Callable[[int, int, int], None]:
    deadline = time.monotonic() + timeout_s

    def check(status: int, remaining: int, total: int) -> None:
        if is_busy(status) and time.monotonic() >= deadline:
            raise sqlite3.OperationalError(f"database locked for {timeout_s:g}s")

    return check


class SnapshotChanged(RuntimeError):
    """The private file to copy no longer matches the one checked."""


class PinnedSource:
    """A private database reserved with BEGIN IMMEDIATE through the last copy attempt.

    The caller's connection excludes SQLite writers while the backup reads through
    its own connection. Check the files too, for replacement or truncation outside SQLite.
    """

    def __init__(self, path: Path, conn: sqlite3.Connection) -> None:
        self.path, self._conn = path, conn
        self._pages = conn.execute("PRAGMA page_count").fetchone()[0]
        self._before = self._files()

    def _files(self) -> list[tuple[int, ...]]:
        files = []
        for file in (self.path, Path(f"{self.path}-wal")):
            if file == self.path or file.exists():
                info = file.stat()
                files.append((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns))  # opening it changes ctime on Linux
        return files

    def verify(self) -> None:
        try:
            same = self._files() == self._before
        except OSError:  # gone
            same = False
        if not self._pages or not self._conn.in_transaction or not same:
            raise SnapshotChanged


def snapshot_copy(
    src: str | Path | PinnedSource, dest: str | Path, *, timeout_s: float = 30.0, read_only: bool = False, broken: bool = False,
) -> None:
    """Copy the database *src* into *dest* in one step; raises on failure.

    *broken*: SQLite can't open *dest* and takes it for an empty database, still
    under its locks and through its log (Python 3.12 or later).

    *read_only* opens the source with ``mode=ro`` (a store this process must
    not write). ``closing()``, never a bare ``with sqlite3.connect()``: that
    commits and does not close, and on Windows an open file cannot be renamed
    or removed. The source is opened first, so a refused source leaves no
    *dest* file behind.
    """
    path = src.path if isinstance(src, PinnedSource) else src
    with closing(_open_source(path, min(timeout_s, 0.05), read_only)) as s:
        if isinstance(src, PinnedSource):
            src.verify()
        new = not Path(dest).exists()
        try:
            with closing(sqlite3.connect(str(dest), timeout=min(timeout_s, 0.05))) as d:
                if broken:
                    d.setconfig(sqlite3.SQLITE_DBCONFIG_RESET_DATABASE, True)
                if isinstance(src, PinnedSource):
                    src.verify()  # opening the destination can take time
                s.backup(d, progress=_busy_limit(timeout_s), sleep=0.05)
                d.commit()
        except (sqlite3.Error, SnapshotChanged):
            for left in ("", "-journal") if new else ():  # a full disk leaves a cut copy
                Path(f"{dest}{left}").unlink(missing_ok=True)
            raise


def snapshot_to_new_file(
    src: str | Path, dest: str | Path, *, timeout_s: float = 30.0, read_only: bool = False,
) -> None:
    """Copy *src* into a new file *dest* that appears only when whole: the
    copy is written to ``<dest>.tmp`` beside it and renamed into place, so a
    reader of backups (``memory.rehydrate``, a restore) never meets one
    mid-write (the 294a3cf02 review). A failed copy leaves no ``.tmp``.
    For a new backup file only: a database something holds open is copied
    over with :func:`snapshot_copy`."""
    dest = Path(dest)
    tmp = dest.with_name(dest.name + ".tmp")
    whole = False
    try:
        snapshot_copy(src, tmp, timeout_s=timeout_s, read_only=read_only)
        os.replace(tmp, dest)
        whole = True
    finally:
        if not whole:  # the failure itself goes on to the caller
            tmp.unlink(missing_ok=True)


def snapshot_into(
    src: str | Path, dest: sqlite3.Connection, *, timeout_s: float = 30.0, read_only: bool = True,
) -> None:
    """Copy the database *src* into the open connection *dest* in one step.

    The same single-step backup as :func:`snapshot_copy`, for a caller that
    holds its destination open (a private in-memory database, as the memory
    benchmark seeds each question's). *read_only* defaults to True: such a
    caller only reads *src*. Raises on failure; *dest* stays open.
    """
    with closing(_open_source(src, min(timeout_s, 0.05), read_only)) as s:
        s.backup(dest, progress=_busy_limit(timeout_s), sleep=0.05)
