## Kazma notices an older copy of its database (2026-12-29)

**Install** · When PostgreSQL gives Kazma another database or an older copy of its own, Kazma stops writing and tells you.

It checks this at the start and after every lost connection. Until it is solved, Kazma is read-only, makes no backup and deletes no old one.
