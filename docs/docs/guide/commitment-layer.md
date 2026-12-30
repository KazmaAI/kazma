---
id: commitment-layer
title: Commitment Layer (resolve-before-act)
sidebar_label: Commitment Layer
description: The policy gate between the LLM and durable mutations — Kazma resolves intent against memory before acting, and disambiguates ambiguous acts with semantic clarify/confirm cards.
---

# Commitment Layer — resolve-before-act

> This page is published at [kazma.ai/docs/commitment-layer/](https://kazma.ai/docs/commitment-layer/) ([Arabic](https://kazma.ai/ar/docs/commitment-layer/)).

> A **policy gate between the LLM and durable mutations.** Before the agent is
> allowed to schedule, send, execute, or change config, Kazma resolves its
> intent against memory and policy. Ambiguous acts are disambiguated with an
> interactive **semantic clarify/confirm card** on every platform; a graph that cannot
> pause (a sub-agent, a scheduled task) denies the action instead. All phases
> (0–8) are shipped. The **layer kill-switch and import-unavailable
> degradation are fail-open** (treated as layer-off). Authorization-engine
> **exceptions on semantic tools fail CLOSED** at both chokes — a broken
> policy engine must not free-fire remind/exec. Invariants: [`AGENTS.md`](https://github.com/KazmaAI/kazma/blob/main/AGENTS.md) §20.

**Related:** [Security & Safety](./security-and-safety) (three HITL execution paths + registry),
[Memory & RAG](./memory-and-rag) (the belief store the gate reads),
[Slash commands](../reference/slash-commands).

---

## 1. Why it exists — the incident class it blocks

Consider a scheduling agent. The user says *"remind me about the meeting."*
Without a commitment layer, an LLM can **invent a plausible date**, schedule it,
and — worse — overwrite the user's real belief about when the meeting is. This
is a real class of failure (the "CoPilot incident"): the model acts confidently
on a hallucinated fact and the system lets it persist.

Kazma resolves intent against memory **before** acting, and blocks the bad path
at **two** layers:

1. **The schedule layer** — a time counted from an event ("2 days before the reset") is
   anchored to the event's date in memory; one without an event ("in 2 days") counts from
   now, and Kazma asks when a remembered event is near. A time it computes replaces the
   model's `timing` (the gate's value wins over the model's).
2. **The memory layer** — a `user_explicit` belief may not be superseded by a
   lower-trust (`llm_inferred` / `system_tool`) source (the source-trust gate).

Removing either invariant reintroduces the incident class.

---

## 2. The three choke points

The graph and local registry call `authorize_effect` in
`kazma_core/safety/commitment/authorize.py`. Memory writes have a separate source-trust check.

| Choke point | Path | Role |
|---|---|---|
| **`tool_worker_node`** (`agent/graph_tool_worker.py`, `_commitment_resolve_gate`) | Single-agent chat | Full decisions; runs **before** the security HITL split so it can rewrite args first |
| **`LocalToolRegistry.execute`** (`agent/tool_registry.py`) | IDE / swarm | Exec denylist / outbound allowlist / config protected keys **do** enforce here. Remind/cancel_job need graph context (audit-only on this path). **H-8:** apply `rewritten_args`; `clarify`/`confirm` fail closed (“run from chat”) — never mint a second HITL gate |
| **`_mutate_functional`** (`memory/belief_mutation.py`) | Memory writes | The corruption half — source-trust gate (independent of the policy gate) |

---

## 3. The decision mapping

`authorize_effect` returns an `EffectDecision` with one of four outcomes:

| Decision | Meaning | What happens |
|---|---|---|
| **`allow`** | Execute | Optionally with `rewritten_args` (e.g. the gate computed the correct `fire_at` for a remind) |
| **`clarify`** | Interrupt with a targeted question | A real interrupt card fires with discrete options (see §4) |
| **`confirm`** | Interrupt for explicit OK | Same card UX, used for critical acts |
| **`deny`** | Blocked | Clear error returned to the model; no card, no execution |

Plus an **audit-only** path for read tools, `mutate_fs` (containment is in
`IdeService.resolve`), and `delegate` (HMAC trust checked at skill-load time).

### Act-specific behavior

| Act | Resolver behavior |
|---|---|
| **remind** (schedule) | A time counted from a remembered event → **allow + rewrite** `timing`. A relative time that could mean a remembered event (the text names it, or its date is within 7 days, 30 in `strict`) → `clarify`, with both times as options. No usable time, or a date that contradicts memory → `deny` with the reason, so the model asks in the chat. |
| **cancel_job** | Resolves against pending cron jobs. |
| **exec** (shell) | A **denylist** blocks catastrophic commands (`rm -rf /`, fork bombs, `curl \| sh`, `dd of=/dev/`, `mkfs`, shutdown, `chmod 777 /`) **before** the HITL card. Safe commands pass through (HITL still applies). |
| **send_outbound** | When `agent.commitment.outbound_allowed_targets` is configured, unknown targets → `clarify`; the question names up to five allowed ones. The chat the message was asked in needs no entry. |
| **config_change** | **Protected keys** (`safety.*`, `agent.commitment.*`, `notifications.lifecycle.*`) cannot be mutated by the agent — self-protection. |
| **proposal-backed post** | `x_post` / `x_schedule_post` / `book_x_post` refuse without a resolvable `proposal_id` (the id of a single draft counts too). The gate **rewrites `text` to the stored artifact** (id wins over model context). Broken artifact store denies fail-closed. |

When memory holds dates and none of them is near the reminder, Kazma compares the time it is about to book with the time in your own words. The strict mode always compares them. If they differ by more than two minutes, the balanced and strict modes ask. The card shows both times, the earlier one first, and books the one you pick. “Don't schedule it” books nothing.

---

## 4. Semantic clarify / confirm cards

When a decision is `clarify` or `confirm`, a graph that can pause suspends via LangGraph
`interrupt()` with a payload that carries a **question** and a list of
**options** — each option but the cancel one bundles a `slots_patch` (a partial argument update).

```mermaid
flowchart LR
    U["User: #quot;remind me about the project meeting in 2 days#quot;"] --> M[Model calls schedule_task with an exact time]
    M --> G[Commitment gate: authorize_effect]
    G -->|ambiguous| C["Clarify card: #quot;When should the reminder go off?#quot;"]
    C --> O1["Remind me at … (from the date in memory)"]
    C --> O2["Remind me at … (counted from now)"]
    C --> OX["Don't schedule it"]
    O1 --> R[Resume: apply slots_patch → new timing]
    OX --> X[Aborted cleanly]
```

- **Renders everywhere** — Web (chat + sidebar), Telegram, Discord, Slack and WhatsApp.
  Each option has a button. WhatsApp uses a list for more than three options.
- **Resume** applies the chosen option's `slots_patch` to the tool arguments and
  continues, unless the question has expired (after 24 hours by default). The existing
  Approve/Deny buttons map to *best-option* (the first one that isn't cancel) / *cancel*.
- **Empty options list** → nothing to pick: Approve and Deny both end the attempt.
  Write the missing detail in the chat.
- **Cancel** is terminal — the model is told to stop the attempt and ask the
  user, never to silently retry.

This is the unified HITL bus (the same one that handles danger-tool approvals) —
there is no second interrupt channel.

---

## 5. Scope tokens (swarm)

Dispatched swarm workers can be capped to a privilege scope. When
`agent.commitment.swarm_scope_enforce` is on, workers default to
**semantic_tier HIGH** (exec/outbound/config/identity CRITICAL denied) and
`denied_acts = {soul_delta, identity, config_change}`. Default is **ON** since
2026-08-15 (intent-engine auto-dispatch) — opt **out** via env / ConfigStore.

See `kazma_core/safety/commitment/scope.py` (`ScopeToken`, `default_worker_scope`,
`is_act_within_scope`).

---

## 6. Soul-confirm gate

The self-improvement engine persists "Soul deltas" — LLM-generated system-prompt
refinements derived from untrusted conversation/tool output. When
`agent.commitment.soul_requires_confirm` is on, deltas are **held** until an
operator confirms them via the queue at **`GET /api/commitment/soul/pending`**
and **`POST /api/commitment/soul/{cid}/confirm`** (or `/reject`). Config default
is off; **auto-ON in production / multi-user** unless the operator set the key
explicitly (`get_commitment_config`).

**Storage honesty:** The owner's Soul deltas live in `get_config_store()` under key
`self_improvement.agent_evolution` (`{"agents": {<id>: {soul, history}}}`) —
**not** a markdown `SOUL.md` and **not** a live `agent_evolution.json`. With Spaces on, other spaces use `self_improvement.space_evolution`.
`_load_agent_evolution` / `_update_soul` go through ConfigStore — do
NOT reintroduce a direct `path.write_text` write. A compound
read-modify-write lock (`_agent_evo_lock`) serializes `apply_agent_mutation`
within a process; ConfigStore's `atomic_update` holds the key across the read and write. Both
are required.

A one-time migration (`_migrate_legacy_evolution_if_present`) moves any
pre-existing `agent_evolution.json` into ConfigStore and renames it
`agent_evolution.json.migrated`. Leave this in place.

Deltas are checked at creation time (`_analyze_success`/`_analyze_failure`)
AND at apply time (`_auto_apply`/`apply_agent_mutation`) — defense-in-depth.
Never inject a delta via the old `"Apply these refinements to your behaviour:"`
framing; always use `format_untrusted_block(evo, source="self_improvement")`.

Kill-switch `KAZMA_SELF_IMPROVEMENT=0` is checked live (not just at init) on
both the chat/supervisor path and the swarm worker path.

---

## 7. Modes & kill-switches

### Modes (`agent.commitment.mode` or `KAZMA_COMMITMENT_MODE`)

| Mode | Behavior |
|---|---|
| **`strict`** | Most conservative — broadest clarify/confirm surface |
| **`balanced`** *(default)* | Resolve clear intent, clarify only genuine ambiguity |
| **`autonomous`** | Minimal interruption |
| **`yolo`** | No questions about times, edits and cancellations. The command denylist, protected settings, a configured target list and the approval of danger tools stay in force |

### Kill-switches (all default OFF unless noted — `SWARM_SCOPE_ENFORCE` defaults ON since 2026-08-15)

| Env var | Layer | Default | Effect |
|---|---|---|---|
| `KAZMA_COMMITMENT_ENABLED` | Whole layer | **ON** | `0` disables the entire layer |
| `KAZMA_COMMITMENT_MODE` | Mode | `balanced` | Overrides the mode |
| `KAZMA_COMMITMENT_SWARM_SCOPE_ENFORCE` | Swarm scope | **on** | Caps dispatched-worker privileges (disable to opt out) |
| `KAZMA_COMMITMENT_SOUL_REQUIRES_CONFIRM` | Soul gate | off (auto-ON in production / multi-user unless set) | Holds Soul deltas for confirmation |
| `KAZMA_AUTO_STORE_BELIEFS` | Memory auto-store | conservative | How aggressively beliefs are stored |

The `agent.commitment.*` keys can also be saved in ConfigStore and are **re-read live**
(`get_commitment_config`) — no restart required. A variable above wins over the saved
value. Settings → Agent → **Safety (HITL)** shows two of them: the Soul confirmation
and the allowed outbound targets. Belief auto-store is saved as `memory.auto_store_beliefs` (`off`,
`conservative` or `aggressive`).

---

## 8. Metrics

Prometheus metrics exposed at `/metrics`:

- `kazma_commitment_decisions_total{decision="allow|clarify|confirm|deny"}` — since the process started; an `allow` counts only when the gate recorded a commitment for it
- `kazma_commitment_terminal_total{decision="clarify_unresolved|clarify_expired|cancelled|denied|auto_denied"}` — attempts that ended at the gate
- `kazma_commitment_pending` — currently-held commitments awaiting resolution

---

## 9. Components (`kazma_core/safety/commitment/`)

| Module | Responsibility |
|---|---|
| `kazma_core/safety/side_effects.py` | The single source-of-truth registry: tool → `ToolEffectProfile`. MCP tools (`mcp__*`) route through `classify_mcp_tool_effect`. Unregistered mutators fail-closed (tokenized) when `enforce_unknown_mutators` is on. |
| `authorize.py` | `authorize_effect` (the gate) + `EffectDecision` + act resolvers (remind, cancel_job, exec, send_outbound, config_change, proposal-backed post) |
| `relative_time.py` | `resolve_remind` — relative-time anchoring (EN + AR), G2-measured (0 false-allow) |
| `store.py` | `Commitment` rows + ops-SQLite tables + TTL/GC + tiered retention + `list_pending_soul()` |
| `constraints.py` | `is_commitment_enabled` + `load_constraint_beliefs` + `cron_pending_jobs` |
| `config.py` | `get_commitment_config` — the one live config reader |
| `scope.py` | `ScopeToken` + `swarm_scope` (ContextVar) + `default_worker_scope()` + `is_act_within_scope()` |
| `resume.py` | `build_resume_value()` + `is_semantic_kind()` — maps Approve/Deny → option/cancel on every platform |
| `_commitment_resolve_gate` | Extracted gate in `graph_tool_worker.py` (not `graph_builder.py`) |

---

## 10. Honesty & defaults

- **Kill-switch / import missing → fail-open** (layer treated as off).
  **Exceptions on semantic tools → fail-closed** at both chokes (do not
  free-fire remind/exec because the policy engine threw).
- **Conservative auto-store** — beliefs are not over-written aggressively.
  Source-trust: `user_explicit` functional beliefs cannot be superseded by
  `llm_inferred` / `system_tool`.
- **No late approve** — an in-turn tool decision cannot be retroactively approved after the
  fact; it must be resolved in-turn. Held Soul changes use the separate confirmation queue above.
- **GC cadence** — expired/held commitments are reaped on the 15-min
  `start_memory_worker` loop (same loop rides HITL-gate TTL).

The whole layer is **on by default** in `balanced` mode; turn it off with
`KAZMA_COMMITMENT_ENABLED=0` if you need raw passthrough behavior.
