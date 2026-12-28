---
sidebar_position: 2
---

# Publishing & registering skills

> This page is published at [kazma.ai/docs/hub/publishing-skills/](https://kazma.ai/docs/hub/publishing-skills/) ([Arabic](https://kazma.ai/ar/docs/hub/publishing-skills/)).

Share skills by registering them locally and, optionally, submitting them to a remote hub API.

:::warning No `publish` command
There is **no** `kazma hub publish` command. Use **`register`** to add a skill from a local path to the registry, and **`submit`** only when a hub API is configured and reachable.
:::

## Prerequisites

- A directory with valid `skill_manifest.yaml`  
- Optional: `tools.py` (native tools shape) or entry-point module  
- An entry point with a class (`entry_point: main:MySkill`) if you will **sign** the skill  

## Recommended flow (local)

### 1. Validate

```bash
kazma hub validate ./my-skill
# optional JSON:
kazma hub validate ./my-skill --json
```

### 2. Sign (integrity)

```bash
kazma hub sign ./my-skill
```

Kazma signs with its own secret (`KAZMA_SECRET`, or the one it made and saved for itself) and writes checksum + HMAC into the manifest (see [Skills, MCP & Tools](../guide/skills-mcp-and-tools)).

### 3. Register locally

```bash
kazma hub register ./my-skill
```

### 4. Verify

```bash
kazma hub search "my-skill"
kazma hub info "kazma-hub://author/my-skill@1.0.0"   # the ID that register printed
```

## Optional: remote certification submit

If you operate a hub API, name it with `KAZMA_HUB_URL` or `kazma hub --hub-url URL submit …`. Without either, `submit` sends the manifest and the source URL to `https://hub.kazma.ai`.

```bash
kazma hub submit ./my-skill --source-url https://github.com/you/my-skill
kazma hub status <submission_id>
```

There is **no** `--level` flag on `submit`. Local readiness:

```bash
kazma hub check-certification ./my-skill
```

## Versioning

Use semantic versioning in the manifest:

- **Patch** (1.0.1): bug fixes  
- **Minor** (1.1.0): backward-compatible features  
- **Major** (2.0.0): breaking changes  

## Best practices

1. Keep tools small and HITL-aware (danger tools must match real capabilities).  
2. Prefer the native `tools:` map used by built-in skills under `kazma-skills/`.  
3. Document env vars and permissions in the skill README.  
4. Run `validate` + `check-certification` before sharing.  
