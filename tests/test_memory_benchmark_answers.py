"""Retrieving a source and showing its answer are independent measurements."""
from __future__ import annotations

import json
from contextlib import nullcontext
from datetime import UTC
from unittest.mock import Mock

import pytest

from kazma_core.memory import benchmark as bench, recall
from scripts import memory_bench as cli
from scripts import memory_product_measures as product
from scripts import memory_rerank_calibrate as calibration
from scripts import memory_threshold_sweep as sweep


def test_istanbul_month_and_week(monkeypatch):
    data = bench.load_dataset()
    memories = {s["id"]: s for s in data["summaries"] + data["rollups"]}
    refs = {t: t for s in data["summaries"] for t in s["sources"]}
    refs.update({s["id"]: s["id"] for s in data["facts"] + list(memories.values())})
    covers = bench._covers(data, refs)
    monkeypatch.setattr(bench, "_seeded_store", lambda d: nullcontext((None, refs, covers)))
    monkeypatch.setattr(bench, "SpeakerReplay", Mock())
    monkeypatch.setattr(bench, "ReplayReranker", Mock())
    questions = [q for q in data["questions"] + data["second"] if q["id"] in
                 {"q704", "q705", "q956", "h028", "h040"}]
    for key, expected in (("rm_2026-06", False), ("sw6", True)):
        hit = recall.RecallHit(key, memories[key]["text"], 1, "summary")
        monkeypatch.setattr(recall, "recall", lambda *a, h=hit, **kw: recall.RecallResult([], [], [h]))
        rows, times = bench._ask_questions(None, {}, covers, questions)
        assert len(rows) == 5 and all(r["hit"] and r["rr"] == r["precision"] == 1 for r in rows)
        assert all(r.get("answer_shown") is expected for r in rows), rows
        report = bench._summarise(rows, times)
        assert report["overall"]["answer_shown"] == sweep.measure(rows)["answer_shown"] == float(expected)
        assert bool(sweep.shown_answers({"main": rows})) is expected
        trace = [dict(kind="summary", scale="relevance", scores={key: 1}, today={key: 1})]
        monkeypatch.setattr(recall, "trace_evidence", lambda t=trace: nullcontext(t))
        assert calibration.collect(questions[:1], cli.RERANK_SCORES)[0][-1] is expected
        assert product.scores_by_language(None, {}, covers, questions)["ar"]["answer_shown"] == float(expected)
        if not expected:
            assert report["found_not_shown"]["q704"] == ["ديسمبر"]
            assert "ساحة تقسيم" in report["found_not_shown"]["q956"]


def test_rendered_once_after_cuts_and_joins(monkeypatch):
    render = Mock(wraps=recall.format_recall_block)
    monkeypatch.setattr(recall, "format_recall_block", render)
    q = next(q for q in bench.load_dataset()["questions"] if q["id"] == "q1108")
    hit = recall.RecallHit("p32#1", "Simple", 1, metadata={"joined": ["p32#2"]})
    monkeypatch.setattr(recall, "recall", lambda *a, **kw: recall.RecallResult([], [hit], speakers_note="- the first one\n"))
    for text, expected in (("Simple", False), ("Simple. Get her the first one", True),
                           ("Simple " + "x" * 10000 + " the first one", False)):
        hit.content = text
        row = bench._ask_questions(None, {}, {}, [q])[0][0]
        assert row["hit"] and row["answer_shown"] is expected
    assert render.call_count == 3


def test_answer_words_and_lock(monkeypatch, tmp_path):
    assert bench.words("١٤") not in bench.words("2014")
    assert bench.words("إِسطنبول") in bench.words("اسطنبول، ١٤")
    assert bench.words("Porto") not in bench.words("Portobello")
    q = next(q for q in bench.load_dataset()["questions"] if q["id"] == "q401")
    assert bench.missing_words(q, "Porto") and not bench.missing_words(q, "Braga")
    assert bench.missing_words(dict(q, text="Braga?"), "Braga")
    row = bench._score(q, {}, ["f25"], block="- Porto")
    report = bench._summarise([row, dict(row, hit=True, answer_shown=True),
                               {"category": "abstain", "hit": True}], [])
    scores = bench.gated_scores(report)
    assert bench.scale_scores(report)["overall.answer_shown"] == 0.5
    for name in ("overall", "update", "language.en"):
        assert scores[name + ".answer_shown"] == 0.5
    assert bench._summarise([bench._score(dict(q, id="s000"), {}, [])], [])["overall"]["answer_shown"] == "not measured"
    old = json.loads(cli.THRESHOLDS.read_text(encoding="utf-8"))
    monkeypatch.setattr(cli, "THRESHOLDS", tmp_path / "lock.json")
    old["scores"] = {**scores, "overall.answer_shown": 0.51, "overall.hit_rate": 0.9}
    cli.THRESHOLDS.write_text(json.dumps(old), encoding="utf-8")
    monkeypatch.setattr(bench, "run_benchmark", lambda **kw: report)
    assert cli._cmd_lock(False) == cli._cmd_lock(False, trade="other gain") == 1
    assert json.loads(cli.THRESHOLDS.read_text(encoding="utf-8")) == old


def test_every_marker_comes_from_an_answering_memory():
    data = bench.load_dataset()
    sources = {f"{s['id']}#{i}": [t["user"], t["assistant"], recall._said_on(bench.BASE_TIME + s["day"] * 86400, UTC)]
               for s in data["sessions"] for i, t in enumerate(s["turns"], 1)}
    sources.update({f["id"]: [f["object"], f["subject"]] for f in data["facts"]})
    for s in data["summaries"] + data["rollups"]:
        sources[s["id"]] = [v for k in s.get("sources", s.get("parts")) for v in sources[k]]
    questions = {q["id"]: q for q in data["questions"] + data["second"] if q["gold"]}

    def check(labels):
        assert labels.keys() == questions.keys()
        for key, q in questions.items():
            evidence = [bench.words(v) for g in q["gold"] for a in g.split("|") for v in sources[a]]
            assert len(labels[key]) >= len(q["gold"])
            for piece in labels[key]:
                for alt in piece.split("|"):
                    word = bench.words(alt)
                    assert word.strip() and word not in bench.words(q["text"]), (key, alt)
                    assert any(word in text for text in evidence), (key, alt)

    labels = bench.answer_words()
    check(labels)
    for bad in ({}, {**labels, "q704": ["ديسمبر|invented"]}):
        with pytest.raises(AssertionError):
            check(bad)
