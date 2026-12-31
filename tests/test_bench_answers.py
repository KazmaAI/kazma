"""Paid answer persistence with scripted readers and private stores."""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import DEFAULT, AsyncMock, Mock, patch

import pytest

from kazma_core.runtime_writer import lock_open_file
from kazma_core.security.child_env import tool_child_env
from tests.test_longmemeval_harness import _item, _Scripted, lme  # noqa: F401


def _child(path, prefix):
    program = """
import os, sys, time
from pathlib import Path
from unittest.mock import AsyncMock
import longmemeval_bench as b, longmemeval_turn as t
path, prefix = Path(sys.argv[1]), sys.argv[2]
if prefix == 'kill':
    def pause(src, dst):
        path.with_suffix('.ready').touch()
        time.sleep(20)
        raise TimeoutError
    os.replace = pause
b._turn_reader = lambda *_: (None, '')
b.history_rows = lambda _: []
t.tools_digest = lambda: 'digest'
t.run_turn = AsyncMock(return_value=t.TurnOutcome(text=prefix))
histories = {prefix + str(i): {'kazma': 'b'} for i in range(50)}
items = [dict(question_id=q, question='?', question_date='2023/06/01 (Thu) 10:00') for q in histories]
b._answer_turns(items, histories, {}, path, model='m', endpoint=None, reasoning='low')
"""
    # Kill the interpreter itself, not a Windows virtualenv launcher.
    env = tool_child_env({"PYTHONPATH": os.pathsep.join(sys.path)})
    return subprocess.Popen([sys._base_executable, "-c", program, str(path), prefix],
                            cwd=Path(__file__).resolve().parents[1] / "scripts", env=env)


@pytest.fixture
def child():
    started = []
    yield lambda *args: started.append(_child(*args)) or started[-1]
    for process in started:
        process.kill()
        process.wait(timeout=5)


def test_two_writers(tmp_path, child):
    path = tmp_path / "answers.json"
    assert [process.wait(timeout=20) for process in [child(path, name) for name in "ab"]] == [0, 0]
    rows = json.loads(path.read_bytes())
    assert len(rows) - 1 == 100
    assert all(rows[f"{s}{n}"]["kazma_turn"]["hypothesis"] == s for s in "ab" for n in range(50))


def test_killed_writer(tmp_path, child):
    path = tmp_path / "answers.json"
    path.write_bytes(b"{}")
    writer = child(path, "kill")
    for _ in range(500):
        if path.with_suffix(".ready").exists() or writer.poll() is not None:
            break
        time.sleep(0.02)
    assert path.read_bytes() == b"{}"
    with (tmp_path / "answers.json.lock").open("a+b") as handle, pytest.raises(OSError):
        lock_open_file(handle)
    writer.kill()
    writer.wait(timeout=5)
    assert child(path, "next").wait(timeout=20) == 0
    assert "next49" in json.loads(path.read_bytes())


