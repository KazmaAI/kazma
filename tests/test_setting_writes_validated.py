"""Every way a setting's value is written applies one check
(kazma_core.settings_validation, 2026-10-01).

The checks lived in ``PUT /api/settings/single`` only. The batch save
(tests/test_settings.py), a restore (tests/test_settings_restore.py) and the
agent's ``config_save`` (tests/test_protected_config.py) now ask the same
function; this file covers the TUI's Settings panel and the client it talks
through, and the table itself.

The TUI sent its payload positionally to ``request_json``'s keyword-only
``payload``: every save raised TypeError inside the ``except Exception`` that
was meant for "no server", was written straight into the TUI process's
settings store, and was reported as "server unreachable". And a value the
server refused (400) took the same path -- written locally after the server
said no.
"""

from __future__ import annotations

import httpx
import pytest

from kazma_core.runtime import local_api
from kazma_core.settings_validation import SettingRejected, _rules, validate_setting


@pytest.mark.parametrize("key,value,expect", [
    ("cron.timezone", " Asia/Kuwait ", ("Asia/Kuwait", None)),
    ("cron.timezone", "", ("", None)),
    ("swarm.task_retention_days", "14", (14, "swarm")),
    ("checkpoints.retention_days", 0, (0, "system")),
    ("notifications.lifecycle.events", "started, startup_failed", (["started", "startup_failed"], "notifications")),
    ("tenant.acme.cron.timezone", "UTC", ("UTC", None)),
    # 2026-11, FA-251: a language Kazma speaks, and a number the turn can use.
    ("agent.language", " AR ", ("ar", "agent")),
    ("agent.max_iterations", "30", (30, "agent")),
    ("documents.ocr.engine", "Neural", ("neural", "documents")),
    # Settings -> Alerts (the unified alerts plan, Stage 3).
    ("notifications.ops.channels", "Telegram, slack, telegram", ("telegram,slack", "notifications")),
    ("notifications.ops.channels", ["discord"], (["discord"], "notifications")),
    ("notifications.ops.notices_to_chats", "false", (False, "notifications")),
    ("guard.telegram.chat_id", " -1001234567890 ", ("-1001234567890", "guard")),
    ("guard.telegram.chat_id", "@kazma_owner", ("@kazma_owner", "guard")),
    ("notifications.watch.email_to", "owner@example.com", ("owner@example.com", "notifications")),
])
def test_values_a_setting_can_hold(key, value, expect) -> None:
    assert validate_setting(key, value) == expect


@pytest.mark.parametrize("key,value", [
    ("cron.timezone", "Mars/Olympus"),
    ("cron.timezone", "../../etc/passwd"),
    ("swarm.task_retention_days", -1),
    ("swarm.task_retention_days", True),
    ("checkpoints.retention_days", "forever"),
    ("notifications.lifecycle.events", ["started", "a_message_kazma_never_sends"]),
    ("notifications.lifecycle.events", 7),
    ("memory.tenant_mode", "per_galaxy"),
    ("documents.ocr.engine", "easyocr"),
    ("notifications.ops.channels", "telegram,pager"),
    ("notifications.ops.notices_to_chats", "sometimes"),
    ("guard.telegram.chat_id", "my chat"),
    ("guard.telegram.chat_id", "@ab"),
    ("notifications.watch.email_to", "owner at example dot com"),
])
def test_values_a_setting_cannot_hold(key, value) -> None:
    with pytest.raises(SettingRejected):
        validate_setting(key, value)


