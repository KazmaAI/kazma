"""Back up and restore Settings, keeping the owner's keys.

Settings -> System ("Download backup", "Restore backup...") and Settings ->
Import/Export share this module.

**A backup** (:func:`backup_text`) holds what a restore can use and nothing
else: every setting the install stores -- the settings database's rows, not
kazma.yaml's defaults, so a restore never pins an old default -- one row per
key, with keys as their ``vault://`` references. Kazma's running state and
every credential (the sign-in secret, the password, signed-in browsers, who
may use the install) are left out: a restore never writes them, so a backup
has no reason to carry them. A key kept in plain text (no vault) and a
password inside a URL are written as ``****``.

**A restore** (:func:`_plan_restore`, then :func:`_apply_restore`):

- writes only harmless settings directly. Each other change waits for explicit confirmation;
- checks the backup's settings, each through the check the Settings page
  applies (:mod:`kazma_core.settings_validation`); a value the page would
  refuse is listed, never written;
- never writes Kazma's running state or a credential;
- joins keys only with their saved address or the named service's built-in address;
  lists keys to enter again and skips changes that would redirect an environment key;
- adds nobody to a list of who may use Kazma, and reports the backup's names;
- merges list settings whose entries have names (providers, MCP servers,
  mail accounts) by name, and mappings by field: an entry or field added
  since the backup stays;
- restores the learned Soul only where the install has none;
- leaves a default boot has retired (:mod:`kazma_core.config_defaults`) as
  it is now;
- deletes nothing.

**Other spaces** (Spaces S1-28): once Spaces is enforced the Settings file
is the admin's, so it holds the install's settings and the owner's space's
own, never another space's (:func:`_held_by_another_space`: a
``tenant.<id>.`` key of a space but the owner's, and the documents that keep
every space's entry, such as their Souls), and a restore never writes one --
an older file must not write into a member's space or bring back an erased
one. A space's settings travel with the whole install (the universal backup,
a migration bundle), beside the identity store that says whose they are.

``_plan_restore`` only reads: the page shows its plan and writes only after the
owner confirms that plan (its ``digest``). ``_apply_restore`` writes it in one
``batch_set`` and keeps an undo record (:data:`UNDO_KEY`):
:func:`_plan_undo` / :func:`_apply_undo` put back what the restore changed,
except a key, which stays. ``tests/test_settings_restore_classes.py`` fails
on a settings key product code writes that :data:`KEY_RULES` does not name.
"""

from __future__ import annotations

import copy
import functools
import hashlib
import json
import logging
import os
import re
import sqlite3
from collections import ChainMap
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import yaml

from kazma_core import mcp_servers_store as mcp
from kazma_core.config_defaults import RETIRED_DEFAULTS, same_value
from kazma_core.config_store import (
    _MOVED_KEYS,
    ConfigRevisionConflict,
    _pointer_made_here,
    _said,
    _Veto,
    is_masked_secret_placeholder,
    is_sensitive_config_key,
    is_vault_ref,
    vaulted_paths,
)
from kazma_core.security.key_places import ENTRIES, GROUPS, entry_place, group_place
from kazma_core.security.url_credentials import display_address, mask_url_credentials, same_address, url_has_credentials
from kazma_core.settings_shown import plain, spelled
from kazma_core.settings_names import FREE, READ, WHOLE, takes_free_names
from kazma_core.settings_places import VaultUnreadable, at_its_mail_service, built_in, open_vault, own_places, remembered, shown_address
from kazma_core.settings_validation import OFFSITE_NEW_SERVER, SettingRejected, base_key, check_offsite_server, validate_setting
from kazma_core.url_utils import url_is_this_pc

__all__ = [
    "BACKUP_MARKER",
    "CREDENTIAL",
    "KEY_RULES",
    "LEARNED",
    "MAX_BACKUP_BYTES",
    "RUNTIME",
    "SETTING",
    "UNDO_KEY",
    "KeyRule",
    "NotABackup",
    "PlanChanged",
    "RestorePlan",
    "UndoPlan",
    "backup_text",
    "classify",
    "restore",
    "undo",
]

logger = logging.getLogger(__name__)

SETTING, RUNTIME, CREDENTIAL, LEARNED = "setting", "runtime", "credential", "learned"

#: The first key of a backup this module writes, and its format.
BACKUP_MARKER = "kazma_settings_backup"
_BACKUP_FORMAT = 1
#: What the last restore changed, for its undo. Kazma's own state: never
#: backed up or restored (it is under ``system.``).
UNDO_KEY = "system.settings.restore_undo"
#: The largest backup a restore reads.
MAX_BACKUP_BYTES = 10 * 1024 * 1024
#: The most values a backup may hold: a YAML alias bomb is small text and an
#: enormous walk.
_MAX_NODES = 200_000
_MASK = "****"
#: The field that names an entry of each list that keeps keys.
_NAME_FIELD = {"providers.list": "name", mcp.CONFIG_KEY: "name", "email.accounts": "alias"}
#: The other settings that are a list of mappings, and the fields that can name an entry of theirs.
_OTHER_LISTS = frozenset({"connectors.x.reply.subjects", "models.registry", "pipelines.quick", "pipelines.standard",
                          "saas.tenants", "swarm.workers", "workspace.extra_roots"})
_ENTRY_NAME_FIELDS = ("name", "alias", "id")
_MISSING: Any = object()


@dataclass(frozen=True)
class KeyRule:
    """How backup and restore treat the keys under ``pattern``.

    ``pattern`` is a whole key, or a prefix ending in ``.``; the longest
    matching rule decides. A key no rule names is a setting (every value
    kazma.yaml ships is one); ``tests/test_settings_restore_classes.py``
    requires every key product code writes to be named here."""

    pattern: str
    kind: str
    why: str
    harmless: bool = False


