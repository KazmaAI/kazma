"""Reuse exact names and offer similar names for human review."""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import time
from typing import Any

from kazma_core.memory.local_model import LOCAL_MARK, SHARED, _FACT_MODEL, embedding_filter, needs_local, strongest
from kazma_core.spaces.scope import space_named_or_bound, space_of_record

logger = logging.getLogger(__name__)

__all__ = [
    "resolve_entity",
    "alias_hash",
    "entity_vocabulary",
    "slug",
    "list_pending_merges",
    "decide_entity_merge",
    "preserve_merge_ledger",
]

_HIGH_STAKES_TYPES = frozenset({"person", "project"})


#: Unicode general categories an id keeps: letters, marks (an Arabic hamza
#: seat, a Devanagari vowel sign) and digits, of every script.
_ID_CATEGORIES = ("L", "M", "N")
_ID_MAX = 80


def slug(text: str) -> str:
    """The id of an entity label, in any script -- the one id rule (Memory
    audit M02, 2026-10-13).

    NFKC, casefolded; the letters, marks and digits of every script kept,
    every other run one ``_``, at most 80 characters. ASCII labels get the
    id they always had. The rule kept ``a-z0-9`` only, with ``"entity"`` for
    whatever was left empty: every all-Arabic, Persian or Chinese name became
    ``entity``, so "شركة الخليج located_in الكويت" was superseded by "مطعم
    البحر located_in دبي", and "أحمد Smith" became ``smith``. Spellings that
    differ only by vowel marks or letter forms are matched through
    ``documents.arabic.fold_for_search`` (the alias hash), never folded into
    the id. A label with no letter or digit (an emoji) gets an id from its own
    text. An empty label has no id: :class:`ValueError`.
    """
    import re
    import unicodedata

    norm = unicodedata.normalize("NFKC", text or "").casefold().strip()
    if not norm:
        raise ValueError("an entity label is required")
    kept = "".join(
        ch if ch == "_" or unicodedata.category(ch)[0] in _ID_CATEGORIES else "_" for ch in norm
    )
    s = re.sub(r"_+", "_", kept).strip("_")[:_ID_MAX].strip("_")
    if not s:
        return "x_" + hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]
    return s


def canonical_entity_id(conn, eid: str, *, tenant_id: str | None = None, _max_chain: int = 8) -> str:
    """Follow ``metadata_json.merged_into`` to the terminal canonical id, among
    *tenant_id*'s entities (keyed by ``(tenant_id, id)``, Memory audit M21).

    Merges soft-retire the source entity by writing ``merged_into`` into its
    metadata. Nothing used to READ this, so extraction kept minting beliefs
    under the retired id (the root cause of a person merged into the hub,
    ``user``, getting new facts under the old id).
    This helper resolves any id to its canonical target — chain-following so
    a→b→c collapses to c — and is the single chokepoint for the redirect.

    Returns the id unchanged if it has no ``merged_into`` (the common case),
    if the row is missing, or if the chain is longer than _max_chain (cycle
    guard). Best-effort: never raises.
    """
    tenant_id = space_named_or_bound(tenant_id)
    if not eid:
        return eid
    cur = eid
    seen: set[str] = set()
    for _ in range(_max_chain):
        if cur in seen:
            break  # defensive — cycle in the merge graph
        seen.add(cur)
        try:
            row = conn.execute(
                "SELECT metadata_json FROM entities WHERE id=? AND tenant_id=?", (cur, tenant_id)
            ).fetchone()
        except Exception:
            break
        if not row:
            break
        try:
            meta = json.loads(row["metadata_json"] or "{}")
        except Exception:
            break
        nxt = (meta or {}).get("merged_into")
        if not nxt or nxt == cur:
            break
        cur = nxt
    return cur


