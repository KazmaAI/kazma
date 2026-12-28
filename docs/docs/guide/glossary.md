---
id: glossary
title: Glossary
sidebar_label: Glossary
description: Kazma Glossary — code-audited reference (unified docs, v0.9+)
---
> This page is published at [kazma.ai/docs/glossary/](https://kazma.ai/docs/glossary/) ([Arabic](https://kazma.ai/ar/docs/glossary/)).

> Terms used throughout Kazma, with precise meanings grounded in the codebase.

---

## A

**Adapter (platform)**
A class that translates a platform's native events (Telegram updates, Discord gateway events, Slack socket events) into Kazma's `IncomingMessage` and renders `OutboundMessage` back. All extend `BaseAdapter` (`kazma-gateway/.../gateway.py`). Distinct from **bus adapter**.

**Adapter (bus)**
A separate adapter for swarm human approvals. `TelegramBusAdapter`, `DiscordBusAdapter` and `SlackBusAdapter` subclass `BusAdapter` (`kazma_core/swarm/bus.py`). `kazma_gateway/chat_adapters.py` selects one available sender directly, combines multiple senders with `FanOutBusAdapter`, or uses `NullBusAdapter` when none is available. The first valid decision settles a shared approval.

**Agent handler**
The bridge between platform adapters and the supervisor graph. Now an `agent_handler/` **package** (decomposed from the old `agent_handler.py` file). Owns platform isolation.

**ACP (Agent Client Protocol)**
Zed's JSON-RPC protocol for editors hosting a coding agent over stdio. Kazma implements a baseline server as `kazma acp` (`initialize`, `session/new`, `session/prompt`, `session/cancel`, `session/update` tool-call chunks, `session/request_permission` for HITL). Same graph as `kazma ask`.

**Aggregation**
How fan-out results are combined: `collect`, `first_valid`, `merge_all`, `vote`, `synthesize` (`swarm/aggregator.py`).

**Authority (Context)**
`ContextAuthority` (`authority.py`) — decides when to compact the conversation (at 80% of the context window) and invokes the `CompactionEngine`.

**AutoScaler**
Spawns `\{name\}-pool-\{tag\}-\{n\}` workers (the tag changes at every start) from templates when `auto` routing finds no capable worker or a task names a template; reuses idle instances and later reaps them.

---

## B

**Blackboard (pipeline)**
The shared context passed between pipeline stages; each stage sees prior stages' outputs.

**BlackboardStore**
The shared scratchpad object passed between pipeline/fan-out/consult workers; each stage reads prior outputs and writes its own.

**Bounded concurrency**
`BoundedConcurrency` (`reliability.py`) — an `asyncio.Semaphore` wrapper limiting parallel dispatches (default 5).

**Breaker (circuit)**
`CircuitBreaker` (`reliability.py`) — three-state (CLOSED/OPEN/HALF_OPEN) failure isolator. The half-open state allows exactly one probe (`_probe_in_flight`).

**Bus (message)**
The singleton (`get_message_bus()`, `bus.py:428`) that routes swarm HITL approval requests to the active platform bus adapter.

---

## C

**Checkpointer**
The LangGraph persistence layer (`AsyncSqliteSaver` on `kazma-data/checkpoints.db`, or `AsyncPostgresSaver` on Postgres) that stores conversation state and HITL pauses.

**CheckpointManager**
`swarm/checkpoint_manager.py` — owns paused-pipeline state, arms auto-reject timeouts, persists to the task store (SQLite or Postgres) and restores saved pauses on restart.

**Classify (MCP tool)**
`classify_mcp_tool()` (`mcp/manager.py:507`) classifies a runtime-discovered MCP tool by its underlying tool name as `danger`, `safe` or `unknown`. Unknown tools require approval by default.

**Code-switch token**
An English/Latin run embedded inside Arabic text, tagged `CODE_SWITCH` by the dual tokenizers so it is preserved rather than transliterated or stemmed.

**CommandConsole**
The TUI's vim-style `:`-activated command bar (enter ex-style commands such as `:theme`, `:tab logs`).

**Compaction**
`CompactionEngine` (`compaction.py`) — summarises the conversation when it nears the context window. In the default wiring, only the LLM summarise step runs (memory retrieval + checkpointing are no-ops).

**ConfigStore**
The SQLite- or Postgres-backed runtime settings store (`config_store.py`) that overrides `kazma.yaml`. Singleton via `get_config_store()`. SQLite uses WAL + `busy_timeout=5000`.

**CONSULT**
A swarm pattern: gather parallel opinions from multiple workers, then LLM-synthesize.

**ContextAuthority**
See *Authority*.

**CostCircuitBreaker**
`cost_breaker.py` checks cumulative spend. By default, the soft limit trips at $5.00 after 15 minutes without user interaction. The hard limit trips immediately at $15.00. Both limits and the silence window are configurable.

---

## D

**Danger tool**
A tool that requires HITL approval before execution. There are **three** lists (graph/swarm/MCP) — see [Security & Safety](security-and-safety#danger-tool-lists-three-of-them).

**Delegation**
*Removed.* An inter-agent task handoff with cryptographic integrity (Ed25519 / AES-GCM) that was never wired in; its archived code was deleted on 2026-07-28. Multi-worker work uses SwarmEngine handoffs, and nothing signs or encrypts it.

**DISPATCH**
A swarm pattern: one worker handles a task.

**Document Intelligence**
Durable document platform under `kazma_core/documents/`: quarantine → sniff →
isolated parse/OCR → optional index/generate/redact. Public durable boundary is
`DocumentIngestionService`; execution is `DocumentService`. Surfaces: Web
`/documents`, `/api/documents/*`, `document-platform` tools, gateway
`/documents`, TUI Documents tab. See [Document Intelligence](document-intelligence).

**DocumentIR**
Canonical immutable intermediate representation of a parsed document (pages,
blocks, hashes) stored as a per-version manifest — paged reads do not re-parse
hostile bytes.

**DocumentJobState**
Durable job lifecycle enum: `received` → `quarantined` → `validating` →
`ready_to_parse` / `ocr_required` → `parsing` / `ocr_running` → … → `ready`
(plus `retry_wait`, `rejected`, `cancelled`, `dead_letter`).

**Document worker profile**
Where untrusted documents are parsed, edited and rendered
(`KAZMA_DOCUMENT_WORKER_ISOLATION`). `process` (default): a child process with a
scrubbed environment and memory/CPU limits, no filesystem or network
confinement — reported as unqualified for hostile documents. `container`: a
document broker runs each job in a fresh attested container with no network
and no mounts; there is no fallback to `process`.

**Dormant gate**
A HITL gate that is inactive because `hitl_config` was not passed at graph build time (all tools go to `safe_tools`, except those that always need a person's approval: Kazma refuses them).

---

## F

**FAN_OUT**
A swarm pattern: parallel execution across workers with bounded concurrency, then aggregation.

**Fallback chain**
Sequential worker fallbacks after primary failure (`reliability.py`).

---

## H

**Handoff**
A worker transferring a task to another worker mid-execution. Capped at depth 5 and 2 visits per worker (`handoff_guards.py`).

**HITL**
Human-in-the-Loop. Kazma has **three** independent HITL gates: graph interrupt (chat), swarm bus (dispatch), pipeline checkpoints.

**Hub**
The skill registry/marketplace (`kazma_core/hub/`) with signing, certification, and search (`kazma hub …`).

---

## I

**i18n**
The EN/AR translation system in `kazma-ui/kazma_ui/i18n/`: one catalog module per UI section, merged at import (no separate language files). Drives `dir`/`lang` per request.

**interrupt()**
LangGraph's suspension primitive, called in `tool_worker_node` for danger tools. Resumed via `Command(resume=...)`.

**InProcessWorker**
The worker implementation for both `in_process` and `telegram_bot` worker types (`worker_factory.py`).

---

## L

**LSP (IDE)**
Workspace-scoped language intelligence on `/ide` (`kazma_core/ide/lsp.py`). Hover, complete, go-to-definition, outline, and Python/JSON syntax diagnostics over `POST /api/ide/lsp`. Uses the code index; not a pylsp daemon. Kill-switch: `KAZMA_IDE_LSP=0`.

---

## M

**Majlis**
The Gulf cultural conversational protocol (`majlis.py`) — 4-phase: GREETING → SOCIAL → TRANSACTION → FAREWELL. A core module, not a UI toggle.

**MCP**
Model Context Protocol. External tool servers (stdio or SSE) proxied into the agent. SSE supports bearer auth; stdio does not.

**ModelRegistry**
The process-wide singleton (`model_registry.py:199`) managing providers, models, discovery, and the active selection. Alias: `UnifiedModelRegistry`.

---

## O

**OutputValidator**
`reliability.py` — validates worker output against a Pydantic model, JSON Schema, or simple type dict.

---

## P

**Phonebook**
`swarm/phonebook.py` — looks up a saved worker by its name in the **WorkerRegistry** and builds it, ready to run. A task sent with `SwarmEngine.dispatch_by_name` also gets what memory (V2 recall) holds about similar work.

**PermissionLevel**
*Removed.* The former tool-access tiers of swarm workers (`READ_ONLY`, `SYSTEM_EXEC`, `FULL_ACCESS`). A worker's tools are now the `tools` list of its **WorkerCapabilities**.

**Pipeline**
A swarm pattern: ordered stages sharing a blackboard, with optional HITL checkpoints.

**Platform isolation**
The gateway keeps `chat_id`, `user_id` and `message_id` in its `SessionStore`. The graph receives a delivery address in `_gateway.delivery_target`, built by `_build_target_id()`.

---

## R

**RRF**
Reciprocal Rank Fusion — a rank-blending algorithm. The V1 `UnifiedMemoryAdapter` used it to fuse its 4 layers (`_RRF_K = 60`); that stack was removed in the V1→V2 cutover. V2 memory recall does not rank by position since 2026-09-26: every candidate is scored on its evidence (`recall._rank_by_evidence`), and a test fails if rank fusion comes back. The Knowledge Library's hybrid search still fuses its keyword and meaning results with RRF.

**ReliabilityRegistry**
`swarm/reliability_registry.py` — a config holder for per-worker breakers, retries, timeouts, validators, concurrency. The state machines live in `reliability.py`.

**RetryPolicy**
`reliability.py` — exponential backoff (no retries by default, waits of 1–60 s when they are set). Refused keys, missing resources and spent quotas are not tried again; a rate limit (429) is.

---

## S

**SafetyMiddleware**
`SafetyMiddleware` (`swarm/safety.py`) handles swarm tool approvals. Its synchronous `check_sync()` path declines danger tools by default because it cannot wait for an interactive decision.

**SessionStore**
The platform ID ↔ thread_id mapping (`gateway.py`). SQLite or in-memory. Never holds graph state.

**Skill**
A manifest + Python module registering one or more tools. Kazma's own are loaded at start from `kazma-skills/kazma_skills/native/` by `NativeSkillLoader`; the Hub lists skills but cannot install them. Not to be confused with an Agent Skill (a `SKILL.md` of instructions).

**Strict tools**
OpenAI Structured Outputs for function calling (`function.strict: true`, every property required, optionals as `T | null`). Kazma generates closed schemas (`additionalProperties: false`) always; the `strict` flag is opt-in via `KAZMA_STRICT_TOOLS=1`.

**Structured outputs**
Provider-enforced JSON for a **non-tool** reply (`response_format` `json_schema` / `json_object` on `LLMProvider.chat`). Callers opt in; the supervisor ReAct loop does not attach it on every turn.

**Plan mode**
Per-thread inspect-then-propose (`/plan on`). Write/exec tools are stripped via `read_only` hard_constraints. `/plan go` or **Proceed** executes the plan; HITL still applies. Kill-switch: `KAZMA_PLAN_MODE=0`.

**pgvector**
Postgres extension for vector search. When Kazma already has a Postgres DSN, V2 dense recall auto-selects pgvector (table `kazma_memory`, cosine / HNSW) — if that server ships the extension; otherwise it stays on sqlite-vec and says why in Settings → Memory. sqlite-vec remains the one-node default. Kill-switch: `KAZMA_PGVECTOR=0`.

**sqlite-vec**
A SQLite extension for vector search. In V2 it backs `memory/vector_engine.py` (native sqlite-vec with a guarded NumPy fallback) for episode dense-vector recall on a single node. Declared in the `[rag]` optional extra (`sqlite-vec>=0.1.6`).

**SwarmEngine**
`swarm/engine.py` — the central async orchestrator for swarm workers.

---

## T

**TaskType**
The enum of swarm patterns: `DISPATCH`, `BROADCAST`, `PIPELINE`, `FAN_OUT`, `CONSULT`, `CONDITIONAL`.

**TimeoutGuard**
`reliability.py` — per-task timeout (default 300 s) with `fail`/`retry`/`skip` behavior.

**Tool hooks**
PreToolUse / PostToolUse callbacks (`agent/tool_hooks.py`). Deny or rewrite before a tool runs, or append a note after. Not a HITL substitute — they cannot auto-approve danger tools. Kill-switch: `KAZMA_TOOL_HOOKS=0`.

**ToolRegistry**
`agent/tool_registry.py` — the registry the supervisor consults each turn. `execute()` is the single execution path and the swarm bus HITL gate.

**TUI**
The Textual terminal dashboard (`kazma-tui`), a client of the running Kazma server.

---

## U

**UnifiedMemoryAdapter**
*Removed in the V1→V2 cutover.* The former 4-layer memory blender (`swarm/memory/adapter.py`): ChromaDB + SQLite property graph + FTS5 + sqlite-vec, RRF-fused. Superseded by the **V2 Cognitive Engine** — see *V2 Cognitive Engine*.

**UnifiedRouter**
The auto-routing engine for `workers=["auto"]` swarm dispatch.

---

## V

**V2 Cognitive Engine**
Kazma's single memory stack (`kazma-core/kazma_core/memory/`). Bi-temporal belief graph (functional/set/state predicates with `valid_from`/`valid_until` + `ingested_at`/`invalidated_at` axes), 4-tier episodes, Local Ego-Graph Personalized PageRank recall, procedural skill DAGs, and a durable SQLite-backed consolidation queue. Unified read path: `recall()` in `memory/recall.py`; write path: `mutate_belief()` in `memory/belief_mutation.py`. Active by default (`memory.v2.use_new_stack: true`). Replaced the V1 4-layer RRF stack.

**VectorMemory**
*Removed in the V1→V2 cutover.* The former ChromaDB-backed memory singleton (`memory/vector_store.py`) used for boot / health / tool fallback. V2 uses `memory/vector_engine.py` (sqlite-vec native + guarded NumPy fallback) instead.

**Consolidator**
Post-turn librarian (`memory/consolidator.py`). After each turn it keeps the exchange as a memory and picks out lasting facts as subject–predicate–object triples: at once with fixed rules, then in the background with the LLM (prompt-fenced; small talk skips this second step).

---

## K

**Kazma (كاظمه)**
The product name in Latin script is **Kazma**. The Arabic product name is **كاظمه**, grammatically feminine (كاظمه تقترح، أنا جاهزة). The word for agent stays masculine: كاظمه، وكيل ذكاء اصطناعي. Product self-knowledge is injected via `kazma_core.product_knowledge` into the supervisor system prompt.

**Web research tools**
Built-in search/scrape/research stack: `web_search`, `read_url` (paging), `read_url_to_file`, `crawl_site` (bounded multi-page), chunk/digest helpers. Used from chat, `/research deep <topic>` (a chat turn to the same agent) and the Research page. Guide: [Web research](web-research).

---

## W

**Worker**
A swarm execution unit (`SwarmWorker`), registered in `_workers`. A task finds it there by its name; for an unknown name Kazma makes a worker from the template of that name, if there is one (see **AutoScaler**).

**WorkerCapabilities**
A `\{role, expertise, tools, model_specialty\}` object describing what a worker can do; used by `UnifiedRouter` and the AutoScaler to match tasks to workers.

**WorkerRegistry**
JSON-backed worker registry (`swarm/registry.py`), kept at `<data dir>/swarm_registry.json`.