KEY_RULES: tuple[KeyRule, ...] = (
    # ── Kazma's own state: not in a backup; what the install holds stays ──
    KeyRule("system.", RUNTIME, "boot and stop stamps, the installs sharing this store, "
            "retired-default markers, installed extras, the health check's canary, "
            "the last restore's undo record"),
    KeyRule("active_thread.", RUNTIME, "the chat each chat-app sender is on"),
    KeyRule("session.", RUNTIME, "who owns each chat, and where it was last used"),
    KeyRule("long_task.", RUNTIME, "a chat's next-task preset"),
    KeyRule("yolo.", RUNTIME, "a chat's YOLO window"),
    KeyRule("plan_mode.", RUNTIME, "a chat's plan mode"),
    KeyRule("hitl_grant.", RUNTIME, "approvals given for a chat's tools"),
    KeyRule("task_grant.", RUNTIME, "approvals given for one task"),
    KeyRule("path_grant.", RUNTIME, "folders granted to one chat"),
    KeyRule("path_grant_index.", RUNTIME, "the index of a chat's folder grants"),
    KeyRule("hitl.last_stale_notice.", RUNTIME, "when a chat was last told its card expired"),
    KeyRule("gateway.private_notices", RUNTIME, "the refused chat-app senders told today that the bot "
            "is private (kazma_gateway.sender_rule: at most once a day each)"),
    KeyRule("swarm.approval.", RUNTIME, "a swarm task's shared approval"),
    KeyRule("swarm.breaker.", RUNTIME, "circuit-breaker state and probe leases"),
    KeyRule("registry.active_chat_model", RUNTIME, "a mirror of the model in use"),
    KeyRule("registry.discovered_models", RUNTIME, "models found at providers; found again"),
    KeyRule("registry.model_details.", RUNTIME,
            "what each provider's model list said about its models (providers stage 3); found again"),
    KeyRule("chat.models", RUNTIME, "each chat app's own model (providers stage 3: /model)"),
    KeyRule("registry.key_state.", RUNTIME,
            "which of a provider's keys rest after a failure (providers stage 4); fingerprints only"),
    KeyRule("registry.provider_health_sweep", RUNTIME, "when the background provider check last ran"),
    KeyRule("registry.provider_check.", RUNTIME, "each provider's last background check (providers stage 4)"),
    KeyRule("workspace.selected_path", RUNTIME, "the folder last selected; it follows the workspace in use"),
    KeyRule("embedding.rebuild_status", RUNTIME, "a memory rebuild's progress"),
    KeyRule("kb.ingest_jobs", RUNTIME, "Knowledge Library crawl jobs"),
    KeyRule("acquisition.allowances", RUNTIME, "request reservations and cached service balances; restoring older values could reopen spent allowances"),
    KeyRule("acquisition.allowances_revision", RUNTIME, "conditional-write revision for request reservations"),
    KeyRule("acquisition.origins", RUNTIME, "durable origin leases and cooldowns"),
    KeyRule("acquisition.origins_revision", RUNTIME, "origin conditional-write revision"),
    KeyRule("acquisition.robots", RUNTIME, "durable robots rules and lookup ownership"),
    KeyRule("acquisition.robots_revision", RUNTIME, "robots conditional-write revision"),
    KeyRule("acquisition.outputs", RUNTIME, "standalone output reservations; never rewind uncertain writes"),
    KeyRule("acquisition.outputs_revision", RUNTIME, "standalone output conditional-write revision"),
    KeyRule("acquisition.artifacts", RUNTIME, "retained artifact storage reservations"),
    KeyRule("acquisition.artifacts_revision", RUNTIME, "artifact conditional-write revision"),
    KeyRule("acquisition.crawls", RUNTIME, "the crawl journal before one row per job (moved in at the first read)"),
    KeyRule("acquisition.crawls_revision", RUNTIME, "conditional-write revision for crawl admission"),
    KeyRule("acquisition.crawl.", RUNTIME, "durable crawl effects and ownership, one row and revision per job; "
            "restoring a journal could repeat requests or indexing"),
    KeyRule("acquisition.monitor", RUNTIME, "research/crawl alerts already raised and whether each was "
            "delivered; restoring an older ledger would raise them again"),
    KeyRule("acquisition.monitor_revision", RUNTIME, "conditional-write revision for the alert ledger"),
    KeyRule("acquisition.canary", RUNTIME, "the daily crawl check's last outcome; an older one would "
            "hide a failure or announce a recovery that did not happen"),
    KeyRule("research.papers_index", RUNTIME, "papers research found"),
    KeyRule("memory.v2.last_reconsolidation", RUNTIME, "when reconsolidation last ran"),
    KeyRule("memory.v2.mirror_full_verify", RUNTIME, "when the memory mirror was last compared in full"),
    KeyRule("memory.v2.mirror_verify_result", RUNTIME, "what the memory mirror's last full comparison found"),
    KeyRule("memory.v2.graph_sync", RUNTIME, "what the Neo4j graph copy's last full comparison found, "
            "and whether one is due; an older one would skip a comparison a restore needs"),
    KeyRule("memory.v2.graph_keys", RUNTIME, "whether the Neo4j graph copy's nodes all have their key; "
            "an older one would make writes find nodes by key while some have none"),
    KeyRule("memory.v2.rehydrate", RUNTIME, "the recovery sweep's progress"),
    KeyRule("memory.v2.turn_reconcile", RUNTIME, "the turn reconcile's last report (its cursor is in memory_state.db)"),
    KeyRule("observability.daily_digest.last_sent", RUNTIME, "when the daily digest was last sent"),
    KeyRule("observability.firing_ledger.last_run", RUNTIME, "when the weekly report last ran"),
    KeyRule("backup.restore_drill.", RUNTIME, "when the restore drill last ran"),
    KeyRule("web_session_seen", RUNTIME, "when each signed-in browser was last used: about "
            "sessions a restore never brings back"),
    KeyRule("auth.oidc.", RUNTIME, "single sign-ons in progress (auth.oidc.pending), and the "
            "one-at-a-time keys an older build kept (state, state_exp, pkce_verifier)"),
    KeyRule("auth.oauth.", RUNTIME, "GitHub, Google and Microsoft sign-ins in progress "
            "(auth.oauth.pending, kazma_core.security.oauth_attempts)"),
    KeyRule("self_improvement.pending_evolution", RUNTIME, "Soul changes waiting for review"),
    # ── Credentials: not in a backup, never restored ──────────────────────
    KeyRule("security.", CREDENTIAL, "the sign-in secret and the disclosure key"),
    KeyRule("security.tool_integrity", CREDENTIAL,
            "whether tools run at Windows' Low integrity level (security.low_integrity): a "
            "restore never changes it -- an older backup must not let tools write Kazma's "
            "install again, nor turn it on where no folder is labelled"),
    KeyRule("security.execution.document_worker_isolation", CREDENTIAL,
            "where untrusted documents run (process or container): part of the execution "
            "policy, which a restore never changes -- an older backup must not move "
            "documents out of their containers"),
    KeyRule("security.cloudflare_access", CREDENTIAL,
            "whether Kazma checks Cloudflare Access's signed pass, for which team and application "
            "(security.cloudflare_access): a restore never turns the check off, nor on with an "
            "older address"),
    KeyRule("account.", CREDENTIAL, "the owner's sign-in: name, password, API tokens"),
    KeyRule("web_session.", CREDENTIAL, "signed-in browsers: a restore must never bring back "
            "a session that was signed out"),
    KeyRule("platform.users", CREDENTIAL, "who may use this install, and their roles"),
    KeyRule("identity.registry", CREDENTIAL, "the identity store: accounts, spaces and who is "
            "in which; an older backup must not bring back a removed account"),
    KeyRule("identity.enforced", CREDENTIAL, "whether this install enforces Spaces; a restore "
            "never switches it off"),
    KeyRule("identity.link_codes", CREDENTIAL, "the codes that link a chat-app account (their "
            "hashes, ten minutes each): a restore never brings back a used one"),
    KeyRule("identity.invitations", CREDENTIAL, "the invitation links (their hashes, a few days "
            "each): a restore never brings back a used or revoked one"),
    KeyRule("identity.chat_spaces", CREDENTIAL, "the space each chat-app chat works in, and who "
            "bound a group to its space: a restore never moves a chat into another space"),
    KeyRule("notifications.push.vapid_private_key", CREDENTIAL, "the key push messages are signed with"),
    KeyRule("notifications.push.vapid_public_key", CREDENTIAL, "the browsers' half of that key"),
    KeyRule("notifications.push.subscriptions", CREDENTIAL, "the browsers' push addresses, bound to "
            "this install's signing key; a browser subscribes again by itself"),
    KeyRule("agent.hooks", CREDENTIAL, "Only this install chooses programs run at each tool call"),
    KeyRule("mcp.command_key_yes", CREDENTIAL, "Only the person may approve a command-line key"),
    KeyRule("mcp.oauth.", CREDENTIAL, "MCP servers' sign-ins: a disconnected server stays disconnected"),
    KeyRule("connectors.x.oauth2.access_token", CREDENTIAL, "the Sign in with X token: an X "
            "sign-in the owner signed out of stays signed out"),
    KeyRule("connectors.x.oauth2.refresh_token", CREDENTIAL, "what renews the Sign in with X token"),
    KeyRule("connectors.x.oauth2.expires_at", CREDENTIAL, "when the Sign in with X token runs out"),
    KeyRule("connectors.x.oauth2.account", CREDENTIAL, "who signed in with X and what they granted"),
    KeyRule("connectors.x.governance", RUNTIME, "a restore must never lift a newer X pause or release held work"),
    KeyRule("connectors.x.drafting.editorial", RUNTIME, "restoring settings cannot reapprove withdrawn X sources"),
    KeyRule("connectors.x.jobs", RUNTIME, "job authority must be reviewed for the connected X account"),
    KeyRule("connectors.x.reply.fixed_rules", SETTING, "X automatic reply rules"),
    KeyRule("connectors.x.reply.subjects", SETTING, "X subject cards and reply rules"),
    KeyRule("connectors.x.reply.max_replies_per_thread", SETTING, "X replies per person and thread in 24 hours"),
    KeyRule("connectors.x.reply.summoner_ids", RUNTIME, "trusted identities belong to the receiving X account"),
    KeyRule("connectors.x.reply.confirmed_limits", RUNTIME, "a restore never raises X limits"),
    KeyRule("connectors.x.reply.owner_override", RUNTIME, "the owner's override of the X release "
            "qualification (x_api.owner_override): accepted by the admin on its own switch; a restore "
            "or an import never turns it on"),
    KeyRule("connectors.x.entitlements", RUNTIME, "the last X entitlement probe: allowed, 403 or 429 "
            "for mentions, recent search and stream rules; a restore must not overwrite a newer probe"),
    KeyRule("connectors.x.capabilities", RUNTIME, "the last media and note-write check; a restore "
            "must not replay allowed without a new probe"),
    # ── Learned: restored only where the install has none ────────────────
    KeyRule("self_improvement.agent_evolution", LEARNED, "the Soul Kazma learned"),
    KeyRule("self_improvement.space_evolution", LEARNED, "the Soul of each space but the owner's"),
    # ── Settings product code writes (named so the class gate sees them) ──
    KeyRule("acquisition.canary_settings", SETTING, "the daily crawl check: on or off, the page it crawls "
            "and the words it must find"),
    KeyRule("acquisition.monitor_settings", SETTING, "research/crawl alerts: on or off, the stall and "
            "low-credit thresholds, completion notices"),
    KeyRule("agent.language", SETTING, "the language Kazma answers in", harmless=True),
    KeyRule("agent.name", SETTING, "what Kazma is called", harmless=True),
    KeyRule("agent.rtl", SETTING, "text from right to left", harmless=True),
    KeyRule("voice.stt_language", SETTING, "the language spoken to Kazma", harmless=True),
    KeyRule("voice.tts_voice", SETTING, "the voice Kazma speaks with", harmless=True),
    KeyRule("agent.", SETTING, "how Kazma behaves: language, personality, commitment"),
    KeyRule("agent.turn_timeout_seconds", SETTING, "how long one running stretch of a turn may take "
            "(0: no limit; the environment's value wins)"),
    KeyRule("support.report_url", SETTING, "where problem reports go (empty: they are only saved here)"),
    KeyRule("a2a.enabled", SETTING, "whether other agents may call Kazma (A2A, read only)"),
    KeyRule("agent.turn_token_budget", SETTING, "how many tokens one chat turn may spend (0: no limit)"),
    KeyRule("agent.daily_cost_limit_usd", SETTING, "the most the model calls of one day may cost "
            "(0: no limit)"),
    KeyRule("agent.show_thinking", SETTING, "whether the web chat shows the model's thinking text", harmless=True),
    KeyRule("agent.task_runtime.enabled", SETTING, "whether the long-task runtime (TASK_CHECK, task_plan, budgets) is on"),
    KeyRule("agent.task_runtime.approval_wait_hours", SETTING, "hours a parked long task waits for approval before expiring"),
    KeyRule("agent.task_budget.", SETTING, "per-preset step, active-time, token, and USD budgets for long tasks"),
    KeyRule("agent_skills.enabled.", SETTING, "Agent Skills switched on or off"),
    KeyRule("appearance.", SETTING, "the interface's look", harmless=True),
    KeyRule("backups.", SETTING, "where and how often backups go"),
    KeyRule("checkpoints.retention_days", SETTING, "how long a chat's step history is kept"),
    KeyRule("connectors.", SETTING, "chat apps and integrations (their keys follow the key rule)"),
    KeyRule("context.", SETTING, "how much of a chat the model is given"),
    KeyRule("cron.timezone", SETTING, "the reminders' time zone", harmless=True),
    KeyRule("containers.engine", SETTING, "which container engine Kazma uses (its own, or "
            "Docker Desktop); a machine without that engine refuses it"),
    KeyRule("git.bot_identity.", SETTING, "whether, and under which name, the agent's commits carry "
            "Kazma's bot identity (the GitHub App sets it on, Disconnect off)"),
    KeyRule("guard.telegram.chat_id", SETTING, "the Telegram chat the guard pages when Kazma is "
            "down (Settings -> Alerts), and Kazma's direct alert fallback"),
    KeyRule("runs.runbooks", SETTING, "which automatic first steps the run supervisor may take "
            "on a stuck or failed run (all off by default)"),
    KeyRule("cron.catchup_minutes", SETTING, "how late a scheduled job may still run after downtime"),
    KeyRule("cron.task_budget_seconds", SETTING, "how long a fired scheduled task may run"),
    KeyRule("cron.max_jobs_per_tenant", SETTING, "how many scheduled jobs an install may hold"),
    KeyRule("cron.max_jobs_per_thread", SETTING, "how many scheduled jobs one conversation may hold"),
    KeyRule("database.shared_store.acknowledged_peers", SETTING, "installs the owner said may share the store"),
    KeyRule("documents.", SETTING, "document processing: intake, OCR, workers, retention"),
    KeyRule("email.accounts", SETTING, "extra mail accounts (back only where this vault still holds the sign-in)"),
    KeyRule("email.accounts_by_space", CREDENTIAL, "the extra mail accounts of every space but the owner's "
            "(Spaces S1-17): whose they are is the identity store's, so a backup carries them only "
            "with it (S1-28)"),
    KeyRule("embedding.", SETTING, "the embedding model memory and the Knowledge Library use"),
    KeyRule("knowledge.", SETTING, "Knowledge Library search and crawl page limit"),
    KeyRule("llm.", SETTING, "the LLM connection kazma.yaml or the environment sets"),
    KeyRule("logging.", SETTING, "log levels"),
    KeyRule("mcp.servers", SETTING, "MCP servers (merged by name; their keys follow the key rule)"),
    KeyRule("mcp.removed_servers", SETTING, "MCP servers removed from a page that kazma.yaml still "
            "lists (the running server never writes kazma.yaml)"),
    KeyRule("memory.", SETTING, "memory settings"),
    KeyRule("memory.share_local_and_cloud", SETTING, "permission to use local memories in cloud chats"),
    KeyRule("models.", SETTING, "model profiles and per-task defaults"),
    KeyRule("models.prices", SETTING, "the owner's model prices before 2026-12-05: a restore moves them "
            "into models.details (kazma_core.model_details.fold_retired_prices), never back here"),
    KeyRule("notifications.", SETTING, "which messages go where"),
    KeyRule("providers.", SETTING, "LLM providers (merged by name; their keys follow the key rule)"),
    KeyRule("proxy.", SETTING, "the scraping proxy (its password follows the key rule)"),
    KeyRule("registry.active_model", SETTING, "the model chosen"),
    KeyRule("registry.active_provider", SETTING, "the provider chosen"),
    KeyRule("safety.", SETTING, "approval and safety settings"),
    KeyRule("safety.cloud_when_local_unavailable", SETTING, "permission to use cloud services"),
    KeyRule("shortcuts", SETTING, "keyboard shortcuts", harmless=True),
    KeyRule("skills.", SETTING, "skills switched on or off, and their settings"),
    KeyRule("swarm.output_target", SETTING, "where swarm results go"),
    KeyRule("swarm.task_retention_days", SETTING, "how long finished swarm tasks are kept"),
    KeyRule("time_travel.", SETTING, "snapshot retention"),
    KeyRule("tools.", SETTING, "tools switched on or off, and their settings"),
    KeyRule("storage.engine", SETTING, "legacy setting in older backups"),
    KeyRule("storage.path", SETTING, "legacy setting in older backups"),
    KeyRule("storage.vector_dim", SETTING, "legacy setting in older backups"),
    KeyRule("ui.title", SETTING, "legacy setting in older backups", harmless=True),
    KeyRule("ui.rtl", SETTING, "legacy setting in older backups", harmless=True),
    KeyRule("swarm.default_pattern", SETTING, "legacy setting in older backups", harmless=True),
    KeyRule("swarm.auto_route", SETTING, "legacy setting in older backups"),
    KeyRule("ui.nav_menu", SETTING, "each person's side menu: groups, order, names, hidden items", harmless=True),
    KeyRule("voice.", SETTING, "voice input and output"),
    KeyRule("voice.stt.whose.", LEARNED, "whose each kept speech key is"),
    KeyRule("workspace.extra_roots", SETTING, "folders granted outside the workspace"),
    KeyRule("workspace.home", SETTING, "the projects folder: where Kazma creates and clones projects"),
)


