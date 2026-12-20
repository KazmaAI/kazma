from __future__ import annotations

import json

from kazma_core.config_store import get_config_store
from kazma_core.x_api.config import get_x_config
from kazma_ui.x_reply_api import ReplyConfigBody, SubjectBody, x_reply_save

from tests._x_settings_form import full_body


async def test_one_revision_covers_both_totals_and_subjects():
    body = full_body(expected_revision=0, max_posts_per_day=27, max_posts_per_month=200,
                           max_replies_per_day=23, subjects=[SubjectBody(id="coffee", match=["coffee"], side="support")])
    response = await x_reply_save(body)
    assert response.status_code == 200
    assert get_x_config().max_posts_per_day == 27
    assert json.loads(response.body)["max_posts_per_month"] == 200
    assert (await x_reply_save(body.model_copy(update={"max_posts_per_day": 8}))).status_code == 409
    assert get_x_config().max_posts_per_day == 27


async def test_guided_limits_preserve_auto_and_filters():
    store = get_config_store()
    store.set("connectors.x.reply.mode", "auto")
    store.set("connectors.x.reply.trigger", "saved")
    response = await x_reply_save(ReplyConfigBody(expected_revision=0, limits_only=True, max_posts_per_day=24,
                                                max_replies_per_day=20))
    assert response.status_code == 200
    assert store.get("connectors.x.reply.trigger") == "saved"
    assert store.get("connectors.x.reply.mode") == "auto"
    assert store.get("connectors.x.reply.max_replies_per_day") == 20
    assert get_x_config().max_posts_per_day == 24


async def test_a_stored_save_is_not_called_a_conflict(monkeypatch):
    """Another tab saved between this write and its answer (PR 308's review):
    the write is stored, so the answer says so, with the newest revision."""
    from kazma_ui import x_reply_api

    store, real = get_config_store(), x_reply_api._payload

    def after_another_tab():
        key = "connectors.x.reply.settings_revision"
        store.set(key, store.get(key) + 1)
        return real()

    monkeypatch.setattr(x_reply_api, "_payload", after_another_tab)
    response = await x_reply_save(full_body(expected_revision=0, max_replies_per_day=23, subjects=[]))
    body = json.loads(response.body)
    assert (response.status_code, body.get("saved"), body.get("settings_revision")) == (200, True, 2)
    assert store.get("connectors.x.reply.max_replies_per_day") == 23
    # A revision that isn't there is still refused.
    assert (await x_reply_save(full_body(expected_revision=0, subjects=[]))).status_code == 409


def test_a_wrong_control_is_not_called_a_conflict():
    from kazma_core.x_api.governance import Controls, load_policy, save_policy
    from kazma_ui import x_api

    save_policy(Controls(quiet_start="22:00", quiet_end="07:00"), expected_revision=0)
    half = x_api._ControlUpdate(expected_revision=1, controls=Controls.model_construct(_fields_set={"quiet_end"}, quiet_end=""))
    wrong = x_api.x_governance(half)
    assert (wrong.status_code, json.loads(wrong.body)["code"]) == (422, "invalid")
    stale = x_api.x_governance(x_api._ControlUpdate(expected_revision=0, controls=Controls(pause_all=True)))
    assert (stale.status_code, json.loads(stale.body)["code"]) == (409, "conflict")
    assert load_policy().quiet_end == "07:00"
