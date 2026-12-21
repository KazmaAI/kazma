"""One test that saw several users must not close the vault's shared step for the next.

The answer is sticky for a running Kazma, on purpose. Between tests it made
``test_vault_get_resolves_tenant_scoped_secrets`` fail or pass by what ran
before it (2026-12-20). The two tests run in the order they are written.
"""
from __future__ import annotations

from kazma_core.security import vault


def test_one_sees_several_users(monkeypatch):
    monkeypatch.setattr("kazma_core.tenant_isolation.multi_user_or_production", lambda: True)
    vault.reset_posture_cache()
    assert not vault._operator_default_rung_allowed()
    assert vault._posture_cache["at"]


def test_the_next_one_asks_again(monkeypatch):
    monkeypatch.setattr("kazma_core.tenant_isolation.multi_user_or_production", lambda: False)
    assert vault._operator_default_rung_allowed()
