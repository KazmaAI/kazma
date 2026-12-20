from __future__ import annotations

import time
from dataclasses import replace

import pytest
from kazma_core.x_api import mentions_fire
from kazma_core.x_api.publication_store import _PublicationStore
from kazma_ui.x_reply_api import ReplyConfigBody, x_reply_save

from tests._x_settings_form import form
from tests._x_world import NAMES, at, poll
from tests.test_x_unrestricted import _no_override_left, as_it_was, auto, opened, x  # noqa: F401


@pytest.mark.parametrize("day", [50, 120])
async def test_capacity(opened, monkeypatch, day):  # noqa: F811
    opened.cfg = replace(opened.cfg, max_replies_per_day=120)
    opened.account = replace(opened.account, max_posts_per_day=day, max_posts_per_month=3600)
    for i in range(120):
        author = str(10000 + i)
        monkeypatch.setitem(NAMES, author, "demo" + str(i))
        opened.say(at(i + 1), "@KazmaAI explain Harbor sample " + str(i), author=author)
    rows = await poll(opened)
    assert len(opened.posted) == day
    assert sum(r["action"] == "skipped" and "Daily cap" in r["reason"] for r in rows) == 120 - day


def test_reserved(tmp_path):
    store = _PublicationStore(tmp_path / "demo.db")
    now = time.time()
    store.reserve(tenant_id="demo", account_id="42", credential_revision="1", idempotency_key="one",
                  text="Booked", reply_to_id="", due_at=now + 30, max_day=1, max_month=1, duplicate_days=30,
                  origin="schedule")
    report = store.capacity(tenant_id="demo", account_id="42", now=now, day=1, month=1, daily=2)
    assert report["posts"]["reserved"] == 1
    assert report["posts"]["next"] == now + 30 + 86400
    assert report["monthly"]["next"] == now + 30 + 30 * 86400


@pytest.mark.parametrize("key,value", [("max_replies_per_day", -1), ("max_replies_per_day", 51),
                                       ("poll_interval_s", 59), ("min_target_followers", 1000001)])
async def test_reject_clamping(key, value):
    response = await x_reply_save(ReplyConfigBody(expected_revision=0, **{key: value}))
    assert response.status_code == 400 and key in response.body.decode()


@pytest.mark.parametrize("lang", ["en", "ar"])
@pytest.mark.parametrize("key, label, bounds", [
    ("max_replies_per_thread", "settings.xt.max_thread", (0, 50)),
    ("poll_interval_s", "settings.xt.poll", (1, 60)),
])
def test_limit_refusal_uses_form_units(monkeypatch, lang, key, label, bounds):
    import json

    from kazma_core.x_api.limits import ranges
    from kazma_ui import i18n, x_reply_api

    monkeypatch.setattr(i18n, "current_language", lambda: lang)
    error = x_reply_api._LimitRange(key, *ranges(False)[key])
    response = x_reply_api._limit_refusal(error)
    result = json.loads(response.body)
    assert response.status_code == 400
    assert result.get("field") == key
    assert i18n.t(label, lang) in result["error"]
    assert i18n.t("settings.xt.limit_range", lang, low=bounds[0], high=bounds[1]) in result["error"]


def test_read_pacing(monkeypatch):
    from kazma_core.x_api import ai_budget

    monkeypatch.setattr(ai_budget, "budget_status", lambda: {"limits":{"max_daily_reads":500},
                                                           "read_usage":{"calls":400}})
    monkeypatch.setattr(mentions_fire, "_pages_this_poll", 1)
    assert mentions_fire._active_interval(600, now=0) >= 864


def test_fresh_legacy_and_confirmed_ceiling():
    from kazma_core.x_api.limits import ceiling, ranges

    assert ranges(True)["max_posts_per_day"] == (1, 500)
    assert ranges(True)["max_posts_per_month"] == (1, 15000)
    assert ceiling("max_posts_per_day", 500, {}) == 50
    accepted = {"max_posts_per_day": 120}
    assert ceiling("max_posts_per_day", 500, accepted) == 120
    assert ceiling("max_posts_per_day", 50, accepted) == 50


async def test_trusted_and_other_parent_still_count_the_asker(auto):  # noqa: F811
    from kazma_core.x_api.reply import _rail_error

    auto.store.claim(summon_id="old", parent_id="other", target_handle="author", summoner="sam")
    auto.store.mark_posted("old", tweet_id="t1", draft="d", subject_id="harbor")
    cfg = replace(auto.cfg, max_replies_per_day=1, max_replies_per_target_per_day=1)
    reason = await _rail_error(cfg, parent_id="new", target_handle="unrelated", target_followers=10,
                               summoner="sam", trusted=True)
    assert "[x.daily]" in reason and "[x.person]" in reason


async def test_legacy_limits_need_a_new_choice(monkeypatch):
    from kazma_core.config_store import get_config_store
    from kazma_core.x_api import config, owner_override, stance
    from kazma_core.x_api.account_binding import credential_revision

    credentials = config.XCredentials("consumer", "consumer-secret", "access", "access-secret")
    monkeypatch.setattr(config, "_load_credentials", lambda: credentials)
    store = get_config_store()
    store.set("connectors.x.account", {"id": "123", "username": "demo", "verified_at": time.time(),
                                       "credential_revision": credential_revision(credentials)})
    assert config.get_x_config().max_posts_per_day == 8
    store.set("connectors.x.max_posts_per_day", 250)
    store.set("connectors.x.max_posts_per_month", 5000)
    owner_override.set_override(enabled=True, actor="owner")
    owner_override.set_override(enabled=True, actor="owner", unrestricted=True)
    assert config.get_x_config().max_posts_per_day == 50
    assert config.get_x_config().max_posts_per_month == 500
    response = await x_reply_save(ReplyConfigBody(expected_revision=0, limits_only=True,
                                   max_posts_per_day=500, max_posts_per_month=15000,
                                   max_replies_per_day=500, max_replies_per_target_per_day=500))
    assert response.status_code == 200
    assert config.get_x_config().max_posts_per_day == 500
    assert config.get_x_config().max_posts_per_month == 15000
    assert stance.get_reply_config().max_replies_per_target_per_day == 500
    owner_override.set_override(enabled=False, actor="owner")
    assert config.get_x_config().max_posts_per_day == 50
    assert config.get_x_config().max_posts_per_month == 500
    assert store.get("connectors.x.max_posts_per_day") == 500
    values = form(1, trigger="please")
    for key in ("max_posts_per_day", "max_posts_per_month", "max_replies_per_day", "max_replies_per_target_per_day"):
        del values[key]
    response = await x_reply_save(ReplyConfigBody(**values))
    assert response.status_code == 200
    assert store.get("connectors.x.reply.max_replies_per_day") == 500
    assert store.get("connectors.x.reply.max_replies_per_target_per_day") == 500
