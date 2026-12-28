---
sidebar_position: 4
---

# Testing Skills

> This page is published at [kazma.ai/docs/skills/testing-skills/](https://kazma.ai/docs/skills/testing-skills/) ([Arabic](https://kazma.ai/ar/docs/skills/testing-skills/)).

Prefer **pytest** against your tool functions and hub validation against the package path.

## Native tools skill

```text
my_skill/                 # in kazma-skills/kazma_skills/native/
  skill_manifest.yaml
  tools.py
  tests/
    test_tools.py
```

```python
# tests/test_tools.py
import pytest
from kazma_skills.native.my_skill.tools import example_echo

@pytest.mark.asyncio
async def test_example_echo():
    out = await example_echo(message="Hello")
    assert "Hello" in out
```

Run it from the repository root:

```bash
python scripts/wt_pytest.py kazma-skills/kazma_skills/native/my_skill/tests/test_tools.py -v
```

## Hub package validation

```bash
kazma hub validate ./kazma-skills/kazma_skills/native/my_skill
kazma hub check-certification ./kazma-skills/kazma_skills/native/my_skill
```

Add this manifest unit test to the same test file:

```python
import yaml
from pathlib import Path

def test_manifest_loads():
    data = yaml.safe_load((Path(__file__).resolve().parents[1] / "skill_manifest.yaml").read_text(encoding="utf-8"))
    assert data.get("name")
    assert "tools" in data or data.get("entry_point")
```

## Danger / HITL

If a tool is on the danger list, integration tests should either:

- Mock the safety bus, or  
- Pass the graph’s approved path only in controlled fixtures  

Do not disable HITL in production-like tests without an explicit escape hatch flag.

## Related

- [Creating skills](./creating-skills)  
- [Tools catalog](../reference/tools-catalog)  
