"""Library identity and independent edits, with a private store and no providers."""

from __future__ import annotations

import asyncio
import re
from unittest.mock import AsyncMock, Mock

import pytest
from kazma_core.spaces import scope
from kazma_core.stores import knowledge as kb
from kazma_core.stores import knowledge_ingest
from kazma_core.web_acquire import crawl_jobs, dns_worker
from kazma_core.web_acquire.result import AcquisitionError, FetchErrorCode
from kazma_ui.i18n.catalog.knowledge import TRANSLATIONS

from tests.test_kb_api_contract import api  # noqa: F401

URL = "https://docs.example.test/page"
TEAM = "s0123456789ab"


@pytest.mark.parametrize("prefix", ["", "HR ", "X" * 100])
def test_distinct_names(prefix):
    ids = set()
    for space in (scope.OWNER_SPACE_ID, TEAM, "other"):
        for name in ("الرواتب", "الفواتير", "الرَّواتب", "１２", "١٢"):
            raw = prefix + name
            key = kb._library_id_in_space(raw, space)
            assert key not in ids and not key.startswith("library.")
            ids.add(key)
            assert key != "library" and len(key) <= kb.MAX_LIBRARY_ID
            assert re.fullmatch(r"[a-z0-9_-]+(?:\.[a-f0-9]{8})?", key)
            assert kb.library_of_space(key, space)
            assert kb._library_id_in_space(raw, space) == kb._library_id_in_space(key, space) == key


@pytest.mark.parametrize("space", [scope.OWNER_SPACE_ID, TEAM])
def test_old_ids(api, monkeypatch, space):
    store = api.store
    monkeypatch.setattr(store, "_space_library_limit", lambda space: None)
    with scope.as_if_enforced(), scope.bind_scope(space, scope.OWNER_ACCOUNT_ID):
        mark = "" if space == scope.OWNER_SPACE_ID else "." + kb._space_suffix(space)
        assert store.library_id_for(" HR / Pay-2024! ") == "hr_pay-2024" + mark
        key = "library" + mark
        store.create_library(key, "الرواتب")
        store.publish_page(key, URL, [{"chunk_index": 0, "content": "payroll"}])
        assert store.create_library("الفواتير", "الفواتير")["id"] != key
        assert key in {row["id"] for row in store.list_libraries()}
        assert store.get_library(key)["name"] == "الرواتب"
        assert store.fts_search("payroll", key)
        assert store.delete_library(key)
        assert store.get_library(key) is None


@pytest.mark.parametrize("bad", ["!!!", "😀", "َُِ", "   "])
def test_no_default_library(api, monkeypatch, bad):
    page = AsyncMock(return_value=knowledge_ingest.IngestResult(pages_fetched=1))
    monkeypatch.setattr(knowledge_ingest, "ingest_url", page)
    cases = [("ingest", {"library_id": bad, "url": URL}), ("libraries", {"id": bad})]
    if bad.strip():  # blank display name means use the ID
        cases.append(("libraries", {"id": "docs", "name": bad}))
    for path, data in cases:
        reply = api.client.post("/api/kb/" + path, json=data)
        assert reply.status_code == 422 and reply.json()["code"] == "invalid_library_name"
        words = TRANSLATIONS["knowledge.err.invalid_library_name"]
        assert "letter" in words["en"] and "حرف" in words["ar"]
    page.assert_not_awaited()
    assert not api.store.list_libraries()
    with pytest.raises(ValueError):
        api.store.create_library(bad, "Docs")
    api.store.create_library("docs", "Docs")
    assert api.client.patch("/api/kb/libraries/docs", json={"name": bad}).status_code == 422


@pytest.mark.parametrize("mode", ["page", "site"])
@pytest.mark.parametrize("fields", [{"library_id": "HR Pay"}, {"library_id": "hr_pay", "name": "Fees"}])
def test_refuse_different_name(api, monkeypatch, mode, fields):
    api.store.create_library("hr_pay", "HR/Pay")
    page = AsyncMock(return_value=knowledge_ingest.IngestResult(pages_fetched=1))
    site = AsyncMock(side_effect=AcquisitionError(FetchErrorCode.POLICY, "unexpected crawl"))
    monkeypatch.setattr(knowledge_ingest, "ingest_url", page)
    monkeypatch.setattr(knowledge_ingest, "_prepare_ingest_site", site)
    reply = api.client.post("/api/kb/ingest", json={**fields, "mode": mode, "url": URL})
    assert reply.status_code == 409 and "HR/Pay" in reply.json()["error"]
    assert reply.json()["library_name"] == "HR/Pay"
    assert all("{name}" in words for words in TRANSLATIONS["knowledge.err.library_name_conflict"].values())
    page.assert_not_awaited()
    site.assert_not_awaited()


def test_repeat_page(api, monkeypatch):
    monkeypatch.setattr(dns_worker, "validate_public_url", AsyncMock())
    monkeypatch.setattr(knowledge_ingest, "_extract_page", AsyncMock(return_value=("Payroll handbook", "ok", "")))
    for n in range(2):
        reply = api.client.post("/api/kb/ingest", json={"library_id": "الرواتب", "url": URL + str(n)})
        assert reply.status_code == 200, reply.text
    library, = api.store.list_libraries()
    assert library["name"] == "الرواتب" and library["chunk_count"] == 2


