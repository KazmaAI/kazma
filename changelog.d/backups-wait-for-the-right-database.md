## Backups wait for the right database (2026-12-29)

**Install** · While Kazma stands on a different or older database, it makes no backup of it and deletes none of the good ones.

Memory’s background work waits too. When the nightly PostgreSQL dump fails, its alert names a safe reason, such as a server that doesn’t answer, without the address or the role.
