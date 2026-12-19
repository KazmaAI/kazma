from __future__ import annotations

from dataclasses import replace

from kazma_ui.x_reply_api import _payload

from tests.test_x_owner_override import _no_override_left, _turn, account, as_it_was, auto, x  # noqa: F401


def test_saved_filters_are_disclosed(as_it_was):  # noqa: F811
    _turn(True)
    as_it_was.cfg = replace(as_it_was.cfg, trigger="please", summoner_policy="allowlist", summoners=())
    shown = _payload()
    keys = {row["key"] for row in shown["reply_holds"]}
    assert {"settings.xt.hold.trigger", "settings.xt.hold.summoners"} <= keys
    assert shown["saved_filters"] == {"trigger": "please", "allowlist": True}


def test_clear_is_atomic_and_optional(account):  # noqa: F811
    import pytest
    from kazma_core.config_store import get_config_store
    from kazma_core.x_api import owner_override
    from kazma_core.x_api.ownership import x_config_key

    _turn(True)
    store = get_config_store()
    key = x_config_key("connectors.x.reply.trigger")
    rev = x_config_key("connectors.x.reply.settings_revision")
    policy = x_config_key("connectors.x.reply.summoner_policy")
    store.set(key, "ask")
    store.set(policy, "allowlist")
    store.set(rev, 17)
    try:
        with pytest.raises(owner_override.OverrideRefused):
            owner_override.set_override(enabled=True, actor="owner", unrestricted=True, clear_filters_at=16)
        assert store.get(key) == "ask" and not owner_override.override_state()["unrestricted"]
        owner_override.set_override(enabled=True, actor="owner", unrestricted=True, clear_filters_at=17)
        assert store.get(key) == "" and store.get(policy) == "anyone" and store.get(rev) == 18
    finally:
        for field in (rev, key, policy):
            store.delete(field)