@pytest.fixture
def turns(lme, tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import longmemeval_turn as turn

    monkeypatch.setattr(lme, "_turn_reader", lambda *_: (None, ""))
    monkeypatch.setattr(turn, "tools_digest", lambda: "digest")
    monkeypatch.setattr(turn, "run_turn", AsyncMock(return_value=turn.TurnOutcome(text="mine", usage={"calls": 1})))
    items = [_item(str(i), "single-session-user", "?", "May", []) for i in range(5)]
    path = tmp_path / "answers.json"
    return path, lambda cache: lme._answer_turns(items, {str(i): {"kazma": "b"} for i in range(5)}, cache,
                                                path, model="m", endpoint=None, reasoning="low")


def test_conflicts(lme, turns):
    import longmemeval_turn as turn

    path, run = turns
    with patch.object(turn, "TURN_VERSION", turn.TURN_VERSION - 1):
        old = lme.turn_identity(_item("4", "", "?", "", []), "b", model="m", reasoning="low",
                                system_prompt="", tools_sha="digest")
    local = {"3": {lme.TURN: {"tools_sha": "old", "hypothesis": "expired", "judged": {"old": {}}}}}
    other = {"hypothesis": "theirs", "reader_usage": {"calls": 7}, "judged": {"a": {"verdict": "yes"}}}
    path.write_text(json.dumps({"0": {lme.TURN: other, "full": {}}, "1": {lme.TURN: {"reader_error": 402}},
                                "3": local["3"], "4": {lme.TURN: dict(other, prompt_sha=lme._prompt_digest(old))}}))
    run(local)
    disk = lme._cache(path)
    assert disk["0"][lme.TURN] == other and "full" in disk["0"]
    assert disk["1"][lme.TURN]["hypothesis"] == disk["3"][lme.TURN]["hypothesis"] == "mine"
    assert "judged" not in disk["3"][lme.TURN]
    assert lme.run_usage(local, ["0"], (lme.TURN,), ())["calls"] == 1
    assert disk["4"][lme.TURN]["hypothesis"] == "mine"
    local = lme._cache(path)
    local["0"][lme.TURN]["verdict"] = "no"
    saved = lme.bench_answers.Answers(path, local, lme._cache_text)
    lme.tag_judges(local, "b", None)
    saved.save(final=True)
    kept = lme._cache(path)["0"][lme.TURN]
    assert set(kept["judged"]) == {"a", "b"} and "verdict" not in kept


OLD = {"hypothesis": "old", "prompt_sha": "p1"}
NEW = {"hypothesis": "new", "prompt_sha": "p2", "judged": {"m": "no"}}


@pytest.mark.parametrize("was,mine,disk,kept", [
    (None, NEW, dict(OLD, judged={"m": "yes"}, verdict="yes"), NEW),
    (None, dict(NEW, judge_error="late"), dict(OLD, verdict="yes"), dict(NEW, judge_error="late")),
    (None, {"reader_error": 402, "prompt_sha": "p2"}, OLD, OLD),
    (OLD, {}, dict(OLD, judged={"m": "yes"}), {}),
    (OLD, {}, NEW, NEW),
    (OLD, dict(OLD, judged={"b": "no"}), dict(OLD, judged={"a": "yes"}), dict(OLD, judged={"a": "yes", "b": "no"})),
])
def test_a_verdict_stays_with_its_answer(lme, was, mine, disk, kept):
    assert lme.bench_answers._merge(was, mine, disk, {"p1"}) == kept


def test_lock_timeout(turns, lme, monkeypatch, capsys):
    path, run = turns
    assert lme.bench_answers.LOCK_WAIT == 60
    monkeypatch.setattr(lme.bench_answers, "LOCK_WAIT", 0)
    with path.with_name(path.name + ".lock").open("a+b") as handle:
        lock_open_file(handle)
        with pytest.raises(SystemExit, match="answers.json.*pending"):
            run({})
    assert "answers.json" in capsys.readouterr().err
    pending, = path.parent.glob("answers.json.*.pending")
    assert len(lme._cache(pending)) == 5 and not path.exists()
    probes = {"stale": {"text": "expired"}, "ok": {"text": "old", "scored": True}}
    saved = lme.bench_answers.Answers(path, probes)
    path.write_text(json.dumps({**probes, "ok": {"text": "old", "scored": True, "verdict2": "yes"}}))
    del probes["stale"]
    with path.with_name(path.name + ".lock").open("a+b") as handle:
        lock_open_file(handle)
        saved.save()
    probes["ok"]["verdict"] = "no"
    with patch("os.replace", wraps=os.replace, side_effect=[PermissionError(), DEFAULT]):
        saved.save(("", "ok"))
    assert json.loads(path.read_bytes()) == {"ok": {"text": "old", "scored": True, "verdict": "no", "verdict2": "yes"}}


def test_damaged(lme, tmp_path, monkeypatch):
    path = tmp_path / "cache/answers-m-low.json"
    path.parent.mkdir()
    path.write_bytes(b"{")
    monkeypatch.setattr(lme, "open_spend_cap", lambda *_: True)
    monkeypatch.setattr(lme, "_private_data_folder", lambda: None)
    monkeypatch.setattr(lme, "_limit_cpu_threads", lambda: None)
    monkeypatch.setattr(lme, "open_endpoint", Mock())
    monkeypatch.setattr(lme, "load", lambda _: [{"question_id": lme.question_ids("sample")[0]}])
    reader = _Scripted([])
    monkeypatch.setattr(lme, "Chat", lambda **_: reader)
    with pytest.raises(SystemExit, match=path.name):
        lme._cmd_answer(tmp_path, 1, "m", "", 1)
    lme.open_endpoint.assert_not_called()
    assert not reader.asked and path.read_bytes() == b"{"


def test_replay_busy(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import longmemeval_replay as replay

    stage = tmp_path / "stage"
    stage.mkdir()
    first, second = tmp_path / "q.db", tmp_path / "q.ops.db"
    first.write_bytes(b"original")
    monkeypatch.setattr(replay.pilot, "store_counts", lambda _: {})
    with closing(sqlite3.connect(second, isolation_level=None)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE kept AS SELECT 42 AS value")
        for name in ("q.db", "q.ops.db"):
            for suffix in ("", "-wal"):
                (stage / (name + suffix)).write_bytes(Path(str(second) + suffix).read_bytes())
        monkeypatch.setattr(replay.pilot, "_seed", lambda *_: [])
        before = {p: p.read_bytes() for p in tmp_path.glob("q*")}
        with pytest.raises(OSError, match="q.ops.db.*open"):
            asyncio.run(replay._replay_into({"question_id": "q"}, {}, stage, {}))
        assert before == {p: p.read_bytes() for p in tmp_path.glob("q*")}
    asyncio.run(replay._replay_into({"question_id": "q"}, {}, stage, {}))
    for path in (first, second):
        with closing(sqlite3.connect(path)) as check:
            assert check.execute("SELECT value FROM kept").fetchone() == (42,)