def test_name_taken_during_fetch(api, monkeypatch):
    monkeypatch.setattr(dns_worker, "validate_public_url", AsyncMock())

    async def fetched(url):
        await asyncio.to_thread(api.store.create_library, "hr_pay", "HR/Pay")
        return "Payroll handbook", "ok", ""

    monkeypatch.setattr(knowledge_ingest, "_extract_page", AsyncMock(side_effect=fetched))
    reply = api.client.post("/api/kb/ingest", json={"library_id": "HR Pay", "url": URL})
    assert api.store.count_chunks("hr_pay") == 0
    assert reply.status_code == 409 and "HR/Pay" in reply.json()["error"]


@pytest.mark.parametrize("mode", ["page", "site"])
def test_name_taken_at_insert(api, monkeypatch, mode):
    create = api.store.create_library

    def raced(key, *args, **kwargs):
        create(key, "HR/Pay")
        return create(key, *args, **kwargs)

    monkeypatch.setattr(api.store, "create_library", raced)
    monkeypatch.setattr(dns_worker, "validate_public_url", AsyncMock())
    monkeypatch.setattr(knowledge_ingest, "_extract_page", AsyncMock(return_value=("Payroll", "ok", "")))
    monkeypatch.setattr(knowledge_ingest, "_prepare_ingest_site", AsyncMock(return_value=(Mock(), None, None, 5)))
    reply = api.client.post("/api/kb/ingest", json={"library_id": "HR Pay", "mode": mode, "url": URL})
    assert reply.status_code == 409 and "HR/Pay" in reply.json()["error"]
    assert api.store.count_chunks("hr_pay") == 0


@pytest.mark.parametrize("owner", ["HR Pay", "HR/Pay"])
def test_site_admission(api, monkeypatch, owner):
    job = Mock()

    async def admit(*args, **kwargs):
        await asyncio.to_thread(api.store.create_library, "hr_pay", owner)
        return job, None, None, 5

    def dispatch(job, coro, **kwargs):
        coro.close()

    start = Mock(side_effect=dispatch)
    update = Mock(wraps=api.store.update_library)
    monkeypatch.setattr(api.store, "update_library", update)
    monkeypatch.setattr(knowledge_ingest, "_prepare_ingest_site", admit)
    monkeypatch.setattr(crawl_jobs, "run_in_background", start)
    reply = api.client.post("/api/kb/ingest", json={"library_id": "HR Pay", "mode": "site", "url": URL})
    seed = api.store.get_library("hr_pay")["seed_url"]
    if owner == "HR Pay":
        assert reply.status_code == 200 and seed == URL
        update.assert_called_once_with("hr_pay", seed_url=URL)
        start.assert_called_once()
    else:
        assert reply.status_code == 409 and owner in reply.json()["error"] and not seed
        job.finish.assert_called_once_with("interrupted")
        start.assert_not_called()


def _interleave(store, monkeypatch, other):
    read = store.get_library

    def paused(key):
        before = read(key)
        monkeypatch.setattr(store, "get_library", read)
        other()
        return before

    monkeypatch.setattr(store, "get_library", paused)


@pytest.mark.parametrize("first", ["description", "auto_inject"])
def test_independent_edits(api, monkeypatch, first):
    store = api.store
    store.create_library("docs", "Docs")
    store.update_library("docs", auto_inject=True)
    changes = {"description": "راجع ملف الرواتب", "auto_inject": False}
    outer = {first: changes.pop(first)}
    _interleave(store, monkeypatch, lambda: store.update_library("docs", **changes))
    store.update_library("docs", **outer)
    result = store.get_library("docs")
    assert result["auto_inject"] is False and result["description"] == "راجع ملف الرواتب"


@pytest.mark.parametrize("action", ["update", "archive", "limit"])
def test_replacement_untouched(api, monkeypatch, action):
    store = api.store
    store.create_library("docs", "Docs")

    def replace():
        assert store.delete_library("docs")
        store.create_library("docs", "Replacement")

    _interleave(store, monkeypatch, replace)
    if action == "update":
        assert store.update_library("docs", description="old") is None
    elif action == "archive":
        assert not store.archive_library("docs")
    else:
        with pytest.raises(KeyError):
            store.set_crawl_page_limit("docs", 10)
    row = store.get_library("docs")
    assert row["name"] == "Replacement" and not row["archived"] and not row["description"]
    assert store.crawl_page_limit("docs") is None


def test_patch_fields(api, monkeypatch):
    api.store.create_library("docs", "Docs")
    update = Mock(wraps=api.store.update_library)
    monkeypatch.setattr(api.store, "update_library", update)
    for patch in ({"description": ""}, {"auto_inject": False}, {"name": "الرواتب"}, {"seed_url": URL}):
        assert api.client.patch("/api/kb/libraries/docs", json=patch).status_code == 200
        assert update.call_args.kwargs == patch


def test_written_columns(api):
    store = api.store
    store.create_library("docs", "Docs")
    statements = []
    conn = store._get_conn()
    conn.set_trace_callback(statements.append)
    try:
        store.update_library("docs", description="payroll")
        store.update_library("docs", auto_inject=False)
        store.update_library("docs")
    finally:
        conn.set_trace_callback(None)
    writes = [sql.lower().split("set", 1)[1].split("where")[0] for sql in statements
              if sql.strip().lower().startswith("update knowledge_libraries")]
    assert [set(re.findall(r"(\w+)\s*=", sql)) for sql in writes] == [
        {"description", "updated_at"}, {"auto_inject", "updated_at"}]
