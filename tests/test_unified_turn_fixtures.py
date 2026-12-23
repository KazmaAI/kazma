"""Shared unified-turn fixtures — Python side, plus the cross-language diff.

``docs/plans/UNIFIED_TURN_BLOCK.md`` §6:

    Use shared JSON fixtures to prove Python normalization/serialization and
    JavaScript projection agree. Do not rely on two implementations with
    independently written examples.

Two independently written example sets is how the drift below survived:
``tests/test_turn_document.py`` and ``tests/js/test_turn_document.js`` were
both green while ``legacy_turn_id`` minted a different id in each language.
This module reads the same JSON files as ``tests/js/test_unified_turn_fixtures.js``
and then compares the two projections field by field.

Phase 0 found three divergences this way and Phase 1 closed them: the
``legacy_turn_id`` algorithm, the ``ts`` key on activity rows, and the
unknown-part-type fallback key. Every field of every fixture is compared: a
fixture could once list a field as a known divergence, and with none listed
that left a test that always skipped.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures" / "unified_turn" / "messages"
JS_DRIVER = ROOT / "tests" / "js" / "test_unified_turn_fixtures.js"


def _fixtures() -> list[dict[str, Any]]:
    out = []
    for path in sorted(FIXTURES.glob("*.json")):
        out.append(json.loads(path.read_text(encoding="utf-8")))
    assert out, f"no fixtures under {FIXTURES}"
    return out


def _project(message: dict[str, Any]) -> dict[str, Any]:
    """The Python projection of one stored assistant row.

    Mirrors ``project()`` in the JavaScript driver. The part key is joined
    with ``":"`` because Python returns a tuple where JavaScript returns the
    equivalent string — see ``tests/fixtures/unified_turn/README.md``.
    """
    from kazma_ui.turn_document import (
        _part_key,
        activity_of,
        hydrate_message,
        text_of,
        _thinking_of,
    )

    hydrated = hydrate_message(message)
    parts = hydrated.get("parts") or []
    return {
        "turn_id": str(hydrated.get("turn_id") or ""),
        "text": text_of(parts),
        "part_keys": [":".join(str(x) for x in _part_key(p)) for p in parts],
        "gates": [
            {
                "interrupt_id": str(p.get("interrupt_id") or ""),
                "tool": str(p.get("tool") or ""),
                "state": str(p.get("state") or ""),
            }
            for p in parts
            if p.get("type") == "hitl"
        ],
        "activity": activity_of(parts),
        # The model's thinking text, drawn apart from the answer.
        "thinking": _thinking_of(parts),
    }


def _project_fixture(fixture: dict[str, Any]) -> dict[str, Any]:
    """:func:`_project` of the fixture's row, plus -- for a fixture that
    carries a ``memory_payload`` -- the ``memory`` part built from it
    (``memory_part``; ``memoryPartOf`` on the JavaScript side)."""
    out = _project(fixture["message"])
    if "memory_payload" in fixture:
        from kazma_ui.turn_document import memory_part

        out["memory_part"] = memory_part(fixture["memory_payload"])
    return out


def _dense(obj: Any) -> Any:
    """Drop null values so the comparison is about content, not about how
    each language spells "absent"."""
    if isinstance(obj, list):
        return [_dense(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _dense(v) for k, v in obj.items() if v is not None}
    return obj


def _js_projections() -> dict[str, Any]:
    node = shutil.which("node")
    if not node:  # pragma: no cover - CI always has node
        pytest.skip("node not available")
    assert JS_DRIVER.is_file(), JS_DRIVER
    proc = subprocess.run(
        [node, str(JS_DRIVER), "--emit"],
        capture_output=True,
        # Explicit UTF-8, not the locale. On Windows the default is cp1252,
        # which cannot decode the Arabic fixture: subprocess swallowed the
        # UnicodeDecodeError in its reader thread and handed back
        # ``stdout=None``, so the comparison failed with a TypeError instead
        # of a diff. A cross-language check for an Arabic-first product
        # cannot be ASCII-only.
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return json.loads(proc.stdout)


@pytest.mark.parametrize("fixture", _fixtures(), ids=lambda f: f["name"])
def test_python_projection_matches_fixture(fixture: dict[str, Any]) -> None:
    """The Python normalizer produces what the shared fixture declares."""
    got = _dense(_project_fixture(fixture))
    for field, want in fixture["expect"].items():
        assert got[field] == _dense(want), (
            f"{fixture['name']}.{field}: Python projection does not match "
            f"the shared fixture"
        )


@pytest.mark.parametrize("fixture", _fixtures(), ids=lambda f: f["name"])
def test_python_and_javascript_agree(fixture: dict[str, Any]) -> None:
    """The two implementations project the same row the same way."""
    js_all = _js_projections()
    name = fixture["name"]
    assert name in js_all, f"JavaScript driver did not project {name}"
    py = _dense(_project_fixture(fixture))
    js = _dense(js_all[name])
    for field in sorted(set(py) | set(js)):
        assert py.get(field) == js.get(field), (
            f"{name}.{field}: Python and JavaScript disagree\n"
            f"  python:     {py.get(field)!r}\n"
            f"  javascript: {js.get(field)!r}"
        )


def test_a_projection_that_differs_is_found(monkeypatch: pytest.MonkeyPatch) -> None:
    """Negative control (§28): one field changed on one side fails."""
    fixture = _fixtures()[0]
    name = fixture["name"]
    planted = json.loads(json.dumps(_js_projections()))
    field = next(iter(_dense(planted[name])))
    planted[name][field] = "planted"
    monkeypatch.setitem(globals(), "_js_projections", lambda: planted)
    with pytest.raises(AssertionError, match=f"{field}: Python and JavaScript disagree"):
        test_python_and_javascript_agree(fixture)


def test_layout_fixture_is_the_agreed_scenario() -> None:
    """The agreed layout fixture states the four-gate scenario unambiguously.

    Every layer of the plan — harness, acceptance matrix, convergence oracle,
    browser evidence — points at this one file, so "four requests, one group"
    cannot come to mean four different things in four suites.
    """
    path = (
        ROOT / "tests" / "fixtures" / "unified_turn" / "layout"
        / "four_sequential_gates.json"
    )
    fx = json.loads(path.read_text(encoding="utf-8"))
    assert len(fx["script"]) == 4
    assert len({step["tool"] for step in fx["script"]}) == 3, (
        "the fixture must repeat one tool, or it does not exercise "
        "'repeated identical tool, distinct gate ids'"
    )
    assert [s["decision"] for s in fx["script"]].count("deny") == 1, (
        "one denial is required: denial must not end the turn"
    )
    layout = fx["expect_layout"]
    assert layout["turn_blocks"] == 1
    assert layout["approval_groups"] == 1
    assert layout["approval_rows"] == 4
    assert layout["answer_regions"] == 1
    assert layout["bottom_status_bars"] == 0
    assert layout["activity_collapsed_by_default"] is True
    assert len(fx["expect_rows"]) == 4
    denied = [r for r in fx["expect_rows"] if r["decision"] == "Denied"]
    assert denied and denied[0]["execution"] == "Not run", (
        "decision and execution are separate columns (plan §3)"
    )
