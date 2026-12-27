---
id: configuration
title: Configuration
sidebar_label: Configuration
description: Kazma Configuration, the reference for settings, keys and environment variables
---
> This page is published at [kazma.ai/docs/configuration/](https://kazma.ai/docs/configuration/) ([Arabic](https://kazma.ai/ar/docs/configuration/)).

> **The settings reference.** The keys of `kazma.yaml` and the settings store, the most used environment variables (all of them: [Environment variables](../reference/environment-variables)), the ConfigStore override model, the provider/model registry, and the security config files.

---

## 1. Configuration sources & precedence

Kazma resolves configuration from the layers in the table below. For the generic `ConfigStore.get(key)`, the order is:

```mermaid
flowchart LR
    C[In-process cache] -->|miss| DB[(SQLite or PostgreSQL settings)]
    DB -->|miss / child-merge| YAML["kazma.yaml + kazma.local.yaml"]
    YAML -->|fallback| DEFAULT[hardcoded default]
```

| # | Layer | Wins? | Notes |
|---|---|---|---|
| 1 | **Env var** | Only where the code that uses a setting reads one, for example `get_kazma_secret` — **not** in the generic `get()`. | e.g. `KAZMA_SECRET` |
| 2 | **ConfigStore DB** (SQLite or PostgreSQL) | **Yes** for runtime reads via `get()`. | Saved settings override YAML. |
| 3 | **`kazma.local.yaml`** | Overrides shipped YAML. | Optional machine-local file; its values seed missing settings on first boot. |
| 4 | **`kazma.yaml`** | Shipped baseline. | Merged with local YAML before `reconcile_from_yaml()` seeds missing keys. |
| 5 | **Hardcoded default** | Last resort. | e.g. `DEFAULT_DANGER_TOOLS`. |

### Override precedence (detailed) {#override-precedence}

- `ConfigStore.get(key)` (`config_store.py`): checks the in-process `_cache` first (with a `_MISSING` sentinel for known-absent keys), then an exact DB row, then a DB **child-key re-merge** via `_collect_prefixed` (rows whose key starts with `key.` are de-dotted into a nested dict), then a YAML dotted-key lookup.
- `ConfigStore.set(key, value)` writes one row and **clears the cache** for that key.
- `ConfigStore.batch_set(items)` is the **atomic** multi-key write — single `BEGIN`/`COMMIT`, rollback on any failure. Always prefer it for multi-key updates.
- `ConfigStore.transaction()` is a `@contextmanager` yielding the raw SQLite connection for caller-driven multi-op transactions. It raises when the settings are in PostgreSQL; use `batch_set` there.
- `reconcile_from_yaml()` seeds missing DB keys from shipped YAML merged with `kazma.local.yaml`, using the same precedence as fallback reads. Local provider/model choices remain stored when startup aligns the active workspace. A local-only file can seed settings even without shipped YAML. Existing saved settings continue to win; later YAML edits do not replace them.
- Declared one-time migrations in `config_defaults.RETIRED_DEFAULTS` update pre-existing copies of retired shipped defaults before new keys are seeded. They use the shipped baseline, not local overrides. A fresh local choice that equals an old default is preserved. Retirement is deferred when no valid shipped mapping is available.
- `export_yaml()` / `import_yaml()` round-trip every DB row merged into YAML. `kazma migrate` puts the settings rows themselves in its bundle. An import into SQLite leaves sessions and runtime state out; with PostgreSQL the settings come with the whole database dump. It reads YAML only from an older bundle. The Settings page's backup is a different file, below.
- `reset_all()` deletes all DB rows → reverts to YAML defaults. No page offers it: it would also delete keys and sign-in.

> **Singleton rule:** Always use `get_config_store()`, never construct `ConfigStore()` directly for shared settings. If SQLite or PostgreSQL initialization fails, Kazma does not start normally, and no writable memory fallback is used. See [Settings durability and outage recovery](#settings-durability-and-outage-recovery).

### Backing up and restoring settings {#settings-backup}

**Settings → System → Download settings backup** saves a YAML file named with today's date; **Settings → Import/Export → Export Configuration** gives the same file as YAML or JSON. It holds:

- every setting this install stores, one line each (`agent.language: ar`), not kazma.yaml's defaults, so a restore never pins an old default;
- keys only by name, as references to this install's vault (`vault://cfg:providers.list.deepseek.api_key`), never the keys themselves. A key kept in plain text (no vault) and a password inside a URL are written as `****`;
- nothing of Kazma's own state (such as approval grants, a chat's long-task record, boot stamps and X's pause) and nothing that guards the install (such as the sign-in secret, the password, signed-in browsers, who may use the install, and the `security.*` settings). A restore leaves those as they are.

**Restore settings backup…** (and **Import/Export → Import Configuration**, which can restore chosen sections) first shows what will change, and writes only after you confirm:

| What the backup holds | What a restore does |
|---|---|
| A setting | Writes the backup's value, through the same checks as a Settings save. A value Settings would refuse is listed and left as it is. |
| A key you have now | Keeps yours. It is never replaced. |
| A key you no longer have | Brings it back from this install's vault when the backup's reference still opens, so you enter nothing. Otherwise it is listed for you to enter again in Settings. |
| Providers, MCP servers, mail accounts | Merges by name. Entries and fields added since the backup stay, and each keeps its keys. A mail account comes back only while the vault still holds its sign-in. |
| Kazma's own state, credentials | Never written. |
| The Soul Kazma learned | Restored only where the install has none. |
| A default Kazma changed since the backup | Keeps today's value (`config_defaults.RETIRED_DEFAULTS`). |
| A setting the backup does not name | Stays. A restore deletes nothing. |

If your settings change between the preview and the confirmation, nothing is written and the preview is shown again. **Undo last restore** puts back what the last restore changed, except a setting changed again since and a key it brought back. Kazma then offers a restart, because providers, models and chat apps are read at start.

Older files restore too: the earlier backup (every row, nested) and Import/Export's earlier export (rows grouped by category). Their credentials and Kazma's own state are left out the same way.

Source: `kazma_core/settings_restore.py`. Every key is classed there (`KEY_RULES`); `tests/test_settings_restore_classes.py` fails on a key the code writes that no rule names. The value checks are `kazma_core/settings_validation.py`, shared with every save.

---

### The Settings page {#settings-page}

Settings lists its tabs in groups, under the three areas Spaces gives it
(**My account** and **This space** are each person's, **Install** the
admin's). A wide window shows the list beside the page, a narrower one the
same groups in rows above it, and a phone one picker with the same groups.

| Area | Group | Tabs (`?tab=`) |
|---|---|---|
| My account | | Account (`account`) |
| This space | | Email (`email`), X (`x`), This space's data (`space_data`, once Spaces is on) |
| Install | AI & models | Providers & Connectors (`providers_connectors`), Agent (`agent`), Memory (`memory`), Voice (`voice`) |
| Install | Tools & connections | Tools (`tools`), MCP (`mcp`), Skills (`skills`), Documents (`documents`) |
| Install | Interface | Appearance (`appearance`), Shortcuts (`shortcuts`) |
| Install | Operations | System (`system`), Alerts (`alerts`), Backup (`backup`), Import/Export (`import`), Packages (`packages`), People (`people`, once Spaces is on) |

`/settings?tab=<id>` opens a tab, and the older names still work:
`?tab=connectors` and `?tab=models` open the matching part of Providers &
Connectors, `?tab=embedder` opens Memory at the embedder. A member is shown
My account and This space only, as before.

**Account → Active sessions** lists where you are signed in: this device
first, then the rest by when each was last used. Each row names the browser
and system (from the browser's own description, kept as a short name when
you sign in), how it signed in, when it was last active and when it began.
The first five are shown; **Show N more sessions** opens the rest. **End** signs one
out. When each session was last used is kept in `web_session_seen` (one
settings key, written with the session sweep), never in the session itself.

## 2. `kazma.yaml` — complete reference

The keys of the default file (`kazma.yaml`) with type and default, section by section. A few small ones are only in the file itself.

### `agent`

| Key | Type | Default | Description |
|---|---|---|---|
| `agent.name` | string | `kazma` | Bot display name. |
| `agent.version` | string | the release's version | The same as in `pyproject.toml`. `kazma --help` prints the installed version. |
| `agent.language` | string | `en` | UI/agent language. `ar` → RTL + Arabic; `en` → English. |
| `agent.rtl` | bool | `false` | Does not turn the pages: their direction follows the language (`ar` is right to left). |
| `agent.task_runtime.enabled` | bool | `true` | The task runtime: task plan, step budgets, plan card. `false` gives plain turns. |
| `agent.hooks.enabled` / `.pre_tool` / `.post_tool` | bool / list / list | `true` / `[]` / `[]` | Your own commands, run on this machine before and after a tool call. One before the call can deny it or rewrite its arguments; none can approve it. `KAZMA_TOOL_HOOKS=0` switches them off. |

#### `agent.topic_drift` — embedding topic-shift detection

Read live on every turn check (no restart needed to tune). **Fail-open**: if the
embedder is unavailable or `encode` errors, embedding drift never forces a shift —
regex/explicit and heuristic classifiers still apply.

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `agent.topic_drift.enabled` | bool | `true` | Embedding topic-drift detection on/off. Does not affect regex/heuristic shift classifiers. |
| `agent.topic_drift.threshold` | float | `0.55` | Cosine **distance** (1 − similarity) at which a turn is flagged as a topic shift. Clamped `[0.05, 0.95]`. Higher = only more dissimilar turns count as a shift. |

**Tuning direction:**
- **False shift** (agent abandons a legit multi-step task mid-flow) → **raise** the threshold.
- **Missed shift** (agent resumes the old task after a real pivot) → **lower** the threshold.

Both keys are read via `topic_drift_config()` from ConfigStore and overlay `kazma.yaml`.

#### `agent.nonstop` — Non-Stop & Self-Healing Execution Engine

Configurable via Settings UI (**Settings → Agent → Non-Stop & Self-Healing**), ConfigStore (`agent.nonstop.*`), or `kazma.yaml`. Read live on every turn execution (`get_nonstop_config()`).

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `agent.nonstop.enabled` | bool | `false` | Master switch for non-stop execution & watchdog. |
| `agent.nonstop.watchdog.stall_threshold_seconds` | float | `180.0` | Watchdog stall detection threshold in seconds. |
| `agent.tool_timeout_seconds` (not under `nonstop`) | float | `120` | Per-tool execution timeout. Unset, `KAZMA_TOOL_TIMEOUT_SECONDS` is used. `0` or less switches it off. Some long tools get at least their own, longer time. |
| `agent.nonstop.healing.max_recovery_attempts` | int | `3` | Max recovery & resume attempts before escalating. |
| `agent.nonstop.healing.backoff_base_seconds` | float | `5.0` | Exponential backoff base for watchdog recovery. |
| `agent.nonstop.healing.backoff_max_seconds` | float | `300.0` | Max backoff wait between recovery attempts. |
| `agent.nonstop.failover.enabled` | bool | `false` | Enable model failover chain on primary LLM failure. |
| `agent.nonstop.failover.chain` | list/str | `[]` | Ordered list or comma-separated string of failover model IDs. |
| `agent.nonstop.failover.cooldown_seconds` | int | `300` | Cooldown period in seconds before retrying a failed model in chain. |
| `agent.nonstop.ledger.enabled` | bool | `true` | Enable durable per-call LLM execution logging (`kazma-data/llm_calls.db`). |

### `models`

| Key | Type | Default | Description |
|---|---|---|---|
| `models.details` | dict | `{}` | What you set for a model in Settings → Providers & Connectors → Models → Model details, its price among it, under `provider:model` or the model's name. |

### `llm`

| Key | Type | Default | Description |
|---|---|---|---|
| `llm.base_url` | string | `https://api.openai.com/v1` | OpenAI-compatible endpoint. `/v1` is added if the address has no version of its own. Used as they are: Ollama (port 11434, or `ollama` in the host name), LiteLLM (port 4000, or `litellm` in the host name), Google's API hosts, a built-in provider's own address, and an address you marked to be used as typed. |
| `llm.api_key` | string | `''` | Key for the generic `llm.base_url`. See [API keys](#api-keys) for environment defaults. |
| `llm.model` | string | `gpt-6.1-terra` | Model or deployment name for the generic profile and providers without a default model. |
| `llm.max_tokens` | int | `4096` | Completion token cap. |
| `llm.temperature` | float | `0.7` | Sampling temperature. |
| `llm.timeout` | float | `60.0` | Per-request timeout (seconds). |
| `llm.gateway.url` | string | `''` | Optional LiteLLM **proxy** for OpenAI-compatible providers. Env `KAZMA_LITELLM_URL` wins. Native four-branch never uses this. |
| `llm.gateway.api_key` | string | `''` | Proxy master key (`LITELLM_MASTER_KEY`). Vault-encrypted. |
| `llm.gateway.include_local` | bool | `false` | Also send Ollama/LM Studio through the proxy (`KAZMA_LITELLM_LOCAL=1`). |
| `llm.gateway.fallback_direct` | bool | `false` | If the proxy is down, retry the original URL once (`KAZMA_LITELLM_FALLBACK_DIRECT=1`). |

### `mcp`

| Key | Type | Default | Description |
|---|---|---|---|
| `mcp.servers` | list | see below | MCP server definitions. |
| `mcp.servers[].name` | string | — | Server identifier. |
| `mcp.servers[].transport` | string | `stdio` | `stdio`, `sse`, or `streamable_http` (alias `http`). SSE and streamable_http support an `auth` field (bearer/custom header); streamable_http also tracks `Mcp-Session-Id` for resumable sessions (MCP 2025-03-26 spec). |
| `mcp.servers[].trust` | string | `approval_required` | `trusted` lets the server's tools run without the MCP gate's own approval card, except tools named like credentials. A chat still asks for each MCP tool, unless `KAZMA_MCP_SAFE_ALLOWLIST` names it or YOLO or an approval you gave for the chat covers it. With Spaces on, `trusted` counts only in the admin's own space. Under `KAZMA_PRODUCTION=1`, `trusted` counts only with `KAZMA_MCP_TRUSTED_IN_PROD=1`. |
| `mcp.servers[].command` | list | — | argv for stdio spawn. |

The IDE server is a separate program, `python -m kazma_gateway.mcp_server`. It takes `--root` (default `.`) and `--max-file-size` (default `1048576` bytes), and `KAZMA_MCP_IDE_ENABLED=false` makes it refuse tool calls. Nothing reads `mcp.ide_server.*` keys.

Shipped default server:

```yaml
mcp:
  servers:
    - name: filesystem
      transport: stdio
      workspace_bound: true
      trust: approval_required
      command: [npx, -y, '@modelcontextprotocol/server-filesystem@2026.8.31', '${KAZMA_ACTIVE_WORKSPACE}']
```

### `system_prompt`

Multi-line string. The default is Arabic-aware: "You are Kazma (كاظمه), an autonomous AI agent framework…" and instructs the model to respond in the user's language/dialect.

### `storage`

| Key | Type | Default | Description |
|---|---|---|---|
| `storage.engine` | string | `sqlite` | Checkpointer engine. |
| `storage.path` | string | `kazma-data/checkpoints.db` | LangGraph checkpointer DB. |
| `storage.vector_dim` | int | `384` | Informational: no store uses it. The dimension that counts is `memory.embedding.dim` (**1024** for the default BGE-M3). |

### `memory`

| Key | Type | Default | Description |
|---|---|---|---|
| `memory.enabled` | bool | `true` | Master switch (per-turn RAG, auto-store, consolidator). ConfigStore overlays yaml. |
| `memory.per_turn_retrieval` | bool | `true` | Inject top-k memories on every user turn. |
| `memory.auto_store` | bool | `true` | Heuristic durable / turn writes after each reply. |
| `memory.auto_store_mode` | str | `both` | `durable` \| `turns` \| `both`. |
| `memory.max_context_tokens` | int | `1000000` | The context window: compaction fires at 80 %, the history trim at 95 %. Which window applies, first match wins: `models.context_window.<model>` (one model's own window), Settings → Agent → Context Window (`context.max_context_tokens`), this key, then 1,000,000; the last three are capped at the model's own window when it is known, the model's own entry is taken as you set it (Settings → Providers & Connectors → Models → Model details: `models.details`, yours, or the provider's model list; providers stage 3). `agent.trim.token_budget` (settings store) sets the trim budget instead (kept between 4,000 and 95 % of the window). A chat that still outgrows it keeps your earlier requests and Kazma's plain replies, newest first (up to 16, each cut to 1,500 characters), so the conversation's thread survives the trim. |
| `memory.retrieval_top_k` | int | `5` | Top-K for per-turn RAG and compaction. |
| `memory.provenance` | bool | `true` | Tag memories with source metadata. |
| `memory.consolidation.enabled` | bool | `true` | Post-turn librarian (facts + graph triples). |
| `memory.consolidation.use_llm` | bool | `true` | LLM extract; heuristic fallback if fail/off. |
| `memory.consolidation.every_n_turns` | int | `1` | Run the model pass every N turns. If `memory.v2.extraction_every_n_turns` also limits calls, the turn must satisfy both intervals. |
| `memory.consolidation.skip_llm_in_demo` | bool | `true` | Shown in the memory health report only. Under `KAZMA_DEMO_MODE` the librarian takes facts from a chat without the model, whatever this says. |
| `memory.embedding.provider` | str | `local` | `local`, or `openai-compatible` for a remote embed API (`openai`, `nim`, `remote` and `voyage` are accepted too). |
| `memory.embedding.model` | str | `BAAI/bge-m3` | Embedding model id (multilingual, 1024-dim). |
| `memory.embedding.revision` | str | unset | Hugging Face revision of the local model named beside it in `kazma.yaml`; it never reaches a model chosen in Settings or by `KAZMA_EMBED_MODEL`. Unset, the two models Kazma ships (`BAAI/bge-m3`, and the Light profile's `ibm-granite/granite-embedding-97m-multilingual-r2`) load at Kazma's pinned commits and any other model follows its main branch. |
| `memory.embedding.dim` | int | `1024` | Must match the embedder. |
| `memory.embedding.base_url` | str | `https://integrate.api.nvidia.com/v1` | `/embeddings` endpoint, used only by a remote provider. Set your own before you switch the provider: the text of your memories is sent there. |
| `memory.embedding.api_key_env` | str | `KAZMA_EMBED_API_KEY` | Env var holding the remote API key. |

The embedder is also configurable from the Web UI: **Settings → Memory**
(save there takes effect after a server restart, and includes a one-click
background "Rebuild embeddings" action + the vector-space composition of
your memory DB). The ConfigStore override (`embedding.*`) takes precedence
over `kazma.yaml`; env vars (`KAZMA_EMBED_*`) win over both. After a model
switch, run the rebuild so every row lives in the same vector space.
Its **Model size** picks one of the two local models by name: Standard
(`BAAI/bge-m3`, 1024) or Light (`ibm-granite/granite-embedding-97m-multilingual-r2`,
384), written as these same `embedding.*` keys; the page shows each one's
measured memory and download, what a switch re-embeds, and the machine's
suggestion (`docs/plans/EMBEDDER_LIGHT_2026-12.md`). Setup asks the same on a
new install (`kazma setup install --memory-model standard|light`; an install
that asks nothing keeps Standard).

### Native skills

`NativeSkillLoader` loads the bundled skills from `kazma-skills/kazma_skills/native/` at startup. Upgrades remove the old defaults for `skills.path` and `skills.auto_discover`. Custom values remain stored for compatibility and have no effect on discovery.

### `connectors`

| Key | Type | Default | Token env var |
|---|---|---|---|
| `connectors.telegram.enabled` | bool | `true` | `TELEGRAM_BOT_TOKEN` |
| `connectors.discord.enabled` | bool | `false` | `DISCORD_BOT_TOKEN` |
| `connectors.slack.enabled` | bool | `false` | `SLACK_BOT_TOKEN` + `SLACK_APP_TOKEN` |

### `gateway`

| Key | Type | Default | Description |
|---|---|---|---|
| `gateway.rate_limits.telegram` | int | `30` | Messages one person may send per minute on Telegram. Past it Kazma answers "Slow down" (at most every 30 s) and leaves the rest unanswered; each one is logged and shows in the platform's Test. A flood guard, not Telegram's own send limit. |
| `gateway.rate_limits.discord` | int | `30` | The same for Discord. Shipped as `5` until 2026-10-01; an install still holding `5` moves to `30` at its next start. |
| `gateway.rate_limits.slack` | int | `30` | The same for Slack. Shipped as `1` until 2026-10-01, which allowed one Slack message a minute; an install still holding `1` moves to `30` at its next start. |
| `gateway.suggestions.enabled` | bool | `true` | Telegram, Discord and Slack: after a turn in which the agent used no tool, up to two "💡" hints when your message looks like a job for a tool (a link to read, something to search). `false` sends none. Read at startup. |
| `voice.enabled` | bool | `false` | Voice (STT inbound + TTS outbound) across **all platforms** (Telegram, Discord, Slack) + Web. Also settable at runtime via Settings → Voice. |
| `voice.stt_provider` | string | `openai` | Speech-to-text **name**: `openai`, `groq`, `cohere`, `nvidia`, or `faster-whisper`. API keys come from Settings → Providers & Connectors, not this block. Whisper is not a chat model. |
| `voice.stt_language` | string | `auto` | STT language (`auto`, `ar`, `en`, …). Settings uses the same `form-select` as the other Voice fields. |
| `voice.stt_model` | string | `default` | Transcription model id for the chosen STT provider (`default`: OpenAI's `gpt-transcribe`). |
| `voice.tts_provider` | string | `edgetts` | Text-to-speech provider: `edgetts` (free, default), `openai`, `nvidia`, `kokoro` (local), `coqui` (local). |

Voice is one setting, `voice.*`, the one Settings → Voice writes and every surface reads. It was `gateway.voice.*` in kazma.yaml, read once at boot beside it; a stored `gateway.voice` value moves to `voice` at the next start (providers stage 2).

### `safety.hitl`

| Key | Type | Default | Description |
|---|---|---|---|
| `safety.hitl.enabled` | bool | `true` | Master HITL switch (graph path). |
| `safety.hitl.require_approval_for` | list | see below | Danger tools for the **graph** path. |
| `safety.hitl.approval_timeout_seconds` | int | `300` | How long an approval card waits for an answer. The tool is then not run, and the model and the chat are told the approval expired. Also the swarm bus's request deadline. |
| `safety.hitl.auto_deny_on_timeout` | bool | `true` | Auto-reject paused tasks on timeout. |

The shipped `require_approval_for` names 65 tools. Two of them, the rest is in `kazma.yaml`:

```yaml
safety:
  hitl:
    enabled: true
    require_approval_for:
      - browser_click
      # ... file, git, GitHub, email, X, vault, memory and install tools
      - shell_exec
    approval_timeout_seconds: 300
    auto_deny_on_timeout: true
```

> The **swarm bus** uses `_EXTENDED_DANGER`, a copy of the canonical list (`CANONICAL_DANGER_TOOLS`) with the same contents, not a broader one. The canonical list is always added to the list above (unless `KAZMA_HITL_CANONICAL_FLOOR=0`), so this file cannot narrow it. For an **MCP** tool, see `mcp.servers[].trust` above. See [Security & Safety → danger-tool lists](security-and-safety#danger-tool-lists-three-of-them).

### `notifications.lifecycle`

Server status messages — one card each time Kazma is back up (how long it was down, whether each chat app connected, the build and the model) and one when startup fails. Sent where alerts go. Settings → Alerts → **Server status messages**. See [Deployment → Lifecycle notifications](deployment#10-lifecycle-status-notifications).

| Key | Type | Default | Description |
|---|---|---|---|
| `notifications.lifecycle.enabled` | bool | `true` | Master switch. |
| `notifications.lifecycle.events` | list | `[started, startup_failed]` | Which messages are sent: `started` (the card when Kazma is back up), `startup_failed`, `starting`, `shutting_down`. An empty list sends none. Until 2026-09-29 the default was all four -- three messages per restart -- and an install still holding that stored default is moved to the new one once at boot. |
| `notifications.lifecycle.restart_window_seconds` | int | `60` | A clean stop followed by a start within this window reads "Kazma restarted" instead of "Kazma started". `0` turns restart detection off (no downtime line either). |

Default:

```yaml
notifications:
  lifecycle:
    enabled: true
    events:
      - started
      - startup_failed
    restart_window_seconds: 60
```

They go to the alert routes below (`notifications.ops`). Kazma's own bots send to the chat in `connectors.telegram.swarm_chat_id`, `connectors.discord.swarm_channel_id` or `connectors.slack.swarm_channel_id`. With no destination set for any route, nothing is delivered, and only the log says so.

### `notifications.ops` — where Kazma's alerts go {#notifications-ops}

Problems and recoveries, the daily digest, the weekly report and the server status messages all go where these settings say. Settings → **Alerts** writes them; **Send a test alert** there sends one message the way a real alert travels and names each route that took it.

| Key | Type | Default | Description |
|---|---|---|---|
| `notifications.ops.channels` | list | every chat app set up | The routes: `telegram`, `telegram-group`, `discord`, `slack`. None chosen sends to every chat app that is set up. |
| `notifications.ops.telegram_bot` | string | `chat_bot` | Which Telegram bot sends the alerts: `chat_bot`, Kazma's own (the bot you talk to), or `alerts_bot`, a separate bot. |
| `notifications.ops.telegram_bot_token` | secret | — | The separate bot's token, from BotFather. Kept in the vault; never shown again. |
| `notifications.ops.telegram_bot_chat` | string | — | The chat the separate bot sends to: a number (your own chat's, or `-100...` for a group) or a public `@channel`. |
| `notifications.ops.telegram_group_chat` | string | — | The group the "Telegram (group)" route sends to. Empty: the swarm's output group. |
| `notifications.ops.notices_to_chats` | bool | `true` | `false` keeps information and success notices off the chat apps: they reach the bell and the daily digest only. |
| `guard.telegram.chat_id` | string | — | The chat the guard pages when Kazma itself is down, when Kazma's chat bot sends the alerts. |

With a separate alerts bot, the Telegram route goes to its chat and Kazma's chat bot no longer sends it; the group route sends to the alerts group with it; and the guard pages with it, to its chat. It can be Kazma Watch's bot, so every alert arrives in one chat. Send the bot `/start` from your own account first, or add it to the group. Saving asks Telegram whether the token is a bot and whether it can see the chat: a token Telegram does not know is refused and nothing is saved; a chat the bot cannot see yet is saved, and the page says what to do. If the alerts bot refuses a message (a revoked token, say), Kazma's chat bot sends it instead, and **Send a test alert** says so. The guard reads its settings again at a page when ten minutes have passed since the last time, so a change of bot reaches it without a restart.

### `ui`

| Key | Type | Default | Description |
|---|---|---|---|
| `ui.rtl` | bool | `true` | No effect: nothing reads it. The direction follows the language. |
| `ui.title` | string | `Kazma Dashboard` | No effect: nothing reads it. |

There is no `ui.host` or `ui.port`: nothing read them, and they were removed (`kazma_core/config_defaults.py`, `RETIRED_DEFAULTS`). Kazma listens on `KAZMA_PORT` (default `9090`, changed with `kazma setup port N`) and binds `KAZMA_HOST` (default `127.0.0.1`); see [Environment variables](../reference/environment-variables).

### `logging`

| Key | Type | Default | Description |
|---|---|---|---|
| `logging.level` | string | `INFO` | Log level. |
| `logging.format` | string | `json` | `json` or `text`, for the log file. |
| `logging.langfuse.enabled` | `auto` / bool | `auto` | `auto` = Langfuse when public+secret keys exist. `false` / `KAZMA_LANGFUSE=0` = off. |
| `logging.langfuse.public_key` | string | `''` | |
| `logging.langfuse.secret_key` | string | `''` | |

### `time_travel`

| Key | Type | Default | Description |
|---|---|---|---|
| `time_travel.enabled` | bool | `true` | Enable `/replay`. |
| `time_travel.max_snapshots` | int | `50` | Snapshot cap (per thread). ConfigStore override `time_travel.max_snapshots` (Settings → Memory → Time travel) takes precedence over this value; effective resolution is store > yaml > default. Applies at server startup. |
| `time_travel.retention_days` | int | `30` | Prune snapshots older than this many days (1–3650). ConfigStore override `time_travel.retention_days` (Settings → Memory → Time travel) is read LIVE by the daily maintenance loop — no restart needed. |
| `time_travel.auto_maintain` | bool | `true` | Enable the daily snapshot prune + VACUUM loop. ConfigStore override `time_travel.auto_maintain` is read live, same as `retention_days`. |
| `time_travel.db_path` | string | `kazma-data/snapshots.db` | Snapshot DB. |

### `swarm`

| Key | Type | Default | Description |
|---|---|---|---|
| `swarm.enabled` | bool | `true` | Master swarm switch. |
| `swarm.group_chat_id` | int | `0` | `SWARM_CHAT_ID` in the environment wins over it. |
| `swarm.default_pattern`, `swarm.auto_route` | str, bool | not in the file | No effect: nothing that runs the swarm reads them. |
| `swarm.max_concurrent_tasks` | int | `10` (at least 1) | Max concurrent swarm tasks. `KAZMA_SWARM_MAX_ACTIVE` wins over it. |
| `swarm.max_concurrent` | int | `5` | Fan-out / broadcast / consult worker concurrency. |
| `swarm.orchestrator.name` | string | `Kazma Orchestrator` | Orchestrator display name. |
| `swarm.orchestrator.profile` | string | `default` | Orchestrator profile id. |
| `swarm.workers` | list | `[]` | Populated at runtime via Web UI / `POST /api/swarm/workers`. |
| `swarm.output_target` | obj | none | `\{bot_token, chat_id, platform, enabled\}` — when set, the token must match the active Telegram bot token. |

### `cron.*` — scheduled reminders and tasks (ConfigStore)

Read live by the scheduler; a value out of range is refused when it is saved
(`PUT /api/settings/single`). The time zone has its own control (Settings,
`cron.timezone`); these keys have none on a page yet.

| Key | Type | Default (range) | Description |
|---|---|---|---|
| `cron.timezone` | string | empty (`KAZMA_TZ`, else UTC) | The zone a naive time and a clock time ("daily at 9am") are read in. |
| `cron.catchup_minutes` | int | `60` (1–10080) | How late a job may still fire after Kazma was down. A later one is *missed*, with one notice. `KAZMA_CRON_STALE_HOURS` is used when this is unset. |
| `cron.task_budget_seconds` | int | `300` (30–3600) | How long a fired agent task's turn may run. |
| `cron.max_jobs_per_tenant` | int | `500` (1–10000) | Jobs still holding work per tenant; a booking past it is refused. |
| `cron.max_jobs_per_thread` | int | `50` (1–1000) | The same, per conversation. |
| `safety.cron_fire_without_hitl` | bool | `false` | Fire agent tasks while approvals (HITL) are off. Off: tasks do not fire then (reminders still do). Under `safety.`, so the agent cannot set it. |

What a fired job may do: [Scheduled reminders and tasks](native-skills#scheduled-reminders-and-tasks).

### `pipelines`

Two predefined pipelines (lists of stages, each with `name`, `role`, `worker_name`, `depends_on`, `system_prompt`):

- **`standard`** — 4 stages: `researcher` (worker `core`) → `refiner` (worker `bridge`) → `builder` (worker `core`) → `validator` (worker `bridge`).
- **`quick`** — 2 stages: `researcher` (worker `core`) → `builder` (worker `core`).

### `backups`

| Key | Type | Default | Description |
|---|---|---|---|
| `backups.pg.enabled` | bool | `true` | Database dumps when Kazma runs on PostgreSQL. |
| `backups.pg.retention` | int | `3` | How many valid dumps stay on this machine. `KAZMA_PG_BACKUP_RETENTION` wins over it. |
| `backups.offsite.enabled` / `.keep` | bool / int | `true` / `7` | Copy backups off this machine, and how many copies are kept (`0` keeps all). The switch alone copies nothing: it also needs a provider from Settings → Backup or `backups.offsite.rclone_remote`. |
| `backups.extra_paths` | string | `research` | Folders and files of the install folder to back up too, separated by commas. Your value replaces the default; `kazma.yaml` is always included. |

### `documents.*` — Document Intelligence (ConfigStore / Settings UI)

Not every key is in the shipped `kazma.yaml` skeleton; the authoritative defaults
live on `DocumentConfig` (`kazma_core/documents/config.py`) and are read **live**
via `get_document_config()`: each operation takes one snapshot of the
`documents` settings and keeps it to the end. Configure with:

- **Settings → Documents** (`/settings?tab=documents`): durable writes, shadow
  and authoritative mode, intake size and file count, worker timeout and
  memory, the storage free-space floor, malware scan mode and fail-closed,
  OCR, reading ruled tables on scanned pages (`documents.ocr.tables`), GC and
  indexing; it also shows whether a malware scanner was found
- `GET/PUT /api/settings/documents` (those same fields)
- `PUT /api/settings/single` with a nested key, for every other key
- optional `kazma.yaml` seed under a `documents:` section

A saved value that cannot be read as its type is not replaced by a default:
document operations answer 503 `document_policy_unavailable` until it is
corrected, and a settings store that cannot be read refuses document work
too. On saving, these routes check only `documents.ocr.engine` (`auto`, `neural`
or `tesseract`, else a 400) and the worker profile, no other `documents.*` value.

| Key prefix | Purpose |
|---|---|
| `documents.enabled` / `shadow` / `default_authoritative` | Rollout mode (disabled / shadow / compatibility / authoritative) |
| `documents.storage_root` | Where documents, uploads in progress and worker scratch live (restart to change) |
| `documents.intake.*` | Max bytes/files, remote fetch limits, `lease_seconds` (300: how long an upload may go without renewing its reservation before another process may take it over) |
| `documents.limits.*` | Pages, cells, archive members, compression, pixels, … |
| `documents.security.*` | Malware scan mode (`auto`) and fail-closed (off, but on by default under `KAZMA_PRODUCTION=1`), `remote_parse` (third-party salvage, default off), `local_salvage` (Docling inside the worker, default on) |
| `documents.render.embed_html_fonts` | Inline the pinned font in HTML exports (default on) |
| `documents.ocr.*` | Enable, `engine`, languages, DPI, confidence, timeout, output limit; `tables` (default on): ruled tables on scanned pages are read cell by cell, at most 600 cells and 120 s a page; a table not read within those bounds keeps the page's own reading |
| `documents.workers.*` | Timeout, memory, concurrency, lease, heartbeat, retries, result size |
| `documents.indexing.*` | Chunk tokens, overlap, preserve tables/pages |
| `documents.retention.*` / `documents.gc.*` | Retention windows + GC schedule / bounds |
| `documents.capacity.*` | Queue caps, rate/byte windows, storage free floor, `max_concurrent_uploads` (4 uploads received at once per process) |
| `documents.quotas.tenant_bytes` | Storage per tenant in bytes (10 GiB). There is no page quota |

Seven keys are bound to stores and workers built at start and take effect after
a restart: `documents.storage_root`, `documents.quotas.tenant_bytes`, and
`concurrency`, `lease_seconds`, `heartbeat_seconds`, `retry_base_seconds` and
`retry_max_seconds` under `documents.workers.`. Until then readiness reports
`policy.restart_required` with the configured and effective values, and the
Documents page says some saved settings need a restart.

`security.execution.container_required` (the strict execution profile, not a
`documents.*` key) also refuses the local `process` document worker profile.

**Env (backend selection and worker isolation):**

| Variable | Default | Purpose |
|---|---|---|
| `KAZMA_DOCUMENTS_JOBS_BACKEND` | unset | `sqlite` forces SQLite job queue; else Postgres when platform uses PG |
| `KAZMA_DOCUMENTS_METADATA_BACKEND` | unset (`auto`) | `sqlite` / `postgres` / `auto` (auto follows jobs) |
| `KAZMA_DOCUMENT_WORKER_ISOLATION` | `process` | `process` (local child, no filesystem or network isolation) or `container` (the document worker broker); with `KAZMA_DOCUMENT_BROKER_URL` and `KAZMA_DOCUMENT_BROKER_TOKEN_FILE` |
| `KAZMA_DOCUMENT_SOAK_ITERATIONS` | `100` | Repetitions of the certification script's extended parse smoke (`--soak`); not a multi-day soak |

Every document variable: [Environment variables](../reference/environment-variables.md#document-intelligence).

Full product guide: [Document Intelligence](document-intelligence). Ops:
[Document processing](../ops/document-processing).

### `security.cloudflare_access` -- Cloudflare's signed pass (Settings → People) {#cloudflare-access}

One value, `{"on", "team", "audience"}`, kept in the settings store and off by
default. Saved only on **Settings → People → Cloudflare's signed pass**, from
the owner's own sign-in: `config_save`, every generic settings save and a
settings restore refuse it, and no environment variable sets it.

| Field | Value |
|---|---|
| `on` | `true` while Kazma checks the pass on members' requests |
| `team` | The team's address, `name.cloudflareaccess.com`. Kazma reads the team's keys from it, and only from an address that ends so |
| `audience` | The Access application's Audience (AUD) tag: 64 characters |

It works only with [Spaces](spaces.md) on. What it checks and whom it refuses:
[Check Cloudflare's signed pass](spaces.md#check-cloudflares-signed-pass).

---

## 3. Environment variables

### 3.1 Documented in `.env.example`

| Variable | Purpose | Default |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | Telegram adapter token. | placeholder |
| `DISCORD_BOT_TOKEN` | Discord adapter token. | empty |
| `SLACK_BOT_TOKEN` | Slack bot token. | empty |
| `SLACK_APP_TOKEN` | Slack app token (Socket Mode). | empty |
| `OPENAI_API_KEY` | OpenAI or the generic `llm.base_url` you configure. | empty |
| `DEEPSEEK_API_KEY` | Key for the `deepseek` provider. | empty |
| `ANTHROPIC_API_KEY` | Key for the `anthropic` provider. | empty |
| `<PROVIDER>_API_KEY` | The same for most other providers: `GROQ_API_KEY`, `XAI_API_KEY` and so on. On a new install, a provider in Kazma's first list starts switched on when its key is found here. The others (Moonshot, Cerebras and more) you add in Settings first. See [API keys](#api-keys). | not listed |
| `GOOGLE_CLOUD_PROJECT` | GCP project for Vertex AI (if ADC lacks a default). | commented out |
| `SWARM_CHAT_ID` | Swarm group chat id (feeds `swarm.group_chat_id`). | empty |
| `KAZMA_SECRET` | Owner sign-in, API authentication, approvals and skill signing. Required off loopback. `KAZMA_HOST` selects the address. | generated on loopback |
| `KAZMA_VECTOR_PATH` | Vector memory dir. | `vector_memory` in the data folder (`kazma-data`) |
| `KAZMA_VECTOR_COLLECTION` | No effect: no code reads it. | commented out |
| `KAZMA_VECTOR_MODEL` | Embedding model (legacy alias — prefer `KAZMA_EMBED_MODEL`). | `BAAI/bge-m3` |

### 3.2 Sign-in and other environment variables

| Variable | Purpose | Location |
|---|---|---|
| `KAZMA_AUTH_DISABLED` | A configured or generated `KAZMA_SECRET` takes priority. Refused off loopback or behind a declared proxy. | `config_store.py`, `security/boot_guard.py` |
| `KAZMA_DISCLOSURE_KEY` | Disclosure HMAC key; auto-generated if unset. | `config_store.py` |
| `KAZMA_API_KEY` | General fallback for Bearer authentication. | `model_registry.py`, `llm_provider.py` |
| `KAZMA_MAX_COST` | Cost breaker ceiling in USD (default `$5.00`). It stops the agent only when you have also been silent for the silence window. `0` switches the whole breaker off, the hard ceiling too. | `cost_breaker.py` |
| `KAZMA_HARD_MAX_COST` | Hard ceiling that stops the agent at once (default `$15.00`). It does not follow `KAZMA_MAX_COST`: lower it too if you lower that one. | `cost_breaker.py` |
| `KAZMA_SILENCE_WINDOW` | Cost breaker silence window (default `900` s, 15 minutes). | `cost_breaker.py` |
| `KAZMA_SEMANTIC_CACHE` | Retired 2026-09-30 (the semantic response cache was removed, audit AUD-001); setting it only logs a warning. | `kazma_ui/app.py` |
| `KAZMA_FETCH_MAX_BYTES` | Streamed response byte limit for `read_url` (default `5000000` / 5 MB). | `tools/read_url.py` |
| `KAZMA_CRAWL_RESPECT_ROBOTS` | Default `1`: enforce bounded KazmaBot checks for automated crawl/KB/research saves. Explicit `0` is visible; failed checks refuse crawling. Only `0`/`1` are valid. | `web_acquire/robots.py` |
| `KAZMA_BROWSER_CGROUP_ROOT` | Linux only: absolute writable delegated cgroup v2 root; defaults to the service's current cgroup. Requires memory/pids/CPU/group-kill controls. Rendering refuses missing controls; host delegation is operator-managed. | `web_acquire/browser_cgroup.py` |
| `KAZMA_OTLP_ENDPOINT` | OTLP HTTP JSON trace collector endpoint. | `swarm/tracing.py` |
| `KAZMA_TOOL_TIMEOUT_SECONDS` | Per-tool execution timeout in seconds (default `120`), when `agent.tool_timeout_seconds` is not set. | `agent/graph_helpers.py` |
| `KAZMA_HUB_DB` | Hub SQLite registry path. | `hub/cli.py` |
| `KAZMA_HUB_URL` | Hub API base (default `https://hub.kazma.ai`). | `hub/cli.py` |
| `KAZMA_PORT` | The server's port (default `9090`), used by the server, its guard and the `kazma` commands that reach it. | `serve.py`, `kazma_cli/gateway.py` |
| `HF_HUB_DISABLE_SYMLINKS_WARNING` / `HF_HUB_DISABLE_TELEMETRY` | Silence HuggingFace telemetry (set by CLI). | `main.py` |

---

## 4. API keys {#api-keys}

Saved rows use their saved key, then the uppercase row name with punctuation replaced by `_` and `_API_KEY` appended (`Z.AI` uses `Z_AI_API_KEY`). On the preset's HTTPS host, its variable comes next. Agent Platform uses `VERTEX_API_KEY`. For saved Bearer rows, `KAZMA_API_KEY` comes last.
With `KAZMA_PROVIDER` and a key variable, Kazma uses the provider's default model unless a saved selection applies, and `KAZMA_MODEL` chooses another. Self-hosted servers can use `llm.api_key` with `llm.base_url`.
The generic remote profile checks `llm.api_key`, `CUSTOM_API_KEY`, `OPENAI_API_KEY` and `KAZMA_API_KEY` in order. Local servers can run without a key.

Provider-specific **dummy keys** for local servers (`get_dummy_api_key` in `url_utils.py`):

| Server | Dummy key |
|---|---|
| LM Studio (:1234) | `sk-lm-studio-dummy-key` |
| Ollama (:11434) | `ollama` |
| LiteLLM proxy (:4000) | `sk-litellm-dummy-key` |
| other localhost | `not-needed` |

**Google** signs in one of three ways: with an API key through AI Studio (saved in Settings, or `GEMINI_API_KEY` / `GOOGLE_API_KEY`), with Application Default Credentials through Vertex AI, or with an API key through the separate **Google Agent Platform (API key)** preset. With Application Default Credentials no key is needed: `GeminiProvider` (`google_llm.py`) fetches a bearer token for each call. Project resolution: explicit `project_id=` > `GOOGLE_CLOUD_PROJECT` > `CLOUDSDK_CORE_PROJECT` > `google.auth.default()` > ADC `quota_project_id` > gcloud `config_default`.

Keys are stored per-provider in ConfigStore `providers.list` (each entry has `api_key`, `base_url`, `models`, …). Masked placeholders (`***`) are rejected on upsert unless a real key already exists; keys are masked wherever Settings shows them.

---

## 5. The Model Registry

`ModelRegistry` (`model_registry.py`) is a process-wide singleton (module global `_registry`, thread-safe via `threading.RLock()`). Backward-compat alias: `UnifiedModelRegistry`.

### 5.1 Lifecycle

| Function | Purpose |
|---|---|
| `initialize_model_registry(config_store)` | Construct + deserialize + seed presets. |
| `get_model_registry()` | Retrieve singleton (raises `RuntimeError` if uninitialized). |
| `reset_model_registry()` | Teardown. |

### 5.2 Built-in provider presets

From `kazma-core/kazma_core/providers.py`. Most presets speak the OpenAI Chat Completions wire format and work through the generic `LLMProvider` (Bearer auth). **Four providers have dedicated native classes** (see [LLM Providers](../reference/llm-providers)) because their auth/schema differs: `google` → `GeminiProvider`, `anthropic` → `AnthropicProvider` (native `/messages` API), `azure` → `AzureProvider` (`api-key` header + `api-version`), `bedrock` → `BedrockProvider` (AWS SigV4 + Converse API).

| Key | Display name | `base_url` | `auth_header` | Native class? |
|---|---|---|---|---|
| `openai` | OpenAI | `https://api.openai.com/v1` | `Bearer` | no |
| `anthropic` | Anthropic | `https://api.anthropic.com/v1` | `x-api-key` | **yes** — `AnthropicProvider` |
| `deepseek` | DeepSeek | `https://api.deepseek.com/v1` | `Bearer` | no |
| `google` | Google Gemini | *(computed per project/location)* | `Bearer` | **yes** — `GeminiProvider` |
| `xai` | xAI / Grok | `https://api.x.ai/v1` | `Bearer` | no |
| `openrouter` | OpenRouter | `https://openrouter.ai/api/v1` | `Bearer` | no |
| `groq` | Groq | `https://api.groq.com/openai/v1` | `Bearer` | no |
| `mistral` | Mistral AI | `https://api.mistral.ai/v1` | `Bearer` | no |
| `together` | Together AI | `https://api.together.xyz/v1` | `Bearer` | no |
| `cohere` | Cohere | `https://api.cohere.ai/compatibility/v1` | `Bearer` | no |
| `fireworks` | Fireworks AI | `https://api.fireworks.ai/inference/v1` | `Bearer` | no |
| `perplexity` | Perplexity | `https://api.perplexity.ai` | `Bearer` | no |
| `ai21` | AI21 Labs | `https://api.ai21.com/studio/v1` | `Bearer` | no |
| `nvidia` | NVIDIA NIM | `https://integrate.api.nvidia.com/v1` | `Bearer` | no |
| `azure` | Azure OpenAI | *(computed from resource + deployment)* | `api-key` | **yes** — `AzureProvider` |
| `bedrock` | AWS Bedrock | *(computed from region)* | `Bearer` (SigV4) | **yes** — `BedrockProvider` |
| `ollama` | Ollama (Local) | `http://127.0.0.1:11434/v1` | *(none)* | no |
| `lm-studio` | LM Studio (Local) | `http://localhost:1234/v1` | *(none)* | no |
| `custom` | Custom Endpoint | *(blank)* | `Bearer` | no |

`zai` (Z.AI) is in the first list too. Settings' Add dialog offers more presets, among them `vertex_key` (Google Agent Platform, API key), `moonshot`, `cerebras` and `vllm`; `PROVIDER_PRESETS` in `providers.py` is the whole list. Hardcoded `GEMINI_MODELS`, for Application Default Credentials (Vertex AI has no static `/models` endpoint, and no region serves a 3.x model): `gemini-2.5-flash`, `gemini-2.5-pro`, `gemini-2.5-flash-lite`. An AI Studio key lists its own models; until it has, `AI_STUDIO_MODELS`.

> **Default-enabled provider:** None. On a new install a provider in the first list starts switched on only when its key is in the environment, and `google` also when a Google Cloud project is found on the machine (`default_provider_entries` in `model_registry_store.py`). All others must be configured before use. `custom` is excluded from preset seeding.

### 5.3 Model discovery

`discover_models(provider_name)` (`model_registry.py`) hits `\{base_url\}\{models_endpoint\}` (default `/models`), parses the OpenAI `\{"data":[\{"id":...\}]\}` shape, with an **SSRF guard** (`kazma_core.security.ssrf.check_model_server_url`). Google, Azure and Bedrock have their own way. Results cached in `_discovered_models`.

### 5.4 ConfigStore keys (registry)

| Key | Purpose |
|---|---|
| `providers.list` | Stored provider array, each provider's health included. |
| `models.saved.*` | Saved model profiles. |
| `models.defaults.*` | Per-task defaults (`chat`, `code`, `research`, `fast`, `vision`, `general`). **Wins over** keyword `ModelRouter.classify` (e.g. `"code"` in a prompt cannot override `models.defaults.code`). Env `KAZMA_MODEL` still wins. |
| `llm.model`, `llm.base_url`, `llm.api_key` | Legacy fallbacks. |
| `registry.active_provider`, `registry.active_model`, `registry.discovered_models` | Active selection + cache. |

---

## 6. `retry` keys

The retry/backoff helpers read overrides from ConfigStore (`retry.py`):

| Key | Default | Description |
|---|---|---|
| `retry.max_attempts` | `3` | Max retry attempts. |
| `retry.min_wait` | `2` (s) | Min backoff. |
| `retry.max_wait` | `10` (s) | Max backoff. |

> A model call is retried when the failure can pass: a network or timeout error, a 429, or a 5xx answer. Other 4xx errors are not retried as they are; when the provider refuses one part of a request, such as a parameter, Kazma may ask again without it. A 429 is retried up to 3 times by the provider's client itself, which waits as long as `Retry-After` says (1 to 60 s, 30 s without it) and longer each time; the keys above do not change that. A 429 that says the account has no credit left is not retried.

---

## 7. Security config files

### 7.1 `kazma-permissions.yaml`

The shipped file changes nothing by itself. Both parts below come on top of
approvals. Restart Kazma after a change: a file that was read once stays in memory.

**`users:`** covers Kazma's own tools, not those of MCP servers. The list of
`users.default` applies when any user has a nonempty `allowed` or `denied`
list, or when `KAZMA_PERMISSIONS_ENFORCE=1`. Use lists of tool names. An
explicit denial overrides `allowed: ["*"]`. With only `denied`, every local
tool is refused; add `allowed: ["*"]` to allow the rest. An empty key means
nothing is set. With `KAZMA_PERMISSIONS_ENFORCE=1`, a missing or empty file
means every local tool is refused.

**`divisions:`** limits MCP servers when `KAZMA_DIVISION` (or the setting
`agent.division`) names a division: a server in its `denied_mcp_servers`, or
missing from its `allowed_mcp_servers`, is blocked. An empty
`allowed_mcp_servers` allows every server that is not denied.

If Kazma cannot read the file, it refuses the affected calls and logs the
error. Invalid user rules block local tools; invalid division rules block MCP
calls in that division. Fix the file and try again: a failed read is retried
on the next call.

Kazma uses these two parts. The shipped file:

```yaml
divisions:
  gas_oil:
    allowed_mcp_servers: [oil-pricing-api, contract-manager, supplier-directory]
    denied_mcp_servers:  [tourism-booking-api, general-inventory-api]
  tourism:
    allowed_mcp_servers: [booking-engine, hotel-api, flight-search]
    denied_mcp_servers:  [oil-pricing-api, contract-manager]
  general_trading:
    allowed_mcp_servers: [inventory-api, supplier-directory, procurement-api]
    denied_mcp_servers:  [oil-pricing-api, booking-engine]

cross_division_rules:
  require_explicit_approval: true
  max_approval_duration_hours: 24
  notify_admins: true
  audit_all_access: true
```

### 7.2 `kazma-security.yaml` (removed)

The file `kazma-security.yaml` was removed on 2026-11-27. It declared the security program for people (contacts, response windows, no paid bounty), and no code read it: its `scanning` and `hardening` keys looked like a schedule and never ran. The program is stated in root [`SECURITY.md`](https://github.com/KazmaAI/kazma/blob/main/SECURITY.md) and on [Security policy](../security/security-policy). The hardening report and the dependency scan run on demand through `GET /api/security/hardening` and `GET /api/security/deps` ([Security & Safety](security-and-safety)).

### 7.3 `proxy.*` keys (scraping proxy provider addon)

Opt-in. Configured via **Settings → System → Proxy Provider** (the values below
live in ConfigStore under `proxy.*`; `proxy.password` auto-vault-encrypts). The
active provider is re-read live on every fetch — no restart needed.

| Key | Default | Purpose |
|-----|---------|---------|
| `proxy.provider` | `none` | `none` (direct) \| `anyip` \| `brightdata` \| `oxylabs` |
| `proxy.host` | the provider's (`portal.anyip.io`) | Proxy endpoint host |
| `proxy.port` | the provider's (`1080` for anyip) | Proxy endpoint port |
| `proxy.username` | _(empty)_ | anyip username (e.g. `user_YOURID`) |
| `proxy.password` | _(empty, vault)_ | anyip password |
| `proxy.network` | `mixed` | `residential` \| `mobile` \| `mixed` |
| `proxy.country` | _(empty)_ | Optional ISO country code (e.g. `US`) |
| `proxy.session_sticky` | `false` | `true` = same IP across requests (logins); `false` = rotate per request |

See [Web research → Bulletproof scraping](web-research#bulletproof-scraping-proxy-provider-addon-ipua-rotation).

---

## Settings durability and outage recovery {#settings-durability-and-outage-recovery}

Settings must be stored in the configured SQLite or PostgreSQL database.
If initialization fails, no workers or automation start, and Kazma does not
substitute a writable memory store. If the database is still away a minute into
the start and Kazma has its local copy of the settings, it starts read-only:
chat messages are kept and answered later, the web refuses every change
(`KAZMA_READ_ONLY_START=0` switches this off). The managed guard remains
responsible for restarting the server once storage is available.

An operational settings-write failure returns HTTP 503 with
`code: config_store_unavailable` and `Retry-After: 5`. Save controls show the
error and keep the entered values. They do not automatically resend writes.
An acknowledgement can be lost after a commit, so the error does not prove
that the database rolled back. Restore storage, reload the settings, review
what was persisted, then retry only the changes still needed.

For PostgreSQL, failed pool attempts are closed and pool retries are bounded;
the settings initialization loop does not multiply them. Boot schema checkout
and statements each have a five-second timeout. Normal queries retain their
existing timeout policy. SQLite initialization makes up to four attempts.

See [Settings save failed](troubleshooting-and-workarounds#settings-save-failed)
and the [operator recovery and evaluation workflow](https://github.com/KazmaAI/kazma/blob/main/docs/DURABLE_SETTINGS_AND_LIVE_EVAL.md).

## Research and crawler alerts

**Settings → System → Web acquisition → Read alert settings** configures the
local progress/result monitor. Monitoring and completion alerts default on;
the no-progress warning defaults to 180 seconds and the fresh low-credit
threshold to 100. Settings are persisted in the existing settings database.
External delivery follows **Settings → Alerts**; the local bell retains
observations independently of external delivery. See
[Progress and result alerts](web-research#progress-and-result-alerts) for
outcomes, retention, delivery receipts and local-first scope.

| Control | Default | Allowed value |
|---|---|---|
| Monitoring enabled | `true` | Boolean |
| Completion notifications | `true` | Boolean |
| No observed progress threshold | `180` seconds | Integer, 30–3600 |
| Fresh low-credit threshold | `100` | Integer, 0–1000000000 |

The administrator API is `GET/PUT /api/settings/acquisition/monitor`. Save the
complete settings object; invalid fields or types return 422. The monitor
reads local evidence every 15 seconds and never refreshes provider balances.
Acquisition policy is configured separately through the documented environment
variables; these alert controls do not grant hosted-service permission.

## Documentation Audit Notes

- **Memory flags** are read via `kazma_core.memory.config` (ConfigStore ← yaml). See [Memory & RAG](memory-and-rag) and `docs/plans/MEMORY_REMAINING.md`.
