"""The settings this build reads, by name. A restore takes no other name from a file (``settings_restore``).

Beside them count: every exact name in ``KEY_RULES``, every name with a value check (``settings_validation``)
and every value ``kazma.yaml`` ships. ``tests/test_settings_restore_classes.py`` holds all of them to what
product code reads and writes.
"""

from __future__ import annotations

import fnmatch

__all__ = ["FREE", "READ", "WHOLE", "takes_free_names"]

#: ``the start: the ends``, one setting for each end.
_READ = """
agent: division personality system_prompt tool_timeout_seconds
agent.commitment: enabled enforce_unknown_mutators high_confidence mode outbound_allowed_targets
agent.commitment: pending_cap_per_thread soul_requires_confirm swarm_scope_enforce
agent.commitment.retention: critical_days ephemeral_days
agent.commitment.ttl: draft needs_clarify needs_confirm ready
agent.intent: enabled execute_enabled tier2_enabled
agent.nonstop: enabled failover.chain failover.cooldown_seconds failover.enabled ledger.enabled
agent.nonstop.healing: backoff_base_seconds backoff_coefficient backoff_max_seconds max_recovery_attempts
agent.nonstop.watchdog: stall_threshold_seconds
agent.topic_drift: enabled threshold
agent.trim: token_budget
appearance: accent_color font_size theme
backups.offsite.ftp: host password path port require_tls username
backups.offsite.s3: access_key bucket endpoint region secret_key
backups.offsite.webdav: password tls_verify url username
backups.pg: restore_rehearsal wal_offsite_pushed
backups.restic: remote
connectors.discord: allowed_users guild_id swarm_channel_id token
connectors.github: app_id app_installation_id app_private_key app_private_key_path app_slug
connectors.github: oauth_scope oauth_token oauth_token_type token
connectors.slack: allowed_channels allowed_teams allowed_users app_token swarm_channel_id token
connectors.telegram: allowed_users swarm_chat_id token webhook_secret
connectors.whatsapp: allowed_users api_version app_secret enabled phone_number_id token verify_token
connectors.x: access_token access_token_secret account ai ai_limits api_key api_key_secret bearer_token
connectors.x: duplicate_window_days enabled handle max_cashtags max_chars max_hashtags max_mentions
connectors.x: max_posts_per_day max_posts_per_month oauth2.client_id oauth2.client_secret
connectors.x.drafting: post_length reference_files
connectors.x.reply: allow_emoji_mood classify_llm close_thread_marker cooldown_per_thread_s enabled
connectors.x.reply: knowledge_library max_replies_per_day max_replies_per_target_per_day min_target_followers
connectors.x.reply: mode open_thread_marker poll_interval_s settings_revision stance_check style
connectors.x.reply: summoner_policy summoners trigger unmatched use_knowledge
context: max_context_tokens
cost: breaker_enabled
documents: authoritative_by_default default_authoritative enabled intake_max_bytes intake_max_files
documents: shadow shadow_mode storage_root render.embed_html_fonts quotas.tenant_bytes
documents.capacity: intake_bytes_per_minute intake_rate_per_minute max_concurrent_uploads max_queued_jobs
documents.capacity: max_tenant_active_jobs max_tenant_queued_jobs storage_free_floor_bytes
documents.gc: auto_maintain enabled grace_seconds interval_hours max_deletions_per_run
documents.indexing: chunk_tokens enabled overlap_tokens preserve_page_boundaries preserve_tables
documents.intake: lease_seconds max_bytes max_files
documents.limits: max_archive_members max_cells max_compression_ratio max_expanded_bytes max_images
documents.limits: max_output_chars_per_page max_output_chars_total max_pages max_pixels_per_image
documents.limits: max_rows_per_sheet max_sheets max_slides max_uncompressed_bytes
documents.ocr: dpi enabled languages min_confidence min_text_chars_per_page output_limit_bytes
documents.ocr: subprocess_timeout_seconds tables
documents.retention: audit_days dead_letter_days quarantine_days rejected_days tombstone_days
documents.security: local_salvage malware_fail_closed malware_scan remote_parse
documents.worker: lease_seconds max_retries
documents.workers: concurrency heartbeat_seconds lease_seconds max_attempts memory_mb result_max_bytes
documents.workers: retry_base_seconds retry_max_seconds timeout_seconds
embedding: api_key base_url dim model provider revision
gateway.rate_limits: whatsapp
memory: tenant_mode transcript_fallback
memory.backends: mode failover.on_remote_error failover.timeout_ms
memory.backends.embedder: api_key base_url dim model provider
memory.backends.graph: api_key password provider url user
memory.backends.state: conflict_policy provider region role url
memory.backends.vector: api_key collection dimension provider url
memory.v2: access_bump_enabled archive_after_days archived_recall_weight entity_vector_merge_threshold
memory.v2: ephemeral_max_importance episodic_ttl_days explain_recall extraction_every_n_turns
memory.v2: identity_min_importance merge_knowledge_into_chat mirror_verify_hours ppr_alpha ppr_hop_radius
memory.v2: ppr_max_iter ppr_max_nodes ppr_seed_k procedural_quarantine_min_trials
memory.v2: procedural_quarantine_threshold promote_to_recall_min_access promote_to_recall_min_importance
memory.v2: recall_deadline_s recall_demote_idle_days recall_ttl_days session_boost
memory.v2: skip_llm_if_heuristic_extracted trust_weight_agent trust_weight_llm trust_weight_tool
memory.v2: summaries_enabled summaries_max_per_week summaries_min_turns trust_weight_user trust_weight_user_stated working_ttl_hours
models: registry usage
notifications: swarm.routes turn_complete
observability: daily_digest.time
providers: list removed_presets
proxy: country host network password port session_sticky username
retry: max_attempts max_wait min_wait
saas: tenants
safety: hard_max_cost max_cost silence_window
search: searxng_url
time_travel: auto_maintain max_global_snapshots max_per_turn max_snapshot_bytes max_thread_bytes
time_travel: max_total_bytes retention_days
voice: livekit.api_key livekit.api_secret livekit.url stt_api_key stt_base_url stt_model
voice: tts_voice_ar tts_voice_en
"""
READ = frozenset(f"{start}.{end}" for line in _READ.strip().splitlines()
                 for start, _, ends in [line.partition(": ")] for end in ends.split())

#: Settings whose ``*`` is a name somebody gave: a skill, a tool, a model, a provider, a speech service.
FREE = ("agent_skills.enabled.*", "api.rate_limit.*_per_minute", "models.context_window.*", "models.defaults.*", "models.max_output_tokens.*",
        "models.saved.*", "providers.*.selected_models", "skills.enabled.*", "tools.*.enabled",
        "voice.stt.*.api_key", "voice.stt.whose.*")

#: Settings that hold a mapping as their one value, beside the exact names in ``KEY_RULES``.
WHOLE = frozenset({"connectors.x.account", "connectors.x.ai", "connectors.x.ai_limits", "connectors.x.reply.style",
                   "models.usage", "notifications.swarm.routes"})


def takes_free_names(name: str) -> bool:
    """Whether *name* is one of :data:`FREE`, with something in place of its ``*``."""
    return any(fnmatch.fnmatchcase(name, free) for free in FREE)
