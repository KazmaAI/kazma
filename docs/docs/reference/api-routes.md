---
id: api-routes
title: API & Route Matrix
sidebar_label: API Routes
description: Primary HTTP/SSE/WebSocket routes exposed by kazma-ui and gateway control
---

> This page is published at [kazma.ai/docs/api-routes/](https://kazma.ai/docs/api-routes/) ([Arabic](https://kazma.ai/ar/docs/api-routes/)).

> Primary surfaces of the FastAPI app (`kazma_ui`). Auth is **default-deny** for `/api/*` unless listed open. HITL danger applies to tool execution, not every HTTP route. In the tables, **Session** means any signed-in caller (a platform user with the viewer role can only read), and **Admin** means the owner or a user with the admin role.

## Always open (health)

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| GET | `/health` | Open | Liveness |
| GET | `/health/live` | Open | Process live |
| GET | `/health/ready` | Open | Readiness (DB ping when configured) |

## Auth & account

| Method | Path | Auth scope | Description |
|--------|------|------------|-------------|
| GET | `/login` | Public page | Multi-mode login (user / secret / OIDC) |
| GET | `/api/build` | Session | The build the server runs (`commit`, `started_at`): the page's "Kazma was updated" notice reads it. `/health/live` carries the same for local probes; an access gate in front of a public address may answer that one itself |
| GET/POST | `/api/auth/*` | Varies | POST `/api/auth/login` and `/api/auth/logout`. GET status, current user and OIDC routes (`routes_direct/auth.py`) |
| GET/POST/PATCH/DELETE | `/api/saas/*` | Admin | Tenants, platform users (RBAC). With Spaces on, changing users returns `409 use_people_page`: use Settings → People. |

## Chat & sessions

| Method | Path | Auth | HITL | Description |
|--------|------|------|------|-------------|
| POST | `/api/chat/stream` | Session/secret | Graph interrupt on danger tools | SSE chat stream |
| POST | `/api/approve/{thread_id}` | Session | Resumes graph HITL | Approve danger tool |
| * | Session CRUD under `/api/chat/sessions*` | Session | — | Thread list / history (`session_manager`) |
| * | `/api/sessions*` | Admin | — | List, delete or clear checkpointed threads |

## IDE

| Method | Path | Auth | HITL | Description |
|--------|------|------|------|-------------|
| * | `/api/ide/*` | Session | Via tool registry | Files, apply_patch, codebase search, LSP (`GET/POST /lsp`), run, git, swarm send (`ide_api.py`) |
| GET | `/ide` | Session | — | IDE page |

## Swarm / Command Center

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| * | `/api/swarm/*` | Session (GET) / Admin (everything else) | Workers, dispatch, tasks, metrics. One table, `kazma_ui/swarm_panel/route_roles.py`; refused with `409 swarm_single_operator` on an install with platform users, unless Spaces is on: each space then sees its own tasks, and only the admin reads the breakers, the worker metrics and the output target |
| POST | `/api/swarm/workers/{name}/circuit-breaker/reset` | Admin | Close a worker's breaker now (the worker card's **Reset**, shown while the breaker is open or half-open) |
| GET | `/api/swarm/approvals/{id}` | Session | One swarm-bus approval request, for the Swarm page's approval panel (the link on every chat approval card): the tool, its state, the whole call the gate record keeps, the hash the card shows, and who decided. A chat approval's gate is not found here |
| POST | `/api/swarm/approvals/{id}/decide` | Admin | `{"decision": "approve" \| "deny"}`: answers the request from the web, the same shared decision as the chat buttons (`platform: web`). `403 answer_in_chat_app` for a chat app's chat that is not the signed-in caller's to answer. `409 not_pending` once it was answered or ended |
| GET | `/api/swarm/tasks/export` | Session | Task history as JSON, or CSV with `?format=csv` (newest 1,000; filters `type`, `status`, `q` as the history list). Task History's **Export CSV** |
| GET | `/api/swarm/tasks/{id}/stream` | Session | Live task stream (`swarm_sse`): the task's events so far, then live ones until it ends. A finished task's stream always ends with `task_completed` and the task's result, rebuilt from the stored task when the server no longer holds its events (after a restart). |
| GET | `/swarm` | Session | Swarm panel page |
| * | `/api/replay/*` | Session | Time travel: threads, snapshots, restore, fork, compare, clear (`replay_routes.py`) |
| GET | `/replay` | Session | Time Travel panel page |
| * | `/api/research/*` | Session | Research: list, detail, compare, export, archive, unarchive (`research_panel/routes.py`). A report a request names is a path inside a `research/reports` folder; nothing else is read |
| POST | `/api/research/sessions` | Session | Start deep research session (background pipeline) |
| GET | `/api/research/sessions` | Session | List durable research sessions |
| GET | `/api/research/sessions/{id}` | Session | Session status / log / report path |
| GET | `/api/research/sessions/{id}/stream` | Session | SSE progress (`snapshot` / `progress` / `done`) |
| GET | `/api/research/eval` | Session | Structural rubric for `?path=research/reports/…` or `?session_id=` |
| POST | `/api/memory/v2/eval/golden` | Admin | Run the quick recall check's cases (pass rate) |
| GET | `/research` | Session | Research panel page (start form + live progress) |

