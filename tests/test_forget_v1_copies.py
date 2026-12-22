"""A forget takes what the first memory system kept of the turn (K050, 2026-12).

Before 2026-08 one turn was stored up to three times: as "User: ...
Assistant: ...", as the user's statement alone and as "Confirmed: <answer>".
The V1-to-V2 migration (``memory/backfill_v2.py``) carried each over as a
memory of a ``legacy-*`` chat, and turn reconcile later wrote the turn itself.
Forgetting the turn left the three copies where recall reads them, left the
words in ``memory.db`` and ``knowledge_graph.db``, and a second run of the
backfill put forgotten names back. ``memory/v1_copies.py`` closes each.
"""

from __future__ import annotations

import shutil
import sqlite3
import time
from types import SimpleNamespace

import pytest

from kazma_core.memory import backfill_v2, forget, v1_copies
from kazma_core.memory.dual_write import mirror_episode
from tests._memory_plant import open_mem

WHEN = time.time() - 120 * 86400

EN = SimpleNamespace(
    word="Zorblaxquint",
    question="Please remember that my badge at the harbour office is Zorblaxquint",
    answer="Noted: your badge at the harbour office is Zorblaxquint, and I will use it from now on when "
           "you ask me to fill in the visitor form for the harbour office or its car park."
           + " The form asks for the badge, the day and the plate of the car." * 8,
    other="Your badge changed last week, the harbour office told us about it in the morning.",
    lives="Lyon", note="The harbour office opens at nine in the morning",
)
AR = SimpleNamespace(
    word="زوربلاكس",
    question="تذكر من فضلك أن رقم بطاقتي في مكتب الميناء هو زوربلاكس",
    answer="تم الحفظ: رقم بطاقتك في مكتب الميناء هو زوربلاكس وسأستخدمه من الآن فصاعدا كلما طلبت مني "
           "تعبئة نموذج الزوار الخاص بمكتب الميناء أو موقف السيارات التابع له."
           + " يطلب النموذج رقم البطاقة واليوم ورقم لوحة السيارة." * 10,
    other="تغير رقم بطاقتك في الأسبوع الماضي وأخبرنا مكتب الميناء بذلك في الصباح.",
    lives="ليون", note="يفتح مكتب الميناء أبوابه في التاسعة صباحا",
)
BOTH = pytest.mark.parametrize("say", [pytest.param(EN, id="en"), pytest.param(AR, id="ar")])

MEMORIES = (
    "CREATE TABLE memories (id TEXT PRIMARY KEY, content TEXT NOT NULL, content_arabic TEXT, "
    "metadata TEXT DEFAULT '{}', timestamp INTEGER DEFAULT 0, source TEXT DEFAULT '', relevance REAL DEFAULT 1.0, "
    "embedding BLOB, tenant_id TEXT);"
    "CREATE VIRTUAL TABLE memories_fts USING fts5(memory_id, content, content_arabic);"
    "CREATE TRIGGER memories_ai AFTER INSERT ON memories BEGIN INSERT INTO memories_fts(memory_id, content, "
    "content_arabic) VALUES (new.id, new.content, COALESCE(new.content_arabic, '')); END;"
    "CREATE TRIGGER memories_ad AFTER DELETE ON memories BEGIN DELETE FROM memories_fts WHERE memory_id = old.id; END;"
)
GRAPH = (
    "CREATE TABLE kg_nodes (id TEXT PRIMARY KEY, entity_type TEXT NOT NULL, label TEXT NOT NULL DEFAULT '', "
    "content TEXT NOT NULL DEFAULT '', properties TEXT NOT NULL DEFAULT '{}', tenant_id TEXT, updated_at REAL NOT NULL);"
    "CREATE TABLE kg_edges (id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT NOT NULL, target_id TEXT NOT NULL, "
    "relation_type TEXT NOT NULL, properties TEXT NOT NULL DEFAULT '{}', tenant_id TEXT, created_at REAL NOT NULL, "
    "UNIQUE(source_id, target_id, relation_type));"
    "CREATE VIRTUAL TABLE kg_nodes_fts USING fts5(node_id UNINDEXED, label, content, entity_type);"
)


