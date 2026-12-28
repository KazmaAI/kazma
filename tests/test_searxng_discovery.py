"""SearXNG multi-base discovery + dead-host cooldown for web_search."""

from __future__ import annotations

import importlib
import time
from pathlib import Path

import pytest
import yaml

ws = importlib.import_module("kazma_core.tools.web_search")


def test_shipped_searxng_engines():
    path = Path(__file__).resolve().parents[1] / "deploy/searxng/settings.yml"
    settings = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert settings["use_default_settings"] is True
    assert "json" in settings["search"]["formats"]
    overrides = {e["name"]: e["disabled"] for e in settings.get("engines", [])}
    assert overrides == {"bing": False, "yahoo": False}


@pytest.mark.parametrize("query", ["Kuwait history", "تاريخ الكويت"])
@pytest.mark.parametrize("first", ["ok", "timeout", "http", "error"])
def test_empty_goes_straight_to_next_service(monkeypatch, query, first):
    bases = ["http://localhost:1", "http://localhost:2", "http://localhost:3"]
    calls = []

    def search(backend, q, count, *, base, local):
        calls.append(base)
        status = first if base == bases[0] else "ok"
        return dict(status=status, reached=status != "timeout", results=[],
                    detail="500" if status == "http" else "")

    def fallback(q, count):
        calls.append("tavily")
        return [{"title": q}], "tavily:ok"

    monkeypatch.setattr(ws, "_searxng_candidate_bases", lambda: bases)
    monkeypatch.setattr("kazma_core.web_acquire.search_http.run_http_search", search)
    monkeypatch.setattr(ws, "_tavily_search", fallback)
    assert ws._run_search(query, 1)[2] == "tavily"
    assert calls == bases[:1 if first == "ok" else 2] + ["tavily"]
    assert "silent_since" in ws._searxng_cache


@pytest.fixture(autouse=True)
def _reset_searxng_cache():
    ws._searxng_cache.clear()
    ws._searxng_cache.update({"base": None, "dead_until": 0.0, "note": ""})
    yield
    ws._searxng_cache.clear()
    ws._searxng_cache.update({"base": None, "dead_until": 0.0, "note": ""})


def test_candidate_bases_include_env_and_defaults(monkeypatch):
    monkeypatch.setenv("KAZMA_SEARXNG_URL", "http://custom:9999/")
    bases = ws._searxng_candidate_bases()
    assert bases[0] == "http://custom:9999"
    assert "http://127.0.0.1:8088" in bases
    assert "http://searxng:8080" in bases
    # de-duped
    assert len(bases) == len(set(bases))


def test_searxng_prefers_cached_good_base(monkeypatch):
    calls: list[str] = []

    def fake_search(backend, query, count, *, base, local):
        calls.append(base)
        assert local
        return {'status': 'ok', 'reached': True, 'detail': '',
            'results': [{'title': 'A', 'href': 'https://a.example', 'body': 'body'}]}

    monkeypatch.setattr(ws, "_searxng_candidate_bases", lambda: [
        "http://localhost:1",
        "http://localhost:2",
    ])
    ws._searxng_cache["base"] = "http://localhost:2"

    monkeypatch.setattr("kazma_core.web_acquire.search_http.run_http_search", fake_search)
    results, note = ws._searxng_search("q", 3)
    assert results and results[0]["href"] == "https://a.example"
    assert "localhost:2" in note
    assert calls[0] == "http://localhost:2"


def test_searxng_cooldown_skips_when_all_dead(monkeypatch):
    ws._searxng_cache["base"] = None
    ws._searxng_cache["dead_until"] = time.time() + 30
    ws._searxng_cache["note"] = "searxng:skipped"

    results, note = ws._searxng_search("q", 3)
    assert results is None
    assert "skipped" in note or "unavailable" in note


def test_searxng_all_fail_sets_cooldown(monkeypatch):
    monkeypatch.setattr(ws, "_searxng_candidate_bases", lambda: ["http://dead:1"])
    monkeypatch.setattr("kazma_core.web_acquire.search_http.run_http_search", lambda *a, **k:
        {'status': 'error', 'reached': False, 'results': [], 'detail': ''})
    results, note = ws._searxng_search("q", 2)
    assert results is None
    assert ws._searxng_cache["base"] is None
    assert ws._searxng_cache["dead_until"] > time.time()
    assert "dead:1" in note or "unavailable" in note


def test_searxng_empty_note_not_overwritten_by_dead_candidates(monkeypatch):
    """2026-08-27 report: the loop's LAST candidate (127.0.0.1:8080 —
    refused) overwrote the truthful 'empty@8088 (engines suspended)' note
    with 'unavailable', making a WORKING SearXNG look dead. The reachable
    note must win, the suspended engines must be surfaced, and a reachable
    instance must NOT trigger the 60s dead-cooldown."""
    def fake_search(backend, query, count, *, base, local):
        return {'status': 'ok' if '8088' in base else 'error', 'reached': '8088' in base,
            'results': [], 'detail': ' (engines suspended: brave, duckduckgo)' if '8088' in base else ''}

    ws._searxng_cache.clear()
    ws._searxng_cache.update({"base": None, "dead_until": 0.0, "note": ""})
    monkeypatch.setattr(
        ws, "_searxng_candidate_bases",
        lambda: ["http://127.0.0.1:8088", "http://127.0.0.1:8080"],
    )
    monkeypatch.setattr("kazma_core.web_acquire.search_http.run_http_search", fake_search)

    results, note = ws._searxng_search("obscure brand", 3)
    assert results is None
    assert note.startswith("searxng:empty@http://127.0.0.1:8088")
    assert "engines suspended" in note and "brave" in note
    assert "unavailable@http://127.0.0.1:8080" not in note
    # Reachable instance: no dead-cooldown, good base stays cached.
    assert ws._searxng_cache["base"] == "http://127.0.0.1:8088"
    assert ws._searxng_cache["dead_until"] == 0.0
