"""What the first memory system kept of a turn, and its forgetting (K050).

Until 2026-08 one turn was stored up to three times: the user's statement as
written, ``"User: ... Assistant: ..."`` and ``"Confirmed: <answer>"``, each
cut and marked "…". They live in ``memory.db`` and, as nodes and edges, in
``knowledge_graph.db``; ``backfill_v2`` carried them into ``episodes`` as
one-memory ``legacy-*`` chats. Turn reconcile wrote the turn itself later, so
forgetting the turn left three memories recall could still read, and running
the backfill again put forgotten names back.

- :func:`forget_copies`: a forgotten turn's copies among the memories, each
  forgotten and journaled as its own (``forget._forget_turn_steps``).
- :func:`forget_earlier_copies`: the copies of a turn forgotten before this
  existed (the forget convergence). The turn's words are gone, so a copy goes
  only when the ledger holds its question AND its tombstone's time is the
  copy's; any other stays -- never a guess.
- :func:`scrub_files`: the rows of the two V1 files. The backfill runs it
  first, so it reads nothing that was forgotten.

A copy another remembered turn repeats stays until that turn is forgotten:
its words are the other turn's.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sqlite3
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any

from kazma_core.memory.legacy_tables import LEGACY_SESSION_PREFIX, LEGACY_TURN, plain_text
from kazma_core.spaces.scope import space_of_record

__all__ = ["Turn", "forget_copies", "forget_earlier_copies", "scrub_files", "turns_of"]

logger = logging.getLogger(__name__)

_CONFIRMED = "Confirmed:"
_CUT = "…"
#: V1 cut a turn's words at 300 characters or more, a graph node's at 200: a
#: "…" that ends less is the user's own.
_CUT_AT = 200
#: A V1 copy was written as its turn ended, and reconcile dates the turn by
#: the chat's own time: within this, the same question is the same turn.
SAME_TURN_S = 3600.0
#: The shortest answer that names its turn by itself ("Confirmed: Done." is
#: every turn's); a shorter one also needs the turn's time.
_ANSWER_MIN = 40
#: The sessions of the migrated copies, as a range the index on
#: ``session_id`` serves ("." is the character after "-").
_LEGACY_RANGE = (LEGACY_SESSION_PREFIX, LEGACY_SESSION_PREFIX[:-1] + ".")


@dataclass(frozen=True)
class Turn:
    """A turn's words as far as they are known (``""``: not known)."""

    question: str
    answer: str
    when: float | None


def _read(text: str) -> tuple[str, str, str]:
    """``(form, question, answer)`` of a V1 memory's text."""
    text = (text or "").strip()
    pair = LEGACY_TURN.match(text)
    if pair:
        return "turn", pair.group(1), pair.group(2)
    if text.startswith(_CONFIRMED):
        return "confirmed", "", text[len(_CONFIRMED):].strip()
    return "said", text, ""


def _cut(text: str) -> bool:
    text = text.strip()
    return len(text) >= _CUT_AT and text.endswith(_CUT)


def _same(one: str, other: str) -> bool:
    """The same text, either of them possibly cut by V1."""
    a, b = plain_text(one), plain_text(other)
    if not a or not b:
        return False
    return a == b or (_cut(one) and b.startswith(a)) or (_cut(other) and a.startswith(b))


def _same_question(copy: str, question: str) -> bool:
    """*question* as stored, or the user's own words of it: a message with an
    attachment is stored with its stub, which V1 may not have written."""
    from kazma_core.memory.limits import question_key

    return _same(copy, question) or _same(copy, question_key(question))


def _near(one: float | None, other: float | None) -> bool:
    return one is not None and other is not None and abs(one - other) <= SAME_TURN_S


def _is_copy(text: str, when: float | None, turn: Turn) -> bool:
    """Whether the V1 memory *text*, written at *when*, repeats *turn*."""
    form, question, answer = _read(text)
    if form == "said":
        return _same_question(question, turn.question)
    if form == "confirmed":
        return _same(answer, turn.answer) and (len(plain_text(answer)) >= _ANSWER_MIN or _near(when, turn.when))
    return _same_question(question, turn.question) and (
        _same(answer, turn.answer) or ((not turn.answer or not answer) and _near(when, turn.when)))