def _matches(pattern: str, key: str) -> bool:
    if pattern.endswith("."):
        return key.startswith(pattern)
    return key == pattern or key.startswith(pattern + ".")


def _rule_for(key: str) -> KeyRule | None:
    """The rule that decides *key* (tenant prefix ignored), or None."""
    base = base_key(key)
    best: KeyRule | None = None
    for rule in KEY_RULES:
        if _matches(rule.pattern, base) and (best is None or len(rule.pattern) > len(best.pattern)):
            best = rule
    return best


def classify(key: str) -> str:
    """``setting``, ``runtime``, ``credential`` or ``learned``."""
    rule = _rule_for(key)
    return rule.kind if rule else SETTING


def decides(key: str) -> str:
    """A new setting always waits, even if it has no specific group yet."""
    base, rule = base_key(key), _rule_for(key)
    if rule and rule.harmless:
        return ""
    if _WHO_MAY.fullmatch(base) or base == "a2a.enabled":
        return "who"
    if base.startswith(("mcp.", "agent_skills.", "containers.", "skills.", "tools.", "agent.hooks.")):
        return "programs"
    if base.startswith(("llm.", "registry.", "providers.", "models.saved.", "models.defaults.", "models.registry",
                        "connectors.", "notifications.", "proxy.", "embedding.", "email.", "voice.", "memory.embedding.",
                        "memory.backends.", "backups.", "search.", "support.report_url", "swarm.output_target")):
        return "where"
    return "safety"


class NotABackup(ValueError):
    """The text is not something a restore can read; the message says why."""


# ── reading the store ───────────────────────────────────────────────────────


def _stored_rows(store: Any) -> tuple[dict[str, Any], dict[str, str]]:
    """Every stored row as it is on disk (references unresolved), and its
    category."""
    rows: dict[str, Any] = {}
    categories: dict[str, str] = {}
    for category, values in (store.get_all() or {}).items():
        for key, value in (values or {}).items():
            rows[key] = value
            categories[key] = category
    return rows, categories


def _decode(value: Any) -> tuple[Any, bool]:
    """A container stored as JSON text (``mcp.servers``) as the container, and
    whether it was text; anything else as it is."""
    if isinstance(value, str) and value.lstrip()[:1] in ("[", "{"):
        try:
            return json.loads(value), True
        except ValueError:
            return value, False
    return value, False


def _same(a: Any, b: Any) -> bool:
    return same_value(_decode(a)[0], _decode(b)[0])


def _same_setting(key: str, merged: Any, current: Any) -> bool:
    """Whether *merged* (what the restore would store, in the setting's own
    form) is what the install already holds. A row written before its setting
    had a form counts as the value the setting makes of it: the text "true"
    is the switch on, and the preview listed it as a change every time."""
    if _same(merged, current):
        return True
    try:
        return _same(merged, validate_setting(key, current)[0])
    except SettingRejected:
        return False


def _present(value: Any) -> bool:
    return value is not _MISSING and value not in (None, "", [], {})


def _is_whole(key: str, rows: set[str]) -> bool:
    """A mapping at *key* is one stored value, not a branch of keys."""
    if key in rows:
        return True
    if any(row.startswith(key + ".") for row in rows):
        return False
    rule = _rule_for(key)
    return rule is not None and not rule.pattern.endswith(".") and rule.pattern == base_key(key)


def _flatten(node: dict[str, Any], rows: set[str], prefix: str = "") -> Iterator[tuple[str, Any]]:
    """A nested settings document as stored keys: a mapping at a key the
    store holds as one value stays one value; any other mapping is walked."""
    for name, value in node.items():
        key = f"{prefix}.{name}" if prefix else str(name)
        if isinstance(value, dict) and not _is_whole(key, rows):
            if value:
                yield from _flatten(value, rows, key)
            continue
        yield key, value


def _current(store: Any) -> tuple[dict[str, Any], dict[str, Any], dict[str, str]]:
    """(stored rows, every value in effect, row categories): in effect is what
    ``get()`` answers -- kazma.yaml's values with the stored rows over them."""
    rows, categories = _stored_rows(store)
    effective: dict[str, Any] = {}
    defaults = getattr(store, "yaml_defaults", None)
    shipped = defaults() if callable(defaults) else {}
    if isinstance(shipped, dict):
        effective.update(_flatten(shipped, set(rows)))
    effective.update(rows)
    return rows, effective, categories


# ── the backup ──────────────────────────────────────────────────────────────


def _arabic_credential_member(path: str) -> bool:
    """True when *path*'s last part is an Arabic credential name: a member of
    a setting kept as JSON text (``{"كلمة المرور": ...}``), which
    ``is_sensitive_config_key`` reads as English only (2026-12-06)."""
    from kazma_core.errors import is_arabic_credential_label

    return is_arabic_credential_label(path.rsplit(".", 1)[-1])


def _redact_backup_secrets(path: str, value: Any) -> Any:
    """*value* (stored under *path*) as a backup holds it: a key as its vault
    reference; a key kept in plain text, and a password inside a URL, as
    ``****``. Containers stored as JSON text are walked too (``mcp.servers``)."""
    if isinstance(value, dict):
        return {k: _redact_backup_secrets(f"{path}.{k}", v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_backup_secrets(path, item) for item in value]
    if not isinstance(value, str) or not value or is_vault_ref(value):
        return value
    inner, as_text = _decode(value)
    if as_text:
        return json.dumps(_redact_backup_secrets(path, inner), ensure_ascii=False)
    if is_sensitive_config_key(path) or _arabic_credential_member(path):
        return _MASK
    # The whole value a URL (its password masked), then a URL password inside
    # text and every token-shaped value (security.token_shapes): the file
    # leaves this machine.
    from kazma_core.security.url_credentials import mask_urls_in_text

    return mask_urls_in_text(mask_url_credentials(value))


def _kazma_version() -> str:
    try:
        from kazma_core.version import get_version

        return str(get_version())
    except (ImportError, OSError, ValueError):
        return ""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


#: The settings documents that keep one entry per space but the owner's.
_EVERY_SPACES = ("self_improvement.space_evolution", "email.accounts_by_space")


def _held_by_another_space(key: str) -> bool:
    """Whether *key* is another space's than the owner's, on an install that
    enforces Spaces: such a key is never in the admin's Settings file and
    never written by a restore (S1-28)."""
    from kazma_core.spaces.scope import OWNER_SPACE_ID, spaces_enforced

    if not spaces_enforced():
        return False
    if base_key(key) in _EVERY_SPACES:
        return True
    parts = key.split(".", 2)
    # ``tenant.<id>.<key>`` (base_key's shape): the space ``<id>``'s.
    return len(parts) > 2 and parts[0] == "tenant" and parts[1] != OWNER_SPACE_ID


def _backup_document(store: Any) -> dict[str, Any]:
    """What a backup holds (see the module docstring)."""
    rows, _categories = _stored_rows(store)
    settings: dict[str, Any] = {}
    omitted = []
    for key in sorted(rows):
        if classify(key) in (RUNTIME, CREDENTIAL) or _held_by_another_space(key):
            continue
        if mcp.unreadable_list(base_key(key), rows[key]):
            omitted.append(key)
            continue
        settings[key] = _redact_backup_secrets(base_key(key), rows[key])
    return {
        BACKUP_MARKER: _BACKUP_FORMAT,
        "created_at": _now(),
        "kazma_version": _kazma_version(),
        "settings": settings,
        **({"omitted_unreadable": omitted} if omitted else {}),
    }


def backup_text(store: Any, fmt: str = "yaml") -> str:
    """The backup as YAML (the default) or JSON text."""
    doc = _backup_document(store)
    if fmt == "json":
        return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"
    return yaml.safe_dump(doc, allow_unicode=True, sort_keys=False, default_flow_style=False)


# ── reading a backup ────────────────────────────────────────────────────────


def _count_nodes(node: Any, budget: list[int]) -> None:
    budget[0] -= 1
    if budget[0] < 0:
        raise NotABackup("This file holds far more values than a settings backup; nothing was read.")
    if isinstance(node, dict):
        for value in node.values():
            _count_nodes(value, budget)
    elif isinstance(node, list):
        for value in node:
            _count_nodes(value, budget)


@dataclass
class _Document:
    rows: dict[str, Any] | None
    nested: dict[str, Any] | None
    meta: dict[str, Any]


def _read(text: str) -> _Document:
    if len(text.encode("utf-8", errors="replace")) > MAX_BACKUP_BYTES:
        raise NotABackup("The file is larger than a settings backup can be (10 MB).")
    data: Any = _MISSING
    if text.lstrip()[:1] in ("{", "["):
        try:
            data = json.loads(text)
        except ValueError:
            data = _MISSING
    if data is _MISSING:
        try:
            data = yaml.safe_load(text)
        except (yaml.YAMLError, ValueError, RecursionError):
            raise NotABackup("The file is not YAML or JSON.") from None
    if not isinstance(data, dict) or not data:
        raise NotABackup("The file holds no settings (a backup is a YAML or JSON mapping).")
    try:
        _count_nodes(data, [_MAX_NODES])
    except RecursionError:
        raise NotABackup("The file nests deeper than a settings backup does.") from None
    if BACKUP_MARKER in data:
        fmt = data.get(BACKUP_MARKER)
        settings = data.get("settings")
        if not isinstance(fmt, int) or isinstance(fmt, bool) or fmt < 1:
            raise NotABackup("The file names a backup format Kazma does not know.")
        if fmt > _BACKUP_FORMAT:
            raise NotABackup("The backup was made by a newer Kazma; update Kazma to restore it.")
        if not isinstance(settings, dict):
            raise NotABackup("The backup holds no settings.")
        meta = {
            "format": "backup",
            "created_at": str(data.get("created_at") or ""),
            "kazma_version": str(data.get("kazma_version") or ""),
        }
        return _Document({str(k): v for k, v in settings.items()}, None, meta)
    groups = list(data.values())
    if all(isinstance(g, dict) for g in groups) and any("." in str(k) for g in groups for k in g):
        # Settings -> Import/Export's earlier export: stored keys grouped by category.
        rows: dict[str, Any] = {}
        for group in groups:
            rows.update({str(k): v for k, v in group.items()})
        return _Document(rows, None, {"format": "grouped"})
    return _Document(None, data, {"format": "nested"})


# ── the plan ────────────────────────────────────────────────────────────────


@dataclass
class RestorePlan:
    """The page receives only the masked display values, never raw writes."""

    file: str = ""
    sections: list[str] = field(default_factory=list)
    waiting: list[tuple[str, Any, str]] = field(default_factory=list, repr=False)
    shown: list[dict[str, Any]] = field(default_factory=list, repr=False)
    new_computer: bool = False
    messages: list[dict[str, str]] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)
    reviewed: dict[str, Any] = field(default_factory=dict, repr=False)
    writes: list[tuple[str, Any, str]] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    lists: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    unchanged: int = 0
    kept_runtime: list[str] = field(default_factory=list)
    kept_credentials: list[str] = field(default_factory=list)
    kept_keys: list[str] = field(default_factory=list)
    kept_learned: list[str] = field(default_factory=list)
    kept_retired: list[str] = field(default_factory=list)
    keys_restored: list[str] = field(default_factory=list)
    keys_to_reenter: list[str] = field(default_factory=list)
    refused: dict[str, str] = field(default_factory=dict)
    #: The address that each of ``keys_to_reenter`` is for, where it has one.
    enter_for: dict[str, str] = field(default_factory=dict)
    #: ``list -> names`` the backup lets in and this install does not.
    left_out: dict[str, list[str]] = field(default_factory=dict)
    not_selected: int = 0
    kept_other_spaces: list[str] = field(default_factory=list)

    @property
    def digest(self) -> str:
        return self._digest("first", self.writes + self.waiting, UNDO_KEY)

    @property
    def waiting_digest(self) -> str:
        return self._digest("waiting", self.waiting)

    def _digest(self, step: str, writes: list[tuple[str, Any, str]], *also: str) -> str:
        keys = {key for key, _, _ in writes}.union(also)
        payload = json.dumps([step, self.file, self.sections, self.messages, self.new_computer, self.shown, writes,
                              {k: v for k, v in self.reviewed.items() if k in keys}], default=str, sort_keys=True)
        return hashlib.sha256(payload.encode()).hexdigest()

    def summary(self) -> dict[str, Any]:
        return {
            "backup": {k: plain(str(v)) for k, v in self.meta.items()},
            "waiting": self.shown,
            "waiting_digest": self.waiting_digest,
            "messages": self.messages,
            "new_computer": self.new_computer,
            "changed": spelled(sorted(self.changed)),
            "lists": spelled(self.lists),
            "unchanged": self.unchanged,
            "kept": {
                "runtime": len(self.kept_runtime),
                "credentials": len(self.kept_credentials),
                "keys": len(self.kept_keys),
                "learned": len(self.kept_learned),
                "retired_defaults": len(self.kept_retired),
                "other_spaces": len(self.kept_other_spaces),
            },
            "kept_keys": spelled(sorted(self.kept_keys)),
            "keys_restored": spelled(sorted(self.keys_restored)),
            "keys_to_reenter": spelled(sorted(self.keys_to_reenter)),
            "enter_for": spelled(self.enter_for),
            "refused": spelled(self.refused),
            "left_out": spelled(self.left_out),
            "not_selected": self.not_selected,
            "digest": self.digest,
        }


