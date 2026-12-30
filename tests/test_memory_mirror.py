"""M-04 — mirror tombstone propagation tests.

The PG mirror previously only ever received LIVE rows (the dual-write
hardcoded valid_until=None/invalidated_at=None) and no death path ever
touched it: superseded/invalidated/archived facts stayed live in
kazma_beliefs forever (35 confirmed on prod). These tests lock the
propagation contract using a recording fake backend.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import sys
import time
from contextlib import closing
from unittest.mock import Mock

import pytest

from kazma_core.memory import state_backend as sb

from tests._no_models import finish_turn_memory, keep_models_out


@pytest.fixture(autouse=True)
def _no_models(monkeypatch):
    """No real embedder or model behind this file's memory and swarm paths
    (tests/_no_models.py; tests/_egress_guard.py refuses the real ones)."""
    keep_models_out(monkeypatch, llm=False)
    yield
    finish_turn_memory()  # a turn's memory write ends inside its test


# Verified against a real Postgres; the CI Postgres job runs every test
# carrying this marker (scripts/postgres_suite.py).
pytestmark = pytest.mark.postgres


class _RecordingBackend:
    """Stands in for PostgresStateBackend; records what reaches the mirror."""

    name = "postgres"
    write_ready = True
    available = True

    def __init__(self):
        self.rows: dict[str, dict] = {}
        self.deleted: list[str] = []

    def mirror_belief(self, row: dict) -> bool:
        self.rows[str(row["id"])] = {
            "valid_until": row.get("valid_until"),
            "invalidated_at": row.get("invalidated_at"),
            "object": row.get("object"),
            "subject": row.get("subject"),
        }
        return True

    def mirror_belief_snapshot(self) -> dict[str, bool]:
        return {
            bid: (r.get("invalidated_at") is None and r.get("valid_until") is None)
            for bid, r in self.rows.items()
        }

    def delete_belief(self, row_id: str, *, tenant_id: str | None = None) -> bool:
        self.deleted.append(str(row_id))
        self.rows.pop(str(row_id), None)
        return True


@pytest.fixture()
def mem_db(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    from kazma_core.memory.schema_v2 import ensure_primary_schema

    ensure_primary_schema(conn)

    backend = _RecordingBackend()
    monkeypatch.setattr(sb, "get_state_backend", lambda: backend)
    yield conn, backend
    conn.close()


def _add_belief(conn, subject, predicate, obj, bid):
    now = time.time()
    conn.execute(
        """INSERT INTO beliefs (id, subject, predicate, object, predicate_type,
                                valid_from, ingested_at, confidence)
           VALUES (?, ?, ?, ?, 'functional', ?, ?, 0.9)""",
        (bid, subject, predicate, obj, now, now),
    )
    conn.commit()


def _invalidate(conn, bid):
    ts = time.time()
    conn.execute(
        "UPDATE beliefs SET valid_until=?, invalidated_at=? WHERE id=?",
        (ts, ts, bid),
    )
    conn.commit()


class TestTombstonePropagation:
    def test_invalidate_pushes_death_flags_to_mirror(self, mem_db, monkeypatch):
        conn, backend = mem_db
        _add_belief(conn, "sakhrfit", "availability_status", "fully_clean", "b_t1")

        from kazma_core.memory.hygiene import invalidate_belief

        invalidate_belief("b_t1", conn=conn)

        assert "b_t1" in backend.rows, "dead belief must still exist in mirror"
        row = backend.rows["b_t1"]
        assert row["valid_until"] is not None
        assert row["invalidated_at"] is not None

    def test_supersede_marks_old_row_dead_in_mirror(self, mem_db, monkeypatch):
        conn, backend = mem_db
        _add_belief(conn, "qudrafit_ai", "is_available", "offline", "b_old")

        from kazma_core.memory.belief_mutation import mutate_belief

        mutate_belief(
            conn,
            "qudrafit_ai",
            "is_available",
            "available",
            extraction_method="user_explicit",
            predicate_type="functional",
        )

        old = backend.rows.get("b_old")
        assert old is not None, "superseded row must be tombstoned, not vanish"
        assert old["invalidated_at"] is not None

    def test_restore_repushes_live_state(self, mem_db, monkeypatch):
        """Undo paths flip invalidated_at back to NULL — mirror must follow."""
        conn, backend = mem_db
        _add_belief(conn, "thravor", "brand_name_status", "backup", "b_r1")
        _invalidate(conn, "b_r1")
        sb.remirror_belief_by_id(conn, "b_r1")
        assert backend.rows["b_r1"]["invalidated_at"] is not None

        # Operator undo: flip back to live locally, re-mirror.
        conn.execute(
            "UPDATE beliefs SET valid_until=NULL, invalidated_at=NULL WHERE id='b_r1'"
        )
        conn.commit()
        sb.remirror_belief_by_id(conn, "b_r1")
        assert backend.rows["b_r1"]["valid_until"] is None
        assert backend.rows["b_r1"]["invalidated_at"] is None


class TestArchiveUnmirror:
    def test_macro_sleep_archive_deletes_from_mirror(self, mem_db, monkeypatch):
        conn, backend = mem_db
        now = time.time()
        _add_belief(conn, "old_brand", "status", "dead", "b_arch")
        # Age past archive window.
        conn.execute(
            "UPDATE beliefs SET valid_until=?, invalidated_at=? WHERE id='b_arch'",
            (now - 40 * 86400, now - 39 * 86400),
        )
        conn.commit()

        from kazma_core.memory.macro_sleep import run_macro_sleep

        run_macro_sleep(
            conn,
            cfg={"v2": {"archive_after_days": 30}},
            tenant_id="default",
        )

        # Row left the SQLite SoT...
        local = conn.execute("SELECT COUNT(*) FROM beliefs WHERE id='b_arch'").fetchone()[0]
        assert local == 0
        # ...and left the mirror with it.
        assert "b_arch" in backend.deleted


@pytest.fixture()
def repair(mem_db, monkeypatch):
    from tests.test_memory_copy_forget import _Cursor

    conn, _ = mem_db
    server = sqlite3.connect(":memory:")
    server.create_function("md5", 1, lambda s: None if s is None else
                           hashlib.md5(s.encode(), usedforsecurity=False).hexdigest())
    pg = sb.PostgresStateBackend("stand-in")
    pg._make_tables(lambda cur, ddl: [cur.execute(q) for q in ddl], server.cursor())
    pg._ensure = lambda: None
    pg._connect = lambda: Mock(cursor=lambda: server.cursor(_Cursor), commit=server.commit)
    monkeypatch.setattr(sb, "get_state_backend", lambda: pg)
    monkeypatch.setattr(sb, "_this_install_id", lambda: "here")
    monkeypatch.setattr(sb, "state_conflict_policy", lambda: "last_write_wins")
    yield conn, pg, server
    server.close()


class TestReconcile:
    def test_repair_keeps_unproven_rows(self, repair):
        conn, pg, server = repair
        for i in range(10):
            _add_belief(conn, "office", "name", "common", str(i))
            assert sb.remirror_belief_by_id(conn, str(i))
        conn.execute("INSERT INTO memory_forgotten(tenant_id, session_key, turn_number, question_sha, "
                     "forgotten_at) VALUES ('default', 'closed', 0, '', 100)")
        rows = [("foreign", '{"install":"away","chat":"closed"}'), ("unknown", '{"chat":"closed"}'),
                ("broken", "{"), ("ours", '{"install":"here"}'), ("gone", '{"install":"here","chat":"closed"}')]
        server.executemany("INSERT INTO kazma_beliefs(id, tenant_id, metadata_json) VALUES (?, 'default', ?)", rows)
        server.commit()
        preview = sb.reconcile_state_beliefs(conn, dry_run=True)
        assert len(pg.mirror_belief_snapshot()) == 15
        stats = sb.reconcile_state_beliefs(conn)
        kept = ["broken", "foreign", "ours", "unknown"]
        assert sorted(set(pg.mirror_belief_snapshot()) - {str(i) for i in range(10)}) == kept
        assert preview["kept_mirror_only_ids"] == kept
        for report in (preview, stats):
            assert report["kept_mirror_only"] == 4
            assert report["planned_deletions"] == 1
            assert report["errors"] == report["inserted"] == report["tombstoned"] == 0
        assert preview["deleted_mirror_only"] == 0 and stats["deleted_mirror_only"] == 1

    def test_repair_requires_the_same_writer_at_delete(self, repair, monkeypatch):
        from kazma_core.memory import forget

        conn, pg, server = repair
        assert pg.mirror_belief({"id": "moved", "tenant_id": "team"})
        conn.execute("INSERT INTO beliefs_archive VALUES ('moved', 'team', '{}', 100)")
        conn.commit()
        with monkeypatch.context() as patch:
            patch.setattr(sb, "_this_install_id", lambda: None)
            assert sb.reconcile_state_beliefs(conn)["kept_mirror_only"] == 1
        check = forget.forgotten_in_copy

        def replace(*args, **kwargs):
            server.execute("UPDATE kazma_beliefs SET metadata_json = ?", (json.dumps({"install": "away"}),))
            server.commit()
            return check(*args, **kwargs)

        monkeypatch.setattr(forget, "forgotten_in_copy", replace)
        stats = sb.reconcile_state_beliefs(conn)
        assert stats["deleted_mirror_only"] == 0 and stats["errors"] == 1
        assert "moved" in pg.mirror_belief_snapshot()

    @pytest.mark.parametrize("refusal", ["IGNORE", "FAIL, 'refused'"])
    def test_repair_reports_refused_delete(self, repair, monkeypatch, tmp_path, capsys, refusal):
        from scripts import reconcile_memory_mirror

        conn, pg, server = repair
        for i in range(10):
            _add_belief(conn, "office", "name", "common", str(i))
            assert sb.remirror_belief_by_id(conn, str(i))
        assert pg.mirror_belief({"id": "archived", "tenant_id": "team"})
        conn.execute("INSERT INTO beliefs_archive VALUES ('archived', 'team', '{}', 100)")
        conn.commit()
        server.execute("INSERT INTO kazma_beliefs(id,tenant_id) VALUES ('check-me','team')")
        server.execute(f"CREATE TRIGGER refuse BEFORE DELETE ON kazma_beliefs BEGIN SELECT RAISE({refusal}); END")
        path = tmp_path / "made-up.db"
        with closing(sqlite3.connect(path)) as fake:
            conn.backup(fake)
        monkeypatch.setitem(sys.modules, "dotenv", Mock())
        args = ["repair", "--db", str(path)]
        monkeypatch.setattr(sys, "argv", [*args, "--dry-run"])
        assert reconcile_memory_mirror.main() == 0
        preview = capsys.readouterr().out
        monkeypatch.setattr(sys, "argv", args)
        assert reconcile_memory_mirror.main() == 1
        report = capsys.readouterr().out
        for output in (preview, report):
            assert "planned_deletions: 1" in output and "kept_mirror_only: 1" in output
            assert "deleted_mirror_only: 0" in output and "writing install" in output
        assert "errors: 1" in report and "Repair incomplete" in report
        assert "errors: 0" in preview and "Repair incomplete" not in preview
        assert "check-me" in preview and "check-me" not in report
        assert "archived" in pg.mirror_belief_snapshot()

    def test_repair_leaves_another_regions_and_another_spaces_row(self, repair, monkeypatch):
        """An archive entry proves a removal only in its own space, and only
        where the conflict policy lets this region write."""
        conn, pg, server = repair
        monkeypatch.setattr(sb, "state_conflict_policy", lambda: "origin_wins")
        monkeypatch.setattr(sb, "state_region", lambda: "kw")
        server.executemany("INSERT INTO kazma_beliefs(id, tenant_id, metadata_json) VALUES (?, 'team', ?)", [
            ("other-region", '{"install":"here","region":"eu"}'), ("other-space", '{"install":"here","region":"kw"}'),
            ("mine", '{"install":"here","region":"kw"}')])
        server.commit()
        conn.executemany("INSERT INTO beliefs_archive VALUES (?, ?, '{}', 100)",
                         [("other-region", "team"), ("other-space", "default"), ("mine", "team")])
        conn.commit()
        stats = sb.reconcile_state_beliefs(conn)
        assert (stats["deleted_mirror_only"], stats["errors"]) == (1, 0)
        assert set(pg.mirror_belief_snapshot()) == {"other-region", "other-space"}

    @pytest.mark.parametrize("value", ["ZEBRA-4711", "\u0643\u0627\u0638\u0645\u0647-\u0664\u0667"])
    def test_repair_pushes_a_fact_as_it_is_now(self, repair, monkeypatch, value):
        """Forgotten after the scan: the push must not carry the old text."""
        conn, pg, server = repair
        _add_belief(conn, "code", "is", value, "late")
        digest = sb._belief_digest

        def forgotten_meanwhile(row):
            conn.execute("UPDATE beliefs SET subject='', predicate='', object='', valid_until=1, invalidated_at=1")
            conn.commit()
            return digest(row)

        monkeypatch.setattr(sb, "_belief_digest", forgotten_meanwhile)
        assert sb.reconcile_state_beliefs(conn)["errors"] == 0
        assert value not in str(server.execute("SELECT * FROM kazma_beliefs").fetchall())
        assert "late" in pg.mirror_belief_snapshot()

    def test_repair_scrubs_stale_tombstone(self, repair):
        conn, _, server = repair
        _add_belief(conn, "office", "name", "stale", "b")
        _invalidate(conn, "b")
        assert sb.remirror_belief_by_id(conn, "b")
        conn.execute("UPDATE beliefs SET subject='', predicate='', object='', metadata_json=?",
                     (json.dumps({"forgotten": {"at": 100}}),))
        conn.commit()
        assert sb.reconcile_state_beliefs(conn)["errors"] == 0
        assert "stale" not in str(server.execute("SELECT * FROM kazma_beliefs").fetchone())

    def test_reconcile_heals_all_three_drift_classes(self, repair):
        conn, backend, server = repair
        # live in both, in sync
        _add_belief(conn, "ok_subject", "status", "fine", "r_ok")
        assert sb.remirror_belief_by_id(conn, "r_ok")
        # dead locally but live in mirror (the prod finding)
        _add_belief(conn, "dead_subject", "status", "whatever", "r_dead")
        assert sb.remirror_belief_by_id(conn, "r_dead")
        _invalidate(conn, "r_dead")
        # A mirror-only fact this install wrote and then queued for removal.
        _add_belief(conn, "ghost", "status", "gone", "r_ghost")
        assert sb.remirror_belief_by_id(conn, "r_ghost")
        conn.execute("DELETE FROM beliefs WHERE id = 'r_ghost'")
        conn.commit()

        stats = sb.reconcile_state_beliefs(conn, dry_run=True)
        assert stats["planned_deletions"] == 1 and stats["deleted_mirror_only"] == 0
        assert "r_ghost" in backend.mirror_belief_snapshot()
        assert stats["tombstoned"] == 1
        assert stats["inserted"] == 0

        stats = sb.reconcile_state_beliefs(conn)
        assert stats["deleted_mirror_only"] == 1
        assert stats["tombstoned"] == 1
        assert server.execute("SELECT invalidated_at FROM kazma_beliefs WHERE id='r_dead'").fetchone()[0] is not None
        assert "r_ghost" not in backend.mirror_belief_snapshot()

        # Fully healed: second pass finds nothing to do.
        again = sb.reconcile_state_beliefs(conn)
        assert again["deleted_mirror_only"] == 0
        assert again["tombstoned"] == 0
        assert again["inserted"] == 0

    def test_drift_summary_counts_poison(self, mem_db, monkeypatch):
        conn, backend = mem_db
        _add_belief(conn, "live_ok", "x", "y", "d_live")
        backend.rows["d_live"] = {"valid_until": None, "invalidated_at": None}
        _add_belief(conn, "poison", "x", "y", "d_poison")
        _invalidate(conn, "d_poison")
        backend.rows["d_poison"] = {"valid_until": None, "invalidated_at": None}

        summary = sb.mirror_drift_summary(conn)
        assert summary["dead_mismatch"] == 1
        assert summary["only_in_mirror"] == 0

    @pytest.mark.parametrize(("dead", "removed", "said"), [(0, 0, False), (1, 0, True), (0, 1, True)])
    def test_the_nightly_check_names_only_what_the_repair_mends(self, monkeypatch, caplog, dead, removed, said):
        from kazma_core.memory import export, worker_bootstrap

        monkeypatch.setattr(export, "export_nightly_snapshots", lambda **_: [])
        monkeypatch.setattr(sb, "mirror_drift_summary", lambda conn: {"only_in_mirror": 3, "dead_mismatch": dead})
        monkeypatch.setattr(sb, "reconcile_state_beliefs",  # it looks, and never repairs by itself
                            lambda conn, dry_run=False: {"planned_deletions": removed if dry_run else 0})
        assert asyncio.run(worker_bootstrap._handle_nightly_export({}))
        assert ("MIRROR DRIFT" in caplog.text) is said
