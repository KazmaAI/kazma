from __future__ import annotations

import pytest
from kazma_core.x_api.reply import approve_summon

from tests._x_world import at, poll
from tests.test_x_unrestricted import _no_override_left, as_it_was, auto, opened, x  # noqa: F401


@pytest.mark.parametrize("verdict", ["fail", "unknown"])
async def test_final_review_binds_text(opened, verdict, tmp_path):  # noqa: F811
    opened.verdict = verdict
    ident = opened.say(at(10), "@KazmaAI Harbor")
    await poll(opened)
    first = opened.store.get(ident)
    text = "Harbor edited " + tmp_path.name
    result = await approve_summon(ident, approval_token=first.approval_token, edited=text)
    assert result.action == "safety_review" and not opened.posted
    assert "Harbor edited" in opened.calls[-1]
    held = opened.store.get(ident)
    assert held.approval_token != first.approval_token and held.reason
    assert not (await approve_summon(ident, approval_token=held.approval_token, edited="Changed", post_anyway=True)).ok
    assert (await approve_summon(ident, approval_token=held.approval_token, post_anyway=True)).ok
    assert opened.posted[0]["text"] == text
    from kazma_core.x_api.audit import query_x_audit

    assert any(row["action"] == "reply_review" for row in query_x_audit())
    assert not (await approve_summon(ident, approval_token=held.approval_token, post_anyway=True)).ok
