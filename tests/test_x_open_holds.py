from __future__ import annotations

from dataclasses import replace

import pytest
from kazma_ui.x_reply_api import _payload

from tests.test_x_owner_override import _no_override_left, _policy, _turn, as_it_was, auto, x  # noqa: F401


@pytest.mark.parametrize("mode,hold", [("draft", "draft"), ("off", "mode")])
def test_simultaneous_holds(as_it_was, mode, hold):  # noqa: F811
    as_it_was.cfg = replace(as_it_was.cfg, mode=mode, stance_check=False)
    _policy(as_it_was, pause_all=True, pause_auto=True, paused_subjects=["harbor"],
            permission_account="", permission_at=0, disclosure_confirmed=False)
    rows = _payload()["reply_holds"]
    keys = {row["key"].split(".")[-1] for row in rows}
    assert {"all", "auto", "paused", "subject", hold, "stance_check_off", "job_draft",
            "permission_missing", "evaluation_missing"} <= keys
    assert all(row["url"].startswith("/") for row in rows)
    _turn(True)
    keys = {row["key"].split(".")[-1] for row in _payload()["reply_holds"]}
    assert {"all", "auto", "paused", hold, "stance_check_off"} <= keys
    assert not {"subject", "job_draft", "permission_missing", "evaluation_missing"} & keys
