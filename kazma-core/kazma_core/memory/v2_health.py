"""V2 cognitive-engine health builder.

Returns a compact status dict consumed by the Web Dashboard and the TUI
Memory panel. Mirrors the shape of :func:`build_memory_health` (legacy)
so the UI renderers can treat both uniformly.

Reports:
  - V2 stack status (use_new_stack flag, DB availability)
  - Belief counts (active / superseded / archived)
  - Episode counts per tier (working / episodic / recall / archived)
  - Entity + procedural DAG counts
  - Worker queue depth (pending / processing / failed)
  - Recent audit-log activity
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from kazma_core.memory.local_model import WAIT_REASON
from kazma_core.memory.tenant_view import sees_every_tenant

logger = logging.getLogger(__name__)

__all__ = ["build_v2_health", "count_current_facts"]


def count_current_facts(tenant_id: str | None = None) -> int | None:
    """How many facts memory holds now (current beliefs), for one tenant or all.

    Read-only. ``None`` when the memory database cannot be read -- the caller
    says "unknown", never a zero that is not true.
    """
    from kazma_core.paths import primary_memory_db

    path = Path(primary_memory_db())
    if not path.is_file():
        return 0
    sql = "SELECT COUNT(*) FROM beliefs WHERE valid_until IS NULL AND invalidated_at IS NULL"
    params: tuple[Any, ...] = ()
    if tenant_id is not None:
        sql += " AND tenant_id = ?"
        params = (tenant_id,)
    try:
        from kazma_core.db.sqlite_session import connect_read_only
        conn = connect_read_only(path)
    except sqlite3.Error:
        logger.debug("[v2_health] memory database unreadable", exc_info=True)
        return None
    try:
        return int(conn.execute(sql, params).fetchone()[0])
    except sqlite3.Error:
        logger.debug("[v2_health] fact count failed", exc_info=True)
        return None
    finally:
        conn.close()


class _Kept:
    """One view's counts: the change counter they were read at, and until when."""

    def __init__(self) -> None:
        self.lock = threading.Lock()  # one reader counts, the same view's others wait for it
        self.seq: int | None = None
        self.until = 0.0
        self.counts: dict[str, Any] | None = None


_COUNTS_LOCK = threading.Lock()  # for the table below only, never held while counting
_COUNTS: dict[tuple, _Kept] = {}


def _lifecycle_signals(out: dict[str, Any], *, install_details: bool) -> None:
    """Mark *out* degraded for what memory gave up on or cannot do:

    * an unresolved failed job or repeated errors saving a turn;
    * a maintenance sweep failing three passes in a row (M20, ``sweeps``);
    * the embedder's breaker open: meaning search is off and recall answers
      from keywords, marked degraded (M16, ``embedder``).
    """
    from kazma_core.memory.embedder import embedder_health
    from kazma_core.memory.worker_bootstrap import sweep_health

    out["sweeps"] = sweep_health() if install_details else {}
    out["embedder"] = embedder_health()
    pt = out.get("post_turn") or {}
    recovered = (pt.get("last_ok_at") or 0) > (pt.get("last_error_at") or 0)
    write_errors = int(pt.get("mirror_fail") or 0) + int(pt.get("extract_fail") or 0)
    if pt.get("last_error") and not recovered and out["status"] == "ACTIVE":
        out["status_detail"] = "post_turn_errors"
    for failing, detail in (
        (out["queue"]["failed"] >= 1, "dead_letters"),
        (write_errors >= 3 and not recovered, "writes_failing"),
        (any(int(s.get("consecutive_failures") or 0) >= 3 for name, s in out["sweeps"].items()
             if name != "memory graph sync"), "sweep_failing"),
        (out["embedder"].get("state") == "open", "embedder_unavailable"),
    ):
        if failing:
            out["status"] = "DEGRADED"
            out["status_detail"] = detail


def _page_state(out: dict[str, Any]) -> None:
    """Separate a task needing review from a limit on saving or finding memories."""
    reason, unread = out.get("status_detail", ""), out["status"] == "DEGRADED"
    if unread and not out["db_available"]:
        reason = "database_unavailable"
    elif not out["use_new_stack"]:
        reason = "paused"
    elif not out["db_available"]:
        reason = "not_started"  # no file yet: it is made with the first conversation
    elif unread and not reason:
        reason = "status_unknown_desc"
    out["page_reason"] = reason
    out["page_state"] = ("attention" if reason in ("dead_letters", "post_turn_errors", "status_unknown_desc")
                         else "limited" if reason not in ("", "not_started") else "working")


