"""Four forms of the Settings page: Non-stop, the context size, the server's log and Time travel.

What can go wrong for the owner: a box left empty or a wrong number is answered with an internal error, or with
"saved" while the old value stays; half of a refused form is kept. No test sent these forms until 2026-12-25.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from kazma_core.security.web_sessions import SESSION_COOKIE, create_session

from tests._secured_app import SECRET, secured_app

NONSTOP, CONTEXT = "/api/settings/agent/nonstop", "/api/settings/agent/context"
LOGGING, TRAVEL = "/api/settings/system/logging", "/api/settings/time_travel"
SAVED = {
    NONSTOP: {"enabled": False, "stall_threshold_seconds": 90, "tool_timeout_seconds": 45, "max_recovery_attempts": 4,
              "backoff_base_seconds": 2, "backoff_max_seconds": 90, "failover_enabled": False,
              "failover_cooldown_seconds": 120, "ledger_enabled": False},
    CONTEXT: {"max_context_tokens": 64000},
    LOGGING: {"level": "ERROR", "format": "json", "retention_days": 21},
    TRAVEL: {"max_snapshots": 80, "retention_days": 45, "auto_maintain": False},
}


@pytest.fixture
def owner(monkeypatch):
    """The real app, asked as the owner's own page asks it."""
    monkeypatch.setattr("kazma_core.logging_config.apply_level", lambda level: None)  # this process's own log
    return TestClient(secured_app(monkeypatch), base_url="http://127.0.0.1", raise_server_exceptions=False,
                      headers={"x-kazma-secret": SECRET})


def _kept(client, form: str) -> dict:
    """What the page shows of *form* when it is opened again."""
    shown = client.get(form).json()
    return {name: shown.get("store", shown)[name] for name in SAVED[form]}


@pytest.mark.parametrize("form", SAVED)
def test_a_form_is_shown_again_as_it_was_saved(owner, form) -> None:
    assert _kept(owner, form) != SAVED[form], "nothing would be proven"
    assert owner.put(form, json=SAVED[form]).json() == {"status": "ok"}
    assert _kept(owner, form) == SAVED[form]


@pytest.mark.parametrize("form,field,wrong,words", [
    (NONSTOP, "stall_threshold_seconds", "", "between 10 and 3600"),
    (NONSTOP, "tool_timeout_seconds", None, "0 (disabled) or between 5 and 3600"),
    (NONSTOP, "tool_timeout_seconds", 3, "0 (disabled) or between 5 and 3600"),
    (NONSTOP, "max_recovery_attempts", "كثير", "between 0 and 10"),
    (NONSTOP, "failover_cooldown_seconds", "nan", "between 10 and 86400"),
    (CONTEXT, "max_context_tokens", "", "1024 or more"),
    (CONTEXT, "max_context_tokens", 0, "1024 or more"),
    (LOGGING, "level", "LOUD", "DEBUG, INFO, WARNING, ERROR or CRITICAL"),
    (LOGGING, "retention_days", 0, "a number, 1 or more"),
    (LOGGING, "format", "xml", "text or json"),
    (TRAVEL, "max_snapshots", 1001, "at most 1000"),
    (TRAVEL, "retention_days", True, "between 1 and 3650"),
    (TRAVEL, "retention_days", 0, "between 1 and 3650"),
])
def test_a_wrong_value_is_refused_in_words_and_nothing_of_the_form_is_kept(owner, form, field, wrong, words) -> None:
    """Time travel kept the first half of a refused form; the log's form said "saved" to a value it threw away."""
    before = _kept(owner, form)
    answer = owner.put(form, json={**SAVED[form], field: wrong})
    said = str(answer.json().get("detail") or answer.json().get("error"))
    assert words in said and answer.status_code in (200, 400), answer.text
    assert _kept(owner, form) == before, "part of the refused form was saved"


def test_a_switch_sent_as_the_word_false_is_off(owner) -> None:
    owner.put(NONSTOP, json={"enabled": "false", "ledger_enabled": "false"})
    owner.put(TRAVEL, json={"max_snapshots": 80, "auto_maintain": "false"})
    assert (_kept(owner, NONSTOP)["enabled"], _kept(owner, NONSTOP)["ledger_enabled"],
            _kept(owner, TRAVEL)["auto_maintain"]) == (False, False, False)


@pytest.mark.parametrize("form", SAVED)
def test_only_the_admin_changes_them(owner, form) -> None:
    before = _kept(owner, form)
    theirs = TestClient(owner.app, base_url="http://127.0.0.1", cookies={
        SESSION_COOKIE: create_session(role="operator", actor="login", username="layla@example.com")})
    assert theirs.put(form, json=SAVED[form]).status_code == 403
    assert _kept(owner, form) == before
