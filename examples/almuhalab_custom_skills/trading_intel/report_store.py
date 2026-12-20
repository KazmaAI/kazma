"""SQLite report history for the trading example, in a caller-supplied file."""
from __future__ import annotations

import asyncio
import json
import sqlite3
from dataclasses import asdict
from datetime import UTC, datetime, timedelta

from kazma_core.config_store import apply_sqlite_pragmas
from kazma_core.db.sqlite_session import committed_and_closed


class ReportStore:
    def __init__(self, db_path: str):
        self.path = db_path
        self._execute("CREATE TABLE IF NOT EXISTS reports (id TEXT PRIMARY KEY, division TEXT, "
                      "severity TEXT, generated_at TEXT, report_json TEXT)")

    def _execute(self, sql, args=()):
        with committed_and_closed(sqlite3.connect(self.path)) as conn:
            apply_sqlite_pragmas(conn)
            conn.row_factory = sqlite3.Row
            cur = conn.execute(sql, args)
            return [dict(row) for row in cur] if cur.description else cur.rowcount

    async def store(self, report):
        data = json.dumps(asdict(report), ensure_ascii=False, default=lambda obj: obj.value)
        await asyncio.to_thread(self._execute, "INSERT OR REPLACE INTO reports VALUES (?, ?, ?, ?, ?)",
                                (report.report_id, report.division, report.overall_severity.value, report.generated_at, data))
        return report.report_id

    async def search(self, *, division=None, severity=None, date_from=None, date_to=None, limit=100):
        filters, values = [], []
        for clause, value in (("division = ?", division), ("severity = ?", severity),
                              ("generated_at >= ?", date_from), ("generated_at <= ?", date_to)):
            if value is not None:
                filters.append(clause)
                values.append(value)
        where = " WHERE " + " AND ".join(filters) if filters else ""
        return await asyncio.to_thread(self._execute, "SELECT * FROM reports" + where +
                                       " ORDER BY generated_at DESC LIMIT ?", (*values, limit))

    async def get_latest(self, division):
        rows = await self.search(division=division, limit=1)
        return rows[0] if rows else None

    async def get_report_by_id(self, report_id):
        rows = await asyncio.to_thread(self._execute, "SELECT * FROM reports WHERE id = ?", (report_id,))
        return rows[0] if rows else None

    async def count(self, division=None):
        rows = await asyncio.to_thread(self._execute, "SELECT count(*) AS n FROM reports WHERE ? IS NULL OR division = ?",
                                       (division, division))
        return rows[0]["n"]

    async def delete_old(self, days=90):
        cutoff = datetime.now(UTC) - timedelta(days=days)
        return await asyncio.to_thread(self._execute, "DELETE FROM reports WHERE julianday(generated_at) < julianday(?)",
                                       (cutoff.isoformat(),))
