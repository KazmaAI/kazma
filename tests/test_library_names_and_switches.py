"""Library identity and independent edits, with a private store and no providers."""

from __future__ import annotations

import asyncio
import re
from unittest.mock import AsyncMock, Mock

import pytest
from kazma_core.agent.tool_registry import LocalToolRegistry
from kazma_core.spaces import scope
from kazma_core.stores import knowledge as kb
from kazma_core.stores import knowledge_ingest
from kazma_core.web_acquire import crawl_jobs, dns_worker
from kazma_gateway.agent_handler import commands
from kazma_gateway.gateway import IncomingMessage
from kazma_ui.i18n.catalog.knowledge import TRANSLATIONS

from tests.test_kb_api_contract import api  # noqa: F401

URL = "https://docs.example.test/page"
TEAM = "s0123456789ab"


@pytest.fixture()
def web(api, monkeypatch):  # noqa: F811
    api.job = Mock()
    api.page = AsyncMock(return_value=("Payroll handbook", "ok", ""))
    api.admit = AsyncMock(return_value=(api.job, None, None, 5))
    api.run = Mock(side_effect=lambda job, coro, **kwargs: coro.close())
    monkeypatch.setattr(dns_worker, "validate_public_url", AsyncMock())
    monkeypatch.setattr(knowledge_ingest, "_extract_page", api.page)
    monkeypatch.setattr(knowledge_ingest, "_prepare_ingest_site", api.admit)
    monkeypatch.setattr(crawl_jobs, "run_in_background", api.run)
    api.add = lambda **data: api.client.post("/api/kb/ingest", json={"url": URL, **data})
    return api


@pytest.mark.parametrize("prefix", ["", "HR ", "X" * 100])
def test_distinct_names(prefix):
    ids = set()
    for space in (scope.OWNER_SPACE_ID, TEAM, "other"):
        for name in ("الرواتب", "الفواتير", "الرَّواتب", "１２", "١٢"):
            raw = prefix + name
            key = kb._library_id_in_space(raw, space)
            assert key not in ids and key.partition(".")[0] != "library" and len(key) <= kb.MAX_LIBRARY_ID
            ids.add(key)
            assert re.fullmatch(r"[a-z0-9_-]+(?:\.[a-f0-9]{8})?", key)
            assert kb.library_of_space(key, space)
            assert kb._library_id_in_space(raw, space) == kb._library_id_in_space(key, space) == key


@pytest.mark.parametrize("space", [scope.OWNER_SPACE_ID, TEAM])
@pytest.mark.parametrize("old,name", [
    ("library", "الرواتب"), ("hr", "HR الرواتب"), ("caf_notes", "Café notes"), ("library", "价格表")])
def test_old_ids(api, monkeypatch, space, old, name):
    store = api.store
    monkeypatch.setattr(store, "_space_library_limit", lambda space: None)
    with scope.as_if_enforced(), scope.bind_scope(space, scope.OWNER_ACCOUNT_ID):
        mark = "" if space == scope.OWNER_SPACE_ID else "." + kb._space_suffix(space)
        assert store.library_id_for(" HR / Pay-2024! ") == "hr_pay-2024" + mark
        key = old + mark
        store.create_library(key, name)
        store.publish_page(key, URL, [{"chunk_index": 0, "content": "payroll"}])
        assert store.library_id_for(name) == store.get_library(f" {name}")["id"] == key
        assert store.create_library("الفواتير", "الفواتير")["id"] != key != store.library_id_for(name + "الفواتير")
        assert key in {row["id"] for row in store.list_libraries()}
        assert store.get_library(key)["name"] == name
        assert store.fts_search("payroll", key)
        assert store.delete_library(key)
        assert store.get_library(key) is None


@pytest.mark.parametrize("old,name", [("hr", "HR الرواتب"), ("caf_notes", "Café notes"), ("whatsapp_api", "WhatsApp Cloud")])
def test_add_again_to_a_library_from_before(web, old, name):
    web.store.create_library(old, name)
    for typed in ({"library_id": old, "name": old}, {"library_id": old}, {"library_id": old, "name": name.lower()},
                  {"library_id": name if old != "whatsapp_api" else old.upper()}):
        for mode in ("page", "site"):
            assert web.add(**typed, mode=mode).status_code == 200, typed
    assert [row["id"] for row in web.store.list_libraries()] == [old]


@pytest.mark.parametrize("one,other", [
    ("Résumé 2026", "résumé  2026"), ("Café", "Cafe\u0301"), ("الرواتب", "\u200fالرواتب"), ("كشف لا", "كشف\u00a0\ufefb")])
def test_one_name_typed_two_ways(one, other):
    assert kb._slugify_library_id(one) == kb._slugify_library_id(other)


@pytest.mark.parametrize("name", ["الرواتب", "Résumé"])
def test_every_door_keeps_the_typed_name(web, monkeypatch, name):
    monkeypatch.setattr(commands, "_send_model_reply", AsyncMock())
    message = IncomingMessage("telegram", "telegram:1", f"/kb add {name} {URL}")
    asyncio.run(commands._try_kb_command(message, None, None, "chat"))
    asyncio.run(LocalToolRegistry()._tools["knowledge_ingest_url"].func(library_id=name + " 2", url=URL))
    assert web.add(library_id=name, url=URL + "2").status_code == 200
    assert [(row["name"], row["chunk_count"]) for row in web.store.list_libraries()] == [(name, 2), (name + " 2", 1)]


