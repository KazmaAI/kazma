## The document failure matrix is held to a committed list of its tests (2026-12-23)

**Developer** · A Postgres documents test that disappears from the matrix now fails the job.

The three processes that share the matrix compared only their lists with each other, so a test that all three stopped
collecting passed unnoticed. `scripts/postgres_suite_inventory.json` names the 55 tests. After a deliberate change, run
`python scripts/postgres_suite.py --update-inventory` and commit the file.