#: Every setting with a rule, by the name it is stored under, and what a bad
#: value would do. Written by hand on purpose, and not from the product's
#: constants: a rule that goes, or a constant that is renamed (the saved value
#: would stay under the old name, unread), has to fail here.
VALIDATED = {
    "mcp.command_key_yes": "a malformed record could allow a key on an unapproved command line",
    "a2a.enabled": "a switch that is neither yes nor no",
    "agent.chat_reasoning": "a level the model call cannot send",
    "agent.daily_cost_limit_usd": "not an amount the daily limit can read",
    "agent.language": "a language the agent does not have",
    "agent.max_iterations": "outside 5 to 100: the turn silently used another number (FA-251)",
    "agent.show_thinking": "a switch that is neither yes nor no",
    "agent.task_budget.long.max_active_seconds": "a budget that stops every task",
    "agent.task_budget.long.max_cost_usd": "a budget that stops every task",
    "agent.task_budget.long.max_steps": "a budget that stops every task",
    "agent.task_budget.long.max_tokens": "a budget that stops every task",
    "agent.task_budget.standard.max_active_seconds": "a budget that stops every task",
    "agent.task_budget.standard.max_cost_usd": "a budget that stops every task",
    "agent.task_budget.standard.max_steps": "a budget that stops every task",
    "agent.task_budget.standard.max_tokens": "a budget that stops every task",
    "agent.task_budget.unrestricted.max_active_seconds": "a budget that stops every task",
    "agent.task_budget.unrestricted.max_cost_usd": "a budget that stops every task",
    "agent.task_budget.unrestricted.max_steps": "a budget that stops every task",
    "agent.task_budget.unrestricted.max_tokens": "a budget that stops every task",
    "agent.task_runtime.approval_wait_hours": "not a number of hours the wait can read",
    "agent.task_runtime.enabled": "a switch that is neither yes nor no",
    "agent.turn_timeout_seconds": "a value the turn limit cannot read",
    "agent.turn_token_budget": "a budget below the floor stops every turn (resilience plan E1)",
    "backups.encrypted_cloud.enabled": "it would stop the WAL archive's plain copy, or not",
    "backups.folder.enabled": "a switch that is neither yes nor no",
    "backups.folder.keep": "a count below zero deletes every copy",
    "backups.folder.path": "a relative folder, or one inside the data folder it should outlive",
    "backups.offsite.provider": "an unknown destination leaves every backup local",
    "backups.offsite.keep": "a count below zero deletes every copy",
    "backups.retention": "0 was read as 1, and the next backup deleted every older one",
    "backups.pg.retention": "0 was saved, and the dumps kept their three with only a line in the log",
    "backups.restic.password_offsite_ack": "an answer that is neither yes nor no",
    "checkpoints.retention_days": "not a whole number of days in range",
    "connectors.x.capabilities": "a write allowed before it was checked",
    "connectors.x.drafting.editorial": "a shape other than the model's",
    "connectors.x.entitlements": "a plan name or an extra field",
    "connectors.x.governance": "a shape other than the model's",
    "connectors.x.jobs": "a shape other than the model's",
    "connectors.x.reply.confirmed_limits": "a posting limit nobody confirmed",
    "connectors.x.reply.filtered_stream": "the stream on: it stays off",
    "connectors.x.reply.fixed_rules": "a malformed rule could release a prohibited automatic reply",
    "connectors.x.reply.subjects": "a damaged card could drop its reply rules",
    "connectors.x.reply.max_replies_per_thread": "a thread with no limit",
    "connectors.x.reply.owner_override": "written only by its own switch, every generic write refused",
    "connectors.x.reply.summoner_ids": "every write: identities come only from received mentions",
    "containers.engine": "an engine this machine does not have sends every docker call nowhere",
    "cron.catchup_minutes": "outside the scheduler's bounds (SCH-E06, E14, S05)",
    "cron.max_jobs_per_tenant": "outside the scheduler's bounds",
    "cron.max_jobs_per_thread": "outside the scheduler's bounds",
    "cron.task_budget_seconds": "outside the scheduler's bounds",
    "cron.timezone": "a zone that does not exist",
    "documents.ocr.engine": "an engine the document policy cannot read stops every document job (Q02)",
    "embedding.api_key_env": "it may not name one of Kazma's own variables (FA-126)",
    "guard.telegram.chat_id": "a chat the guard cannot page",
    "knowledge.max_pages": "a page count past the ceiling",
    "knowledge.smart_search": "a switch that is neither yes nor no",
    "memory.share_local_and_cloud": "sharing local memories without a clear yes",
    "memory.tenant_mode": "a mode memory does not have",
    "memory.v2.relearn_emptied_facts": "a switch that is neither yes nor no",
    "models.details": "a context window below the floor trims every turn to nothing",
    "models.prices": "retired into models.details: every write is refused",
    "notifications.lifecycle.events": "an event nothing sends",
    "notifications.ops.channels": "a route no sender answers to",
    "notifications.ops.notices_to_chats": "a switch that is neither yes nor no",
    "safety.cloud_when_local_unavailable": "cloud access without a clear yes",
    "notifications.ops.telegram_bot": "a choice no sender reads",
    "notifications.ops.telegram_bot_chat": "a chat the alerts bot cannot send to",
    "notifications.ops.telegram_bot_token": "a token that is no bot's",
    "notifications.ops.telegram_group_chat": "a chat id Telegram cannot send to",
    "notifications.update_watch": "an unknown mode could send unwanted update alerts",
    "notifications.watch.email_to": "an address the observer cannot mail",
    "runs.runbooks": "an unknown kind or step switches nothing on and says nothing",
    "safety.cron_fire_without_hitl": "a switch that is neither yes nor no",
    "safety.install_edits_allowed": "a value that is neither yes nor no would open the install",
    "security.tool_integrity": "it would leave tools at Kazma's own level",
    "support.report_url": "an address that is not https",
    "swarm.task_retention_days": "not a whole number of days in range",
    "ui.nav_menu": "Settings hidden, a group the menu has not, an item placed twice",
    "workspace.home": "a folder inside the install, one holding it, or the data folder",
}


def _rule_changes(rules: set[str]) -> list[str]:
    changes = [f"{key} has a new rule: add it to VALIDATED in tests/test_setting_writes_validated.py, "
               "with what a bad value would do" for key in sorted(rules - set(VALIDATED))]
    changes += [f"{key} lost its rule in settings_validation._rules, so any value is written: put the rule back. "
                "If the setting was renamed, move the saved value first; if it is gone, remove it from VALIDATED"
                for key in sorted(set(VALIDATED) - rules)]
    return changes