@pytest.fixture()
def mem(tmp_path, monkeypatch):
    yield from open_mem(tmp_path, monkeypatch)


def _clip(text: str, limit: int) -> str:
    """V1's cut (``memory/auto_store.py`` at 73a2e82b3)."""
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _forms(say, answer: str | None = None) -> dict[str, str]:
    answer = say.answer if answer is None else answer
    return {"turn": f"User: {_clip(say.question, 300)}\nAssistant: {_clip(answer, 300)}",
            "said": say.question, "confirmed": f"Confirmed: {_clip(answer, 600)}"}


def _v1_memories(mem, rows: dict[str, str], *, when: float = WHEN) -> None:
    conn = sqlite3.connect(mem.dir / "memory.db")
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'memories'").fetchone():
        conn.executescript(MEMORIES)
    conn.executemany("INSERT INTO memories (id, content, timestamp, source, tenant_id) "
                     "VALUES (?, ?, ?, 'auto_store', 'default')", [(i, t, int(when)) for i, t in rows.items()])
    conn.commit()
    conn.close()


def _v1_graph(mem, say) -> None:
    conn = sqlite3.connect(mem.dir / "knowledge_graph.db")
    conn.executescript(GRAPH)
    fact = f"My name is {say.word}"
    nodes = [("n1", "person", say.word, "", "{}"), ("n2", "place", say.lives, "", "{}"),
             ("c1", "memory_chunk", fact, fact, '{"subject": "user", "predicate": "name_is", "object": "%s"}' % say.word)]
    for node in nodes:
        conn.execute("INSERT INTO kg_nodes VALUES (?, ?, ?, ?, ?, 'default', ?)", (*node, WHEN))
        conn.execute("INSERT INTO kg_nodes_fts VALUES (?, ?, ?, ?)", (node[0], node[2], node[3], node[1]))
    conn.execute("INSERT INTO kg_edges VALUES (1, 'n1', 'n2', 'lives_in', '{}', 'default', ?)", (WHEN,))
    conn.commit()
    conn.close()


def _turn(say, *, session: str = "th1", turn: int = 1, answer: str | None = None, when: float = WHEN) -> str:
    return mirror_episode(session_id=session, turn_number=turn, user_text=say.question,
                          assistant_text=say.answer if answer is None else answer, source="turn_reconcile",
                          created_at=when, metadata={})


def _held(mem, word: str) -> list[str]:
    """The sessions of the memories recall can still read that say *word*."""
    return sorted(str(r[0]) for r in mem.db.execute(
        "SELECT session_id FROM episodes WHERE tier != 'forgotten' AND (instr(user_text, ?) OR "
        "instr(assistant_text, ?))", (word, word)))


def _v1_rows(mem, table: str = "memories", name: str = "memory.db") -> set[str]:
    conn = sqlite3.connect(mem.dir / name)
    try:
        return {str(r[0]) for r in conn.execute(f"SELECT id FROM {table}")}
    finally:
        conn.close()


def _in_file(mem, name: str, word: str) -> bool:
    """Whether *word* is anywhere in the V1 file, its log and index included
    (an FTS5 segment holds a word lower-cased and prefix-compressed: its tail)."""
    tail = word.lower().encode()[-8:]
    return any(tail in p.read_bytes().lower() for p in mem.dir.glob(name + "*"))


# ── A turn's V1 copies go with it ────────────────────────────────────────