def entity_vocabulary(conn, *, tenant_id: str, limit: int = 60) -> list[str]:
    """The tenant's most used entity ids, for the extractor to reuse as
    subjects instead of minting a second slug for the same thing."""
    try:
        rows = conn.execute(
            "SELECT id FROM entities WHERE tenant_id = ? AND belief_count > 0 "
            "AND COALESCE(json_extract(CASE WHEN json_valid(metadata_json) "
            "THEN metadata_json END, '$.merged_into'), '') = '' "
            "ORDER BY belief_count DESC, id LIMIT ?",
            (space_named_or_bound(tenant_id), int(limit)),
        ).fetchall()
    except sqlite3.Error:
        logger.warning("[entity_resolve] entity vocabulary unavailable", exc_info=True)
        return []
    return [str(r[0]) for r in rows if r[0] and str(r[0]) != "user"]


def alias_hash(text: str) -> str:
    """Stable hash of a normalized alias for exact-match tier 1.

    Normalized with the search fold (``documents.arabic.fold_for_search``):
    "أحمد" and "أحمدُ", or "إسلام" and "اسلام", are one name. For ASCII it is
    the lower-cased, space-collapsed text it always was, so stored hashes
    still match."""
    from kazma_core.documents.arabic import fold_for_search

    norm = fold_for_search(text or "")
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def resolve_entity(
    conn: sqlite3.Connection,
    name: str,
    *,
    entity_type: str = "concept",
    tenant_id: str | None = None,
    cfg: dict[str, Any] | None = None,
    candidate_vectors: dict[str, bytes] | None = None,
    query_vector: bytes | None = None,
) -> dict[str, Any]:
    """Resolve a name to a canonical entity id.

    Returns::

        {"canonical_id": str, "action": "create"|"exact_match"|"quarantined"}

    Never raises — logs and creates a fresh entity on any failure.
    """
    tenant_id = space_named_or_bound(tenant_id)
    if not (name or "").strip():
        return {"canonical_id": "", "action": "noop"}
    norm_name = " ".join(name.strip().split())
    canonical = slug(norm_name)
    ahash = alias_hash(norm_name)
    is_high_stakes = 1 if entity_type in _HIGH_STAKES_TYPES else 0

    # ── Tier 1: exact alias-hash or canonical-slug match ──
    try:
        existing = conn.execute(
            f"""SELECT id, {LOCAL_MARK} FROM entities
               WHERE tenant_id = ? AND (
                   id = ? OR aliases_json LIKE ?
               ) LIMIT 1""",
            (tenant_id, canonical, f'%{ahash}%'),
        ).fetchone()
        if existing:
            eid = existing["id"] if isinstance(existing, sqlite3.Row) else existing[0]
            if existing[1] == SHARED and needs_local(mark := _FACT_MODEL.get()):
                began = not conn.in_transaction
                conn.execute("UPDATE entities SET metadata_json=json_set(metadata_json,'$.local_model',?) "
                             f"WHERE id=? AND tenant_id=? AND ({LOCAL_MARK})=?", (mark, eid, tenant_id, SHARED))
                if began:
                    conn.commit()
            _store_name_vector(conn, eid, tenant_id, query_vector)
            return {"canonical_id": eid, "action": "exact_match"}
    except Exception:
        logger.debug("[entity_resolve] tier-1 lookup failed", exc_info=True)

    # ── Tier 2: vector similarity ──
    # The nearest stored name vector (Memory audit M18): every extraction
    # embedded every entity name of the tenant to compare against.
    v2 = (cfg or {}).get("v2") or {}
    threshold = float(v2.get("entity_vector_merge_threshold", 0.12))
    # Set on bge-m3's scale; read on the running model's (2026-12: the Light
    # model's names sit 1.6 times closer, so its 0.12 is bge-m3's 0.19).
    from kazma_core.memory.embedder import scaled_unit_l2

    threshold = scaled_unit_l2(threshold)
    if query_vector:
        try:
            best_id, best_dist = _nearest_entity(conn, tenant_id, query_vector, candidate_vectors)
            if best_id is not None and best_dist < threshold:
                best_id = canonical_entity_id(conn, best_id, tenant_id=tenant_id)
                _create_entity(conn, canonical, norm_name, ahash, entity_type, tenant_id,
                               is_high_stakes, vector=query_vector)
                _quarantine_merge(conn, canonical, best_id, tenant_id, best_dist, tier="tier2_vector")
                return {"canonical_id": canonical, "action": "quarantined"}
        except ImportError:
            pass  # numpy absent — skip tier 2
        except Exception:
            logger.warning("[entity_resolve] tier-2 vector match failed", exc_info=True)

    # ── No match: create a new canonical entity ──
    _create_entity(conn, canonical, norm_name, ahash, entity_type, tenant_id, is_high_stakes,
                   vector=query_vector)
    return {"canonical_id": canonical, "action": "create"}


