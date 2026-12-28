---
sidebar_position: 3
---

# Finding Skills

> This page is published at [kazma.ai/docs/hub/finding-skills/](https://kazma.ai/docs/hub/finding-skills/) ([Arabic](https://kazma.ai/ar/docs/hub/finding-skills/)).

Find skills in the Hub registry and among the built-in natives.

## Search

```bash
kazma hub search "weather"
kazma hub search --capabilities "image_analysis,data_processing"
kazma hub search --tags "utility"
kazma hub search --author "kazma-team"
```

## Browse installed

```bash
kazma hub list     # installed skills; find a registered one with search
kazma hub info "kazma-hub://author/skill-name@1.0.0"
kazma hub stats    # needs a reachable hub API
```

## Install

Installing a hub skill is not implemented. `kazma hub install` (and the
`kazma wizard` installer, and the Skills page for a `kazma-hub://` id) says so
and installs nothing: the hub registry lists skills but cannot fetch one or
give the agent its tools. Install an Agent Skill instead (an `owner/repo` or a
GitHub URL, from the Skills page).

Remove a skill from the registry (its files stay on your disk):

```bash
kazma hub uninstall "kazma-hub://author/skill-name@1.0.0"
```

## Built-in native skills

Many tools ship in-repo under `kazma-skills/kazma_skills/native/` and load automatically (vault, git, cron, web crawl, …). You do **not** need hub install for those — see [Tools catalog](../reference/tools-catalog).

## Related

- [Hub overview](./overview)  
- [Creating skills](../skill-development/creating-skills)  
