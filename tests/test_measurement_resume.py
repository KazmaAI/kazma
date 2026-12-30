"""Only matching, answered work counts on resume. All inputs and clients are local doubles."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest


@pytest.fixture
def scripts(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import beam_bench as beam
    import groupmembench_bench as group
    import memory_extraction_record as recorder
    import recall_block_bounds as bounds

    for sub in ("done", "stores", "cache"):
        (tmp_path / sub).mkdir()
    return NS(beam=beam, group=group, pilot=beam.pilot, recorder=recorder, bounds=bounds)


@pytest.mark.parametrize("kind", ["beam", "group", "pilot"])
@pytest.mark.parametrize("change", ["input", "text", "model", "provider", "level", "prompt", "legacy", "newer"])
def test_store_resume(scripts, tmp_path, monkeypatch, kind, change):
    p = scripts.pilot
    config = NS(model="writer-A", base_url="https://first.invalid")
    client = p.CachedModel(NS(config=config), tmp_path / "replies.jsonl")
    monkeypatch.setattr("kazma_core.model_registry.get_model_registry", lambda: NS(get_client=lambda: client))
    messages = [dict(role="user", author="A", content=s) for s in ("I live in Paris.", "الحين ساكن في روما.")]
    deep = AsyncMock(return_value=True)
    monkeypatch.setattr("kazma_core.memory.worker_bootstrap._handle_micro_consolidation", deep)
    monkeypatch.setattr(p, "store_counts", lambda *_: {})
    monkeypatch.setattr(scripts.group, "facts_by_member", lambda *_: {})

    def seed(rows, db, ops):
        db.touch()
        ops.touch()
        if kind == "pilot":
            return [e["row"] for e in p.bench.history_rows(rows)]

    for module in (p, scripts.beam, scripts.group):
        monkeypatch.setattr(module, "_seed", seed)
        monkeypatch.setattr(module, "_quick_pass", lambda *_: None, raising=False)

    def run(limit=None):
        if kind == "beam":
            conv = dict(conversation_id="c", chat=[messages])
            return asyncio.run(scripts.beam.write_conversation(conv, "100K", tmp_path, client.spend,
                                                               rounds_limit=limit))
        if kind == "group":
            return asyncio.run(scripts.group.write_channel("c", messages, "c", {"A": "gmb_a"}, tmp_path,
                                                           client.spend, rounds_limit=limit))
        item = dict(question_id="c", haystack_sessions=[messages[:limit]], haystack_session_ids=["s"],
                    haystack_dates=["2023/05/14 (Sun) 09:00"])
        return asyncio.run(p._extract([item], tmp_path, client, workers=1))["c"]

    assert run(1) == run(1) and deep.await_count == 1
    done = next((tmp_path / "done").glob("*.json"))
    if change == "legacy":
        done.write_text('{"rounds":1,"written_with":{}}', encoding="utf-8")
        assert p.check_store(done, [])[0]["rounds"] == 1  # a replayed store is read, never written on
    if change == "text":
        messages[0]["content"] = "I live in Rome."
    if change == "prompt":
        monkeypatch.setattr("kazma_core.memory.belief_extractor._EXTRACT_SYSTEM", "other")
    config.model = "writer-B" if change == "model" else config.model
    config.base_url = "https://other.invalid" if change == "provider" else config.base_url
    if change == "newer":
        from kazma_core.call_bounds import BOUNDS
        from kazma_core.memory import dual_write
        row, config.timeout = dual_write.episode_row, 90
        monkeypatch.setattr(dual_write, "episode_row", lambda **kw: {**row(**kw), "new_field": 1})
        monkeypatch.setitem(BOUNDS, "deep_pass", NS(**vars(BOUNDS["deep_pass"]), new_field=1))
        assert run(1) and deep.await_count == 1
        return
    old = done.read_bytes()
    with p.deep_pass_bound(level="high" if change == "level" else None), pytest.raises(p.StoreMismatch):
        run(None if change == "input" else 1)
    assert done.read_bytes() == old and deep.await_count == 1
    if change == "prompt":
        with pytest.raises(p.StoreMismatch, match=r"marks \(count, input_sha256\)"):
            p.check_store(done, [])
    if change == "input" and kind != "pilot":
        legacy = tmp_path / "written" / "done" / (done.name if kind == "beam" else "domain.json")
        legacy.parent.mkdir(parents=True)
        legacy.write_bytes(b"{}")

        def summaries():
            if kind == "beam":
                asyncio.run(scripts.beam.write_rest(dict(conversation_id="c", chat=[messages]), "100K", tmp_path, "m"))
            else:
                scripts.group.write_domain(tmp_path, {"c": messages}, 0, "m")

        with pytest.raises(p.StoreMismatch, match="input"):
            summaries()
        messages.pop()
        with pytest.raises(p.StoreMismatch, match="writer mark is missing"):
            summaries()
        assert legacy.read_bytes() == b"{}"


@pytest.mark.parametrize("change", ["model", "provider", "level", "dataset", "legacy"])
def test_record_resume(scripts, tmp_path, monkeypatch, change):
    from kazma_core.memory.benchmark import StaleRecordingError

    client = NS(model="writer-A", chat=AsyncMock(return_value=NS(content="writer A answer")))
    registry = NS(get_client=lambda: client)
    monkeypatch.setattr("kazma_core.model_registry.get_model_registry", lambda: registry)
    data = dict(version=1, turns=[dict(id="x", user="I live in Paris.")])
    out = tmp_path / "record.json"
    first = scripts.recorder.record_to(out, limit=1, dataset=data, askings=1)
    more = dict(version=1, turns=[dict(data["turns"][0], facts=[["user", "is", "x"]]), dict(id="y", user="I like tea.")])
    assert scripts.recorder.record_to(out, limit=0, dataset=more, askings=1)["calls"] == first["calls"]
    if change == "model":
        client.model = "writer-B"
    if change == "provider":
        registry._active_provider = "other"
    if change == "dataset":
        data["turns"][0]["user"] = "الحين ساكن في روما."
    if change == "legacy":
        first.pop("calls", None)
        out.write_text(json.dumps(first), encoding="utf-8")
    old = out.read_bytes()
    with scripts.pilot.deep_pass_bound(level="high" if change == "level" else None), pytest.raises(
            StaleRecordingError, match="writer-A.*writer-B" if change == "model" else "new file"):
        scripts.recorder.record_to(out, limit=0, dataset=data, askings=1)
    assert out.read_bytes() == old and client.chat.await_count == 1
    if change != "legacy":
        assert first["calls"][0]["model"] == "writer-A" and first["calls"][0]["provider"] == "unknown"


def test_named_provider(scripts, monkeypatch):
    monkeypatch.setattr(scripts.pilot.bench, "open_endpoint", lambda **kw: NS(
        model="m", base_url="", key="", auth_header="", project_id="", location=""))
    monkeypatch.setattr("longmemeval_turn.reader_client", lambda **kw: NS())
    assert scripts.recorder._named_model("vertex-key", "m")._active_provider == "vertex-key"


@pytest.mark.parametrize("failure", ["spend", "empty", "judge"])
def test_bounds_retry(scripts, tmp_path, monkeypatch, failure):
    lme = scripts.pilot.bench
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")
    item = dict(question_date="today", question="Who?", question_type="plain", answer="Salim")
    blocks = {"today": {"q": "تصحيح، سالم مو علي"}, "fit": {"q": "Correction, it was Salim"}}
    chat = Mock(model="m")
    monkeypatch.setattr(lme, "Chat", lambda **kw: chat)
    legacy = tmp_path / "cache" / "bounds-answers-m.json"
    legacy.write_bytes(b'{"old":{"hypothesis":""}}')

    def ask(prompt, *, max_tokens):
        if max_tokens == 800 and failure in ("judge", None):
            return "Salim", {}
        return ("yes" if not failure else ""), ({"error": "spend_limit"} if failure == "spend" else {})

    chat.ask.side_effect = ask

    def run():
        return scripts.bounds._answer(lme, tmp_path, {"q": item}, blocks, "m")

    partial = run()
    failure = None
    full = run()
    assert len(full["variants"]) == 2 and all(row["answered"] == 1 for row in full["variants"].values())
    assert partial["incomplete"] and "answered" not in str(partial["variants"])
    assert run()["variants"] == full["variants"] and chat.ask.call_count == 6
    assert legacy.read_bytes() == b'{"old":{"hypothesis":""}}'
    item["question"] = "Who was it?"
    assert run()["variants"] == full["variants"] and chat.ask.call_count == 10


def test_bounds_cap(scripts, monkeypatch):
    monkeypatch.setitem(sys.modules, "longmemeval_bench", scripts.pilot.bench)
    assert scripts.bounds._load_lme().SPEND is scripts.bounds._load_lme().SPEND


def test_incomplete(scripts, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(scripts.bounds, "_load_lme", lambda: NS(open_spend_cap=lambda *_: True))
    monkeypatch.setattr(scripts.bounds, "_cmd_longmemeval", lambda *a, **kw: {
        "variants": {}, "answers": {"incomplete": 1}})
    assert scripts.bounds.main(["longmemeval", "--data", str(tmp_path), "--answer", "m", "--stop-usd", "1"])
    assert "incomplete" in capsys.readouterr().err
