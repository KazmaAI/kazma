#!/usr/bin/env python3
"""Retroactive session scanner — extract V2 beliefs from old chat sessions.

Scans every stored chat (the store in use: Postgres or ``chat_sessions.db``)
and Time Travel's saved steps, and runs the V2 belief extraction
pipeline (heuristic + optional LLM) on each user/assistant pair. This recovers
important facts (reminders, preferences, identity, project info) from
conversations that happened before the V2 memory system was deployed or before
the episode recall bug was fixed.

A chat is scanned in its own space (Spaces), under the person who asked:
a shared space files a fact under its speaker, and a first-person fact whose
speaker is not known is not filed. It used to file every space's chats under
one ``--tenant-id``, the owner's when none was named.

Each turn keeps its original time and outside sources; one that already
yielded scan facts is skipped. A saved step has no times, so a chat the
store holds is read from the store alone.

Usage:

    # Dry run — report what would be scanned without writing
    python scripts/scan_old_sessions.py --dry-run

    # Full scan with heuristic extraction only (fast, no LLM calls)
    python scripts/scan_old_sessions.py

    # Full scan with LLM deep-pass (slower, more accurate)
    python scripts/scan_old_sessions.py --use-llm

    # Limit to N most recent sessions
    python scripts/scan_old_sessions.py --max-sessions 50

    # Scan one space only (default: every space)
    python scripts/scan_old_sessions.py --tenant-id sp1234

    # Scan only sessions newer than a date
    python scripts/scan_old_sessions.py --since "2026-07-01"
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sqlite3
import sys
from collections import deque
from collections.abc import Container
from pathlib import Path
from typing import Any, NamedTuple

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                    handlers=[logging.StreamHandler(sys.__stderr__)])
logger = logging.getLogger(__name__)


def resolve_snapshots_db() -> str:
    """Find the snapshots.db path."""
    try:
        from kazma_core.paths import data_dir

        return str(data_dir() / "snapshots.db")
    except Exception:
        return "kazma-data/snapshots.db"


def resolve_memory_dbs() -> tuple[str, str]:
    """Return (primary_memory_db, memory_ops_db) paths."""
    try:
        from kazma_core.paths import memory_ops_db, primary_memory_db

        return primary_memory_db(), memory_ops_db()
    except Exception:
        return "kazma-data/memory_state.db", "kazma-data/memory_ops.db"


def load_snapshots_sessions(
    db_path: str, *, max_sessions: int | None = None, since: str | None = None,
    tenant_id: str | None = None, stored: Container[str] = (),
) -> list[dict[str, Any]]:
    """Load latest snapshot state for each thread from snapshots.db, with the
    space the thread's record names (a thread with none is from before
    Spaces: its state's, else the owner's). The threads in *stored* are left
    to the chat store, which knows when each message was said."""
    from kazma_core.spaces.scope import space_of_record
    from kazma_core.spaces.threads import record_of

    if not Path(db_path).exists():
        logger.info("Snapshots DB not found: %s", db_path)
        return []

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        tables = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='snapshots'"
        ).fetchall()
        if not tables:
            logger.info("No 'snapshots' table found in %s", db_path)
            return []

        query = """
            SELECT s1.thread_id, s1.state_json, s1.timestamp
            FROM snapshots s1
            WHERE s1.timestamp = (
                SELECT MAX(s2.timestamp) FROM snapshots s2 WHERE s2.thread_id = s1.thread_id
            )
        """
        params: list[Any] = []
        if since:
            query += " AND s1.timestamp >= ?"
            params.append(since)

        query += " ORDER BY s1.timestamp DESC"
        rows = conn.execute(query, params).fetchall()
        sessions = []
        for r in rows:
            try:
                st = json.loads(r["state_json"] or "{}")
                messages = st.get("messages", [])
            except (json.JSONDecodeError, TypeError, AttributeError):
                st, messages = {}, []
            record = record_of(r["thread_id"])
            space = record.space_id if record is not None else space_of_record(st.get("tenant_id"))
            if tenant_id not in (None, space) or r["thread_id"] in stored:
                continue
            if max_sessions and len(sessions) >= max_sessions:
                break

            sessions.append({
                "tenant_id": space,
                "session_id": r["thread_id"],
                "thread_id": r["thread_id"],
                "messages": messages,
                "created_at": r["timestamp"],
                "updated_at": r["timestamp"],
                "title": f"Snapshot Thread {r['thread_id'][:8]}",
            })
        return sessions
    finally:
        conn.close()


def load_sessions(
    db_path: str | None = None, *, max_sessions: int | None = None, since: str | None = None,
    tenant_id: str | None = None, seen: set[str] | None = None,
) -> list[dict[str, Any]]:
    """The chats of the store in use (Postgres, or ``chat_sessions.db``; a save
    the store refused counts), each with its space; *db_path* reads that
    SQLite file instead. Newest first. *seen* gets every thread it passes."""
    from kazma_core.memory.chat_history import sessions_changed_since

    sessions: deque[dict[str, Any]] = deque(maxlen=max_sessions or None)  # the newest: they come oldest first
    after = (since or "", "")
    while page := sessions_changed_since(after, limit=200, sqlite_path=Path(db_path) if db_path else None):
        after = (page[-1]["updated_at"], page[-1]["session_id"])
        if seen is not None:
            seen.update(row["thread_id"] or row["session_id"] for row in page)
        sessions.extend(
            {**row, "thread_id": row["thread_id"] or row["session_id"], "title": ""}
            for row in page
            if tenant_id in (None, row["tenant_id"])
        )
    return list(reversed(sessions))


class _Turn(NamedTuple):
    user: str
    answer: str
    author: str
    uid: str
    number: int
    when: float | None
    outside: list[str]
    forms: tuple[str, ...]
    pair: int  # its number among answered questions, 0 when unanswered


def extract_turn_pairs(messages: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """The same questions and final replies for the dry run as for extraction."""
    return [(turn.user, turn.answer) for turn in extract_turns(messages)]


def _pair_numbers(messages: list[dict[str, Any]]) -> dict[int, int]:
    """``turn number -> its number among the answered questions``, the one a
    fact scanned before 2026-12-30 was filed under."""
    from kazma_core.agent.steer import is_steer_row, opens_turn
    from kazma_core.memory.chat_history import normalize_message
    from kazma_core.memory.consolidator import message_text

    pairs: dict[int, int] = {}
    number = asked = 0
    for msg in map(normalize_message, messages or []):
        opens, text = opens_turn(msg), message_text(msg.get("content")).strip()
        number += 1 if opens or is_steer_row(msg) else 0
        if opens and text and not text.startswith("/"):
            asked = number
        elif asked and text and msg.get("role") == "assistant":
            pairs[asked], asked = len(pairs) + 1, 0
    return pairs


def extract_turns(messages: list[dict[str, Any]]) -> list[_Turn]:
    """Use reconciliation's numbering and sources, with the live writer's wording."""
    from kazma_core.memory.turn_reconcile import _read_turns

    pairs = _pair_numbers(messages)
    # steer.turn_forms gives the original question first, then the question
    # with the steers' words when present. Keep every form for legacy forgets.
    return [
        _Turn(forms[1] if len(forms) > 1 else question, answer, author or "", uid, number, when, outside, forms,
              pairs.get(number, 0))
        for number, question, answer, when, author, outside, uid, forms in _read_turns(messages)
    ]


def turns_said_here(session: dict[str, Any], copied: dict[str, float]) -> list[_Turn]:
    """A copied chat contributes only turns known to have opened here."""
    since = copied.get(str(session.get("thread_id") or session["session_id"]))
    return [turn for turn in extract_turns(session["messages"])
            if since is None or (turn.when is not None and turn.when >= since)]


def run_heuristic_extraction(
    primary_conn: sqlite3.Connection,
    ops_conn: sqlite3.Connection,
    user_text: str,
    assistant_text: str,
    *,
    session_id: str,
    turn: int,
    tenant_id: str,
    now: float,
    outside: list[str],
    said_by: str | None = None,
    turn_uid: str = "",
) -> int:
    """Run heuristic belief extraction on one turn (named by its id,
    *turn_uid*, when its stored row has one). Returns count of beliefs extracted."""
    try:
        from kazma_core.memory.belief_extractor import extract_and_apply_beliefs_sync

        stats = extract_and_apply_beliefs_sync(
            primary_conn,
            ops_conn,
            user_text,
            assistant_text,
            session_id=session_id,
            turn=turn,
            turn_uid=turn_uid,
            tenant_id=tenant_id,
            said_by=said_by,
            extraction_method="retroactive_scan",
            now=now,
            outside=outside,
        )
        return stats.get("applied", 0)
    except Exception as e:
        logger.debug("Heuristic extraction failed for %s turn %d: %s", session_id, turn, e)
        return 0


async def run_llm_extraction(
    primary_conn: sqlite3.Connection,
    ops_conn: sqlite3.Connection,
    user_text: str,
    assistant_text: str,
    *,
    session_id: str,
    turn: int,
    tenant_id: str,
    now: float,
    outside: list[str],
    said_by: str | None = None,
    ignore_filler: bool = False,
    turn_uid: str = "",
) -> int:
    """Run LLM belief extraction on one turn (named by its id, as
    :func:`run_heuristic_extraction`). Returns count of beliefs extracted."""
    try:
        from kazma_core.memory.belief_extractor import extract_and_apply_beliefs

        stats = await extract_and_apply_beliefs(
            primary_conn,
            ops_conn,
            user_text,
            assistant_text,
            session_id=session_id,
            turn=turn,
            turn_uid=turn_uid,
            tenant_id=tenant_id,
            said_by=said_by,
            extraction_method="retroactive_scan",
            now=now,
            outside=outside,
            use_llm=True,
            ignore_filler=ignore_filler,
        )
        return stats.get("applied", 0)
    except Exception as e:
        logger.warning("LLM extraction failed for %s turn %d: %s", session_id, turn, e)
        return 0


def _binding(space: str, author: str) -> Any:
    """What a turn's extraction runs as: its own space, for its own person,
    by the one rule the live extraction has (``task_queue``). ``dropped`` or
    ``wait`` when it does not run: the person left the space, is disabled, or
    is past their daily limit."""
    from kazma_core.memory.task_queue import TaskBinding, _persons_binding
    from kazma_core.spaces.scope import spaces_enforced

    if not spaces_enforced():
        return TaskBinding(space=space)
    return _persons_binding("micro_consolidation", space, author)


def _facts_of(conn: sqlite3.Connection, space: str, keys: list[str]) -> list[tuple[str, str, int, str]]:
    """``(turn id, question hash, turn number, method)`` of every fact of the
    chat *keys*, an ended, a forgotten and an archived one too."""
    chat, facts = json.dumps(keys), []
    for meta, number, method in conn.execute(
        "SELECT metadata_json, source_turn, extraction_method FROM beliefs "
        "WHERE tenant_id = ? AND source_session IN (SELECT value FROM json_each(?)) UNION ALL "
        "SELECT json_extract(o, '$.metadata_json'), json_extract(o, '$.source_turn'), json_extract(o, '$.extraction_method') "
        "FROM (SELECT tenant_id, CASE WHEN json_valid(original_belief_json) THEN original_belief_json END AS o "
        "FROM beliefs_archive) WHERE tenant_id = ? AND json_extract(o, '$.source_session') IN "
        "(SELECT value FROM json_each(?))", (space, chat, space, chat)).fetchall():
        try:
            named = json.loads(meta or "{}")
        except ValueError:
            named = {}
        facts.append((str(named.get("turn_uid") or ""), str(named.get("turn_sha") or ""), int(number or 0), method))
    return facts


def _passes(conn: sqlite3.Connection, space: str, session_id: str, keys: list[str], turn: _Turn,
            facts: list[tuple[str, str, int, str]]) -> str:
    """What the turn still needs: ``""`` nothing (forgotten, or scanned under
    either of its numbers), ``"quick"`` when it has outside facts alone (the
    person's own may be missing), else ``"all"``."""
    from kazma_core.memory.forget import question_shas, refuses_write

    hashes = () if turn.uid else tuple(sha for form in turn.forms for sha in question_shas(form))
    if refuses_write(conn, tenant_id=space, session_id=session_id, turn_number=turn.number,
                     user_text=turn.user, keys=keys, turn_uid=turn.uid, question_hashes=hashes):
        return ""
    # Before ids: a fact with no question hash has the number among answered questions.
    held = {method for uid, sha, number, method in facts if uid == turn.uid and (
        uid or (sha in hashes and number in (turn.number, turn.pair) if sha
                else method == "retroactive_scan" and number == turn.pair))}
    return "" if "retroactive_scan" in held else "quick" if "outside_text" in held else "all"


async def scan_session(
    primary_conn: sqlite3.Connection,
    ops_conn: sqlite3.Connection,
    session: dict[str, Any],
    *,
    use_llm: bool = False,
    ignore_filler: bool = False,
) -> dict[str, int]:
    """Scan one session in its space, using connections opened with check_same_thread=False."""
    from kazma_core.memory.forget import chat_keys
    from kazma_core.memory.task_queue import _task_space
    from kazma_core.spaces.scope import space_of_record
    from kazma_core.spaces.threads import copied_threads

    space = space_of_record(session.get("tenant_id"))
    session_id = session["session_id"]
    turns = turns_said_here(session, await asyncio.to_thread(copied_threads))
    total_beliefs = 0
    keys: list[str] | None = None
    facts: list[tuple[str, str, int, str]] = []
    for turn in turns:
        binding = await asyncio.to_thread(_binding, space, turn.author)
        if binding.dropped or binding.wait:
            logger.info("  a turn of %s is left out: %s", session_id[:12], binding.dropped or binding.wait)
            continue
        with _task_space(binding):
            if keys is None:
                keys = await asyncio.to_thread(chat_keys, session_id)
                facts = await asyncio.to_thread(_facts_of, primary_conn, space, keys)
            passes = await asyncio.to_thread(_passes, primary_conn, space, session_id, keys, turn, facts)
            if not passes:
                continue
            # Zero is an unknown statement day (said_on_iso). None means now.
            source = dict(session_id=session_id, turn=turn.number, tenant_id=space, said_by=turn.author or None,
                          turn_uid=turn.uid, now=turn.when if turn.when is not None else 0.0, outside=turn.outside)
            if use_llm and passes == "all":
                total_beliefs += await run_llm_extraction(
                    primary_conn, ops_conn, turn.user, turn.answer, ignore_filler=ignore_filler, **source,
                )
            else:
                total_beliefs += await asyncio.to_thread(
                    run_heuristic_extraction, primary_conn, ops_conn, turn.user, turn.answer, **source,
                )

    return {"turns": len(turns), "beliefs": total_beliefs}


def _prepare() -> tuple[argparse.Namespace, list[dict[str, Any]], str, str]:
    parser = argparse.ArgumentParser(description="Retroactive V2 belief scanner")
    parser.add_argument("--dry-run", action="store_true", help="Report sessions without extracting")
    parser.add_argument("--use-llm", action="store_true", help="Run LLM deep-pass (slower)")
    parser.add_argument("--max-sessions", type=int, default=None, help="Limit to N sessions")
    parser.add_argument("--since", type=str, default=None, help="Only scan sessions updated after this date (ISO format)")
    parser.add_argument("--tenant-id", type=str, default=None, help="Scan this space only (default: every space)")
    parser.add_argument("--ignore-filler", action="store_true", help="Do not skip short/filler turns during extraction")
    parser.add_argument(
        "--source",
        choices=["all", "chat_sessions", "snapshots"],
        default="all",
        help="Source database to scan (default: all)",
    )
    args = parser.parse_args()

    # Whether Spaces is on decides whose a fact is, so it is read first; a
    # settings store that cannot say stops the scan (unknown is never "off").
    from kazma_core.spaces import identity

    identity.enforcement_enabled()
    identity.prime_enforcement()

    primary_db, ops_db = resolve_memory_dbs()
    logger.info("Memory DB: %s", primary_db)

    if args.use_llm:
        try:
            from kazma_core.model_registry import get_model_registry

            client = get_model_registry().get_client()
            if client:
                model_name = getattr(client, "model", None) or getattr(client, "model_id", "unknown")
                provider_name = getattr(client, "provider_name", None) or type(client).__name__
                logger.info("LLM extraction mode active: model=%s provider=%s", model_name, provider_name)
            else:
                logger.warning(
                    "⚠️ --use-llm requested, but get_model_registry().get_client() returned None! "
                    "Ensure LLM provider credentials (e.g. OPENAI_API_KEY, ANTHROPIC_API_KEY, or settings) are set."
                )
        except Exception as exc:
            logger.warning("⚠️ Error checking ModelRegistry LLM client: %s", exc)

    sessions: list[dict[str, Any]] = []
    stored: set[str] = set()
    cs_sessions = load_sessions(max_sessions=args.max_sessions, since=args.since, tenant_id=args.tenant_id, seen=stored)

    if args.source in ("all", "chat_sessions"):
        logger.info("Loaded %d sessions from the chat store", len(cs_sessions))
        sessions.extend(cs_sessions)

    if args.source in ("all", "snapshots"):
        snapshots_db = resolve_snapshots_db()
        logger.info("Checking Snapshots DB: %s", snapshots_db)
        if Path(snapshots_db).exists():
            sn_sessions = load_snapshots_sessions(
                snapshots_db, max_sessions=args.max_sessions, since=args.since, tenant_id=args.tenant_id, stored=stored)
            logger.info("  Loaded %d threads the chat store does not hold from snapshots.db", len(sn_sessions))
            sessions.extend(sn_sessions)

    logger.info("Total sessions/threads found to scan: %d", len(sessions))
    return args, sessions, primary_db, ops_db


async def main_async() -> None:
    args, sessions, primary_db, ops_db = await asyncio.to_thread(_prepare)

    if not sessions:
        logger.info("Nothing to do.")
        return

    if args.dry_run:
        for s in sessions[:10]:
            pairs = extract_turn_pairs(s["messages"])
            title = s["title"] or s["session_id"][:30]
            logger.info("  Session: %s — %d turns, updated %s", title, len(pairs), s["updated_at"])
        if len(sessions) > 10:
            logger.info("  ... and %d more sessions", len(sessions) - 10)
        logger.info("Dry run complete. Remove --dry-run to actually extract beliefs.")
        return

    # Open memory DBs
    primary_conn = await asyncio.to_thread(sqlite3.connect, primary_db, check_same_thread=False, isolation_level=None)
    primary_conn.row_factory = sqlite3.Row
    ops_conn = None
    try:
        from kazma_core.memory.schema_v2 import ensure_ops_schema, ensure_primary_schema

        ops_conn = await asyncio.to_thread(sqlite3.connect, ops_db, check_same_thread=False, isolation_level=None)
        await asyncio.to_thread(ensure_primary_schema, primary_conn)
        await asyncio.to_thread(ensure_ops_schema, ops_conn)

        total_sessions = 0
        total_turns = 0
        total_beliefs = 0
        skipped = 0

        # Oldest first: of two statements with no time, the later chat's stands.
        for s in sorted(sessions, key=lambda s: str(s["updated_at"] or "")):
            stats = await scan_session(
                primary_conn, ops_conn, s,
                use_llm=args.use_llm,
                ignore_filler=args.ignore_filler,
            )
            if stats["turns"] == 0:
                skipped += 1
            else:
                total_sessions += 1
                total_turns += stats["turns"]
                total_beliefs += stats["beliefs"]
                title = s["title"] or s["session_id"][:30]
                if stats["beliefs"] > 0:
                    logger.info(
                        "  %s: %d turns, %d beliefs extracted",
                        title, stats["turns"], stats["beliefs"],
                    )

        logger.info(
            "Scan complete: %d sessions scanned, %d turns processed, %d beliefs extracted, %d skipped (no text)",
            total_sessions, total_turns, total_beliefs, skipped,
        )

        # Show what was extracted
        if total_beliefs > 0:
            rows = await asyncio.to_thread(lambda: primary_conn.execute(
                """SELECT subject, predicate, object, predicate_type
                   FROM beliefs
                   WHERE extraction_method='retroactive_scan'
                     AND valid_until IS NULL AND invalidated_at IS NULL
                   ORDER BY valid_from DESC
                   LIMIT 20"""
            ).fetchall())
            if rows:
                logger.info("Recent extracted beliefs:")
                for r in rows:
                    d = dict(r)
                    logger.info("  %s / %s / %s (%s)", d["subject"], d["predicate"], d["object"], d["predicate_type"])

    finally:
        await asyncio.to_thread(primary_conn.close)
        if ops_conn is not None:
            await asyncio.to_thread(ops_conn.close)


def main() -> None:
    asyncio.run(main_async())


if __name__ == "__main__":
    # An entry point loads the install's .env itself (since 2026-09-22
    # importing kazma_core does not): without it this ran against the
    # stale SQLite settings and no vault key.
    from kazma_core.env_files import load_env_files

    load_env_files()
    main()
