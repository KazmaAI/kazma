---
sidebar_position: 2
---

# Code Style

> This page is published at [kazma.ai/docs/contributing/code-style/](https://kazma.ai/docs/contributing/code-style/) ([Arabic](https://kazma.ai/ar/docs/contributing/code-style/)).

## Python

- Python 3.11.5 to 3.14
- Type hints required
- Line length: 120 characters
- Formatter: Ruff
- Linter: Ruff + MyPy

### Imports

```python
# Standard library first
import asyncio
from pathlib import Path

# Third-party
import yaml
import aiosqlite

# Local
from kazma_core.hub.manifest_schema import SkillManifest
```

### Type hints

```python
async def process(message: str, agent_id: str | None = None) -> dict:
    ...

def parse_skill_id(skill_id: str) -> tuple[str, str, str]:
    ...
```

## YAML

- 2-space indentation
- Keys as the schema names them, such as `entry_point` in a skill manifest
- No trailing whitespace

## Web UI {#typescriptreact}

- Pages: FastAPI and Jinja templates (`kazma-ui/kazma_ui/templates/`)
- Controls: Alpine.js and plain JavaScript, shared code in `kazma-ui/kazma_ui/static/js/modules/`
- Colors and spacing: the design tokens in `kazma-ui/kazma_ui/static/css/kazma.css`
- Only the documentation site (`docs/src/`) uses TypeScript/React, with functional components
