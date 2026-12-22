"""Every pass and rebuild that writes memory, run after a forget (K050, 2026-12).

An install as an old one was left: a turn with a file in its two copies from
before turn ids, the facts each filed, and what the first memory system kept
of it. One copy is forgotten. Then every memory sweep of the 15-minute runner,
an embedding rebuild, the V1 backfill, a restored memory backup and a search
of past chats: nothing a reader can reach says the words again, in English
and in Arabic.
"""

from __future__ import annotations

import os
import shutil

import pytest
from kazma_core.memory import backfill_v2, forget
from kazma_core.memory import state_backend as sb

from tests._as_request import tests_own
from tests._memory_plant import open_mem
from tests.test_forget_v1_copies import MEMORIES
from tests.test_old_file_turn_copies import ANSWER, ASK, NEEDLE, TAIL, _alive, _att, _everywhere, _facts, _old_file_turn

BOTH = pytest.mark.parametrize("lang", ["en", "ar"])
#: Files that hold the words by design: the conversation itself (a forget is
#: of memory, §15 I), and a backup taken before the forget (the horizon). A
#: page SQLite freed in memory's own files is read by table, not by byte.
KEPT = ("chat_sessions.db", "before.bak", "v1.bak", "memory_state.db", "memory_ops.db")
#: The sweeps that write memory, by the runner's labels.
SWEEPS = ("forget convergence", "memory vector repair", "memory vector codes", "memory recovery",
          "retired knowledge promotions", "memory turn reconcile", "memory text fill", "memory old file copies",
          "memory old turn damage", "memory mirror sync", "memory graph sync", "memory topic summaries",
          "entity count repair")


@pytest.fixture()
def mem(tmp_path, monkeypatch):
    yield from open_mem(tmp_path, monkeypatch)


def _v1(mem, lang: str, when: float) -> None:
    import sqlite3

    from kazma_core.agent.attached_text import display_text, model_text

    shown, whole = display_text(ASK[lang], _att(lang)), model_text(ASK[lang], _att(lang))
    conn = sqlite3.connect(mem.dir / "memory.db")
    conn.executescript(MEMORIES)
    conn.executemany("INSERT INTO memories (id, content, timestamp, tenant_id) VALUES (?, ?, ?, 'default')", [
        ("turn", f"User: {shown}\nAssistant: {ANSWER[lang]}", int(when)), ("said", whole, int(when)),
        ("sure", f"Confirmed: {ANSWER[lang]}", int(when))])
    conn.commit()
    conn.close()


def _sweep() -> None:
    from kazma_core.memory import worker_bootstrap

    run = dict(worker_bootstrap._MAINTENANCE_SWEEPS)
    assert set(SWEEPS) <= set(run)
    for label in SWEEPS:
        run[label]()


def _files(mem) -> set[str]:
    return {p.name for p in mem.dir.rglob("*") if p.is_file() and not p.name.startswith(KEPT)
            and TAIL in p.read_bytes().lower()}


def _nothing(mem) -> None:
    assert (_alive(mem), _facts(mem), _everywhere(mem), _files(mem)) == (set(), [], set(), set())


@BOTH
@pytest.mark.parametrize("which", ["live", "copy"])
def test_no_pass_rebuild_or_restore_brings_a_forgotten_turn_back(mem, lang, which):
    from kazma_core.db.sqlite_snapshot import snapshot_copy
    from kazma_core.memory.backup import restore_memory_backup
    from kazma_core.memory.recall import recall
    from kazma_core.memory.reembed import rebuild_embeddings

    held = _old_file_turn(mem, lang)
    _v1(mem, lang, held["when"])
    shutil.copy(mem.dir / "memory.db", mem.dir / "v1.bak")
    backfill_v2.run_backfill(extract_beliefs=False)
    _sweep()  # as the install ran before the forget: the old copies are tied
    assert len(_alive(mem)) == 5
    snapshot_copy(mem.dir / "memory_state.db", mem.dir / "before.bak")

    assert forget.forget_episode(held[which], tenant_id="default")["ok"]
    _nothing(mem)
    _sweep()
    rebuild_embeddings()
    backfill_v2.run_backfill(extract_beliefs=False)
    _sweep()
    _nothing(mem)

    # An older copy of memory, and of the first system's file, put back.
    for p in mem.dir.glob("memory.db*"):
        p.unlink()
    shutil.copy(mem.dir / "v1.bak", mem.dir / "memory.db")
    restore_memory_backup(mem.dir / "before.bak")
    _sweep()
    backfill_v2.run_backfill(extract_beliefs=False)
    _nothing(mem)
    found = recall(f"{ASK[lang]} {NEEDLE}", limit=8, tenant_id="default", session_id="elsewhere")
    assert NEEDLE not in " ".join(str(h.content) for h in (*found.episodes, *found.beliefs))


