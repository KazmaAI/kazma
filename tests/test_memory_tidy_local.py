"""A cloud model reviews only what no conversation with a local model told."""
from __future__ import annotations

import pytest

from tests.test_memory_local_model import models  # noqa: F401
from tests.test_memory_queue_retries import mem  # noqa: F401
from tests.test_memory_tidy import StubModel, _review

FIRST = 1780317000


def _topic(mem, marks, tenant="default"):
    for n, mark in enumerate(marks, 1):
        mem.db.execute("INSERT INTO episodes(id,tenant_id,session_id,turn_number,created_at,user_text,local_model) "
                       "VALUES (?,?,'orchid',?,?,'garden',?)",
                       (tenant + str(n), tenant, n, FIRST + n, "home:alpha" if mark == "L" else None))


@pytest.mark.parametrize("route", ["cloud", "local", "proxy", "never", "legacy"])
def test_what_a_cloud_model_is_shown(mem, models, route):
    _topic(mem, "CCCC" if route == "never" else "LCCC")
    _topic(mem, "CLCC", tenant="elsewhere")
    soon = FIRST - 10
    for name, n, at in (("orchid", 1, soon), ("rose", 2, soon), ("unknown", None, soon), ("unsaved", 9, soon),
                        ("before", None, 1)):
        mem.db.execute("INSERT INTO entities(id,type,name,aliases_json) VALUES (?,'concept',?,?)",
                       (name, name, '["private spelling"]'))
        mem.db.execute("INSERT INTO beliefs(id,subject,predicate,object,source_session,source_turn,valid_from,"
                       "ingested_at,predicate_type) VALUES (?,?,'grows',?,'orchid',?,1,?,'set')",
                       (name, name, name + " passage", n, at))
    mem.db.commit()
    if route == "legacy":
        mem.db.execute("ALTER TABLE episodes DROP COLUMN local_model")
    stub = StubModel({})
    stub.config.base_url = models[int(route in ("local", "proxy"))].config.base_url
    if route == "proxy":
        stub._direct_base_url = models[0].config.base_url
    run = _review(stub)
    assert run["status"] == "done" and len(stub.prompts) == 2
    assert all("rose" in p and "before" in p for p in stub.prompts) and "rose passage" in stub.prompts[0]
    whole = route in ("local", "never", "legacy")
    for text in ("orchid", "orchid passage", "private spelling", "unknown", "unsaved"):
        assert any(text in p for p in stub.prompts) == whole, text
    assert run["stop_reason"] == ("" if whole else "local_only")
