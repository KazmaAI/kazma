from __future__ import annotations

import json

import pytest
from kazma_core.config_store import get_config_store
from kazma_ui import x_reply_api as api

from tests._x_settings_form import form


@pytest.mark.parametrize("first", [True, False])
async def test_only_fresh_accepts_unversioned(first):
    store = get_config_store()
    if not first:
        store.set("connectors.x.reply.trigger", "saved")
    response = await api.x_reply_save(api.ReplyConfigBody(**form(None, trigger="reviewed")))
    assert response.status_code == (200 if first else 409)
    current = "reviewed" if first else "saved"
    assert store.get("connectors.x.reply.trigger") == current
    assert (await api.x_reply_save(api.ReplyConfigBody(**form(None, trigger="bad")))).status_code == 409
    response = await api.x_reply_save_subjects(None, api._SubjectsBody(subjects=[]))
    assert response.status_code == 409
    assert store.get("connectors.x.reply.trigger") == current


async def test_incomplete_does_not_default_fields():
    saved = await api.x_reply_save(api.ReplyConfigBody(**form(trigger="coffee")))
    assert json.loads(saved.body)["trigger"] == "coffee"
    for missing in ("trigger", "subjects", "summoners", "mode", "stance_check", "poll_interval_s"):
        body = form(1)
        del body[missing]
        result = await api.x_reply_save(api.ReplyConfigBody(**body))
        assert result.status_code == 400, missing
    store = get_config_store()
    assert store.get("connectors.x.reply.trigger") == "coffee"
    assert store.get("connectors.x.reply.settings_revision") == 1


def test_partial_controls_and_account_keep_omitted_values():
    from kazma_core.x_api.governance import Controls, save_policy
    from kazma_ui import x_api

    store = get_config_store()
    store.set("connectors.x.enabled", False)
    response = x_api.x_save_credentials(x_api.XCredentialsBody(handle="editor"))
    assert response.status_code == 200
    assert store.get("connectors.x.enabled") is False
    save_policy(Controls(pause_schedule=True), expected_revision=0)
    response = x_api.x_governance(x_api._ControlUpdate(expected_revision=1, controls=Controls(pause_all=True)))
    assert response.status_code == 200
    assert json.loads(response.body)["governance"]["pause_schedule"]