## Memory / RAG

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| GET | `/api/system/status` | Admin | Memory health board + embedder/layer probes (`build_memory_health`) |
| GET | `/api/memory/graph` | Session | 410 Gone. Use `GET /api/memory/v2/graph` for the belief graph. |
| GET | `/api/memory/graph/stats` | Session | 410 Gone. Use `GET /api/memory/v2/health` for belief counts. |
| GET | `/api/memory/graph/search` | Session | Search of memory (`?q=&limit=`), backed by V2 recall; `degraded` names what kept it from being whole (null when it was) |
| POST | `/api/memory/graph/clear` | Admin; an operator only for the tenant their sign-in is bound to | Bi-temporal invalidate of **active V2 beliefs for one tenant**; needs `?confirm=true` (400 without it). It clears the tenant the request runs in; an admin can name another with `?tenant=` while Spaces is off. No all-tenants mode. In a shared space, one fact you may not change refuses the whole clear (403). Tombstones the PG mirror, deletes Neo4j edges, writes a `graph_clear` audit row. |
| * | `/api/system/memory/*` | Admin | Backup / restore / maintenance of memory stores |

### V2 cognitive engine (`/api/memory/v2/*`)

Active when `memory.enabled` and `memory.v2.use_new_stack` are both true, as they are by default; the routes answer either way. All routes return shaped JSON
on error (never a bare 500); non-numeric params yield a FastAPI 422.

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| GET | `/api/memory/v2/health` | Session | V2 health snapshot — active/superseded/archived belief counts, episode/entity/procedural stats, queue depth (left out for a caller who may not see the install's own state). Drives the Memory page's KPI grid (`pollV2Health`, every 5 s while the page is visible). |
| GET | `/api/memory/v2/beliefs` | Session | Active beliefs list. `?q=` FTS filter, `?limit=` (default 50, clamped 1–200). |
| GET | `/api/memory/v2/beliefs/{id}` | Session | Belief detail + supersede chain. |
| POST | `/api/memory/v2/beliefs/{id}/invalidate` | Session | Soft-invalidate one belief (+ best-effort Neo4j edge delete). Optionally pass the returned `version` as a query parameter to receive `fact_changed` and `current_id` on a change. |
| POST | `/api/memory/v2/beliefs/invalidate-batch` | Session | Soft-invalidate many (`{ "ids": [...] }`). Optional `versions` maps IDs to marks for per-fact checks. |
| PATCH | `/api/memory/v2/beliefs/{id}` | Session | Operator edit of active triple: optional `subject`, `predicate`, `object`, `predicate_type`. Sets `extraction_method=user_explicit` (`member_stated` for another member's entry in a shared space) and clears embedding if object changes. |
| GET | `/api/memory/v2/graph` | Session | Belief graph `{nodes, links, stats, groups}` for the canvas. Bi-temporal + filter params: `?at=<unix_ts>` (point-in-time scrub; superseded beliefs marked `superseded=true`), `?type=` (`functional`/`set`/`state` predicate_type), `?entity_type=` (person/tool/concept/…), `?limit=` (default 200), `?source=neo4j` (optional probe). `stats.total_links` vs `stats.links` is the slicing delta shown on the truncation banner. **Invariants:** unique node ids; no virtual fact node when object text equals an entity id; no dangling links; hub node `id=user` with display `name` from `entities.user` (self person shells collapsed onto hub); payload-object subjects carry a hub `related_to` anchor. |
| GET | `/api/memory/v2/entities` | Session | Entity list for `/memory` ops. Flags: `empty`, `isolated`, `protected`, **`core`** (always protected, never unprotectable), **`is_self`**, **`graph_id`** (self shells → `"user"`). Query: `?q=`, `?empty_only=`, `?isolated_only=`, `?limit=`. |
| POST | `/api/memory/v2/entities/{id}/protect` | Session | `{ "protected": true\|false }`: a protected entity cannot be deleted or merged away (the Memory page's **Protect** / **Unprotect**). Core entities refuse `false`. |
| POST | `/api/memory/v2/entities/{id}/rename` | Session | Display rename only (`{ "name": "…" }`). Id stable; aliases preserved. Self/person User shells also upsert hub `entities.user`. Returns `hub_synced`, `graph_id`. |
| POST | `/api/memory/v2/entities/merge` | Session | Merge source into target (beliefs rewired, aliases union). |
| POST | `/api/memory/v2/entities/link` | Session | Create belief edge (`subject`, `predicate`, `object`). |
| DELETE | `/api/memory/v2/entities/{id}` | Session | Delete entity shell (blocked for protected ids: `user`, `assistant`, …). Copies matching `entity_merges` rows to `entity_merges_archive` before dropping live ledger rows (FK). |
| GET | `/api/memory/v2/admin/summary` | Session | Counts for ops chips (live/invalidated beliefs, empty/isolated entities). |
| GET/POST | `/api/memory/v2/hygiene/*` | Session | Preview + run empty purge / near-dup invalidate / archive. |
| GET/POST | `/api/memory/v2/tidy*` | Session | The tidy-up review: `GET /tidy` (the run, proposals by kind, numbers now and after), `POST /tidy/runs` (start; `max_cost_usd`), `POST /tidy/runs/{id}/cancel`, `POST /tidy/decide` (`ids`, `accept`), `POST /tidy/apply` (`ids`, `irreversible_ok` for joins and forgets). The bound space only; a shared space's owner only. |
| GET/POST | `/api/memory/v2/entity-merges*` | Session | Quarantine merge list + approve/reject. |
| GET/POST/DELETE | `/api/memory/v2/graph/groups*` | Session | View-only groupings (list/create/delete/move/tier). Never mutates beliefs. Create refuses a node that already has a parent (the answer names the move route); **Place under…** on a grouped node moves it, and **Level…** sets a grouped node's tier. Canvas poll uses `groups` on `GET /graph`; **Unplace** is `DELETE …/groups/{id}`. |
| GET | `/api/memory/v2/graph/export` | Session | On-demand JSON or GraphML (`?format=json\|graphml`). |
| POST | `/api/memory/v2/probe` | Session | Recall dry-run (explain chips). |
| POST | `/api/memory/v2/federated-search` | Session | Memory + KB labeled search. |
| POST | `/api/memory/v2/eval/golden` | Admin | The quick recall check. |

HTML page: `GET /memory` (session). Guide: [Memory & RAG](../guide/memory-and-rag) · [Memory best path](../guide/memory-best-path).

## Settings & config

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| * | `/api/settings*`, config export | Admin | ConfigStore-backed settings UI. With Spaces on, every member can also change their own password and see their own sessions. |
| PUT | `/api/settings/single`, `/api/settings` | Admin | Save one setting, or several in one transaction. Both apply the same value checks (`settings_validation`): a time zone the scheduler cannot resolve, a retention the sweep cannot read, a server-status event Kazma does not send answer 400 and nothing is written. |
| GET | `/api/settings/system/backup` | Admin | The settings backup (YAML): every stored setting, keys as vault references, no credential and none of Kazma's own state. With Spaces on, the settings of other people's spaces are left out. [Configuration](../guide/configuration#settings-backup). |
| GET | `/api/settings/export?format=yaml\|json` | Admin | The same backup as YAML or JSON. |
| POST | `/api/settings/system/restore?dry_run=&sections=&expect=&yes=` | Admin | Body: a backup (YAML or JSON, at most 10 MB). `dry_run=true` returns the plan (`changed`, `keys_restored`, `keys_to_reenter`, `refused`, `left_out`, `kept`, `digest`) and writes nothing. Send the same file with `expect=digest` to write preferences. To confirm settings in `waiting`, send the file with `expect=waiting_digest` and repeat `yes` for each selected key. Select the keys named in a setting's `with` together with it. A stale confirmation, an unknown selection or one without its `with` returns 409 with the current plan and writes nothing. 400 for a file that is not a backup, 413 over 10 MB, 503 while settings are held in memory (database away). `sections=agent,providers` restores only those. |
| GET / POST | `/api/settings/system/restore/undo` | Admin | GET: what undoing the last restore would put back (`available`). POST (`expect=` the GET's `digest`): put it back; a setting changed again since and a key the restore brought back stay. 409 when there is nothing to undo. |
| GET/PUT | `/api/settings/agent/nonstop` | Admin | Non-Stop & Self-Healing watchdog/failover/ledger settings |
| * | Workspace routes `/api/workspaces*` | Session | WorkspaceStore CRUD. Creating, switching or deleting a workspace requires admin. |
| GET/PUT | `/api/workspace/extra-roots` | Session for GET, admin for PUT | Folders outside the workspace the agent may use without asking (Workspace page). PUT replaces the list; a new root must be a full path to an existing folder, not a whole drive and not one holding Kazma's own files (400 says why). A failed read is a 500, never an empty list. |
| GET | `/api/notifications/turn-complete` | Session | The "notify when a task finishes" switch, the one reader the Web Push sender uses too |

## Documents / Document Intelligence

Mounted from `documents_api.py` at `/api/documents/*`. Thin transport over the
shared `DocumentIngestionService` (no parallel parser path). Tenant, actor and
workspace come from the request, never from the body: the tenant from the
tenant middleware, the actor from who is signed in (below), the workspace from
the active workspace row. Clients never supply trusted server paths.

A document belongs to the actor that ingested it; every read, job read and
action checks the document's ACL. A document or job the caller cannot read
answers exactly like one that does not exist (404). On a single-operator
install these routes, the chat commands and the agent's tools all act as the
install's operator (`documents.principal`, since 2026-10-13), so each sees the
documents the others ingested. With platform users (multi-user mode) these
routes act as each user by name (`operator` for the shared secret sent as a
header, `local` without a name), and chat and the agent refuse. With
[Spaces](../guide/spaces) on, all three act as the person who asks, in the
space they are in, and the members of a space share its documents.

Guide: [Document Intelligence](../guide/document-intelligence) ·
Ops: [Document processing](../ops/document-processing) ·
Security: [Document security](../security/document-security).

### Intake, library, jobs

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| POST | `/api/documents` | Session | Streamed upload. Body: the file's bytes; filename in `X-Document-Filename` (URL-encoded) or `?filename=`; optional `X-Idempotency-Key` and `?force_ocr=1`. The declared size, writes switched on, the storage floor, the queue, the tenant's caps and its rate window are answered **before the body is read** (see the answers below; the tenant byte quota is checked while the file is stored); at most `documents.capacity.max_concurrent_uploads` (default 4) uploads are received at once per process (503 `uploads_busy`). The body is spooled under the storage root and cut off at `documents.intake.max_bytes` or at its declared length (413). |
| POST | `/api/documents/import` | Session | Ingest a file of the active workspace: `{"path": …}` (relative to the workspace, or absolute inside it); 400 `path_outside_workspace` otherwise |
| POST | `/api/documents/generate` | Session | Generate + durably ingest: `target_format`, `payload` (an object of at most 1 MiB serialized, 413 above; nesting deeper than 32 is a 400), optional `output_name`, `title` |
| GET | `/api/documents` | Session | The documents the caller can read, each with its newest job's state |
| GET | `/api/documents/health` | Session | Parser/OCR/renderer/PDF-mutator readiness + worker status (read-only diagnostic). With `KAZMA_DOCUMENT_WORKER_ISOLATION=container` the engines are those the worker image reports |
| POST | `/api/documents/merge` | Session | Merge the PDFs of `document_ids` (at least two) into a new artifact |
| GET | `/api/documents/{document_id}` | Session | Detail (versions + jobs + artifacts) |
| GET | `/api/documents/{document_id}/versions` | Session | Version list |
| GET | `/api/documents/{document_id}/content` | Session | Normalized content as the document says it (no data fence; `?fence=1` fences it as untrusted data, for text handed to a model): `?page=` or `?page_start=&page_end=`, `offset`, `max_chars` (default 20,000, at most 200,000), with a continuation. 409 `not_ready` before processing finishes |
| GET | `/api/documents/{document_id}/artifacts` | Session | Derived artifacts for a document |
| GET | `/api/documents/artifacts/{artifact_id}/download` | Session | Download an artifact by opaque ID (404 when the caller cannot read it) |
| POST | `/api/documents/{document_id}/convert` | Session | Convert the current version: `target_format`, optional `output_name` → a new artifact |
| GET | `/api/documents/{document_id}/pdf-info` | Session | Structural PDF report |
| POST | `/api/documents/{document_id}/split` | Session | Split a page range: `start_page`, `end_page`, optional `output_name` |
| POST | `/api/documents/{document_id}/fill-form` | Session | Fill AcroForm fields: `fields` (object), optional `output_name` |
| POST | `/api/documents/{document_id}/redact` | Session | Physically redact `terms` (list) → a new artifact; the original is unchanged. No confirmation dialog on the API (the page asks first) |
| POST | `/api/documents/{document_id}/index` | Session | Publish the current version to the Knowledge library `library_id` |
| POST | `/api/documents/{document_id}/unindex` | Session | Remove it from the library `library_id` |
| POST | `/api/documents/search` | Session | Search a library: `library_id`, `query`, `top_k` (default 5, 1–50); hits come back inside an untrusted-data fence |
| GET | `/api/documents/jobs/{job_id}` | Session | Job status. 404 `Job not found` for an unknown job and for one whose document the caller cannot read, identically |
| GET | `/api/documents/jobs/{job_id}/events` | Session | Append-only job event history (the same 404 rule) |
| POST | `/api/documents/jobs/{job_id}/cancel` | Session | Cooperative cancel (the same 404 rule; 409 for a job that can no longer be cancelled) |
| POST | `/api/documents/jobs/{job_id}/retry` | Session | Re-run a `dead_letter` or `rejected` job as a fresh job (409 for any other state). Needs write permission on the document and passes the same admission as an upload (429/503/507) |
| POST | `/api/documents/{document_id}/delete` | Session | Tombstone: the document leaves every Knowledge library first (a library it cannot leave stops the delete, 500 `document_unindex_failed`, so a retry can finish it), then its metadata is archived; garbage collection reclaims the bytes later. Optional body `{"reason": …}` |
| DELETE | `/api/documents/{document_id}` | Session | The same tombstone as `POST …/delete` (one implementation); the reason goes in `?reason=` |

**Answers shared by these routes.** The routes with a JSON body (import,
generate, merge, convert, move, split, fill-form, redact, index, unindex, search, and
the optional body of `POST /{id}/delete`) read at most 2 MiB: a declared length
past it is refused before a byte is read and an undeclared one is cut off (413
`request_too_large`); malformed JSON, a body that is not an object or nesting
too deep is a 422 `invalid_json`. A live document policy that cannot be read or
holds an invalid saved value refuses the call with 503 and `Retry-After: 30`
(`document_policy_unavailable`). **One status per error code on every route**
(`documents_api._STATUS_BY_CODE`, since 2026-10-13; the route helpers kept
three tables that disagreed): a refusal the server's state causes is a 503 with
`Retry-After: 30` wherever it happens -- durable writes switched off
(`document_platform_disabled`: reads, PDF info and cancel keep working), a
required malware scanner that cannot run (`malware_scanner_unavailable`,
answered by the upload before its body is read), no permitted worker profile
(`worker_isolation_*`). A code the table does not name keeps its route's
default: 400 for intake and lifecycle, 422 for the action routes. Refusals of
upload, import and retry carry a `code`; the 429, 503 and 507 ones also a
`reason` and a `Retry-After` header:

| Status | Code | When |
|--------|------|------|
| 413 | `intake_too_large`, `quota_exceeded` | Past `documents.intake.max_bytes` (declared or received), or past the tenant byte quota |
| 507 | `storage_full` | Free space minus the incoming file would fall below `documents.capacity.storage_free_floor_bytes` |
| 503 | `queue_full`, `capacity_unavailable`, `uploads_busy` | The durable queue is at `documents.capacity.max_queued_jobs`; a capacity measurement (storage, queue, tenant load, admission store) could not be made; too many uploads being received |
| 429 | `tenant_queue_full`, `tenant_active_full`, `rate_limited` | The tenant's queued/active caps or its files/bytes-per-minute window |
| 409 | `idempotency_conflict`, `intake_in_progress`, `intake_taken_over` | The key was used for another request or by another actor; the same key is still being received; the upload took so long its lease lapsed and another process rolled it back (nothing was saved: send it again) |

When a secret is configured, upload, import, generate, merge, convert, move,
split, fill-form, redact, index and search also count against the per-principal
HTTP rate limit bucket `documents` (429 with `Retry-After`): 10 requests a
minute, search allowed up to 30 in the same window; a saved
`api.rate_limit.documents_per_minute` replaces both. With Spaces on, the limit
is per person, and the people of one space together get twice as much.

### Operations (`/api/documents/ops/*`)

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| GET | `/api/documents/ops/metrics` | Session | Content-free metrics snapshot |
| GET | `/api/documents/ops/capacity` | Session | Backpressure snapshot + `degraded_reasons` |
| GET | `/api/documents/ops/readiness` | Session | Read-only: storage backends and multi-replica honesty (`jobs_multi_replica`, `metadata_multi_replica`; a SQLite backend chosen on purpose is not degraded), `policy` (configured vs effective, `restart_required`), `malware`, `worker_isolation` (`hostile_document_profile`, `image_code_matches`), `stranded_intake_reservations`, `rollout`, `accepting_durable_writes`. `status` is `degraded` when a configured backend fell back or `degraded_reasons` names a problem (worker isolation unavailable, stranded intake reservations, an outdated worker image, malware scanning blocking intake), `disabled` while durable writes are off |
| GET | `/api/documents/ops/retention` | Session | Live retention/GC policy view |
| GET | `/api/documents/ops/audit` | Admin | Keyset-paged operational audit of the tenant (`?document_id=&event_type=&limit=&before_id=`). Admin-only: the trail names documents and actors the caller may not be able to read |
| POST | `/api/documents/ops/maintenance/dry-run` | Admin | GC dry-run report |
| POST | `/api/documents/ops/maintenance/run` | Admin | GC run (the page always dry-runs and confirms first; the route does not require it) |

HTML page: `GET /documents` (session). The TUI Documents tab reads
`GET /api/documents` and `GET /api/documents/{document_id}/content` from the
running server.

## Email (`email_api.py`)

In this table **Session** means an admin's sign-in. With [Spaces](../guide/spaces) on, every member manages the mail and calendar accounts of their own space; the presets and the two OAuth client rows stay the admin's.

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| GET | `/api/email/status` | Session | Active provider, auth modes, presets summary |
| GET | `/api/email/accounts` | Session | Every mail account: `source` `main` / `settings` / `env`, name, type, address, `auth` (`oauth` / `password` / `incomplete`), `calendar`, `removable` |
| POST | `/api/email/accounts` | Session | Add another account that signs in with a password (`alias`, `type`, `address`, `password`, hosts); the login is tried first and a failing one is refused (400) |
| POST | `/api/email/accounts/{alias}/remove` | Session | Forget an account added in Settings (its tokens and password) |
| GET | `/api/email/presets` | Session | Gmail/Microsoft IMAP/POP host presets |
| POST | `/api/email/protocol/connect` | Session | Save IMAP/POP for gmail\|microsoft\|generic |
| POST | `/api/email/protocol/disconnect` | Session | Clear protocol + OAuth tokens for provider |
| POST | `/api/email/gmail/connect` | Session | Gmail app-password → IMAP |
| POST | `/api/email/gmail/disconnect` | Session | Clear Gmail creds |
| POST | `/api/email/oauth/gmail/client` | Session | Save Google OAuth client id/secret |
| POST | `/api/email/oauth/gmail/start` | Session (same origin) | Start a Google sign-in: answers `{ok, authorize_url}` for the page to open in the same tab, and sets the cookie that binds the sign-in to this browser (one attempt, ten minutes, taken once at the callback). Body `{"account": "<name>"}` signs in another account under that name. 409 `sign_in_from_callback_origin` (with `origin`) when the page is on another origin than the callback |
| GET | `/api/email/oauth/gmail/callback` | Open (OAuth) | Takes the attempt with the browser's binding cookie (another browser, a used, expired or other provider's state: `reason=` on the redirect), exchanges the code; redirects to Settings |
| POST | `/api/email/oauth/microsoft/client` | Session | Save Azure app id/secret |
| POST | `/api/email/oauth/microsoft/start` | Session (same origin) | Start a Microsoft sign-in for mail, as the Google one; body `{"account": "<name>"}` for another account |
| GET | `/api/email/oauth/microsoft/callback` | Open (OAuth) | Takes the attempt with the browser's binding cookie, then the token exchange |
| POST | `/api/email/oauth/microsoft/device/start` · `…/poll` | Session | Device-code fallback; body `{"account": "<name>"}` for another account |
| POST | `/api/email/oauth/microsoft/disconnect` | Session | Clear Microsoft mail: tokens, the sign-in's address and scopes (Outlook Calendar keeps its own switch) |
| GET | `/api/calendar/status` | Session | Each calendar's state and address, and the active provider |
| POST | `/api/calendar/oauth/google/start` | Session (same origin) | Start a Google Calendar sign-in, as the Gmail one (callback: the Gmail one) |
| POST | `/api/calendar/oauth/microsoft/start` | Session (same origin) | Start an Outlook Calendar sign-in for the calendar only (callback: the Microsoft one, `purpose=calendar`); mail is left as it is |
| POST | `/api/calendar/oauth/microsoft/device/start` | Session | The same by device code (poll with `/api/email/oauth/microsoft/device/poll`) |
| POST | `/api/calendar/oauth/google/disconnect` · `…/microsoft/disconnect` | Session | Turn that calendar off until it is connected from the card again; mail stays connected |

Agent mail ops use tools (`email_list`, …), not these HTTP routes. Guide: [Email integration](../guide/email-integration).

Every browser sign-in above (not the device code), and GitHub's below, is one attempt: it lives ten minutes, belongs to the browser that started it (a cookie only that browser holds), and is used once. A callback that cannot finish one sends the browser back with `reason=` `other_browser`, `unknown` (used before, or never started), `expired` or `other_provider`, which the page says in its language.

## GitHub sign-in

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| GET | `/api/github/oauth/status` | Session | Whether the OAuth app is configured and connected, whether any token is usable, and `source` (`oauth`, `pat`, `app`, `environment`, or empty). The token itself is not in the answer |
| POST | `/api/github/oauth/start` | Admin, or any member with Spaces on (same origin) | Start a GitHub sign-in: answers `{ok, authorize_url}` for the page to open in the same tab and sets the binding cookie. Body `{"return_to": "/workspace"}`: the page to come back to (a path on this server). 503 `not_configured` (with `setup_url`) without an OAuth app; 409 `sign_in_from_callback_origin` when the page is on another origin than the callback |
| GET | `/api/github/oauth/callback` | Open (OAuth) | Takes the attempt, exchanges the code and sends the browser back to `return_to` with `github_oauth=ok`, or `github_oauth=error&github_oauth_reason=<code>` (the refusals above, `denied`, `no_code`, `exchange_failed`) |
| GET | `/api/github/oauth/setup` | Session | How to create the GitHub OAuth app, for an install that has none |
| POST | `/api/github/oauth/revoke` | Admin, or any member with Spaces on | Disconnect: clears the OAuth token, the saved token and the GitHub App's saved credentials. Answers `remaining_source` (`environment`, `app`, or empty) and `has_token` true when one of those is still used |

## X publisher

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| GET | `/x` | Session | **X Studio** page (composer + X-only planner). |
| GET | `/api/x/status` | Session | Configured?, handle, caps. Never returns secrets. |
| POST | `/api/x/preview` | Session | Dry-run ToU policy (`evaluate_post`). No network, no ledger. |
| GET | `/api/x/drafts` | Session | Flattened `save_proposal` items for the Studio inbox. |
| GET | `/api/x/audit` | Session | Recent `x_audit.db` rows (`?action=&limit=`). |
| POST | `/api/x/post` | Session + CSRF | Immediate post (`publish_x_post`). Operator click is the approval. Optional `reply_to_id`, `proposal_id` (stored text wins). |
| POST | `/api/x/delete` | Session + CSRF | Delete a live tweet (`delete_x_post`). Operator click is the approval. |
| POST | `/api/x/credentials` | Admin, or any member with Spaces on, + CSRF | Save four OAuth 1.0a keys (vaulted) + handle + caps. |
| POST | `/api/x/test` | Session + CSRF | `GET /2/users/me` with stored keys. |
| POST | `/api/x/disconnect` | Admin, or any member with Spaces on, + CSRF | Delete keys, disable posting. |
| GET | `/api/x/reply` | Session | Auto-reply config + live poller status. |
| PUT | `/api/x/reply` | Admin + CSRF | Save auto-reply settings; starts/stops the mentions poller. |
| POST | `/api/x/reply/preview` | Session + CSRF | Dry-run a draft. Nothing published or recorded. |
| GET | `/api/x/reply/conversations` | Session | Summon log (parent + mention + draft/reason). |
| POST | `/api/x/reply/poll` | Session + CSRF | Fetch mentions from X now (ignores stuck cursor). |
| POST | `/api/x/reply/approve` | Session + CSRF | Publish a held (or wire-failed) draft. |
| POST | `/api/x/reply/deny` | Session + CSRF | Park a held draft. |
| POST | `/api/x/reply/retry` | Session + CSRF | Re-run a skipped/failed/drafting summon. |
| POST | `/api/x/reply/delete` | Session + CSRF | Delete the posted reply on X (if any) and drop the log row. |

Chat tweets still go through `x_post` (always HITL + `proposal_id`). Guide: [X publisher](../guide/x-publisher). Mentions: [X auto-reply](../guide/x-auto-reply).

## Scheduled (cron + X)

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| GET | `/scheduled` | Session | Mixed clock page (cron jobs **and** X posts). |
| GET | `/api/scheduled/tasks` | Session | Every cron job (with Spaces on, those of the space you are in), upcoming and finished, each with its status class and the `actions` the server allows, and the X publication store's operations. `unavailable` names a source that could not be read. Prompts are display summaries; the address is a `destination` label. |
| GET | `/api/scheduled/cron/{job_id}` | Session | One job with its full prompt and `version`, for the edit dialog. |
| POST | `/api/scheduled/cron` | Session + CSRF | Book a job: `timing`, `prompt`, optional `kind` (`reminder`/`task`) and `capabilities` (`read`/`read_write`). Caps, length limits and the `scheduled` rate bucket apply. |
| PUT | `/api/scheduled/cron/{job_id}` | Session + CSRF | Edit `timing` and/or `prompt` with the `expected_version` the form read: 200 `rescheduled`, 202 `edit_pending` (during a fire), 409 `conflict` / `not_editable`. |
| DELETE | `/api/scheduled/cron/{job_id}` | Session + CSRF | Cancel: 200 `cancelled`, 202 `cancel_pending` (during a fire), 409 for a finished job. |
| POST | `/api/scheduled/cron/{job_id}/restore` | Session + CSRF | **Run again**: book a finished job anew at `timing`. |
| POST | `/api/scheduled/x` | Session + CSRF | Book an X post (`book_x_post`). Optional `reply_to_id`, `proposal_id`. Answers the stored time and state. |

X posts on this page are rescheduled and cancelled through `POST /api/x/queue/{operation_id}/reschedule` and `.../cancel` (with the revision the page read), the routes X Studio uses. Every mutating route checks the same origin (`kazma_ui/same_origin.py`). On an install with platform users every route answers **409** `scheduled_single_operator`, unless Spaces is on: each person then works with the jobs of the space they are in, once the admin has switched **Scheduled** on for them (Settings → People). Behaviour: [Scheduled reminders and tasks](../guide/native-skills#scheduled-reminders-and-tasks).

X Studio's **All clocks** link is this page. The Studio planner itself is X-only.

## Gateways & platforms

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| Webhooks | Telegram and WhatsApp callbacks | Adapter secrets | Inbound messages + HITL buttons. Telegram can be polled instead; Discord and Slack keep a connection open from Kazma and need no webhook. |
| * | `/api/gateway/*` | Session for status, admin for changes | Gateway status/control from CLI |

## Other

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| WS | Voice routes | Session | `routes_voice_ws.py` |
| * | Chaos routes | `KAZMA_CHAOS_ENABLED` | **Dev only** |
| Static | `/`, `/chat`, `/settings`, `/x`, `/scheduled`, … | Cookie/session | HTML pages |

Exact route lists evolve with routers mounted in `app.py`. For extension points see [API & Extension Points](../guide/api-and-extension-points).

## Auth model summary

| Mode | When |
|------|------|
| Shared secret header (`X-Kazma-Secret`) | Your own programs |
| Opaque web session | The browser, after signing in |
| Platform RBAC (viewer/operator/admin) | SaaS APIs |
| OIDC PKCE | SSO login |
| API token | Programs; make one in **Settings → Account**. A JWT only names the tenant, it signs nobody in |

See [Multi-user SaaS](../products/multi-user-saas) and [Environment variables](environment-variables).