def turns_of(conn: sqlite3.Connection, ids: list[str]) -> list[Turn]:
    """The turns the memories *ids* hold, read before their tombstones empty
    them; a V1 copy's by the words it holds of its turn."""
    if not ids:
        return []
    marks = ",".join("?" for _ in ids)
    out: list[Turn] = []
    for session, question, answer, when in conn.execute(
            f"SELECT session_id, user_text, assistant_text, created_at FROM episodes WHERE id IN ({marks})", ids):
        question, answer = str(question or ""), str(answer or "")
        if str(session or "").startswith(LEGACY_SESSION_PREFIX):
            _form, question, answer = _read(question)
        if question.strip() or answer.strip():
            out.append(Turn(question, answer, float(when) if when is not None else None))
    return out


def _migrated(conn: sqlite3.Connection, tenant: str | None = None) -> list[tuple[str, str, str, float | None]]:
    """``(id, tenant, text, when)`` of every migrated V1 memory still held."""
    return [(str(r[0]), space_of_record(r[1]), str(r[2] or ""), r[3]) for r in conn.execute(
        "SELECT id, tenant_id, user_text, created_at FROM episodes WHERE session_id >= ? AND session_id < ? "
        "AND tier != 'forgotten' AND (? IS NULL OR tenant_id = ?) ORDER BY id",
        (*_LEGACY_RANGE, tenant, tenant))]


def _repeated(conn: sqlite3.Connection, tenant: str, text: str, when: float | None) -> bool:
    """Whether a remembered turn (not a V1 copy) holds the V1 memory *text*."""
    _form, question, answer = _read(text)
    column, words = ("user_text", question) if question else ("assistant_text", answer)
    start = words.strip().rstrip(_CUT)[:40]
    if not start:
        return False
    return any(_is_copy(text, when, Turn(str(q or ""), str(a or ""), w)) for q, a, w in conn.execute(
        f"SELECT user_text, assistant_text, created_at FROM episodes WHERE tenant_id = ? AND tier != 'forgotten' "  # nosec B608 - one of two column names
        f"AND NOT (session_id >= ? AND session_id < ?) AND instr(lower({column}), lower(?)) > 0",
        (tenant, *_LEGACY_RANGE, start)))


def forget_copies(conn: sqlite3.Connection, *, tenant: str, turns: list[Turn], journal: bool = True) -> int:
    """Forget the migrated V1 copies of *turns* (just forgotten) in *tenant*,
    each as its own memory: tombstone, summaries, mirrors, remote vector, and
    a journal entry of its own, so a restored copy of memory that holds the
    V1 copy and not the turn loses it too. Returns how many."""
    from kazma_core.memory.forget import forget_episode

    if not turns:
        return 0
    n = 0
    for eid, _tenant, text, when in _migrated(conn, tenant):
        if any(_is_copy(text, when, turn) for turn in turns) and not _repeated(conn, tenant, text, when):
            out = forget_episode(eid, tenant_id=tenant, conn=conn, by="copy_of_forgotten", purge_index=False,
                                 journal=journal)
            n += 0 if out.get("already") else 1 + int(out.get("old_copies") or 0)
    return n


def _ledgered(conn: sqlite3.Connection) -> dict[tuple[str, str], list[float]]:
    """``(tenant, question hash) -> [when its turn was said]`` of every
    forgotten turn whose tombstone this database holds."""
    out: dict[tuple[str, str], list[float]] = {}
    for tenant, sha, when in conn.execute(
            "SELECT DISTINCT f.tenant_id, f.question_sha, e.created_at FROM memory_forgotten f "
            "JOIN episodes e ON e.id = f.episode_id AND e.tier = 'forgotten' "
            "WHERE f.turn_number > 0 AND f.question_sha != '' AND e.created_at IS NOT NULL"):
        out.setdefault((space_of_record(tenant), str(sha)), []).append(float(when))
    return out


def _in_ledger(ledger: dict[tuple[str, str], list[float]], tenant: str, text: str, when: float | None) -> bool:
    """Whether the V1 memory *text* is a forgotten turn's by its question AND
    its time. A question V1 cut has no hash to compare: not known."""
    from kazma_core.memory.forget import question_shas

    form, question, _answer = _read(text)
    if form == "confirmed" or not question.strip() or _cut(question):
        return False
    return any(_near(when, said) for sha in question_shas(question) for said in ledger.get((tenant, sha), ()))


