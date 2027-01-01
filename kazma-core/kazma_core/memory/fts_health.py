"""M-10 helper: detect FTS/base row-count drift and heal it.

Partial desync (some rows indexed, others not) never triggers the
schema-ensure rebuild (which only fires when FTS is exactly empty). A cheap
COUNT comparison closes silent recall MISSES.
"""
from __future__ import annotations

import logging
import sqlite3
from contextlib import closing
from typing import Any

logger = logging.getLogger(__name__)

__all__ = ["DAMAGED", "INDEX", "WHOLE", "complaints", "condition", "fts_drift_check", "rebuild_damaged"]

#: What a look at a memory file finds. INDEX: every memory is whole, only the search index is damaged.
WHOLE, INDEX, DAMAGED = "whole", "index", "damaged"

#: The live memory's indexes last seen damaged and not cured: they count right and find nothing.
_damaged: set[str] = set()


def complaints(conn: sqlite3.Connection, what: str) -> list[str]:
    """What ``PRAGMA quick_check`` *what* finds wrong. Raises when a page can't be read now: that is no damage."""
    try:
        said = [str(row[0]) for row in conn.execute(f"PRAGMA quick_check{what}") if row[0] != "ok"]
    except sqlite3.DatabaseError as exc:
        # A damaged index can also say that it has an unknown version: no error code tells that.
        if getattr(exc, "sqlite_errorcode", 0) & 0xFF != sqlite3.SQLITE_CORRUPT and "fts5 file format" not in str(exc):
            raise
        return [str(exc)]
    if any("unable to get the page" in line or "failed to get page" in line for line in said):
        raise sqlite3.OperationalError("a page can't be read now")
    return said


def condition(conn: sqlite3.Connection) -> str:
    """WHOLE, INDEX or DAMAGED. A whole memory is read once; the tables are asked one by one only
    when something is wrong. Raises when that can't be told now, or by this SQLite (before 3.37)."""
    if not complaints(conn, "(1)"):
        return WHOLE
    kinds = [(row[1], row[2]) for row in conn.execute("PRAGMA table_list") if row[0] == "main"]
    if not kinds:
        raise sqlite3.NotSupportedError("this SQLite does not say which table is damaged")
    if not (said := complaints(conn, "(100000)")):
        raise sqlite3.OperationalError("the second look finds nothing wrong")  # a read failed for a moment
    # An index that shares a page with a real table is no INDEX: its rebuild would empty that table.
    twice = "SELECT 1 FROM sqlite_master WHERE rootpage > 0 GROUP BY rootpage HAVING COUNT(*) > 1"
    shared = any(conn.execute(twice)) or any("reference to page" in line for line in said)
    if shared or any(complaints(conn, f'("{name}")') for name, kind in kinds if kind == "table"):
        return DAMAGED
    index = [said for name, kind in kinds if kind in ("virtual", "shadow") for said in complaints(conn, f'("{name}")')]
    if index and all("unable to validate" in said for said in index):
        return WHOLE  # SQLite 3.44 can't check the index of a file opened for reading
    return INDEX if index else DAMAGED


def rebuild_damaged(found: str | None = INDEX) -> bool | None:
    """Rebuild the live memory's damaged search indexes: None when none is, else whether all are whole now. Both
    looks only read, the rebuild alone holds the write lock. The six-hourly pass tries again what stays damaged.
    *found*: the :func:`condition` of the memory. Unless it is INDEX nothing is rebuilt, by that pass either."""
    from kazma_core.config_store import apply_sqlite_pragmas
    from kazma_core.db.sqlite_session import connect_read_only
    from kazma_core.paths import primary_memory_db

    if found != INDEX:
        _damaged.clear()
        return None
    try:
        for rebuilt in (False, True):
            with closing(connect_read_only(primary_memory_db())) as conn:
                bad = {fts for _, fts in _FTS_PAIRS if any(
                    complaints(conn, f'("{fts}{part}")') for part in ("", "_data", "_idx", "_docsize", "_config"))}
            _damaged.clear()
            _damaged.update(bad)
            if rebuilt or not bad:
                return not bad if rebuilt else None
            with closing(sqlite3.connect(primary_memory_db())) as conn:
                apply_sqlite_pragmas(conn, busy_timeout=30_000)
                fts_drift_check(conn)
    except (OSError, sqlite3.Error):
        logger.warning("[fts_health] a damaged search index could not be rebuilt", exc_info=True)
    return False


def _fts_indexed_count(conn: sqlite3.Connection, fts: str) -> int:
    """Number of rows actually in the FTS index.

    ``SELECT COUNT(*) FROM <fts>`` on an FTS5 ``content=`` table follows the
    content table, so it cannot see a partial desync. ``<fts>_docsize`` is
    the shadow table that tracks indexed rowids.
    """
    try:
        return int(conn.execute(f"SELECT COUNT(*) FROM {fts}_docsize").fetchone()[0])
    except Exception:
        return int(conn.execute(f"SELECT COUNT(*) FROM {fts}").fetchone()[0])

# Hardcoded pairs only — never interpolate untrusted table names.
_FTS_PAIRS: tuple[tuple[str, str], ...] = (
    ("beliefs", "beliefs_fts"),
    ("episodes", "episodes_fts"),
    ("entities", "entities_fts"),
)


def fts_drift_check(conn: sqlite3.Connection, *, auto_heal: bool = True, every: bool = False) -> dict[str, Any]:
    """Compare base vs FTS row counts for beliefs/episodes/entities.

    Returns per-table stats; when ``auto_heal`` and a delta or known damage exists (or *every*), runs the
    standard ``INSERT INTO <fts>(<fts>) VALUES('rebuild')`` (full reindex —
    bounded by table size, run from the 6h macro-sleep sweep).
    """
    out: dict[str, Any] = {"tables": {}, "healed": [], "drift": False}
    for base, fts in _FTS_PAIRS:
        try:
            b = int(conn.execute(f"SELECT COUNT(*) FROM {base}").fetchone()[0])
            f = _fts_indexed_count(conn, fts)
            entry: dict[str, Any] = {"base": b, "fts": f, "delta": b - f}
            if entry["delta"] != 0:
                out["drift"] = True
            if auto_heal and (every or fts in _damaged or (entry["delta"] != 0 and b > 0)):
                if not conn.in_transaction:
                    conn.execute("BEGIN IMMEDIATE")
                # Again under the write lock: others wrote until now. Not after the rebuild: one that emptied
                # the memories (a page the index shares with them) would find none missing.
                b = int(conn.execute(f"SELECT COUNT(*) FROM {base}").fetchone()[0])
                conn.execute(f"INSERT INTO {fts}({fts}) VALUES('rebuild')")
                f2 = _fts_indexed_count(conn, fts)
                entry["healed_to"] = f2
                if f2 != b:
                    entry["error"] = "rebuild did not converge"
                    conn.rollback()
                else:
                    conn.commit()  # one table at a time: the next count holds no write lock
                    _damaged.discard(fts)
                    out["healed"].append(base)
            out["tables"][base] = entry
        except Exception as e:
            out["tables"][base] = {"error": str(e)[:200]}
            conn.rollback()
    if out["healed"]:
        logger.info("[fts_health] rebuilt FTS for %s", out["healed"])
    elif out["drift"]:
        logger.warning("[fts_health] FTS drift (heal off or empty base): %s", out["tables"])
    return out
