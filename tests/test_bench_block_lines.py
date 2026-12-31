"""What the recall block keeps of what recall returned (a model consult's
step 0, 2026-12), in the benchmark harnesses.

Until 2026-12-10 the LongMemEval harness counted the memories recall
returned ("shown") and called every answer session among them shown. A full
block leaves a line out (``format_recall_block`` ends a section at the first
line that does not fit), so on a full block that count overstated what the
reader was shown, and no run said whether an answer the block cut sat in a
weak ("possibly related") line or a strong one.

* The renderer identifies kept lines independently of citations and
  memory_read instructions in English and Arabic.
  Controls: a block that keeps every line keeps every id; an id written in a
  memory's text is not a line.
* An answer the block cut is told by the line its memory had: strong or
  weak, cut short or left out; spread over memories when none holds it.
* LongMemEval's ``ask``/``block_lines`` and MemoryAgentBench's
  ``block_lines`` count through the same reading.
* A turn run's cache gives each turn's tools beside the verdicts; a cache of
  another run is refused. A turn keeps each call's arguments in its cache.
* A review that read the report split's results is logged as a look, by the
  report files it read; a dev file is refused (the control).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
FILLER = "We talked about the garden, the weather and the week ahead. "
FILLER_AR = "تكلمنا عن الحديقة والطقس والأسبوع القادم. "
#: Each planted memory read whole (its line is cut): id -> text.
WHOLE: dict[str, str] = {}


@pytest.fixture(scope="module")
def lme():
    sys.path.insert(0, str(REPO / "scripts"))
    try:
        import longmemeval_bench
        import memoryagentbench_bench
    finally:
        sys.path.pop(0)
    return longmemeval_bench, memoryagentbench_bench


def _hit(n: int, *, weak: bool = False, answer: str = "", arabic: bool = False):
    from kazma_core.memory.recall import RecallHit, _shown

    filler = FILLER_AR if arabic else FILLER
    question = (f"سؤال {n} عن رحلتي " if arabic else f"Question {n} about my trip ") + filler * 3
    reply = ("جواب " if arabic else "Answer ") + filler * (10 if arabic else 6) + (f" {answer}" if answer else "")
    meta = _shown(question, reply, "")
    if weak:
        meta["strength"] = "weak"
    hit = RecallHit(id=f"e_{n:08x}aa", content=question[:400], score=1.0 - n * 0.05, metadata=meta)
    WHOLE[hit.id] = f"{question} {reply}"
    return hit


def _result(hits):
    from kazma_core.memory.recall import RecallResult

    return RecallResult(beliefs=[], episodes=hits)


def _block(result, max_tokens: int = 1500) -> str:
    from kazma_core.memory.recall import format_recall_block

    return format_recall_block(result, max_tokens=max_tokens)


@pytest.mark.parametrize(("trip", "digest"), [
    ("I went to France", "2d2e760cf853e6bf34faac6df4053e3c42ae30a2600e3006034e566d7fa79b4b"),
    ("سافرت من الكويت", "f37d8454a5be6739107a2164cee4b3b0aae440c84b2e8d15837284df5376f4f4")])
def test_citations_are_not_history(lme, trip, digest, monkeypatch):
    from kazma_core.memory.recall import RecallHit, RecallResult, format_recall_block

    bench, _ = lme
    fact = RecallHit("b1", trip, 1, "belief", metadata={
        "before": "old", "before_id": "b0", "stated_in": "e_demo0", "before_in": "e_old"})
    hits = [RecallHit(f"e_{i}", trip + " " + "garden " * 83, 1) for i in range(4)]
    hits.append(RecallHit("e_demo0", "NEED999 " + "garden " * 83, 1, metadata={"joined": ["e_old"]}))
    result = RecallResult([fact], hits)
    block = _block(result, 850)
    assert "(memory e_demo0)" in block and "NEED999" not in block
    assert hashlib.sha256(block.encode()).hexdigest() == digest
    assert "e_demo0" not in bench.kept_ids(result, block)
    trace = bench.reader_trace(result, block)
    assert trace["only_cited"] == ["e_demo0", "e_old"]
    assert trace["fact_sources"]["b1"] == {"before_id": "b0", "stated_in": "e_demo0", "before_in": "e_old"}
    assert "e_demo0" not in trace["spans"]
    back = {"e_demo0": {"session": "s0", "row": {"user_text": "NEED999", "assistant_text": ""}}}
    monkeypatch.setattr(bench, "recall_on", lambda *_: (result, block, back, trace))
    row = bench.block_lines({**_lme_item(trip), "answer": "NEED999"}, [])
    assert row["every_answer_session"] and not row["every_answer_session_kept"]
    assert row["cut"] == "strong_left_out" and row["reader"] == {"lines": 2, "joined": 0, "only_cited": 2}
    wide = _block(result, 8000)
    assert "NEED999" in wide and "e_demo0" in bench.kept_ids(result, wide)
    assert bench.reader_trace(result, wide)["only_cited"] == []
    with pytest.raises(ValueError, match="different block"):
        bench.kept_ids(result, block)
    assert bench.reader_trace(result, format_recall_block(result, max_beliefs=0))["fact_sources"] == {}


def test_uncited_fact_source_is_neither_history_nor_citation(lme, monkeypatch):
    from kazma_core.memory.recall import RecallHit, RecallResult
    from kazma_core.memory.schema_v2 import ensure_primary_schema

    bench, _ = lme
    monkeypatch.setattr("kazma_core.memory.embedder.get_embedder", lambda: None)
    rows = bench.history_rows(_lme_item("I went to France"))
    source = rows[0]["row"]
    with closing(sqlite3.connect(":memory:")) as conn:
        ensure_primary_schema(conn)
        bench._seed_history(conn, rows)
        conn.execute("INSERT INTO beliefs (id, tenant_id, subject, predicate, object, source_session, source_turn, "
                     "predicate_type, valid_from, ingested_at) VALUES ('b', ?, 'user', 'visited', 'France', ?, ?, 'set', 1, 1)",
                     (bench.TENANT, source["session_id"], source["turn_number"]))
        ended = RecallHit("b", "visited France", 1, "belief", metadata={"until": "May", "before": "Rome", "stated_in": "e"})
        result = RecallResult([ended], [])
        trace = bench.reader_trace(result, _block(result), conn)
        assert trace["fact_sources"]["b"] == {"source_id": source["id"]}
        assert trace["line_ids"] == trace["only_cited"] == []


def test_retained_spans_follow_display_order_and_only_kept_joins(lme):
    from kazma_core.memory.recall import RecallHit, RecallResult, format_recall_block

    bench, _ = lme
    hits = [RecallHit("late", 'see (memory absent) memory_read("absent")', 1, metadata={"at": 3}),
            RecallHit("early", "صباح الخير -> then: hello", 1, metadata={"at": 1, "joined": ["next"]}),
            RecallHit("absent", "secret", 1, metadata={"joined": ["gone"]})]
    result = RecallResult([], hits, [RecallHit("week", "weekly", 1, "summary")], time_question=True)
    block = format_recall_block(result, max_episodes=2)
    assert bench.kept_ids(result, block) == ["late", "early"]
    trace = bench.reader_trace(result, block)
    assert trace["line_ids"] == ["early", "late"] and trace["joined_ids"] == ["next"]
    assert trace["returned_ids"] == ["late", "early", "next", "absent", "gone"]
    assert trace["only_cited"] == [] and trace["summary_sources"] == {"week": "not measured"}
    assert [block[a:b] for a, b in trace["spans"].values()] == [
        "- صباح الخير -> then: hello (memory early, next)",
        '- see (memory absent) memory_read("absent") (memory late)', "- weekly"]
    assert "hello" not in json.dumps(trace)
    rows = [{"row": {"id": i, "user_text": "hello"}, "session": "s"} for i in ("next", "absent")]
    ctx = {"kazma": block, "entries": {"kazma": rows}, "reader": trace}
    for target in ("next", "absent"):
        measured = bench.reader_stages(ctx, "hello", source=lambda e, t=target: e["row"]["id"] == t, sessions={"s"})
        stage = measured["stages"]["kazma"]
        assert stage["source_returned"] and stage["source_line_retained"] is (target == "next")
        assert stage["session_only_retained"] is (target == "absent")
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE memory_summary_sources(summary_id, episode_id)")
        conn.execute("INSERT INTO memory_summary_sources VALUES ('week', 'absent')")
        assert bench.reader_trace(result, block, conn)["summary_sources"] == {"week": ["absent"]}
    for quiet in (result, RecallResult([], []), RecallResult([], [RecallHit("blank", " ", 1)])):
        assert bench.kept_ids(quiet, _block(quiet, 1500 if quiet is not result else 1) or bench.NO_MEMORIES) == []


@pytest.mark.parametrize(("old", "new", "visit"), [
    ("Sunday", "Monday", "Alice visited."), ("الأحد", "الاثنين", "علياء مسافرة.")])
@pytest.mark.parametrize("dataset", ["locomo", "beam", "groupmembench", "memoryagentbench"])
def test_reader_stages(lme, monkeypatch, dataset, old, new, visit):
    import importlib

    bench, _ = lme
    monkeypatch.syspath_prepend(str(REPO / "scripts"))
    script = importlib.import_module(dataset + "_bench")
    entry = {"row": {"id": "e", "user_text": new, "assistant_text": "", "created_at": 0},
             "session": 1 if dataset == "beam" else "1", "dia_id": "D1:4", "ids": [4]}
    ctx = {"kazma": visit, "entries": {"kazma": [entry]}, "holding": True}
    if dataset == "locomo":
        question = {"evidence": ["D1:2"], "original": old, "audited": new, "changed": True}
        ctx["kazma"] += " " + new
    elif dataset == "beam":
        question = {"sources": [4], "gold": new}
    else:
        question = {"answer": new} if dataset == "groupmembench" else [new]

    def measure(question=question):
        row = script.row_proxies(question, ctx, *([{4: 1}] if dataset == "beam" else []))
        assert "stages" in row, row["proxies"]["kazma"]
        legacy = {key: row[key] for key in ("proxies", "kazma_answer_in_shown")}
        rates = bench.proxy_rates([legacy, row], ["kazma"])["kazma"]
        assert rates["stages"]["write_loss"] == {"n": 0, "rate": "not measured"}
        assert rates["stages"]["answer_in_text"]["n"] == int(isinstance(row["stages"]["kazma"]["answer_in_text"], bool))
        assert rates["answer_text"] == bench.proxy_rates([legacy], ["kazma"])["kazma"]["answer_text"]
        return row["stages"]["kazma"]

    stages = measure()
    assert stages["source_line_retained"] == "not measured"
    assert stages["answer_in_text"] is (dataset == "locomo")
    assert stages["answer_in_returned"] is True
    if dataset == "locomo":
        assert stages["session_only_returned"] and not stages["source_returned"]
        assert stages["old_value_in_text"] is False
        assert stages["old_value_in_returned"] is False
        ctx["kazma"] = old
        assert measure()["old_value_in_text"] and not measure()["answer_in_text"]
        assert measure()["source_returned_without_answer"] is measure()["source_returned"] is False
        entry["dia_id"], question["changed"] = "D1:2", False
        assert measure()["source_returned_without_answer"] and not measure()["session_only_returned"]
        assert measure(question | {"evidence": []})["source_returned"] == "not measured" and "old_value_in_text" not in measure()
    elif dataset == "beam":
        assert stages["source_returned_without_answer"] and not stages["session_only_returned"]
        ctx["kazma"] = new
        assert not measure()["source_returned_without_answer"]
        question["gold"] = "word " * 9
        assert measure()["source_returned_without_answer"] == measure(question | {"sources": []})["source_returned"] == (
            measure(question | {"sources": [4, 9]})["session_only_returned"]) == "not measured"
    else:
        unknown = measure({"answer": ""} if dataset == "groupmembench" else [""])["answer_in_text"]
        assert stages["session_only_returned"] == stages["source_returned"] == unknown == "not measured"
    assert all(stages[k] == "not measured" for k in ("write_loss", "rank_loss", "clipping_loss"))


def test_reader_details_survive_compaction_without_changing_verdicts(lme, monkeypatch):
    import importlib

    bench, _ = lme
    monkeypatch.syspath_prepend(str(REPO / "scripts"))
    row = dict(id="q", conv=1, category=1, ability="a", points=1, answer_audited=True, kazma_shown={},
               block_tokens=30, kazma=True, kazma_original=False, kazma_audited=True)
    extra = {"reader": {"line_ids": ["e1"]}, "stages": {"kazma": {"source_returned": False}}}
    for name in ("locomo", "beam", "groupmembench"):
        script = importlib.import_module(name + "_bench")
        options = {"judge2": False} if name == "beam" else {}
        before = script.compact(row, ("kazma",), **options)
        assert script.compact(row | extra, ("kazma",), **options) == before | extra
    for r in (row, row | extra):
        run = {"conditions": ["kazma"], "results": [r]}
        assert bench.unpack_answer_run(json.loads(bench.answer_run_text(run))) == run


# ── (a) the lines kept, by the ids in the block's text ─────────────────────


def test_the_lines_kept_are_read_from_the_blocks_ids(lme):
    bench, _mab = lme
    hits = [_hit(n) for n in range(8)]
    result = _result(hits)
    tight = _block(result, max_tokens=900)
    kept = bench.kept_ids(result, tight)
    # Recall returned eight; the block kept the first lines that fit.
    assert 0 < len(kept) < len(hits) and kept == [h.id for h in hits[: len(kept)]]
    # Control: a block with room for every line keeps every id.
    assert bench.kept_ids(result, _block(result, max_tokens=8000)) == [h.id for h in hits]


def test_an_id_in_a_memorys_text_is_not_a_line(lme):
    bench, _mab = lme
    hits = [_hit(n) for n in range(8)]
    left_out = hits[-1].id
    # The first memory's own words name the last one's id.
    hits[0].metadata["display"] = f"User: see {left_out} and {left_out}) / Assistant: ok"
    result = _result(hits)
    block = _block(result, max_tokens=900)
    assert left_out in block and left_out not in bench.kept_ids(result, block)


def test_an_arabic_cut_lines_id_is_read_from_its_arabic_note(lme):
    bench, _mab = lme
    hits = [_hit(n, arabic=True) for n in range(3)]
    result = _result(hits)
    block = _block(result)
    assert "يقرأ الذاكرة كاملة" in block
    assert bench.kept_ids(result, block) == [h.id for h in hits]


# ── (b) the line of each cut answer ────────────────────────────────────────


@pytest.mark.parametrize(("weak", "kind"), [(True, "weak_cut"), (False, "strong_cut")])
def test_a_cut_answer_in_a_kept_line_is_told_weak_or_strong(lme, weak, kind):
    bench, _mab = lme
    hits = [_hit(0), _hit(1, weak=weak, answer="The hotel was Al Bustan.")]
    hits.append(_hit(2))
    # The memory read whole holds the answer; its line is cut before it.
    whole = {h.id: WHOLE[h.id] for h in hits}
    result = _result(hits)
    block = _block(result)
    kept = bench.kept_ids(result, block)
    assert "Al Bustan" not in block and hits[1].id in kept
    holds = lambda h: "Al Bustan" in whole[h.id]  # noqa: E731
    assert bench.cut_line(result, kept, holds) == kind


@pytest.mark.parametrize(("weak", "kind"), [(True, "weak_left_out"), (False, "strong_left_out")])
def test_a_cut_answer_whose_line_was_left_out_is_told_so(lme, weak, kind):
    bench, _mab = lme
    hits = [_hit(n) for n in range(7)] + [_hit(7, weak=weak, answer="The hotel was Al Bustan.")]
    whole = {h.id: WHOLE[h.id] for h in hits}
    result = _result(hits)
    block = _block(result, max_tokens=900)
    kept = bench.kept_ids(result, block)
    assert hits[7].id not in kept
    assert bench.cut_line(result, kept, lambda h: "Al Bustan" in whole[h.id]) == kind


def test_a_strong_kept_line_outranks_a_weak_one_and_none_is_spread(lme):
    bench, _mab = lme
    hits = [_hit(0, weak=True), _hit(1), _hit(2)]
    result = _result(hits)
    kept = [h.id for h in hits]
    holders = {hits[0].id, hits[1].id}
    assert bench.cut_line(result, kept, lambda h: h.id in holders) == "strong_cut"
    assert bench.cut_line(result, kept, lambda h: h.id == hits[0].id) == "weak_cut"
    # No one memory holds the whole answer.
    assert bench.cut_line(result, kept, lambda h: False) == "spread"


def test_the_summary_counts_lines_kinds_and_wrong_answers(lme):
    bench, _mab = lme
    rows = [
        {"returned": 5, "kept": 5, "listing": False, "every_answer_session": True, "every_answer_session_kept": True,
         "answer_in_shown": True, "answer_in_block": True, "kazma": True},
        {"returned": 12, "kept": 7, "listing": True, "every_answer_session": True,
         "every_answer_session_kept": False, "answer_in_shown": True, "answer_in_block": False,
         "cut": "strong_left_out", "kazma": False},
        {"returned": 5, "kept": 5, "listing": False, "every_answer_session": None, "every_answer_session_kept": None,
         "answer_in_shown": True, "answer_in_block": False, "cut": "weak_cut", "kazma": True},
    ]
    out = bench.kept_summary(rows, verdict="kazma")
    overall = out["overall"]
    assert (overall["returned"], overall["kept"], overall["questions_with_a_line_left_out"]) == (22, 17, 1)
    assert (overall["every_answer_session"], overall["every_answer_session_kept"]) == (2, 1)
    assert overall["cut"]["all"] == 2 and overall["cut"]["weak_cut"] == 1 and overall["cut"]["strong_left_out"] == 1
    assert overall["cut_wrong"] == {**dict.fromkeys(bench.CUT_KINDS, 0), "strong_left_out": 1, "all": 1}
    assert out["lists"]["n"] == 1 and out["lists"]["kept"] == 7


# ── The harnesses count through it ─────────────────────────────────────────


def _lme_item(answer_text: str) -> dict:
    sessions, ids, dates = [], [], []
    others = ["How do I boil an egg?", "Recommend a film about space.", "What is the capital of Peru?"]
    for n, text in enumerate([answer_text, *others]):
        sessions.append([{"role": "user", "content": text, **({"has_answer": True} if n == 0 else {})},
                         {"role": "assistant", "content": "Noted, thanks for telling me."}])
        ids.append(f"s{n}")
        dates.append(f"2023/05/{10 + n:02d} (Wed) 09:{n:02d}")
    return {"question_id": "q1", "question_type": "single-session-user",
            "question": "Which degree did I graduate with?", "answer": "Business Administration",
            "question_date": "2023/06/01 (Thu) 10:00", "haystack_sessions": sessions,
            "haystack_session_ids": ids, "haystack_dates": dates, "answer_session_ids": ["s0"]}


def test_longmemeval_rows_say_the_lines_kept_and_the_cut_line(lme, monkeypatch, tmp_path):
    bench, _mab = lme
    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("kazma_core.memory.embedder.get_embedder", lambda: None)
    long = _lme_item("About my degree: " + "We also talked about the long drive to work that morning. " * 40
                     + "I graduated in Business Administration.")
    row = bench.block_lines(long, bench.history_rows(long))
    assert (row["returned"], row["kept"]) == (1, 1) and row["every_answer_session_kept"] is True
    assert row["answer_in_shown"] and row["answer_in_block"] is False and row["cut"] == "weak_cut"
    asked = bench.ask(long, bench.history_rows(long))
    assert asked["kept"] == 1 and asked["every_answer_session_kept"] is True
    assert asked["reader"] == row["reader"] == {"lines": 1, "joined": 0, "only_cited": 0}
    assert bench.kazma_history(long, bench.history_rows(long))[2]["reader"] == row["reader"]
    translations = {"questions": {"q1": {"question": "شنو شهادتي؟", "question_msa": "ما شهادتي؟"}}}
    parallel = bench.score_parallel(["q1"], {"q1": long}, translations, {}, {}, {}, lambda *_: asked)[0]
    for language in bench.PARALLEL_LANGS:
        assert parallel[f"{language}_reader"] == asked["reader"]
        assert parallel[f"{language}_evidence_turn"] == asked["evidence_turn"]
    # Control: a short answer is in the block, and no cut is named.
    short = bench.block_lines(*(lambda i: (i, bench.history_rows(i)))(
        _lme_item("I graduated with a degree in Business Administration last year.")))
    assert short["answer_in_block"] and "cut" not in short


def test_memoryagentbench_rows_say_the_lines_kept_and_the_cut_line(lme, monkeypatch, tmp_path):
    bench, mab = lme
    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("kazma_core.memory.embedder.get_embedder", lambda: None)
    from kazma_core.memory.schema_v2 import ensure_primary_schema

    long_part = "The harbour log for the spring season. " + FILLER * 60 + "The ship was named Dhow Star."
    inst = {"id": "t1", "set": "eventqa_65536", "context": long_part + "\n" + "Unrelated notes about bread.",
            "questions": ["What was the harbour log ship named?", "What was the bread note about?"],
            "answers": [["Dhow Star"], ["bread"]]}
    rows = mab.history_rows(inst)
    store = tmp_path / "t1.db"
    conn = sqlite3.connect(store)
    conn.row_factory = sqlite3.Row
    ensure_primary_schema(conn)
    bench._seed_history(conn, rows)
    conn.close()
    by_id = {e["row"]["id"]: e for e in rows}
    cut = mab.block_lines(inst, 0, store, by_id)
    assert cut["answer_chunk_returned"] and cut["answer_chunk_kept"] and cut["kept"] == cut["returned"]
    assert cut["answer_in_shown"] and cut["answer_in_block"] is False and cut["cut"] in ("weak_cut", "strong_cut")
    shown = mab.block_lines(inst, 1, store, by_id)
    assert shown["answer_in_block"] and "cut" not in shown


# ── (c) a turn run's tools, from its cache ─────────────────────────────────


def _turn_entry(tools: dict, verdict: str, calls: list | None = None) -> dict:
    usage = {"calls": 2, "tool_requests": sum(tools.values()), "tools": tools}
    if calls is not None:
        usage["tool_calls"] = calls
    return {"kazma_turn": {"reader_usage": usage, "judged": {"judge-a": {"verdict": verdict}}}}


def test_the_turn_tools_are_read_beside_the_verdicts(lme, tmp_path, monkeypatch):
    bench, _mab = lme
    monkeypatch.setattr(bench, "SPLIT", tmp_path / "split.json")
    bench.SPLIT.write_text('{"dev":["q1","q2","q3"],"report":["held"]}')
    cache = {"q1": _turn_entry({"memory_list": 1}, "no"),
             "q2": _turn_entry({"memory_search": 2}, "yes",
                               [{"tool": "memory_search", "arguments": {"query": "the secret words"}, "found": 0}]),
             "q3": _turn_entry({}, "yes")}
    rows = [{"id": "q1", "type": "multi-session", "kazma": True, "kazma_turn": False},
            {"id": "q2", "type": "temporal-reasoning", "kazma": False, "kazma_turn": True},
            {"id": "q3", "type": "multi-session", "kazma": True, "kazma_turn": True}]
    held = bench.turn_tools(cache, rows)
    assert held["lost"]["ids"] == ["q1"] and held["lost"]["tools"] == {"memory_list": 1}
    assert held["gained"]["ids"] == ["q2"] and held["both_right"]["no_tool"] == 1
    assert held["arguments_kept"] == 1
    # A call's kind is kept, never its words.
    assert "the secret words" not in json.dumps(held)
    assert held["results"][1]["calls"] == [{"tool": "memory_search", "arguments": ["query"], "characters": 0,
                                            "error": False, "refused": False, "matching_ids": None, "new_passages": None}]
    run = tmp_path / "answers.json"
    run.write_text(json.dumps({"split": "dev", "judge": "judge-a", "conditions": ["kazma", "kazma_turn"],
                               "results": rows}), encoding="utf-8")
    good = tmp_path / "cache.json"
    good.write_text(json.dumps(cache), encoding="utf-8")
    out = tmp_path / "tools.json"
    assert bench._cmd_turn_tools(run, good, out) == 0 and json.loads(out.read_text(encoding="utf-8"))["lost"]
    # Control: another run's cache (a verdict that differs) is refused.
    other = tmp_path / "other.json"
    other.write_text(json.dumps({**cache, "q1": _turn_entry({"memory_list": 1}, "yes")}), encoding="utf-8")
    assert bench._cmd_turn_tools(run, other, tmp_path / "no.json") == 2 and not (tmp_path / "no.json").exists()


# ── (d) a reading of the report split, logged as a look ────────────────────


def test_a_reading_of_the_report_split_is_logged_and_a_dev_file_refused(lme, monkeypatch, tmp_path):
    bench, _mab = lme
    looks = tmp_path / "report_looks.json"
    monkeypatch.setattr(bench, "LOOKS", looks)
    bench.log_reading("2026-12-06", "abc123", "an outside review read the per-question results",
                      ["answers_report_d1.json", "retrieval_report.json"])
    held = json.loads(looks.read_text(encoding="utf-8"))["looks"]
    assert held == [{"date": "2026-12-06", "reason": "an outside review read the per-question results",
                     "commit": "abc123", "command": "read answers_report_d1.json, retrieval_report.json"}]
    # Control: a dev file is no look at the report split; no reason, no log.
    with pytest.raises(SystemExit):
        bench.log_reading("2026-12-06", "abc123", "why", ["answers_dev_d1.json"])
    with pytest.raises(SystemExit):
        bench.log_reading("2026-12-06", "abc123", " ", ["answers_report_d1.json"])
    assert len(json.loads(looks.read_text(encoding="utf-8"))["looks"]) == 1