def _nearest_entity(
    conn: sqlite3.Connection, tenant_id: str, query_vector: bytes,
    candidate_vectors: dict[str, bytes] | None,
) -> tuple[str | None, float]:
    """``(id, distance)`` of the nearest entity name, the L2 distance of unit
    vectors (the threshold's unit). *candidate_vectors*, when a caller has
    them, are scanned; otherwise the stored name vectors are queried."""
    import math
    import struct

    if candidate_vectors:
        import numpy as np

        q = np.frombuffer(query_vector, dtype=np.float32)
        best: tuple[str | None, float] = (None, float("inf"))
        for eid, evec in candidate_vectors.items():
            dist = float(np.linalg.norm(q - np.frombuffer(evec, dtype=np.float32)))
            if dist < best[1]:
                best = (eid, dist)
        return best
    from kazma_core.memory.vector_engine import VectorEngine

    q = list(struct.unpack(f"{len(query_vector) // 4}f", query_vector))
    hits = VectorEngine(conn).nearest_entities(q, tenant_id=tenant_id, limit=1)
    if not hits:
        return None, float("inf")
    eid, sim = hits[0]
    return eid, math.sqrt(max(0.0, 2.0 - 2.0 * float(sim)))


def _store_name_vector(
    conn: sqlite3.Connection, eid: str, tenant_id: str, vector: bytes | None, *, expected_name: str | None = None,
) -> bool:
    """Store an entity's name vector once (no vector yet, the caller's
    tenant's row); commits only a transaction it began."""
    if not vector or not eid:
        return False
    from kazma_core.memory.embedder import get_embedding_model_name

    began = not conn.in_transaction
    changed = conn.execute(
        "UPDATE entities SET embedding = ?, embedding_model_version = ? "
        "WHERE id = ? AND tenant_id = ? AND embedding IS NULL AND (? IS NULL OR name = ?)",
        (vector, get_embedding_model_name() or "", eid, tenant_id, expected_name, expected_name),
    )
    if began and conn.in_transaction:
        conn.commit()
    return changed.rowcount == 1


def repair_entity_name_vectors(conn: sqlite3.Connection, *, limit: int = 200) -> int:
    """Store the name vector of up to *limit* entities that have none (made
    before vectors were stored, or while the embedder was down), newest
    first. Returns how many were stored; part of the vector repair pass."""
    from kazma_core.memory.embedder import encode_text_to_blob

    rows = conn.execute(
        f"SELECT id, tenant_id, name FROM entities WHERE embedding IS NULL AND COALESCE(name, '') != '' "
        f"{embedding_filter('entities')} ORDER BY rowid DESC LIMIT ?", (int(limit),)).fetchall()
    stored = 0
    for eid, tenant, name in rows:
        vec = encode_text_to_blob(str(name).replace("_", " "))
        if vec is None:
            break  # the embedder is down: the next pass tries again
        stored += _store_name_vector(conn, str(eid), space_of_record(tenant), vec, expected_name=name)
    return stored


