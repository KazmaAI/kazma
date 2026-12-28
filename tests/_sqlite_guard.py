"""Closing even a read-only file descriptor drops SQLite's POSIX locks."""
from __future__ import annotations

import os
from pathlib import Path

import pytest


class SQLiteGuard:
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.opened: set[str] = set()

    def record(self, file: str | bytes | int) -> None:
        if isinstance(file, int):
            return
        name = file if isinstance(file, str) else os.fsdecode(file)
        if not name.lower().endswith((".db", ".db-wal", ".db-shm", ".sqlite3")):
            return
        path = Path(name)
        try:
            if path.parent.resolve() == self.root:
                self.opened.add(f"{path} (in {os.environ.get('PYTEST_CURRENT_TEST', 'no test')})")
        except (OSError, RuntimeError, ValueError):
            return  # an invalid path cannot be opened

    def check(self) -> None:
        if self.opened:
            files = ", ".join(sorted(self.opened))
            self.opened.clear()
            pytest.fail(f"Plain open of {files} can drop SQLite locks. Use sqlite_session.connect_read_only, "
                        "snapshot_copy or a child process.", pytrace=False)


session: SQLiteGuard


def audit(event: str, args: tuple) -> None:
    if event == "open":
        session.record(args[0])
