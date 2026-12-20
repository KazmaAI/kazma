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