@BOTH
def test_forgetting_a_turn_takes_its_v1_copies(mem, say):
    _v1_memories(mem, {**_forms(say), "note": say.note})
    backfill_v2.run_backfill(extract_beliefs=False)
    eid = _turn(say)
    assert _held(mem, say.word) == ["legacy-confirme", "legacy-said", "legacy-turn", "th1"]
    assert forget.forget_episode(eid, tenant_id="default")["ok"]
    assert _held(mem, say.word) == []
    assert _held(mem, say.note) == ["legacy-note"]
    assert _v1_rows(mem) == {"note"}
    assert not _in_file(mem, "memory.db", say.word)
    # Neither a second backfill nor the maintenance pass brings one back.
    backfill_v2.run_backfill(extract_beliefs=False)
    forget.converge()
    assert _held(mem, say.word) == []


@BOTH
def test_forgetting_the_chat_takes_them_too(mem, say):
    _v1_memories(mem, _forms(say))
    backfill_v2.run_backfill(extract_beliefs=False)
    _turn(say)
    assert forget.forget_chat("th1", tenant_id="default")["ok"]
    assert _held(mem, say.word) == [] and _v1_rows(mem) == set()


@BOTH
def test_a_v1_copy_forgotten_by_itself_takes_its_siblings(mem, say):
    """With no turn of its own in memory (its chat deleted long ago)."""
    _v1_memories(mem, _forms(say))
    backfill_v2.run_backfill(extract_beliefs=False)
    copy = mem.db.execute("SELECT id FROM episodes WHERE session_id = 'legacy-turn'").fetchone()[0]
    assert forget.forget_episode(copy, tenant_id="default")["ok"]
    assert _held(mem, say.word) == [] and _v1_rows(mem) == set()


@BOTH
def test_negative_control_another_occasion_stays(mem, say):
    """The same question with another answer is another turn's copy, and a
    copy another remembered turn repeats goes only with that turn."""
    _v1_memories(mem, {**_forms(say), "other": _forms(say, say.other)["turn"]})
    backfill_v2.run_backfill(extract_beliefs=False)
    first, second = _turn(say), _turn(say, session="th2", answer=say.other, when=WHEN + 9 * 86400)
    forget.forget_episode(first, tenant_id="default")
    # "said" is the second turn's question word for word: still held by it.
    assert _held(mem, say.word) == ["legacy-other", "legacy-said", "th2"]
    assert _v1_rows(mem) == {"other", "said"}
    forget.converge()
    assert _held(mem, say.word) == ["legacy-other", "legacy-said", "th2"]
    forget.forget_episode(second, tenant_id="default")
    assert _held(mem, say.word) == [] and _v1_rows(mem) == set()


def test_negative_control_another_space_keeps_its_own(mem):
    _v1_memories(mem, _forms(EN))
    backfill_v2.run_backfill(extract_beliefs=False)
    eid = mirror_episode(session_id="th9", turn_number=1, user_text=EN.question, assistant_text=EN.answer,
                         source="turn_reconcile", created_at=WHEN, metadata={}, tenant_id="other")
    forget.forget_episode(eid, tenant_id="other")
    assert _held(mem, EN.word) == ["legacy-confirme", "legacy-said", "legacy-turn"]
    assert _v1_rows(mem) == {"turn", "said", "confirmed"}


@pytest.mark.parametrize(("asked", "answer", "copy"), [
    ("So…", "Take your time, I am listening.", "So we moved to Dubai with Omar in March"),
    ("بس…", "خذ راحتك", "بس انتقلنا إلى دبي مع عمر في مارس"),
    ("So we moved to Dubai with Omar", "Lovely.", "So…"),
    ("history of Rome", "Yes, it began in 753 BC.", "User: hi\nAssistant: Yes"),
    ("هلا والله شلونك", "نعم بخير", "User: هلا\nAssistant: نعم"),
])
def test_negative_control_the_same_beginning_is_no_copy(mem, asked, answer, copy):
    """V1 cut long texts only, and marked each: a user's own "…", or a short
    message another one begins with, is a memory of its own."""
    _v1_memories(mem, {"own": copy})
    backfill_v2.run_backfill(extract_beliefs=False)
    eid = mirror_episode(session_id="th1", turn_number=1, user_text=asked, assistant_text=answer,
                         source="turn_reconcile", created_at=WHEN, metadata={})
    assert forget.forget_episode(eid, tenant_id="default")["ok"]
    forget.converge()
    assert mem.db.execute("SELECT user_text FROM episodes WHERE session_id = 'legacy-own' "
                          "AND tier != 'forgotten'").fetchall()
    assert _v1_rows(mem) == {"own"}


