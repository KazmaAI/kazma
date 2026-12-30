"""Exercise the command doors with invented membership and no real histories."""
from __future__ import annotations

import importlib
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
CASES = {
    "bench": ["retrieve --split report --limit 1", "kept --split report", "answer --split report --stop-usd 1",
              "answer --conditions kazma_turn --split dev --ids ids --limit 1 --stop-usd 1",
              "answer --split dev --blocks old=blocks --stop-usd 1", "answer --split dev --stop-usd 1",
              "reading-sheet --answers run --cache missing --out sheet", "judge --answers run --cache missing --judge x",
              "turn-tools --answers run --cache missing", "rejudge --answers run --cache missing --judge x",
              "model-read --answers run --labels missing", "noise run devrun --out output",
              "noise devrun run --out output", "judge --answers devrun --cache cached --judge x",
              "rejudge --answers devrun --cache cached --judge x", "turn-tools --answers devrun --cache cached",
              "reading-sheet --answers devrun --cache cached --out sheet", "model-read --answers devrun --labels cached",
              "kept --split dev --answers run", "kept --split dev --cache cached", "tag-judges --cache cached --judge x",
              "parallel", "translate", "reading-check", "reading-check --labels cached", "sample", "split", "size"],
    "facts_pilot": ["extract --base-url fake --questions report", "blocks --questions report", "pick",
                    "extract --base-url fake --label resumed --questions dev"],
    "written": ["--facts f --label l --questions report", "--facts f --label l --questions report --evidence out",
                "--facts f --label resumed --questions dev --evidence out"],
    "blocks": ["--split report --checkout old --out out --limit 1"],
    "replay": ["--map m --label l --questions dev --limit 1"],
}