def _queue_ages(ops_conn: Any) -> dict[str, Any]:
    """How long the oldest pending task has waited and the oldest running one
    has run, and each task type's last success (Memory audit M20: health
    showed counts only, so a stuck queue read as a busy one)."""
    import time as _time

    now = _time.time()
    out: dict[str, Any] = {"oldest_pending_s": None, "oldest_processing_s": None, "last_success": {}}
    try:
        row = ops_conn.execute(
            "SELECT MIN(CASE WHEN status = 'pending' AND error_log IS NOT ? THEN created_at END), "
            "MIN(CASE WHEN status = 'processing' THEN updated_at END), "
            "COUNT(*) FILTER (WHERE status='pending' AND error_log=?) FROM memory_task_queue",
            ("waits: " + WAIT_REASON,) * 2).fetchone()
        out["local_wait"] = row[2]
        if row and row[0] is not None:
            out["oldest_pending_s"] = round(now - float(row[0]), 1)
        if row and row[1] is not None:
            out["oldest_processing_s"] = round(now - float(row[1]), 1)
        out["last_success"] = {
            str(t): float(at) for t, at in ops_conn.execute(
                "SELECT task_type, MAX(updated_at) FROM memory_task_queue WHERE status = 'completed' "
                "GROUP BY task_type")
        }
    except sqlite3.Error:
        logger.warning("[v2_health] queue ages unreadable", exc_info=True)
    return out


#: The install's own state. Shown with ``install_details`` only: to the
#: install's own tenant and to an admin, never to a principal of another
#: tenant (engine errors and queue rows can carry any tenant's text).
_INSTALL_ONLY = (
    "queue",
    "recent_audits",
    "post_turn",
    "last_error",
    "last_reconsolidation",
    "findability",
    "vector_capability",
    "mirror",
    "embedder",
    "sweeps",
    "tenants",
    "incidents",
    "narrowing",
)


def _quality(out: dict[str, Any], tenant_id: str | None, *, scoped: bool) -> None:
    """The week's quality signals for the space (the memory framework
    audit's F14, part H: recalls, empty, degraded, used, corrected, growth;
    ``recall_records.signals``) and memory's open incidents
    (``quality_watch``). An open incident marks health degraded. Unscoped
    (the install's view) the signals are every space's."""
    import time as _time

    from kazma_core.memory.quality_watch import open_incidents
    from kazma_core.memory.recall_records import signals
    from kazma_core.memory.vector_engine import narrowing_health

    if "quality" not in out:
        out["quality"] = signals(since=_time.time() - 7 * 86400.0, tenant_id=tenant_id if scoped else None)
    out["incidents"] = open_incidents()
    # Meaning search narrowed past a size, checked against the full scan
    # (part H, F15): how often it was, and differed.
    out["narrowing"] = narrowing_health()
    if out["incidents"] and out.get("status") != "OFF":
        out["status"] = "DEGRADED"
        out["status_detail"] = "memory_incident"


