"""Synthetic English and Arabic measurements. No benchmark files or models."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest


@pytest.fixture
def bench(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import longmemeval_bench as b

    monkeypatch.setattr(b, "SPLIT", tmp_path / "split.json")
    b.SPLIT.write_text('{"dev":["a","b"],"report":[]}')
    return b


@pytest.mark.parametrize("missing", [dict(kazma_turn=False, kazma_turn_unasked=True), dict(kazma_turn=None), {}])
def test_unmatched(bench, missing):
    row = dict(id="a", kazma=True, kazma_turn_judge2=True, **missing)
    other = dict(row, kazma_turn=True, kazma_turn_unasked=False)
    for rows in ([row], [row, dict(other, id="b")]):
        run = dict(conditions=[bench.TURN], results=rows)
        noise = bench.noise(run, dict(run, results=[dict(other, id=r["id"]) for r in rows]))["conditions"][bench.TURN]
        tools = bench.turn_tools({}, rows)
        for result in (noise, tools, bench.pair_changes(rows, bench.TURN, "kazma"), bench.judges_agree(rows)):
            assert result["unmatched"] == 1 and result["questions"] == len(rows) - 1
            if len(rows) == 1:
                assert result["status"] == "nothing to compare"
    assert noise["flips"] == 0 and noise["a"] == noise["b"] == 1
    assert tools["lost"]["n"] == 0 and tools["overall"]["n"] == 1


def test_disagreements(bench):
    rows = [dict(id="a", kazma_turn=True, kazma_turn_judge2=False, extra=False, extra_judge2=True,
                 blank=None, blank_judge2=False)]
    assert {p["condition"] for p in bench.pick_model_read(rows)} == {"kazma_turn", "extra"}
    assert "nothing to compare" in str(bench.model_read_summary([dict(judge=True, judge2=False, read=None)]))


@pytest.mark.parametrize("answer,verdict", [("", "yes"), ("نعم", " "), ("yes", "yes and no")])
def test_unjudged(bench, answer, verdict):
    row = bench.condition_columns(dict(hypothesis=answer, judged={"j": dict(verdict=verdict)}), "x", "j", None)
    assert row.get("x_unasked")


def test_plain_run(bench, tmp_path, monkeypatch):
    import recall_block_bounds as bounds

    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")
    monkeypatch.setattr(bench, "Chat", Mock(return_value=None))
    cache = tmp_path / "cache"
    cache.mkdir()
    def run(words):
        entries = {hashlib.sha256(f"{q}\n{q}".encode()).hexdigest(): dict(hypothesis=q, verdict=v) for q, v in zip("ab", words)}
        (cache / "bounds-answers-fake.json").write_text(json.dumps(entries))
        result = bounds._answer(bench, tmp_path, {}, {"v": dict(a="a", b="b")}, "fake")
        assert set(result["new_calls"].values()) == {0}
        return result["variants"]["v"]
    assert run(["yes", "no"])["answered"] == 0.5
    assert run(["**yes**", "yesterday"])["right"] == ["a"]
    assert run(["Yes.", "yes and no"]) == {"answered": 1.0, "right": ["a"]}
    assert run(["Yes, it holds the answer", "No, it says 3"]) == {"answered": 0.5, "right": ["a"]}
    assert run(["", ""])["answered"] is None


@pytest.mark.parametrize("fault", ["blank", "cut", "number", "role", "length", "name", "words", "dropped"])
def test_translation(bench, fault):
    message = dict(role="user", content="Ali called 2 times", has_answer=True)
    oracle = {"a": dict(question="Did Ali call?", answer="2", haystack_session_ids=["s"],
                        haystack_sessions=[[message]])}
    text = {"number": "٣", "words": "مرتين", "blank": " ", "dropped": "استلمت"}.get(fault, "٢")
    question = dict(question="Did Bob call?" if fault == "name" else "اتصل علي؟", question_msa="هل اتصل علي؟", answer=text)
    translated = dict(message, content="اتصل علي " + text, role="assistant" if fault == "role" else "user")
    usage = {"cut_at_limit": int(fault == "cut")}
    held = {"questions": {}, "sessions": {}}
    chat = Mock()
    chat.ask.return_value = json.dumps(question), usage
    bench.translate_question("a", oracle, held, chat)
    chat.ask.return_value = json.dumps({"messages": [] if fault == "length" else [text]}), usage
    bench.translate_session("s", [message], held, chat)
    assert fault != "length" or not held["sessions"]
    if fault in ("cut", "blank"):
        assert not held["questions"] and not held["sessions"]
        assert bench.parallel_scope(["a"], oracle, held)["left_out"]
    old = dict(questions={"a": dict(question, **usage)}, sessions={"s": [] if fault == "length" else [translated]})
    scope = bench.parallel_scope(["a"], oracle, old)
    if fault in ("words", "dropped", "number", "name"):  # a paid reply that is whole is never asked again
        assert not bench.translate_question("a", oracle, old, None)
        assert not bench.translate_session("s", [message], old, None)
    if fault in ("words", "dropped"):
        assert scope["kept"] == ["a"] and scope["review"]["a"] == ["a number may stand in words"]
    else:
        assert not scope["kept"] and scope["left_out"][0]["why"]


def test_numbers_in_another_form_are_the_same(bench):
    for original, text in (("$1,500 at 7:30", "١٥٠٠ دولار الساعة ٧:٣٠"), ("1500", "١٬٥٠٠"), ("the 1st", "الأول")):
        flags, source = set(), dict(role="user", content=original)
        assert not bench._translation_issue(source, dict(source, content=text), flags)
        assert bool(flags) == (text == "الأول")


@pytest.mark.parametrize("text", ["I visited Paris twice.", "رحت البحرين مرتين."])
async def test_calls(bench, text):
    import longmemeval_turn as turn

    tools = turn.MemoryTools()
    tools.known = {"e_a"}
    result = json.dumps([dict(id="e_a", content=text), dict(id="fake", content=text)])
    tools.registry.execute = AsyncMock(side_effect=[dict(content="Search failed", is_error=True),
                                                   dict(content=result), dict(content=result)])
    for name in ("memory_search", "memory_search", "memory_search", "other"):
        await tools.execute(name, {"query": text})
    tools.calls.append(dict(tool="old", found=13, error=True))
    cache = {"a": {bench.TURN: dict(reader_usage=dict(tool_calls=tools.calls))}}
    out = bench.turn_tools(cache, [dict(id="a", kazma=True, kazma_turn=True)])
    failed, first, second, refused, old = out["results"][0]["calls"]
    assert failed.get("error") and refused["refused"] and out["version"] == 2
    assert failed["characters"] == old["characters"] == 13 and "found" not in old
    assert [c["matching_ids"] for c in (failed, first, second, refused, old)] == [0, 1, 1, 0, 0]
    assert [c["new_passages"] for c in (failed, first, second, refused, old)] == [0, 1, 0, 0, 0]
    assert text not in json.dumps(out, ensure_ascii=False)