#: Fields that say where an entry's keys are sent (beside the command line, for a server started here).
_PLACE_FIELD = re.compile(r"(^|_)(url|uri|dsn|host|port|endpoint)$|^(type|transport|cwd|env)$")
_NOT_READ = "not a setting this build reads"
#: A part of an entry's name that reads as the place of a key inside another entry.
_KEY_PART = re.compile(r"\.(api_keys|secret_headers|env|auth|headers|command|args)\.")
_SWITCH = re.compile(r"enabled|disabled|active|retired|trusted|connected|tls_verify|verify|ssl|starttls"
                     r"|(?:is|use|allow|force|require|supports)_\w+")
_OFFSITE_TLS = {"backups.offsite.webdav.tls_verify", "backups.offsite.ftp.require_tls"}
_APP_PROOF = re.compile(r"connectors\.([^.]+)\.(webhook_secret|app_secret|verify_token|token|bot_token|app_token)")
#: A key beside its address, outside a list: ``parent -> (the settings that stay together, the variables that
#: can hold the key)``. Off-site backups bind theirs (``check_offsite_server``).
_KEY_BESIDE: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "embedding": (("base_url", "api_key_env", "provider", "model", "dim", "revision"), ("KAZMA_EMBED_API_KEY",)),
    "llm": (("base_url",), ("CUSTOM_API_KEY", "OPENAI_API_KEY", "KAZMA_API_KEY")),
    "llm.gateway": (("url",), ("LITELLM_MASTER_KEY", "LITELLM_API_KEY", "KAZMA_LITELLM_KEY")),
    "memory.backends.embedder": (("base_url", "provider", "model", "dim"), ("KAZMA_EMBED_API_KEY",)),
    "memory.backends.graph": (("url", "provider", "user"), ("KAZMA_NEO4J_PASSWORD", "NEO4J_PASSWORD")),
    "memory.backends.vector": (("url", "provider"), ()),
    "memory.embedding": (("base_url", "api_key_env", "provider", "model", "dim", "revision"), ("KAZMA_EMBED_API_KEY",)),
    "proxy": (("host", "port", "provider", "username"), ()),
    "voice": (("stt_base_url",), ("NVIDIA_API_KEY", "NGC_API_KEY")),
    "voice.livekit": (("url",), ("LIVEKIT_API_KEY", "LIVEKIT_API_SECRET")),
    "voice.stt.whose": (("nvidia_base_url", "old_key"), ()),
}
#: The settings that make up each of those addresses, and the keys that go there (``key_places.GROUPS``).
_ADDRESSES = (*GROUPS, (("memory.embedding.provider", "memory.embedding.base_url"), ("embedding.api_key",)),
              (("voice.stt_base_url",), ("voice.stt.nvidia.api_key",)))
#: Who may use Kazma from a chat app, or whose chat is the owner's (``chat_links.OWNER_ID_KEYS``).
_WHO_MAY = re.compile(r"connectors\.[^.]+\.allowed_[^.]+|connectors\.discord\.guild_id"
                      r"|connectors\.telegram\.swarm_chat_id|guard\.telegram\.chat_id")


def _same_place(a: Any, b: Any) -> bool:
    """:func:`same_address`, also for a host or a port written alone."""
    one, two = (str("" if v is _MISSING or v is None else v).strip() for v in (a, b))
    return one == two or same_address(*(v if "://" in v or not v else f"//{v}" for v in (one, two)))


def _leads_elsewhere(address: str) -> str:
    return _said("settings.restore_key_address", "Skipped {address}. To use this destination, set it in Settings and enter its key there.", address=address)


def _launch(entry: dict[str, Any]) -> list[str]:
    """The command line an MCP server is started with, in either spelling."""
    parts = (entry.get("command") or [], entry.get("args") or [])
    return [str(word) for part in parts for word in (part if isinstance(part, list) else [part])]


def _program(entry: dict[str, Any]) -> tuple[Any, ...]:
    """The launch fields, including the argument inserted by mcp.command_key.checked_command."""
    auth = entry.get("auth")
    argument = auth if isinstance(auth, dict) and auth.get("type") == "arg" else None
    return (*(entry.get(k) or None for k in ("command", "args", "working_dir", "cwd")), argument)


def _stands_for_a_key(value: Any) -> bool:
    """A reference or stars, not a key the backup itself carries."""
    text = json.dumps(value, ensure_ascii=False, default=str)
    return "vault://" in text or is_masked_secret_placeholder(text)


def _named_entries(value: Any) -> tuple[list[Any], str, bool] | None:
    """A list setting whose entries all have a name: (entries, the field
    naming them, stored as JSON text)."""
    items, as_text = _decode(value)
    if not isinstance(items, list) or not items:
        return None
    for ident in _ENTRY_NAME_FIELDS:
        if all(isinstance(i, dict) and str(i.get(ident) or "").strip() for i in items):
            return items, ident, as_text
    return None


def _hides_a_key(value: list[Any]) -> bool:
    """Whether a list holds a key the backup hides. The store refuses its stars."""
    return is_masked_secret_placeholder(json.dumps(value, ensure_ascii=False))


def _entry_name(item: Any, ident: str) -> str:
    return str(item.get(ident) or "").strip() if isinstance(item, dict) else ""


def _entry_damage(item: dict[str, Any], now: dict[str, Any]) -> str:
    for field, value in item.items():
        if not isinstance(value, bool) and (_SWITCH.fullmatch(str(field)) or isinstance(now.get(field), bool)):
            return _said("settings.restore_entry_damaged",
                         "This entry is damaged in the backup: {field} must be true or false.", field=field)
    return ""


def _list_refused(base: str, value: Any) -> str:
    """Why the list *value* is not restored, or "": an entry has no name, or no reader here knows the list."""
    inner, ident = _decode(value)[0], _NAME_FIELD.get(base)
    if ident and not (isinstance(inner, list) and all(_entry_name(item, ident) for item in inner)):
        return _said("settings.restore_list_damaged", "The list {list} in this backup is damaged: an entry has no "
                     "{field}. The list here stays as it is.", list=base, field=ident)
    known = ident or base in _OTHER_LISTS or not isinstance(inner, list) or not any(isinstance(i, dict) for i in inner)
    return "" if known else _NOT_READ


def _setting_names() -> frozenset[str]:
    """Every setting this build reads (``settings_names``)."""
    from kazma_core.settings_validation import _rules

    return frozenset((*(rule.pattern for rule in KEY_RULES if not rule.pattern.endswith(".")), *_rules(),
                      *READ, *FREE, *_MOVED_KEYS, *(one.key for one in RETIRED_DEFAULTS)))


def _split(rows: dict[str, Any], names: frozenset[str]) -> Iterator[tuple[str, Any]]:
    """*rows*, each one that holds a branch as that branch's settings: every mapping that is not one value."""
    from kazma_core.settings_validation import _rules

    for key, value in rows.items():
        inner, base = _decode(value)[0], base_key(key)
        whole = (base in _NAME_FIELD or base in _OTHER_LISTS or base in WHOLE or base in _rules()
                 or _is_whole(key, set()) or takes_free_names(base))
        if isinstance(inner, dict) and not whole and (inner is value or any(n.startswith(base + ".") for n in names)):
            yield from _split({f"{key}.{name}": one for name, one in inner.items()}, names)
        else:
            yield key, value


