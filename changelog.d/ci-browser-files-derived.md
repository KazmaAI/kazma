## A new browser test runs in CI without being listed (2026-12-23)

**Developer** · Every `tests/e2e/test_*.py` joins the browser shards by being there.

A new file also had to be typed into a list of 110 names in the workflow, and forgetting it failed six of a hundred runs. `scripts/ci_shards.py` now takes the folder, less the eleven files the unified turn job runs as steps of their own. The pull request planner asks the same function. Each file still runs in exactly one job and one shard, and a named file that does not exist is an error.