def _create_entity(
    conn: sqlite3.Connection,
    canonical: str,
    name: str,
    ahash: str,
    entity_type: str,
    tenant_id: str,
    is_high_stakes: int,
    *,
    vector: bytes | None = None,
) -> None:
    aliases = [name]
    tenant = tenant_id
    cur = conn.execute(
        """INSERT OR IGNORE INTO entities
           (id, tenant_id, type, name, aliases_json, is_high_stakes, metadata_json)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (canonical, tenant, entity_type, name, json.dumps(aliases), is_high_stakes,
         json.dumps({"local_model": mark}) if (mark := _FACT_MODEL.get()) else "{}"),
    )
    if cur.rowcount == 1:
        # Fresh row — seed aliases with name + alias hash so tier-1 matches
        # find it.
        conn.execute(
            "UPDATE entities SET aliases_json=? WHERE id=? AND tenant_id=?",
            (json.dumps([name, ahash]), canonical, tenant),
        )
    else:
        # Entity already existed — APPEND the alias hash if absent instead of
        # replacing the whole list. The old `aliases_json NOT LIKE ?` UPDATE
        # clobbered any prior aliases with [name, ahash] whenever ahash was
        # absent (audit finding).
        row = conn.execute(
            "SELECT aliases_json FROM entities WHERE id=? AND tenant_id=?", (canonical, tenant)
        ).fetchone()
        if row is None:
            # A store still keyed by id alone (memory/entity_key.py), where
            # another tenant holds this id: nothing of this tenant's is written
            # into its row (Memory audit M21 -- the alias hash used to be
            # appended to it). The tenant's facts keep the id; the migration
            # lets the next fact that names it create the tenant's own row.
            conn.commit()
            return
        try:
            existing = json.loads(row["aliases_json"] or "[]")
        except Exception:
            existing = []
        if not isinstance(existing, list):
            existing = []
        if ahash not in existing:
            existing.append(ahash)
            conn.execute(
                "UPDATE entities SET aliases_json=? WHERE id=? AND tenant_id=?",
                (json.dumps(existing), canonical, tenant),
            )
    if vector:
        from kazma_core.memory.embedder import get_embedding_model_name

        conn.execute(
            "UPDATE entities SET embedding = ?, embedding_model_version = ? "
            "WHERE id = ? AND tenant_id = ? AND embedding IS NULL",
            (vector, get_embedding_model_name() or "", canonical, tenant),
        )
    conn.commit()


def _quarantine_merge(
    conn: sqlite3.Connection,
    source_id: str,
    target_id: str,
    tenant_id: str,
    distance: float,
    *,
    tier: str,
) -> None:
    """Keep the first proposal or refusal in either direction, atomically."""
    import uuid

    conn.execute(
        """INSERT INTO entity_merges
           (id, tenant_id, source_entity_id, target_entity_id, status,
            merge_tier, confidence, requested_at)
           SELECT ?, ?, ?, ?, 'pending', ?, ?, ?
           WHERE NOT EXISTS (
               SELECT 1 FROM entity_merges WHERE tenant_id = ? AND status IN ('pending','rejected')
               AND (source_entity_id, target_entity_id) IN (VALUES (?, ?), (?, ?))
           )""",
        ("m_" + uuid.uuid4().hex[:20], tenant_id, source_id, target_id, tier,
         max(0.0, 1.0 - distance), time.time(), tenant_id, source_id, target_id, target_id, source_id),
    )
    conn.commit()


def join_entities(conn: sqlite3.Connection, src: sqlite3.Row, tgt: sqlite3.Row, tenant: str) -> dict[str, int]:
    """Move references in the caller's transaction. A name that another entry, not joined into these two, answers
    to (as :func:`resolve_entity` finds it: case and Arabic spelling aside) identifies neither namesake."""
    from kazma_core.memory.entity_counts import recompute_entity_counts
    from kazma_core.memory.self_hub import parse_aliases

    source, target, name = src["id"], tgt["id"], src["name"]
    others = dict(conn.execute(
        f"SELECT id,{LOCAL_MARK} FROM entities WHERE tenant_id=? AND (id IN (?,?,?) OR name=? OR aliases_json LIKE ?)",
        (tenant, source, target, name, name, f"%{alias_hash(name)}%")))
    mark = strongest(others.pop(target, None), others.pop(source, None))
    shared = name and name != source and any(
        canonical_entity_id(conn, eid, tenant_id=tenant) not in (source, target) for eid in others)
    skipped, aliases = 0, parse_aliases(src["aliases_json"]) + [name, source]
    if shared:
        skipped = conn.execute(
            "SELECT COUNT(*) FROM beliefs WHERE tenant_id=? AND (subject=? OR object=?) "
            "AND valid_until IS NULL AND invalidated_at IS NULL", (tenant, name, name)).fetchone()[0]
        aliases = [a for a in aliases if a not in (name, alias_hash(name))]
    kept = parse_aliases(tgt["aliases_json"])
    kept.extend(a for a in aliases if a and a not in kept)
    conn.execute("UPDATE entities SET aliases_json=?, metadata_json=CASE WHEN ?='' THEN metadata_json ELSE "
                 "json_set(COALESCE(NULLIF(metadata_json,''),'{}'),'$.local_model',?) END WHERE tenant_id=? AND id=?",
                 (json.dumps(kept, ensure_ascii=False), mark, mark, tenant, target))
    conn.execute("UPDATE entities SET metadata_json=json_set(COALESCE(NULLIF(metadata_json,''),'{}'),"
                 " '$.merged_into', ?) WHERE tenant_id=? AND id=?", (target, tenant, source))
    moved = conn.execute(
        """UPDATE beliefs SET subject=CASE WHEN subject IN (?1,?2) THEN ?3 ELSE subject END,
                              object=CASE WHEN object IN (?1,?2) THEN ?3 ELSE object END
           WHERE tenant_id=?4 AND (subject IN (?1,?2) OR object IN (?1,?2))""",
        (source, source if shared or name in (None, "", target) else name, target, tenant)).rowcount
    recompute_entity_counts(conn, [source, target], tenant_id=tenant, neighbours=True)
    return {"beliefs_rewired": moved, "ambiguous_facts": skipped}


def list_pending_merges(
    conn: sqlite3.Connection,
    *,
    tenant_id: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """List pending entity merges from the quarantine ledger.

    ``offset`` is clamped to >= 0 for pager support (Phase 1.1). Default 0
    preserves the pre-pagination behavior for existing callers.
    """
    off = max(0, int(offset or 0))
    lim = max(1, min(limit, 200))
    try:
        # ``tenant_id`` None: every tenant's (the install's own view).
        rows = conn.execute(
            """
            SELECT m.*, s.name AS source_name, t.name AS target_name FROM entity_merges m
            LEFT JOIN entities s ON s.id=m.source_entity_id AND s.tenant_id=m.tenant_id
            LEFT JOIN entities t ON t.id=m.target_entity_id AND t.tenant_id=m.tenant_id
            WHERE m.status = 'pending' AND (? IS NULL OR m.tenant_id = ?)
            ORDER BY requested_at DESC
            LIMIT ? OFFSET ?
            """,
            (tenant_id or None, tenant_id or None, lim, off),
        ).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        logger.debug("[entity_resolve] list_pending failed", exc_info=True)
        return []


def count_pending_merges(
    conn: sqlite3.Connection,
    *,
    tenant_id: str | None = None,
) -> int:
    """Total pending merge count (for the pager's 'of N')."""
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM entity_merges WHERE status = 'pending' AND (? IS NULL OR tenant_id = ?)",
            (tenant_id or None, tenant_id or None),
        ).fetchone()
        return int(row[0]) if row else 0
    except Exception:
        logger.debug("[entity_resolve] count_pending failed", exc_info=True)
        return 0


def decide_entity_merge(
    conn: sqlite3.Connection,
    merge_id: str,
    *,
    approve: bool,
    tenant_id: str | None = None,
) -> dict[str, Any]:
    """Approve or reject a pending entity merge. Returns status dict.

    The merge row names its tenant, and every entity it touches is that
    tenant's (entities are keyed by ``(tenant_id, id)``, Memory audit M21).
    *tenant_id*, when given, is the caller's: another tenant's row reads as
    not found. ``None``: the install's own view (the memory worker)."""
    from kazma_core.memory.entity_protection import merge_refusal

    own = not conn.in_transaction
    try:
        if own:
            conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM entity_merges WHERE id=? AND status='pending' AND (? IS NULL OR tenant_id = ?)",
            (merge_id, tenant_id or None, tenant_id or None),
        ).fetchone()
        if not row:
            return {"ok": False, "error": "not_found_or_resolved"}
        merge_tenant = space_of_record(row["tenant_id"])
        source, target = (canonical_entity_id(conn, row[k], tenant_id=merge_tenant)  # where each leads by now
                          for k in ("source_entity_id", "target_entity_id"))
        result = {"ok": True, "merge_id": merge_id, "status": "approved" if approve else "rejected"}
        if row["source_entity_id"] == row["target_entity_id"]:
            result.update(ok=False, error="self_merge_refused", status="rejected")
        elif approve and source != target:
            if refusal := merge_refusal(conn, source, target, tenant_id=merge_tenant):
                return {"ok": False, "error": refusal, "protected": refusal}
            entities = {e["id"]: e for e in conn.execute(
                "SELECT id,name,aliases_json FROM entities WHERE tenant_id=? AND id IN (?,?)",
                (merge_tenant, source, target))}
            if len(entities) != 2:
                return {"ok": False, "error": "not_found_or_resolved"}
            result["receipt"] = join_entities(conn, entities[source], entities[target], merge_tenant)
        conn.execute(
            "UPDATE entity_merges SET status=?, resolved_at=? WHERE id=? AND tenant_id=?",
            (result["status"], time.time(), merge_id, merge_tenant),
        )
        if own:
            conn.commit()
        return result
    except sqlite3.Error:
        logger.warning("[entity_resolve] decide failed", exc_info=True)
        return {"ok": False, "error": "merge_failed"}
    finally:
        if own and conn.in_transaction:
            conn.rollback()