class _Planner:
    def __init__(
        self,
        effective: dict[str, Any],
        categories: dict[str, str],
        vault_has: Callable[[str], bool | None],
        sections: frozenset[str] | None,
        names: frozenset[str] = frozenset(),
    ) -> None:
        self.effective = effective
        self.categories = categories
        self.vault_has = functools.cache(vault_has)
        self.sections = sections
        self.plan = RestorePlan()
        self.local_reference = False
        self.names = names
        self.staying: dict[str, str] = {}
        # Per entry or standalone key: destination digest, built-in match and safe preview text.
        self.at: dict[str, tuple[str, bool, str]] = {}
        self.remembered = functools.cache(remembered)
        #: Each entry's label and its path, part by part.
        self.entries: dict[str, str] = {}

    def _opens(self, ref: str) -> bool:
        return bool(self.vault_has(ref[len("vault://"):]))

    def _does_not_open(self, value: Any) -> bool:
        return isinstance(value, str) and is_vault_ref(value) and self.vault_has(value.strip()[len("vault://"):]) is None

    def _held_elsewhere(self, name: str, place: str) -> bool:
        """The vault holds the key *name* for another address than *place*, also where it can't open the key now."""
        return self.vault_has(name) is not False and self.remembered(name) != place

    def _holds_key(self, value: Any) -> bool:
        """The install holds a usable key here: not empty, not stars, and a
        reference that opens."""
        if value is _MISSING or value is None:
            return False
        if isinstance(value, str):
            text = value.strip()
            if not text or is_masked_secret_placeholder(text):
                return False
            return self._opens(text) if is_vault_ref(text) else True
        return bool(value)

    @staticmethod
    def _secretish(path: str, value: Any) -> bool:
        if value is _MISSING or value is None or isinstance(value, (dict, list)):
            return False
        if isinstance(value, str) and value and (
            is_vault_ref(value) or is_masked_secret_placeholder(value) or url_has_credentials(value)
        ):
            return True
        return is_sensitive_config_key(path)

    def _key_leaf(self, label: str, backup: Any, current: Any) -> Any:
        """A key: the one held now stays; the backup's comes back only where
        none is held and it opens here. ``_MISSING`` = nothing to store."""
        plan = self.plan
        if self._holds_key(current):
            if (
                _present(backup)
                and not is_masked_secret_placeholder(backup)
                and not _same(backup, current)
            ):
                plan.kept_keys.append(label)
            return current
        if not _present(backup):
            return current
        if self._keep_app_proof(label, backup):
            plan.kept_keys.append(label)
            return current
        if is_vault_ref(backup):
            # A reference reads the key of its own place only, and only for the address that key was typed for.
            slot = backup.partition("://")[2]
            comes = _pointer_made_here(slot, self._reference(label)) and self._opens(backup) and self._joins(label, backup)
        else:
            comes = not is_masked_secret_placeholder(backup) and not self._key_elsewhere(label)
        if not comes:
            self._ask(label)
            return current
        self.local_reference |= is_vault_ref(backup)
        plan.keys_restored.append(label)
        return backup

    def _reference(self, label: str) -> str:
        """The name this install's vault gives the key at *label*, made of the path's parts."""
        entry = max((one for one in self.entries if f"{label}.".startswith(f"{one}.")), key=len, default="")
        return self.entries.get(entry, "") + label[len(entry):]

    def _key_elsewhere(self, label: str) -> bool:
        """Whether the key at *label* is held here with no setting of it, or its address stays another one."""
        from kazma_core.providers import env_key_for

        parent, _, name = base_key(label).rpartition(".")
        variables = _KEY_BESIDE.get(parent, ((), ()))[1]
        if parent.startswith("providers.list:") and name == "api_key":
            variables = (env_key_for(parent.partition(":")[2]),)
        return self.vault_has(f"cfg:{self._reference(label)}") is not False or any(map(os.environ.get, variables)) or any(
            f"{label.rpartition('.')[0]}.{one}" in self.staying for one in _KEY_BESIDE.get(parent, ((), ()))[0])

    def _keep_app_proof(self, label: str, backup: Any) -> bool:
        from kazma_core.env_files import env_credential
        from kazma_core.spaces.chat_links import PLATFORMS

        proof = _APP_PROOF.fullmatch(base_key(label))
        if not proof or proof[1] not in PLATFORMS:
            return False
        app, field = proof.groups()
        # A pointer can put back this install's own proof, unless it would displace an environment value.
        pointer = is_vault_ref(backup)
        return bool(env_credential(f"{app}_{field}".upper()) or self._connected(app, environment_only=pointer)
                    or not pointer and self._has_secret(label))

    def _connected(self, app: str, *, environment_only: bool = False) -> bool:
        from kazma_core.env_files import env_credential

        for field in ("bot_token", "token", *(() if environment_only else ("app_token",))):  # it displaces no bot token
            name = f"connectors.{app}.{field}"
            if env_credential(f"{app}_{field}".upper()) or not environment_only and self._has_secret(name):
                return True
        return False

    def _has_secret(self, key: str) -> bool:
        return self._holds_key(self.effective.get(key)) or self.vault_has(f"cfg:{key}") is not False

    def _speech_owner_stays(self, key: str) -> bool:
        base = base_key(key)
        if not base.startswith("voice.stt.whose."):
            return False
        # An empty address belongs to the key too. Without the row a key joins only the place it was typed for.
        return key in self.staying or key in self.effective and any(
            self._has_secret(key.removesuffix(base) + name) for name in ("voice.stt.nvidia.api_key", "voice.stt_api_key"))

    def _people_stay(self, key: str, value: Any) -> bool:
        from kazma_core.spaces.chat_links import known_owner_ids, platform_user_id, split_ids

        app = base_key(key).split(".")[1]
        if isinstance(names := _decode(value)[0], dict):
            self.plan.refused[key] = _NOT_READ
            return True
        listed = (key, f"connectors.{app}.allowed_users")
        now = {platform_user_id(app, n) for k in listed for n in split_ids(_decode(self.effective.get(k))[0])}
        now.update(uid for uid, _ in known_owner_ids(self.effective, app))
        if not now and not self._connected(app):
            return False
        others = [n for n in split_ids(names) if platform_user_id(app, n) not in now]
        if others:
            self.plan.left_out[key] = list(dict.fromkeys(others))
        else:
            self.plan.unchanged += 1
        return True

    def _key_places(self, path: str, entry: dict[str, Any]) -> list[tuple[str, ...]]:
        """Where *entry* keeps a key. One in a command line is the person's to allow (``mcp.command_key``)."""
        from kazma_core.mcp.secrets import _secret_paths
        from kazma_core.provider_check import STORED_SECRET_FIELDS
        found = [(name,) for name, value in entry.items() if _present(value) and not _PLACE_FIELD.search(name)
                 and (name in STORED_SECRET_FIELDS or self._secretish(f"{path}.{name}", value))]
        return found + [at for at in _secret_paths(entry)
                        if at[0] in ("env", "auth", "headers") and _present(entry[at[0]][at[1]])]

    def _beside(self, label: str) -> tuple[str, frozenset[str] | None, str]:
        """The address beside the key at *label*, the service's own ones when it is one of them, and its words.
        None: no address goes with this key."""
        return self.at.get(max((one for one in self.at if f"{label}.".startswith(f"{one}.")), key=len, default=""), ("", None, ""))

    def _joins(self, label: str, value: Any) -> bool:
        place, ours, _leads = self._beside(label)
        notes = {self.remembered(name) for name in re.findall(r'vault://([^"\\]+)', json.dumps(value, ensure_ascii=False, default=str))}
        return ours is None or (notes <= ours | {"", place} if ours else bool(place) and notes == {place})

    def _filled(self, label: str, value: Any, held: Any) -> Any:
        """*value* of the file as the merge leaves it: where a key is held here, that one stands."""
        if isinstance(value, dict):
            held = held if isinstance(held, dict) else {}
            return {**held, **{name: self._filled(f"{label}.{name}", one, held.get(name)) for name, one in value.items()}}
        keeps = _hides_a_key(value) if isinstance(value, list) else self._secretish(label, value) or self._secretish(label, held)
        return held if keeps and _present(held) else value

    def _keys_lead_elsewhere(self, label: str, filled: dict[str, Any], now: dict[str, Any], place: str, ours: frozenset[str]) -> bool:
        """Whether a key that the vault holds for the provider *filled* was typed for another address than *place*, or
        nothing shows that its own was typed for it. Only a server of this PC needs no key."""
        from kazma_core.provider_check import STORED_SECRET_FIELDS

        slot = f"cfg:{self._reference(label)}."
        names = {"api_key", *(name for name in STORED_SECRET_FIELDS if is_vault_ref(filled.get(name)))}
        notes = {self.remembered(slot + name) for name in names if self.vault_has(slot + name) is not False} - {""}
        if ours:  # nor does it go to the provider's own
            return not notes <= ours
        keyless = self.vault_has(slot + "api_key") is False and not self._holds_key(now.get("api_key"))
        known = self.remembered(slot + "api_key") == place or keyless and url_is_this_pc(filled.get("base_url"))
        return not known or not notes <= {place}

    def _settled(self, base: str, label: str, item: dict[str, Any], now: dict[str, Any]) -> dict[str, Any] | None:
        """*now*, the entry held here, as *item* of the file is merged into it: without the keys that do not belong to
        the address the entry then has. None: the entry stays as it is here, or is not taken."""
        from kazma_core.mcp.secrets import _secret_paths

        listed = base in ENTRIES
        filled = self._filled(label, item, now)
        place, was = (entry_place(base, one) for one in (filled, now))
        ours = own_places(filled) if base == "providers.list" else frozenset()
        ours = ours if place in ours else frozenset()
        bare = not listed and not base.startswith("models.saved.") and not any(
            _PLACE_FIELD.search(name) and _present(value) for name, value in filled.items())
        command = _launch(filled) if base == mcp.CONFIG_KEY else []
        leads = shown_address(filled, command)
        self.at[label] = (place, None if bare else ours, leads)
        same = bool(now) and place == was and (listed or all(
            _same_place(value, now.get(name)) for name, value in filled.items() if _PLACE_FIELD.search(name)))
        stays = False
        if base == mcp.CONFIG_KEY:
            # A command key cannot be separated from its argument. Check the slot even if only the folder changed.
            previous = _launch(now)
            stays = not same and bool(_secret_paths({"command": previous}))
            if now and _program(now) != _program(filled):
                stays = True
            for index, word in enumerate(command):
                if "vault://" in word and command != previous:
                    slot = f"cfg:{self._reference(label)}.command.{index}"
                    stays |= word.partition("vault://")[2] != slot or not self.vault_has(slot) or self.remembered(slot) != place
        elif base == "providers.list" and not same:
            stays = self._keys_lead_elsewhere(label, filled, now, place, ours)
        elif base == "email.accounts":
            alias = label.partition(":")[2]
            keys = [f"email.account.{alias}.{one}" for one in ("refresh_token", "password")]
            stays = not now and not any(map(self.vault_has, keys)) or not (same or at_its_mail_service(filled)) and any(
                self._held_elsewhere(name, place) for name in keys)
        if stays:
            if base == "email.accounts":
                self._ask(label)
            else:
                self.plan.refused[label] = _leads_elsewhere(leads)
            return None
        if same:
            return now
        now = copy.deepcopy(now)
        for at in self._key_places(label, now):
            holder, name = now if len(at) == 1 else now[at[0]], ".".join((label, *at))
            if not self._joins(name, holder[at[-1]]):
                del holder[at[-1]]
                self._ask(name)
        return now

    def _ask(self, label: str) -> None:
        if label not in self.plan.keys_to_reenter:
            self.plan.keys_to_reenter.append(label)
            if leads := self._beside(label)[2]:
                self.plan.enter_for[label] = leads

    def _merge_list(self, path: str, backup: list[Any], current: list[Any], ident: str) -> list[Any]:
        held: dict[str, Any] = {}
        for item in current:
            name = _entry_name(item, ident)
            if name and name not in held:
                held[name] = item
        out: list[Any] = []
        added: list[str] = []
        updated: list[str] = []
        used: set[str] = set()
        for item in backup:
            name = _entry_name(item, ident)
            if name in used:
                continue  # a name twice in the backup: the first one counts
            used.add(name)
            label = f"{path}:{name}"
            self.entries[label] = f"{self._reference(path)}.{name}"
            now = held.get(name)
            damage = _entry_damage(item, now or {})
            if damage or _KEY_PART.search(f".{name}."):
                self.plan.refused[label] = damage or _NOT_READ
                out.extend([now] if now is not None else [])
                continue
            settled = (now or {}) if ":" in path else self._settled(base_key(path), label, item, now or {})
            if settled is None:
                out.extend([now] if now is not None else [])
                continue
            merged = self._merge(label, item, settled)
            if now is None:
                added.append(name)
            elif not _same(merged, now):
                updated.append(name)
            out.append(merged)
        # Entries added since the backup stay, after the backup's.
        out.extend(item for item in current if _entry_name(item, ident) not in used)
        if added or updated:
            self.plan.lists[path] = {"added": added, "updated": updated}
        return out

    def _merge(self, path: str, backup: Any, current: Any) -> Any:
        """The value to store at *path*, or ``_MISSING``."""
        if self._secretish(path, backup) or self._secretish(path, current):
            return self._key_leaf(path, backup, current)
        inner, as_text = _decode(backup)
        base = base_key(path)
        ident = _NAME_FIELD.get(base) or ("id" if base.startswith("providers.list:") and base.endswith(".api_keys") else "")
        if ident and isinstance(inner, list):
            if not all(_entry_name(item, ident) for item in inner):
                return self._key_leaf(path, _MASK, current)
            here = _decode(current)[0]
            merged = self._merge_list(path, inner, here if isinstance(here, list) else [], ident)
            return json.dumps(merged, ensure_ascii=False) if as_text else merged
        entries = _named_entries(backup)
        if entries is not None:
            items, ident, as_text = entries
            held = _named_entries(current) if current is not _MISSING else None
            if held is not None and held[1] == ident:
                merged = self._merge_list(path, items, held[0], ident)
            elif not _present(current):
                merged = self._merge_list(path, items, [], ident)
            else:
                # the install holds something else here: the backup's replaces it
                return self._key_leaf(path, _MASK, current) if _stands_for_a_key(items) else backup
            return json.dumps(merged, ensure_ascii=False) if as_text else merged
        # An empty list has no item from which to infer the identity field.
        # All currently named entries were added after this backup.
        if inner == [] and _named_entries(current) is not None:
            return current
        if isinstance(inner, dict):
            now, _ = _decode(current) if current is not _MISSING else ({}, False)
            now = now if isinstance(now, dict) else {}
            out: dict[str, Any] = {}
            for name, value in inner.items():
                merged = self._merge(f"{path}.{name}", value, now.get(name, _MISSING))
                if merged is not _MISSING:
                    out[name] = merged
            for name, value in now.items():
                out.setdefault(name, value)  # fields added since the backup stay
            return json.dumps(out, ensure_ascii=False) if as_text else out
        own = f"vault://cfg:{self._reference(path)}." if path.endswith((".command", ".args")) else "no list's"
        if isinstance(inner, list) and (_hides_a_key(inner) or any(
                one.count("vault://") != one.count(own) for one in map(str, inner))):
            return self._key_leaf(path, _MASK, current)  # a key in the middle of a command, or of entries with no name
        return backup

    def keep_addresses(self, source: dict[str, Any]) -> None:
        """Where each address outside a list leads after the restore. One that is neither the address used here nor
        the program's own stays out while a key goes to it: one held here, or a variable's, set now or not."""
        from kazma_core.settings_validation import shipped_values

        shipped, then = shipped_values(), ChainMap(source, self.effective)
        for prefix in {key[:len(key) - len(base_key(key))] for key in source}:
            held, after = ({name.removeprefix(prefix): rows[name] for name in rows if name.startswith(prefix)}
                           for rows in (self.effective, then))
            for settings, keys in _ADDRESSES:
                address = next(name for name in settings if name.endswith(("url", "host")))
                place, parent = group_place(settings, after.get), address.rpartition(".")[0]
                own = place == group_place(settings, shipped.get) or address == "llm.base_url" and not after.get(address)
                leads = display_address(str(after.get(address) or ""))
                together, variables = _KEY_BESIDE[parent]
                one, other = (str(rows.get(f"{parent}.api_key_env") or "KAZMA_EMBED_API_KEY").strip() for rows in (held, after))
                same = place == group_place(settings, held.get)
                notes = [self.remembered(f"cfg:{prefix}{key}") for key in keys]
                fits = (place, group_place(settings, shipped.get)) if own else (place,)
                astray = [note not in fits and bool(note or not own) for note in notes]  # typed for another address
                held_elsewhere = any(wrong and (self._holds_key(held.get(key)) or self._does_not_open(held.get(key)))
                                     for key, wrong in zip(keys, astray))
                blocked = one != other or not same and (held_elsewhere or not own and variables and place not in notes)
                if blocked:
                    said = _leads_elsewhere(leads if one == other else other)
                    self.staying.update({f"{prefix}{parent}.{name}": said for name in together})
                for key in keys:
                    self.at.setdefault(prefix + key, ("" if blocked else place, frozenset(fits if own and not blocked else ()), leads))

    def decide(self, key: str, value: Any) -> None:
        plan = self.plan
        base = base_key(key)
        if self.sections is not None and base.split(".", 1)[0] not in self.sections:
            plan.not_selected += 1
            return
        if _held_by_another_space(key):
            plan.kept_other_spaces.append(key)
            return
        kind = classify(key)
        if kind == RUNTIME:
            plan.kept_runtime.append(key)
            return
        if kind == CREDENTIAL:
            plan.kept_credentials.append(key)
            return
        if base not in self.names and not takes_free_names(base):
            plan.refused[key] = _NOT_READ
            return
        current = self.effective.get(key, _MISSING)
        if base in mcp.LIST_KEYS and not mcp.restorable_list(base, value):
            plan.refused[key] = _said("settings.restore_mcp_damaged", "The MCP server list in this backup is damaged.")
            return
        if damaged := _list_refused(base, value):
            plan.refused[key] = damaged
            return
        if base in mcp.LIST_KEYS and current == mcp.UNREADABLE:
            current = _MISSING
        if kind == LEARNED and (_present(current) or self._speech_owner_stays(key)):
            plan.kept_learned.append(key)
            return
        if any(
            entry.key == base and (entry.removed or _present(current))
            and any(same_value(value, old) for old in entry.old)
            for entry in RETIRED_DEFAULTS
        ):
            plan.kept_retired.append(key)
            return
        if _WHO_MAY.fullmatch(base) and self._people_stay(key, value):
            return
        kept_before = len(plan.kept_keys)
        if base == mcp.CONFIG_KEY:
            # Apply the key rule to each server's fields, even in a text list.
            servers, as_text = _decode(value)
            merged = self._merge(key, servers, _decode(current)[0])
            if as_text:
                merged = json.dumps(merged, ensure_ascii=False)
        else:
            here = _price_whole(base, value, current)
            if isinstance(entry := _decode(value)[0], dict):
                held = _decode(here)[0]
                here = self._settled(base, key, entry, held if isinstance(held, dict) else {}) or _MISSING
            merged = self._merge(key, value, here)
        if merged is _MISSING or current is _MISSING and _decode(merged)[0] == [] and _present(value):
            return  # nothing of the list comes back: what it held is named
        try:
            merged, category = validate_setting(key, merged)
        except SettingRejected as exc:
            from kazma_ui.i18n import current_language, t

            plan.refused[key] = t("settings.restore_offsite", current_language()) if exc.message == OFFSITE_NEW_SERVER else exc.message
            return
        if current is not _MISSING and _same_setting(key, merged, current):
            if len(plan.kept_keys) == kept_before:
                plan.unchanged += 1
            return
        if _tls_stays(key, self.effective, self.vault_has):
            plan.refused[key] = _said("settings.restore_checked", "This install holds the server password, so its TLS "
                                      "settings stay as they are. You can change them in Settings.")
            return
        if key in self.staying:
            plan.refused[key] = self.staying[key]
            return
        if not category:
            category = self.categories.get(key) or (base.split(".", 1)[0] if "." in base else "general")
        if group := decides(key):
            plan.waiting.append((key, merged, category))
            plan.shown.append({"key": key, "name": plain(key, name=True), "group": group,
                               "changes": _changes(key, current, merged)})
            return
        plan.writes.append((key, merged, category))
        plan.changed.append(key)


