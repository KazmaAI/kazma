"""Which entities a delete, merge or purge may take: one rule, read from the hub.

``memory/entity_protection.py`` answers for every path (the Memory page's
Delete, Merge and Hygiene, the agent's memory tools, the automatic retire),
and every purge removes exactly what ``entity_retire.plain_empty_shells``
lists. Until 2026-10-03 there were five protected lists, four of them naming
the author of Kazma, and both purges deleted every entity with no live fact,
merge redirects included.

The install here belongs to Layla: her old person id ``Layla`` was merged
into the hub, and ``mubder`` is an empty word like any other.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import closing

import pytest

from tests._tool_answer import answer_now

_ENTITIES = [
    # id, type, name, aliases, metadata, is_protected, is_major
    ("user", "person", "Layla", ["Layla", "user", "You", "layla"], {}, 0, 0),
    ("Layla", "concept", "Layla", ["Layla"], {"merged_into": "user"}, 0, 0),
    ("kazma", "concept", "kazma", ["kazma"], {}, 0, 0),
    ("acme", "concept", "acme", ["acme"], {}, 0, 0),
    ("acme_app", "concept", "acme app", ["acme app"], {"merged_into": "acme"}, 0, 0),
    ("mubder", "concept", "mubder", ["mubder"], {}, 0, 0),
    ("plain_one", "concept", "plain one", ["plain one"], {}, 0, 0),
    ("guarded", "concept", "guarded", ["guarded"], {}, 1, 0),
    ("big", "concept", "big", ["big"], {}, 0, 1),
    ("someone", "person", "someone", ["someone"], {}, 0, 0),
]


def _insert_entity(conn, eid, etype, name, aliases, meta, protected=0, major=0):
    conn.execute(
        "INSERT INTO entities (id, tenant_id, type, name, aliases_json, metadata_json, "
        "is_protected, is_major) VALUES (?, 'default', ?, ?, ?, ?, ?, ?)",
        (eid, etype, name, json.dumps(aliases), json.dumps(meta), protected, major),
    )


def _insert_fact(conn, bid, subject, predicate, obj):
    conn.execute(
        """INSERT INTO beliefs
           (id, tenant_id, subject, predicate, predicate_type, object, confidence,
            structural_importance, source_trust_weight, extraction_method, valid_from, ingested_at)
           VALUES (?, 'default', ?, ?, 'set', ?, 1.0, 3, 1.0, 'user_explicit', 1.0, 1.0)""",
        (bid, subject, predicate, obj),
    )


@pytest.fixture()
def db(tmp_path, monkeypatch):
    from kazma_core.memory.schema_v2 import ensure_ops_schema, ensure_primary_schema

    state, ops = tmp_path / "memory_state.db", tmp_path / "memory_ops.db"
    monkeypatch.setenv("KAZMA_MEMORY_STATE_DB", str(state))
    monkeypatch.setenv("KAZMA_MEMORY_OPS_DB", str(ops))
    conn = sqlite3.connect(state)
    ensure_primary_schema(conn)
    for row in _ENTITIES:
        _insert_entity(conn, *row)
    _insert_fact(conn, "b1", "user", "has_project", "acme")
    conn.commit()
    conn.close()
    o = sqlite3.connect(ops)
    ensure_ops_schema(o)
    o.close()
    return state


def _ids(db) -> set[str]:
    conn = sqlite3.connect(db)
    try:
        return {r[0] for r in conn.execute("SELECT id FROM entities")}
    finally:
        conn.close()


def _memory_tools() -> dict:
    from kazma_core.agent.tool_builtins.memory import register_memory_tools

    tools: dict = {}

    class _Registry:
        def register(self, **_kw):
            def deco(fn):
                tools[fn.__name__] = fn
                return fn

            return deco

    register_memory_tools(_Registry())
    return tools


@pytest.mark.parametrize("via", ["page", "tool"])
@pytest.mark.parametrize(("name", "into"), [("Ali", ""), ("ALI", ""), ("Salim", ""), ("Ali", "someone")])
def test_join_by_id_moves_only_unambiguous_facts(db, via, name, into):
    from kazma_core.memory.entity_resolution import alias_hash
    from kazma_ui.memory_api import _merge_entities_sync
    conn = sqlite3.connect(db)
    _insert_entity(conn, "person_3", "person", "Ali", [], {})
    _insert_entity(conn, "person_4", "person", name, [alias_hash(name)], {"merged_into": into} if into else {})
    conn.execute("UPDATE entities SET name='Ali' WHERE id=?", (into,))
    shared = name.lower() == "ali" and not into  # the target, and an entry joined into it, are no namesakes
    conn.execute("INSERT INTO entities (tenant_id,id,type,name) VALUES ('other','person_5','person','Ali')")
    for key in ("person_3", "person_4", "Ali"):
        _insert_fact(conn, key + "_s", key, "knows", "someone")
        _insert_fact(conn, key + "_o", "someone", "knows", key)
    conn.commit()
    args = dict(source_id="person_3", target_id="someone")
    result = (_merge_entities_sync(args) if via == "page" else
              json.loads(answer_now(_memory_tools()["memory_merge_entities"], **args)))
    rows = {bid: (s, o) for bid, s, o in conn.execute("SELECT id,subject,object FROM beliefs")}
    conn.close()
    for key, expected in (("person_3", "someone"), ("person_4", "person_4"), ("Ali", "Ali" if shared else "someone")):
        assert rows[key + "_s"][0] == rows[key + "_o"][1] == expected
    assert [result["receipt"][k] for k in ("ambiguous_facts", "beliefs_rewired")] == ([2, 2] if shared else [0, 4])


class _Req:
    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body


# ── The rule ─────────────────────────────────────────────────────────────


def test_protection_reads_the_owner_from_the_hub(db):
    from kazma_core.memory.entity_protection import protection

    conn = sqlite3.connect(db)
    try:
        assert protection(conn, "user") == "core"
        assert protection(conn, "KAZMA") == "core"
        assert protection(conn, "Layla") == "self"
        assert protection(conn, "guarded") == "flag"
        assert protection(conn, "mubder") is None
        assert protection(conn, "plain_one") is None
    finally:
        conn.close()


def test_merge_refusal_lets_the_owners_shell_go_home(db):
    from kazma_core.memory.entity_protection import merge_refusal

    conn = sqlite3.connect(db)
    try:
        assert merge_refusal(conn, "Layla", "user") is None
        assert merge_refusal(conn, "Layla", "acme") == "self"
        assert merge_refusal(conn, "user", "acme") == "core"
        assert merge_refusal(conn, "guarded", "user") == "flag"
        assert merge_refusal(conn, "plain_one", "acme") is None
    finally:
        conn.close()


def test_plain_empty_shells_against_the_old_purge_rule(db):
    """Negative control: the purges' old rule -- no live fact, not one of four
    hardcoded ids -- takes the owner's redirect and the operator's choices."""
    from kazma_core.memory.entity_counts import belief_count_sql
    from kazma_core.memory.entity_retire import plain_empty_shells

    conn = sqlite3.connect(db)
    try:
        assert plain_empty_shells(conn) == [("default", "mubder"), ("default", "plain_one")]
        old = {
            r[0]
            for r in conn.execute(
                f"SELECT e.id FROM entities e WHERE {belief_count_sql()} = 0 "
                "AND LOWER(e.id) NOT IN ('user','assistant','kazma','mubder')"
            )
        }
    finally:
        conn.close()
    assert {"Layla", "acme_app", "big", "someone"} <= old


# ── Every purge takes what the rule lists ───────────────────────────────


def test_the_pages_purge_takes_only_plain_shells(db):
    from kazma_ui.memory_api import hygiene_preview, hygiene_run

    assert [e["id"] for e in hygiene_preview()["empty_entities"]] == ["mubder", "plain_one"]
    out = asyncio.run(hygiene_run(_Req({"purge_empty_entities": True})))
    assert out["actions"]["purge_empty_entities"] == {"deleted": ["mubder", "plain_one"], "count": 2}
    assert _ids(db) == {"user", "Layla", "kazma", "acme", "acme_app", "guarded", "big", "someone"}
    assert hygiene_preview()["empty_entities"] == []


def test_the_agents_purge_takes_only_plain_shells(db):
    tool = _memory_tools()["memory_purge_empty_entities"]
    dry = json.loads(answer_now(tool, confirm=False))
    assert [e["id"] for e in dry["entities"]] == ["mubder", "plain_one"]
    done = json.loads(answer_now(tool, confirm=True))
    assert done["deleted"] == ["mubder", "plain_one"]
    assert "Layla" in _ids(db) and "acme_app" in _ids(db)


def test_memory_health_counts_what_the_purge_takes(db):
    from kazma_core.memory.graph_hygiene import graph_hygiene_report

    conn = sqlite3.connect(db)
    try:
        assert graph_hygiene_report(conn)["empty"] == {"count": 2, "examples": ["mubder", "plain_one"]}
    finally:
        conn.close()


# ── Delete and merge ask the same rule ───────────────────────────────────


def test_delete_refuses_the_owners_own_names(db):
    from kazma_ui.memory_api import _delete_entity_sync

    assert _delete_entity_sync("Layla")["protected"] == "self"
    assert _delete_entity_sync("guarded")["protected"] == "flag"
    assert _delete_entity_sync("kazma")["protected"] == "core"
    assert _delete_entity_sync("mubder")["ok"] is True

    tool = _memory_tools()["memory_delete_entity"]
    assert "refusing" in answer_now(tool, entity_id="Layla")
    assert json.loads(answer_now(tool, entity_id="someone"))["ok"] is True


def test_merge_refuses_the_owners_names_anywhere_but_the_hub(db):
    from kazma_ui.memory_api import _merge_entities_sync

    refused = _merge_entities_sync({"source_id": "Layla", "target_id": "acme"})
    assert refused["ok"] is False and refused["protected"] == "self"
    assert _merge_entities_sync({"source_id": "Layla", "target_id": "user"})["ok"] is True

    tool = _memory_tools()["memory_merge_entities"]
    assert "cannot merge protected source" in answer_now(tool, source_id="guarded", target_id="acme")
    assert "cannot merge protected source" in answer_now(tool, source_id="kazma", target_id="acme")


def test_the_entity_list_marks_the_owners_names_core(db):
    from kazma_ui.memory_api import _list_entities_sync

    by_id = {e["id"]: e for e in _list_entities_sync("", 100, 0, False, False)["entities"]}
    assert by_id["Layla"]["core"] is True and by_id["user"]["core"] is True
    assert by_id["mubder"]["core"] is False
    assert by_id["guarded"]["core"] is False and by_id["guarded"]["protected"] is True


def test_the_protect_route_keeps_the_owners_names_protected(db):
    from kazma_ui.memory_api import _protect_entity_sync

    assert "cannot unprotect" in _protect_entity_sync("Layla", {"protected": False})["error"]
    assert "cannot unprotect" in _protect_entity_sync("user", {"protected": False})["error"]
    assert _protect_entity_sync("guarded", {"protected": False})["ok"] is True


# ── The entity search finds an entity by its id ─────────────────────────


@pytest.fixture()
def search_db(db):
    conn = sqlite3.connect(db)
    _insert_entity(conn, "kazma_ai_admin", "concept", "kazma ai admin", ["kazma ai admin"], {})
    _insert_entity(conn, "grok_admin", "concept", "grok admin", ["grok admin"], {})
    _insert_entity(conn, "zzq_hidden", "concept", "Something else", ["Something else"], {})
    for i in range(3):
        _insert_fact(conn, f"g{i}", "grok_admin", "resets", f"day {i}")
    conn.commit()
    conn.close()
    return db


def test_the_entity_search_puts_the_named_id_first(search_db):
    from kazma_ui.memory_api import _list_entities_sync

    ids = [e["id"] for e in _list_entities_sync("kazma_ai_admin", 100, 0, False, False)["entities"]]
    assert ids[0] == "kazma_ai_admin"
    assert "grok_admin" in ids  # more facts: it led the list without the exact-first order


def test_the_entity_search_matches_an_id_the_index_has_no_word_of(search_db):
    from kazma_ui.memory_api import _list_entities_sync

    ids = [e["id"] for e in _list_entities_sync("zzq_hidden", 100, 0, False, False)["entities"]]
    assert ids == ["zzq_hidden"]


def test_the_old_search_token_matched_nothing(search_db):
    """Negative control: the id as one token, as the old builder made it."""
    from kazma_ui.memory_api import _fts_match_expr

    assert _fts_match_expr("kazma_ai_admin") == "kazma OR ai OR admin"
    conn = sqlite3.connect(search_db)
    try:
        hits = conn.execute("SELECT COUNT(*) FROM entities_fts WHERE entities_fts MATCH 'kazmaaiadmin'").fetchone()[0]
        assert hits == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM entities_fts WHERE entities_fts MATCH ?", (_fts_match_expr("kazma_ai_admin"),)
        ).fetchone()[0] >= 1
    finally:
        conn.close()


# ── The page's "empty" is what the purge takes ──────────────────────────


def test_the_stats_bar_counts_what_the_purge_takes(db):
    from kazma_ui.memory_api import _memory_admin_summary_sync

    assert _memory_admin_summary_sync()["entities_empty"] == 2


def test_a_redirect_is_listed_as_merged_not_empty(db):
    from kazma_ui.memory_api import _list_entities_sync

    by_id = {e["id"]: e for e in _list_entities_sync("", 100, 0, False, False)["entities"]}
    assert (by_id["acme_app"]["merged_into"], by_id["acme_app"]["empty"]) == ("acme", False)
    assert (by_id["Layla"]["merged_into"], by_id["Layla"]["empty"]) == ("user", False)
    assert (by_id["plain_one"]["merged_into"], by_id["plain_one"]["empty"]) == ("", True)

    empty_only = {e["id"] for e in _list_entities_sync("", 100, 0, True, False)["entities"]}
    assert "acme_app" not in empty_only and "Layla" not in empty_only
    assert {"mubder", "plain_one"} <= empty_only


@pytest.fixture()
def ledger(db, monkeypatch):
    from kazma_core.memory import schema_v2
    from kazma_ui import memory_api

    monkeypatch.setattr(memory_api, "_undo_store", {})
    with closing(sqlite3.connect(db)) as conn:
        _insert_fact(conn, "b2", "plain_one", "knows", "someone")
        conn.executescript("""
            INSERT INTO entity_merges VALUES
            ('a','default','plain_one','acme','pending','tier2_vector',0.7,1,NULL,NULL),
            ('b','default','someone','plain_one','rejected','tier3_llm',0.5,1,2,'{}');
        """)
        schema_v2.ensure_primary_schema(conn)
        # The schema is ready. Exercise the copy itself without a second
        # schema setup recreating a dropped table or waiting on the writer.
        def ready(c):
            c.execute("PRAGMA foreign_keys=ON")
            c.execute("PRAGMA busy_timeout=0")

        monkeypatch.setattr(schema_v2, "ensure_primary_schema", ready)
        yield conn


def _clean_name(via):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from kazma_ui import memory_api

    if via == "tool":
        return answer_now(_memory_tools()["memory_delete_entity"], "plain_one")
    app = FastAPI()
    memory_api.mount_memory_api(app)
    with TestClient(app) as client:
        return client.delete("/api/memory/v2/entities/plain_one").json()


def _rows(conn, table):
    return conn.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()  # nosec B608 - fixed test tables


@pytest.mark.parametrize("via", ["page", "tool"])
@pytest.mark.parametrize("case", ["missing", "locked", "different", "ignored", "delete", "fresh", "same"])
def test_a_removed_name_keeps_its_join_history(ledger, via, case, caplog):
    from kazma_ui import i18n, memory_api

    i18n.set_install_language("ar" if case == "different" else "en")
    if case == "missing":
        ledger.execute("DROP TABLE entity_merges_archive")
    if case in ("different", "same"):
        ledger.execute("INSERT INTO entity_merges_archive SELECT *, 3, 'prior' FROM entity_merges WHERE id='b'")
        if case == "different":
            ledger.execute("UPDATE entity_merges_archive SET metadata_json=NULL")
    if case == "ignored":
        ledger.execute("CREATE TRIGGER skip_one BEFORE INSERT ON entity_merges_archive "
                       "WHEN NEW.id='b' BEGIN SELECT RAISE(IGNORE); END")
    if case == "delete":
        ledger.execute("CREATE TRIGGER keep_name BEFORE DELETE ON entities WHEN OLD.id='plain_one' "
                       "BEGIN SELECT RAISE(ABORT, 'plain_one'); END")
    if case == "fresh":
        ledger.execute("CREATE TRIGGER stale BEFORE UPDATE OF belief_count ON entities "
                       "BEGIN SELECT RAISE(ABORT, 'degree'); END")
    ledger.commit()
    if case == "locked":
        ledger.execute("BEGIN IMMEDIATE")
    tables = ["entities", "entity_merges", "beliefs"]
    if case != "missing":
        tables.append("entity_merges_archive")
    before = {table: _rows(ledger, table) for table in tables}
    out = _clean_name(via)
    ledger.rollback()
    assert _rows(ledger, "beliefs") == before["beliefs"]
    if case in ("fresh", "same"):
        assert (json.loads(out) if isinstance(out, str) else out)["ok"]
        assert not ledger.execute("SELECT 1 FROM entities WHERE id='plain_one'").fetchone()
        assert not _rows(ledger, "entity_merges")
        assert [r[:-2] for r in _rows(ledger, "entity_merges_archive")] == before["entity_merges"]
        if via == "page":
            assert asyncio.run(memory_api.undo_action(out["undo_token"]))["ok"]
            assert ledger.execute("SELECT name FROM entities WHERE id='plain_one'").fetchone() == ("plain one",)
        return
    assert {table: _rows(ledger, table) for table in tables} == before
    assert not memory_api._undo_store
    if isinstance(out, str):
        assert out.startswith("Error: memory_") and "plain_one" not in out
    else:
        assert out["ok"] is False
        assert ("لم يُحذف شيء" if case == "different" else "nothing was removed") in out["error"]
    warnings = [r.message for r in caplog.records if r.levelname == "WARNING"]
    kind = "OperationalError" if case in ("missing", "locked") else "IntegrityError"
    assert any(kind in msg for msg in warnings)
    assert all("plain_one" not in msg and "plain one" not in msg for msg in warnings)


def test_forget_removes_live_and_archived_joins(ledger):
    from kazma_core.memory.forget import forget_mentions

    ledger.execute("INSERT INTO entity_merges_archive SELECT *, 3, 'prior' FROM entity_merges WHERE id='a'")
    ledger.commit()
    assert forget_mentions("plain one", tenant_id="default")["ok"]
    assert not ledger.execute("SELECT 1 FROM entities WHERE id='plain_one'").fetchone()
    assert not _rows(ledger, "entity_merges")
    assert not _rows(ledger, "entity_merges_archive")