def preserve_merge_ledger(
    conn: sqlite3.Connection,
    entity_id: str,
    *,
    tenant_id: str,
    reason: str = "entity_delete",
) -> int:
    """Archive and verify every live join in the caller's deletion transaction."""
    key = (tenant_id, entity_id, entity_id)
    conn.execute(
        """INSERT OR IGNORE INTO entity_merges_archive
           (id, tenant_id, source_entity_id, target_entity_id, status, merge_tier, confidence,
            requested_at, resolved_at, metadata_json, archived_at, archive_reason)
           SELECT id, tenant_id, source_entity_id, target_entity_id, status, merge_tier, confidence,
                  requested_at, resolved_at, metadata_json, ?, ?
           FROM entity_merges WHERE tenant_id=? AND (source_entity_id=? OR target_entity_id=?)""",
        (time.time(), reason, *key),
    )
    # A previous copy counts only if all live fields agree, including NULLs.
    live, kept = conn.execute(
        """SELECT COUNT(*), COUNT(a.id) FROM entity_merges m
           LEFT JOIN entity_merges_archive a ON a.id=m.id AND a.tenant_id=m.tenant_id
             AND a.source_entity_id=m.source_entity_id AND a.target_entity_id=m.target_entity_id
             AND a.status=m.status AND a.merge_tier=m.merge_tier AND a.confidence=m.confidence
             AND a.requested_at=m.requested_at AND a.resolved_at IS m.resolved_at
             AND a.metadata_json IS m.metadata_json
           WHERE m.tenant_id=? AND (m.source_entity_id=? OR m.target_entity_id=?)""", key,
    ).fetchone()
    if kept != live:
        raise sqlite3.IntegrityError("Incomplete merge archive")
    return kept