def _tls_stays(key: str, rows: dict[str, Any], vault_has: Callable[[str], bool | None]) -> bool:
    if base_key(key) not in _OFFSITE_TLS:
        return False
    password = key.rpartition(".")[0] + ".password"
    return _present(rows.get(password)) or any(vault_has(name) is not False for name in (password, f"cfg:{password}"))


def _vault_has(name: str) -> bool:
    from kazma_core.security.vault import retrieve_scoped

    vault = open_vault()
    return vault is not None and retrieve_scoped(name, vault, strict=True) is not None


def _vault_status(name: str) -> bool | None:
    """Whether this install's vault holds the secret *name*, None for one that it doesn't open with the vault key of
    today: another key may open it later. Raises :class:`VaultUnreadable` where it can't say."""
    from cryptography.exceptions import InvalidTag

    try:
        return _vault_has(name)
    except (sqlite3.Error, OSError) as exc:
        logger.warning("[restore] the vault could not be read for %s", name, exc_info=True)
        raise VaultUnreadable from exc
    except (InvalidTag, ValueError):
        logger.warning("[restore] the vault does not open %s", name, exc_info=True)
        return None


def _members(value: Any) -> dict[str, Any] | None:
    """The fields of a mapping or the named entries of a list, {} for nothing. None: shown whole, so two entries
    of one name never stand for each other."""
    inner, named = _decode(value)[0], _named_entries(value)
    if named:
        pairs = [(f":{_entry_name(item, named[1])}", item) for item in named[0]]
    elif isinstance(inner, dict):
        pairs = [(f".{name}", one) for name, one in inner.items()]
    else:
        return None if _present(inner) else {}
    return found if len(found := dict(pairs)) == len(pairs) else None


def _shown_value(value: Any, name: str, secret: bool) -> str:
    from kazma_core.security.config_mask import MASK, key_is_secret, mask_deep

    if value is _MISSING:
        return ""
    value = _decode(value)[0]
    if _present(value) and (secret or is_vault_ref(value) or key_is_secret(name) and not (
        isinstance(value, bool) or name.endswith(("_path", "_limit", "_budget", "_tokens"))
    )):
        return MASK
    safe = mask_deep(value)
    return plain(safe if isinstance(safe, str) and safe else json.dumps(safe, ensure_ascii=False, default=str))


