---
sidebar_position: 2
---

# Skill Manifest

> This page is published at [kazma.ai/docs/skills/skill-manifest/](https://kazma.ai/docs/skills/skill-manifest/) ([Arabic](https://kazma.ai/ar/docs/skills/skill-manifest/)).

The `skill_manifest.yaml` file defines your skill metadata, capabilities, and configuration.

## Full specification

```yaml
# Required fields
name: my-skill                    # kebab-case, lowercase
version: 1.0.0                    # X.Y.Z
author: your-name                 # author identifier
description: Short description    # 1-2 sentences
license: MIT                      # SPDX license identifier

# Optional fields (keywords and config are for your own code)
repository: https://github.com/you/my-skill
keywords:
  - analysis
  - data
capabilities:
  - custom-analysis
  - data-processing
permissions:
  - file_read
  - network_outbound
tags:
  - utility
  - beginner-friendly
entry_point: main:MySkill         # module:ClassName format

# Dependencies
dependencies:
  - name: kazma-core
    version: ">=0.1.0"
  - name: httpx
    version: ">=0.27.0"
    optional: true

# MCP server configuration
mcp_servers:
  - name: my-mcp-server
    type: stdio
    command: ["python", "-m", "my_mcp_server"]
    env:
      API_KEY: "${MY_API_KEY}"

# Skill-specific config
config:
  default_model: openai/gpt-6.1-terra
  max_retries: 3
  timeout_seconds: 30
```

## Field reference

| Field | Required | Type | Description |
|---|---|---|---|
| name | Yes | string | Kebab-case skill name |
| version | Yes | string | Three numeric parts (X.Y.Z) |
| author | Yes | string | Author identifier |
| description | Yes | string | Short description |
| license | Yes | string | SPDX license identifier |
| capabilities | No | list | Capabilities this skill provides |
| permissions | No | list | Required permissions |
| tags | No | list | Discovery tags |
| entry_point | No | string | Module or module:ClassName (defaults to main.py) |
| dependencies | No | list | Required and optional packages |
| mcp_servers | No | list | MCP server configs |

## Validation

The manifest is validated by `SkillManifest.validate()`:

```python
from kazma_core.hub.manifest_schema import SkillManifest

manifest = SkillManifest("skill_manifest.yaml")
result = manifest.validate()

if result.passed:
    print("Manifest is valid")
else:
    for error in result.errors:
        print(f"Error: {error}")
```

Validation checks:
- Name is kebab-case and lowercase
- Version has the form X.Y.Z
- All required fields present
- Each MCP server has a name and a type

`kazma hub validate ./my-skill` also checks that the entry point file exists and that the permissions are in the allowed list. The example above needs a `main.py` with a class `MySkill` that can be created without arguments.
