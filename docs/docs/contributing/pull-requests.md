---
sidebar_position: 4
---

# Pull Requests

> This page is published at [kazma.ai/docs/contributing/pull-requests/](https://kazma.ai/docs/contributing/pull-requests/) ([Arabic](https://kazma.ai/ar/docs/contributing/pull-requests/)).

## Process

1. Fork the repository and set up your clone, with the commit hooks ([Development Setup](development-setup.md))
2. Create a feature branch
3. Make changes, with a test and a `changelog.d/<slug>.md` entry
4. Run the test files your change touches: `python scripts/wt_pytest.py <test_file>`
5. Commit with descriptive message
6. Run `python scripts/prepush.py`; after a change in `kazma-ui` or `tests/e2e` also `python scripts/prepush.py --only browser --near`
7. Push your branch and open a draft PR against `main`

## Commit messages

```
feat: add weather skill
fix: resolve checkpoint loading race condition
docs: update skill manifest spec
refactor: simplify dialect detection
test: add integration tests for delegation
```

## Review process

0. A change that adds or fixes behaviour comes with a test in the automated
   suite that fails without the change (a fix covers the whole class of the
   bug; `AGENTS.md` lists the gates that hold each rule)
1. Automated CI must pass
2. At least one maintainer approval
3. No unresolved conversations
4. Documentation updated if needed
