"""Scores Kazma's reading of additions against denials through the real write
path (``tests/test_memory_additions.py``): a held fact, a second message, and
the worst reply a model could give for it -- "the new value replaces the held
one". No model is called: the reply is fixed, and the only question is whether
Kazma's own code closes the held fact."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

FIXTURES = Path(__file__).parent / "fixtures" / "memory_additions"
DAY = 86400.0
SAID = 1_780_200_000.0  # 2026-05-31
ONE_VALUE = frozenset({"works_at", "lives_in", "current_role"})
LISTS = frozenset({"uses_tool", "likes", "speaks_language", "prefers", "plays", "drinks", "owns", "knows_language"})
#: What the held fact must do, by the kind of the message (the plan's table).
WANT = {"addition": "keep", "double_negative": "keep", "question": "keep", "quoted": "keep", "ambiguous": "keep",
        "denial": "close", "correction": "close"}


def load(name: str) -> list[dict[str, Any]]:
    """The cases of ``<name>.json``, one per language."""
    out: list[dict[str, Any]] = []
    for case in json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8")):
        if "text" in case:
            out.append(case)
            continue
        for lang in ("en", "ar"):
            first, old, new, text = case[lang]
            out.append({"id": f"{case['id']}-{lang}", "lang": lang, "kind": case["kind"], "first": first, "old": old,
                        "new": new, "text": text, "predicate": case["predicate"], "want": WANT[case["kind"]]})
    return out


def _store() -> sqlite3.Connection:
    from kazma_core.memory.schema_v2 import ensure_primary_schema

    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.row_factory = sqlite3.Row
    ensure_primary_schema(conn)
    return conn


def _turn(conn: sqlite3.Connection, text: str, belief: dict[str, Any], at: float, turn: int) -> None:
    from kazma_core.memory import belief_extractor
    from kazma_core.memory.held_facts import held_facts

    held = held_facts(conn, tenant_id="default", text=text)
    belief_extractor._apply_beliefs_to_v2([dict(belief)], conn, None, session_id="c", turn=turn, tenant_id="default",
                                          now=at, private=True, user_text=text, held=held)


def current(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    return [(r[0], r[1]) for r in conn.execute(
        "SELECT predicate, object FROM beliefs WHERE valid_until IS NULL AND invalidated_at IS NULL "
        "ORDER BY predicate, object")]


def _held_after(case: dict[str, Any], reply: dict[str, Any], first_day: str | None) -> list[tuple[str, str]]:
    conn = _store()
    try:
        said = _said(case)
        _turn(conn, case["first"], {**said, "object": case["old"], **({"on": first_day} if first_day else {})}, SAID, 1)
        assert current(conn), f"{case['id']}: the first message taught nothing"
        _turn(conn, case["text"], {**said, "replaces": "f1", **reply}, SAID + DAY, 2)
        return current(conn)
    finally:
        conn.close()


def _said(case: dict[str, Any]) -> dict[str, Any]:
    kind = "functional" if case["predicate"] in ONE_VALUE else "set"
    return {"subject": "user", "predicate": case["predicate"], "predicate_type": kind, "confidence": 0.9,
            "importance": 2}


def outcomes(case: dict[str, Any]) -> list[list[tuple[str, str]]]:
    """What is held after the second message when the reply says its value
    replaces the held one: told with no day, and an event also with one."""
    days = [None] if case["predicate"] in ONE_VALUE | LISTS else [None, "2026-05-30"]
    return [_held_after(case, {"object": case["new"]}, day) for day in days]


def after_an_ending(case: dict[str, Any]) -> list[tuple[str, str]]:
    """What is held when the reply says the held fact ended."""
    return _held_after(case, {"object": case["old"], "ended": True}, None)


def verdict(case: dict[str, Any]) -> str:
    """``keep`` when the held fact stays, ``close`` when it is closed,
    ``split`` when that depends on whether it had a day."""
    held = [any(value == case["old"] for _p, value in rows) for rows in outcomes(case)]
    return "keep" if all(held) else "close" if not any(held) else "split"


def score(cases: list[dict[str, Any]]) -> dict[tuple[str, str], tuple[int, int, list[str]]]:
    """``(language, want) -> (right, all, the wrong ones)``."""
    out: dict[tuple[str, str], tuple[int, int, list[str]]] = {}
    for case in cases:
        key = (case["lang"], case["want"])
        right, total, wrong = out.get(key, (0, 0, []))
        good = verdict(case) == case["want"]
        out[key] = (right + good, total + 1, wrong if good else [*wrong, case["id"]])
    return out