def _field_changes(at: str, old: Any, new: Any, name: str, secret: bool = False) -> Iterator[dict[str, str]]:
    """Walk mappings and lists by name. Preserve a change of order and distinguish empty from absent."""
    from kazma_core.security.config_mask import key_is_secret

    if _same(old, new):
        return
    before, after = _members(old), _members(new)
    label = plain(at, name=True)
    if before is None or after is None or not (before or after):
        was, then = (_shown_value(one, name, secret) for one in (old, new))
        if was == then and was.strip("*"):
            was, then = (json.dumps(v, ensure_ascii=False) if isinstance(raw, str) else v
                         for raw, v in ((old, was), (new, then)))
        yield {"at": label, "old": was, "new": then}
        return
    hide = secret or key_is_secret(name)
    for part in {**before, **after}:
        yield from _field_changes(at + part, before.get(part, _MISSING), after.get(part, _MISSING),
                                  part[1:] if part.startswith(".") else "", hide)
    was_order, next_order = ([p[1:] for p in a if p.startswith(":") and p in b]
                             for a, b in ((before, after), (after, before)))
    if was_order != next_order:
        yield {"at": label, "old": plain(", ".join(was_order), name=True), "new": plain(", ".join(next_order), name=True)}


def _changes(key: str, current: Any, merged: Any) -> list[dict[str, str]]:
    from kazma_core.mcp.secrets import masked

    def display(value):
        inner = _decode(value)[0]
        if base_key(key) == mcp.CONFIG_KEY and isinstance(inner, list):
            return [masked(row) if isinstance(row, dict) else row for row in inner]
        return inner

    old, new = display(current), display(merged)
    return list(_field_changes(key, old, new, base_key(key))) or [
        {"at": plain(key, name=True), "old": _shown_value(old, key, False), "new": _shown_value(new, key, False)}]


def _beside(key: str, waiting: set[str]) -> list[str]:
    """What waits beside *key* as one address and its keys: each was judged with the others, so they come together."""
    prefix, found, more = key[:len(key) - len(base_key(key))], set(), {key}
    while more:
        found |= more
        more = {prefix + name for fields, keys in _ADDRESSES for name in fields + keys
                if any(prefix + other in found for other in fields + keys)} & waiting - found
    return sorted(found - {key})


def _destinations(plan: RestorePlan, effective: dict[str, Any]) -> None:
    """Report accepted chat addresses, including a row selected through a model reference."""
    from urllib.parse import urlsplit

    from kazma_core.providers import get_base_url, is_vertex_key, vertex_key_base_url

    for key, value, _ in plan.waiting:
        base = base_key(key)
        before, after = (_decode(v)[0] for v in (effective.get(key), value))
        if base == "providers.list":
            rows = after
            here = {_entry_name(r, "name"): r for r in before} if isinstance(before, list) else {}
        elif base.startswith("models.saved.") and isinstance(after, dict):
            name = base.removeprefix("models.saved.")
            rows, here = [{**after, "name": name}], {name: before}
        elif base in ("llm.base_url", "llm.gateway.url"):
            if _same_place(before, after) or _address_is_shipped(base, after):
                continue
            rows, here = [{"name": base, "base_url": after}], {}
        else:
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            name = _entry_name(row, "name")
            place, old = entry_place("providers.list", row), here.get(name)
            if built_in(row, place) or isinstance(old, dict) and entry_place("providers.list", old) == place:
                continue
            preset = str(row.get("preset") or row.get("provider") or name).lower()
            url = str(row.get("base_url") or get_base_url(preset))
            if is_vertex_key(preset):
                url = vertex_key_base_url(str(row.get("project_id") or ""), str(row.get("location") or ""))
            if url:
                try:
                    host = urlsplit(url if "://" in url else "//" + url).hostname
                except ValueError:
                    host = None
                if not host:
                    host = display_address(url)
                plan.messages.append({"host": plain("://" + host)[3:], "name": plain(name, name=True)})


def _address_is_shipped(base: str, after: Any) -> bool:
    from kazma_core.settings_validation import shipped_values

    return _same_place(after, shipped_values().get(base))