@BOTH
def test_negative_control_the_paths_are_run_and_do_write(mem, lang):
    """With nothing forgotten, the same passes leave every copy where it is,
    and a restore brings back what an emptied database lost."""
    from kazma_core.db.sqlite_snapshot import snapshot_copy
    from kazma_core.memory.backup import restore_memory_backup

    held = _old_file_turn(mem, lang)
    _v1(mem, lang, held["when"])
    backfill_v2.run_backfill(extract_beliefs=False)
    _sweep()
    snapshot_copy(mem.dir / "memory_state.db", mem.dir / "before.bak")
    mem.db.execute("DELETE FROM episodes")
    mem.db.commit()
    assert _alive(mem) == set()
    restore_memory_backup(mem.dir / "before.bak")
    _sweep()
    assert len(_alive(mem)) == 5 and "memory.db" in _files(mem)


def _shared(backend, ids: list[str]) -> dict[str, str]:
    """What Postgres holds of these memories and facts."""
    with tests_own("as another install would read the shared copy"):
        conn = backend._connect()
        try:
            cur = conn.cursor()
            cur.execute("SELECT id, concat_ws(' ', user_text, assistant_text, metadata_json) FROM kazma_episodes "
                        "WHERE id = ANY(%s) UNION ALL SELECT id, concat_ws(' ', object, metadata_json) "
                        "FROM kazma_beliefs WHERE id = ANY(%s)", (ids, ids))
            return {str(r[0]): str(r[1]) for r in cur.fetchall()}
        finally:
            conn.close()


@pytest.mark.postgres
@BOTH
def test_the_postgres_copy_loses_the_turn_and_every_copy_of_it(mem, monkeypatch, lang):
    """The mirror held all five copies and both facts (control); the forget and the sync
    passes after it leave none of the words there."""
    dsn = os.environ.get("KAZMA_DATABASE_URL") or ""
    if not dsn:
        pytest.skip("no Postgres configured")
    backend = sb.PostgresStateBackend(dsn)
    if not backend.available:
        pytest.skip("Postgres not reachable")
    monkeypatch.setattr(sb, "get_state_backend", lambda: backend)
    monkeypatch.setattr(sb, "mirrors_to_postgres", lambda cfg=None: True)
    sb._last_sync.clear()
    ids: list[str] = []
    try:
        held = _old_file_turn(mem, lang)
        _v1(mem, lang, held["when"])
        backfill_v2.run_backfill(extract_beliefs=False)
        _sweep()
        ids = sorted(_alive(mem)) + [r[0] for r in mem.db.execute("SELECT id FROM beliefs")]
        assert len([t for t in _shared(backend, ids).values() if NEEDLE in t]) == 7

        assert forget.forget_episode(held["live"], tenant_id="default")["ok"]
        sb._last_sync.clear()
        _sweep()
        backfill_v2.run_backfill(extract_beliefs=False)
        sb._last_sync.clear()
        _sweep()
        assert [t for t in _shared(backend, ids).values() if NEEDLE in t] == []
    finally:
        with tests_own():
            conn = backend._connect()
            try:
                conn.execute("DELETE FROM kazma_episodes WHERE id = ANY(%s)", (ids,))
                conn.execute("DELETE FROM kazma_beliefs WHERE id = ANY(%s)", (ids,))
                conn.commit()
            finally:
                conn.close()
        backend.close()
        sb._last_sync.clear()
