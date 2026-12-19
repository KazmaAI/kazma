from __future__ import annotations

from kazma_core.x_api.model_selection import validate_selection
from kazma_ui.x_reply_api import _payload


def test_editor_roles_cover_live_calls_and_studio():
    assert set(_payload()["ai_roles"]) == {"drafting", "verification", "post_drafting",
                                          "context_verification", "factual_verification", "safety_verification"}
    saved = {"selection":"global", "roles":{key:{"selection":"global"} for key in ("classification","evidence")}}
    assert set(validate_selection(saved)["roles"]) == set(saved["roles"])
