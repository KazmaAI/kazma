"""A replayed store replaces the old one only when nobody holds it open."""
from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest


def test_replay_busy(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import longmemeval_replay as replay

    stage = tmp_path / "stage"
    stage.mkdir()
    first, second = tmp_path / "q.db", tmp_path / "q.ops.db"
    first.write_bytes(b"original")
    monkeypatch.setattr(replay.pilot, "store_counts", lambda _: {})
    with closing(sqlite3.connect(second, isolation_level=None)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE kept AS SELECT 42 AS value")
        for name in ("q.db", "q.ops.db"):
            for suffix in ("", "-wal"):
                (stage / (name + suffix)).write_bytes(Path(str(second) + suffix).read_bytes())
        monkeypatch.setattr(replay.pilot, "_seed", lambda *_: [])
        before = {p: p.read_bytes() for p in tmp_path.glob("q*")}
        with pytest.raises(OSError, match="q.ops.db.*open"):
            asyncio.run(replay._replay_into({"question_id": "q"}, {}, stage, {}))
        assert before == {p: p.read_bytes() for p in tmp_path.glob("q*")}
    asyncio.run(replay._replay_into({"question_id": "q"}, {}, stage, {}))
    for path in (first, second):
        with closing(sqlite3.connect(path)) as check:
            assert check.execute("SELECT value FROM kept").fetchone() == (42,)
