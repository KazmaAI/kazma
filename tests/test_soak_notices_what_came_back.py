"""Fabricated rows and reads only. No soak processes, models or databases."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import memory_soak as memory  # noqa: E402
import spaces_soak as spaces  # noqa: E402

OLD, LIVE = "zqbcdfghjk", "zqklmnpqrs"


class _Rows(list):
    def fetchone(self):
        return self[0]


def _episode(eid, chat, question):
    return dict(id=eid, session_id=chat, user_text=question, assistant_text="", summary_text="",
                embedding=None, tier="active" if question else "forgotten")


@pytest.mark.parametrize("keep", [False, True], ids=["forget", "keep"])
@pytest.mark.parametrize("question", [f"I live in {OLD.capitalize()} now.", f"ساكن في {OLD} حاليا"])
@pytest.mark.parametrize("fault", ["clean", "duplicate", "recall", "lost", "missing", "dirty", "belief", "no result"])
def test_memory_evidence(tmp_path, monkeypatch, keep, question, fault):
    from kazma_core.memory.forget import question_sha

    other = f"Where did I park the {LIVE} bike?"
    turns = [("soak-a", 1, question), ("soak-b", 1, other)]
    ledger = [dict(session_key="soak-a", turn_number=0 if keep else 1,
                   question_sha="" if keep else question_sha(question))]
    tomb = _episode("old", "soak-a", "")
    rows = [tomb, _episode("live", "soak-b", other)]
    if fault == "duplicate":
        rows.append(_episode("copy", "soak-a", question))
    if fault == "dirty":
        tomb["embedding"] = b"x"
    if fault == "lost":
        rows.pop()
        ledger.append(dict(session_key="soak-b", turn_number=1, question_sha=question_sha(other)))

    def execute(sql, *args):
        if "integrity_check" in sql:
            return _Rows([("ok",)])
        if "memory_forgotten" in sql:
            return _Rows(ledger)
        if "FROM beliefs" in sql:
            return _Rows([dict(id="belief", object=OLD)] if fault == "belief" else [])
        assert "FROM episodes" in sql
        return rows

    db = SimpleNamespace(execute=execute, close=lambda: None)
    monkeypatch.setattr(memory, "sqlite3", SimpleNamespace(connect=lambda *_: db, Row=dict))
    monkeypatch.setattr(memory, "_settled_turns", lambda _: turns)
    expected = memory._Expected(saved={
        OLD: dict(chat="soak-a", turn=1, q=question, other="another wording"),
        LIVE: dict(chat="soak-b", turn=1, q=other),
    }, kept_out=["soak-a"] if keep else [], forgotten={} if keep else {"old": OLD})
    asked = {LIVE: fault != "missing"} | ({} if fault == "no result" else {OLD: fault == "recall"})
    problems = memory._check(tmp_path, asked, expected, 0)
    if fault == "clean":
        assert problems == []
    else:
        reason = {"duplicate": "active episode copy", "recall": "came back", "lost": "lost: soak-b",
                  "missing": "not found", "dirty": "keeps text or a vector", "belief": "active belief",
                  "no result": "not checked"}[fault]
        assert len(problems) == 1 and reason in problems[0], problems


@pytest.mark.parametrize("channel", ["episodes", "beliefs", "summaries"])
@pytest.mark.parametrize("wording", ["original", "other", "neither"])
def test_probes_after_restart(tmp_path, channel, wording):
    record = tmp_path / "expected.json"
    expected = memory._Expected()
    queries, seen = set(), []
    for n, (_, q, _) in enumerate(memory._TOPICS):
        token = OLD[:-1] + chr(97 + n)
        fill, other = dict(t=token, T=token.capitalize()), memory._OTHER[q]
        chat = f"soak-{n}"
        expected.saved[token] = dict(chat=chat, turn=1, q=q.format(**fill), other=other.format(**fill))
        if n % 2:
            expected.kept_out.append(chat)
        else:
            expected.forgotten[f"episode-{n}"] = token
        queries.update((q.format(**fill), other.format(**fill)))
    expected.saved[LIVE] = dict(chat="survivor", turn=1, q="live")
    expected.save(record)

    def recall(query, *, tenant_id, local_only):
        assert tenant_id == "default" and local_only
        seen.append(query)
        result = SimpleNamespace(episodes=[SimpleNamespace(content=LIVE)] if query == LIVE else [],
                                 beliefs=[], summaries=[], failed=False)
        for token, t in expected.saved.items():
            if query == t.get({"original": "q", "other": "other"}.get(wording, "")):
                getattr(result, channel).append(SimpleNamespace(content=token.upper()))
        return result

    found = memory._probe(memory._Expected.load(record), 0, recall, times := [])
    assert len(seen) == 2 * len(memory._TOPICS) + 1 and set(seen) == queries | {LIVE} and len(times) == 1
    assert found == {k: k == LIVE or wording != "neither" for k in expected.saved}
    many = memory._Expected({str(n): dict(chat="a", q="", other="") for n in range(300)}, kept_out=["a"])
    assert [len(many.probes(seed)) for seed in (5, 0)] == [100, 300]


@pytest.mark.parametrize("keep", [False, True])
def test_crash_then_restore(tmp_path, monkeypatch, keep):
    """Stop at the first accepted action. A fresh child sees an empty restored store."""
    from kazma_core import memory as core

    def ok(*args, **kwargs):
        return {"ok": True}

    record = tmp_path / "data-expected.json"
    memory._Expected().save(record)
    turn = dict(chat="soak-a", token=OLD, q=f"I live in {OLD}", other=f"My home is {OLD}", ts="", a="", live=False)
    rows = [_episode("e1", "soak-a", turn["q"])]
    db = SimpleNamespace(execute=lambda sql: rows, close=ok)
    monkeypatch.setattr(memory, "sqlite3", SimpleNamespace(connect=lambda *_: db, Row=dict))
    monkeypatch.setattr(memory, "os", SimpleNamespace(environ={"KAZMA_DATA_DIR": f"{tmp_path}/data"}, _exit=sys.exit))
    monkeypatch.setattr(memory, "peak_rss_bytes", lambda: 0)
    for name in ("embedder", "task_queue", "dual_write"):
        monkeypatch.setattr(core, name, SimpleNamespace(), raising=False)
    monkeypatch.setattr(core, "turn_reconcile", SimpleNamespace(run_turn_reconcile_pass=ok), raising=False)
    monkeypatch.setattr(core, "forget", SimpleNamespace(converge=ok, forget_episode=ok, set_chat_remembered=ok,
                                                       forget_chat=ok), raising=False)
    store = SimpleNamespace(get=lambda _: None, put=ok, close=ok)
    restored = []
    for module, attrs in {
        "kazma_core.paths": dict(primary_memory_db=ok, memory_ops_db=ok),
        "kazma_ui.session_manager": dict(ChatSession=ok, SessionManager=lambda **kw: store),
        "kazma_core.memory.schema_v2": dict(ensure_ops_schema=ok, ensure_primary_schema=ok),
        "kazma_core.memory.belief_extractor": dict(extract_and_apply_beliefs_sync=ok),
        "kazma_core.memory.macro_sleep": dict(run_macro_sleep=ok),
        "kazma_core.memory.backup": dict(perform_native_backups=ok,
                                         restore_memory_backup=lambda p: restored.append(p) or {}),
        "kazma_core.memory.recall": dict(recall=lambda q, **kw: SimpleNamespace(
            failed=False, episodes=[SimpleNamespace(content=OLD)] if q == turn["other"] else [],
            beliefs=[], summaries=[])),
    }.items():
        monkeypatch.setitem(sys.modules, module, SimpleNamespace(**attrs))

    plan = dict(cycle=1, seed=0, chats=[dict(id="soak-a", turns=[turn])], forgets=0 if keep else 1,
                keep_out="soak-a" if keep else None, crash_at="keep_out" if keep else "forget")
    with pytest.raises(SystemExit, match=str(memory._KILLED)):
        memory._child(plan)
    rows.clear()
    result = memory._child(dict(cycle=2, seed=0, chats=[], forgets=0, restore="backup"))
    assert restored == [Path("backup")] and result["found"] == {OLD: True}
    saved = memory._Expected.load(record)
    assert (saved.kept_out, saved.forgotten) == ((["soak-a"], {}) if keep else ([], {"e1": OLD}))
    assert saved.saved[OLD]["q"] == turn["q"]


@pytest.mark.parametrize("leak", [False, True])
def test_last_restart(tmp_path, monkeypatch, leak, capsys):
    def run(cmd, **kw):
        plan = json.loads(Path(cmd[-1]).read_text(encoding="utf-8"))
        path = memory._record_of(data := Path(kw["env"]["KAZMA_DATA_DIR"]))
        assert path.parent == tmp_path and path.parent != data and str(path) not in plan.values()
        if plan["cycle"] == 1:
            assert memory._Expected.load(path).kept_out == ["earlier run"]
            turn = dict(chat="soak-a", turn=1, q=OLD, other=f"Where is {OLD}?")
            memory._Expected(saved={OLD: turn}, forgotten={"old": OLD}).save(path)
            return SimpleNamespace(returncode=memory._KILLED)
        assert plan["cycle"] == 2
        result = json.dumps(dict(found={OLD: leak}, recall_ms=[1, 2]))
        return SimpleNamespace(returncode=0, stdout="SOAK-RESULT " + result)

    def execute(sql):
        return _Rows([("ok",)]) if "integrity_check" in sql else []

    db = SimpleNamespace(execute=execute, close=lambda: None)
    monkeypatch.setattr(memory, "sqlite3", SimpleNamespace(connect=lambda *_: db, Row=dict))
    monkeypatch.setattr(memory, "subprocess", SimpleNamespace(run=run))
    monkeypatch.setattr(memory, "os", SimpleNamespace(environ={}))
    monkeypatch.setattr(memory, "_scratch", lambda _: tmp_path)
    monkeypatch.setattr(memory, "_held", lambda _: {})
    (tmp_path / "data" / "used before").mkdir(parents=True)
    memory._Expected(kept_out=["earlier run"]).save(tmp_path / "data-expected.json")
    assert memory._main(["--max-cycles", "1"]) == int(leak)
    assert json.loads(capsys.readouterr().out)["violations"] == ([f"final: recall: {OLD} came back"] if leak else [])


@pytest.mark.parametrize("stored,shown", [(False, False), (False, True), (True, False), (True, True)])
def test_chat_echo(tmp_path, monkeypatch, stored, shown):
    ledger = spaces.Ledger(path=tmp_path / "unused", run="abcdef", spaces={"a": {"index": 0, "members": ["p"]}})
    mark = ledger.mark("a", "memory", 0, 1)
    ledger.note(mark, space="a", domain="memory", cycle=0, by="p", lang="ar")
    text = f"أنا ساكن في مدينة الكويت {mark}"
    check = spaces.Check(stage="after_restart")
    for store, table in [("chat_sessions.db", "sessions"), ("memory_state.db", "episodes"),
                         ("other.db", "beliefs"), ("memory_state.db", "beliefs")]:
        if store == "memory_state.db" and table == "beliefs" and not stored:
            continue
        spaces._judge_row(check, ledger, store=store, table=table, rule="row", how="tenant_id",
                          space="a", row={"object": text})
    reads = {"GET /api/chat/sessions/{id}/messages": text, "tool:memory_list_beliefs": text if shown else ""}
    for domain, store, table in [("chat", "chat_sessions.db", "sessions"), ("scheduled", "cron.db", "cron_jobs"),
                                 ("knowledge", "knowledge.db", "knowledge_chunks"),
                                 ("document", "documents.db", "documents")]:
        other = ledger.mark("a", domain, 0, 1)
        ledger.note(other, space="a", domain=domain, cycle=0, by="p", lang="en")
        spaces._judge_row(check, ledger, store=store, table=table, rule="row", how="tenant_id",
                          space="a", row={"text": other})
        reads[spaces._SHOWN_BY[domain][-1]] = other + " " + text
    monkeypatch.setattr(spaces, "_read_space", lambda *a, **kw: reads)
    spaces._check_reads(check, None, ledger, range(1))
    spaces._check_kept(check, ledger, range(1))
    lost = {v["where"] for v in check.violations}
    assert lost == {where for where, ok in [("store", stored), ("reads", shown)] if not ok}
    for violation in check.violations:
        assert violation["mark"] == mark and violation["kind"] == spaces.LOST
        assert {"memory_state.db.beliefs", "tool:memory_list_beliefs"} & {violation.get("store"), violation.get("route")}