# ── What was forgotten before this, or comes back ────────────────────────


def _forget_as_before(monkeypatch, eid: str) -> None:
    """A forget of a turn as it ran before 2026-12-22: no V1 copy looked for."""
    with monkeypatch.context() as patch:
        patch.setattr(v1_copies, "forget_copies", lambda *a, **k: 0)
        patch.setattr(v1_copies, "scrub_files", lambda *a, **k: 0)
        assert forget.forget_episode(eid, tenant_id="default")["ok"]


@BOTH
def test_the_maintenance_pass_takes_the_copies_of_a_turn_forgotten_earlier(mem, say, monkeypatch):
    _v1_memories(mem, {**_forms(say), "note": say.note})
    backfill_v2.run_backfill(extract_beliefs=False)
    _forget_as_before(monkeypatch, _turn(say, when=WHEN + 40))
    assert _held(mem, say.word) == ["legacy-confirme", "legacy-said", "legacy-turn"]
    forget.converge()
    assert _held(mem, say.word) == [] and _v1_rows(mem) == {"note"}


@BOTH
def test_negative_control_the_pass_never_guesses(mem, say, monkeypatch):
    """The same question asked at another time may be another turn: left."""
    _v1_memories(mem, _forms(say))
    backfill_v2.run_backfill(extract_beliefs=False)
    _forget_as_before(monkeypatch, _turn(say, when=WHEN + 3 * 86400))
    forget.converge()
    assert _held(mem, say.word) == ["legacy-confirme", "legacy-said", "legacy-turn"]


@BOTH
def test_a_backfill_after_the_forget_brings_nothing_back(mem, say):
    """The V1 files were never migrated when the turn was forgotten; then an
    older copy of them is restored and migrated."""
    _v1_memories(mem, {**_forms(say), "note": say.note})
    shutil.copy(mem.dir / "memory.db", mem.dir / "older.bak")
    forget.forget_episode(_turn(say), tenant_id="default")
    assert _v1_rows(mem) == {"note"}
    for p in mem.dir.glob("memory.db*"):
        p.unlink()
    shutil.copy(mem.dir / "older.bak", mem.dir / "memory.db")
    backfill_v2.run_backfill(extract_beliefs=False)
    assert _held(mem, say.word) == []
    assert _held(mem, say.note) == ["legacy-note"]


@BOTH
def test_an_older_memory_database_put_back_forgets_them_again(mem, say):
    """A restored copy from before the turn itself was in memory holds the V1
    copies alone: each has its own journal entry."""
    _v1_memories(mem, _forms(say))
    backfill_v2.run_backfill(extract_beliefs=False)
    before = [tuple(r) for r in mem.db.execute("SELECT id, session_id, user_text, created_at FROM episodes")]
    forget.forget_episode(_turn(say), tenant_id="default")
    mem.db.execute("DELETE FROM episodes")
    mem.db.execute("DELETE FROM memory_forgotten")
    mem.db.execute("DELETE FROM memory_forget_applied")
    mem.db.executemany("INSERT INTO episodes (id, tenant_id, session_id, turn_number, user_text, tier, created_at, "
                       "metadata_json) VALUES (?, 'default', ?, 0, ?, 'episodic', ?, '{}')", before)
    mem.db.commit()
    assert len(_held(mem, say.word)) == 3
    forget.converge()
    assert _held(mem, say.word) == []


# ── Names and facts of the V1 graph ──────────────────────────────────────


def _named(mem, word: str) -> int:
    n = 0
    for table, column in (("entities", "name"), ("beliefs", "object"), ("beliefs", "subject")):
        n += mem.db.execute(f"SELECT COUNT(*) FROM {table} WHERE instr(lower({column}), lower(?))",
                            (word,)).fetchone()[0]
    return n