def forget_earlier_copies(conn: sqlite3.Connection) -> int:
    """The copies of turns forgotten before :func:`forget_copies` existed, or
    migrated after the forget. One indexed read when no V1 copy is held."""
    from kazma_core.memory.forget import forget_episode, purge_search_index

    held = _migrated(conn)
    ledger = _ledgered(conn) if held else {}
    if not ledger:
        return 0
    n = 0
    for eid, tenant, text, when in held:
        if _in_ledger(ledger, tenant, text, when) and not _repeated(conn, tenant, text, when):
            # Its siblings go with it (:func:`forget_copies`, by its words).
            out = forget_episode(eid, tenant_id=tenant, conn=conn, by="copy_of_forgotten", purge_index=False)
            n += 0 if out.get("already") else 1 + int(out.get("old_copies") or 0)
    if n:
        purge_search_index(conn)
        conn.commit()
        logger.warning("[forget] %d copies the first memory system kept of forgotten turns: forgotten", n)
    return n


# ── The V1 files ─────────────────────────────────────────────────────────


class _Forgotten:
    """What memory and the forget journal hold as forgotten, by the ids the
    backfill gives a V1 row (``backfill_v2.v1_ids``)."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        from kazma_core.memory import forget_journal

        self.conn = conn
        self.ledger = _ledgered(conn)
        self.episodes: set[str] = set()
        self.facts: set[str] = set()
        self.entities: set[str] = set()  # hashed (forget._entity_sha)
        for entry in forget_journal.forgotten_entries():
            if entry.kind == "turn":
                self.episodes.add(entry.episode_id)
                continue
            detail = json.loads(entry.detail or "{}")
            self.episodes.update(map(str, detail.get("episodes") or ()))
            self.facts.update(map(str, (*(detail.get("facts") or ()), *(detail.get("archived") or ()))))
            self.entities.update(map(str, detail.get("entities") or ()))
        self.facts.update(str(r[0]) for r in conn.execute("SELECT id FROM beliefs WHERE object = ''"))

    def memory(self, eid: str) -> bool | None:
        """Whether the V1 memory migrated as *eid* is forgotten: True, False
        (it is held), or None when memory never held it."""
        from kazma_core.memory.forget import FORGOTTEN_TIER, _NOT_A_FORGET

        row = self.conn.execute("SELECT tier, metadata_json FROM episodes WHERE id = ?", (eid,)).fetchone()
        if row is None:
            return True if eid in self.episodes else None
        if row[0] != FORGOTTEN_TIER:
            return False
        try:
            stamp = json.loads(row[1] or "{}").get("forgotten") or {}
        except (TypeError, ValueError, AttributeError):
            return True
        if stamp.get("duplicate_of"):  # retired for the turn it repeats: as that turn is
            return self.memory(str(stamp["duplicate_of"]))
        return str(stamp.get("by") or "") not in _NOT_A_FORGET


@contextlib.contextmanager
def _file(path: str) -> Iterator[sqlite3.Connection | None]:
    """One V1 file, opened to delete rows from; None when there is none."""
    from kazma_core.config_store import apply_sqlite_pragmas

    if not os.path.exists(path):
        yield None
        return
    conn = sqlite3.connect(path, timeout=30, check_same_thread=False)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()  # not a database: said here
        apply_sqlite_pragmas(conn)
        conn.execute("PRAGMA secure_delete = ON")  # a deleted row's page is zeroed
        yield conn
    finally:
        conn.close()


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _value(row: sqlite3.Row, name: str) -> Any:
    return row[name] if name in row.keys() else None


def _delete(conn: sqlite3.Connection, table: str, ids: Iterable[Any], *, index: str, key: str) -> None:
    """Delete the rows *ids* of *table* and their words in its full-text
    *index* (rows named by *key*), out of every segment and the log."""
    from kazma_core.db.fts5_purge import purge_deleted_rows

    ids = [(i,) for i in ids]
    if not ids:
        return
    with conn:
        conn.executemany(f"DELETE FROM {table} WHERE id = ?", ids)  # nosec B608 - constants only
        if index and index in _tables(conn):
            conn.executemany(f"DELETE FROM {index} WHERE {key} = ?", ids)  # nosec B608 - constants only
            purge_deleted_rows(conn, index)
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def scrub_files(conn: sqlite3.Connection, *, tenant: str | None = None, turns: list[Turn] | None = None,
                needle: Any = None) -> int:
    """Delete from the V1 files the rows of what is forgotten, and say how
    many. By id -- what memory or the forget journal holds forgotten under
    the id the backfill gives the row -- and, for a row memory never held, by
    its words: the *turns* just forgotten or the *needle* of a forget by text
    (``mention_match.Needle``), in *tenant*. A row whose migrated memory is
    remembered stays. Raises ``sqlite3.Error`` when a file cannot be read or
    written."""
    from kazma_core.paths import fts5_memory_path, knowledge_graph_db

    paths = (str(fts5_memory_path()), str(knowledge_graph_db()))
    if not any(os.path.exists(p) for p in paths):
        return 0
    gone = _Forgotten(conn)
    with _file(paths[0]) as v1:
        dropped = _scrub_memories(v1, gone, tenant, turns or [], needle) if v1 is not None else []
    with _file(paths[1]) as v1:
        graph = _scrub_graph(v1, gone, tenant, turns or [], needle) if v1 is not None else 0
    if dropped or graph:
        logger.info("[forget] deleted %d row(s) of the first memory system's files", len(dropped) + graph)
    return len(dropped) + graph


def _names(needle: Any, *texts: Any) -> bool:
    """Whether one of *texts* holds a chosen form of the forget by text. Read
    as items, not prose: a capital that starts one is the word itself (a
    node's label is the name alone)."""
    return needle is not None and any(needle.in_text(str(text or ""), prose=False) for text in texts)


def _said(text: str, when: float | None, turns: list[Turn], needle: Any) -> bool:
    return any(_is_copy(text, when, turn) for turn in turns) or _names(needle, text)


def _scrub_memories(v1: sqlite3.Connection, gone: _Forgotten, tenant: str | None, turns: list[Turn],
                    needle: Any) -> list[str]:
    from kazma_core.memory.backfill_v2 import memory_row_id

    if "memories" not in _tables(v1):
        return []
    drop: list[str] = []
    unheld: list[tuple[str, str, str, float | None]] = []
    earlier: list[tuple[str, Turn]] = []
    for row in v1.execute("SELECT * FROM memories"):
        src, text = str(row["id"]), str(_value(row, "content") or "")
        owner, when = space_of_record(_value(row, "tenant_id")), _value(row, "timestamp")
        when = float(when) if when else None
        forgotten = gone.memory(memory_row_id(src))
        if forgotten is None and owner == tenant and (
                _said(text, when, turns, needle)
                or _names(needle, _value(row, "content_arabic"), _value(row, "metadata"))):
            forgotten = True
        if forgotten is None and _in_ledger(gone.ledger, owner, text, when):
            forgotten = not _repeated(gone.conn, owner, text, when)
            if forgotten:
                _form, question, answer = _read(text)
                earlier.append((owner, Turn(question, answer, when)))
        if forgotten:
            drop.append(src)
        elif forgotten is None:
            unheld.append((src, owner, text, when))
    # The other copies of a turn the ledger alone names ("Confirmed: ...").
    drop += [src for src, owner, text, when in unheld
             if any(o == owner and _is_copy(text, when, turn) for o, turn in earlier)]
    _delete(v1, "memories", drop, index="memories_fts", key="memory_id")
    return drop


def _scrub_graph(v1: sqlite3.Connection, gone: _Forgotten, tenant: str | None, turns: list[Turn],
                 needle: Any) -> int:
    from kazma_core.memory.backfill_v2 import chunk_fact_id, edge_fact_id, entity_row_id, memory_row_id
    from kazma_core.memory.forget import _entity_sha

    tables = _tables(v1)
    nodes: set[str] = set()
    for row in v1.execute("SELECT * FROM kg_nodes") if "kg_nodes" in tables else ():
        src, owner = str(row["id"]), space_of_record(_value(row, "tenant_id"))
        text = str(_value(row, "content") or _value(row, "label") or "")
        forgotten = (_entity_sha(owner, entity_row_id(src)) in gone.entities or chunk_fact_id(src) in gone.facts
                     or gone.memory(memory_row_id(src)) is True)  # V1 gave a memory's node the memory's id
        if not forgotten and owner == tenant:
            when = _value(row, "updated_at")
            forgotten = _said(text, float(when) if when else None, turns, needle) or _names(
                needle, _value(row, "label"), _value(row, "properties"))
        if forgotten:
            nodes.add(src)
    edges: list[Any] = []
    for row in v1.execute("SELECT * FROM kg_edges") if "kg_edges" in tables else ():
        if (str(row["source_id"]) in nodes or str(row["target_id"]) in nodes
                or edge_fact_id(str(row["id"])) in gone.facts
                or (space_of_record(_value(row, "tenant_id")) == tenant and _names(needle, _value(row, "properties")))):
            edges.append(row["id"])
    _delete(v1, "kg_edges", edges, index="", key="")
    _delete(v1, "kg_nodes", nodes, index="kg_nodes_fts", key="node_id")
    return len(nodes) + len(edges)
