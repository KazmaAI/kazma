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

__all__ = ["complaints", "fts_drift_check", "rebuild_damaged"]

#: The live memory's indexes last seen damaged and not cured: they count right and find nothing.
_damaged: set[str] = set()


def complaints(conn: sqlite3.Connection, what: str) -> list[str]:
    """What ``PRAGMA quick_check`` *what* finds wrong. Raises when a page can't be read now: that is no damage."""
    try:
        said = [str(row[0]) for row in conn.execute(f"PRAGMA quick_check{what}") if row[0] != "ok"]
    except sqlite3.DatabaseError as exc:
        if getattr(exc, "sqlite_errorcode", 0) & 0xFF != sqlite3.SQLITE_CORRUPT:
            raise
        return [str(exc)]
    if any("unable to get the page" in line or "failed to get page" in line for line in said):
        raise sqlite3.OperationalError("a page can't be read now")
    return said


def rebuild_damaged() -> bool | None:
    """Rebuild the live memory's damaged search indexes: None when none is, else whether all are whole now. Both
    looks only read, the rebuild alone holds the write lock. The six-hourly pass tries again what stays damaged."""
    from kazma_core.config_store import apply_sqlite_pragmas
    from kazma_core.db.sqlite_session import connect_read_only
    from kazma_core.paths import primary_memory_db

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
            if (entry["delta"] != 0 or every or fts in _damaged) and auto_heal and b > 0:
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