@BOTH
def test_a_forgotten_name_does_not_come_back_from_the_v1_graph(mem, say):
    _v1_memories(mem, {**_forms(say), "note": say.note})
    _v1_graph(mem, say)
    shutil.copy(mem.dir / "knowledge_graph.db", mem.dir / "older.bak")
    backfill_v2.run_backfill(extract_beliefs=False)
    assert _named(mem, say.word)
    assert forget.forget_mentions(say.word, tenant_id="default")["ok"]
    assert _named(mem, say.word) == 0 and _held(mem, say.word) == []
    assert _v1_rows(mem) == {"note"}
    assert _v1_rows(mem, "kg_nodes", "knowledge_graph.db") == {"n2"}
    assert _v1_rows(mem, "kg_edges", "knowledge_graph.db") == set()
    assert not _in_file(mem, "memory.db", say.word) and not _in_file(mem, "knowledge_graph.db", say.word)
    backfill_v2.run_backfill(extract_beliefs=False)
    assert _named(mem, say.word) == 0
    # An older copy of the graph put back: the journal's ids say no.
    for p in mem.dir.glob("knowledge_graph.db*"):
        p.unlink()
    shutil.copy(mem.dir / "older.bak", mem.dir / "knowledge_graph.db")
    backfill_v2.run_backfill(extract_beliefs=False)
    assert _named(mem, say.word) == 0


@BOTH
def test_a_name_only_the_v1_files_hold_goes_from_them(mem, say):
    _v1_memories(mem, {**_forms(say), "note": say.note})
    _v1_graph(mem, say)
    forget.forget_mentions(say.word, tenant_id="default")
    assert _v1_rows(mem) == {"note"}
    assert _v1_rows(mem, "kg_nodes", "knowledge_graph.db") == {"n2"}


@BOTH
def test_a_fact_forgotten_by_its_id_leaves_the_v1_graph(mem, say):
    _v1_graph(mem, say)
    backfill_v2.run_backfill(extract_beliefs=False)
    bid = mem.db.execute("SELECT id FROM beliefs WHERE predicate = 'name_is'").fetchone()[0]
    assert forget.forget_fact(bid, tenant_id="default")["ok"]
    assert "c1" not in _v1_rows(mem, "kg_nodes", "knowledge_graph.db")
    assert {"n1", "n2"} <= _v1_rows(mem, "kg_nodes", "knowledge_graph.db")


def test_a_backfill_does_not_put_an_archived_fact_back_as_current(mem):
    """An ended fact moved to ``beliefs_archive`` leaves its row's id free."""
    from kazma_ui import memory_api

    _v1_graph(mem, EN)
    backfill_v2.run_backfill(extract_beliefs=False)
    mem.db.execute("UPDATE beliefs SET invalidated_at = 1.0")
    mem.db.commit()
    assert memory_api._archive_invalidated_sync()["archived"] == 2
    backfill_v2.run_backfill(extract_beliefs=False)
    assert mem.db.execute("SELECT COUNT(*) FROM beliefs").fetchone()[0] == 0


def test_a_file_that_cannot_be_read_stops_the_backfill_never_the_forget(mem):
    """Fail closed where memory would be written, and said where it is not."""
    eid = _turn(EN)
    (mem.dir / "memory.db").write_bytes(b"not a database" * 100)
    assert forget.forget_episode(eid, tenant_id="default")["ok"]
    with pytest.raises(sqlite3.DatabaseError):
        backfill_v2.run_backfill(extract_beliefs=False)


def test_the_v1_stores_are_declared():
    from kazma_core.memory import memory_stores

    entry = next(e for e in memory_stores.EXTERNAL_STORES if "memory.db" in e.name and "knowledge_graph.db" in e.name)
    assert entry.erase == "forget" and "v1_copies" in entry.forget
    assert "vector.db" in " ".join(what for what, _until in memory_stores.ERASURE_HORIZON)