def _provider_held(planner: _Planner, key: str, row: dict[str, Any]) -> bool:
    from kazma_core.env_files import env_credential
    from kazma_core.llm_provider import LLMProvider, provider_key_env
    from kazma_core.provider_endpoints import vendor_of
    from kazma_core.providers import PROVIDER_PRESETS, is_vertex_key, vertex_key_from_environment

    name, url = str(row["name"]), str(row.get("base_url") or "")
    if planner.vault_has(f"cfg:{key}.{name}.api_key") is not False:
        return True
    preset = str(row.get("preset") or name).lower()
    if is_vertex_key(preset):
        return bool(vertex_key_from_environment()[0])
    vendor = vendor_of(preset, name, url)
    spec = PROVIDER_PRESETS.get(vendor, {})
    address = spec.get("base_url")
    native = {"google": "GEMINI_API_KEY", "azure": "AZURE_OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}
    variables = [provider_key_env(name, url), native.get(str(PROVIDER_PRESETS.get(preset, {}).get("api_style")), "")]
    if address and url.lower().startswith("https://") and (vendor == "openai" or LLMProvider._host_of(url) == LLMProvider._host_of(address)):
        variables.append(provider_key_env(vendor, url))
    if spec.get("auth_header", "Bearer") == "Bearer":
        variables.append("KAZMA_API_KEY")
    return any(env_credential(n) for n in variables if n)


def _new_computer(planner: _Planner, source: dict[str, Any]) -> bool:
    """Count only owners and credentials relevant to entries in the selected sections."""
    from kazma_core.env_files import env_credential
    from kazma_core.spaces.chat_links import PLATFORMS, known_owner_ids

    if planner.plan.kept_keys or planner.plan.left_out or planner.local_reference:
        return False
    for key, value in source.items():
        base = base_key(key)
        if planner.sections and base.split(".")[0] not in planner.sections or _held_by_another_space(key):
            continue
        if classify(base) != SETTING or base not in planner.names and not takes_free_names(base):
            continue
        held, entry = (_decode(one)[0] for one in (planner.effective.get(key), value))
        if base in ENTRIES and isinstance(entry, list):
            ident = ENTRIES[base]
            names = {_entry_name(r, ident) for r in entry}
            if isinstance(held, list):
                held = [r for r in held if _entry_name(r, ident) in names]
            if base == "email.accounts" and any(planner.vault_has(f"email.account.{alias}.{field}") is not False
                                                 for alias in names for field in ("refresh_token", "password")):
                return False
            if base == "providers.list" and any(_provider_held(planner, key, r) for r in entry if _entry_name(r, ident)):
                return False
        if _present(held) and (_WHO_MAY.fullmatch(base) or _holds_secret(key, held) or vaulted_paths(key, held)):
            return False
        if base.startswith(("connectors.", "guard.")):
            app = base.split(".")[1]
            if app in PLATFORMS and (known_owner_ids(planner.effective, app) or planner._connected(app)
                                     or _present(planner.effective.get(f"connectors.{app}.allowed_users"))):
                return False
        parent = base.rpartition(".")[0]
        if is_sensitive_config_key(base) and planner.vault_has(f"cfg:{key}") is not False:
            return False
        if any(env_credential(n) for n in _KEY_BESIDE.get(parent, ((), ()))[1]):
            return False
        for fields, keys in _ADDRESSES:
            if base in fields + keys and any(planner._has_secret(name) for name in keys):
                return False
    return True


def _plan_restore(
    text: str,
    store: Any,
    *,
    sections: list[str] | None = None,
    vault_has: Callable[[str], bool | None] | None = None,
) -> RestorePlan:
    """What restoring the backup *text* would write. Reads only.

    *sections*: restore only keys under these first segments (``agent``,
    ``providers``...). Raises :class:`NotABackup` for text a restore cannot
    read."""
    doc = _read(text)
    rows, effective, categories = _current(store)
    wanted = frozenset(s.strip() for s in sections if s and s.strip()) if sections else None
    names = _setting_names()
    planner = _Planner(effective, categories, vault_has or _vault_status, wanted, names)
    planner.plan.meta = dict(doc.meta)
    effective.update({k: v for k, v in _split(rows, names) if k not in effective})
    source = dict(_split(dict(doc.rows if doc.rows is not None else _flatten(doc.nested or {}, set(rows))), names))
    planner.keep_addresses(source)
    for key, value in _fold_retired_prices(source, planner.plan):
        if isinstance(value, dict) and not value:
            continue
        planner.decide(key, value)
    plan = planner.plan
    plan.file = hashlib.sha256(text.encode()).hexdigest()
    plan.sections = sorted(wanted or ())
    waiting = {key for key, _, _ in plan.waiting}
    for one in plan.shown:
        one["with"] = _beside(one["key"], waiting)
    _destinations(plan, effective)
    plan.new_computer = _new_computer(planner, source)
    keys = {key for key, _, _ in plan.writes + plan.waiting} | {UNDO_KEY}
    planner.plan.reviewed = {key: (rows[key], categories[key]) for key in keys if key in rows}
    return planner.plan


def _price_whole(base: str, backup: Any, current: Any) -> Any:
    """*current* (``models.details`` held now) without the price of each
    model whose entry in *backup* has one: a price is one fact (input,
    output, cached input), and the field-by-field merge of mappings put a
    backup's input and output beside the install's cached price (2026-12-05
    review). Any other setting: *current* as it is."""
    from kazma_core.model_details import OVERRIDES_KEY, PRICE_FIELDS

    if base != OVERRIDES_KEY or current is _MISSING:
        return current
    inner, _ = _decode(backup)
    now, as_text = _decode(current)
    if not isinstance(inner, dict) or not isinstance(now, dict):
        return current
    out = dict(now)
    for name, entry in inner.items():
        held = out.get(name)
        if isinstance(entry, dict) and isinstance(held, dict) and any(
                entry.get(f) not in (None, "") for f in PRICE_FIELDS):
            out[name] = {f: v for f, v in held.items() if f not in PRICE_FIELDS}
    return json.dumps(out, ensure_ascii=False) if as_text else out


def _fold_retired_prices(source: dict[str, Any], plan: RestorePlan) -> Iterator[tuple[str, Any]]:
    """The backup's settings, with the owner's prices of a backup made
    before 2026-12-05 (their own setting, ``models.prices``) moved into the
    models' details (``models.details``), where a price is read since: the
    restore brings them back where Model details shows them and a call is
    priced by them, and never writes the retired key. A price the backup's
    details hold another price for keeps that one; an entry that is not a
    price is listed as refused."""
    from kazma_core.model_details import OVERRIDES_KEY, RETIRED_PRICES_KEY, fold_retired_prices

    if RETIRED_PRICES_KEY not in source:
        return iter(source.items())
    prices = _decode(source.pop(RETIRED_PRICES_KEY))[0]
    details, as_text = _decode(source.get(OVERRIDES_KEY))
    merged, _moved, unmoved = fold_retired_prices(details, prices)
    if unmoved:
        plan.refused[RETIRED_PRICES_KEY] = (
            "these old prices were not moved into Model details (not a price, or the backup's Model "
            "details hold another price for the model): " + ", ".join(unmoved[:20]))
    if merged:
        source[OVERRIDES_KEY] = json.dumps(merged, ensure_ascii=False) if as_text else merged
    return iter(source.items())


class PlanChanged(RuntimeError):
    """The settings changed between the preview the owner confirmed and the
    write; nothing was written. ``summary`` is the plan as it is now."""

    def __init__(self, summary: dict[str, Any]) -> None:
        super().__init__("The settings changed since the preview; nothing was written. Preview again.")
        self.summary = summary


def restore(
    text: str,
    store: Any,
    *,
    yes: list[str] | None = None,
    dry_run: bool = False,
    sections: list[str] | None = None,
    expect: str | None = None,
    vault_has: Callable[[str], bool | None] | None = None,
) -> dict[str, Any]:
    """Preview (*dry_run*) or apply a restore of the backup *text*.

    Without *yes* only harmless settings are written. A second call names
    the selected waiting settings in *yes* and supplies their waiting_digest.

    The preview runs as a read-only diagnostic: a write anywhere under it
    raises instead of landing. An apply with *expect* (the preview's
    ``digest``) writes only that plan: if the settings changed since, it
    raises :class:`PlanChanged` and writes nothing."""
    from kazma_core.diagnostic_scope import read_only_diagnostic

    if dry_run:
        with read_only_diagnostic("settings restore preview"):
            plan = _plan_restore(text, store, sections=sections, vault_has=vault_has)
        return {"dry_run": True, "plan": plan.summary(), "restored": 0}
    plan = _plan_restore(text, store, sections=sections, vault_has=vault_has)
    if yes is not None:
        picked = set(yes)
        together = {other for one in plan.shown if one["key"] in picked for other in one["with"]}
        if expect != plan.waiting_digest or not picked or not picked | together <= picked & {k for k, _, _ in plan.waiting}:
            raise PlanChanged(plan.summary())
        plan.writes = [row for row in plan.waiting if row[0] in picked]
        plan.waiting = [row for row in plan.waiting if row[0] not in picked]
        plan.shown = [one for one in plan.shown if one["key"] not in picked]
    elif expect is not None and expect != plan.digest:
        raise PlanChanged(plan.summary())
    try:
        written = _apply_restore(plan, store)
    except ConfigRevisionConflict:
        current = _plan_restore(text, store, sections=sections, vault_has=vault_has)
        raise PlanChanged(current.summary()) from None
    return {"dry_run": False, "plan": plan.summary(), "restored": written}


def undo(store: Any, *, dry_run: bool = False, expect: str | None = None) -> dict[str, Any]:
    """Preview or apply the undo of the last restore. ``available`` is False
    when there is nothing to undo."""
    from kazma_core.diagnostic_scope import read_only_diagnostic

    if dry_run:
        with read_only_diagnostic("settings restore undo preview"):
            plan = _plan_undo(store)
        if plan is None:
            return {"dry_run": True, "available": False}
        return {"dry_run": True, "available": True, "plan": plan.summary(), "reverted": 0}
    plan = _plan_undo(store)
    if plan is None:
        return {"dry_run": False, "available": False, "reverted": 0}
    if expect is not None and expect != plan.digest:
        raise PlanChanged(plan.summary())
    try:
        done = _apply_undo(plan, store)
    except ConfigRevisionConflict:
        current = _plan_undo(store)
        raise PlanChanged(current.summary() if current else {}) from None
    return {"dry_run": False, "available": True, "plan": plan.summary(), "reverted": done}


def _place_restore_keys(store: Any, key: str, value: Any) -> Any:
    """Use the store's own vault names, including in a list held as JSON text."""
    inner, text = _decode(value)
    if not vaulted_paths(key, inner):
        return value
    placed = store._prepare_value_for_storage(key, inner)
    if isinstance(placed, _Veto):
        raise ConfigRevisionConflict
    return json.dumps(placed, ensure_ascii=False) if text else placed


def _write_reviewed(store: Any, items: list[tuple[str, Any, str]], record: dict[str, Any],
                    reviewed: dict[str, Any], remove: tuple[str, ...] = ()) -> int:
    """Prepare the keys and the undo record together. A failed batch rolls back the vault too."""
    from kazma_core.mcp.secrets import has_plaintext_secret
    from kazma_core.security.secret_with_row import secrets_follow_the_row

    try:
        with secrets_follow_the_row() as row:
            prepared = []
            for key, value, category in items:
                placed = _place_restore_keys(store, key, value)
                prepared.append((key, placed, category))
                if "undone_at" not in record and key in record["keys"]:
                    change = record["keys"][key]
                    change["after"] = placed
                    before = change["before"]
                    # Never put a key back in the vault just to record a row it no longer belongs to.
                    if set(vaulted_paths(key, _decode(before)[0])) <= set(vaulted_paths(key, _decode(value)[0])):
                        change["before"] = _place_restore_keys(store, key, before)
            for key, change in record["keys"].items():
                for side in ("before", "after"):
                    inner = _decode(change.get(side))[0]
                    if vaulted_paths(key, inner) or (base_key(key) == mcp.CONFIG_KEY and isinstance(inner, list)
                                                     and any(has_plaintext_secret(s) for s in inner if isinstance(s, dict))):
                        # A store without a vault can keep a plain key. Undo must never copy it.
                        change[side] = None
                        change["keep"] = True
            entry = (UNDO_KEY, json.dumps(record, ensure_ascii=False, default=str), "internal")
            written = store.batch_set([*prepared, entry], reviewed=reviewed, remove=remove) - 1
            row.kept()
            return written
    except ConfigRevisionConflict:
        raise
    except mcp.cleanup_errors() as exc:
        keys = {k for k, _, _ in items}.union(remove)
        if not any(base_key(k) in mcp.LIST_KEYS for k in keys):
            raise
        logger.warning("MCP server list restore failed (%s)", type(exc).__name__)
        raise SettingRejected(_said("settings.restore_mcp_failed", "Could not restore the MCP server list.")) from None


def _apply_restore(plan: RestorePlan, store: Any) -> int:
    """Write the plan in one batch, and keep what each key held before for
    :func:`_plan_undo`. Returns how many settings were written."""
    if not plan.writes:
        return 0
    from kazma_core.config_store import carrying_stored_pointers

    # An unreadable list has no names to compare for sign-in cleanup and no
    # value to put back. Keep it in the transaction's review check only.
    keys = {key for key, _, _ in plan.writes}
    reviewed = {k: v for k, v in plan.reviewed.items() if k in keys or k == UNDO_KEY}
    replacing = {k for k, (v, _) in reviewed.items() if base_key(k) in mcp.LIST_KEYS and v == mcp.UNREADABLE}
    earlier = _undo_record(reviewed.get(UNDO_KEY, (None,))[0]) or {}
    # One file, one undo: its record goes on, whichever part of it comes now, also when another file came between.
    records = [] if earlier.get("undone_at") else [earlier, earlier.pop("other", None) or {}]
    same_file = next((one for one in records if one.get("file") == plan.file), {})
    other = next((one for one in records if one.get("keys") and one is not same_file), None)
    kept = same_file.get("keys") or {}

    def noted(key: str, value: Any) -> dict[str, Any]:
        now = reviewed.get(key, (_MISSING,))[0]
        if key in kept and now is not _MISSING and same_value(now, kept[key]["after"]):
            return {**kept[key], "after": value}  # nobody changed it since this file did
        return {"existed": key in reviewed, "before": None if now is _MISSING else now, "after": value}

    record = {
        "at": _now(),
        "backup": dict(plan.meta),
        "file": plan.file,
        "other": other,
        "keys": {**kept, **{key: noted(key, value) for key, value, _category in plan.writes if key not in replacing}},
    }
    with carrying_stored_pointers(), mcp.editing_servers() if replacing else nullcontext():
        written = _write_reviewed(store, plan.writes, record, reviewed)
    logger.info(
        "[restore] %d setting(s) restored from a backup; kept as they are: %d runtime, "
        "%d credential(s), %d key(s); %d key(s) brought back from the vault, %d to enter again, "
        "%d refused",
        written, len(plan.kept_runtime), len(plan.kept_credentials), len(plan.kept_keys),
        len(plan.keys_restored), len(plan.keys_to_reenter), len(plan.refused),
    )
    return written


# ── undo ────────────────────────────────────────────────────────────────────


@dataclass
class UndoPlan:
    """What undoing the last restore writes. Key names only leave through
    :meth:`summary`."""

    at: str
    reviewed: dict[str, Any] = field(default_factory=dict, repr=False)
    reverts: list[tuple[str, Any, str]] = field(default_factory=list)
    deletes: list[str] = field(default_factory=list)
    kept_keys: list[str] = field(default_factory=list)
    changed_since: list[str] = field(default_factory=list)
    already: int = 0
    record: dict[str, Any] = field(default_factory=dict)

    @property
    def digest(self) -> str:
        payload = json.dumps(
            [self.reviewed, sorted([k, v, c] for k, v, c in self.reverts), sorted(self.deletes)],
            sort_keys=True, default=str, ensure_ascii=False,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]

    def summary(self) -> dict[str, Any]:
        return {
            "restored_at": self.at,
            "reverted": spelled(sorted([k for k, _v, _c in self.reverts] + self.deletes)),
            "kept_keys": spelled(sorted(self.kept_keys)),
            "changed_since": spelled(sorted(self.changed_since)),
            "already": self.already,
            "digest": self.digest,
        }


def _holds_secret(key: str, value: Any) -> bool:
    if is_sensitive_config_key(base_key(key)):
        return True
    return "vault://" in json.dumps(value, default=str)


def _undo_record(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, str):
        return None
    try:
        record = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(record, dict) or not isinstance(record.get("keys"), dict):
        return None
    return record


def _plan_undo(store: Any) -> UndoPlan | None:
    """What undoing the last restore would write; None when there is nothing
    to undo. A setting changed again since the restore is left as it is now;
    a key the restore brought back stays."""
    rows, categories = _stored_rows(store)
    record = _undo_record(rows.get(UNDO_KEY))
    if record is None or record.get("undone_at"):
        return None
    plan = UndoPlan(at=str(record.get("at") or ""), record=record)
    planner = _Planner(rows, categories, lambda _name: True, None)  # a key saved since stays with its address
    planner.keep_addresses({k: e.get("before") for k, e in record["keys"].items() if isinstance(e, dict)})
    for key, entry in sorted(record["keys"].items()):
        if not isinstance(entry, dict):
            continue
        now = rows.get(key, _MISSING)
        existed = bool(entry.get("existed"))
        before = entry.get("before")
        if (entry.get("keep") or key in planner.staying or _tls_stays(key, rows, _vault_status)
                or existed and mcp.unreadable_list(base_key(key), before)):
            plan.kept_keys.append(key)
            continue
        if (existed and now is not _MISSING and same_value(now, before)) or (not existed and now is _MISSING):
            plan.already += 1
            continue
        if now is _MISSING or not same_value(now, entry.get("after")):
            plan.changed_since.append(key)
            continue
        # A password can be saved after the restore, with the address unchanged.
        try:
            check_offsite_server(base_key(key), before if existed else None)
        except SettingRejected:
            plan.kept_keys.append(key)
            continue
        if _holds_secret(key, now) and (not _present(before) or not _holds_secret(key, before)):
            plan.kept_keys.append(key)
        elif existed:
            plan.reverts.append((key, before, categories.get(key) or "general"))
        else:
            plan.deletes.append(key)
    keys = {key for key, _, _ in plan.reverts} | set(plan.deletes) | {UNDO_KEY}
    plan.reviewed = {key: (rows[key], categories[key]) for key in keys if key in rows}
    return plan


def _apply_undo(plan: UndoPlan, store: Any) -> int:
    """Put back what the last restore changed; the record is then spent."""
    from kazma_core.config_store import carrying_stored_pointers

    record = dict(plan.record)
    record["undone_at"] = _now()
    with carrying_stored_pointers():
        done = _write_reviewed(store, plan.reverts, record, plan.reviewed, tuple(plan.deletes))
    logger.info(
        "[restore] the last restore was undone: %d setting(s) put back; %d changed since, left as they are",
        done, len(plan.changed_since),
    )
    return done
