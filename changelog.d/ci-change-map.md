## A map from each change to the check it breaks (2026-12-23)

**Developer** · The agent guide has a table that says which CI check a change trips and what to do first.

The table is in `docs/agents/74-change-map.md`. Its rows come from 41 failed CI runs, each read against
the check's own source, most frequent first. A short list of rules for CI jobs and tests follows it.
The guide's name check finds a cited test that was renamed or removed, and now also a cited test file
that no longer exists.
