from __future__ import annotations

import pytest
from kazma_ui.x_reply_api import _readiness


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("mode", ["off", "draft", "auto"])
@pytest.mark.parametrize("policy", ["normal", "override", "unrestricted"])
def test_effective(mode, enabled, policy):
    saved = {"mode": mode, "enabled": enabled, "owner_override": {"active": policy != "normal",
             "unrestricted": policy == "unrestricted"}, "capacity": {}, "reply_holds": [],
             "live_reason_code": "live"}
    assert _readiness(saved)["automatic"] == (enabled and mode == "auto")
    assert _readiness(saved)["mode"] == (mode if enabled else "off")
    saved["reply_holds"] = [{"key":"settings.xt.hold.trigger", "subject":"ask"}]
    assert _readiness(saved)["audience"]
    saved["reply_holds"].append({"key":"settings.xt.hold.posts"})
    assert not _readiness(saved)["automatic"]
    saved["reply_holds"].append({"key":"settings.xt.hold.all"})
    assert len(_readiness(saved)["stops"]) == 2
