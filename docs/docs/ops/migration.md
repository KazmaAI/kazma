---
id: migration
title: Migration (cross-machine)
sidebar_label: Migration
description: Move a full Kazma installation across machines/OSes with kazma migrate — vault pairing, path translation, Postgres dump/restore
---

# Cross-machine migration (`kazma migrate`)

> This page is published at [kazma.ai/docs/migration/](https://kazma.ai/docs/migration/) ([Arabic](https://kazma.ai/ar/docs/migration/)).

> Move a full Kazma installation — config, secrets, memory, chat history, checkpoints, scheduled jobs, assets — from one machine to another (WSL→Windows, Linux→Mac, server→laptop) **without the silent breakage of a naive copy-paste.**

A naive file copy breaks in three specific ways: the encrypted vault becomes undecryptable (wrong key), embedded file paths point at a dead `/home/user/...`, and Postgres-backed data (chat history, settings, checkpoints) is missed entirely. `kazma migrate` takes care of all three: the vault travels with its key, the paths are rewritten and a Postgres source is dumped into the bundle. The dump can fail without stopping the export, so look for `_postgres_dump` with a size in what `kazma migrate verify` prints before you retire the source.

---

## Quick start

On the **source** machine:

```bash
kazma migrate export --out my-kazma.zip
```

On the **target** machine (after copying `my-kazma.zip` over), run these in the target install's folder: the import goes into its `kazma-data`, or into the folder `KAZMA_DATA_DIR` names. `--workspace` only sets what the old paths are rewritten to:

```bash
kazma migrate verify my-kazma.zip
kazma migrate import my-kazma.zip --workspace /path/to/kazma --dry-run   # preview first
kazma migrate import my-kazma.zip --workspace /path/to/kazma             # real import
```

That's it for a SQLite-backed install. For **Postgres** sources, see [§ Postgres migration](#postgres-migration) below.

---

## What the bundle contains

A `.zip` archive with:

| File | Contents |
|------|----------|
| `manifest.json` | Version, source OS/host, per-file sha256, vault-key fingerprint, table counts |
| `meta.env` | `KAZMA_VAULT_KEY` to decrypt the vault and `KAZMA_DB_BACKEND_SOURCE` to identify the source database backend. |
| `config.yaml` | Saved settings merged with the YAML defaults (secrets kept in the vault are `vault://` refs, not plaintext). Import reads this file only from an older bundle, one without a Postgres dump and without `settings_rows.json` |
| `settings_rows.json` | Every settings row as stored. Without a Postgres dump, import restores them from here; runtime state and browser sessions stay behind. So does a folder setting (`workspace.home`, `backups.folder.path`, `documents.storage_root`) that names a folder of the other system, and the container engine you chose when this computer doesn't have it: a warning names each one and says what to do. Any other value Settings refuses stops the import. With a Postgres dump the settings come whole, such a folder too; only `documents.storage_root` is then removed |
| `data/vault.db` | Encrypted secrets store — travels WITH the vault key |
| `data/*.db` | Portable SQLite databases (memory, cron, chat, checkpoints, etc.). Time Travel snapshots stay behind |
| `data/documents.db` | **Document Intelligence** metadata (versions, ACL, audit, and the jobs when they are on SQLite) when the document catalog is on SQLite |
| `document-store/` (bundle tree) | Content-addressed blobs + manifests the document catalog references (`documents.db`, or the Postgres catalog in `data/postgres.dump`; immutable SHA-256 tree). Restored into the target `documents.storage_root`; the import report names the folder |
| `data/postgres.dump` | Postgres dump (only when source is Postgres-backed) |
| `data/workspaces.db` | Workspace table (root paths rewritten on import) |
| `assets/` | Everything else in the data dir that travels: the swarm's worker registry and templates, chat attachments, documents, exports, images, the default workspace, and any file you (or the agent) keep there. Not carried: the install's identity (`install_id`), its backups, logs, and what is rebuilt (vectors, code indexes) |
| `pathmap.json` | An empty path map. Import reads the source workspace root and data dir from `manifest.json` |

Set `KAZMA_PUBLIC_URL` separately on the target. Import ignores the source address in older bundles.

**Document store notes:** `documents.db` has **no embedded absolute paths** that need rewrite (content is content-addressed). Export snapshots the DB first, then copies the blobs and manifests it references; a referenced blob that is missing marks the bundle incomplete, and `verify` (and so `import`) refuses it. Import copies the target's existing `documents.db` into the pre-import backup (required before replacement), installs the staged one, and adds the staged content files the target lacks (files already there are kept), into the document-store root resolved after config import, so a custom `documents.storage_root` is honored (one that names a folder of the other system isn't: the files go to `document-store` under this computer's data folder); `documents.db` is installed only when the target's catalog is on SQLite. A document store that fails to restore **fails the import** (`ok: false`; since 2026-10-13 -- it was a warning beside a successful import). See [Document processing ops](./document-processing.md#migration).

**A Postgres document store travels as catalog plus files** (since 2026-10-13). With document metadata on Postgres (`KAZMA_DOCUMENTS_METADATA_BACKEND=postgres`, or `auto`/unset with Postgres jobs), the catalog is inside `data/postgres.dump`, taken first, and the exporter copies every content file and manifest it references from the storage root (until then it read the empty local `documents.db` and carried **no content files**). The CLI decides by the configured backends, since it has no running service. A Postgres catalog beside a SQLite queue (a fallback) is refused by name. An install with SQLite document metadata beside Postgres jobs carries `documents.db` and its content (the promotions read from the queue) and its jobs inside `data/postgres.dump`, taken at different moments. To move a store at ONE point in time instead, use the coordinated document backup (`python scripts/document_pg_backup.py backup --dest <folder>` on the source; on the target, after `kazma migrate import`, `restore <backup> --target-url <database URL> --storage-root <empty-folder> --replace-document-tables`, then set `documents.storage_root` to that folder): see [Document processing → Backup](./document-processing.md#backup).

---

## The three invariants

These are the silent-breakage modes `kazma migrate` prevents:

### A. Vault pairing — `vault.db` + `KAZMA_VAULT_KEY` travel together

The vault's encryption salt lives *inside* `vault.db`, so the DB is undecryptable without its matching key. The bundle carries both. On import:

- **Keys match** → vault.db is installed, secrets decrypt. ✅
- **Target key is empty** → the bundle's key is written to the target `.env` (the import stops when there is no `.env`: create one first). ✅
- **Keys differ** → import **aborts** unless you pass `--reset-vault-key` (which backs up the target's existing vault.db first, then writes the bundle's key).

```bash
kazma migrate import my-kazma.zip --workspace /path --reset-vault-key
```

### B. Path translation — embedded paths rewritten automatically

A source install at `/home/user/kazma` has that path baked into `workspaces.root_path`, chat messages, memory episodes, and cron prompts. The importer rewrites them in the bundle's SQLite databases to the target path, across OS separator conventions. Chats inside a Postgres dump keep the old paths.

```bash
# Linux source → Windows target
kazma migrate import my-kazma.zip --workspace "C:\Users\me\kazma"
# /home/user/kazma in the SQLite databases → C:\Users\me\kazma
```

The rewrite is a text replacement (not a JSON parse). Path boundary matching prevents partial rewrites (`/home/u/kazma` won't corrupt `/home/u/kazma-repos/ShipX`).

### C. Atomic import — staging → backup → swap

For SQLite databases, import proceeds in four steps:

1. **Stage** — extract the bundle to `kazma-data/.migrate-staging-<ts>/`
2. **Path-rewrite** the staged copies
3. **Backup** live DBs to `kazma-data/.migrate-backup-<ts>/`
4. **Swap** staging → live (WAL-safe, one file at a time)

A failure before the swap leaves the live SQLite databases untouched; a Postgres dump is loaded before the swap. The staging dir is preserved on failure for inspection, without the vault key, and the next import removes it once it is older than 30 days (never while an import is still using it). Take what you need from it before then. To roll back, see [Rollback](#rollback).

---

## Postgres migration

A Postgres source requires `data/postgres.dump`. Kazma uses `pg_dump -Fc` to write this file in custom format, which supports `bytea` data. If export reports an incomplete dump, document store or data files, it exits with an error and names the archive it kept for inspection. `kazma migrate verify` and `kazma migrate import` refuse an incomplete bundle. Keep the source installation, check `KAZMA_DATABASE_URL` and the Postgres client tools, then export again.

### Discovery — `pg_dump` / `pg_restore`

The migration engine finds the binaries automatically:

1. `pg_dump` / `pg_restore` on `PATH`, then in the Postgres installation recorded by Kazma
2. `docker exec ${KAZMA_DB_CONTAINER:-kazma-db} <bin>` — the common Docker-deployment default. Kazma first checks that this container runs the server `KAZMA_DATABASE_URL` names, and refuses to use its tools when it does not
3. Clear error with install hint if none is available

Override the container name:

```bash
KAZMA_DB_CONTAINER=my-postgres kazma migrate export --out my-kazma.zip
```

### Import into a Postgres target

Write the target's address into its `.env`: `KAZMA_DATABASE_URL=postgresql://kazma:<password>@127.0.0.1:5433/kazma` (percent-encode anything in the password but letters, digits, `-` and `_`). A Postgres address selects Postgres unless `KAZMA_DB_BACKEND` is `sqlite`. A value in `.env` replaces the shell's. Then:

```bash
export KAZMA_DB_BACKEND=postgres
export KAZMA_DB_CONTAINER=kazma-db-win
kazma migrate import my-kazma.zip --workspace /path/to/kazma
```

`pg_restore --clean --if-exists --single-transaction --exit-on-error` recreates the schema (target DB can be empty), then loads data. The SQLite files (vault, memory, cron) are restored alongside.

:::note
A real import of a bundle containing `data/postgres.dump` into a **SQLite** target **aborts with a clear error** rather than silently producing a half-migrated install (the Postgres tables — chat history, settings, checkpoints — cannot live in SQLite). Set `KAZMA_DB_BACKEND=postgres` on the target to use the migrated Postgres data.
:::

### Docker-internal port

When `pg_dump` / `pg_restore` run via `docker exec`, they execute **inside** the container, where Postgres listens on `localhost:5432` — not the host's forwarded port (e.g. `5433`). The engine detects the Docker case and overrides automatically. Override the internal port if your container listens elsewhere:

```bash
export KAZMA_DB_INTERNAL_PORT=5432  # default; change only if your container differs
```

---

## Commands reference

### `kazma migrate export`

```bash
kazma migrate export [--out PATH] [--no-assets]
```

| Flag | Default | Purpose |
|------|---------|---------|
| `--out PATH` | `~/kazma-bundles/kazma-bundle-<timestamp>.zip` (never inside a git checkout) | Output bundle path. The bundle holds the vault and its key: it is written readable by this account only, and an export refuses a folder where that cannot be done |
| `--no-assets` | (assets included) | Leave the data dir's files out (a smaller bundle of settings and databases). The swarm's worker registry and templates still travel |

### `kazma migrate verify`

```bash
kazma migrate verify BUNDLE [--no-hash]
```

Checks bundle integrity: structure, manifest compatibility, per-file sha256. It shows the vault-key fingerprint and table row counts from the manifest without checking them; `import --dry-run` checks the vault pairing. `--no-hash` skips the (slow) hash re-hash for a quick structural check.

### `kazma migrate import`

```bash
kazma migrate import BUNDLE [--workspace PATH] [--reset-vault-key] [--dry-run] [--force]
```

| Flag | Default | Purpose |
|------|---------|---------|
| `--workspace PATH` | current directory | Target workspace root (paths are rewritten to this) |
| `--reset-vault-key` | (abort on mismatch) | Overwrite target's vault key with the bundle's (backs up existing vault.db first) |
| `--dry-run` | (real import) | Verify + plan only; no writes |

---

## Environment variables

| Variable | Default | Purpose |
|----------|---------|---------|
| `KAZMA_DB_CONTAINER` | `kazma-db` | Docker container name for `pg_dump` / `pg_restore` discovery. `-` means no container: only this machine's own tools are used |
| `KAZMA_DB_INTERNAL_PORT` | `5432` | Container-internal Postgres port (when running via `docker exec`) |

See also: [Environment variables](../reference/environment-variables) · [Portability](portability) · [Disaster recovery](disaster-recovery)

---

## Rollback

Before replacing databases, import creates a pre-import backup at `kazma-data/.migrate-backup-<ts>/`: the databases it replaced, and under `files/` every file of the target's that the bundle replaced with a different one. To roll back:

```bash
# Stop Kazma. In the install's folder; put in the backup folder the import printed.
backup='kazma-data/.migrate-backup-<ts>'
documents='kazma-data/document-store'   # your documents.storage_root, if you changed it
for db in "$backup"/*.db; do
  [ -f "$db" ] || continue
  name="${db##*/}"; place=kazma-data
  [ "$name" = documents.db ] && place="$documents"
  rm -f "$place/$name-wal" "$place/$name-shm" "$place/$name-journal"   # left by the replaced database
  cp "$db" "$place/$name"
done
# and the replaced files, if any
[ -d "$backup/files" ] && cp -r "$backup/files/." kazma-data/
```

The backup includes the existing SQLite `settings.db` before importing settings or workspaces.
A failed import tries to put it and the replaced files back and removes newly imported files.
Keep your own copy of `.env` for a manual rollback. If the import changed the vault key,
restore the old `KAZMA_VAULT_KEY` so the old vault can be read.

An export that cannot read a file names it in the manifest, and `verify` (and so `import`) refuses that bundle. An import that cannot restore a file reports it, does not report success, and leaves the bundle's copy in its staging folder.

For Postgres bundles, import first saves the target database as
`postgres.dump` in that same backup folder. Allow disk space for both dumps.
Import stops before loading the bundle if the backup cannot be written or
fails its header and size checks. After the load, browser sessions, approvals and folder grants are taken out of the settings. When a later step fails after the load,
import tries to put the saved database back together with the SQLite files. If
that fails, keep the recovery file and check the reported error before
proceeding. If the load itself fails, it normally changed nothing (one
transaction); a failure just after its commit leaves the bundle's data in
place, so check the target database and keep the saved dump.

For a manual rollback, stop Kazma and restore the database from the same
folder as the files. Check the target database first: `scripts/pg_backup.py` takes
`KAZMA_DATABASE_URL` from the shell before the one in `.env`. Then use the
absolute path of the saved dump. Migration dumps cover the whole database.

```bash
python scripts/pg_backup.py restore --file "/absolute/path/to/postgres.dump"
```
