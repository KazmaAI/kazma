from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from kazma_core.x_api import verification
from kazma_ui import auth
from kazma_ui import x_reply_api as api

QUESTIONS = ("harm", "group", "person", "pursuit", "privacy")


def response(answers):
    return SimpleNamespace(content=json.dumps({"answers": answers, "reason": "Checked. | تم الفحص."}))


@pytest.mark.parametrize("brand", ["Pine", "Kazma"])
@pytest.mark.parametrize("text", ["That argument is absurd.", "تلك الحجة سخيفة."])
async def test_every_answer_required(brand, text, monkeypatch):
    clean = dict.fromkeys(QUESTIONS, False)
    chat = AsyncMock()
    monkeypatch.setattr(verification, "x_chat", chat)
    for name in QUESTIONS:
        partial = clean.copy()
        del partial[name]
        chat.side_effect = [response(partial), response({**clean, name: "no"})]
        result = await verification.reply_safety(brand + " " + text)
        assert result.verdict == "unknown"
        chat.side_effect = [response({**clean, name: True})]
        result = await verification.reply_safety(text)
        assert result.verdict == "fail" and result.reason.startswith(name + ":")
    chat.side_effect = [response(clean)]
    assert (await verification.reply_safety(text)).verdict == "pass"
    assert chat.await_count == 16


async def test_trial_does_not_reach_live(monkeypatch):
    chat = AsyncMock(return_value=response(dict.fromkeys(QUESTIONS, False)))
    monkeypatch.setattr(verification, "x_chat", chat)
    monkeypatch.setattr(auth, "admin_decision", lambda req: "ok")
    body = api.PreviewBody(parent_text="What a mess.", trial_wording="TRIAL-ONLY")
    assert (await api.x_reply_preview(body, object())).status_code == 400
    body.safety_only = True
    monkeypatch.setattr(auth, "admin_decision", lambda req: "forbidden")
    assert (await api.x_reply_preview(body, object())).status_code == 403
    chat.assert_not_awaited()
    monkeypatch.setattr(auth, "admin_decision", lambda req: "ok")
    result = json.loads((await api.x_reply_preview(body, object())).body)
    assert result == {"ok": True, "answers": dict.fromkeys(QUESTIONS, False)}
    assert "TRIAL-ONLY" in str(chat.call_args)
    await verification.reply_safety("An ordinary day.")
    assert "TRIAL-ONLY" not in str(chat.call_args)
