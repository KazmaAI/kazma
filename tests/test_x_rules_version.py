from __future__ import annotations

from pathlib import Path

import pytest
from kazma_core.x_api import governance as gov
from kazma_ui.x_api import _ControlUpdate, x_governance


@pytest.mark.parametrize("version", [None, "old", gov.RULES_VERSION])
def test_old_words_do_not_confirm_the_new_rules(version, monkeypatch):
    raw = gov.Policy(permission_account="42", permission_at=1, disclosure_confirmed=True, pause_all=True).model_dump()
    raw.pop("rules_version")
    if version:
        raw["rules_version"] = version
    policy = gov._saved_policy(raw)
    assert policy.pause_all
    assert policy.disclosure_confirmed == (version == gov.RULES_VERSION)
    calls = []

    def save(*args, **kwargs):
        calls.append(kwargs)
        return policy

    monkeypatch.setattr("kazma_ui.x_api.save_policy", save)
    response = x_governance(_ControlUpdate(expected_revision=0, controls=gov.Controls(),
                                          permission_account="42", disclosure_confirmed=True,
                                          rules_version=version or ""))
    assert response.status_code == (200 if version == gov.RULES_VERSION else 409)
    assert bool(calls) == (version == gov.RULES_VERSION)
    source = Path(__file__).resolve().parents[1] / "kazma-ui/kazma_ui/static/js/x_studio.js"
    assert f"body.rules_version = '{gov.RULES_VERSION}'" in source.read_text(encoding="utf8")
