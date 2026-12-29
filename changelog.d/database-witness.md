## Kazma checks its PostgreSQL database (2026-12-29)

**Install** · If Kazma detects a different database or a clearly older copy at the same address, it pauses writes and says how to recover.

After a deliberate move or restore at that address, verify the running copy and run `kazma setup postgres --keep-this-database`.
