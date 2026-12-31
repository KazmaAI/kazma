## Chat steps stay in Postgres during an outage (2026-12-31)

**Chat** · Kazma waits for Postgres before starting chat apps and background work.

Saved chat steps stay in Postgres. If the wait reaches the read-only threshold, this start ends. The guard starts Kazma again, and Kazma can serve read-only from its settings copy if Postgres is still away.