def test_every_validated_setting_keeps_its_rule_and_its_name() -> None:
    changes = _rule_changes(set(_rules()))
    assert not changes, "\n  ".join(["", *changes])


def test_control_a_rule_lost_added_or_renamed_is_reported() -> None:
    renamed = set(VALIDATED) - {"cron.timezone"} | {"cron.zone"}
    new, lost = _rule_changes(renamed)
    assert new.startswith("cron.zone has a new rule") and lost.startswith("cron.timezone lost its rule")
    assert _rule_changes(set(VALIDATED)) == []


def test_a_key_the_table_spells_out_is_the_one_its_module_reads() -> None:
    """The rules name most keys by the owning module's constant. These are
    written out there, so the two could part."""
    from kazma_core.observability.ops_alerts import ALERTS_GROUP_KEY
    from kazma_core.x_api.entitlement import ENTITLEMENTS_KEY
    from kazma_core.x_api.limits import CONFIRMED, PINS, THREAD_LIMIT
    from kazma_ui.nav_menu import NAV_MENU_KEY

    assert {ALERTS_GROUP_KEY, ENTITLEMENTS_KEY, CONFIRMED, PINS, THREAD_LIMIT, NAV_MENU_KEY} <= set(_rules())


# ── the TUI's client: an answered refusal is not "no server" ───────────────


def _serve(monkeypatch, handler) -> None:
    monkeypatch.setattr(local_api, "candidate_api_bases", lambda: ["http://127.0.0.1:9"])
    real = httpx.Client

    def client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", client)


def test_a_refusal_from_the_server_is_raised_as_one(monkeypatch) -> None:
    _serve(monkeypatch, lambda req: httpx.Response(400, json={"detail": "Invalid timezone 'Mars/Olympus'"}))
    with pytest.raises(local_api.LocalApiRefused) as caught:
        local_api.request_json("PUT", "/api/settings/single", payload={"key": "cron.timezone"})
    assert caught.value.status == 400 and "Mars/Olympus" in caught.value.detail


def test_no_server_is_still_a_plain_runtime_error(monkeypatch) -> None:
    def down(req):
        raise httpx.ConnectError("refused", request=req)

    _serve(monkeypatch, down)
    with pytest.raises(RuntimeError) as caught:
        local_api.request_json("GET", "/api/settings")
    assert not isinstance(caught.value, local_api.LocalApiRefused)


# ── the TUI's Settings panel ───────────────────────────────────────────────


@pytest.fixture
def panel():
    from kazma_tui.settings_panel import SettingsPanel

    return SettingsPanel()


def test_the_tui_saves_through_the_server_with_its_payload(monkeypatch, panel) -> None:
    sent = []

    def request_json(method, path, *, payload=None, timeout=8.0):
        sent.append((method, path, payload))
        return {"status": "ok"}

    monkeypatch.setattr(local_api, "request_json", request_json)
    assert panel._persist_setting("agent.language", "ar", "agent") == "server"
    assert sent == [("PUT", "/api/settings/single", {"key": "agent.language", "value": "ar", "category": "agent"})]


def test_the_tui_never_writes_what_the_server_refused(monkeypatch, panel) -> None:
    def request_json(method, path, *, payload=None, timeout=8.0):
        raise local_api.LocalApiRefused("Invalid timezone 'Mars/Olympus'", 400)

    writes = []
    monkeypatch.setattr(local_api, "request_json", request_json)
    monkeypatch.setattr("kazma_core.config_store.get_config_store", lambda: _Recorder(writes))
    with pytest.raises(local_api.LocalApiRefused):
        panel._persist_setting("cron.timezone", "Mars/Olympus", "cron")
    assert writes == []


def test_with_no_server_the_tui_writes_locally_through_the_same_check(monkeypatch, panel) -> None:
    def request_json(method, path, *, payload=None, timeout=8.0):
        raise local_api.LocalApiUnreachable("Kazma server is not running on this machine")

    writes = []
    monkeypatch.setattr(local_api, "request_json", request_json)
    monkeypatch.setattr("kazma_core.config_store.get_config_store", lambda: _Recorder(writes))
    assert panel._persist_setting("swarm.task_retention_days", "14", "anything") == "local"
    assert writes == [("swarm.task_retention_days", 14, "swarm")]
    with pytest.raises(SettingRejected):
        panel._persist_setting("cron.timezone", "Mars/Olympus", "cron")
    with pytest.raises(SettingRejected):
        panel._persist_setting("backups.offsite.provider", "dropbox", "backups")
    assert len(writes) == 1


class _Recorder:
    def __init__(self, writes: list) -> None:
        self.writes = writes

    def set(self, key, value, category="general") -> None:
        self.writes.append((key, value, category))