@pytest.fixture
def fake(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    monkeypatch.chdir(tmp_path)
    import longmemeval_bench as b
    import longmemeval_blocks as blocks
    import longmemeval_facts_pilot as pilot
    import longmemeval_replay as replay

    for name in ("LOOKS", "SPLIT", "SAMPLE", "PARALLEL", "FIXTURES", "ANSWERS", "MODEL_READ", "TURN_TOOLS"):
        monkeypatch.setattr(b, name, tmp_path / name)
    monkeypatch.setattr(pilot, "PILOT", tmp_path / "ids")
    b.SPLIT.write_text('{"dev":["s","d"],"report":["r"]}')
    b.SAMPLE.write_text('{"ids":["s"]}')
    pilot.PILOT.write_text('{"split":"dev","ids":["d","r"]}')
    Path("run").write_text('{"split":"dev","results":[{"id":"r"}]}')
    Path("devrun").write_text('{"split":"dev","results":[{"id":"d"}]}')
    Path("blocks").write_text('{"split":"dev","blocks":{"s":"fake","r":"hidden"}}')
    Path("cached").write_text('{"r":{"kazma":{"hypothesis":"fake"}}}')
    monkeypatch.setattr(blocks, "use_checkout", lambda _: b)
    monkeypatch.setattr(b, "_limit_cpu_threads", lambda: None)
    monkeypatch.setattr(b, "_private_data_folder", lambda: None)
    monkeypatch.setattr(b, "open_spend_cap", lambda *_: True)
    early = Mock(side_effect=AssertionError("work before authorization"))
    for name in ("load", "load_m", "open_endpoint", "load_blocks", "CachedEmbedder", "_below_normal"):
        monkeypatch.setattr(b, name, early)
    monkeypatch.setattr(replay.mp, "Pool", early)
    monkeypatch.setattr("kazma_core.memory.embedder.get_embedder", early)
    return b, pilot, early


def _check_commands(folder):
    names = {p.stem.removeprefix("longmemeval_") for p in folder.glob("longmemeval_*.py")}
    assert names == set(CASES) | {"turn"}


def test_command_inventory(fake, tmp_path):
    _check_commands(SCRIPTS)
    # turn is a library invoked by answer --conditions kazma_turn.
    assert not hasattr(importlib.import_module("longmemeval_turn"), "main")
    for name in [*CASES, "turn", "unguarded"]:
        (tmp_path / f"longmemeval_{name}.py").write_text("def main(): load()")
    with pytest.raises(AssertionError, match="unguarded"):
        _check_commands(tmp_path)


@pytest.mark.parametrize("name", CASES)
def test_every_subcommand_has_a_case(fake, name, capsys):
    with pytest.raises(SystemExit):
        importlib.import_module(f"longmemeval_{name}").main(["?"])
    offered = capsys.readouterr().err.partition("choose from ")[2].strip(")\n").replace("'", "").split(", ")
    listed = {"log-reading", *(case.split()[0] for case in CASES[name])}
    assert (offered != [""]) == (name in {"bench", "facts_pilot"})
    assert set(offered) - {""} <= listed
    assert not {*offered, "peek"} <= listed


@pytest.mark.parametrize(("name", "case"), [(n, c) for n, cases in CASES.items() for c in cases])
def test_refused_before_load(fake, name, case, monkeypatch):
    b, pilot, early = fake
    monkeypatch.setattr(b, "_cache", early)
    cmd = case.split()[0]
    if "resumed" in case:
        pilot.PILOT.write_text('{"ids":["d"]}')
        for folder in (Path("cache/written/resumed"), pilot.work_folder(Path("."), "resumed")):
            (folder / "stores").mkdir(parents=True)
            (folder / "stores/r.db").touch()
    if name == "replay":
        Path("cache/facts-pilot/m/map").mkdir(parents=True)
        Path("cache/facts-pilot/m/map/r.json").write_text("{}")
    if cmd == "pick":
        b.SPLIT.write_text('{"dev":["s","r"],"report":["r"]}')
    if cmd == "parallel":
        b.PARALLEL.write_text(Path("run").read_text())
    if cmd in {"translate", "reading-check"}:
        Path("arabic").mkdir()
        Path("arabic/translations.json").write_text('{"questions":{"r":{}}}')
    if case == "answer --split dev --stop-usd 1":
        Path("cache").mkdir()
        Path("cache/answers-deepseek-flash-low.json").write_text(Path("cached").read_text())
    args = case.split()
    if cmd not in {"turn-tools", "noise", "rejudge", "model-read", "tag-judges"}:
        args += ["--data", "."]
    with pytest.raises(SystemExit, match="--look"):
        importlib.import_module(f"longmemeval_{name}").main(args)
    early.assert_not_called()
    assert not b.LOOKS.exists()


def test_pilot_output_membership(fake, monkeypatch):
    b, pilot, _ = fake
    folder = Path("cache/facts-pilot/fake/done")
    folder.mkdir(parents=True)
    (folder / "r.json").write_text('{"written_with": {}}')

    def load(_):
        assert json.loads(b.LOOKS.read_text())["looks"][0]["reason"] == "audit"
        return [{"question_id": "r", "question_type": "fake"}]

    monkeypatch.setattr(b, "load", load)
    monkeypatch.setattr(b, "kazma_history", lambda *_: ("", "", {}))
    monkeypatch.setattr(b, "history_rows", lambda _: [])
    monkeypatch.setattr(b, "shown_tokens", lambda _: 0)
    monkeypatch.setattr(pilot, "prompt_tag", lambda: "fake")
    monkeypatch.setattr(pilot, "_embedder", lambda *_: Mock())
    monkeypatch.setattr(pilot, "_recall_block", lambda *a, **kw: ("", {}))
    assert pilot.main("blocks --data . --questions report --look audit --stats stats".split()) == 0
    files = list(Path("cache").glob("blocks-*.json"))
    assert len(files) == 2
    for path in [*files, Path("stats")]:
        assert json.loads(path.read_text())["split"] == "report"


def test_membership_before_limit(fake):
    b, _, early = fake
    for split in ("sample", "dev"):
        assert b.authorize(split, None, "retrieve") == b.question_ids(split)
    assert json.loads(b._cache_text({"s": {}}, "sample"))["split"] == "sample"
    for value in ("other", ["d", "unknown"]):
        with pytest.raises(SystemExit, match="unknown"):
            b.authorize(value, "reason", "answer", limit=1)
    with pytest.raises(SystemExit, match="--look"):
        b.authorize(["d", "r"], "  ", "answer", limit=1)
    early.assert_not_called()
    assert not b.LOOKS.exists()
    assert b.authorize(["d", "r"], "audit", "answer", extra=["r"], limit=1) == ["d"]
    look, = json.loads(b.LOOKS.read_text())["looks"]
    assert set(look) == {"date", "command", "reason", "commit"}


def test_mixed_cache(fake):
    b, _, _ = fake
    path = Path("cached")
    path.write_text(json.dumps({"d": {"kazma": {"hypothesis": '": }'}}, "r": {}}))
    assert b.main("tag-judges --cache cached --judge x --look audit".split()) == 0
    assert json.loads(path.read_text())["split"] == "mixed"
    assert len(json.loads(b.LOOKS.read_text())["looks"]) == 1
