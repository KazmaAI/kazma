"""A known refusal is explained by the catalog even in verbose mode."""
from __future__ import annotations

import json
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_core.council.engine import CouncilRefused
from kazma_core.x_api import mentions_fire, post_drafting
from kazma_core.x_api.client import XApiError
from kazma_core.x_api.references import ReferenceUnreadable
from kazma_ui import council_api, i18n, x_api, x_reply_api

PRIVATE = "internal-debug-marker"


@pytest.fixture(params=["en", "ar"])
def language(request, monkeypatch):
    monkeypatch.setattr(i18n, "current_language", lambda: request.param)
    monkeypatch.setattr(x_reply_api, "_save_revision", lambda _: ("key", 0))
    return request.param


def _check(response, expected, status, caplog):
    assert response.status_code == status
    assert PRIVATE not in response.body.decode()
    assert json.loads(response.body)["error"] == expected
    assert PRIVATE in caplog.text


@pytest.mark.parametrize("partial", [True, False])
async def test_both_limit_paths_explain_a_failed_read(language, monkeypatch, caplog, partial):
    monkeypatch.setattr(x_reply_api, "_limit_items", Mock(side_effect=ValueError(PRIVATE)))
    body = x_reply_api.ReplyConfigBody(limits_only=partial, expected_revision=0)
    result = await x_reply_api.x_reply_save(body)
    _check(result, i18n.t("x_studio.check_limits", language), 400, caplog)


async def test_bad_limit_names_the_field_and_range(language, monkeypatch):
    from kazma_core.x_api import limits

    monkeypatch.setattr(x_reply_api, "reply_limit", lambda: 50)
    monkeypatch.setattr(limits, "confirmed", dict)
    body = x_reply_api.ReplyConfigBody(limits_only=True, expected_revision=0, poll_interval_s=4)
    result = await x_reply_api.x_reply_save(body)
    message = json.loads(result.body)["error"]
    assert result.status_code == 400
    assert i18n.t("settings.xt.poll", language) in message
    assert limits.ranges(False)["poll_interval_s"] == (60, 3600)
    assert i18n.t("settings.xt.limit_range", language, low=1, high=60) in message
    assert i18n.t("settings.xt.limit_range", language, low=60, high=3600) not in message


@pytest.mark.parametrize("status,action", [(403, "test"), (503, "wait")])
async def test_unread_mentions_offer_the_poll_remedy(language, monkeypatch, caplog, status, action):
    monkeypatch.setattr(x_reply_api, "x_tenant_id", lambda: "test")
    monkeypatch.setattr(mentions_fire, "read_the_rest", AsyncMock(side_effect=XApiError(PRIVATE, status=status)))
    result = await x_reply_api.x_reply_read_rest()
    _check(result, i18n.t("x_studio.poll_" + action, language), 502, caplog)


@pytest.mark.parametrize("code,status", [("limit", 429), ("feature_off", 403)])
def test_council_uses_only_the_public_refusal(language, caplog, code, status):
    response = council_api._refused(CouncilRefused(code, PRIVATE))
    _check(response, i18n.t("council.err." + code, language), status, caplog)


async def test_unread_reference_keeps_the_path_private(language, monkeypatch, caplog):
    monkeypatch.setattr(x_api, "_tenant_id", lambda: "test")
    monkeypatch.setattr(post_drafting, "draft_posts", AsyncMock(side_effect=ReferenceUnreadable(PRIVATE)))
    response = await x_api.x_generate(x_api._XGenerateBody(brief="test"))
    _check(response, i18n.t("x_studio.check_references", language), 400, caplog)
