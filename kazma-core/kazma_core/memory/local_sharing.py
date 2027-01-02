"""Connection-local memory visibility for model input. Writers never use these views."""
from __future__ import annotations

import sqlite3
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from functools import wraps
from typing import Any, Literal

_State = Literal["open", "closed"]
_sharing = ContextVar[_State]("local_sharing", default="open")


@contextmanager
def local_sharing(state: _State):
    if state not in ("open", "closed"):
        raise ValueError(state)
    token = _sharing.set(state)
    try:
        yield
    finally:
        _sharing.reset(token)


def sharing_closed() -> bool:
    return _sharing.get() == "closed"


def marked_tables() -> dict[str, str]:
    from kazma_core.memory.local_model import LOCAL_MARK

    archived = LOCAL_MARK.replace("metadata_json", "json_extract(original_belief_json, '$.metadata_json')")
    return {"episodes": "local_model!=''",
            "beliefs_archive": f"(CASE WHEN json_valid(original_belief_json) THEN {archived} END)!=''",
            **{t: f"({LOCAL_MARK})!=''" for t in ("beliefs", "entities", "memory_summaries")}}


def _filters() -> dict[str, str]:
    from kazma_core.memory.local_model import LOCAL_MARK, ordinary_source

    clear = f"COALESCE({LOCAL_MARK}, '') = ''"
    # An ordinary link can name a local endpoint by slug or display name.
    links = "".join(
        f" AND NOT EXISTS (SELECT 1 FROM main.entities n WHERE n.tenant_id=beliefs.tenant_id "
        f"AND n.{key} IN (beliefs.subject, beliefs.object) AND ({LOCAL_MARK})!='')" for key in ("id", "name"))
    archived = clear.replace("metadata_json", "json_extract(original_belief_json, '$.metadata_json')")
    refs = "".join(
        f" AND ({side}_belief_id IS NULL OR EXISTS (SELECT 1 FROM beliefs b "
        f"WHERE b.id=memory_changes.{side}_belief_id AND b.tenant_id=memory_changes.tenant_id "
        f"UNION ALL SELECT 1 FROM beliefs_archive a WHERE a.id=memory_changes.{side}_belief_id "
        f"AND a.tenant_id=memory_changes.tenant_id))"
        for side in ("old", "new"))
    return {
        "episodes": "COALESCE(local_model,'')=''",
        "entities": clear,
        "beliefs_archive": archived,
        "beliefs": clear + ordinary_source("beliefs") + links,
        "memory_changes": "1" + ordinary_source("memory_changes") + refs,
        # Roll-ups retain all underlying source links, including duplicate turns.
        "memory_summaries": clear + f"""
            AND NOT EXISTS (SELECT 1 FROM memory_summary_sources s JOIN main.episodes e ON e.id=s.episode_id
                            WHERE s.summary_id=memory_summaries.id AND e.local_model!='')
            AND NOT EXISTS (SELECT 1 FROM memory_summary_parts p JOIN main.memory_summaries w ON w.id=p.part_id
                            WHERE p.rollup_id=memory_summaries.id AND ({LOCAL_MARK})!='')""",
    }


def _views(conn: sqlite3.Connection, cleanup: ExitStack | None = None) -> None:
    from kazma_core.memory.local_model import LOCAL_MARK

    # A merged name is still searchable among the target's aliases. Keep its other names.
    entities = f"""id, tenant_id, type, name, CASE WHEN json_valid(aliases_json) THEN
        (SELECT json_group_array(a.value) FROM json_each(entities.aliases_json) a
         WHERE NOT EXISTS (SELECT 1 FROM main.entities n WHERE n.tenant_id=entities.tenant_id
            AND n.id=a.value AND ({LOCAL_MARK})!='')
         AND NOT EXISTS (SELECT 1 FROM main.entities n WHERE n.tenant_id=entities.tenant_id
            AND n.name=a.value AND ({LOCAL_MARK})!='')) END AS aliases_json,
        is_high_stakes, is_protected, is_major, metadata_json, embedding, embedding_model_version,
        belief_count, graph_degree"""
    existing = dict(conn.execute("SELECT name,sql FROM sqlite_temp_master WHERE type='view'")) if cleanup else {}
    for table, where in _filters().items():
        columns = entities if table == "entities" else "*"
        view = f"VIEW {table} AS SELECT rowid AS rowid,{columns} FROM main.{table} WHERE {where}"
        if existing.get(table) != "CREATE " + view:
            conn.execute("CREATE TEMP " + view)
            if cleanup is not None:
                cleanup.callback(conn.execute, f"DROP VIEW IF EXISTS temp.{table}")


def open_reader(*args: Any, connect=None, schema=False, **kwargs: Any) -> sqlite3.Connection:
    with ExitStack() as cleanup:
        conn = (connect or sqlite3.connect)(*args, **kwargs)
        cleanup.callback(conn.close)
        if schema:
            from kazma_core.memory.schema_v2 import ensure_primary_schema

            conn.row_factory = sqlite3.Row
            ensure_primary_schema(conn)
        if sharing_closed():
            _views(conn)
        cleanup.pop_all()
        return conn


def borrowed_reader(read):
    """Cover a caller's explicit conn= for this call only, including in-memory stores."""
    @wraps(read)
    def scoped(*args, **kwargs):
        conn = kwargs.get("conn")
        if conn is None or not sharing_closed():
            return read(*args, **kwargs)
        with ExitStack() as cleanup:
            _views(conn, cleanup)
            return read(*args, **kwargs)

    return scoped
