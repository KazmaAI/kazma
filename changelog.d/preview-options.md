## Setup and update previews keep settings and installation records intact (2026-12-26)

**Install** · Checking a reinstall or a PostgreSQL upgrade now stops before any changes, even with `-y`.

Update accepts `--dry-run` as an alias for `--check` and refuses unknown options before starting.
Integrity previews leave the switch and labels alone. Engine removal previews explain why removal would be refused.
