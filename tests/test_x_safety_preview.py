from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest
from kazma_core.x_api import verification
from kazma_ui import auth
from kazma_ui import x_reply_api as api


@pytest.mark.parametrize("text", ["Here is my reply.", "هذا ردّي."])
async def test_safety_only_checks_outgoing_text_as_admin(monkeypatch, text):
    result = verification.CheckResult("safety", "unknown", "uncertain")
    check = AsyncMock(return_value=result)
    draft = AsyncMock(side_effect=AssertionError("must not draft"))
    monkeypatch.setattr(verification, "reply_safety", check)
    monkeypatch.setattr("kazma_core.x_api.reply.preview_reply", draft)
    monkeypatch.setattr(auth, "admin_decision", lambda req: "forbidden")
    body = api.PreviewBody(parent_text=text, safety_only=True)
    assert (await api.x_reply_preview(body, object())).status_code == 403
    check.assert_not_awaited()
    monkeypatch.setattr(auth, "admin_decision", lambda req: "ok")
    for key in ("compare_saved", "danger_only"):
        mixed = body.model_copy(update={key: True})
        assert (await api.x_reply_preview(mixed, object())).status_code == 400
    answer = await api.x_reply_preview(body, object())
    assert json.loads(answer.body)["safety"]["verdict"] == "unknown"
    check.assert_awaited_once_with(text)
    draft.assert_not_awaited()
