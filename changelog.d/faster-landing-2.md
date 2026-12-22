## Pull requests wait less for the Postgres checks (2026-12-22)

**Developer** · The long documents failure matrix runs in three processes beside the rest of the Postgres suite, each on a database of its own.

The pre-push check now runs every short rule check, and the Markdown speed check no longer fails at random.
