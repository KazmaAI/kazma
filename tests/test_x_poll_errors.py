from __future__ import annotations

import json

import pytest
from kazma_core.x_api import client
from kazma_ui.x_reply_api import x_reply_poll

from tests.test_x_owner_override import _no_override_left, auto, x  # noqa: F401


@pytest.mark.parametrize("stage", ["identity", "mentions"])
@pytest.mark.parametrize("status", [401, 403, 429, "timeout", "missing"])
async def test_poll_error(auto, monkeypatch, stage, status):  # noqa: F811
    original = client.XClient.verify_credentials if stage == "identity" else client.XClient.read_mention_pages
    method = "verify_credentials" if stage == "identity" else "read_mention_pages"

    async def reject(*args, **kwargs):
        if status == "missing":
            return {} if stage == "identity" else ([], {}, 0)
        if status == "timeout":
            raise TimeoutError()
        raise client.XApiError("Unavailable", status=status)

    monkeypatch.setattr(client.XClient, method, reject)
    result = await x_reply_poll()
    data = json.loads(result.body)
    assert not data["ok"] and result.status_code in (429, 502)
    assert data["action"] == ("test" if status in (401, 403, "missing") else "wait")
    assert not auto.posted
    monkeypatch.setattr(client.XClient, method, original)
    recovered = json.loads((await x_reply_poll()).body)
    assert recovered["ok"] and recovered["count"] == 0