def build_v2_health(
    tenant_id: str | None = None, *, install_details: bool = True
) -> dict[str, Any]:
    """Build the V2 cognitive-engine health snapshot.

    ``tenant_id`` narrows the belief, episode, entity and skill counts to one
    tenant; ``None`` and the install's own tenant ("default") count the whole
    install. ``install_details=False`` leaves out the install's own state
    (``_INSTALL_ONLY``, the graph backend's address) and marks the answer
    ``"scope": "tenant"``. Every URL password in the answer is masked.

    Returns::

        {
          "status": "ACTIVE" | "DEGRADED" | "OFF",
          "use_new_stack": bool,
          "db_available": bool,
          "beliefs": {"active": int, "superseded": int, "archived": int},
          "episodes": {"working": int, "episodic": int, "recall": int, "archived": int},
          "entities": int,
          "entity_key": "tenant_and_id" | "id",   # memory/entity_key.py (M21)
          "procedural_dags": {"active": int, "quarantine": int},
          "queue": {"pending": int, "processing": int, "failed": int},
          "recent_audits": int,
        }

    Never raises — a missing/broken DB returns status="OFF" with zeros.
    """
    scoped = not sees_every_tenant(tenant_id)
    # A tenant predicate for every count below: (" AND tenant_id=?", (tid,)).
    tsql = " AND tenant_id=?" if scoped else ""
    tparams: tuple = (tenant_id,) if scoped else ()
    # Read the flag from ConfigStore
    try:
        from kazma_core.memory.config import memory_v2_enabled

        use_new_stack = memory_v2_enabled()
    except Exception:
        use_new_stack = False

    out: dict[str, Any] = {
        "status": "OFF",
        "use_new_stack": use_new_stack,
        "db_available": False,
        "beliefs": {"active": 0, "superseded": 0, "archived": 0},
        "episodes": {"working": 0, "episodic": 0, "recall": 0, "archived": 0},
        "entities": 0,
        "procedural_dags": {"active": 0, "quarantine": 0},
        "queue": {"pending": 0, "processing": 0, "failed": 0},
        "recent_audits": 0,
        "post_turn": {},
        "embedder_ready": False,
        "last_error": None,
        "last_reconsolidation": None,
        "vector_capability": {},
        "graph": {
            "provider": "sqlite",
            "online": True,
            "dual_write": False,
            "paint_source": "sqlite",
            "detail": "",
        },
        "backends_mode": "local",
    }
    try:
        from kazma_core.memory.consolidator import get_post_turn_metrics

        out["post_turn"] = get_post_turn_metrics()
        out["last_error"] = out["post_turn"].get("last_error")
    except Exception:
        pass
    try:
        from kazma_core.memory.backends import vector_capability

        out["vector_capability"] = vector_capability()
    except Exception:
        pass
    try:
        from kazma_core.memory.backends import get_backends_cfg
        from kazma_core.memory.graph_backend import get_graph_backend, graph_capability

        cfg = get_backends_cfg()
        out["backends_mode"] = str(cfg.get("mode") or "local")
        gcfg = cfg.get("graph") or {}
        provider = str(gcfg.get("provider") or "sqlite").lower() or "sqlite"
        gcap = graph_capability(cfg)
        online = True
        dual = provider == "neo4j"
        if provider == "neo4j":
            gb = get_graph_backend()
            online = getattr(gb, "name", "") == "neo4j" and bool(
                getattr(gb, "available", False)
            )
        out["graph"] = {
            "provider": provider,
            "online": online,
            "dual_write": dual,
            "paint_source": "sqlite",
            "url": str(gcfg.get("url") or "") if dual else "",
            "detail": str(gcap.get("detail") or ""),
            "status": str(gcap.get("status") or ("online" if online else "offline")),
        }
    except Exception:
        pass
    try:
        from kazma_core.config_store import get_config_store

        lr = get_config_store().get("memory.v2.last_reconsolidation")
        if isinstance(lr, dict):
            out["last_reconsolidation"] = lr
    except Exception:
        pass
    # What this process holds, never a build: health is polled, and building
    # the embedder loads its model (embedder_readiness).
    from kazma_core.memory.embedder import embedder_readiness

    readiness = embedder_readiness()
    out["embedder_ready"] = readiness["ready"]
    out["embedder_state"] = readiness["state"]

    count_failed = False

    def _safe_count(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> int:
        nonlocal count_failed
        try:
            return int(conn.execute(sql, params).fetchone()[0])
        except sqlite3.Error:
            count_failed = True
            return 0

    def count_rows(primary_conn: sqlite3.Connection, ops_conn: sqlite3.Connection | None) -> dict:
        nonlocal count_failed
        from kazma_core.memory.recall_records import signals

        out: dict = {"beliefs": {}, "episodes": {}, "procedural_dags": {}}
        # Beliefs
        out["beliefs"]["active"] = _safe_count(
            primary_conn,
            "SELECT COUNT(*) FROM beliefs WHERE valid_until IS NULL AND invalidated_at IS NULL"
            + tsql,
            tparams,
        )
        out["beliefs"]["superseded"] = _safe_count(
            primary_conn,
            "SELECT COUNT(*) FROM beliefs WHERE valid_until IS NOT NULL" + tsql,
            tparams,
        )
        out["beliefs"]["archived"] = _safe_count(
            primary_conn, "SELECT COUNT(*) FROM beliefs_archive WHERE 1=1" + tsql, tparams
        )

        # Episodes per tier
        for tier in ("working", "episodic", "recall", "archived"):
            out["episodes"][tier] = _safe_count(
                primary_conn,
                "SELECT COUNT(*) FROM episodes WHERE tier=?" + tsql,
                (tier, *tparams),
            )

        # Memory kept under a tenant that is no space (the retired
        # per-platform and per-user modes): counted, never merged here.
        if install_details:
            try:
                from kazma_core.memory.tenant_view import tenants_outside_spaces

                out["tenants"] = tenants_outside_spaces(primary_conn)
            except (sqlite3.Error, RuntimeError):
                count_failed = True
                logger.warning("[v2_health] memory tenants could not be counted", exc_info=True)

        # Findability (docs/plans/MEMORY_NOTHING_LOST_PLAN.md, item G): the
        # install's repair and recovery state.
        if install_details:
            findability = _findability(primary_conn)
            if findability is None:
                count_failed = True
            else:
                out["findability"] = findability

        # Weekly topic summaries (plan C2): written, being rewritten, weeks done.
        try:
            from kazma_core.memory.topic_summaries import summary_health

            out["summaries"] = summary_health(primary_conn, tenant_id=tenant_id if scoped else None)
        except sqlite3.Error:
            count_failed = True
            logger.warning("[v2_health] weekly summary counts unreadable", exc_info=True)

        # How clean the graph is (graph_hygiene): read-only counts + examples,
        # beside the graph store's own entries. Assigned whole from 2026-10-03,
        # it dropped them: the Memory page said "graph: sqlite" over a Neo4j
        # store, and the copy's state never reached health (found 2026-11-13).
        try:
            from kazma_core.memory.graph_hygiene import graph_hygiene_report

            out["hygiene"] = graph_hygiene_report(primary_conn, tenant_id=tenant_id)
        except sqlite3.Error:
            count_failed = True
            logger.warning("[v2_health] graph hygiene counts unreadable", exc_info=True)

        # Entities + procedural DAGs
        only = tenant_id if scoped else None
        out["entities"] = _safe_count(
            primary_conn, "SELECT COUNT(*) FROM entities WHERE (? IS NULL OR tenant_id = ?)", (only, only)
        )
        # Which key the store has (memory/entity_key.py, Memory audit M21):
        # "id" until the operator migrates a store made before 2026-10-15.
        try:
            from kazma_core.memory.entity_key import tenant_keyed

            out["entity_key"] = "tenant_and_id" if tenant_keyed(primary_conn) else "id"
        except sqlite3.Error:
            count_failed = True
            logger.warning("[v2_health] entity key unreadable", exc_info=True)
        out["procedural_dags"]["active"] = _safe_count(
            primary_conn,
            "SELECT COUNT(*) FROM procedural_dags WHERE status='active'" + tsql,
            tparams,
        )
        out["procedural_dags"]["quarantine"] = _safe_count(
            primary_conn,
            "SELECT COUNT(*) FROM procedural_dags WHERE status='quarantine'" + tsql,
            tparams,
        )

        if ops_conn is not None:
            out["recent_audits"] = _safe_count(
                ops_conn, "SELECT COUNT(*) FROM memory_audit_log WHERE timestamp > ?", (time.time() - 86400,))
        out["quality"] = signals(since=time.time() - 7 * 86400, tenant_id=tenant_id if scoped else None, health=True)
        if out["quality"].pop("_failed", False) or not out["quality"]["available"]:
            count_failed = True
        return out

    primary_conn = ops_conn = None
    try:
        from kazma_core.memory import embedder, graph_sync, state_backend, sweep_cursors
        from kazma_core.memory.schema_v2 import ensure_ops_schema, ensure_primary_schema
        from kazma_core.paths import memory_ops_db, primary_memory_db

        def open_ops() -> None:
            nonlocal ops_conn
            if ops_conn is None and install_details and Path(memory_ops_db()).is_file():
                ops_conn = sqlite3.connect(memory_ops_db(), check_same_thread=False)
                ensure_ops_schema(ops_conn)

        path = Path(primary_memory_db())
        if not path.is_file():
            return _finish_health(out, install_details)
        st = path.stat()  # before it is opened: a replaced file never gets the old one's counts
        primary_conn = sqlite3.connect(path, check_same_thread=False)
        primary_conn.row_factory = sqlite3.Row
        key = (path, st.st_dev, st.st_ino, getattr(st, "st_birthtime_ns", None), tparams, install_details,
               embedder.get_embedding_model_name(), embedder.get_embedding_dim())
        with _COUNTS_LOCK:
            kept = _COUNTS.setdefault(key, _Kept())
            if len(_COUNTS) > 32:
                del _COUNTS[next(iter(_COUNTS))]
        with kept.lock:
            now = time.monotonic()
            counts = kept.counts if now < kept.until and kept.seq == sweep_cursors._seq(primary_conn) else None
            if counts is None:
                ensure_primary_schema(primary_conn)
            out["db_available"] = True
            if counts is None:
                open_ops()
                # The counter from BEFORE the reads, so a commit in between counts again.
                seq = sweep_cursors._seq(primary_conn)
                counts = count_rows(primary_conn, ops_conn)
                if not count_failed:
                    kept.seq, kept.until, kept.counts = seq, now + 60, counts
        open_ops()
        out.update(counts)
        out["graph"].update(out.pop("hygiene", {}))
        out["graph"]["copy"] = graph_sync.graph_copy_status(primary_conn)
        out["mirror"] = state_backend.last_mirror_sync()
        if ops_conn is not None:
            from kazma_core.memory.task_queue import queue_failures

            failed = [(tid, job) for tid, (job, done) in queue_failures(ops_conn).items() if not done]
            out["queue"]["failed"] = len(failed)
            if failed:
                out["queue"]["failed_job"] = failed[0][1]
                out["queue"]["failed_id"] = None if scoped else failed[0][0]  # it can name another space's turn
            for st in ("pending", "processing"):
                out["queue"][st] = _safe_count(
                    ops_conn, "SELECT COUNT(*) FROM memory_task_queue WHERE status=?", (st,)
                )
            out["queue"].update(_queue_ages(ops_conn))

        # Overall status
        if out["db_available"]:
            # V1 dual-stack is gone — OFF when use_new_stack false means
            # injection/post-turn disabled, not "legacy RRF active".
            out["status"] = "ACTIVE" if use_new_stack else "OFF"
        _lifecycle_signals(out, install_details=install_details)
    except Exception:
        logger.debug("[v2_health] build failed", exc_info=True)
        out["status"] = "DEGRADED"
    finally:
        for conn in (primary_conn, ops_conn):
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    _quality(out, tenant_id, scoped=scoped)
    return _finish_health(out, install_details)


def _finish_health(out: dict[str, Any], install_details: bool) -> dict[str, Any]:
    _page_state(out)
    if not install_details:
        for key in _INSTALL_ONLY:
            out.pop(key, None)
        graph = out.get("graph")
        if isinstance(graph, dict):
            graph.pop("url", None)
            graph.pop("detail", None)
        out["scope"] = "tenant"
    from kazma_core.security.url_credentials import mask_url_credentials_deep

    return mask_url_credentials_deep(out)


def _findability(primary_conn: sqlite3.Connection) -> dict[str, Any] | None:
    """What meaning search can compare, what waits for the 15-minute repair,
    and the memories the pre-2026-09-26 archive rule erased. ``None`` when the
    stores cannot be read."""
    from kazma_core.config_store import get_config_store
    from kazma_core.db.pg_helpers import store_errors
    from kazma_core.memory.file_turn_copies import file_copy_counts
    from kazma_core.memory.old_turn_damage import old_damage_counts
    from kazma_core.memory.legacy_tables import legacy_archive_counts
    from kazma_core.memory.reembed import vector_repair_counts
    from kazma_core.memory.rehydrate import STATE_KEY, erased_counts
    from kazma_core.memory.text_fill import text_fill_counts
    from kazma_core.memory.turn_reconcile import STATE_KEY as RECONCILE_KEY

    try:
        findability: dict[str, Any] = {
            "vectors": vector_repair_counts(primary_conn),
            "erased": erased_counts(primary_conn),
            "legacy_archive": legacy_archive_counts(primary_conn),
            # Memories the old 4,000-character cut shortened: brought back
            # from the chat, never cut, or with no whole copy left.
            "cut_text": text_fill_counts(primary_conn),
            # The copies of old turns with a file (2026-12): keyed so a forget
            # takes them all, the only copy of their turn, left with a reason
            # ("left:<reason>"), or still to be looked at.
            "old_file_copies": file_copy_counts(primary_conn),
            # What the forgets by number left (2026-12): turns written back
            # forgotten again, left with a reason ("left:<reason>"), kept,
            # facts emptied on remembered turns, or still to be looked at.
            "old_turn_damage": old_damage_counts(primary_conn),
        }
        state = get_config_store().get(STATE_KEY)
        if isinstance(state, dict) and isinstance(state.get("last"), dict):
            findability["last_recovery"] = state["last"]
        reconcile = get_config_store().get(RECONCILE_KEY)
        if isinstance(reconcile, dict) and isinstance(reconcile.get("last"), dict):
            findability["turn_reconcile"] = reconcile["last"]
        return findability
    except store_errors():
        logger.debug("[v2_health] findability counts failed", exc_info=True)
        return None
