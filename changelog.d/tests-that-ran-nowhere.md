## What changed (2026-12-25)

**Developer** · Tests that need `psycopg` or `restic` now run in CI.

Some 130 tests skip themselves where the database driver or the backup program is missing, which was every CI job that
collected them. The recovery drills job has both. `scripts/ci_reach.py` finds these tests by their skip conditions and runs
them there, and the job fails when one of them does not run. One of them failed at once: it relied on another test of its
file having started the app before.
