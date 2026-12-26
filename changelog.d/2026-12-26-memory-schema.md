## Memory retries setup when another connection changes the schema (2026-12-26)

**Memory** · A concurrent SQLite schema change can now clear without interrupting a memory step.

Primary and operations setup retry up to three times, waiting 10 milliseconds
between attempts, only when SQLite reports “database schema has changed”.
