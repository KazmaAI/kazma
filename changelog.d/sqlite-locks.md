## Backups read databases through SQLite (2026-12-27)

**Install** · Backups and exports ask SQLite for a database that lies among other files, so its newest changes are in the copy, and a locked one no longer holds them up.

Such a copy waits at most 30 seconds for a lock and then names the file. A database that SQLite can't read, for example a damaged one, is copied as it is. When the copy of a healthy one fails, no part of it is left behind. The check of Kazma's own stores and the repair of a Spaces move ask SQLite too.