@pytest.mark.parametrize("bad", ["!!!", "😀", "َُِ", "   "])
def test_no_default_library(web, bad):
    replies = [web.add(library_id=bad), web.client.post("/api/kb/libraries", json={"id": bad})]
    if bad.strip():  # blank display name means use the ID
        replies.append(web.client.post("/api/kb/libraries", json={"id": "docs", "name": bad}))
    assert {(r.status_code, r.json()["code"]) for r in replies} == {(422, "invalid_library_name")}
    words = TRANSLATIONS["knowledge.err.invalid_library_name"]
    assert "letter" in words["en"] and "حرف" in words["ar"]
    web.page.assert_not_awaited()
    assert not web.store.list_libraries()
    with pytest.raises(ValueError):
        web.store.create_library(bad, "Docs")
    web.store.create_library("docs", "Docs")
    assert web.client.patch("/api/kb/libraries/docs", json={"name": bad}).status_code == 422


@pytest.mark.parametrize("mode", ["page", "site"])
@pytest.mark.parametrize("fields", [{"library_id": "HR Pay"}, {"library_id": "hr_pay", "name": "Fees"}])
def test_refuse_different_name(web, mode, fields):
    web.store.create_library("hr_pay", "HR/Pay")
    reply = web.add(**fields, mode=mode)
    assert reply.status_code == 409 and "HR/Pay" == reply.json()["library_name"] in reply.json()["error"]
    assert all("{name}" in words for words in TRANSLATIONS["knowledge.err.library_name_conflict"].values())
    web.page.assert_not_awaited()
    web.admit.assert_not_awaited()


@pytest.mark.parametrize("when,made", [("fetch", "HR/Pay"), ("insert", "HR/Pay"), ("fetch", "HR Pay")])
@pytest.mark.parametrize("mode", ["page", "site"])
def test_library_made_meanwhile(web, monkeypatch, when, made, mode):
    create, step = web.store.create_library, web.page if mode == "page" else web.admit

    async def fetched(*args, **kwargs):
        await asyncio.to_thread(create, "hr_pay", made)
        return step.return_value

    if when == "fetch":
        step.side_effect = fetched
    else:
        monkeypatch.setattr(web.store, "create_library", lambda *a, **k: create("hr_pay", made) and create(*a, **k))
    reply, same, site = web.add(library_id="HR Pay", mode=mode), made == "HR Pay", mode == "site"
    assert reply.status_code == 200 if same else (reply.status_code == 409 and made in reply.json()["error"])
    assert web.store.count_chunks("hr_pay") == (same and not site)
    assert web.store.get_library("hr_pay")["seed_url"] == (URL if same and site else "")
    assert web.run.call_count == (same and site)
    assert [call.args for call in web.job.finish.call_args_list] == [("interrupted",)] * (site and not same)


@pytest.mark.parametrize("name", ["Docs", "الرواتب"])
def test_renamed_during_the_fetch(web, name):
    library = web.store.create_library(name, name)["id"]
    web.page.side_effect = lambda *a, **k: web.store.update_library(library, name="Guides") and web.page.return_value
    assert web.add(library_id=name).status_code == 200 and web.store.count_chunks(library) == 1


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
    store, changes = api.store, {"description": "راجع ملف الرواتب", "auto_inject": False}
    store.create_library("docs", "Docs")
    store.update_library("docs", auto_inject=True)
    outer = {first: changes.pop(first)}
    _interleave(store, monkeypatch, lambda: store.update_library("docs", **changes))
    store.update_library("docs", **outer)
    assert (outer | changes).items() <= store.get_library("docs").items()


@pytest.mark.parametrize("action,args,answer", [
    ("update_library", {"description": "old"}, None), ("archive_library", {}, False),
    ("set_crawl_page_limit", {"limit": 10}, KeyError)])
def test_replacement_untouched(api, monkeypatch, action, args, answer):
    store = api.store
    store.create_library("docs", "Docs")

    _interleave(store, monkeypatch, lambda: store.delete_library("docs") and store.create_library("docs", "Replacement"))
    try:
        assert getattr(store, action)("docs", **args) is answer
    except KeyError:
        assert answer is KeyError
    row = store.get_library("docs")
    assert row["name"] == "Replacement" and not row["archived"] and not row["description"]
    assert store.crawl_page_limit("docs") is None


def test_patch_fields(web, monkeypatch):
    web.store.create_library("docs", "Docs")
    update = Mock(wraps=web.store.update_library)
    monkeypatch.setattr(web.store, "update_library", update)
    assert web.add(library_id="docs", mode="site").status_code == 200
    update.assert_called_once_with("docs", seed_url=URL)
    for patch in ({"description": ""}, {"auto_inject": False}, {"name": "الرواتب"}, {"seed_url": URL}):
        assert web.client.patch("/api/kb/libraries/docs", json=patch).status_code == 200
        assert update.call_args.kwargs == patch


def test_written_columns(api):
    api.store.create_library("docs", "Docs")
    statements = []
    api.store._get_conn().set_trace_callback(statements.append)
    for fields in ({"description": "payroll"}, {"auto_inject": False}, {}):
        api.store.update_library("docs", **fields)
    api.store._get_conn().set_trace_callback(None)
    writes = [sql.split("WHERE")[0] for sql in statements if sql.startswith("UPDATE knowledge_libraries")]
    assert [re.findall(r"(\w+) =", sql) for sql in writes] == [["description", "updated_at"], ["auto_inject", "updated_at"]]
